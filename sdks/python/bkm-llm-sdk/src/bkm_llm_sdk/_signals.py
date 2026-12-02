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


def _has_native_google_adk_otel() -> bool:
    if "google.adk.telemetry" in sys.modules:
        return sys.modules["google.adk.telemetry"] is not None
    try:
        return importlib.util.find_spec("google.adk.telemetry") is not None
    except Exception as exc:
        logger.debug("Failed to probe google.adk.telemetry spec: %s", exc)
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
            ep_name = ep.name.strip().lower()
            if ep_name in {"google-adk", "google_adk"} and has_native_google_adk_fn():
                logger.debug(
                    "Skipping %s instrumentor: native google.adk.telemetry OTel is present.",
                    ep.name,
                )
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
    try:
        mp_already_shutdown = existing_mp in shutdown_meter_providers
    except TypeError:
        mp_already_shutdown = False
    if mp_already_shutdown:
        logger.warning("Global OpenTelemetry MeterProvider was already shut down; skipping Metrics setup.")
        return None

    if type(existing_mp).__name__ != "_ProxyMeterProvider":
        logger.info(
            "Detected existing OpenTelemetry MeterProvider (%s); leaving host MeterProvider unchanged.",
            type(existing_mp).__name__,
        )
        return None

    reader: Any = None
    mp: MeterProvider | None = None
    owned_exporter: MetricExporter | None = None
    try:
        owned_exporter = build_metric_exporter(
            endpoint=explicit_endpoint,
            api_key=api_key,
            headers=headers,
        )
        reader = metric_reader_cls(owned_exporter)
        mp = MeterProvider(
            resource=resource_factory(),
            metric_readers=[reader],
            shutdown_on_exit=False,
        )
        metrics.set_meter_provider(mp)
        if metrics.get_meter_provider() is not mp:
            logger.warning("Global OpenTelemetry MeterProvider changed concurrently during init(); aborting.")
            mp.shutdown()
            return None
        return mp
    except Exception:
        for obj in (mp, reader, owned_exporter):
            if obj is not None:
                try:
                    obj.shutdown()
                except Exception:
                    pass
                break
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
    try:
        lp_already_shutdown = existing_lp in shutdown_logger_providers
    except TypeError:
        lp_already_shutdown = False
    if lp_already_shutdown:
        logger.warning("Global OpenTelemetry LoggerProvider was already shut down; skipping Logs setup.")
        return None

    is_proxy = type(existing_lp).__name__ == "ProxyLoggerProvider"
    if not is_proxy and not callable(getattr(existing_lp, "add_log_record_processor", None)):
        logger.info(
            "Detected existing non-SDK LoggerProvider (%s); leaving host LoggerProvider unchanged.",
            type(existing_lp).__name__,
        )
        return None

    target_logger = logging.getLogger()

    def _build_handler(provider: Any) -> LoggingHandler:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=r".*LoggingHandler.*deprecated.*", category=DeprecationWarning)
            handler = LoggingHandler(level=logging.INFO, logger_provider=provider)
        handler.addFilter(_OtelInternalLogFilter())
        return handler

    owned_exporter: LogRecordExporter | None = None
    log_proc: LogRecordProcessor | None = None
    lp: LoggerProvider | None = None
    proc_attached = False
    log_proxy: _SwappableLogRecordProcessor | None = None
    prev_proxy_procs: tuple[LogRecordProcessor, ...] = ()
    swapped_host_proxy = False
    try:
        owned_exporter = build_log_exporter(
            endpoint=explicit_endpoint,
            api_key=api_key,
            headers=headers,
        )
        log_proc = batch_log_processor_cls(owned_exporter)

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
            target_logger.addHandler(attached_handler)
            return _LogSetupResult(
                provider=existing_lp,
                owned=False,
                processors=[log_proc],
                active_host_proxy=log_proxy,
                attached_handler=(target_logger, attached_handler),
            )

        lp = LoggerProvider(resource=resource_factory(), shutdown_on_exit=False)
        attached_handler = _build_handler(lp)
        lp.add_log_record_processor(log_proc)
        proc_attached = True
        _logs.set_logger_provider(lp)
        if _logs.get_logger_provider() is not lp:
            logger.warning("Global OpenTelemetry LoggerProvider changed concurrently during init(); aborting.")
            lp.shutdown()
            return None
        target_logger.addHandler(attached_handler)
        return _LogSetupResult(
            provider=lp,
            owned=True,
            processors=[log_proc],
            active_host_proxy=None,
            attached_handler=(target_logger, attached_handler),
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
        if not proc_attached and log_proc is not None:
            try:
                log_proc.shutdown()
            except Exception:
                pass
        elif log_proc is None and owned_exporter is not None:
            try:
                owned_exporter.shutdown()
            except Exception:
                pass
        raise
