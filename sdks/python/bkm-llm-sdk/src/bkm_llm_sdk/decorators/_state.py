"""Runtime configuration, safe primitive helpers, and per-span tracking state."""

from __future__ import annotations

import atexit
import gc
import json
import logging
import math
import os
import sys
import threading
import uuid
import weakref
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from types import MappingProxyType
from typing import Any

from opentelemetry import context
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.genai.types import ContentCapturingMode
from opentelemetry.util.genai.utils import get_content_capturing_mode

logger = logging.getLogger("bkm_llm_sdk.decorators")

_TRACER_NAME = "bkm_llm_sdk.decorators"
_CONTEXT_ATTRIBUTES_KEY = context.create_key("bkmonitor.llm.context_attributes")
_DEFAULT_MAX_CAPTURE_CHARS = 65536
_UNSET_STREAM_CAPTURE_CHARS = 1_048_576
_MAX_FALLBACK_IDS = 4096
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_MISSING = object()

_ANNOTATED_LOCK = threading.Lock()
_ANNOTATED_FIELDS: weakref.WeakKeyDictionary[Span, set[str]] = weakref.WeakKeyDictionary()
_ANNOTATED_FIELD_IDS: OrderedDict[int, set[str]] = OrderedDict()

_MAX_DEFERRED_FINALIZERS = 4096
_DEFERRED_FINALIZE_QUEUE: deque[Any] = deque()
_DEFERRED_ATEXIT_LOCK = threading.Lock()
_DEFERRED_ATEXIT_REGISTERED = False

_GC_ACTIVE_THREADS: dict[int, int] = {}
_GC_CALLBACK_REGISTERED = False
_EXPORT_TLS = threading.local()

_RUNTIME_CAPTURE_CONTENT: bool | None = None
_RUNTIME_MAX_CAPTURE_CHARS: int | None = None

IdentityValue = str | int | uuid.UUID | None


def _merge_context_attributes(ctx: Any, attrs: Mapping[str, Any]) -> Any:
    """Return a new OTel context with ``attrs`` merged into ``_CONTEXT_ATTRIBUTES_KEY``."""
    if not attrs:
        return ctx
    prev_attrs = context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
    merged_attrs = dict(prev_attrs) if isinstance(prev_attrs, Mapping) else {}
    merged_attrs.update(attrs)
    return context.set_value(_CONTEXT_ATTRIBUTES_KEY, MappingProxyType(merged_attrs), context=ctx)


def _gc_phase_callback(phase: str, _info: Any) -> None:
    tid = threading.get_ident()
    if phase == "start":
        _GC_ACTIVE_THREADS[tid] = _GC_ACTIVE_THREADS.get(tid, 0) + 1
    else:
        depth = _GC_ACTIVE_THREADS.get(tid, 0) - 1
        if depth <= 0:
            _GC_ACTIVE_THREADS.pop(tid, None)
        else:
            _GC_ACTIVE_THREADS[tid] = depth


def _ensure_gc_callback_registered() -> None:
    global _GC_CALLBACK_REGISTERED
    if _GC_CALLBACK_REGISTERED:
        return
    try:
        if _gc_phase_callback not in gc.callbacks:
            gc.callbacks.append(_gc_phase_callback)
        _GC_CALLBACK_REGISTERED = True
    except Exception:
        pass


_ensure_gc_callback_registered()


def _reset_after_fork() -> None:
    _GC_ACTIVE_THREADS.clear()
    _DEFERRED_FINALIZE_QUEUE.clear()
    _EXPORT_TLS.depth = 0


if hasattr(os, "register_at_fork"):
    try:
        os.register_at_fork(after_in_child=_reset_after_fork)
    except Exception:
        pass


def _mark_export_enter() -> None:
    _EXPORT_TLS.depth = getattr(_EXPORT_TLS, "depth", 0) + 1


def _mark_export_exit() -> None:
    depth = getattr(_EXPORT_TLS, "depth", 0) - 1
    _EXPORT_TLS.depth = depth if depth > 0 else 0


def _is_in_gc_or_reentrant_export() -> bool:
    return (
        _GC_ACTIVE_THREADS.get(threading.get_ident(), 0) > 0
        or getattr(_EXPORT_TLS, "depth", 0) > 0
    )


def _enqueue_deferred_callable(fn: Callable[[], None]) -> None:
    try:
        if sys.is_finalizing():
            return
        _ensure_deferred_atexit_registered()
        if len(_DEFERRED_FINALIZE_QUEUE) < _MAX_DEFERRED_FINALIZERS:
            _DEFERRED_FINALIZE_QUEUE.append(fn)
    except Exception:
        pass


def _drain_deferred_finalizers() -> None:
    if _is_in_gc_or_reentrant_export():
        return
    while _DEFERRED_FINALIZE_QUEUE:
        try:
            item = _DEFERRED_FINALIZE_QUEUE.popleft()
        except IndexError:
            break
        try:
            if callable(item):
                item()
            else:
                item.finalize()
        except Exception as err:
            logger.debug("Failed to drain deferred stream finalizer: %s", err)


def _ensure_deferred_atexit_registered() -> None:
    global _DEFERRED_ATEXIT_REGISTERED
    if _DEFERRED_ATEXIT_REGISTERED:
        return
    with _DEFERRED_ATEXIT_LOCK:
        if not _DEFERRED_ATEXIT_REGISTERED:
            atexit.register(_drain_deferred_finalizers)
            _DEFERRED_ATEXIT_REGISTERED = True


def _set_runtime_config(
    *,
    capture_content: bool | None = None,
    max_capture_chars: int | None = None,
) -> None:
    global _RUNTIME_CAPTURE_CONTENT, _RUNTIME_MAX_CAPTURE_CHARS
    _RUNTIME_CAPTURE_CONTENT = capture_content
    _RUNTIME_MAX_CAPTURE_CHARS = max_capture_chars


def _reset_runtime_config() -> None:
    global _RUNTIME_CAPTURE_CONTENT, _RUNTIME_MAX_CAPTURE_CHARS
    _RUNTIME_CAPTURE_CONTENT = None
    _RUNTIME_MAX_CAPTURE_CHARS = None


def _max_stream_capture_chars() -> int:
    if _RUNTIME_MAX_CAPTURE_CHARS is not None:
        return _RUNTIME_MAX_CAPTURE_CHARS
    for env_key in (
        "BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH",
        "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
    ):
        raw = os.environ.get(env_key)
        if not raw or not raw.strip():
            continue
        cleaned = raw.strip()
        if cleaned.lower() == "unset":
            return _UNSET_STREAM_CAPTURE_CHARS
        try:
            val = int(cleaned)
            if 0 < val <= sys.maxsize:
                return val
        except (TypeError, ValueError, OverflowError):
            continue
    return _DEFAULT_MAX_CAPTURE_CHARS


def _should_capture_content() -> bool:
    if _RUNTIME_CAPTURE_CONTENT is not None:
        return _RUNTIME_CAPTURE_CONTENT
    bk_flag = os.environ.get("BKMONITOR_LLM_TRACE_CONTENT")
    if bk_flag is not None and bk_flag.strip():
        return bk_flag.strip().lower() not in {"0", "false", "no", "off"}
    otel_flag = os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
    if otel_flag is None or not otel_flag.strip():
        return True
    try:
        mode = get_content_capturing_mode()
    except ValueError:
        return False
    return mode in (ContentCapturingMode.SPAN_ONLY, ContentCapturingMode.SPAN_AND_EVENT)


def _fallback_span_key(span: Span) -> int:
    try:
        ctx = span.get_span_context()
        span_id = getattr(ctx, "span_id", 0)
        if isinstance(span_id, int) and span_id != 0:
            return span_id
    except Exception:
        pass
    return id(span)


def _mark_annotated_fields(span: Span, *fields: str) -> None:
    if not fields:
        return
    with _ANNOTATED_LOCK:
        try:
            existing = _ANNOTATED_FIELDS.get(span)
            if existing is None:
                existing = set()
                _ANNOTATED_FIELDS[span] = existing
            existing.update(fields)
            return
        except TypeError:
            pass
        key = _fallback_span_key(span)
        existing = _ANNOTATED_FIELD_IDS.get(key)
        if existing is None:
            existing = set()
            _ANNOTATED_FIELD_IDS[key] = existing
        existing.update(fields)
        _ANNOTATED_FIELD_IDS.move_to_end(key)
        while len(_ANNOTATED_FIELD_IDS) > _MAX_FALLBACK_IDS:
            _ANNOTATED_FIELD_IDS.popitem(last=False)


def _consume_annotated_fields(span: Span) -> set[str]:
    with _ANNOTATED_LOCK:
        try:
            fields = _ANNOTATED_FIELDS.pop(span, None)
            if fields is not None:
                return fields
            return set()
        except TypeError:
            pass
        fields = _ANNOTATED_FIELD_IDS.pop(_fallback_span_key(span), None)
        return fields if fields is not None else set()


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


def _safe_json(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, default=_safe_str)
    except Exception:
        return _safe_str(obj)


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _enum_or_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        return value or None
    return _safe_str(value) or None


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        try:
            return obj.get(key, default)
        except Exception:
            return default
    try:
        return getattr(obj, key, default)
    except Exception:
        return default


def _iter_seq(value: Any) -> list[Any]:
    if value is None or isinstance(value, (str, bytes, bytearray, Mapping)):
        return []
    if isinstance(value, Sequence):
        try:
            return list(value)
        except Exception:
            return []
    return []


def _safe_detach(token: object | None) -> None:
    if token is None:
        return
    try:
        context.detach(token)  # type: ignore[arg-type]
    except Exception as exc:
        logger.debug("Failed to detach span context: %s", exc)


def _safe_end_span(span: Span | None, *, end_time: int | None = None) -> None:
    if span is None:
        return
    try:
        if end_time is None:
            span.end()
        else:
            span.end(end_time=end_time)
    except Exception as exc:
        logger.debug("Failed to end span: %s", exc)


def _safe_record_error(span: Span, exc: BaseException) -> None:
    try:
        if not span.is_recording():
            return
        if isinstance(exc, Exception):
            span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, _safe_str(exc)))
        span.set_attribute("error.type", type(exc).__qualname__)
    except Exception as err:
        logger.debug("Failed to record error on span: %s", err)


def _clean_identity_str(value: IdentityValue) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    if isinstance(value, int):
        if value.bit_length() > 1024:
            return None
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return None


def _is_valid_attr_scalar(val: Any) -> bool:
    if isinstance(val, bool):
        return True
    if isinstance(val, int):
        return _INT64_MIN <= val <= _INT64_MAX
    if isinstance(val, float):
        return math.isfinite(val)
    if isinstance(val, str):
        return True
    return False


def _sanitize_context_attributes(
    attributes: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(attributes, Mapping):
        return {}
    clean: dict[str, Any] = {}
    for raw_key, raw_val in attributes.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if not key or raw_val is None:
            continue
        if _is_valid_attr_scalar(raw_val):
            clean[key] = raw_val
        elif isinstance(raw_val, (list, tuple)):
            items = list(raw_val)
            if not items:
                clean[key] = ()
                continue
            first_type = bool if isinstance(items[0], bool) else type(items[0])
            if first_type in (bool, int, float, str) and all(
                (type(item) is first_type) and _is_valid_attr_scalar(item)
                for item in items
            ):
                clean[key] = tuple(items)
            else:
                clean[key] = _safe_json(items)
        elif isinstance(raw_val, (Mapping,)):
            clean[key] = json.dumps(raw_val, ensure_ascii=False, separators=(",", ":"), default=_safe_str)
        else:
            clean[key] = _safe_str(raw_val)
    return clean
