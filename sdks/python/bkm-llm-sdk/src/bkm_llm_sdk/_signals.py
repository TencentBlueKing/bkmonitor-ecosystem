"""OTel Metrics, Logs, and auto-instrumentor setup helpers."""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import warnings
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import _logs, metrics
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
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

from ._env import (
    _DEFAULT_METRIC_EXPORT_INTERVAL_MS,
    _clean_str,
    _parse_positive_number,
    _resolve_batch_processor_kwargs,
    _resolve_log_record_limits,
)
from ._exporters import (
    _build_otlp_log_exporter,
    _build_otlp_metric_exporter,
    _resolve_signal_endpoint_and_protocol,
)
from ._processors import _OtelInternalLogFilter, _SwappableLogRecordProcessor

logger = logging.getLogger("bkm_llm_sdk.sdk")


@dataclass(frozen=True)
class _LogSetupResult:
    provider: Any
    owned: bool
    processors: list[LogRecordProcessor]
    active_host_proxy: _SwappableLogRecordProcessor | None
    attached_handler: tuple[logging.Logger, logging.Handler] | None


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
    *,
    entry_points_fn: Callable[..., Any] = entry_points,
    has_native_google_adk_fn: Callable[[], bool] = _has_native_google_adk_otel,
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
        discovered = list(entry_points_fn(group="opentelemetry_instrumentor"))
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
                and has_native_google_adk_fn()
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


def _setup_metrics_provider(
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
    shutdown_meter_providers: weakref.WeakSet[object],
    build_metric_exporter: Callable[..., MetricExporter] = _build_otlp_metric_exporter,
    metric_reader_cls: Any = PeriodicExportingMetricReader,
) -> MeterProvider | None:
    existing_mp = metrics.get_meter_provider()
    try:
        mp_already_shutdown = existing_mp in shutdown_meter_providers
    except TypeError:
        mp_already_shutdown = False
    if mp_already_shutdown:
        logger.warning(
            "Global OpenTelemetry MeterProvider was already shut down; skipping Metrics setup."
        )
        return None

    if type(existing_mp).__name__ != "_ProxyMeterProvider":
        logger.info(
            "Detected existing OpenTelemetry MeterProvider (%s); leaving host MeterProvider unchanged.",
            type(existing_mp).__name__,
        )
        return None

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
                owned_metric_exporter = build_metric_exporter(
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

            reader = metric_reader_cls(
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
            return None
        return mp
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


def _setup_logs_provider(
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
    shutdown_logger_providers: weakref.WeakSet[object],
    host_log_proxies: weakref.WeakKeyDictionary[object, _SwappableLogRecordProcessor],
    build_log_exporter: Callable[..., LogRecordExporter] = _build_otlp_log_exporter,
    batch_log_processor_cls: Any = BatchLogRecordProcessor,
) -> _LogSetupResult | None:
    existing_lp = _logs.get_logger_provider()
    try:
        lp_already_shutdown = existing_lp in shutdown_logger_providers
    except TypeError:
        lp_already_shutdown = False
    if lp_already_shutdown:
        logger.warning(
            "Global OpenTelemetry LoggerProvider was already shut down; skipping Logs setup."
        )
        return None

    is_proxy = type(existing_lp).__name__ == "ProxyLoggerProvider"
    if not is_proxy and not callable(
        getattr(existing_lp, "add_log_record_processor", None)
    ):
        logger.info(
            "Detected existing non-SDK LoggerProvider (%s); leaving host LoggerProvider unchanged.",
            type(existing_lp).__name__,
        )
        return None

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
            owned_log_exporter = build_log_exporter(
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
            log_proc = batch_log_processor_cls(inner_log_exporter, **blrp_kwargs)

        if not is_proxy:
            attached_handler = _build_handler(existing_lp)
            try:
                log_proxy = host_log_proxies.get(existing_lp)
            except TypeError:
                log_proxy = None
            if log_proxy is None:
                log_proxy = _SwappableLogRecordProcessor()
                existing_lp.add_log_record_processor(log_proxy)  # type: ignore[attr-defined]
                try:
                    host_log_proxies[existing_lp] = log_proxy
                except TypeError:
                    pass
            prev_proxy_procs = log_proxy.swap((log_proc,))
            swapped_host_proxy = True
            handler_entry: tuple[logging.Logger, logging.Handler] | None = None
            if attached_handler is not None and target_logger is not None:
                target_logger.addHandler(attached_handler)
                handler_entry = (target_logger, attached_handler)
            return _LogSetupResult(
                provider=existing_lp,
                owned=False,
                processors=[log_proc],
                active_host_proxy=log_proxy,
                attached_handler=handler_entry,
            )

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
            return None
        handler_entry = None
        if attached_handler is not None and target_logger is not None:
            target_logger.addHandler(attached_handler)
            handler_entry = (target_logger, attached_handler)
        return _LogSetupResult(
            provider=lp,
            owned=True,
            processors=[log_proc],
            active_host_proxy=None,
            attached_handler=handler_entry,
        )
    except Exception:
        if swapped_host_proxy and log_proxy is not None:
            try:
                log_proxy.swap(prev_proxy_procs)
            except Exception:
                pass
        if lp is not None:
            if _logs.get_logger_provider() is lp:
                try:
                    shutdown_logger_providers.add(lp)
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
