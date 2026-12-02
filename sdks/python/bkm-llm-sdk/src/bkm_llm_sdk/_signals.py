"""OTel Metrics, Logs, and auto-instrumentor setup helpers."""

from __future__ import annotations

import importlib.util
import logging
import sys
import warnings
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Any

from opentelemetry import _logs, metrics
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from ._exporters import _build_otlp_log_exporter, _build_otlp_metric_exporter
from ._processors import _OtelInternalLogFilter, _SwappableLogRecordProcessor

logger = logging.getLogger("bkm_llm_sdk.sdk")


@dataclass(frozen=True)
class _LogSetupResult:
    provider: Any
    owned: bool
    processors: list[LogRecordProcessor]
    active_host_proxy: _SwappableLogRecordProcessor | None
    attached_handler: tuple[logging.Logger, logging.Handler] | None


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


def _has_native_google_adk_otel() -> bool:
    if "google.adk.telemetry" in sys.modules:
        return sys.modules["google.adk.telemetry"] is not None
    try:
        return importlib.util.find_spec("google.adk.telemetry") is not None
    except Exception:
        return False


def _activate_instrumentors(
    *,
    entry_points_fn: Callable[..., Any] = entry_points,
    has_native_google_adk_fn: Callable[[], bool] = _has_native_google_adk_otel,
) -> list[str]:
    """Discover and activate installed OpenTelemetry/LoongSuite instrumentors safely."""
    activated: list[str] = []
    try:
        discovered = list(entry_points_fn(group="opentelemetry_instrumentor"))
    except Exception as exc:
        logger.debug("Failed to discover opentelemetry_instrumentor entry points: %s", exc)
        return activated

    for ep in discovered:
        try:
            if ep.name.strip().lower() in {"google-adk", "google_adk"} and has_native_google_adk_fn():
                continue
            inst = ep.load()()
            if not getattr(inst, "is_instrumented_by_opentelemetry", False):
                inst.instrument()
            if getattr(inst, "is_instrumented_by_opentelemetry", False):
                activated.append(ep.name)
        except Exception as exc:
            logger.debug("Skipped instrumentor %s: %s", getattr(ep, "name", ep), exc)
    return activated


def _setup_metrics_provider(
    *,
    resource_factory: Callable[[], Resource],
    explicit_endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    shutdown_meter_providers: weakref.WeakSet[object],
    build_metric_exporter: Callable[..., MetricExporter] = _build_otlp_metric_exporter,
    metric_reader_cls: Any = PeriodicExportingMetricReader,
) -> MeterProvider | None:
    existing_mp = metrics.get_meter_provider()
    if _weak_has(shutdown_meter_providers, existing_mp):
        logger.warning("Global OpenTelemetry MeterProvider was already shut down; skipping Metrics setup.")
        return None
    if type(existing_mp).__name__ != "_ProxyMeterProvider":
        logger.info("Detected existing OpenTelemetry MeterProvider (%s); leaving unchanged.", type(existing_mp).__name__)
        return None

    reader: Any = None
    mp: MeterProvider | None = None
    exporter: MetricExporter | None = None
    try:
        exporter = build_metric_exporter(endpoint=explicit_endpoint, api_key=api_key, headers=headers)
        reader = metric_reader_cls(exporter)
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


def _setup_logs_provider(
    *,
    resource_factory: Callable[[], Resource],
    explicit_endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    shutdown_logger_providers: weakref.WeakSet[object],
    host_log_proxies: weakref.WeakKeyDictionary[object, _SwappableLogRecordProcessor],
    build_log_exporter: Callable[..., LogRecordExporter] = _build_otlp_log_exporter,
    batch_log_processor_cls: Any = BatchLogRecordProcessor,
) -> _LogSetupResult | None:
    existing_lp = _logs.get_logger_provider()
    if _weak_has(shutdown_logger_providers, existing_lp):
        logger.warning("Global OpenTelemetry LoggerProvider was already shut down; skipping Logs setup.")
        return None

    is_proxy = type(existing_lp).__name__ == "ProxyLoggerProvider"
    if not is_proxy and not callable(getattr(existing_lp, "add_log_record_processor", None)):
        logger.info("Detected existing non-SDK LoggerProvider (%s); leaving unchanged.", type(existing_lp).__name__)
        return None

    def _build_handler(provider: Any) -> LoggingHandler:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=r".*LoggingHandler.*deprecated.*", category=DeprecationWarning)
            handler = LoggingHandler(level=logging.INFO, logger_provider=provider)
        handler.addFilter(_OtelInternalLogFilter())
        return handler

    target_logger = logging.getLogger()
    exporter: LogRecordExporter | None = None
    log_proc: LogRecordProcessor | None = None
    lp: LoggerProvider | None = None
    proc_attached = False
    log_proxy: _SwappableLogRecordProcessor | None = None
    prev_procs: tuple[LogRecordProcessor, ...] = ()
    swapped = False
    try:
        exporter = build_log_exporter(endpoint=explicit_endpoint, api_key=api_key, headers=headers)
        log_proc = batch_log_processor_cls(exporter)

        if not is_proxy:
            handler = _build_handler(existing_lp)
            log_proxy = host_log_proxies.get(existing_lp) if isinstance(existing_lp, object) else None
            if log_proxy is None:
                log_proxy = _SwappableLogRecordProcessor()
                existing_lp.add_log_record_processor(log_proxy)  # type: ignore[attr-defined]
                try:
                    host_log_proxies[existing_lp] = log_proxy
                except TypeError:
                    pass
            prev_procs = log_proxy.swap((log_proc,))
            swapped = True
            target_logger.addHandler(handler)
            return _LogSetupResult(existing_lp, False, [log_proc], log_proxy, (target_logger, handler))

        lp = LoggerProvider(resource=resource_factory(), shutdown_on_exit=False)
        handler = _build_handler(lp)
        lp.add_log_record_processor(log_proc)
        proc_attached = True
        _logs.set_logger_provider(lp)
        if _logs.get_logger_provider() is not lp:
            logger.warning("Global OpenTelemetry LoggerProvider changed concurrently during init(); aborting.")
            lp.shutdown()
            return None
        target_logger.addHandler(handler)
        return _LogSetupResult(lp, True, [log_proc], None, (target_logger, handler))
    except Exception:
        if swapped and log_proxy is not None:
            try:
                log_proxy.swap(prev_procs)
            except Exception:
                pass
        if lp is not None:
            if _logs.get_logger_provider() is lp:
                _weak_add(shutdown_logger_providers, lp)
            _safe_shutdown(lp)
        _safe_shutdown(log_proc if not proc_attached else None, exporter if log_proc is None else None)
        raise
