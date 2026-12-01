"""Core initialization and lifecycle orchestration for bkm-llm-sdk."""

from __future__ import annotations

import atexit
import logging
import os
import threading
import weakref
from collections.abc import Callable, Iterable, Mapping
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import trace
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)

from . import decorators as _decorators
from ._context import (
    _TRACE_CONTEXT_TOKENS,  # noqa: F401
    _TraceContext,  # noqa: F401
    trace_context,
)
from ._env import (
    _DEFAULT_MAX_ATTRIBUTE_LENGTH,  # noqa: F401
    _DEFAULT_METRIC_EXPORT_INTERVAL_MS,  # noqa: F401
    _MAX_TIMEOUT_SEC,  # noqa: F401
    _build_resource,
    _clean_str,
    _configure_default_env,
    _default_baggage_predicate,
    _is_truthy,
    _parse_attr_length_env,  # noqa: F401
    _parse_positive_int,
    _parse_positive_number,
    _resolve_attr_length_limit,
    _resolve_batch_processor_kwargs,
    _resolve_headers,  # noqa: F401
    _resolve_log_record_limits,  # noqa: F401
    _safe_log_val,  # noqa: F401
    _scrub_invalid_otel_env,  # noqa: F401
)
from ._exporters import (
    _KNOWN_HTTP_SIGNAL_SUFFIXES,  # noqa: F401
    _append_http_signal_path,  # noqa: F401
    _append_http_traces_path,  # noqa: F401
    _build_otlp_exporter,
    _build_otlp_log_exporter,
    _build_otlp_metric_exporter,
    _build_otlp_signal_exporter,  # noqa: F401
    _infer_protocol_from_endpoint,
    _resolve_grpc_endpoint_and_insecure,  # noqa: F401
    _resolve_signal_endpoint_and_protocol,  # noqa: F401
)
from ._processors import (
    _OTEL_INTERNAL_LOG_PREFIXES,  # noqa: F401
    _ContextAttributesSpanProcessor,
    _OtelInternalLogFilter,  # noqa: F401
    _SwappableLogRecordProcessor,
    _SwappableSpanProcessor,
)
from ._signals import (
    _activate_instrumentors as _activate_instrumentors_impl,
)
from ._signals import (
    _has_native_google_adk_otel,
    _setup_logs_provider,
    _setup_metrics_provider,
)
from .normalizer import BkGenAiSpanExporter

__all__ = [
    "init",
    "force_flush",
    "shutdown",
    "trace_context",
]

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


def _activate_instrumentors(
    instrumentors: Iterable[str] | None = None,
    disabled_instrumentors: Iterable[str] | None = None,
) -> list[str]:
    """Discover and activate installed OpenTelemetry/LoongSuite instrumentors safely."""
    return _activate_instrumentors_impl(
        instrumentors=instrumentors,
        disabled_instrumentors=disabled_instrumentors,
        entry_points_fn=entry_points,
        has_native_google_adk_fn=_has_native_google_adk_otel,
    )


def _setup_metrics(**kwargs: Any) -> None:
    global _DEFAULT_METER_PROVIDER, _METER_PROVIDER_OWNED

    mp = _setup_metrics_provider(
        shutdown_meter_providers=_SHUTDOWN_METER_PROVIDERS,
        build_metric_exporter=_build_otlp_metric_exporter,
        metric_reader_cls=PeriodicExportingMetricReader,
        **kwargs,
    )
    if mp is not None:
        _DEFAULT_METER_PROVIDER = mp
        _METER_PROVIDER_OWNED = True


def _setup_logs(**kwargs: Any) -> None:
    global \
        _DEFAULT_LOGGER_PROVIDER, \
        _LOGGER_PROVIDER_OWNED, \
        _ATTACHED_LOG_PROCESSORS, \
        _ACTIVE_HOST_LOG_PROXY

    res = _setup_logs_provider(
        shutdown_logger_providers=_SHUTDOWN_LOGGER_PROVIDERS,
        host_log_proxies=_HOST_LOG_PROXIES,
        build_log_exporter=_build_otlp_log_exporter,
        batch_log_processor_cls=BatchLogRecordProcessor,
        **kwargs,
    )
    if res is not None:
        if res.attached_handler is not None:
            _ATTACHED_LOGGING_HANDLERS.append(res.attached_handler)
        _DEFAULT_LOGGER_PROVIDER = res.provider
        _LOGGER_PROVIDER_OWNED = res.owned
        _ATTACHED_LOG_PROCESSORS = res.processors
        _ACTIVE_HOST_LOG_PROXY = res.active_host_proxy


def _build_baggage_predicate(
    user_predicate: Callable[[str], bool] | None,
) -> Callable[[str], bool]:
    if user_predicate is None:
        return _default_baggage_predicate

    def _composed(key: str) -> bool:
        if _default_baggage_predicate(key):
            return True
        try:
            return bool(user_predicate(key))
        except Exception as exc:
            logger.debug("User baggage_predicate raised for key %r: %s", key, exc)
            return False

    return _composed


def _setup_tracing(
    *,
    existing_provider: Any,
    is_proxy: bool,
    resource_factory: Callable[[], Resource],
    exporter: SpanExporter | None,
    resolved_endpoint: str | None,
    is_traces_endpoint: bool,
    resolved_api_key: str | None,
    explicit_api_key: bool,
    resolved_protocol: str,
    headers: Mapping[str, str] | str | None,
    compression: str | None,
    timeout_sec: float | None,
    resolved_max_attr_len: int,
    baggage_predicate: Callable[[str], bool] | None,
    disable_batch: bool,
    explicit_queue_size: int | None,
    explicit_batch_size: int | None,
    explicit_schedule_delay_ms: int | float | None,
    explicit_export_timeout_ms: int | float | None,
) -> bool:
    """Attach span processors to host TracerProvider or install an owned TracerProvider."""
    global \
        _DEFAULT_TRACER_PROVIDER, \
        _PROVIDER_OWNED, \
        _ATTACHED_PROCESSORS, \
        _ACTIVE_HOST_PROXY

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
                explicit_api_key=explicit_api_key,
                is_traces_endpoint=is_traces_endpoint,
                timeout=timeout_sec,
            )
            inner_exporter: SpanExporter = owned_trace_exporter
        else:
            inner_exporter = exporter
        wrapped_exporter = BkGenAiSpanExporter(inner_exporter)

        baggage_processor = BaggageSpanProcessor(
            _build_baggage_predicate(baggage_predicate)
        )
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
                existing_provider.add_span_processor(proxy)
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
            return True

        provider = TracerProvider(
            resource=resource_factory(),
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
            return False
        _DEFAULT_TRACER_PROVIDER = provider
        _PROVIDER_OWNED = True
        _ATTACHED_PROCESSORS = [
            baggage_processor,
            context_attr_processor,
            span_processor,
        ]
        _ACTIVE_HOST_PROXY = None
        return True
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


def _resolve_feature_flags(
    *,
    enable_logs: bool | None,
    log_exporter: LogRecordExporter | None,
    enable_metrics: bool | None,
    metric_exporter: Any,
    exporter: SpanExporter | None,
) -> tuple[bool, bool]:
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

    return resolved_enable_logs, resolved_enable_metrics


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
    global _ATEXIT_REGISTERED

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

        resolved_enable_logs, resolved_enable_metrics = _resolve_feature_flags(
            enable_logs=enable_logs,
            log_exporter=log_exporter,
            enable_metrics=enable_metrics,
            metric_exporter=metric_exporter,
            exporter=exporter,
        )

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

        if not _setup_tracing(
            existing_provider=existing_provider,
            is_proxy=is_proxy,
            resource_factory=_get_shared_resource,
            exporter=exporter,
            resolved_endpoint=resolved_endpoint,
            is_traces_endpoint=is_traces_endpoint,
            resolved_api_key=resolved_api_key,
            explicit_api_key=(explicit_key is not None),
            resolved_protocol=resolved_protocol,
            headers=headers,
            compression=compression,
            timeout_sec=timeout_sec,
            resolved_max_attr_len=resolved_max_attr_len,
            baggage_predicate=baggage_predicate,
            disable_batch=disable_batch,
            explicit_queue_size=explicit_queue_size,
            explicit_batch_size=explicit_batch_size,
            explicit_schedule_delay_ms=explicit_schedule_delay_ms,
            explicit_export_timeout_ms=explicit_export_timeout_ms,
        ):
            return []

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
                logger.warning(
                    "Failed to initialize OTel MeterProvider (failing open): %s", exc
                )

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
                logger.warning(
                    "Failed to initialize OTel LoggerProvider (failing open): %s", exc
                )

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
                    logger.debug(
                        "Failed to force flush span processor %s: %s", proc, exc
                    )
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
                    logger.debug(
                        "Failed to force flush log processor %s: %s", lproc, exc
                    )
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
