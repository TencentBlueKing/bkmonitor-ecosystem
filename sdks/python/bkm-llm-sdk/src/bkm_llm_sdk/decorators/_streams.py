"""Streaming response detection, OpenAI-compatible accumulator, and sync/async stream proxies."""

from __future__ import annotations

import io
import json
import logging
import sys
import threading
import timeit
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import Any

from opentelemetry.util.genai.extended_handler import ExtendedTelemetryHandler
from opentelemetry.util.genai.types import (
    Error,
    LLMInvocation,
    MessagePart,
    OutputMessage,
    Reasoning,
    Text,
    ToolCall,
)

from ._messages import _extract_stream_chunk
from ._state import (
    _DEFERRED_FINALIZE_QUEUE,
    _MAX_DEFERRED_FINALIZERS,
    _consume_annotated_fields,
    _drain_deferred_finalizers,
    _ensure_deferred_atexit_registered,
    _extract_attr,
    _safe_str,
)

logger = logging.getLogger("bkm_llm_sdk.decorators")

_HTTP_RESPONSE_MODULES = ("requests.models", "httpx._models", "aiohttp.client_reqrep", "urllib3.response")


def _is_llm_stream(obj: Any) -> bool:
    if obj is None or isinstance(obj, (str, bytes, bytearray, Mapping, Sequence, io.IOBase)):
        return False
    cls = type(obj)
    mod = getattr(cls, "__module__", "") or ""
    if any(mod == m or mod.startswith(f"{m}.") for m in _HTTP_RESPONSE_MODULES):
        return False
    if hasattr(obj, "status_code") and any(
        hasattr(obj, attr) for attr in ("iter_content", "iter_bytes", "iter_lines", "json", "text")
    ):
        return False
    # Exclude Pydantic BaseModel subclasses whose __iter__ yields (field, value) pairs
    if hasattr(cls, "model_fields") or hasattr(cls, "__fields__"):
        return False
    if isinstance(obj, (Iterator, AsyncIterator)):
        return True
    has_sync_cm = callable(getattr(cls, "__enter__", None)) and callable(getattr(cls, "__exit__", None))
    has_async_cm = callable(getattr(cls, "__aenter__", None)) and callable(getattr(cls, "__aexit__", None))
    if has_sync_cm or has_async_cm:
        return callable(getattr(cls, "__iter__", None)) or callable(getattr(cls, "__aiter__", None))
    return False


class _StreamAccumulator:
    """Accumulates OpenAI-compatible streaming deltas and finalizes an LLMInvocation via LoongSuite handler."""

    def __init__(
        self,
        handler: ExtendedTelemetryHandler,
        invocation: LLMInvocation,
        *,
        capture_content: bool = True,
        max_chars: int = 65536,
        backfill_request_model: bool = False,
    ) -> None:
        self._handler = handler
        self._invocation = invocation
        self._capture_content = capture_content
        self._max_chars = max_chars
        self._backfill_request_model = backfill_request_model
        self._lock = threading.Lock()
        self._ended = False

        self._text_parts: list[str] = []
        self._text_chars = 0
        self._reasoning_parts: list[str] = []
        self._reasoning_chars = 0
        self._tool_calls: dict[int, dict[str, Any]] = {}
        self._tool_arg_chars = 0
        self._finish_reason: str | None = None

    def _append_bounded(self, buf: list[str], current_len: int, piece: str) -> int:
        if not piece or current_len >= self._max_chars:
            return current_len
        rem = self._max_chars - current_len
        clipped = piece[:rem]
        buf.append(clipped)
        return current_len + len(clipped)

    def on_chunk(self, chunk: Any) -> None:
        pieces = _extract_stream_chunk(chunk)
        if not pieces:
            return
        with self._lock:
            if self._ended:
                return
            inv = self._invocation
            if inv.monotonic_first_token_s is None and (
                pieces.get("text") or pieces.get("reasoning") or pieces.get("tool_calls")
            ):
                inv.monotonic_first_token_s = timeit.default_timer()
            if pieces.get("model"):
                inv.response_model_name = pieces["model"]
                if self._backfill_request_model:
                    inv.request_model = pieces["model"]
            if pieces.get("id"):
                inv.response_id = pieces["id"]
            if pieces.get("finish_reason"):
                self._finish_reason = pieces["finish_reason"]
            if pieces.get("input_tokens") is not None:
                inv.input_tokens = pieces["input_tokens"]
            if pieces.get("output_tokens") is not None:
                inv.output_tokens = pieces["output_tokens"]
            if pieces.get("cache_read") is not None:
                inv.usage_cache_read_input_tokens = pieces["cache_read"]
            if pieces.get("cache_creation") is not None:
                inv.usage_cache_creation_input_tokens = pieces["cache_creation"]
            if pieces.get("reasoning_tokens") is not None:
                inv.attributes["gen_ai.usage.reasoning.output_tokens"] = pieces["reasoning_tokens"]

            if not self._capture_content:
                return
            if pieces.get("text"):
                self._text_chars = self._append_bounded(self._text_parts, self._text_chars, pieces["text"])
            if pieces.get("reasoning"):
                self._reasoning_chars = self._append_bounded(
                    self._reasoning_parts, self._reasoning_chars, pieces["reasoning"]
                )
            for tc in pieces.get("tool_calls", ()):
                idx = tc["index"]
                slot = self._tool_calls.setdefault(idx, {"id": None, "name": "", "arguments": []})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                if tc.get("name") and tc["name"] != slot["name"]:
                    slot["name"] += tc["name"]
                if tc.get("arguments") is not None:
                    self._tool_arg_chars = self._append_bounded(
                        slot["arguments"], self._tool_arg_chars, str(tc["arguments"])
                    )

    def finalize(self, error: BaseException | None = None) -> None:
        with self._lock:
            if self._ended:
                return
            self._ended = True
            inv = self._invocation
            if self._finish_reason:
                inv.finish_reasons = [self._finish_reason]

            annotated = _consume_annotated_fields(inv.span) if inv.span is not None else set()
            if "input" in annotated:
                inv.input_messages = []
                inv.system_instruction = []
            if "user_id" in annotated:
                inv.attributes.pop("user.id", None)
            if self._capture_content and "output" not in annotated:
                parts: list[MessagePart] = []
                if self._reasoning_parts:
                    parts.append(Reasoning(content="".join(self._reasoning_parts)))
                if self._text_parts:
                    parts.append(Text(content="".join(self._text_parts)))
                for idx in sorted(self._tool_calls):
                    slot = self._tool_calls[idx]
                    raw_args = "".join(slot["arguments"])
                    try:
                        parsed_args: Any = json.loads(raw_args) if raw_args else {}
                    except Exception:
                        parsed_args = raw_args
                    parts.append(ToolCall(name=slot["name"], arguments=parsed_args, id=slot["id"]))
                if parts or self._finish_reason:
                    inv.output_messages = [
                        OutputMessage(role="assistant", parts=parts, finish_reason=self._finish_reason or "")
                    ]

        try:
            if error is not None:
                if inv.span is not None and inv.span.is_recording() and isinstance(error, Exception):
                    inv.span.record_exception(error)
                self._handler.fail_llm(inv, Error(message=_safe_str(error), type=type(error)))
            else:
                self._handler.stop_llm(inv)
        except Exception as err:
            logger.debug("Failed to finalize streaming LLMInvocation: %s", err)


def _enqueue_abandoned_acc(acc: _StreamAccumulator | None) -> None:
    try:
        if sys.is_finalizing():
            return
        if acc is not None and not acc._ended:
            _ensure_deferred_atexit_registered()
            if len(_DEFERRED_FINALIZE_QUEUE) < _MAX_DEFERRED_FINALIZERS:
                _DEFERRED_FINALIZE_QUEUE.append(acc)
    except Exception:
        pass


class _BaseLLMStreamProxy:
    def __init__(self, stream: Any, acc: _StreamAccumulator) -> None:
        self._sync_stream = stream
        self._async_stream = stream
        self._active_stream = stream
        self._cm = stream
        self._acc = acc
        self._sync_iterator: Iterator[Any] | None = None
        self._async_iterator: AsyncIterator[Any] | None = None

    def _finalize_and_drain(self, exc: BaseException | None = None) -> None:
        self._acc.finalize(None if isinstance(exc, GeneratorExit) else exc)
        _drain_deferred_finalizers()

    def __del__(self) -> None:
        _enqueue_abandoned_acc(getattr(self, "_acc", None))

    def __getattr__(self, item: str) -> Any:
        return getattr(self._active_stream, item)


class _SyncStreamMixin(_BaseLLMStreamProxy):
    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        try:
            if self._sync_iterator is None:
                self._sync_iterator = iter(self._sync_stream)
            chunk = next(self._sync_iterator)
        except (StopIteration, GeneratorExit):
            self._finalize_and_drain()
            raise
        except BaseException as exc:
            self._finalize_and_drain(exc)
            raise
        try:
            self._acc.on_chunk(chunk)
        except Exception as err:
            logger.debug("Failed to process stream chunk: %s", err)
        return chunk

    def close(self) -> None:
        close_exc: BaseException | None = None
        try:
            close_fn = _extract_attr(self._sync_stream, "close")
            if callable(close_fn):
                close_fn()
        except BaseException as exc:
            close_exc = exc
            raise
        finally:
            self._finalize_and_drain(close_exc)

    def __enter__(self) -> Any:
        enter_fn = getattr(type(self._cm), "__enter__", None)
        if callable(enter_fn):
            try:
                entered = enter_fn(self._cm)
            except BaseException as exc:
                self._finalize_and_drain(exc)
                raise
            if entered is not None and entered is not self._sync_stream:
                self._sync_stream = entered
                self._active_stream = entered
                self._sync_iterator = None
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> Any:
        res = None
        exit_exc: BaseException | None = exc
        try:
            exit_fn = getattr(type(self._cm), "__exit__", None)
            if callable(exit_fn):
                res = exit_fn(self._cm, exc_type, exc, tb)
        except BaseException as inner_exc:
            if exit_exc is None:
                exit_exc = inner_exc
            raise
        finally:
            self._finalize_and_drain(exit_exc)
        return res


class _AsyncStreamMixin(_BaseLLMStreamProxy):
    def __aiter__(self) -> Any:
        return self

    async def __anext__(self) -> Any:
        try:
            if self._async_iterator is None:
                self._async_iterator = aiter(self._async_stream)
            chunk = await anext(self._async_iterator)
        except (StopAsyncIteration, GeneratorExit):
            self._finalize_and_drain()
            raise
        except BaseException as exc:
            self._finalize_and_drain(exc)
            raise
        try:
            self._acc.on_chunk(chunk)
        except Exception as err:
            logger.debug("Failed to process async stream chunk: %s", err)
        return chunk

    async def aclose(self) -> None:
        close_exc: BaseException | None = None
        try:
            aclose_fn = _extract_attr(self._async_stream, "aclose")
            if callable(aclose_fn):
                await aclose_fn()
        except BaseException as exc:
            close_exc = exc
            raise
        finally:
            self._finalize_and_drain(close_exc)

    async def __aenter__(self) -> Any:
        aenter_fn = getattr(type(self._cm), "__aenter__", None)
        if callable(aenter_fn):
            try:
                entered = await aenter_fn(self._cm)
            except BaseException as exc:
                self._finalize_and_drain(exc)
                raise
            if entered is not None and entered is not self._async_stream:
                self._async_stream = entered
                self._active_stream = entered
                self._async_iterator = None
        return self

    async def __aexit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> Any:
        res = None
        exit_exc: BaseException | None = exc
        try:
            aexit_fn = getattr(type(self._cm), "__aexit__", None)
            if callable(aexit_fn):
                res = await aexit_fn(self._cm, exc_type, exc, tb)
        except BaseException as inner_exc:
            if exit_exc is None:
                exit_exc = inner_exc
            raise
        finally:
            self._finalize_and_drain(exit_exc)
        return res


class _SyncLLMStreamProxy(_SyncStreamMixin):
    """Proxy supporting synchronous LLM streams and context managers."""


class _AsyncLLMStreamProxy(_AsyncStreamMixin):
    """Proxy supporting asynchronous LLM streams and context managers."""


class _DualLLMStreamProxy(_SyncStreamMixin, _AsyncStreamMixin):
    """Proxy supporting objects that implement both sync and async stream/CM protocols."""
