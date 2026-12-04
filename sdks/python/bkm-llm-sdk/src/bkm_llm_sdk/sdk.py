# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Core initialization and lifecycle orchestration for bkm-llm-sdk."""
# pylint: disable=broad-except

from __future__ import annotations

import atexit
import importlib
import importlib.util
import logging
import os
import sys
import threading
from collections.abc import Mapping
from importlib.metadata import entry_points
from typing import Any, TypedDict

from opentelemetry import _logs, metrics, trace
from opentelemetry import context as otel_context
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import decorators as _decorators
from ._context import trace_context
from ._exporters import (
    _build_otlp_exporter,
    _build_otlp_log_exporter,
    _build_otlp_metric_exporter,
    _clean_str,
)
from .decorators._state import _CONTEXT_ATTRIBUTES_KEY
from .normalizer import BkGenAiSpanExporter


class TraceExporterConfig(TypedDict, total=False):
    capture_content: bool
    max_content_length: int | None
    max_export_batch_size: int | None


class TracesConfig(TypedDict, total=False):
    enabled: bool
    exporter: TraceExporterConfig


class SignalConfig(TypedDict, total=False):
    enabled: bool


__all__ = [
    "SignalConfig",
    "TraceExporterConfig",
    "TracesConfig",
    "force_flush",
    "init",
    "shutdown",
    "trace_context",
]

logger = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_INITIALIZED = False
_TRACER_PROVIDER: Any = None
_TRACER_OWNED = False
_ATTACHED_PROCESSORS: list[SpanProcessor] = []
_SHUTDOWN_TRACER_PROVIDER: Any = None
_SHUTDOWN_LOGGER_PROVIDER: Any = None
_SHUTDOWN_METER_PROVIDER: Any = None
_METER_PROVIDER: Any = None
_LOGGER_PROVIDER: Any = None
_GENAI_PATCHES: list[tuple[Any, str, Any]] = []
_ATEXIT_REGISTERED = False

_LOONGSUITE_GENAI_MODULES = (
    "opentelemetry.util.genai._configuration",
    "opentelemetry.util.genai.utils",
    "opentelemetry.util.genai.span_utils",
    "opentelemetry.util.genai.extended_span_utils",
    "opentelemetry.util.genai._multimodal_processing",
    "opentelemetry.util.genai.extended_memory.memory_utils",
)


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


def _apply_adk_capture_policy(capture_content: bool) -> None:
    """Configure Google ADK native telemetry content capture in-memory without mutating os.environ."""
    try:
        adk_ctx: Any = importlib.import_module("google.adk.telemetry.context")
    except Exception:
        return
    enum_cls = getattr(adk_ctx, "ContentCapturingMode", None)
    if enum_cls is not None:
        adk_mode = enum_cls.SPAN_ONLY if capture_content else enum_cls.NO_CONTENT
        if hasattr(adk_ctx, "_read_content_capturing_mode"):
            _GENAI_PATCHES.append((adk_ctx, "_read_content_capturing_mode", adk_ctx._read_content_capturing_mode))
            adk_ctx._read_content_capturing_mode = lambda _m=adk_mode: _m
    if hasattr(adk_ctx, "_read_add_content_to_legacy_spans"):
        _GENAI_PATCHES.append((adk_ctx, "_read_add_content_to_legacy_spans", adk_ctx._read_add_content_to_legacy_spans))
        adk_ctx._read_add_content_to_legacy_spans = lambda _c=bool(capture_content): _c


def _apply_loongsuite_capture_policy(capture_content: bool) -> None:
    """Configure LoongSuite and Google ADK content capture in-memory without mutating os.environ."""
    _apply_adk_capture_policy(capture_content)
    try:
        from opentelemetry.util.genai.types import ContentCapturingMode
    except Exception:
        return
    mode = ContentCapturingMode.SPAN_ONLY if capture_content else ContentCapturingMode.NO_CONTENT

    def _always_experimental() -> bool:
        return True

    def _fixed_mode() -> Any:
        return mode

    for mod_name in _LOONGSUITE_GENAI_MODULES:
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for attr, replacement in (
            ("is_experimental_mode", _always_experimental),
            ("get_content_capturing_mode", _fixed_mode),
        ):
            if hasattr(mod, attr):
                _GENAI_PATCHES.append((mod, attr, getattr(mod, attr)))
                setattr(mod, attr, replacement)


def _restore_loongsuite_capture_policy() -> None:
    while _GENAI_PATCHES:
        mod, attr, orig = _GENAI_PATCHES.pop()
        try:
            setattr(mod, attr, orig)
        except Exception:
            pass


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


_SUPPORTED_INSTRUMENTORS = frozenset(
    {"google_adk", "langchain", "langgraph", "litellm", "agentscope", "dashscope", "crewai", "qwen_agent"}
)


def _disabled_instrumentors() -> set[str]:
    raw = os.environ.get("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", "")
    return {tok.strip().lower().replace("-", "_") for tok in raw.split(",") if tok.strip()}


def _as_nonneg_int(val: Any) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val if val >= 0 else None


def _cache_from_usage_dict(usage: Any) -> tuple[int | None, int | None]:
    if not isinstance(usage, Mapping):
        return None, None
    details = (
        usage.get("prompt_tokens_details") or usage.get("input_token_details") or usage.get("input_tokens_details")
    )
    if not isinstance(details, Mapping):
        return None, None
    read = _as_nonneg_int(details.get("cached_tokens"))
    if read is None:
        read = _as_nonneg_int(details.get("cache_read"))
    write = _as_nonneg_int(details.get("cache_creation_tokens"))
    if write is None:
        write = _as_nonneg_int(details.get("cache_creation"))
    return read, write


def _cache_from_generations(gens: Any) -> tuple[int | None, int | None]:
    if not isinstance(gens, list):
        return None, None
    for group in gens:
        for gen in group if isinstance(group, list) else ():
            msg = gen.get("message") if isinstance(gen, Mapping) else getattr(gen, "message", None)
            meta = getattr(msg, "usage_metadata", None)
            if meta is None and isinstance(msg, Mapping):
                meta = msg.get("usage_metadata") or (msg.get("kwargs") or {}).get("usage_metadata")
            read, write = _cache_from_usage_dict(meta)
            if read is not None or write is not None:
                return read, write
    return None, None


def _extract_langchain_cache_tokens(run: Any) -> tuple[int | None, int | None]:
    outputs = getattr(run, "outputs", None)
    if not isinstance(outputs, Mapping):
        return None, None
    llm_out = outputs.get("llm_output")
    if isinstance(llm_out, Mapping):
        for key in ("token_usage", "usage"):
            read, write = _cache_from_usage_dict(llm_out.get(key))
            if read is not None or write is not None:
                return read, write
    return _cache_from_generations(outputs.get("generations"))


def _patch_langchain_cache_tokens() -> None:
    """Backfill cache_read/cache_write tokens on LoongSuite LangChain/LangGraph LLM spans."""
    try:
        from opentelemetry.instrumentation.langchain.internal._tracer import LoongsuiteTracer
    except Exception:
        return
    if getattr(LoongsuiteTracer._on_llm_end, "_bkm_cache_patched", False):
        return
    orig_on_llm_end = LoongsuiteTracer._on_llm_end

    def _wrapped_on_llm_end(self: Any, run: Any) -> Any:
        try:
            with self._lock:
                rd = self._runs.get(run.id)
            if rd is not None and getattr(rd, "run_kind", None) == "llm":
                read, write = _extract_langchain_cache_tokens(run)
                if read is not None and getattr(rd.invocation, "usage_cache_read_input_tokens", None) is None:
                    rd.invocation.usage_cache_read_input_tokens = read
                if write is not None and getattr(rd.invocation, "usage_cache_creation_input_tokens", None) is None:
                    rd.invocation.usage_cache_creation_input_tokens = write
        except Exception as exc:
            logger.debug("LangChain cache token backfill failed open: %s", exc)
        return orig_on_llm_end(self, run)

    _wrapped_on_llm_end._bkm_cache_patched = True  # type: ignore[attr-defined]
    _GENAI_PATCHES.append((LoongsuiteTracer, "_on_llm_end", orig_on_llm_end))
    LoongsuiteTracer._on_llm_end = _wrapped_on_llm_end


def _activate_instrumentors() -> list[str]:
    """Discover and activate installed supported OpenTelemetry/LoongSuite instrumentors safely."""
    activated: list[str] = []
    try:
        discovered = list(entry_points(group="opentelemetry_instrumentor"))
    except Exception as exc:
        logger.debug("Failed to discover opentelemetry_instrumentor entry points: %s", exc)
        return activated

    disabled = _disabled_instrumentors()
    for ep in discovered:
        try:
            norm_name = ep.name.strip().lower().replace("-", "_")
            if norm_name not in _SUPPORTED_INSTRUMENTORS or norm_name in disabled:
                continue
            if norm_name == "google_adk" and _has_native_google_adk_otel():
                continue
            inst = ep.load()()
            if not getattr(inst, "is_instrumented_by_opentelemetry", False):
                inst.instrument()
            if getattr(inst, "is_instrumented_by_opentelemetry", False):
                activated.append(ep.name)
                if norm_name == "langchain":
                    _patch_langchain_cache_tokens()
        except Exception as exc:
            logger.debug("Skipped instrumentor %s: %s", getattr(ep, "name", ep), exc)
    return activated


_TRACES_KEYS = frozenset({"enabled", "exporter"})
_TRACE_EXPORTER_KEYS = frozenset({"capture_content", "max_content_length", "max_export_batch_size"})
_SIGNAL_KEYS = frozenset({"enabled"})


def _warn_unknown_keys(section: str, cfg: Mapping[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(cfg.keys()) - allowed)
    if unknown:
        logger.warning("Unknown key(s) in %s config ignored: %s", section, ", ".join(unknown))


def _parse_bool_flag(section: str, cfg: Mapping[str, Any], key: str, default: bool = True) -> bool:
    if key not in cfg or cfg[key] is None:
        return default
    val = cfg[key]
    if isinstance(val, bool):
        return val
    logger.warning("Expected bool for %s.%s, got %s; using default %s.", section, key, type(val).__name__, default)
    return default


def _parse_signal_enabled(section: str, cfg: Mapping[str, Any] | None, allowed: frozenset[str]) -> bool:
    if cfg is None:
        return True
    if not isinstance(cfg, Mapping):
        logger.warning("Expected mapping for %s config, got %s; using default.", section, type(cfg).__name__)
        return True
    _warn_unknown_keys(section, cfg, allowed)
    return _parse_bool_flag(section, cfg, "enabled", True)


def _positive_int(section: str, key: str, val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return val
    logger.warning("Expected positive int for %s.%s, got %r; ignoring.", section, key, val)
    return None


def _parse_trace_exporter_cfg(traces: Mapping[str, Any] | None) -> tuple[bool, int | None, int | None]:
    exp = traces.get("exporter") if isinstance(traces, Mapping) else None
    if exp is None:
        return True, None, None
    if not isinstance(exp, Mapping):
        logger.warning("Expected mapping for traces.exporter, got %s; using defaults.", type(exp).__name__)
        return True, None, None
    _warn_unknown_keys("traces.exporter", exp, _TRACE_EXPORTER_KEYS)
    return (
        _parse_bool_flag("traces.exporter", exp, "capture_content", True),
        _positive_int("traces.exporter", "max_content_length", exp.get("max_content_length")),
        _positive_int("traces.exporter", "max_export_batch_size", exp.get("max_export_batch_size")),
    )


def _build_trace_processors(
    explicit_ep: str | None,
    explicit_key: str | None,
    headers: Mapping[str, str] | str | None,
    *,
    need_export: bool,
    capture_content: bool,
    max_content_length: int | None,
    max_export_batch_size: int | None,
) -> list[SpanProcessor]:
    procs: list[SpanProcessor] = [
        BaggageSpanProcessor(_default_baggage_predicate),
        _ContextAttributesSpanProcessor(),
    ]
    if need_export:
        span_exporter = _build_otlp_exporter(endpoint=explicit_ep, api_key=explicit_key, headers=headers)
        wrapped = BkGenAiSpanExporter(
            span_exporter, capture_content=capture_content, max_content_length=max_content_length
        )
        bsp_kwargs: dict[str, Any] = (
            {"max_export_batch_size": max_export_batch_size} if max_export_batch_size is not None else {}
        )
        procs.append(BatchSpanProcessor(wrapped, **bsp_kwargs))
    return procs


def _setup_traces(
    resource: Resource,
    explicit_ep: str | None,
    explicit_key: str | None,
    headers: Mapping[str, str] | str | None,
    *,
    capture_content: bool,
    max_content_length: int | None,
    max_export_batch_size: int | None,
) -> tuple[Any, bool, list[SpanProcessor]]:
    existing_tp = trace.get_tracer_provider()
    is_proxy = isinstance(existing_tp, trace.ProxyTracerProvider)
    if not is_proxy and not callable(getattr(existing_tp, "add_span_processor", None)):
        logger.warning(
            "Detected existing non-SDK TracerProvider (%s); skipping trace setup.", type(existing_tp).__name__
        )
        return None, False, []

    explicit_export = explicit_ep is not None or explicit_key is not None or headers is not None
    procs: list[SpanProcessor] = []
    try:
        procs = _build_trace_processors(
            explicit_ep,
            explicit_key,
            headers,
            need_export=is_proxy or explicit_export,
            capture_content=capture_content,
            max_content_length=max_content_length,
            max_export_batch_size=max_export_batch_size,
        )
        if is_proxy:
            tp = TracerProvider(resource=resource)
            for proc in procs:
                tp.add_span_processor(proc)
            trace.set_tracer_provider(tp)
            return tp, True, procs
        for proc in procs:
            existing_tp.add_span_processor(proc)  # type: ignore[attr-defined]
        logger.info("Detected existing OpenTelemetry TracerProvider; attached bkm-llm-sdk span processors.")
        return existing_tp, False, procs
    except Exception as exc:
        for proc in procs:
            try:
                proc.shutdown()
            except Exception:
                pass
        logger.warning("Failed to initialize OTel TracerProvider (failing open): %s", exc)
        return None, False, []


def _setup_logs(
    resource: Resource,
    explicit_ep: str | None,
    explicit_key: str | None,
    headers: Mapping[str, str] | str | None,
) -> LoggerProvider | None:
    if type(_logs.get_logger_provider()).__name__ != "ProxyLoggerProvider":
        return None
    l_exp: Any = None
    proc: Any = None
    try:
        l_exp = _build_otlp_log_exporter(endpoint=explicit_ep, api_key=explicit_key, headers=headers)
        proc = BatchLogRecordProcessor(l_exp)
        lp = LoggerProvider(resource=resource)
        lp.add_log_record_processor(proc)
        _logs.set_logger_provider(lp)
        return lp
    except Exception as exc:
        cleanup_target = proc if proc is not None else l_exp
        if cleanup_target is not None:
            try:
                cleanup_target.shutdown()
            except Exception:
                pass
        logger.warning("Failed to initialize OTel LoggerProvider (failing open): %s", exc)
        return None


def _setup_metrics(
    resource: Resource,
    explicit_ep: str | None,
    explicit_key: str | None,
    headers: Mapping[str, str] | str | None,
) -> MeterProvider | None:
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


def _has_shutdown_provider(traces_enabled: bool, logs_enabled: bool, metrics_enabled: bool) -> bool:
    checks = (
        (traces_enabled, trace.get_tracer_provider(), _SHUTDOWN_TRACER_PROVIDER, "TracerProvider"),
        (logs_enabled, _logs.get_logger_provider(), _SHUTDOWN_LOGGER_PROVIDER, "LoggerProvider"),
        (metrics_enabled, metrics.get_meter_provider(), _SHUTDOWN_METER_PROVIDER, "MeterProvider"),
    )
    for req_enabled, current, closed, label in checks:
        if req_enabled and closed is not None and current is closed:
            logger.warning("Global OpenTelemetry %s was already shut down; use force_flush() instead.", label)
            return True
    return False


def init(
    service_name: str | None = None,
    endpoint: str | None = None,
    api_key: str | None = None,
    *,
    enabled: bool = True,
    headers: Mapping[str, str] | str | None = None,
    traces: TracesConfig | Mapping[str, Any] | None = None,
    logs: SignalConfig | Mapping[str, Any] | None = None,
    metrics: SignalConfig | Mapping[str, Any] | None = None,
) -> list[str]:
    """Initialize BlueKing Monitor OTel providers (Traces, Logs, Metrics) and auto-instrument GenAI frameworks."""
    global _INITIALIZED, _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS
    global _METER_PROVIDER, _LOGGER_PROVIDER, _ATEXIT_REGISTERED

    with _INIT_LOCK:
        if not enabled or _INITIALIZED:
            return []

        traces_enabled = _parse_signal_enabled("traces", traces, _TRACES_KEYS)
        logs_enabled = _parse_signal_enabled("logs", logs, _SIGNAL_KEYS)
        metrics_enabled = _parse_signal_enabled("metrics", metrics, _SIGNAL_KEYS)
        if not (traces_enabled or logs_enabled or metrics_enabled):
            return []
        if _has_shutdown_provider(traces_enabled, logs_enabled, metrics_enabled):
            return []

        capture_content, content_limit, batch_size = _parse_trace_exporter_cfg(traces)
        explicit_ep = _clean_str(endpoint)
        explicit_key = _clean_str(api_key)
        resource = _build_resource(_clean_str(service_name))

        _apply_loongsuite_capture_policy(capture_content)
        _decorators._set_runtime_config(capture_content=capture_content, max_capture_chars=content_limit)

        if traces_enabled:
            _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS = _setup_traces(
                resource,
                explicit_ep,
                explicit_key,
                headers,
                capture_content=capture_content,
                max_content_length=content_limit,
                max_export_batch_size=batch_size,
            )
        if logs_enabled:
            _LOGGER_PROVIDER = _setup_logs(resource, explicit_ep, explicit_key, headers)
        if metrics_enabled:
            _METER_PROVIDER = _setup_metrics(resource, explicit_ep, explicit_key, headers)

        _INITIALIZED = True
        if not _ATEXIT_REGISTERED:
            atexit.register(shutdown)
            _ATEXIT_REGISTERED = True

        return _activate_instrumentors()


def force_flush(timeout_millis: int = 30000) -> bool:
    """Flush buffered spans, logs, and metrics without shutting down providers."""
    with _INIT_LOCK:
        tp, tp_owned, procs = _TRACER_PROVIDER, _TRACER_OWNED, list(_ATTACHED_PROCESSORS)
        mp, lp = _METER_PROVIDER, _LOGGER_PROVIDER

    ok = True
    targets: list[Any] = ([tp] if tp_owned else procs) if tp is not None else []
    for extra in (lp, mp):
        if extra is not None:
            targets.append(extra)
    for target in targets:
        try:
            if target.force_flush(timeout_millis) is False:
                ok = False
        except Exception as exc:
            logger.debug("Failed to force flush %s: %s", target, exc)
            ok = False
    return ok


def shutdown() -> None:
    """Flush and shut down SDK-managed tracing, logs, and metrics resources without closing host providers."""
    global _INITIALIZED, _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS
    global _SHUTDOWN_TRACER_PROVIDER, _SHUTDOWN_LOGGER_PROVIDER, _SHUTDOWN_METER_PROVIDER
    global _METER_PROVIDER, _LOGGER_PROVIDER

    with _INIT_LOCK:
        tp, tp_owned, procs = _TRACER_PROVIDER, _TRACER_OWNED, list(_ATTACHED_PROCESSORS)
        mp, lp = _METER_PROVIDER, _LOGGER_PROVIDER
        _INITIALIZED = False
        _TRACER_PROVIDER, _TRACER_OWNED, _ATTACHED_PROCESSORS = None, False, []
        _METER_PROVIDER, _LOGGER_PROVIDER = None, None
        if tp is not None and tp_owned:
            _SHUTDOWN_TRACER_PROVIDER = tp
        if lp is not None:
            _SHUTDOWN_LOGGER_PROVIDER = lp
        if mp is not None:
            _SHUTDOWN_METER_PROVIDER = mp
        _restore_loongsuite_capture_policy()
        _decorators._reset_runtime_config()

    targets: list[Any] = ([tp] if tp_owned else procs) if tp is not None else []
    for extra in (lp, mp):
        if extra is not None:
            targets.append(extra)
    for target in targets:
        try:
            target.shutdown()
        except Exception as exc:
            logger.debug("Failed to shut down %s: %s", target, exc)
