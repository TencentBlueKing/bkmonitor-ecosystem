"""Core initialization and auto-instrumentation loader for bkmonitor-llm-sdk."""

from __future__ import annotations

import atexit
import importlib.util
import logging
import math
import os
import sys
import threading
import warnings
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.metadata import entry_points
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from opentelemetry import _logs, baggage, metrics, trace
from opentelemetry import context as otel_context
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor

try:
    from opentelemetry.sdk._logs import LogRecordLimits as _LogRecordLimits
except ImportError:  # opentelemetry-sdk < 1.44.0
    _LogRecordLimits = None  # type: ignore[assignment,misc]
from opentelemetry.sdk._logs.export import (
    BatchLogRecordProcessor,
    LogRecordExporter,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.util.re import parse_env_headers

from . import decorators as _decorators
from .decorators._state import (
    _CONTEXT_ATTRIBUTES_KEY,
    IdentityValue,
    _clean_identity_str,
    _merge_context_attributes,
    _sanitize_context_attributes,
)
from .normalizer import BkGenAiSpanExporter

logger = logging.getLogger(__name__)

_INIT_LOCK = threading.Lock()
_DEFAULT_TRACER_PROVIDER: Any = None
_PROVIDER_OWNED = False
_ATTACHED_PROCESSORS: list[SpanProcessor] = []
_ACTIVE_HOST_PROXY: _SwappableSpanProcessor | None = None
_HOST_PROXIES: weakref.WeakKeyDictionary[object, _SwappableSpanProcessor] = (
    weakref.WeakKeyDictionary()
)
_SHUTDOWN_PROVIDERS: weakref.WeakSet[object] = weakref.WeakSet()

_DEFAULT_METER_PROVIDER: Any = None
_METER_PROVIDER_OWNED = False
_SHUTDOWN_METER_PROVIDERS: weakref.WeakSet[object] = weakref.WeakSet()

_DEFAULT_LOGGER_PROVIDER: Any = None
_LOGGER_PROVIDER_OWNED = False
_ATTACHED_LOG_PROCESSORS: list[LogRecordProcessor] = []
_ACTIVE_HOST_LOG_PROXY: _SwappableLogRecordProcessor | None = None
_HOST_LOG_PROXIES: weakref.WeakKeyDictionary[object, _SwappableLogRecordProcessor] = (
    weakref.WeakKeyDictionary()
)
_SHUTDOWN_LOGGER_PROVIDERS: weakref.WeakSet[object] = weakref.WeakSet()
_ATTACHED_LOGGING_HANDLERS: list[tuple[logging.Logger, logging.Handler]] = []

_ATEXIT_REGISTERED = False
_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536
_DEFAULT_METRIC_EXPORT_INTERVAL_MS = 60000
_MAX_TIMEOUT_SEC = threading.TIMEOUT_MAX
_OTEL_INTERNAL_LOG_PREFIXES = (
    "opentelemetry",
    "urllib3",
    "requests",
    "charset_normalizer",
    "http.client",
    "grpc",
    "bkm_llm_sdk",
)
_KNOWN_HTTP_SIGNAL_SUFFIXES = ("/v1/traces", "/v1/metrics", "/v1/logs")


class _OtelInternalLogFilter(logging.Filter):
    """Drop internal OTel/HTTP/SDK and suppressed-context logs to prevent export loops."""

    def filter(self, record: logging.LogRecord) -> bool:
        if otel_context.get_value(_SUPPRESS_INSTRUMENTATION_KEY):
            return False
        name = record.name or ""
        return not any(
            name == prefix or name.startswith(f"{prefix}.")
            for prefix in _OTEL_INTERNAL_LOG_PREFIXES
        )


class _SwappableSpanProcessor(SpanProcessor):
    """Single removable SpanProcessor slot attached to a host TracerProvider."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processors: tuple[SpanProcessor, ...] = ()

    def swap(
        self, new_processors: tuple[SpanProcessor, ...]
    ) -> tuple[SpanProcessor, ...]:
        with self._lock:
            old = self._processors
            self._processors = new_processors
            return old

    def on_start(self, span: object, parent_context: object = None) -> None:
        for proc in self._processors:
            proc.on_start(span, parent_context=parent_context)  # type: ignore[arg-type]

    def on_end(self, span: object) -> None:
        for proc in self._processors:
            proc.on_end(span)  # type: ignore[arg-type]

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        _decorators._drain_deferred_finalizers()
        with self._lock:
            procs = self._processors
        ok = True
        for proc in procs:
            try:
                if proc.force_flush(timeout_millis) is False:
                    ok = False
            except Exception as exc:
                logger.debug(
                    "Failed to flush attached span processor %s: %s", proc, exc
                )
                ok = False
        return ok

    def shutdown(self) -> None:
        for proc in self.swap(()):
            try:
                proc.shutdown()
            except Exception as exc:
                logger.debug(
                    "Failed to shut down attached span processor %s: %s", proc, exc
                )


class _SwappableLogRecordProcessor(LogRecordProcessor):
    """Single removable LogRecordProcessor slot attached to a host LoggerProvider."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processors: tuple[LogRecordProcessor, ...] = ()

    def swap(
        self, new_processors: tuple[LogRecordProcessor, ...]
    ) -> tuple[LogRecordProcessor, ...]:
        with self._lock:
            old = self._processors
            self._processors = new_processors
            return old

    def on_emit(self, log_record: Any) -> None:
        for proc in self._processors:
            proc.on_emit(log_record)

    def enabled(self, **kwargs: Any) -> bool:
        procs = self._processors
        if not procs:
            return False
        return any(proc.enabled(**kwargs) for proc in procs)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        with self._lock:
            procs = self._processors
        ok = True
        for proc in procs:
            try:
                if proc.force_flush(timeout_millis) is False:
                    ok = False
            except Exception as exc:
                logger.debug(
                    "Failed to flush attached log processor %s: %s", proc, exc
                )
                ok = False
        return ok

    def shutdown(self) -> None:
        for proc in self.swap(()):
            try:
                proc.shutdown()
            except Exception as exc:
                logger.debug(
                    "Failed to shut down attached log processor %s: %s", proc, exc
                )


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (
        key.startswith("gen_ai.") or key in {"user.id", "session.id"}
    )


def _is_truthy(value: str | None, *, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _clean_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _infer_protocol_from_endpoint(endpoint: str | None) -> str:
    cleaned = _clean_str(endpoint)
    if not cleaned:
        return "http/protobuf"
    candidate = cleaned if "://" in cleaned else f"http://{cleaned}"
    try:
        parts = urlsplit(candidate)
        if parts.scheme.lower() in {"grpc", "grpcs"} or parts.port == 4317:
            return "grpc"
    except ValueError:
        pass
    return "http/protobuf"


def _safe_log_val(raw: object) -> object:
    """Summarize oversized ints or strings so logging never hits CPython's 4300-digit int limit."""
    if isinstance(raw, int) and not isinstance(raw, bool) and raw.bit_length() > 1024:
        return f"<int bit_length={raw.bit_length()}>"
    if isinstance(raw, str) and len(raw) > 256:
        return f"{raw[:256]}...<len={len(raw)}>"
    return raw


def _parse_positive_int(raw: object, *, name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        try:
            val = int(raw)
        except (ValueError, OverflowError):
            logger.warning(
                "Invalid %s=%r; expected positive integer, ignoring.",
                name,
                _safe_log_val(raw),
            )
            return None
    elif isinstance(raw, int) and not isinstance(raw, bool):
        val = raw
    else:
        logger.warning(
            "Invalid %s=%r; expected positive integer, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    if val <= 0 or val > sys.maxsize:
        logger.warning(
            "Invalid %s=%r; must be in 1..%d, ignoring.",
            name,
            _safe_log_val(raw),
            sys.maxsize,
        )
        return None
    return val


def _parse_positive_number(
    raw: object,
    *,
    name: str,
    scale_to_sec: float = 1.0,
) -> int | float | None:
    if raw is None:
        return None
    val: int | float
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        try:
            val = int(raw)
        except ValueError:
            try:
                val = float(raw)
            except ValueError:
                logger.warning(
                    "Invalid %s=%r; expected positive number, ignoring.",
                    name,
                    _safe_log_val(raw),
                )
                return None
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = raw
    else:
        logger.warning(
            "Invalid %s=%r; expected positive number, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    try:
        is_valid = (
            math.isfinite(val) and val > 0 and (val * scale_to_sec) <= _MAX_TIMEOUT_SEC
        )
    except OverflowError:
        is_valid = False
    if not is_valid:
        logger.warning(
            "Invalid %s=%r; must be a finite positive number within timeout bounds, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    return val


def _parse_attr_length_env(env_key: str, *, unset_value: int) -> int | None:
    raw = os.environ.get(env_key)
    if raw is None or not raw.strip():
        return None
    if raw.strip().lower() == "unset":
        return unset_value
    return _parse_positive_int(raw, name=env_key)


def _resolve_attr_length_limit(explicit_max_attr_len: int | None) -> int:
    if explicit_max_attr_len is not None:
        return explicit_max_attr_len
    for env_key in (
        "BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH",
        "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
    ):
        parsed = _parse_attr_length_env(env_key, unset_value=SpanLimits.UNSET)
        if parsed is not None:
            return parsed
    return _DEFAULT_MAX_ATTRIBUTE_LENGTH


def _resolve_log_record_limits() -> Any:
    if _LogRecordLimits is None:
        return None
    global_len = _parse_attr_length_env(
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        unset_value=_LogRecordLimits.UNSET,
    )
    if global_len is None:
        global_len = _LogRecordLimits.UNSET
    log_len = _parse_attr_length_env(
        "OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        unset_value=_LogRecordLimits.UNSET,
    )
    if log_len is None:
        log_len = global_len
    return _LogRecordLimits(
        max_attribute_length=global_len,
        max_log_record_attribute_length=log_len,
    )


def _configure_default_env(
    capture_content: bool,
    *,
    explicit_capture: bool = False,
    enable_logs: bool = False,
) -> None:
    """Set LoongSuite GenAI defaults without overriding user-provided environment variables."""
    raw_opt_in = os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "")
    tokens = [tok.strip() for tok in raw_opt_in.split(",") if tok.strip()]
    if not any(tok == "gen_ai_latest_experimental" for tok in tokens):
        tokens.append("gen_ai_latest_experimental")
    os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = ",".join(tokens)
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    capture_val = "SPAN_ONLY" if capture_content else "NO_CONTENT"
    if explicit_capture or not _clean_str(
        os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
    ):
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = capture_val
    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT", "false")
    current_logs_exporter = _clean_str(os.environ.get("OTEL_LOGS_EXPORTER"))
    if enable_logs:
        if not current_logs_exporter or current_logs_exporter.lower() == "none":
            os.environ["OTEL_LOGS_EXPORTER"] = "otlp"
    elif not current_logs_exporter:
        os.environ["OTEL_LOGS_EXPORTER"] = "none"
    os.environ.setdefault("OTEL_EXPORTER_OTLP_COMPRESSION", "gzip")


def _resolve_headers(
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    *,
    explicit_api_key: bool = False,
    lowercase_keys: bool = False,
    signal: str = "TRACES",
) -> dict[str, str] | None:
    merged: dict[str, str] = {}
    key_map: dict[str, str] = {}

    def _merge_layer(raw: Mapping[str, str] | str | None) -> set[str]:
        layer_keys: set[str] = set()
        if raw is None:
            return layer_keys
        items: Iterable[tuple[str, str]]
        if isinstance(raw, str):
            if not _clean_str(raw):
                return layer_keys
            items = parse_env_headers(raw, liberal=True).items()
        elif isinstance(raw, Mapping):
            items = ((str(k), str(v)) for k, v in raw.items())
        else:
            return layer_keys

        for raw_k, raw_v in items:
            k_str = raw_k.strip()
            if not k_str:
                continue
            lk = k_str.lower()
            prev_k = key_map.get(lk)
            if prev_k is not None and prev_k != k_str:
                merged.pop(prev_k, None)
            key_map[lk] = k_str
            merged[k_str] = raw_v
            layer_keys.add(lk)
        return layer_keys

    _merge_layer(os.environ.get("OTEL_EXPORTER_OTLP_HEADERS"))
    _merge_layer(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_HEADERS"))
    _merge_layer(os.environ.get("BKMONITOR_LLM_HEADERS"))
    explicit_keys = _merge_layer(headers)

    cleaned_key = _clean_str(api_key)
    if cleaned_key:
        if explicit_api_key and "x-bk-token" not in explicit_keys:
            _merge_layer({"x-bk-token": cleaned_key})
        elif "x-bk-token" not in key_map:
            _merge_layer({"x-bk-token": cleaned_key})

    if not merged:
        return None
    if lowercase_keys:
        return {k.lower(): v for k, v in merged.items()}
    return merged


def _append_http_signal_path(endpoint: str, signal_path: str) -> str:
    candidate = endpoint if "://" in endpoint else f"http://{endpoint}"
    parts = urlsplit(candidate)
    path = parts.path.rstrip("/")
    for suffix in _KNOWN_HTTP_SIGNAL_SUFFIXES:
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    normalized_suffix = signal_path if signal_path.startswith("/") else f"/{signal_path}"
    new_path = f"{path}{normalized_suffix}" if path else normalized_suffix
    return urlunsplit(
        (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
    )


def _append_http_traces_path(endpoint: str) -> str:
    return _append_http_signal_path(endpoint, "/v1/traces")


def _resolve_grpc_endpoint_and_insecure(
    endpoint: str, *, signal: str = "TRACES"
) -> tuple[str, bool | None]:
    has_scheme = "://" in endpoint
    parts = urlsplit(endpoint if has_scheme else f"http://{endpoint}")
    scheme = parts.scheme.lower()
    if has_scheme and scheme in {"grpc", "grpcs"}:
        normalized = parts.netloc + (parts.path if parts.path and parts.path != "/" else "")
        default_insecure: bool | None = scheme == "grpc"
    elif has_scheme and scheme in {"http", "https"}:
        normalized = endpoint
        default_insecure = scheme == "http"
    else:
        normalized = endpoint
        default_insecure = True

    if (
        _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_INSECURE")) is not None
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_INSECURE")) is not None
    ):
        return normalized, None
    if (
        _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_CERTIFICATE")) is not None
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_CERTIFICATE")) is not None
    ):
        return normalized, False
    return normalized, default_insecure


@contextmanager
def _scrub_invalid_otel_env(
    *, endpoint_omitted: bool, proto: str, signal: str = "TRACES"
) -> Iterator[None]:
    """Temporarily hide blank endpoint / non-float gRPC timeout env vars from OTel exporter constructors."""
    saved: dict[str, str] = {}
    try:
        if endpoint_omitted:
            for key in (
                f"OTEL_EXPORTER_OTLP_{signal}_ENDPOINT",
                "OTEL_EXPORTER_OTLP_ENDPOINT",
            ):
                raw = os.environ.get(key)
                if raw is not None and not raw.strip():
                    saved[key] = os.environ.pop(key)
        if proto == "grpc":
            for t_key in (
                f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT",
                "OTEL_EXPORTER_OTLP_TIMEOUT",
            ):
                raw_t = os.environ.get(t_key)
                if raw_t is not None:
                    try:
                        float(raw_t)
                    except ValueError:
                        saved[t_key] = os.environ.pop(t_key)
        yield
    finally:
        for key, val in saved.items():
            os.environ[key] = val


def _build_otlp_signal_exporter(
    *,
    signal: str,
    signal_path: str,
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    explicit_api_key: bool = False,
    preserve_endpoint_path: bool = False,
    timeout: float | None = None,
) -> Any:
    proto = protocol.strip().lower()
    resolved_headers = _resolve_headers(
        api_key=api_key,
        headers=headers,
        explicit_api_key=explicit_api_key,
        lowercase_keys=(proto == "grpc"),
        signal=signal,
    )
    comp_name = (
        _clean_str(compression)
        or _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_COMPRESSION"))
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_COMPRESSION"))
        or "gzip"
    ).lower()
    resolved_timeout = _parse_positive_number(timeout, name="timeout")
    if resolved_timeout is None:
        resolved_timeout = _parse_positive_number(
            os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT"),
            name=f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT",
        )
    if resolved_timeout is None:
        resolved_timeout = _parse_positive_number(
            os.environ.get("OTEL_EXPORTER_OTLP_TIMEOUT"),
            name="OTEL_EXPORTER_OTLP_TIMEOUT",
        )
    if resolved_timeout is None:
        resolved_timeout = 10.0

    with _scrub_invalid_otel_env(
        endpoint_omitted=not bool(endpoint), proto=proto, signal=signal
    ):
        if proto == "grpc":
            import grpc

            grpc_cls: Any
            if signal == "TRACES":
                from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                    OTLPSpanExporter as GrpcTraceExporter,
                )

                grpc_cls = GrpcTraceExporter
            elif signal == "METRICS":
                from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
                    OTLPMetricExporter as GrpcMetricExporter,
                )

                grpc_cls = GrpcMetricExporter
            else:
                from opentelemetry.exporter.otlp.proto.grpc._log_exporter import (
                    OTLPLogExporter as GrpcLogExporter,
                )

                grpc_cls = GrpcLogExporter

            grpc_comp_map = {
                "gzip": grpc.Compression.Gzip,
                "deflate": grpc.Compression.Deflate,
                "none": grpc.Compression.NoCompression,
            }
            grpc_kwargs: dict[str, Any] = {
                "compression": grpc_comp_map.get(comp_name, grpc.Compression.Gzip),
                "timeout": float(resolved_timeout),
            }
            if endpoint:
                grpc_ep, grpc_insecure = _resolve_grpc_endpoint_and_insecure(
                    endpoint, signal=signal
                )
                grpc_kwargs["endpoint"] = grpc_ep
                if grpc_insecure is not None:
                    grpc_kwargs["insecure"] = grpc_insecure
            if resolved_headers:
                grpc_kwargs["headers"] = resolved_headers
            return grpc_cls(**grpc_kwargs)

        from opentelemetry.exporter.otlp.proto.http import Compression

        http_cls: Any
        if signal == "TRACES":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter as HttpTraceExporter,
            )

            http_cls = HttpTraceExporter
        elif signal == "METRICS":
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
                OTLPMetricExporter as HttpMetricExporter,
            )

            http_cls = HttpMetricExporter
        else:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import (
                OTLPLogExporter as HttpLogExporter,
            )

            http_cls = HttpLogExporter

        http_comp_map = {
            "gzip": Compression.Gzip,
            "deflate": Compression.Deflate,
            "none": Compression.NoCompression,
        }
        http_kwargs: dict[str, Any] = {
            "compression": http_comp_map.get(comp_name, Compression.Gzip),
            "timeout": float(resolved_timeout),
        }
        if endpoint:
            http_ep = endpoint if "://" in endpoint else f"http://{endpoint}"
            http_kwargs["endpoint"] = (
                http_ep
                if preserve_endpoint_path
                else _append_http_signal_path(http_ep, signal_path)
            )
        if resolved_headers:
            http_kwargs["headers"] = resolved_headers
        return http_cls(**http_kwargs)


def _build_otlp_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_traces_endpoint: bool = False,
    timeout: float | None = None,
) -> SpanExporter:
    return _build_otlp_signal_exporter(
        signal="TRACES",
        signal_path="/v1/traces",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_traces_endpoint,
        timeout=timeout,
    )


def _build_otlp_metric_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_metrics_endpoint: bool = False,
    timeout: float | None = None,
) -> MetricExporter:
    return _build_otlp_signal_exporter(
        signal="METRICS",
        signal_path="/v1/metrics",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_metrics_endpoint,
        timeout=timeout,
    )


def _build_otlp_log_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_logs_endpoint: bool = False,
    timeout: float | None = None,
) -> LogRecordExporter:
    return _build_otlp_signal_exporter(
        signal="LOGS",
        signal_path="/v1/logs",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_logs_endpoint,
        timeout=timeout,
    )


def _build_resource(explicit_app_name: str | None) -> Resource:
    if explicit_app_name:
        return Resource.create({"service.name": explicit_app_name})
    resource = Resource.create()
    raw_svc = resource.attributes.get("service.name")
    existing_svc = _clean_str(str(raw_svc)) if raw_svc is not None else None
    if (
        not existing_svc
        or existing_svc == "unknown_service"
        or existing_svc.startswith("unknown_service:")
    ):
        return Resource.create({"service.name": "bkmonitor-llm-agent"})
    return resource


def _has_native_google_adk_otel() -> bool:
    if "google.adk.telemetry" in sys.modules:
        return sys.modules["google.adk.telemetry"] is not None
    try:
        return importlib.util.find_spec("google.adk.telemetry") is not None
    except Exception as exc:
        logger.debug("Failed to probe google.adk.telemetry spec: %s", exc)
        return False


def _activate_instrumentors(
    instrumentors: Iterable[str] | None = None,
    disabled_instrumentors: Iterable[str] | None = None,
) -> list[str]:
    """Discover and activate installed OpenTelemetry/LoongSuite instrumentors safely."""
    allow = (
        {str(name).strip().lower() for name in instrumentors}
        if instrumentors is not None
        else None
    )
    deny = {str(name).strip().lower() for name in (disabled_instrumentors or ())}
    activated: list[str] = []

    try:
        discovered = list(entry_points(group="opentelemetry_instrumentor"))
    except Exception as exc:
        logger.debug(
            "Failed to discover opentelemetry_instrumentor entry points: %s", exc
        )
        return activated

    for ep in discovered:
        try:
            ep_name = ep.name.strip().lower()
            if allow is not None and ep_name not in allow:
                continue
            if ep_name in deny:
                continue
            if (
                allow is None
                and ep_name in {"google-adk", "google_adk"}
                and _has_native_google_adk_otel()
            ):
                logger.debug(
                    "Skipping %s instrumentor: native google.adk.telemetry OTel is present (avoids duplicate spans).",
                    ep.name,
                )
                continue
            inst_cls = ep.load()
            inst = inst_cls()
            if not getattr(inst, "is_instrumented_by_opentelemetry", False):
                inst.instrument()
            activated.append(ep.name)
        except Exception as exc:
            logger.debug("Skipped instrumentor %s: %s", getattr(ep, "name", ep), exc)

    return activated


def _resolve_signal_endpoint_and_protocol(
    *,
    raw_explicit_ep: str | None,
    raw_signal_ep: str | None,
    raw_general_ep: str | None,
    explicit_protocol: str | None,
    signal: str,
) -> tuple[str | None, bool, str]:
    resolved_ep = raw_explicit_ep or raw_signal_ep or raw_general_ep
    is_signal_ep = raw_explicit_ep is None and raw_signal_ep is not None
    resolved_proto = (
        _clean_str(explicit_protocol)
        or _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_PROTOCOL"))
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL"))
        or _infer_protocol_from_endpoint(resolved_ep)
    )
    return resolved_ep, is_signal_ep, resolved_proto


def _resolve_batch_processor_kwargs(
    *,
    env_prefix: str,
    default_schedule_delay_ms: int,
    explicit_queue_size: int | None,
    explicit_batch_size: int | None,
    explicit_schedule_delay_ms: int | float | None,
    explicit_export_timeout_ms: int | float | None,
) -> dict[str, Any]:
    """Resolve and clamp batch processor settings from explicit args and OTEL_* env vars."""
    user_queue = explicit_queue_size
    if user_queue is None:
        user_queue = _parse_positive_int(
            os.environ.get(f"{env_prefix}_MAX_QUEUE_SIZE"),
            name=f"{env_prefix}_MAX_QUEUE_SIZE",
        )

    user_batch = explicit_batch_size
    if user_batch is None:
        user_batch = _parse_positive_int(
            os.environ.get(f"{env_prefix}_MAX_EXPORT_BATCH_SIZE"),
            name=f"{env_prefix}_MAX_EXPORT_BATCH_SIZE",
        )

    if user_queue is not None and user_batch is not None:
        resolved_queue_size = user_queue
        if user_batch > user_queue:
            logger.warning(
                "max_export_batch_size (%d) exceeds max_queue_size (%d); clamping max_export_batch_size to %d.",
                user_batch,
                user_queue,
                user_queue,
            )
            resolved_batch_size = user_queue
        else:
            resolved_batch_size = user_batch
    elif user_queue is not None:
        resolved_queue_size = user_queue
        resolved_batch_size = min(64, user_queue)
    elif user_batch is not None:
        resolved_batch_size = user_batch
        resolved_queue_size = max(2048, user_batch)
    else:
        resolved_queue_size = 2048
        resolved_batch_size = 64

    resolved_schedule_delay: int | float | None = explicit_schedule_delay_ms
    if resolved_schedule_delay is None:
        resolved_schedule_delay = _parse_positive_number(
            os.environ.get(f"{env_prefix}_SCHEDULE_DELAY"),
            name=f"{env_prefix}_SCHEDULE_DELAY",
            scale_to_sec=1e-3,
        )
    if resolved_schedule_delay is None:
        resolved_schedule_delay = default_schedule_delay_ms

    resolved_export_timeout: int | float | None = explicit_export_timeout_ms
    if resolved_export_timeout is None:
        resolved_export_timeout = _parse_positive_number(
            os.environ.get(f"{env_prefix}_EXPORT_TIMEOUT"),
            name=f"{env_prefix}_EXPORT_TIMEOUT",
            scale_to_sec=1e-3,
        )
    if resolved_export_timeout is None:
        resolved_export_timeout = 30000

    return {
        "max_queue_size": resolved_queue_size,
        "schedule_delay_millis": resolved_schedule_delay,
        "max_export_batch_size": resolved_batch_size,
        "export_timeout_millis": resolved_export_timeout,
    }


def _setup_metrics(
    *,
    resource_factory: Callable[[], Resource],
    raw_explicit_ep: str | None,
    raw_general_ep: str | None,
    protocol: str | None,
    resolved_api_key: str | None,
    explicit_api_key: bool,
    headers: Mapping[str, str] | str | None,
    compression: str | None,
    timeout_sec: float | None,
    explicit_export_timeout_ms: int | float | None,
    metric_exporter: Any,
    metric_export_interval_millis: int | float | None,
) -> None:
    global _DEFAULT_METER_PROVIDER, _METER_PROVIDER_OWNED

    existing_mp = metrics.get_meter_provider()
    try:
        mp_already_shutdown = existing_mp in _SHUTDOWN_METER_PROVIDERS
    except TypeError:
        mp_already_shutdown = False
    if mp_already_shutdown:
        logger.warning(
            "Global OpenTelemetry MeterProvider was already shut down; skipping Metrics setup."
        )
        return

    if type(existing_mp).__name__ != "_ProxyMeterProvider":
        logger.info(
            "Detected existing OpenTelemetry MeterProvider (%s); leaving host MeterProvider unchanged.",
            type(existing_mp).__name__,
        )
        return

    reader: MetricReader | None = None
    mp: MeterProvider | None = None
    owned_metric_exporter: MetricExporter | None = None
    try:
        if isinstance(metric_exporter, MetricReader):
            reader = metric_exporter
        else:
            if metric_exporter is None:
                raw_metrics_ep = _clean_str(
                    os.environ.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT")
                )
                m_ep, is_m_ep, m_proto = _resolve_signal_endpoint_and_protocol(
                    raw_explicit_ep=raw_explicit_ep,
                    raw_signal_ep=raw_metrics_ep,
                    raw_general_ep=raw_general_ep,
                    explicit_protocol=protocol,
                    signal="METRICS",
                )
                owned_metric_exporter = _build_otlp_metric_exporter(
                    endpoint=m_ep,
                    api_key=resolved_api_key,
                    protocol=m_proto,
                    headers=headers,
                    compression=compression,
                    explicit_api_key=explicit_api_key,
                    is_metrics_endpoint=is_m_ep,
                    timeout=timeout_sec,
                )
                built_exporter: MetricExporter = owned_metric_exporter
            else:
                built_exporter = metric_exporter

            interval_ms = _parse_positive_number(
                metric_export_interval_millis,
                name="metric_export_interval_millis",
                scale_to_sec=1e-3,
            )
            if interval_ms is None:
                interval_ms = _parse_positive_number(
                    os.environ.get("OTEL_METRIC_EXPORT_INTERVAL"),
                    name="OTEL_METRIC_EXPORT_INTERVAL",
                    scale_to_sec=1e-3,
                )
            if interval_ms is None:
                interval_ms = _DEFAULT_METRIC_EXPORT_INTERVAL_MS

            metric_timeout_ms: int | float | None = explicit_export_timeout_ms
            if metric_timeout_ms is None:
                metric_timeout_ms = _parse_positive_number(
                    os.environ.get("OTEL_METRIC_EXPORT_TIMEOUT"),
                    name="OTEL_METRIC_EXPORT_TIMEOUT",
                    scale_to_sec=1e-3,
                )
            if metric_timeout_ms is None:
                metric_timeout_ms = 30000

            reader = PeriodicExportingMetricReader(
                built_exporter,
                export_interval_millis=interval_ms,
                export_timeout_millis=metric_timeout_ms,
            )

        mp = MeterProvider(
            resource=resource_factory(),
            metric_readers=[reader],
            shutdown_on_exit=False,
        )
        metrics.set_meter_provider(mp)
        if metrics.get_meter_provider() is not mp:
            logger.warning(
                "Global OpenTelemetry MeterProvider changed concurrently during init(); "
                "aborting owned MeterProvider setup."
            )
            mp.shutdown()
            return
    except Exception:
        if mp is not None:
            try:
                mp.shutdown()
            except Exception:
                pass
        elif reader is not None:
            try:
                reader.shutdown()
            except Exception:
                pass
        elif owned_metric_exporter is not None:
            try:
                owned_metric_exporter.shutdown()
            except Exception:
                pass
        raise

    _DEFAULT_METER_PROVIDER = mp
    _METER_PROVIDER_OWNED = True


def _setup_logs(
    *,
    resource_factory: Callable[[], Resource],
    raw_explicit_ep: str | None,
    raw_general_ep: str | None,
    protocol: str | None,
    resolved_api_key: str | None,
    explicit_api_key: bool,
    headers: Mapping[str, str] | str | None,
    compression: str | None,
    timeout_sec: float | None,
    disable_batch: bool,
    explicit_queue_size: int | None,
    explicit_batch_size: int | None,
    explicit_schedule_delay_ms: int | float | None,
    explicit_export_timeout_ms: int | float | None,
    log_exporter: LogRecordExporter | None,
    attach_logging_handler: bool,
    log_level: int,
    logger_name: str | None,
) -> None:
    global \
        _DEFAULT_LOGGER_PROVIDER, \
        _LOGGER_PROVIDER_OWNED, \
        _ATTACHED_LOG_PROCESSORS, \
        _ACTIVE_HOST_LOG_PROXY

    existing_lp = _logs.get_logger_provider()
    try:
        lp_already_shutdown = existing_lp in _SHUTDOWN_LOGGER_PROVIDERS
    except TypeError:
        lp_already_shutdown = False
    if lp_already_shutdown:
        logger.warning(
            "Global OpenTelemetry LoggerProvider was already shut down; skipping Logs setup."
        )
        return

    is_proxy = type(existing_lp).__name__ == "ProxyLoggerProvider"
    if not is_proxy and not callable(getattr(existing_lp, "add_log_record_processor", None)):
        logger.info(
            "Detected existing non-SDK LoggerProvider (%s); leaving host LoggerProvider unchanged.",
            type(existing_lp).__name__,
        )
        return

    target_logger: logging.Logger | None = None
    if attach_logging_handler:
        target_logger = logging.getLogger(logger_name)

    def _build_handler(provider: Any) -> LoggingHandler | None:
        if not attach_logging_handler:
            return None
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r".*LoggingHandler.*deprecated.*",
                category=DeprecationWarning,
            )
            handler = LoggingHandler(level=log_level, logger_provider=provider)
        handler.addFilter(_OtelInternalLogFilter())
        return handler

    owned_log_exporter: LogRecordExporter | None = None
    log_proc: LogRecordProcessor | None = None
    lp: LoggerProvider | None = None
    proc_attached_to_lp = False
    log_proxy: _SwappableLogRecordProcessor | None = None
    prev_proxy_procs: tuple[LogRecordProcessor, ...] = ()
    swapped_host_proxy = False
    try:
        if log_exporter is None:
            raw_logs_ep = _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"))
            l_ep, is_l_ep, l_proto = _resolve_signal_endpoint_and_protocol(
                raw_explicit_ep=raw_explicit_ep,
                raw_signal_ep=raw_logs_ep,
                raw_general_ep=raw_general_ep,
                explicit_protocol=protocol,
                signal="LOGS",
            )
            owned_log_exporter = _build_otlp_log_exporter(
                endpoint=l_ep,
                api_key=resolved_api_key,
                protocol=l_proto,
                headers=headers,
                compression=compression,
                explicit_api_key=explicit_api_key,
                is_logs_endpoint=is_l_ep,
                timeout=timeout_sec,
            )
            inner_log_exporter: LogRecordExporter = owned_log_exporter
        else:
            inner_log_exporter = log_exporter

        if disable_batch:
            log_proc = SimpleLogRecordProcessor(inner_log_exporter)
        else:
            blrp_kwargs = _resolve_batch_processor_kwargs(
                env_prefix="OTEL_BLRP",
                default_schedule_delay_ms=1000,
                explicit_queue_size=explicit_queue_size,
                explicit_batch_size=explicit_batch_size,
                explicit_schedule_delay_ms=explicit_schedule_delay_ms,
                explicit_export_timeout_ms=explicit_export_timeout_ms,
            )
            log_proc = BatchLogRecordProcessor(inner_log_exporter, **blrp_kwargs)

        if not is_proxy:
            attached_handler = _build_handler(existing_lp)
            try:
                log_proxy = _HOST_LOG_PROXIES.get(existing_lp)
            except TypeError:
                log_proxy = None
            if log_proxy is None:
                log_proxy = _SwappableLogRecordProcessor()
                existing_lp.add_log_record_processor(log_proxy)  # type: ignore[attr-defined]
                try:
                    _HOST_LOG_PROXIES[existing_lp] = log_proxy
                except TypeError:
                    pass
            prev_proxy_procs = log_proxy.swap((log_proc,))
            swapped_host_proxy = True
            if attached_handler is not None and target_logger is not None:
                target_logger.addHandler(attached_handler)
                _ATTACHED_LOGGING_HANDLERS.append((target_logger, attached_handler))
            _DEFAULT_LOGGER_PROVIDER = existing_lp
            _LOGGER_PROVIDER_OWNED = False
            _ATTACHED_LOG_PROCESSORS = [log_proc]
            _ACTIVE_HOST_LOG_PROXY = log_proxy
        else:
            lp_kwargs: dict[str, Any] = {
                "resource": resource_factory(),
                "shutdown_on_exit": False,
            }
            resolved_limits = _resolve_log_record_limits()
            if resolved_limits is not None:
                lp_kwargs["log_record_limits"] = resolved_limits
            lp = LoggerProvider(**lp_kwargs)
            attached_handler = _build_handler(lp)
            lp.add_log_record_processor(log_proc)
            proc_attached_to_lp = True
            _logs.set_logger_provider(lp)
            if _logs.get_logger_provider() is not lp:
                logger.warning(
                    "Global OpenTelemetry LoggerProvider changed concurrently during init(); "
                    "aborting owned LoggerProvider setup."
                )
                lp.shutdown()
                return
            if attached_handler is not None and target_logger is not None:
                target_logger.addHandler(attached_handler)
                _ATTACHED_LOGGING_HANDLERS.append((target_logger, attached_handler))
            _DEFAULT_LOGGER_PROVIDER = lp
            _LOGGER_PROVIDER_OWNED = True
            _ATTACHED_LOG_PROCESSORS = [log_proc]
            _ACTIVE_HOST_LOG_PROXY = None
    except Exception:
        if swapped_host_proxy and log_proxy is not None:
            try:
                log_proxy.swap(prev_proxy_procs)
            except Exception:
                pass
        if lp is not None:
            if _logs.get_logger_provider() is lp:
                try:
                    _SHUTDOWN_LOGGER_PROVIDERS.add(lp)
                except TypeError:
                    pass
            try:
                lp.shutdown()
            except Exception:
                pass
        if not proc_attached_to_lp and log_proc is not None:
            try:
                log_proc.shutdown()
            except Exception:
                pass
        elif log_proc is None and owned_log_exporter is not None:
            try:
                owned_log_exporter.shutdown()
            except Exception:
                pass
        raise


def init(
    app_name: str | None = None,
    api_endpoint: str | None = None,
    api_key: str | None = None,
    *,
    enabled: bool = True,
    headers: Mapping[str, str] | str | None = None,
    protocol: str | None = None,
    compression: str | None = None,
    disable_batch: bool = False,
    max_export_batch_size: int | None = None,
    max_queue_size: int | None = None,
    schedule_delay_millis: float | None = None,
    export_timeout_millis: float | None = None,
    max_span_attribute_length: int | None = None,
    baggage_predicate: Callable[[str], bool] | None = None,
    capture_content: bool | None = None,
    instrumentors: Iterable[str] | None = None,
    disabled_instrumentors: Iterable[str] | None = None,
    exporter: SpanExporter | None = None,
    enable_metrics: bool | None = None,
    metric_exporter: Any = None,
    metric_export_interval_millis: int | float | None = None,
    enable_logs: bool | None = None,
    log_exporter: LogRecordExporter | None = None,
    attach_logging_handler: bool = True,
    log_level: int = logging.INFO,
    logger_name: str | None = None,
    service_name: str | None = None,
    endpoint: str | None = None,
    token: str | None = None,
) -> list[str]:
    """Initialize BlueKing Monitor OTel providers (Traces, Metrics, optional Logs) and auto-instrument GenAI frameworks."""
    global \
        _DEFAULT_TRACER_PROVIDER, \
        _PROVIDER_OWNED, \
        _ATTACHED_PROCESSORS, \
        _ACTIVE_HOST_PROXY, \
        _ATEXIT_REGISTERED

    validated_instrumentors = (
        (
            [instrumentors]
            if isinstance(instrumentors, str)
            else [name for name in instrumentors]
        )
        if instrumentors is not None
        else None
    )
    validated_disabled = (
        (
            [disabled_instrumentors]
            if isinstance(disabled_instrumentors, str)
            else [name for name in disabled_instrumentors]
        )
        if disabled_instrumentors is not None
        else None
    )

    with _INIT_LOCK:
        if not enabled or not _is_truthy(
            os.environ.get("BKMONITOR_LLM_TRACING_ENABLED"), default=True
        ):
            logger.info("bkmonitor-llm-sdk tracing is disabled.")
            return []

        if _DEFAULT_TRACER_PROVIDER is not None:
            logger.debug(
                "bkmonitor-llm-sdk already initialized; skipping duplicate init()."
            )
            return []

        existing_provider = trace.get_tracer_provider()
        try:
            already_shutdown = existing_provider in _SHUTDOWN_PROVIDERS
        except TypeError:
            already_shutdown = False
        if already_shutdown:
            logger.warning(
                "Global OpenTelemetry TracerProvider was already shut down and cannot be "
                "re-initialized in the same process; use bkm_llm_sdk.force_flush() "
                "instead of shutdown() if you only need to flush spans."
            )
            return []

        is_proxy = isinstance(existing_provider, trace.ProxyTracerProvider)
        if not is_proxy and not callable(
            getattr(existing_provider, "add_span_processor", None)
        ):
            logger.warning(
                "Detected existing non-SDK TracerProvider (%s) that does not support "
                "add_span_processor(); skipping bkmonitor-llm-sdk TracerProvider setup.",
                type(existing_provider).__name__,
            )
            return []

        if enable_logs is not None:
            resolved_enable_logs = enable_logs
        elif log_exporter is not None:
            resolved_enable_logs = True
        elif _clean_str(os.environ.get("BKMONITOR_LLM_LOGS_ENABLED")) is not None:
            resolved_enable_logs = _is_truthy(
                os.environ.get("BKMONITOR_LLM_LOGS_ENABLED"), default=False
            )
        else:
            resolved_enable_logs = False

        if enable_metrics is not None:
            resolved_enable_metrics = enable_metrics
        elif metric_exporter is not None:
            resolved_enable_metrics = True
        elif _clean_str(os.environ.get("BKMONITOR_LLM_METRICS_ENABLED")) is not None:
            resolved_enable_metrics = _is_truthy(
                os.environ.get("BKMONITOR_LLM_METRICS_ENABLED"), default=True
            )
        elif (_clean_str(os.environ.get("OTEL_METRICS_EXPORTER")) or "").lower() == "none":
            resolved_enable_metrics = False
        elif exporter is not None:
            resolved_enable_metrics = False
        else:
            resolved_enable_metrics = True

        raw_bk_capture = _clean_str(os.environ.get("BKMONITOR_LLM_TRACE_CONTENT"))
        resolved_capture = (
            capture_content
            if capture_content is not None
            else _is_truthy(raw_bk_capture, default=True)
        )
        _configure_default_env(
            capture_content=resolved_capture,
            explicit_capture=(
                capture_content is not None or raw_bk_capture is not None
            ),
            enable_logs=resolved_enable_logs,
        )

        explicit_app_name = (
            _clean_str(app_name)
            or _clean_str(service_name)
            or _clean_str(os.environ.get("BKMONITOR_LLM_APP_NAME"))
            or _clean_str(os.environ.get("OTEL_SERVICE_NAME"))
        )
        cached_resource: Resource | None = None

        def _get_shared_resource() -> Resource:
            nonlocal cached_resource
            if cached_resource is None:
                cached_resource = _build_resource(explicit_app_name)
            return cached_resource

        raw_explicit_ep = (
            _clean_str(api_endpoint)
            or _clean_str(endpoint)
            or _clean_str(os.environ.get("BKMONITOR_LLM_API_ENDPOINT"))
        )
        raw_traces_ep = _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"))
        raw_general_ep = _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
        resolved_endpoint = raw_explicit_ep or raw_traces_ep or raw_general_ep
        is_traces_endpoint = raw_explicit_ep is None and raw_traces_ep is not None

        explicit_key = _clean_str(api_key) or _clean_str(token)
        resolved_api_key = (
            explicit_key
            or _clean_str(os.environ.get("BKMONITOR_LLM_API_KEY"))
            or _clean_str(os.environ.get("BK_OTLP_TOKEN"))
        )
        resolved_protocol = (
            _clean_str(protocol)
            or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL"))
            or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL"))
            or _infer_protocol_from_endpoint(resolved_endpoint)
        )
        explicit_max_attr_len = _parse_positive_int(
            max_span_attribute_length, name="max_span_attribute_length"
        )
        resolved_max_attr_len = _resolve_attr_length_limit(explicit_max_attr_len)
        explicit_queue_size = _parse_positive_int(max_queue_size, name="max_queue_size")
        explicit_batch_size = _parse_positive_int(
            max_export_batch_size, name="max_export_batch_size"
        )
        explicit_schedule_delay_ms = _parse_positive_number(
            schedule_delay_millis,
            name="schedule_delay_millis",
            scale_to_sec=1e-3,
        )
        explicit_export_timeout_ms = _parse_positive_number(
            export_timeout_millis,
            name="export_timeout_millis",
            scale_to_sec=1e-3,
        )
        timeout_sec = (
            (explicit_export_timeout_ms / 1000.0)
            if explicit_export_timeout_ms is not None
            else None
        )

        owned_trace_exporter: SpanExporter | None = None
        baggage_processor: SpanProcessor | None = None
        span_processor: SpanProcessor | None = None
        provider: TracerProvider | None = None
        baggage_attached = False
        span_attached = False
        try:
            if exporter is None:
                owned_trace_exporter = _build_otlp_exporter(
                    endpoint=resolved_endpoint,
                    api_key=resolved_api_key,
                    protocol=resolved_protocol,
                    headers=headers,
                    compression=compression,
                    explicit_api_key=(explicit_key is not None),
                    is_traces_endpoint=is_traces_endpoint,
                    timeout=timeout_sec,
                )
                inner_exporter: SpanExporter = owned_trace_exporter
            else:
                inner_exporter = exporter
            wrapped_exporter = BkGenAiSpanExporter(inner_exporter)

            predicate = _default_baggage_predicate
            if baggage_predicate is not None:
                user_predicate = baggage_predicate

                def _composed_baggage_predicate(key: str) -> bool:
                    if _default_baggage_predicate(key):
                        return True
                    try:
                        return bool(user_predicate(key))
                    except Exception as exc:
                        logger.debug(
                            "User baggage_predicate raised for key %r: %s",
                            key,
                            exc,
                        )
                        return False

                predicate = _composed_baggage_predicate

            baggage_processor = BaggageSpanProcessor(predicate)
            context_attr_processor = _ContextAttributesSpanProcessor()
            if disable_batch:
                span_processor = SimpleSpanProcessor(wrapped_exporter)
            else:
                bsp_kwargs = _resolve_batch_processor_kwargs(
                    env_prefix="OTEL_BSP",
                    default_schedule_delay_ms=5000,
                    explicit_queue_size=explicit_queue_size,
                    explicit_batch_size=explicit_batch_size,
                    explicit_schedule_delay_ms=explicit_schedule_delay_ms,
                    explicit_export_timeout_ms=explicit_export_timeout_ms,
                )
                span_processor = BatchSpanProcessor(wrapped_exporter, **bsp_kwargs)

            if not is_proxy:
                try:
                    proxy = _HOST_PROXIES.get(existing_provider)
                except TypeError:
                    proxy = None
                if proxy is None:
                    proxy = _SwappableSpanProcessor()
                    existing_provider.add_span_processor(proxy)  # type: ignore[attr-defined]
                    try:
                        _HOST_PROXIES[existing_provider] = proxy
                    except TypeError:
                        pass
                proxy.swap((baggage_processor, context_attr_processor, span_processor))
                _DEFAULT_TRACER_PROVIDER = existing_provider
                _PROVIDER_OWNED = False
                _ATTACHED_PROCESSORS = [
                    baggage_processor,
                    context_attr_processor,
                    span_processor,
                ]
                _ACTIVE_HOST_PROXY = proxy
                logger.info(
                    "Detected existing OpenTelemetry TracerProvider; attached bkmonitor-llm-sdk "
                    "span processors to it (host resource and span_limits remain active; "
                    "do not duplicate-configure if the host already exports to the same BlueKing APM endpoint)."
                )
            else:
                provider = TracerProvider(
                    resource=_get_shared_resource(),
                    span_limits=SpanLimits(
                        max_attribute_length=resolved_max_attr_len,
                        max_span_attribute_length=resolved_max_attr_len,
                    ),
                )
                provider.add_span_processor(baggage_processor)
                baggage_attached = True
                provider.add_span_processor(context_attr_processor)
                provider.add_span_processor(span_processor)
                span_attached = True
                trace.set_tracer_provider(provider)
                if trace.get_tracer_provider() is not provider:
                    logger.warning(
                        "Global OpenTelemetry TracerProvider changed concurrently during init(); "
                        "aborting owned TracerProvider setup."
                    )
                    provider.shutdown()
                    return []
                _DEFAULT_TRACER_PROVIDER = provider
                _PROVIDER_OWNED = True
                _ATTACHED_PROCESSORS = [
                    baggage_processor,
                    context_attr_processor,
                    span_processor,
                ]
                _ACTIVE_HOST_PROXY = None
        except Exception:
            if provider is not None:
                if trace.get_tracer_provider() is provider:
                    try:
                        _SHUTDOWN_PROVIDERS.add(provider)
                    except TypeError:
                        pass
                try:
                    provider.shutdown()
                except Exception:
                    pass
            if not baggage_attached and baggage_processor is not None:
                try:
                    baggage_processor.shutdown()
                except Exception:
                    pass
            if not span_attached and span_processor is not None:
                try:
                    span_processor.shutdown()
                except Exception:
                    pass
            elif span_processor is None and owned_trace_exporter is not None:
                try:
                    owned_trace_exporter.shutdown()
                except Exception:
                    pass
            raise

        if resolved_enable_metrics:
            try:
                _setup_metrics(
                    resource_factory=_get_shared_resource,
                    raw_explicit_ep=raw_explicit_ep,
                    raw_general_ep=raw_general_ep,
                    protocol=protocol,
                    resolved_api_key=resolved_api_key,
                    explicit_api_key=(explicit_key is not None),
                    headers=headers,
                    compression=compression,
                    timeout_sec=timeout_sec,
                    explicit_export_timeout_ms=explicit_export_timeout_ms,
                    metric_exporter=metric_exporter,
                    metric_export_interval_millis=metric_export_interval_millis,
                )
            except Exception as exc:
                logger.warning("Failed to initialize OTel MeterProvider (failing open): %s", exc)

        if resolved_enable_logs:
            try:
                _setup_logs(
                    resource_factory=_get_shared_resource,
                    raw_explicit_ep=raw_explicit_ep,
                    raw_general_ep=raw_general_ep,
                    protocol=protocol,
                    resolved_api_key=resolved_api_key,
                    explicit_api_key=(explicit_key is not None),
                    headers=headers,
                    compression=compression,
                    timeout_sec=timeout_sec,
                    disable_batch=disable_batch,
                    explicit_queue_size=explicit_queue_size,
                    explicit_batch_size=explicit_batch_size,
                    explicit_schedule_delay_ms=explicit_schedule_delay_ms,
                    explicit_export_timeout_ms=explicit_export_timeout_ms,
                    log_exporter=log_exporter,
                    attach_logging_handler=attach_logging_handler,
                    log_level=log_level,
                    logger_name=logger_name,
                )
            except Exception as exc:
                logger.warning("Failed to initialize OTel LoggerProvider (failing open): %s", exc)

        _decorators._set_runtime_config(
            capture_content=capture_content,
            max_capture_chars=explicit_max_attr_len,
        )

        if _ATEXIT_REGISTERED:
            try:
                atexit.unregister(shutdown)
            except Exception:
                pass
        atexit.register(shutdown)
        _ATEXIT_REGISTERED = True

    return _activate_instrumentors(
        instrumentors=validated_instrumentors,
        disabled_instrumentors=validated_disabled,
    )


def force_flush(timeout_millis: int = 30000) -> bool:
    """Flush buffered spans, metrics, and logs without shutting down providers."""
    _decorators._drain_deferred_finalizers()
    with _INIT_LOCK:
        provider = _DEFAULT_TRACER_PROVIDER
        owned = _PROVIDER_OWNED
        processors = list(_ATTACHED_PROCESSORS)
        host_proxy = _ACTIVE_HOST_PROXY
        meter_provider = _DEFAULT_METER_PROVIDER
        meter_owned = _METER_PROVIDER_OWNED
        logger_provider = _DEFAULT_LOGGER_PROVIDER
        logger_owned = _LOGGER_PROVIDER_OWNED
        log_processors = list(_ATTACHED_LOG_PROCESSORS)
        host_log_proxy = _ACTIVE_HOST_LOG_PROXY

    ok = True
    if provider is not None:
        if owned:
            try:
                if provider.force_flush(timeout_millis) is False:
                    ok = False
            except Exception as exc:
                logger.debug("Failed to force flush owned TracerProvider: %s", exc)
                ok = False
        elif host_proxy is not None:
            if not host_proxy.force_flush(timeout_millis):
                ok = False
        else:
            for proc in processors:
                try:
                    if proc.force_flush(timeout_millis) is False:
                        ok = False
                except Exception as exc:
                    logger.debug("Failed to force flush span processor %s: %s", proc, exc)
                    ok = False

    if meter_provider is not None and meter_owned:
        try:
            if meter_provider.force_flush(timeout_millis) is False:
                ok = False
        except Exception as exc:
            logger.debug("Failed to force flush owned MeterProvider: %s", exc)
            ok = False

    if logger_provider is not None:
        if logger_owned:
            try:
                if logger_provider.force_flush(timeout_millis) is False:
                    ok = False
            except Exception as exc:
                logger.debug("Failed to force flush owned LoggerProvider: %s", exc)
                ok = False
        elif host_log_proxy is not None:
            if not host_log_proxy.force_flush(timeout_millis):
                ok = False
        else:
            for lproc in log_processors:
                try:
                    if lproc.force_flush(timeout_millis) is False:
                        ok = False
                except Exception as exc:
                    logger.debug("Failed to force flush log processor %s: %s", lproc, exc)
                    ok = False

    return ok


def shutdown() -> None:
    """Flush and shut down SDK-managed tracing, metrics, and logging resources without closing host providers."""
    global \
        _DEFAULT_TRACER_PROVIDER, \
        _PROVIDER_OWNED, \
        _ATTACHED_PROCESSORS, \
        _ACTIVE_HOST_PROXY, \
        _DEFAULT_METER_PROVIDER, \
        _METER_PROVIDER_OWNED, \
        _DEFAULT_LOGGER_PROVIDER, \
        _LOGGER_PROVIDER_OWNED, \
        _ATTACHED_LOG_PROCESSORS, \
        _ACTIVE_HOST_LOG_PROXY
    _decorators._drain_deferred_finalizers()
    old_procs: tuple[SpanProcessor, ...] = ()
    old_log_procs: tuple[LogRecordProcessor, ...] = ()
    with _INIT_LOCK:
        provider = _DEFAULT_TRACER_PROVIDER
        owned = _PROVIDER_OWNED
        processors = list(_ATTACHED_PROCESSORS)
        host_proxy = _ACTIVE_HOST_PROXY
        _DEFAULT_TRACER_PROVIDER = None
        _PROVIDER_OWNED = False
        _ATTACHED_PROCESSORS = []
        _ACTIVE_HOST_PROXY = None

        meter_provider = _DEFAULT_METER_PROVIDER
        meter_owned = _METER_PROVIDER_OWNED
        _DEFAULT_METER_PROVIDER = None
        _METER_PROVIDER_OWNED = False

        logger_provider = _DEFAULT_LOGGER_PROVIDER
        logger_owned = _LOGGER_PROVIDER_OWNED
        log_processors = list(_ATTACHED_LOG_PROCESSORS)
        host_log_proxy = _ACTIVE_HOST_LOG_PROXY
        attached_handlers = list(_ATTACHED_LOGGING_HANDLERS)
        _DEFAULT_LOGGER_PROVIDER = None
        _LOGGER_PROVIDER_OWNED = False
        _ATTACHED_LOG_PROCESSORS = []
        _ACTIVE_HOST_LOG_PROXY = None
        _ATTACHED_LOGGING_HANDLERS.clear()

        _decorators._reset_runtime_config()

        if provider is not None:
            if owned:
                try:
                    _SHUTDOWN_PROVIDERS.add(provider)
                except TypeError:
                    pass
            elif host_proxy is not None:
                old_procs = host_proxy.swap(())

        if meter_provider is not None and meter_owned:
            try:
                _SHUTDOWN_METER_PROVIDERS.add(meter_provider)
            except TypeError:
                pass

        if logger_provider is not None:
            if logger_owned:
                try:
                    _SHUTDOWN_LOGGER_PROVIDERS.add(logger_provider)
                except TypeError:
                    pass
            elif host_log_proxy is not None:
                old_log_procs = host_log_proxy.swap(())

    for target_logger, handler in attached_handlers:
        try:
            target_logger.removeHandler(handler)
        except Exception as exc:
            logger.debug("Failed to detach logging handler %s: %s", handler, exc)

    if provider is not None:
        if owned:
            try:
                provider.shutdown()
            except Exception as exc:
                logger.debug("Failed to shut down owned TracerProvider: %s", exc)
        else:
            for proc in old_procs or processors:
                try:
                    proc.shutdown()
                except Exception as exc:
                    logger.debug(
                        "Failed to shut down attached span processor %s: %s", proc, exc
                    )

    if meter_provider is not None and meter_owned:
        try:
            meter_provider.shutdown()
        except Exception as exc:
            logger.debug("Failed to shut down owned MeterProvider: %s", exc)

    if logger_provider is not None:
        if logger_owned:
            try:
                logger_provider.shutdown()
            except Exception as exc:
                logger.debug("Failed to shut down owned LoggerProvider: %s", exc)
        else:
            for lproc in old_log_procs or log_processors:
                try:
                    lproc.shutdown()
                except Exception as exc:
                    logger.debug(
                        "Failed to shut down attached log processor %s: %s", lproc, exc
                    )


class _ContextAttributesSpanProcessor(SpanProcessor):
    """Copy in-process trace_context attributes onto newly started spans."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        try:
            ctx = (
                parent_context
                if parent_context is not None
                else otel_context.get_current()
            )
            attrs = otel_context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
            if not isinstance(attrs, Mapping):
                return
            for key, value in attrs.items():
                try:
                    span.set_attribute(key, value)
                except Exception as exc:
                    logger.debug(
                        "Failed to apply context attribute %r on span: %s",
                        key,
                        exc,
                    )
        except Exception as exc:
            logger.debug("ContextAttributesSpanProcessor.on_start failed open: %s", exc)


_TRACE_CONTEXT_TOKENS: ContextVar[dict[int, tuple[object | None, ...]] | None] = (
    ContextVar("_TRACE_CONTEXT_TOKENS", default=None)
)


class _TraceContext:
    """Dual sync/async context manager binding identity and business attributes to OTel context."""

    def __init__(
        self,
        *,
        session_id: IdentityValue = None,
        user_id: IdentityValue = None,
        attributes: Mapping[str, Any] | None = None,
        as_baggage: bool = True,
    ) -> None:
        self._conversation_id = _clean_identity_str(session_id)
        self._user_id = _clean_identity_str(user_id)
        self._attributes = _sanitize_context_attributes(attributes)
        try:
            self._as_baggage = bool(as_baggage)
        except Exception:
            self._as_baggage = True

    def __enter__(self) -> _TraceContext:
        token: object | None = None
        local_attrs = dict(self._attributes)
        if self._conversation_id is not None:
            local_attrs["gen_ai.conversation.id"] = self._conversation_id
        if self._user_id is not None:
            local_attrs["user.id"] = self._user_id

        if local_attrs:
            try:
                ctx = otel_context.get_current()
                ctx = _merge_context_attributes(ctx, local_attrs)
                if self._as_baggage:
                    baggage_conv_id = local_attrs.get("gen_ai.conversation.id")
                    if isinstance(baggage_conv_id, str) and baggage_conv_id:
                        ctx = baggage.set_baggage(
                            "gen_ai.conversation.id", baggage_conv_id, context=ctx
                        )
                        ctx = baggage.set_baggage(
                            "gen_ai.session.id", baggage_conv_id, context=ctx
                        )
                    baggage_user_id = local_attrs.get("user.id")
                    if isinstance(baggage_user_id, str) and baggage_user_id:
                        ctx = baggage.set_baggage("user.id", baggage_user_id, context=ctx)
                token = otel_context.attach(ctx)
            except Exception as exc:
                logger.debug("Failed to attach trace_context attributes: %s", exc)
                token = None
        stacks = _TRACE_CONTEXT_TOKENS.get()
        key = id(self)
        next_stacks = dict(stacks) if stacks else {}
        next_stacks[key] = (*next_stacks.get(key, ()), token)
        _TRACE_CONTEXT_TOKENS.set(next_stacks)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        stacks = _TRACE_CONTEXT_TOKENS.get()
        key = id(self)
        stack = stacks.get(key, ()) if stacks else ()
        token = stack[-1] if stack else None
        if stacks and key in stacks:
            next_stacks = dict(stacks)
            if len(stack) > 1:
                next_stacks[key] = stack[:-1]
            else:
                next_stacks.pop(key, None)
            _TRACE_CONTEXT_TOKENS.set(next_stacks or None)
        if token is not None:
            try:
                otel_context.detach(token)  # type: ignore[arg-type]
            except Exception as exc:
                logger.debug("Failed to detach trace_context attributes: %s", exc)
        return False

    async def __aenter__(self) -> _TraceContext:
        return self.__enter__()

    async def __aexit__(
        self, exc_type: Any, exc_val: Any, exc_tb: Any
    ) -> Literal[False]:
        return self.__exit__(exc_type, exc_val, exc_tb)


def trace_context(
    *,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
    attributes: Mapping[str, Any] | None = None,
    as_baggage: bool = True,
) -> _TraceContext:
    """Bind identity and custom attributes to OTel context (and optionally W3C Baggage) for sync/async scopes."""
    return _TraceContext(
        session_id=session_id,
        user_id=user_id,
        attributes=attributes,
        as_baggage=as_baggage,
    )
