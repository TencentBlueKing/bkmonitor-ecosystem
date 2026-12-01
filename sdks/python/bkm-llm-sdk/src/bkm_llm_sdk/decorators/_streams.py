"""Streaming LLM accumulator and sync/async stream proxies."""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import Any

from opentelemetry.trace import Span

from ._messages import (
    _extract_content_parts,
    _extract_delta_pieces,
    _extract_usage_dict,
    _format_tool_arg_chunk,
    _has_content_blocks,
    _merge_usage_dict,
    _parse_tool_call_delta,
    _populate_usage,
)
from ._state import (
    _DEFERRED_FINALIZE_QUEUE,
    _MAX_DEFERRED_FINALIZERS,
    _consume_output_annotated,
    _drain_deferred_finalizers,
    _ensure_deferred_atexit_registered,
    _enum_or_str,
    _extract_attr,
    _iter_seq,
    _record_span_error,
    _safe_end_span,
    _safe_int,
    _safe_json,
    _safe_str,
)

logger = logging.getLogger("bkm_llm_sdk.decorators")


def _is_llm_stream(result: Any) -> bool:
    try:
        if result is None or isinstance(result, (str, bytes, bytearray, Mapping, Sequence, set, frozenset)):
            return False
        cls = type(result)
        if getattr(cls, "model_dump", None) is not None or getattr(cls, "__fields__", None) is not None:
            return False
        if _extract_attr(result, "choices") is not None or _extract_attr(result, "candidates") is not None:
            return False
        # Exclude HTTP client response objects (e.g. requests.Response, httpx.Response, aiohttp.ClientResponse)
        if callable(_extract_attr(result, "json")) and (
            _extract_attr(result, "status_code") is not None or _extract_attr(result, "headers") is not None
        ):
            return False
        if isinstance(result, (Iterator, AsyncIterator)):
            return True
        if callable(getattr(cls, "__enter__", None)) and callable(getattr(cls, "__exit__", None)):
            return True
        if callable(getattr(cls, "__aenter__", None)) and callable(getattr(cls, "__aexit__", None)):
            return True
        return False
    except Exception:
        return False


class _StreamAccumulator:
    """Collect OpenAI, Anthropic, Gemini, and OpenAI Responses streaming chunks into GenAI span attributes."""

    def __init__(
        self,
        span: Span,
        start_perf: float,
        *,
        capture_content: bool,
        max_chars: int,
    ) -> None:
        _ensure_deferred_atexit_registered()
        self._span = span
        self._start_perf = start_perf
        self._capture_content = capture_content
        self._max_chars = max_chars
        self._captured_chars = 0
        self._ttfc: float | None = None
        self._abandoned_end_ns: int | None = None
        self._ended = False
        self._lock = threading.Lock()
        self._model: str | None = None
        self._resp_id: str | None = None
        self._usage: dict[str, Any] | None = None
        self._reasoning_parts: dict[int, list[str]] = {}
        self._text_parts: dict[int, list[str]] = {}
        self._tool_calls: dict[int, dict[int, dict[str, Any]]] = {}
        self._finish_reasons: dict[int, str] = {}
        self._dropped_choices: set[int] = set()

    def _append_bounded(self, target: list[str], piece: str) -> None:
        if not piece or not self._capture_content or self._captured_chars >= self._max_chars:
            return
        remaining = self._max_chars - self._captured_chars
        clipped = piece[:remaining] if len(piece) > remaining else piece
        target.append(clipped)
        self._captured_chars += len(clipped)

    def _append_bounded_bucket(self, bucket: dict[int, list[str]], idx: int, piece: str) -> None:
        if not piece or not self._capture_content:
            return
        if self._captured_chars >= self._max_chars:
            self._dropped_choices.add(idx)
            return
        self._append_bounded(bucket.setdefault(idx, []), piece)

    def _append_bounded_str(self, value: str) -> str | None:
        if not value or not self._capture_content or self._captured_chars >= self._max_chars:
            return None
        remaining = self._max_chars - self._captured_chars
        clipped = value[:remaining] if len(value) > remaining else value
        self._captured_chars += len(clipped)
        return clipped or None

    def on_chunk(self, chunk: Any) -> None:
        if self._ended:
            return
        now_perf = time.perf_counter() if self._ttfc is None else None

        if isinstance(chunk, str):
            parsed_str = chunk if (chunk and self._capture_content) else None
            with self._lock:
                if self._ended:
                    return
                if self._ttfc is None:
                    self._ttfc = max(
                        0.0, (now_perf if now_perf is not None else time.perf_counter()) - self._start_perf
                    )
                if parsed_str is not None:
                    self._append_bounded_bucket(self._text_parts, 0, parsed_str)
            return

        msg_obj = _extract_attr(chunk, "message")
        resp_obj = _extract_attr(chunk, "response")

        model = (
            _extract_attr(chunk, "model")
            or _extract_attr(chunk, "model_version")
            or _extract_attr(msg_obj, "model")
            or _extract_attr(resp_obj, "model")
        )
        model_str = _safe_str(model) if model else None

        resp_id = (
            _extract_attr(chunk, "id")
            or _extract_attr(chunk, "response_id")
            or _extract_attr(msg_obj, "id")
            or _extract_attr(resp_obj, "id")
        )
        resp_id_str = _safe_str(resp_id) if resp_id else None

        usage_obj = (
            _extract_attr(chunk, "usage")
            or _extract_attr(chunk, "usage_metadata")
            or _extract_attr(msg_obj, "usage")
            or _extract_attr(resp_obj, "usage")
        )
        usage_dict = _extract_usage_dict(usage_obj)

        choices = _iter_seq(_extract_attr(chunk, "choices"))
        parsed_choices: list[
            tuple[int, str | None, list[str], list[str], list[tuple[int, str | None, str | None, str | None]]]
        ] = []

        if choices is not None:
            for pos, choice in enumerate(choices):
                idx_val = _safe_int(_extract_attr(choice, "index"))
                c_idx = idx_val if idx_val is not None else pos
                finish_reason = _extract_attr(choice, "finish_reason") or _extract_attr(choice, "stop_reason")
                fr_str = _enum_or_str(finish_reason) if finish_reason else None
                delta = _extract_attr(choice, "delta")
                r_pieces, t_pieces, parsed_tcs = _extract_delta_pieces(
                    delta,
                    capture_content=self._capture_content,
                )
                parsed_choices.append((c_idx, fr_str, r_pieces, t_pieces, parsed_tcs))
            if not parsed_choices:
                top_fr = _extract_attr(chunk, "finish_reason") or _extract_attr(chunk, "stop_reason")
                if top_fr:
                    parsed_choices.append((0, _enum_or_str(top_fr), [], [], []))
        else:
            chunk_type_raw = _extract_attr(chunk, "type")
            chunk_type = _enum_or_str(chunk_type_raw).strip().lower() if chunk_type_raw is not None else None
            block_idx_val = _safe_int(_extract_attr(chunk, "output_index"))
            if block_idx_val is None:
                block_idx_val = _safe_int(_extract_attr(chunk, "index"))
            block_idx = block_idx_val if block_idx_val is not None else 0

            delta_obj = _extract_attr(chunk, "delta")
            fr_raw = (
                _extract_attr(chunk, "finish_reason")
                or _extract_attr(chunk, "stop_reason")
                or _extract_attr(delta_obj, "finish_reason")
                or _extract_attr(delta_obj, "stop_reason")
                or _extract_attr(msg_obj, "finish_reason")
                or _extract_attr(msg_obj, "stop_reason")
            )
            if fr_raw is None and resp_obj is not None and chunk_type in {"response.completed", "response.incomplete"}:
                incomplete = _extract_attr(resp_obj, "incomplete_details")
                fr_raw = _extract_attr(incomplete, "reason") if incomplete is not None else None
            fr_str = _enum_or_str(fr_raw) if fr_raw else None

            r_pieces, t_pieces, parsed_tcs = _extract_delta_pieces(
                delta_obj,
                capture_content=self._capture_content,
                fallback_block_idx=block_idx,
                event_type=chunk_type,
            )

            resp_item = _extract_attr(chunk, "item") if chunk_type in {"response.output_item.added", None} else None
            if resp_item is not None:
                item_type = (
                    _enum_or_str(_extract_attr(resp_item, "type")).strip().lower()
                    if _extract_attr(resp_item, "type") is not None
                    else ""
                )
                if item_type in {"function_call", "tool_use", "tool_call"}:
                    parsed_tcs.append(
                        _parse_tool_call_delta(resp_item, block_idx, capture_content=self._capture_content)
                    )

            content_block = (
                _extract_attr(chunk, "content_block") if chunk_type in (None, "content_block_start") else None
            )
            if content_block is not None:
                cb_type_raw = _extract_attr(content_block, "type")
                cb_type = _enum_or_str(cb_type_raw).strip().lower() if cb_type_raw is not None else ""
                if cb_type in {"tool_use", "tool_call"}:
                    parsed_tcs.append(
                        _parse_tool_call_delta(
                            content_block,
                            block_idx,
                            capture_content=self._capture_content,
                        )
                    )
                elif cb_type in {"thinking", "reasoning", "reasoning_text", "summary_text"} and self._capture_content:
                    cb_val = _extract_attr(content_block, "thinking") or _extract_attr(content_block, "text")
                    if isinstance(cb_val, str) and cb_val:
                        r_pieces.append(cb_val)
                elif cb_type in {"text", ""} and self._capture_content:
                    cb_val = _extract_attr(content_block, "text") or _extract_attr(content_block, "content")
                    if isinstance(cb_val, str) and cb_val:
                        t_pieces.append(cb_val)
            elif delta_obj is None and resp_item is None and chunk_type in (None, "content_block_delta"):
                candidates = _iter_seq(_extract_attr(chunk, "candidates"))
                if candidates:
                    for c_pos, cand in enumerate(candidates):
                        c_idx_val = _safe_int(_extract_attr(cand, "index"))
                        cand_idx = c_idx_val if c_idx_val is not None else c_pos
                        cand_fr = _extract_attr(cand, "finish_reason")
                        cand_fr_str = _enum_or_str(cand_fr) if cand_fr else None
                        cand_r: list[str] = []
                        cand_t: list[str] = []
                        cand_tcs: list[tuple[int, str | None, str | None, str | None]] = []
                        cand_content = _extract_attr(cand, "content")
                        if self._capture_content and cand_content is not None:
                            raw_parts = _extract_attr(cand_content, "parts")
                            for part in _extract_content_parts(raw_parts, force_blocks=True):
                                ptype = part.get("type")
                                if ptype == "reasoning" and isinstance(part.get("content"), str) and part["content"]:
                                    cand_r.append(part["content"])
                                elif ptype == "text" and isinstance(part.get("content"), str) and part["content"]:
                                    cand_t.append(part["content"])
                                elif ptype == "tool_call":
                                    cand_tcs.append(
                                        (
                                            -1,
                                            part.get("id"),
                                            part.get("name"),
                                            _format_tool_arg_chunk(part.get("arguments")),
                                        )
                                    )
                        parsed_choices.append((cand_idx, cand_fr_str, cand_r, cand_t, cand_tcs))
                else:
                    direct_content = _extract_attr(chunk, "content")
                    if self._capture_content:
                        if isinstance(direct_content, str):
                            if direct_content:
                                t_pieces.append(direct_content)
                        elif _has_content_blocks(direct_content):
                            for part in _extract_content_parts(direct_content):
                                ptype = part.get("type")
                                if ptype == "reasoning" and isinstance(part.get("content"), str) and part["content"]:
                                    r_pieces.append(part["content"])
                                elif ptype == "text" and isinstance(part.get("content"), str) and part["content"]:
                                    t_pieces.append(part["content"])
                                elif ptype == "tool_call":
                                    parsed_tcs.append(
                                        (
                                            -1,
                                            part.get("id"),
                                            part.get("name"),
                                            _format_tool_arg_chunk(part.get("arguments")),
                                        )
                                    )
                    top_tcs = _iter_seq(_extract_attr(chunk, "tool_calls"))
                    if top_tcs:
                        for tc_pos, tc in enumerate(top_tcs):
                            parsed_tcs.append(_parse_tool_call_delta(tc, tc_pos, capture_content=self._capture_content))
                    if chunk_type is None and self._capture_content:
                        chunk_r = _extract_attr(chunk, "reasoning_content")
                        if chunk_r is None:
                            chunk_r = _extract_attr(chunk, "reasoning")
                        if chunk_r is None and direct_content is None:
                            chunk_r = _extract_attr(chunk, "thinking")
                        if isinstance(chunk_r, str) and chunk_r:
                            r_pieces.append(chunk_r)
                        if direct_content is None:
                            chunk_t = _extract_attr(chunk, "text")
                            if isinstance(chunk_t, str) and chunk_t:
                                t_pieces.append(chunk_t)

            if not parsed_choices or fr_str or r_pieces or t_pieces or parsed_tcs:
                parsed_choices.append((0, fr_str, r_pieces, t_pieces, parsed_tcs))

        with self._lock:
            if self._ended:
                return
            if self._ttfc is None:
                self._ttfc = max(0.0, (now_perf if now_perf is not None else time.perf_counter()) - self._start_perf)
            if model_str and not self._model:
                self._model = model_str
            if resp_id_str and not self._resp_id:
                self._resp_id = resp_id_str
            if usage_dict is not None:
                self._usage = _merge_usage_dict(self._usage, usage_dict)

            for c_idx, fr_str, r_pieces, t_pieces, parsed_tcs in parsed_choices:
                if fr_str:
                    self._finish_reasons[c_idx] = fr_str
                for r_piece in r_pieces:
                    self._append_bounded_bucket(self._reasoning_parts, c_idx, r_piece)
                for t_piece in t_pieces:
                    self._append_bounded_bucket(self._text_parts, c_idx, t_piece)
                if parsed_tcs:
                    for tc_idx, tc_id_str, fname_str, fargs_str in parsed_tcs:
                        if tc_id_str is None and fname_str is None and fargs_str is None:
                            continue
                        tc_map = self._tool_calls.get(c_idx)
                        if tc_idx < 0:
                            existing_idx = None
                            if tc_id_str and tc_map is not None:
                                for existing_k, existing_slot in tc_map.items():
                                    if existing_slot.get("id") == tc_id_str:
                                        existing_idx = existing_k
                                        break
                            if existing_idx is not None:
                                tc_idx = existing_idx
                            else:
                                tc_idx = (max(tc_map) + 1) if tc_map else 0
                        slot = tc_map.get(tc_idx) if tc_map is not None else None
                        if slot is None and self._captured_chars >= self._max_chars:
                            if self._capture_content:
                                self._dropped_choices.add(c_idx)
                            continue
                        if slot is None:
                            tc_map = self._tool_calls.setdefault(c_idx, {})
                            slot = tc_map.setdefault(tc_idx, {"id": None, "name": None, "arguments": []})
                        if tc_id_str and slot["id"] is None:
                            bounded_id = self._append_bounded_str(tc_id_str)
                            if bounded_id is not None:
                                slot["id"] = bounded_id
                            elif self._capture_content and self._captured_chars >= self._max_chars:
                                self._dropped_choices.add(c_idx)
                        if fname_str and slot["name"] is None:
                            bounded_name = self._append_bounded_str(fname_str)
                            if bounded_name is not None:
                                slot["name"] = bounded_name
                            elif self._capture_content and self._captured_chars >= self._max_chars:
                                self._dropped_choices.add(c_idx)
                        if fargs_str:
                            if self._capture_content and self._captured_chars >= self._max_chars:
                                self._dropped_choices.add(c_idx)
                            else:
                                self._append_bounded(slot["arguments"], fargs_str)

    def finalize(self, exc: BaseException | None = None) -> None:
        with self._lock:
            if self._ended:
                return
            self._ended = True
            ttfc = self._ttfc
            model = self._model
            resp_id = self._resp_id
            usage = self._usage
            reasoning_parts = self._reasoning_parts
            text_parts = self._text_parts
            tool_calls = self._tool_calls
            finish_reasons = self._finish_reasons
            dropped_choices = self._dropped_choices
            abandoned_end_ns = self._abandoned_end_ns
            self._usage = None
            self._reasoning_parts = {}
            self._text_parts = {}
            self._tool_calls = {}
            self._finish_reasons = {}
            self._dropped_choices = set()

        try:
            skip_output = _consume_output_annotated(self._span)
            if ttfc is not None:
                self._span.set_attribute("gen_ai.response.time_to_first_chunk", ttfc)
            if exc is not None:
                _record_span_error(self._span, exc)
            else:
                if model:
                    self._span.set_attribute("gen_ai.response.model", model)
                if resp_id:
                    self._span.set_attribute("gen_ai.response.id", resp_id)
                _populate_usage(self._span, usage)

                all_indices = sorted(set(reasoning_parts) | set(text_parts) | set(tool_calls) | set(finish_reasons))
                reasons = [finish_reasons[i] for i in all_indices if i in finish_reasons]
                if reasons:
                    self._span.set_attribute("gen_ai.response.finish_reasons", reasons)

                if self._capture_content and not skip_output and all_indices:
                    messages: list[dict[str, Any]] = []
                    for c_idx in all_indices:
                        parts: list[dict[str, Any]] = []
                        reasoning_text = "".join(reasoning_parts.get(c_idx, ()))
                        if reasoning_text:
                            parts.append({"type": "reasoning", "content": reasoning_text})
                        text = "".join(text_parts.get(c_idx, ()))
                        if text:
                            parts.append({"type": "text", "content": text})
                        for tc_idx in sorted(tool_calls.get(c_idx, {})):
                            slot = tool_calls[c_idx][tc_idx]
                            args_str = "".join(slot["arguments"])
                            if slot["id"] is None and not slot["name"] and not args_str:
                                continue
                            tc_part: dict[str, Any] = {"type": "tool_call"}
                            if slot["id"] is not None:
                                tc_part["id"] = slot["id"]
                            if slot["name"]:
                                tc_part["name"] = slot["name"]
                            if args_str:
                                tc_part["arguments"] = args_str
                            parts.append(tc_part)
                        if not parts and (c_idx not in finish_reasons or c_idx in dropped_choices):
                            continue
                        msg: dict[str, Any] = {"role": "assistant", "parts": parts}
                        if c_idx in finish_reasons:
                            msg["finish_reason"] = finish_reasons[c_idx]
                        messages.append(msg)
                    if messages:
                        self._span.set_attribute("gen_ai.output.messages", _safe_json(messages))
        except Exception as err:
            logger.debug("Failed to finalize streaming LLM span: %s", err)
        finally:
            _safe_end_span(self._span, end_time=abandoned_end_ns)


def _enqueue_abandoned_acc(acc: _StreamAccumulator | None) -> None:
    try:
        if sys.is_finalizing():
            return
        if acc is not None and not acc._ended:
            if acc._abandoned_end_ns is None:
                acc._abandoned_end_ns = time.time_ns()
            _ensure_deferred_atexit_registered()
            if len(_DEFERRED_FINALIZE_QUEUE) < _MAX_DEFERRED_FINALIZERS:
                _DEFERRED_FINALIZE_QUEUE.append(acc)
    except Exception:
        pass


class _SyncLLMStreamProxy:
    def __init__(self, stream: Any, acc: _StreamAccumulator) -> None:
        self._stream = stream
        self._cm = stream
        self._acc = acc
        self._iterator: Iterator[Any] | None = None

    def __iter__(self) -> _SyncLLMStreamProxy:
        return self

    def __next__(self) -> Any:
        try:
            if self._iterator is None:
                self._iterator = iter(self._stream)
            chunk = next(self._iterator)
        except StopIteration:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except GeneratorExit:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except BaseException as exc:
            self._acc.finalize(exc)
            _drain_deferred_finalizers()
            raise
        try:
            self._acc.on_chunk(chunk)
        except Exception as err:
            logger.debug("Failed to process stream chunk: %s", err)
        return chunk

    def close(self) -> None:
        close_exc: BaseException | None = None
        try:
            close_fn = _extract_attr(self._stream, "close")
            if callable(close_fn):
                close_fn()
        except BaseException as exc:
            close_exc = exc
            raise
        finally:
            self._acc.finalize(None if isinstance(close_exc, GeneratorExit) else close_exc)
            _drain_deferred_finalizers()

    def __enter__(self) -> _SyncLLMStreamProxy:
        enter_fn = getattr(type(self._cm), "__enter__", None)
        if callable(enter_fn):
            try:
                entered = enter_fn(self._cm)
            except BaseException as exc:
                self._acc.finalize(exc)
                _drain_deferred_finalizers()
                raise
            if entered is not None and entered is not self._stream:
                self._stream = entered
                self._iterator = None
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
            self._acc.finalize(None if isinstance(exit_exc, GeneratorExit) else exit_exc)
            _drain_deferred_finalizers()
        return res

    def __del__(self) -> None:
        _enqueue_abandoned_acc(getattr(self, "_acc", None))

    def __getattr__(self, item: str) -> Any:
        return getattr(self._stream, item)


class _AsyncLLMStreamProxy:
    def __init__(self, stream: Any, acc: _StreamAccumulator) -> None:
        self._stream = stream
        self._cm = stream
        self._acc = acc
        self._iterator: AsyncIterator[Any] | None = None

    def __aiter__(self) -> _AsyncLLMStreamProxy:
        return self

    async def __anext__(self) -> Any:
        try:
            if self._iterator is None:
                self._iterator = aiter(self._stream)
            chunk = await anext(self._iterator)
        except StopAsyncIteration:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except GeneratorExit:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except BaseException as exc:
            self._acc.finalize(exc)
            _drain_deferred_finalizers()
            raise
        try:
            self._acc.on_chunk(chunk)
        except Exception as err:
            logger.debug("Failed to process async stream chunk: %s", err)
        return chunk

    async def aclose(self) -> None:
        close_exc: BaseException | None = None
        try:
            aclose_fn = _extract_attr(self._stream, "aclose")
            if callable(aclose_fn):
                await aclose_fn()
        except BaseException as exc:
            close_exc = exc
            raise
        finally:
            self._acc.finalize(None if isinstance(close_exc, GeneratorExit) else close_exc)
            _drain_deferred_finalizers()

    async def __aenter__(self) -> _AsyncLLMStreamProxy:
        aenter_fn = getattr(type(self._cm), "__aenter__", None)
        if callable(aenter_fn):
            try:
                entered = await aenter_fn(self._cm)
            except BaseException as exc:
                self._acc.finalize(exc)
                _drain_deferred_finalizers()
                raise
            if entered is not None and entered is not self._stream:
                self._stream = entered
                self._iterator = None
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
            self._acc.finalize(None if isinstance(exit_exc, GeneratorExit) else exit_exc)
            _drain_deferred_finalizers()
        return res

    def __del__(self) -> None:
        _enqueue_abandoned_acc(getattr(self, "_acc", None))

    def __getattr__(self, item: str) -> Any:
        return getattr(self._stream, item)


class _DualLLMStreamProxy:
    """Proxy supporting objects that implement both sync and async stream/CM protocols."""

    def __init__(self, stream: Any, acc: _StreamAccumulator) -> None:
        self._sync_stream = stream
        self._async_stream = stream
        self._active_stream = stream
        self._cm = stream
        self._acc = acc
        self._sync_iterator: Iterator[Any] | None = None
        self._async_iterator: AsyncIterator[Any] | None = None

    def __iter__(self) -> _DualLLMStreamProxy:
        return self

    def __next__(self) -> Any:
        try:
            if self._sync_iterator is None:
                self._sync_iterator = iter(self._sync_stream)
            chunk = next(self._sync_iterator)
        except StopIteration:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except GeneratorExit:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except BaseException as exc:
            self._acc.finalize(exc)
            _drain_deferred_finalizers()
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
            self._acc.finalize(None if isinstance(close_exc, GeneratorExit) else close_exc)
            _drain_deferred_finalizers()

    def __enter__(self) -> _DualLLMStreamProxy:
        enter_fn = getattr(type(self._cm), "__enter__", None)
        if callable(enter_fn):
            try:
                entered = enter_fn(self._cm)
            except BaseException as exc:
                self._acc.finalize(exc)
                _drain_deferred_finalizers()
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
            self._acc.finalize(None if isinstance(exit_exc, GeneratorExit) else exit_exc)
            _drain_deferred_finalizers()
        return res

    def __aiter__(self) -> _DualLLMStreamProxy:
        return self

    async def __anext__(self) -> Any:
        try:
            if self._async_iterator is None:
                self._async_iterator = aiter(self._async_stream)
            chunk = await anext(self._async_iterator)
        except StopAsyncIteration:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except GeneratorExit:
            self._acc.finalize()
            _drain_deferred_finalizers()
            raise
        except BaseException as exc:
            self._acc.finalize(exc)
            _drain_deferred_finalizers()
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
            self._acc.finalize(None if isinstance(close_exc, GeneratorExit) else close_exc)
            _drain_deferred_finalizers()

    async def __aenter__(self) -> _DualLLMStreamProxy:
        aenter_fn = getattr(type(self._cm), "__aenter__", None)
        if callable(aenter_fn):
            try:
                entered = await aenter_fn(self._cm)
            except BaseException as exc:
                self._acc.finalize(exc)
                _drain_deferred_finalizers()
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
            self._acc.finalize(None if isinstance(exit_exc, GeneratorExit) else exit_exc)
            _drain_deferred_finalizers()
        return res

    def __del__(self) -> None:
        _enqueue_abandoned_acc(getattr(self, "_acc", None))

    def __getattr__(self, item: str) -> Any:
        return getattr(self._active_stream, item)
