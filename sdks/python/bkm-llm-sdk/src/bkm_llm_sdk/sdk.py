"""Core initialization and lifecycle orchestration for bkm-llm-sdk."""

from __future__ import annotations

import atexit
import importlib.util
import logging
import os
import sys
import threading
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from . import decorators as _decorators
from ._context import trace_context
from ._exporters import _build_otlp_exporter, _build_otlp_metric_exporter, _clean_str
from .decorators._state import _CONTEXT_ATTRIBUTES_KEY
from .normalizer import BkGenAiSpanExporter

__all__ = ["init", "force_flush", "shutdown", "trace_context"]

logger = logging.getLogger(__name__)
_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (key.startswith("gen_ai.") or key in {"user.id", "session.id"})


def _weak_has(ws: weakref.WeakSet[object], obj: object) -> bool:
    try:
        return obj in ws
    except TypeError:
        return False


def _weak_add(ws: weakref.WeakSet[object], obj: object) -> None:
    try:
        ws.add(obj)
    except TypeError:
        pass


def _safe_shutdown(*objs: Any) -> None:
    for obj in objs:
        if obj is not None:
            try:
                obj.shutdown()
            except Exception:
                pass


class _ContextAttributesSpanProcessor(SpanProcessor):
    """Copy in-process trace_context attributes onto newly started spans."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            ctx = parent_context if parent_context is not None else otel_context.get_current()
            attrs = otel_context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
            if not isinstance(attrs, Mapping):
                return
            for key, value in attrs.items():
                try:
                    span.set_attribute(key, value)
                except Exception as exc:
                    logger.debug("Failed to apply context attribute %r on span: %s", key, exc)
        except Exception as exc:
            logger.debug("ContextAttributesSpanProcessor.on_start failed open: %s", exc)


def _configure_default_env(capture_content: bool | None) -> None:
    """Set LoongSuite GenAI defaults without overriding user-provided standard OTEL_* env vars."""
    tokens = [tok.strip() for tok in os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "").split(",") if tok.strip()]
    if "gen_ai_latest_experimental" not in tokens:
        tokens.append("gen_ai_latest_experimental")
    os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = ",".join(tokens)
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    if capture_content is not None:
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "SPAN_ONLY" if capture_content else "NO_CONTENT"
    elif not _clean_str(os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")):
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "SPAN_ONLY"

    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT", "false")
    os.environ.setdefault("OTEL_LOGS_EXPORTER", "none")
    os.environ.setdefault("OTEL_EXPORTER_OTLP_COMPRESSION", "gzip")


def _build_resource(explicit_service_name: str | None) -> Resource:
    if explicit_service_name:
        return Resource.create({"service.name": explicit_service_name})
    resource = Resource.create()
    svc = _clean_str(str(resource.attributes.get("service.name") or ""))
    if not svc or svc == "unknown_service" or svc.startswith("unknown_service:"):
        return Resource.create({"service.name": "bkmonitor-llm-agent"})
    return resource


def _has_native_google_adk_otel() -> bool:
    if "google.adk.telemetry" in sys.modules:
        return sys.modules["google.adk.telemetry"] is not None
    try:
        return importlib.util.find_spec("google.adk.telemetry") is not None
    except Exception:
        return False


def _activate_instrumentors() -> list[str]:
    """Discover and activate installed OpenTelemetry/LoongSuite instrumentors safely."""
    activated: list[str] = []
    try:
        discovered = list(entry_points(group="opentelemetry_instrumentor"))
    except Exception as exc:
        logger.debug("Failed to discover opentelemetry_instrumentor entry points: %s", exc)
        return activated

    for ep in discovered:
        try:
            if ep.name.strip().lower() in {"google-adk", "google_adk"} and _has_native_google_adk_otel():
                continue
            inst = ep.load()()
            if not getattr(inst, "is_instrumented_by_opentelemetry", False):
                inst.instrument()
            if getattr(inst, "is_instrumented_by_opentelemetry", False):
                activated.append(ep.name)
        except Exception as exc:
            logger.debug("Skipped instrumentor %s: %s", getattr(ep, "name", ep), exc)
    return activated


@dataclass
class _SignalState:
    label: str
    provider: Any = None
    owned: bool = False
    processors: list[Any] = field(default_factory=list)
    shutdown_providers: weakref.WeakSet[object] = field(default_factory=weakref.WeakSet)

    def reset_snapshot(self) -> tuple[Any, bool, list[Any]]:
        snap = (self.provider, self.owned, list(self.processors))
        self.provider, self.owned, self.processors = None, False, []
        return snap


_INIT_LOCK = threading.Lock()
_TRACES = _SignalState("TracerProvider")
_METRICS = _SignalState("MeterProvider")
_ATEXIT_REGISTERED = False


def _setup_tracing(
    *,
    existing_provider: Any,
    is_proxy: bool,
    resource_factory: Callable[[], Resource],
    explicit_endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    max_content_length: int | None,
) -> bool:
    exporter: SpanExporter | None = None
    baggage_proc: SpanProcessor | None = None
    span_proc: SpanProcessor | None = None
    provider: TracerProvider | None = None
    baggage_attached = False
    span_attached = False
    try:
        exporter = _build_otlp_exporter(endpoint=explicit_endpoint, api_key=api_key, headers=headers)
        baggage_proc = BaggageSpanProcessor(_default_baggage_predicate)
        ctx_proc = _ContextAttributesSpanProcessor()
        span_proc = BatchSpanProcessor(BkGenAiSpanExporter(exporter))
        procs: list[Any] = [baggage_proc, ctx_proc, span_proc]

        if not is_proxy:
            for proc in procs:
                existing_provider.add_span_processor(proc)
            _TRACES.provider, _TRACES.owned, _TRACES.processors = existing_provider, False, procs
            logger.info("Detected existing OpenTelemetry TracerProvider; attached bkm-llm-sdk span processors.")
            return True

        span_limits: SpanLimits | None = None
        if max_content_length is not None and max_content_length > 0:
            span_limits = SpanLimits(max_attribute_length=max_content_length, max_span_attribute_length=max_content_length)
        elif not _clean_str(os.environ.get("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT")) and not _clean_str(
            os.environ.get("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT")
        ):
            span_limits = SpanLimits(
                max_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
                max_span_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
            )

        provider = TracerProvider(resource=resource_factory(), span_limits=span_limits)
        provider.add_span_processor(baggage_proc)
        baggage_attached = True
        provider.add_span_processor(ctx_proc)
        provider.add_span_processor(span_proc)
        span_attached = True
        trace.set_tracer_provider(provider)
        if trace.get_tracer_provider() is not provider:
            logger.warning("Global OpenTelemetry TracerProvider changed concurrently during init(); aborting.")
            provider.shutdown()
            return False
        _TRACES.provider, _TRACES.owned, _TRACES.processors = provider, True, procs
        return True
    except Exception:
        if provider is not None:
            if trace.get_tracer_provider() is provider:
                _weak_add(_TRACES.shutdown_providers, provider)
            _safe_shutdown(provider)
        _safe_shutdown(
            baggage_proc if not baggage_attached else None,
            span_proc if not span_attached else None,
            exporter if span_proc is None else None,
        )
        raise


def _setup_metrics_provider(
    *,
    resource_factory: Callable[[], Resource],
    explicit_endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
) -> MeterProvider | None:
    existing_mp = metrics.get_meter_provider()
    if _weak_has(_METRICS.shutdown_providers, existing_mp):
        logger.warning("Global OpenTelemetry MeterProvider was already shut down; skipping Metrics setup.")
        return None
    if type(existing_mp).__name__ != "_ProxyMeterProvider":
        logger.info("Detected existing OpenTelemetry MeterProvider (%s); leaving unchanged.", type(existing_mp).__name__)
        return None

    reader: Any = None
    mp: MeterProvider | None = None
    exporter: MetricExporter | None = None
    try:
        exporter = _build_otlp_metric_exporter(endpoint=explicit_endpoint, api_key=api_key, headers=headers)
        reader = PeriodicExportingMetricReader(exporter)
        mp = MeterProvider(resource=resource_factory(), metric_readers=[reader], shutdown_on_exit=False)
        metrics.set_meter_provider(mp)
        if metrics.get_meter_provider() is not mp:
            logger.warning("Global OpenTelemetry MeterProvider changed concurrently during init(); aborting.")
            mp.shutdown()
            return None
        return mp
    except Exception:
        _safe_shutdown(mp or reader or exporter)
        raise


def init(
    service_name: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    *,
    enabled: bool = True,
    headers: Mapping[str, str] | str | None = None,
    capture_content: bool | None = None,
    max_content_length: int | None = None,
    enable_metrics: bool = True,
) -> list[str]:
    """Initialize BlueKing Monitor OTel providers (Traces, Metrics) and auto-instrument GenAI frameworks."""
    global _ATEXIT_REGISTERED

    with _INIT_LOCK:
        if not enabled:
            logger.info("bkm-llm-sdk tracing is disabled.")
            return []
        if _TRACES.provider is not None:
            logger.debug("bkm-llm-sdk already initialized; skipping duplicate init().")
            return []

        existing_tp = trace.get_tracer_provider()
        if _weak_has(_TRACES.shutdown_providers, existing_tp):
            logger.warning(
                "Global OpenTelemetry TracerProvider was already shut down; use bkm_llm_sdk.force_flush() instead."
            )
            return []

        is_proxy = isinstance(existing_tp, trace.ProxyTracerProvider)
        if not is_proxy and not callable(getattr(existing_tp, "add_span_processor", None)):
            logger.warning("Detected existing non-SDK TracerProvider (%s); skipping setup.", type(existing_tp).__name__)
            return []

        _configure_default_env(capture_content=capture_content)
        explicit_svc = _clean_str(service_name)
        explicit_ep = _clean_str(endpoint)
        explicit_key = _clean_str(api_key)
        cached_resource: Resource | None = None

        def _get_resource() -> Resource:
            nonlocal cached_resource
            if cached_resource is None:
                cached_resource = _build_resource(explicit_svc)
            return cached_resource

        if not _setup_tracing(
            existing_provider=existing_tp,
            is_proxy=is_proxy,
            resource_factory=_get_resource,
            explicit_endpoint=explicit_ep,
            api_key=explicit_key,
            headers=headers,
            max_content_length=max_content_length,
        ):
            return []

        if enable_metrics and (_clean_str(os.environ.get("OTEL_METRICS_EXPORTER")) or "").lower() != "none":
            try:
                mp = _setup_metrics_provider(
                    resource_factory=_get_resource,
                    explicit_endpoint=explicit_ep,
                    api_key=explicit_key,
                    headers=headers,
                )
                if mp is not None:
                    _METRICS.provider, _METRICS.owned = mp, True
            except Exception as exc:
                logger.warning("Failed to initialize OTel MeterProvider (failing open): %s", exc)

        _decorators._set_runtime_config(
            capture_content=capture_content,
            max_capture_chars=max_content_length if (max_content_length is not None and max_content_length > 0) else None,
        )

        if _ATEXIT_REGISTERED:
            try:
                atexit.unregister(shutdown)
            except Exception:
                pass
        atexit.register(shutdown)
        _ATEXIT_REGISTERED = True

    return _activate_instrumentors()


def force_flush(timeout_millis: int = 30000) -> bool:
    """Flush buffered spans and metrics without shutting down providers."""
    with _INIT_LOCK:
        snaps = [
            (s.label, s.provider, s.owned, list(s.processors))
            for s in (_TRACES, _METRICS)
            if s is not _METRICS or s.owned
        ]
    ok = True
    for label, provider, owned, procs in snaps:
        if provider is None:
            continue
        if owned:
            try:
                if provider.force_flush(timeout_millis) is False:
                    ok = False
            except Exception as exc:
                logger.debug("Failed to force flush owned %s: %s", label, exc)
                ok = False
        else:
            for proc in procs:
                try:
                    if proc.force_flush(timeout_millis) is False:
                        ok = False
                except Exception as exc:
                    logger.debug("Failed to force flush %s processor %s: %s", label, proc, exc)
                    ok = False
    return ok


def shutdown() -> None:
    """Flush and shut down SDK-managed tracing and metrics resources without closing host providers."""
    to_shutdown: list[tuple[str, Any, bool, list[Any]]] = []
    with _INIT_LOCK:
        _decorators._reset_runtime_config()
        for sig in (_TRACES, _METRICS):
            provider, owned, procs = sig.reset_snapshot()
            if provider is None or (sig is _METRICS and not owned):
                continue
            if owned:
                _weak_add(sig.shutdown_providers, provider)
            to_shutdown.append((sig.label, provider, owned, procs))

    for label, provider, owned, procs in to_shutdown:
        if owned:
            try:
                provider.shutdown()
            except Exception as exc:
                logger.debug("Failed to shut down owned %s: %s", label, exc)
        else:
            for proc in procs:
                try:
                    proc.shutdown()
                except Exception as exc:
                    logger.debug("Failed to shut down attached %s processor %s: %s", label, proc, exc)
