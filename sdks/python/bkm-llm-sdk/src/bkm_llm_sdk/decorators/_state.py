"""Runtime configuration, safe primitive helpers, per-span tracking, and deferred finalization state."""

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

logger = logging.getLogger("bkm_llm_sdk.decorators")

_TRACER_NAME = "bkm_llm_sdk.decorators"
_CONTEXT_ATTRIBUTES_KEY = context.create_key("bkmonitor.llm.context_attributes")
_CAPTURE_ENABLED_VALUES = {"SPAN_ONLY", "SPAN_AND_EVENT", "TRUE", "1", "YES", "ON"}
_DEFAULT_MAX_CAPTURE_CHARS = 65536
_UNSET_STREAM_CAPTURE_CHARS = 1_048_576
_MAX_FALLBACK_IDS = 4096
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_MISSING = object()

_ANNOTATED_LOCK = threading.Lock()
_ANNOTATED_SPANS: weakref.WeakSet[Span] = weakref.WeakSet()
_ANNOTATED_SPAN_IDS: OrderedDict[int, None] = OrderedDict()

_MAX_DEFERRED_FINALIZERS = 4096
_DEFERRED_FINALIZE_QUEUE: deque[Any] = deque()
_DEFERRED_ATEXIT_LOCK = threading.Lock()
_DEFERRED_ATEXIT_REGISTERED = False

_GC_ACTIVE_THREADS: dict[int, int] = {}
_GC_CALLBACK_REGISTERED = False
_EXPORT_TLS = threading.local()

_RUNTIME_CAPTURE_CONTENT: bool | None = None
_RUNTIME_MAX_CAPTURE_CHARS: int | None = None


def _merge_context_attributes(
    ctx: Any, attrs: Mapping[str, Any]
) -> Any:
    """Return a new OTel context with ``attrs`` merged into ``_CONTEXT_ATTRIBUTES_KEY``."""
    if not attrs:
        return ctx
    prev_attrs = context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
    merged_attrs = dict(prev_attrs) if isinstance(prev_attrs, Mapping) else {}
    merged_attrs.update(attrs)
    return context.set_value(
        _CONTEXT_ATTRIBUTES_KEY,
        MappingProxyType(merged_attrs),
        context=ctx,
    )


def _gc_phase_callback(
    phase: str,
    _info: Any,
    *,
    _get_ident: Callable[[], int] = threading.get_ident,
    _active_threads: dict[int, int] = _GC_ACTIVE_THREADS,
) -> None:
    tid = _get_ident()
    if phase == "start":
        _active_threads[tid] = _active_threads.get(tid, 0) + 1
    else:
        remaining = _active_threads.get(tid, 0) - 1
        if remaining <= 0:
            _active_threads.pop(tid, None)
        else:
            _active_threads[tid] = remaining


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


def _mark_export_enter() -> None:
    _EXPORT_TLS.depth = getattr(_EXPORT_TLS, "depth", 0) + 1


def _mark_export_exit() -> None:
    depth = getattr(_EXPORT_TLS, "depth", 0) - 1
    _EXPORT_TLS.depth = depth if depth > 0 else 0


def _is_in_gc_or_reentrant_export() -> bool:
    return threading.get_ident() in _GC_ACTIVE_THREADS or getattr(_EXPORT_TLS, "depth", 0) > 0


def _enqueue_deferred_callable(fn: Callable[[], None]) -> None:
    try:
        if sys.is_finalizing():
            return
        _ensure_deferred_atexit_registered()
        if len(_DEFERRED_FINALIZE_QUEUE) < _MAX_DEFERRED_FINALIZERS:
            _DEFERRED_FINALIZE_QUEUE.append(fn)
    except Exception:
        pass


def _clear_deferred_after_fork() -> None:
    _DEFERRED_FINALIZE_QUEUE.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_clear_deferred_after_fork)


def _drain_deferred_finalizers() -> None:
    if _is_in_gc_or_reentrant_export():
        return
    while _DEFERRED_FINALIZE_QUEUE:
        if _is_in_gc_or_reentrant_export():
            break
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
    return otel_flag.strip().upper() in _CAPTURE_ENABLED_VALUES


_ORIG_SHOULD_CAPTURE_CONTENT = _should_capture_content
_ORIG_MAX_STREAM_CAPTURE_CHARS = _max_stream_capture_chars


def get_should_capture_content() -> bool:
    pkg = sys.modules.get("bkm_llm_sdk.decorators")
    fn: Callable[[], bool] | None = getattr(pkg, "_should_capture_content", None) if pkg is not None else None
    if callable(fn) and fn is not _ORIG_SHOULD_CAPTURE_CONTENT:
        return fn()
    return _should_capture_content()


def get_max_stream_capture_chars() -> int:
    pkg = sys.modules.get("bkm_llm_sdk.decorators")
    fn: Callable[[], int] | None = getattr(pkg, "_max_stream_capture_chars", None) if pkg is not None else None
    if callable(fn) and fn is not _ORIG_MAX_STREAM_CAPTURE_CHARS:
        return fn()
    return _max_stream_capture_chars()


def _fallback_span_key(span: Span) -> int:
    try:
        ctx = span.get_span_context()
        span_id = getattr(ctx, "span_id", 0)
        if isinstance(span_id, int) and span_id != 0:
            return span_id
    except Exception:
        pass
    return id(span)


def _mark_output_annotated(span: Span) -> None:
    with _ANNOTATED_LOCK:
        try:
            _ANNOTATED_SPANS.add(span)
            return
        except TypeError:
            pass
        key = _fallback_span_key(span)
        _ANNOTATED_SPAN_IDS[key] = None
        _ANNOTATED_SPAN_IDS.move_to_end(key)
        while len(_ANNOTATED_SPAN_IDS) > _MAX_FALLBACK_IDS:
            _ANNOTATED_SPAN_IDS.popitem(last=False)


def _consume_output_annotated(span: Span) -> bool:
    with _ANNOTATED_LOCK:
        try:
            if span in _ANNOTATED_SPANS:
                _ANNOTATED_SPANS.discard(span)
                return True
            return False
        except TypeError:
            return _ANNOTATED_SPAN_IDS.pop(_fallback_span_key(span), _MISSING) is not _MISSING


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


def _safe_json(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=_safe_str)
    except Exception:
        return _safe_str(value)


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except Exception:
        return None


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    try:
        if isinstance(obj, dict):
            return obj.get(key, default)
        if hasattr(obj, "get") and not isinstance(obj, type):
            try:
                from collections.abc import Mapping

                if isinstance(obj, Mapping):
                    return obj.get(key, default)
            except Exception:
                pass
        return getattr(obj, key, default)
    except Exception:
        return default


def _enum_or_str(value: Any) -> str:
    try:
        if isinstance(value, Enum):
            return _safe_str(value.value)
    except Exception:
        pass
    return _safe_str(value)


def _iter_seq(value: Any) -> list[Any] | None:
    try:
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
            return None
        return list(value)
    except Exception:
        return None


def _record_span_error(span: Span, exc: BaseException) -> None:
    try:
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, _safe_str(exc)))
        span.set_attribute("error.type", type(exc).__qualname__)
    except Exception as err:
        logger.debug("Failed to record exception on span: %s", err)


def _safe_record_error(span: Span | None, exc: BaseException) -> None:
    if span is None:
        return
    _record_span_error(span, exc)


def _safe_end_span(span: Span | None, *, end_time: int | None = None) -> None:
    if span is None:
        return
    try:
        if end_time is not None:
            try:
                span.end(end_time=end_time)
            except TypeError:
                span.end()
        else:
            span.end()
    except Exception as err:
        logger.debug("Failed to end span: %s", err)


def _safe_detach(token: object | None) -> None:
    if token is None:
        return
    try:
        context.detach(token)  # type: ignore[arg-type]
    except Exception:
        pass


IdentityValue = str | int | uuid.UUID | None


def _clean_identity_str(value: IdentityValue) -> str | None:
    """Normalize an identity value (session_id / conversation_id / user_id) to a stripped non-empty str."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, uuid.UUID)):
        try:
            stripped = (value if isinstance(value, str) else str(value)).strip()
        except Exception:
            return None
        return stripped or None
    return None


def _sanitize_context_attributes(attributes: Any) -> dict[str, Any]:
    """Normalize arbitrary context attributes to OTel-safe primitives (fail-open)."""
    if attributes is None:
        return {}
    try:
        if isinstance(attributes, Mapping) or callable(getattr(attributes, "items", None)):
            pairs_source = attributes.items()
        elif not isinstance(attributes, (str, bytes, bytearray)):
            pairs_source = attributes
        else:
            return {}
        raw_items: list[tuple[Any, Any]] = []
        for pair in pairs_source:
            if isinstance(pair, (str, bytes, bytearray)):
                return {}
            key, value = pair
            raw_items.append((key, value))
    except Exception:
        return {}

    out: dict[str, Any] = {}
    for raw_key, value in raw_items:
        if raw_key is None or value is None:
            continue
        try:
            clean_key = (raw_key if isinstance(raw_key, str) else str(raw_key)).strip()
        except Exception:
            continue
        if not clean_key:
            continue

        if clean_key in {"user.id", "gen_ai.conversation.id"}:
            cleaned_id = _clean_identity_str(value)
            if cleaned_id is not None:
                out[clean_key] = cleaned_id
            continue
        if clean_key == "gen_ai.session.id":
            cleaned_id = _clean_identity_str(value)
            if cleaned_id is not None:
                out.setdefault("gen_ai.conversation.id", cleaned_id)
            continue

        try:
            if isinstance(value, bool):
                out[clean_key] = value
            elif isinstance(value, int):
                out[clean_key] = value if (_INT64_MIN <= value <= _INT64_MAX) else _safe_str(value)
            elif isinstance(value, float):
                out[clean_key] = value if math.isfinite(value) else _safe_str(value)
            elif isinstance(value, str):
                out[clean_key] = value
            elif isinstance(value, uuid.UUID):
                out[clean_key] = _safe_str(value)
            else:
                out[clean_key] = _safe_json(value)
        except Exception:
            continue
    return out
