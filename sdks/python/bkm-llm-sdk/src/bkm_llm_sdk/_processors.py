"""Swappable OTel processors, context-attribute propagation, and internal log filtering."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any, Generic, TypeVar

from opentelemetry import context as otel_context
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.sdk._logs import LogRecordProcessor
from opentelemetry.sdk.trace import SpanProcessor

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

_P = TypeVar("_P")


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


class _SwappableBase(Generic[_P]):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processors: tuple[_P, ...] = ()

    def swap(self, new_processors: tuple[_P, ...]) -> tuple[_P, ...]:
        with self._lock:
            old = self._processors
            self._processors = new_processors
            return old

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        with self._lock:
            procs = self._processors
        ok = True
        for proc in procs:
            try:
                if proc.force_flush(timeout_millis) is False:  # type: ignore[attr-defined]
                    ok = False
            except Exception as exc:
                logger.debug("Failed to flush attached processor %s: %s", proc, exc)
                ok = False
        return ok

    def shutdown(self) -> None:
        for proc in self.swap(()):
            try:
                proc.shutdown()  # type: ignore[attr-defined]
            except Exception as exc:
                logger.debug("Failed to shut down attached processor %s: %s", proc, exc)


class _SwappableSpanProcessor(_SwappableBase[SpanProcessor], SpanProcessor):
    """Single removable SpanProcessor slot attached to a host TracerProvider."""

    def on_start(self, span: object, parent_context: object = None) -> None:
        for proc in self._processors:
            proc.on_start(span, parent_context=parent_context)  # type: ignore[arg-type]

    def on_end(self, span: object) -> None:
        for proc in self._processors:
            proc.on_end(span)  # type: ignore[arg-type]


class _SwappableLogRecordProcessor(_SwappableBase[LogRecordProcessor], LogRecordProcessor):
    """Single removable LogRecordProcessor slot attached to a host LoggerProvider."""

    def on_emit(self, log_record: Any) -> None:
        for proc in self._processors:
            proc.on_emit(log_record)

    def enabled(self, **kwargs: Any) -> bool:
        procs = self._processors
        return bool(procs) and any(proc.enabled(**kwargs) for proc in procs)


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
