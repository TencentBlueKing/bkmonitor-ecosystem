"""Core initialization and lifecycle orchestration for bkm-llm-sdk."""
# pylint: disable=broad-except

from __future__ import annotations

import atexit
import importlib.util
import logging
import os
import sys
import threading
from collections.abc import Mapping
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import decorators as _decorators
from ._context import trace_context
from ._exporters import _build_otlp_exporter, _build_otlp_metric_exporter, _clean_str
from .decorators._state import _CONTEXT_ATTRIBUTES_KEY
from .normalizer import BkGenAiSpanExporter

__all__ = ["init", "force_flush", "shutdown", "trace_context"]

logger = logging.getLogger(__name__)
_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536

_INIT_LOCK = threading.Lock()
_TRACER_PROVIDER: Any = None
_TRACER_OWNED = False
_ATTACHED_PROCESSORS: list[SpanProcessor] = []
_SHUTDOWN_TRACER_PROVIDER: Any = None
_METER_PROVIDER: Any = None
_ATEXIT_REGISTERED = False


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (key.startswith("gen_ai.") or key in {"user.id", "session.id"})


class _ContextAttributesSpanProcessor(SpanProcessor):
    """Copy in-process trace_context attributes onto newly started spans."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            ctx = parent_context if parent_context is not None else otel_context.get_current()
            attrs = otel_context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
            if isinstance(attrs, Mapping):
                for key, value in attrs.items():
                    span.set_attribute(key, value)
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
    except (ImportError, AttributeError):
        pass

    if capture_content is not None:
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = (
            "SPAN_ONLY" if capture_content else "NO_CONTENT"
        )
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
    except (ImportError, ValueError):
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


def _resolve_span_limits(max_content_length: int | None) -> SpanLimits | None:
    if max_content_length is not None and max_content_length > 0:
        return SpanLimits(max_attribute_length=max_content_length, max_span_attribute_length=max_content_length)
    if not _clean_str(os.environ.get("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT")) and not _clean_str(
        os.environ.get("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT")
    ):
        return SpanLimits(
            max_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
            max_span_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
        )
    return None


def _setup_metrics(
    resource: Resource,
    explicit_ep: str | None,
    explicit_key: str | None,
    headers: Mapping[str, str] | str | None,
) -> MeterProvider | None:
    if (_clean_str(os.environ.get("OTEL_METRICS_EXPORTER")) or "").lower() == "none":
        return None
    if type(metrics.get_meter_provider()).__name__ != "_ProxyMeterProvider":
        return None
    m_exp: Any = None
    reader: Any = None
    try:
        m_exp = _build_otlp_metric_exporter(endpoint=explicit_ep, api_key=explicit_key, headers=headers)
        reader = PeriodicExportingMetricReader(m_exp)
        mp = MeterProvider(resource=resource, metric_readers=[reader], shutdown_on_exit=False)
        metrics.set_meter_provider(mp)
        return mp
    except Exception as exc:
        cleanup_target = reader if reader is not None else m_exp
        if cleanup_target is not None:
            try:
                cleanup_target.shutdown()
            except Exception:
                pass
        logger.warning("Failed to initialize OTel MeterProvider (failing open): %s", exc)
        return None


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
    global _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS, _METER_PROVIDER, _ATEXIT_REGISTERED

    with _INIT_LOCK:
        if not enabled or _TRACER_PROVIDER is not None:
            return []

        existing_tp = trace.get_tracer_provider()
        if existing_tp is _SHUTDOWN_TRACER_PROVIDER:
            logger.warning("Global OpenTelemetry TracerProvider was already shut down; use force_flush() instead.")
            return []

        is_proxy = isinstance(existing_tp, trace.ProxyTracerProvider)
        if not is_proxy and not callable(getattr(existing_tp, "add_span_processor", None)):
            logger.warning("Detected existing non-SDK TracerProvider (%s); skipping setup.", type(existing_tp).__name__)
            return []

        _configure_default_env(capture_content=capture_content)
        explicit_ep = _clean_str(endpoint)
        explicit_key = _clean_str(api_key)
        resource = _build_resource(_clean_str(service_name))

        span_exporter = _build_otlp_exporter(endpoint=explicit_ep, api_key=explicit_key, headers=headers)
        procs: list[SpanProcessor] = [
            BaggageSpanProcessor(_default_baggage_predicate),
            _ContextAttributesSpanProcessor(),
            BatchSpanProcessor(BkGenAiSpanExporter(span_exporter)),
        ]

        if is_proxy:
            tp = TracerProvider(resource=resource, span_limits=_resolve_span_limits(max_content_length))
            for proc in procs:
                tp.add_span_processor(proc)
            trace.set_tracer_provider(tp)
            _TRACER_PROVIDER, _TRACER_OWNED = tp, True
        else:
            for proc in procs:
                existing_tp.add_span_processor(proc)  # type: ignore[attr-defined]
            _TRACER_PROVIDER, _TRACER_OWNED = existing_tp, False
            logger.info("Detected existing OpenTelemetry TracerProvider; attached bkm-llm-sdk span processors.")
        _ATTACHED_PROCESSORS = procs

        if enable_metrics:
            _METER_PROVIDER = _setup_metrics(resource, explicit_ep, explicit_key, headers)

        _decorators._set_runtime_config(
            capture_content=capture_content,
            max_capture_chars=max_content_length
            if (max_content_length is not None and max_content_length > 0)
            else None,
        )

        if not _ATEXIT_REGISTERED:
            atexit.register(shutdown)
            _ATEXIT_REGISTERED = True

        return _activate_instrumentors()


def force_flush(timeout_millis: int = 30000) -> bool:
    """Flush buffered spans and metrics without shutting down providers."""
    with _INIT_LOCK:
        tp, tp_owned, procs, mp = _TRACER_PROVIDER, _TRACER_OWNED, list(_ATTACHED_PROCESSORS), _METER_PROVIDER

    ok = True
    targets: list[Any] = ([tp] if tp_owned else procs) if tp is not None else []
    if mp is not None:
        targets.append(mp)
    for target in targets:
        try:
            if target.force_flush(timeout_millis) is False:
                ok = False
        except Exception as exc:
            logger.debug("Failed to force flush %s: %s", target, exc)
            ok = False
    return ok


def shutdown() -> None:
    """Flush and shut down SDK-managed tracing and metrics resources without closing host providers."""
    global _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS, _SHUTDOWN_TRACER_PROVIDER, _METER_PROVIDER

    with _INIT_LOCK:
        tp, tp_owned, procs, mp = _TRACER_PROVIDER, _TRACER_OWNED, list(_ATTACHED_PROCESSORS), _METER_PROVIDER
        _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS, _METER_PROVIDER = None, False, [], None
        if tp is not None:
            _SHUTDOWN_TRACER_PROVIDER = tp
        _decorators._reset_runtime_config()

    targets: list[Any] = ([tp] if tp_owned else procs) if tp is not None else []
    if mp is not None:
        targets.append(mp)
    for target in targets:
        try:
            target.shutdown()
        except Exception as exc:
            logger.debug("Failed to shut down %s: %s", target, exc)
