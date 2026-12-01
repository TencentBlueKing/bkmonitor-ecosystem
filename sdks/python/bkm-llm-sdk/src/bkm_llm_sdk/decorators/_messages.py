"""OpenAI-compatible & generic message/usage conversion into LoongSuite GenAI Invocation types."""

from __future__ import annotations

import inspect
import json
from collections.abc import Sequence
from typing import Any

from opentelemetry.util.genai.extended_types import EmbeddingInvocation
from opentelemetry.util.genai.types import (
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
    _enum_or_str,
    _extract_attr,
    _iter_seq,
    _safe_int,
    _safe_json,
)

_TOOL_CALL_ID_PARAMS = ("tool_call_id", "call_id")
_AGENT_INPUT_KEYS = ("prompt", "query", "question", "input", "message", "text", "content", "messages")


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
                txt = _extract_attr(item, "text")
                if txt is None:
                    txt = _extract_attr(item, "content")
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


def _parse_tool_calls(raw_calls: Any) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for tc in _iter_seq(raw_calls):
        fn = _extract_attr(tc, "function")
        name = _enum_or_str(_extract_attr(fn, "name") if fn is not None else _extract_attr(tc, "name")) or ""
        raw_args = _extract_attr(fn, "arguments") if fn is not None else _extract_attr(tc, "arguments")
        if raw_args is None:
            raw_args = _extract_attr(tc, "args")
        if isinstance(raw_args, str):
            try:
                parsed_args: Any = json.loads(raw_args)
            except Exception:
                parsed_args = raw_args
        else:
            parsed_args = raw_args
        call_id = _enum_or_str(_extract_attr(tc, "id"))
        calls.append(ToolCall(name=name, arguments=parsed_args, id=call_id))
    return calls


def _to_input_messages(raw: Any) -> tuple[list[InputMessage], list[MessagePart]]:
    """Normalize OpenAI-style message list or plain value into (input_messages, system_instruction)."""
    if raw is None:
        return [], []
    if isinstance(raw, str):
        return ([InputMessage(role="user", parts=[Text(content=raw)])] if raw else []), []

    items = _iter_seq(raw)
    if items and all(
        _extract_attr(m, "role") is not None or _extract_attr(m, "content") is not None
        for m in items
    ):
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
    """Normalize a plain return value into a LoongSuite OutputMessage list."""
    if raw is None:
        return []
    parts = _extract_content_parts(raw)
    if not parts:
        return []
    return [OutputMessage(role="assistant", parts=parts, finish_reason=finish_reason)]


def _format_parts_messages(role: str, value: Any) -> str:
    """Serialize arbitrary value as OTel GenAI messages JSON (for @chain/@task/annotate)."""
    if value is None:
        return "[]"
    if isinstance(value, str):
        content = value
    else:
        content = _safe_json(value)
    return _safe_json([{"role": role, "parts": [{"type": "text", "content": content}]}])


def _bind_precomputed(
    sig: inspect.Signature,
    strip_param: str | None,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    unconditional_strip: bool = False,
) -> dict[str, Any]:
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
    if strip_param and strip_param in out:
        if unconditional_strip or (
            args and out[strip_param] is args[0] and not isinstance(args[0], (str, bytes, int, float, bool, list, dict))
        ):
            out.pop(strip_param, None)
    return out


def _select_agent_input(bound_args: dict[str, Any], *, var_pos_param: str | None = None) -> Any:
    """Pick the primary user input from bound arguments using documented parameter names."""
    for key in _AGENT_INPUT_KEYS:
        if key in bound_args and bound_args[key] is not None:
            return bound_args[key]
    if var_pos_param and var_pos_param in bound_args:
        vpos = bound_args[var_pos_param]
        if isinstance(vpos, tuple) and len(vpos) == 1:
            return vpos[0]
        if vpos:
            return vpos
    if len(bound_args) == 1:
        return next(iter(bound_args.values()))
    return bound_args or None


def _populate_llm_invocation_input(
    invocation: LLMInvocation,
    bound_args: dict[str, Any],
    *,
    capture_content: bool,
) -> None:
    """Populate request_model, provider, and OpenAI-compatible input messages on LLMInvocation."""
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


def _extract_openai_usage(usage: Any) -> tuple[int | None, int | None, int | None, int | None]:
    """Extract (input_tokens, output_tokens, cache_read, cache_creation) from OpenAI-compatible usage."""
    if usage is None:
        return None, None, None, None
    in_tok = _safe_int(_extract_attr(usage, "prompt_tokens"))
    if in_tok is None:
        in_tok = _safe_int(_extract_attr(usage, "input_tokens"))
    out_tok = _safe_int(_extract_attr(usage, "completion_tokens"))
    if out_tok is None:
        out_tok = _safe_int(_extract_attr(usage, "output_tokens"))

    prompt_details = _extract_attr(usage, "prompt_tokens_details") or _extract_attr(usage, "input_tokens_details")
    cache_read = _safe_int(_extract_attr(prompt_details, "cached_tokens"))
    if cache_read is None:
        cache_read = _safe_int(_extract_attr(usage, "cache_read_input_tokens"))
    cache_creation = _safe_int(_extract_attr(prompt_details, "cache_creation_tokens"))
    if cache_creation is None:
        cache_creation = _safe_int(_extract_attr(usage, "cache_creation_input_tokens"))
    return in_tok, out_tok, cache_read, cache_creation


def _populate_llm_invocation_output(
    invocation: LLMInvocation,
    result: Any,
    *,
    capture_content: bool,
    backfill_request_model: bool = False,
) -> None:
    """Populate response metadata, OpenAI-compatible output messages, and token usage on LLMInvocation."""
    if result is None:
        return

    resp_model = _enum_or_str(_extract_attr(result, "model"))
    if resp_model:
        invocation.response_model_name = resp_model
        if backfill_request_model:
            invocation.request_model = resp_model
    resp_id = _enum_or_str(_extract_attr(result, "id"))
    if resp_id:
        invocation.response_id = resp_id

    in_tok, out_tok, cache_read, cache_creation = _extract_openai_usage(_extract_attr(result, "usage"))
    if in_tok is not None:
        invocation.input_tokens = in_tok
    if out_tok is not None:
        invocation.output_tokens = out_tok
    if cache_read is not None:
        invocation.usage_cache_read_input_tokens = cache_read
    if cache_creation is not None:
        invocation.usage_cache_creation_input_tokens = cache_creation
    comp_details = _extract_attr(_extract_attr(result, "usage"), "completion_tokens_details")
    reasoning_tok = _safe_int(_extract_attr(comp_details, "reasoning_tokens"))
    if reasoning_tok is not None:
        invocation.attributes["gen_ai.usage.reasoning.output_tokens"] = reasoning_tok

    choices = _iter_seq(_extract_attr(result, "choices"))
    if choices:
        finish_reasons: list[str] = []
        output_msgs: list[OutputMessage] = []
        for choice in choices:
            fr = _enum_or_str(_extract_attr(choice, "finish_reason")) or ""
            if fr:
                finish_reasons.append(fr)
            if not capture_content:
                continue
            msg = _extract_attr(choice, "message")
            if msg is None:
                msg = _extract_attr(choice, "delta")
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


def _populate_embedding_invocation_output(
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
    in_tok, _, _, _ = _extract_openai_usage(_extract_attr(result, "usage"))
    if in_tok is not None:
        invocation.input_tokens = in_tok


def _extract_stream_chunk(chunk: Any) -> dict[str, Any]:
    """Extract OpenAI-compatible streaming delta fields from a single chunk."""
    out: dict[str, Any] = {}
    if isinstance(chunk, str):
        if chunk:
            out["text"] = chunk
        return out

    model = _enum_or_str(_extract_attr(chunk, "model"))
    if model:
        out["model"] = model
    resp_id = _enum_or_str(_extract_attr(chunk, "id"))
    if resp_id:
        out["id"] = resp_id

    in_tok, out_tok, cache_read, cache_creation = _extract_openai_usage(_extract_attr(chunk, "usage"))
    if in_tok is not None:
        out["input_tokens"] = in_tok
    if out_tok is not None:
        out["output_tokens"] = out_tok
    if cache_read is not None:
        out["cache_read"] = cache_read
    if cache_creation is not None:
        out["cache_creation"] = cache_creation
    comp_details = _extract_attr(_extract_attr(chunk, "usage"), "completion_tokens_details")
    reasoning_tok = _safe_int(_extract_attr(comp_details, "reasoning_tokens"))
    if reasoning_tok is not None:
        out["reasoning_tokens"] = reasoning_tok

    choices = _iter_seq(_extract_attr(chunk, "choices"))
    if choices:
        c0 = choices[0]
        fr = _enum_or_str(_extract_attr(c0, "finish_reason"))
        if fr:
            out["finish_reason"] = fr
        delta = _extract_attr(c0, "delta") or _extract_attr(c0, "message")
        if delta is not None:
            content = _extract_attr(delta, "content")
            if isinstance(content, str) and content:
                out["text"] = content
            reasoning = _extract_attr(delta, "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                out["reasoning"] = reasoning
            raw_tcs = _iter_seq(_extract_attr(delta, "tool_calls"))
            if raw_tcs:
                parsed_tcs: list[dict[str, Any]] = []
                for idx, tc in enumerate(raw_tcs):
                    tc_index = _safe_int(_extract_attr(tc, "index"))
                    fn = _extract_attr(tc, "function")
                    parsed_tcs.append(
                        {
                            "index": tc_index if tc_index is not None else idx,
                            "id": _enum_or_str(_extract_attr(tc, "id")),
                            "name": _enum_or_str(_extract_attr(fn, "name") if fn is not None else _extract_attr(tc, "name")),
                            "arguments": _extract_attr(fn, "arguments") if fn is not None else _extract_attr(tc, "arguments"),
                        }
                    )
                out["tool_calls"] = parsed_tcs
    return out
