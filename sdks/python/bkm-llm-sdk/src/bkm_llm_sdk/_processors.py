"""Swappable OTel processors, context-attribute propagation, and internal log filtering."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk.trace import SpanProcessor

from . import decorators as _decorators
from .decorators._state import _CONTEXT_ATTRIBUTES_KEY

logger = logging.getLogger("bkm_llm_sdk.sdk")

_OTEL_INTERNAL_LOG_PREFIXES = (
    "opentelemetry",
    "urllib3",
    "requests",
    "charset_normalizer",
    "http.client",
    "grpc",
    "bkm_llm_sdk",
)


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
