"""Core initialization and lifecycle orchestration for bkm-llm-sdk."""

from __future__ import annotations

import atexit
import logging
import os
import threading
import weakref
from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import trace
from opentelemetry.processor.baggage import BaggageSpanProcessor
from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter

from . import decorators as _decorators
from ._context import trace_context
from ._env import (
    _DEFAULT_MAX_ATTRIBUTE_LENGTH,
    _build_resource,
    _clean_str,
    _configure_default_env,
    _default_baggage_predicate,
)
from ._exporters import (
    _build_otlp_exporter,
    _build_otlp_log_exporter,
    _build_otlp_metric_exporter,
)
from ._processors import (
    _ContextAttributesSpanProcessor,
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


def _activate_instrumentors() -> list[str]:
    """Discover and activate installed OpenTelemetry/LoongSuite instrumentors safely."""
    return _activate_instrumentors_impl(
        entry_points_fn=entry_points,
        has_native_google_adk_fn=_has_native_google_adk_otel,
    )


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
        owned_trace_exporter = _build_otlp_exporter(
            endpoint=explicit_endpoint,
            api_key=api_key,
            headers=headers,
        )
        wrapped_exporter = BkGenAiSpanExporter(owned_trace_exporter)

        baggage_processor = BaggageSpanProcessor(_default_baggage_predicate)
        context_attr_processor = _ContextAttributesSpanProcessor()
        span_processor = BatchSpanProcessor(wrapped_exporter)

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
            _ATTACHED_PROCESSORS = [baggage_processor, context_attr_processor, span_processor]
            _ACTIVE_HOST_PROXY = proxy
            logger.info(
                "Detected existing OpenTelemetry TracerProvider; attached bkm-llm-sdk "
                "span processors to it (host resource and span_limits remain active)."
            )
            return True

        span_limits: SpanLimits | None = None
        if max_content_length is not None and max_content_length > 0:
            span_limits = SpanLimits(
                max_attribute_length=max_content_length,
                max_span_attribute_length=max_content_length,
            )
        elif not _clean_str(os.environ.get("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT")) and not _clean_str(
            os.environ.get("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT")
        ):
            span_limits = SpanLimits(
                max_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
                max_span_attribute_length=_DEFAULT_MAX_ATTRIBUTE_LENGTH,
            )

        provider = TracerProvider(resource=resource_factory(), span_limits=span_limits)
        provider.add_span_processor(baggage_processor)
        baggage_attached = True
        provider.add_span_processor(context_attr_processor)
        provider.add_span_processor(span_processor)
        span_attached = True
        trace.set_tracer_provider(provider)
        if trace.get_tracer_provider() is not provider:
            logger.warning("Global OpenTelemetry TracerProvider changed concurrently during init(); aborting.")
            provider.shutdown()
            return False
        _DEFAULT_TRACER_PROVIDER = provider
        _PROVIDER_OWNED = True
        _ATTACHED_PROCESSORS = [baggage_processor, context_attr_processor, span_processor]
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
    enable_logs: bool = False,
) -> list[str]:
    """Initialize BlueKing Monitor OTel providers (Traces, Metrics, optional Logs) and auto-instrument GenAI frameworks."""
    global \
        _ATEXIT_REGISTERED, \
        _DEFAULT_METER_PROVIDER, \
        _METER_PROVIDER_OWNED, \
        _DEFAULT_LOGGER_PROVIDER, \
        _LOGGER_PROVIDER_OWNED, \
        _ATTACHED_LOG_PROCESSORS, \
        _ACTIVE_HOST_LOG_PROXY

    with _INIT_LOCK:
        if not enabled:
            logger.info("bkm-llm-sdk tracing is disabled.")
            return []

        if _DEFAULT_TRACER_PROVIDER is not None:
            logger.debug("bkm-llm-sdk already initialized; skipping duplicate init().")
            return []

        existing_provider = trace.get_tracer_provider()
        try:
            already_shutdown = existing_provider in _SHUTDOWN_PROVIDERS
        except TypeError:
            already_shutdown = False
        if already_shutdown:
            logger.warning(
                "Global OpenTelemetry TracerProvider was already shut down and cannot be "
                "re-initialized in the same process; use bkm_llm_sdk.force_flush() instead."
            )
            return []

        is_proxy = isinstance(existing_provider, trace.ProxyTracerProvider)
        if not is_proxy and not callable(getattr(existing_provider, "add_span_processor", None)):
            logger.warning(
                "Detected existing non-SDK TracerProvider (%s) without add_span_processor(); skipping setup.",
                type(existing_provider).__name__,
            )
            return []

        resolved_enable_metrics = (
            enable_metrics
            and (_clean_str(os.environ.get("OTEL_METRICS_EXPORTER")) or "").lower() != "none"
        )
        _configure_default_env(capture_content=capture_content, enable_logs=enable_logs)

        explicit_service_name = _clean_str(service_name)
        explicit_endpoint = _clean_str(endpoint)
        explicit_key = _clean_str(api_key)
        cached_resource: Resource | None = None

        def _get_shared_resource() -> Resource:
            nonlocal cached_resource
            if cached_resource is None:
                cached_resource = _build_resource(explicit_service_name)
            return cached_resource

        if not _setup_tracing(
            existing_provider=existing_provider,
            is_proxy=is_proxy,
            resource_factory=_get_shared_resource,
            explicit_endpoint=explicit_endpoint,
            api_key=explicit_key,
            headers=headers,
            max_content_length=max_content_length,
        ):
            return []

        if resolved_enable_metrics:
            try:
                mp = _setup_metrics_provider(
                    resource_factory=_get_shared_resource,
                    explicit_endpoint=explicit_endpoint,
                    api_key=explicit_key,
                    headers=headers,
                    shutdown_meter_providers=_SHUTDOWN_METER_PROVIDERS,
                    build_metric_exporter=_build_otlp_metric_exporter,
                    metric_reader_cls=PeriodicExportingMetricReader,
                )
                if mp is not None:
                    _DEFAULT_METER_PROVIDER = mp
                    _METER_PROVIDER_OWNED = True
            except Exception as exc:
                logger.warning("Failed to initialize OTel MeterProvider (failing open): %s", exc)

        if enable_logs:
            try:
                log_res = _setup_logs_provider(
                    resource_factory=_get_shared_resource,
                    explicit_endpoint=explicit_endpoint,
                    api_key=explicit_key,
                    headers=headers,
                    shutdown_logger_providers=_SHUTDOWN_LOGGER_PROVIDERS,
                    host_log_proxies=_HOST_LOG_PROXIES,
                    build_log_exporter=_build_otlp_log_exporter,
                    batch_log_processor_cls=BatchLogRecordProcessor,
                )
                if log_res is not None:
                    if log_res.attached_handler is not None:
                        _ATTACHED_LOGGING_HANDLERS.append(log_res.attached_handler)
                    _DEFAULT_LOGGER_PROVIDER = log_res.provider
                    _LOGGER_PROVIDER_OWNED = log_res.owned
                    _ATTACHED_LOG_PROCESSORS = log_res.processors
                    _ACTIVE_HOST_LOG_PROXY = log_res.active_host_proxy
            except Exception as exc:
                logger.warning("Failed to initialize OTel LoggerProvider (failing open): %s", exc)

        _decorators._set_runtime_config(
            capture_content=capture_content,
            max_capture_chars=(
                max_content_length if (max_content_length is not None and max_content_length > 0) else None
            ),
        )

        if _ATEXIT_REGISTERED:
            try:
                atexit.unregister(shutdown)
            except Exception:
                pass
        atexit.register(shutdown)
        _ATEXIT_REGISTERED = True

    return _activate_instrumentors()


def _flush_signal(
    *,
    label: str,
    provider: Any,
    owned: bool,
    host_proxy: Any,
    processors: Sequence[Any],
    timeout_millis: int,
) -> bool:
    if provider is None:
        return True
    if owned:
        try:
            return provider.force_flush(timeout_millis) is not False
        except Exception as exc:
            logger.debug("Failed to force flush owned %s: %s", label, exc)
            return False
    if host_proxy is not None:
        return bool(host_proxy.force_flush(timeout_millis))
    ok = True
    for proc in processors:
        try:
            if proc.force_flush(timeout_millis) is False:
                ok = False
        except Exception as exc:
            logger.debug("Failed to force flush %s processor %s: %s", label, proc, exc)
            ok = False
    return ok


def _shutdown_signal(
    *,
    label: str,
    provider: Any,
    owned: bool,
    processors: Sequence[Any],
) -> None:
    if provider is None:
        return
    if owned:
        try:
            provider.shutdown()
        except Exception as exc:
            logger.debug("Failed to shut down owned %s: %s", label, exc)
        return
    for proc in processors:
        try:
            proc.shutdown()
        except Exception as exc:
            logger.debug("Failed to shut down attached %s processor %s: %s", label, proc, exc)


def force_flush(timeout_millis: int = 30000) -> bool:
    """Flush buffered spans, metrics, and logs without shutting down providers."""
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

    ok = _flush_signal(
        label="TracerProvider",
        provider=provider,
        owned=owned,
        host_proxy=host_proxy,
        processors=processors,
        timeout_millis=timeout_millis,
    )
    if meter_provider is not None and meter_owned:
        if not _flush_signal(
            label="MeterProvider",
            provider=meter_provider,
            owned=True,
            host_proxy=None,
            processors=(),
            timeout_millis=timeout_millis,
        ):
            ok = False
    if not _flush_signal(
        label="LoggerProvider",
        provider=logger_provider,
        owned=logger_owned,
        host_proxy=host_log_proxy,
        processors=log_processors,
        timeout_millis=timeout_millis,
    ):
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

    _shutdown_signal(
        label="TracerProvider",
        provider=provider,
        owned=owned,
        processors=old_procs or processors,
    )
    if meter_provider is not None and meter_owned:
        _shutdown_signal(
            label="MeterProvider",
            provider=meter_provider,
            owned=True,
            processors=(),
        )
    _shutdown_signal(
        label="LoggerProvider",
        provider=logger_provider,
        owned=logger_owned,
        processors=old_log_procs or log_processors,
    )
