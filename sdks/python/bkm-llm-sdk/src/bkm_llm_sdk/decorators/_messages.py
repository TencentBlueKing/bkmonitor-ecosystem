"""OpenAI-compatible & generic message/usage/stream conversion into LoongSuite GenAI types."""

from __future__ import annotations

import inspect
import json
import logging
import timeit
from collections.abc import Mapping, Sequence
from typing import Any

from opentelemetry.util.genai.extended_handler import ExtendedTelemetryHandler
from opentelemetry.util.genai.extended_types import EmbeddingInvocation
from opentelemetry.util.genai.types import (
    Error,
    InputMessage,
    LLMInvocation,
    MessagePart,
    OutputMessage,
    Reasoning,
    Text,
    ToolCall,
    ToolCallResponse,
)

from ._state import (
    _consume_annotated_fields,
    _enum_or_str,
    _extract_attr,
    _safe_int,
    _safe_json,
    _safe_str,
)

logger = logging.getLogger("bkm_llm_sdk.decorators")

_TOOL_CALL_ID_PARAMS = ("tool_call_id", "call_id")
_AGENT_INPUT_KEYS = ("prompt", "query", "question", "input", "message", "text", "content", "messages")


def _as_list(value: Any) -> list[Any]:
    if value is None or isinstance(value, (str, bytes, bytearray, Mapping)):
        return []
    return list(value) if isinstance(value, Sequence) else []


def _extract_content_parts(content: Any) -> list[MessagePart]:
    """Convert string, OpenAI content-part list, or arbitrary value into LoongSuite MessageParts."""
    if content is None:
        return []
    if isinstance(content, str):
        return [Text(content=content)] if content else []
    if isinstance(content, Sequence) and not isinstance(content, (bytes, bytearray)):
        parts: list[MessagePart] = []
        for item in content:
            if isinstance(item, str):
                if item:
                    parts.append(Text(content=item))
                continue
            part_type = _enum_or_str(_extract_attr(item, "type"))
            if part_type in {"text", "input_text", "output_text"}:
                txt = _extract_attr(item, "text") or _extract_attr(item, "content")
                if isinstance(txt, str) and txt:
                    parts.append(Text(content=txt))
            elif part_type in {"reasoning", "thinking"}:
                txt = _extract_attr(item, "content") or _extract_attr(item, "thinking") or _extract_attr(item, "text")
                if isinstance(txt, str) and txt:
                    parts.append(Reasoning(content=txt))
            else:
                parts.append(Text(content=_safe_json(item)))
        return parts
    return [Text(content=_safe_json(content))]


def _parse_json_or_raw(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return raw


def _parse_tool_calls(raw_calls: Any) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for tc in _as_list(raw_calls):
        fn = _extract_attr(tc, "function")
        name = _enum_or_str(_extract_attr(fn, "name") if fn is not None else _extract_attr(tc, "name")) or ""
        raw_args = _extract_attr(fn, "arguments") if fn is not None else _extract_attr(tc, "arguments")
        if raw_args is None:
            raw_args = _extract_attr(tc, "args")
        calls.append(ToolCall(name=name, arguments=_parse_json_or_raw(raw_args), id=_enum_or_str(_extract_attr(tc, "id"))))
    return calls


def _to_input_messages(raw: Any) -> tuple[list[InputMessage], list[MessagePart]]:
    """Normalize OpenAI-style message list or plain value into (input_messages, system_instruction)."""
    if raw is None:
        return [], []
    if isinstance(raw, str):
        return ([InputMessage(role="user", parts=[Text(content=raw)])] if raw else []), []

    items = _as_list(raw)
    if items and all(_extract_attr(m, "role") is not None or _extract_attr(m, "content") is not None for m in items):
        messages: list[InputMessage] = []
        system_parts: list[MessagePart] = []
        for msg in items:
            role = (_enum_or_str(_extract_attr(msg, "role")) or "user").lower()
            content = _extract_attr(msg, "content")
            if role in {"system", "developer"}:
                system_parts.extend(_extract_content_parts(content))
                continue
            if role == "tool":
                call_id = _enum_or_str(_extract_attr(msg, "tool_call_id") or _extract_attr(msg, "id"))
                messages.append(InputMessage(role="tool", parts=[ToolCallResponse(response=content, id=call_id)]))
                continue
            parts = _extract_content_parts(content)
            reasoning = _extract_attr(msg, "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                parts.insert(0, Reasoning(content=reasoning))
            parts.extend(_parse_tool_calls(_extract_attr(msg, "tool_calls")))
            if parts:
                messages.append(InputMessage(role=role, parts=parts))
        return messages, system_parts

    return [InputMessage(role="user", parts=[Text(content=_safe_json(raw))])], []


def _to_output_messages(raw: Any, *, finish_reason: str = "") -> list[OutputMessage]:
    parts = _extract_content_parts(raw)
    return [OutputMessage(role="assistant", parts=parts, finish_reason=finish_reason)] if parts else []


def _format_parts_messages(role: str, value: Any) -> str:
    """Serialize arbitrary value as OTel GenAI messages JSON (for @chain/@task/annotate)."""
    if value is None:
        return "[]"
    content = value if isinstance(value, str) else _safe_json(value)
    return _safe_json([{"role": role, "parts": [{"type": "text", "content": content}]}])


def _bind_args(sig: inspect.Signature | None, strip_param: str | None, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    if sig is None:
        return {"args": args, **kwargs}
    try:
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        out = dict(bound.arguments)
        for pname, param in sig.parameters.items():
            if param.kind == inspect.Parameter.VAR_KEYWORD and pname in out:
                extra = out.pop(pname)
                if isinstance(extra, dict):
                    for k, v in extra.items():
                        out.setdefault(k, v)
    except Exception:
        out = {"args": args, **kwargs}
    if strip_param and strip_param in out and args and out[strip_param] is args[0]:
        if not isinstance(args[0], (str, bytes, int, float, bool, list, dict)):
            out.pop(strip_param, None)
    return out


def _select_agent_input(bound_args: dict[str, Any], *, var_pos_param: str | None = None) -> Any:
    for key in _AGENT_INPUT_KEYS:
        if bound_args.get(key) is not None:
            return bound_args[key]
    if var_pos_param and bound_args.get(var_pos_param):
        vpos = bound_args[var_pos_param]
        return vpos[0] if isinstance(vpos, tuple) and len(vpos) == 1 else vpos
    if len(bound_args) == 1:
        return next(iter(bound_args.values()))
    return bound_args or None


def _populate_llm_input(invocation: LLMInvocation, bound_args: dict[str, Any], *, capture_content: bool) -> None:
    if not invocation.request_model:
        req_model = _enum_or_str(bound_args.get("model"))
        if req_model:
            invocation.request_model = req_model
    if not capture_content or not bound_args:
        return
    raw_msgs = bound_args.get("messages")
    if raw_msgs is None:
        raw_msgs = _select_agent_input(bound_args)
    input_msgs, sys_parts = _to_input_messages(raw_msgs)
    system_arg = bound_args.get("system") or bound_args.get("system_prompt")
    if system_arg is not None:
        sys_parts = _extract_content_parts(system_arg) + sys_parts
    invocation.input_messages = input_msgs
    invocation.system_instruction = sys_parts


def _apply_llm_meta(invocation: LLMInvocation, obj: Any, *, backfill_request_model: bool = False) -> None:
    """Populate model, response_id, and OpenAI-compatible usage fields on LLMInvocation."""
    resp_model = _enum_or_str(_extract_attr(obj, "model"))
    if resp_model:
        invocation.response_model_name = resp_model
        if backfill_request_model:
            invocation.request_model = resp_model
    resp_id = _enum_or_str(_extract_attr(obj, "id"))
    if resp_id:
        invocation.response_id = resp_id

    usage = _extract_attr(obj, "usage")
    if usage is None:
        return
    in_tok = _safe_int(_extract_attr(usage, "prompt_tokens"))
    if in_tok is None:
        in_tok = _safe_int(_extract_attr(usage, "input_tokens"))
    out_tok = _safe_int(_extract_attr(usage, "completion_tokens"))
    if out_tok is None:
        out_tok = _safe_int(_extract_attr(usage, "output_tokens"))
    if in_tok is not None:
        invocation.input_tokens = in_tok
    if out_tok is not None:
        invocation.output_tokens = out_tok

    p_details = _extract_attr(usage, "prompt_tokens_details") or _extract_attr(usage, "input_tokens_details")
    cache_read = _safe_int(_extract_attr(p_details, "cached_tokens"))
    if cache_read is None:
        cache_read = _safe_int(_extract_attr(usage, "cache_read_input_tokens"))
    if cache_read is not None:
        invocation.usage_cache_read_input_tokens = cache_read
    cache_create = _safe_int(_extract_attr(p_details, "cache_creation_tokens"))
    if cache_create is None:
        cache_create = _safe_int(_extract_attr(usage, "cache_creation_input_tokens"))
    if cache_create is not None:
        invocation.usage_cache_creation_input_tokens = cache_create
    c_details = _extract_attr(usage, "completion_tokens_details")
    reasoning_tok = _safe_int(_extract_attr(c_details, "reasoning_tokens"))
    if reasoning_tok is not None:
        invocation.attributes["gen_ai.usage.reasoning.output_tokens"] = reasoning_tok


def _populate_llm_output(
    invocation: LLMInvocation,
    result: Any,
    *,
    capture_content: bool,
    backfill_request_model: bool = False,
) -> None:
    if result is None:
        return
    _apply_llm_meta(invocation, result, backfill_request_model=backfill_request_model)
    choices = _as_list(_extract_attr(result, "choices"))
    if choices:
        finish_reasons: list[str] = []
        output_msgs: list[OutputMessage] = []
        for choice in choices:
            fr = _enum_or_str(_extract_attr(choice, "finish_reason")) or ""
            if fr:
                finish_reasons.append(fr)
            if not capture_content:
                continue
            msg = _extract_attr(choice, "message") or _extract_attr(choice, "delta")
            if msg is None:
                continue
            role = (_enum_or_str(_extract_attr(msg, "role")) or "assistant").lower()
            parts: list[MessagePart] = []
            reasoning = _extract_attr(msg, "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                parts.append(Reasoning(content=reasoning))
            parts.extend(_extract_content_parts(_extract_attr(msg, "content")))
            parts.extend(_parse_tool_calls(_extract_attr(msg, "tool_calls")))
            if parts or fr:
                output_msgs.append(OutputMessage(role=role, parts=parts, finish_reason=fr))
        if finish_reasons:
            invocation.finish_reasons = finish_reasons
        if capture_content and output_msgs:
            invocation.output_messages = output_msgs
        return
    if capture_content:
        invocation.output_messages = _to_output_messages(result)


def _populate_embedding_output(
    invocation: EmbeddingInvocation,
    result: Any,
    *,
    backfill_request_model: bool = False,
) -> None:
    if result is None:
        return
    resp_model = _enum_or_str(_extract_attr(result, "model"))
    if resp_model:
        invocation.response_model_name = resp_model
        invocation.attributes["gen_ai.response.model"] = resp_model
        if backfill_request_model:
            invocation.request_model = resp_model
    usage = _extract_attr(result, "usage")
    in_tok = _safe_int(_extract_attr(usage, "prompt_tokens"))
    if in_tok is None:
        in_tok = _safe_int(_extract_attr(usage, "input_tokens"))
    if in_tok is not None:
        invocation.input_tokens = in_tok


class _StreamAccumulator:
    """Accumulates yielded LLM stream chunks (str, SSE data: JSON, or OpenAI chunk) for LLMInvocation."""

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
        self._text_parts: list[str] = []
        self._text_chars = 0
        self._reasoning_parts: list[str] = []
        self._reasoning_chars = 0
        self._tool_calls: dict[int, dict[str, Any]] = {}
        self._tool_arg_chars = 0
        self._finish_reason: str | None = None

    def _append_bounded(self, buf: list[str], cur: int, piece: str) -> int:
        if not piece or cur >= self._max_chars:
            return cur
        clipped = piece[: self._max_chars - cur]
        buf.append(clipped)
        return cur + len(clipped)

    def _mark_first_token(self) -> None:
        if self._invocation.monotonic_first_token_s is None:
            self._invocation.monotonic_first_token_s = timeit.default_timer()

    def on_chunk(self, chunk: Any) -> None:
        if isinstance(chunk, (bytes, bytearray)):
            chunk = chunk.decode("utf-8", errors="replace")
        if isinstance(chunk, str):
            stripped = chunk.strip()
            if stripped.startswith("data:"):
                payload = stripped[5:].strip()
                if payload == "[DONE]":
                    return
                stripped = payload
            if stripped.startswith("{") and stripped.endswith("}"):
                try:
                    chunk = json.loads(stripped)
                except Exception:
                    pass
            if isinstance(chunk, str):
                if chunk:
                    self._mark_first_token()
                    if self._capture_content:
                        self._text_chars = self._append_bounded(self._text_parts, self._text_chars, chunk)
                return

        _apply_llm_meta(self._invocation, chunk, backfill_request_model=self._backfill_request_model)
        choices = _as_list(_extract_attr(chunk, "choices"))
        if not choices:
            return
        c0 = choices[0]
        fr = _enum_or_str(_extract_attr(c0, "finish_reason"))
        if fr:
            self._finish_reason = fr
        delta = _extract_attr(c0, "delta") or _extract_attr(c0, "message")
        if delta is None:
            return
        content = _extract_attr(delta, "content")
        reasoning = _extract_attr(delta, "reasoning_content")
        raw_tcs = _as_list(_extract_attr(delta, "tool_calls"))
        if (isinstance(content, str) and content) or (isinstance(reasoning, str) and reasoning) or raw_tcs:
            self._mark_first_token()
        if not self._capture_content:
            return
        if isinstance(content, str) and content:
            self._text_chars = self._append_bounded(self._text_parts, self._text_chars, content)
        if isinstance(reasoning, str) and reasoning:
            self._reasoning_chars = self._append_bounded(self._reasoning_parts, self._reasoning_chars, reasoning)
        for idx, tc in enumerate(raw_tcs):
            tc_idx = _safe_int(_extract_attr(tc, "index"))
            slot = self._tool_calls.setdefault(tc_idx if tc_idx is not None else idx, {"id": None, "name": "", "arguments": []})
            fn = _extract_attr(tc, "function")
            tc_id = _enum_or_str(_extract_attr(tc, "id"))
            tc_name = _enum_or_str(_extract_attr(fn, "name") if fn is not None else _extract_attr(tc, "name"))
            tc_args = _extract_attr(fn, "arguments") if fn is not None else _extract_attr(tc, "arguments")
            if tc_id:
                slot["id"] = tc_id
            if tc_name and tc_name != slot["name"]:
                slot["name"] += tc_name
            if tc_args is not None:
                arg_piece = tc_args if isinstance(tc_args, str) else _safe_json(tc_args)
                self._tool_arg_chars = self._append_bounded(slot["arguments"], self._tool_arg_chars, arg_piece)

    def finalize(self, error: BaseException | None = None) -> None:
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
                parts.append(ToolCall(name=slot["name"], arguments=_parse_json_or_raw(raw_args) if raw_args else {}, id=slot["id"]))
            if parts or self._finish_reason:
                inv.output_messages = [OutputMessage(role="assistant", parts=parts, finish_reason=self._finish_reason or "")]
        try:
            if error is not None:
                if inv.span is not None and inv.span.is_recording() and isinstance(error, Exception):
                    inv.span.record_exception(error)
                self._handler.fail_llm(inv, Error(message=_safe_str(error), type=type(error)))
            else:
                self._handler.stop_llm(inv)
        except Exception as err:
            logger.debug("Failed to finalize streaming LLMInvocation: %s", err)
