# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""OpenAI-compatible & generic message/usage conversion into LoongSuite GenAI types."""

from __future__ import annotations

import inspect
import json
from collections.abc import Mapping, Sequence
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

from ._state import _enum_or_str, _get_field, _safe_int, _safe_json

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
            part_type = _enum_or_str(_get_field(item, "type"))
            if part_type in {"text", "input_text", "output_text"}:
                txt = _get_field(item, "text") or _get_field(item, "content")
                if isinstance(txt, str) and txt:
                    parts.append(Text(content=txt))
            elif part_type in {"reasoning", "thinking"}:
                txt = _get_field(item, "content") or _get_field(item, "thinking") or _get_field(item, "text")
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


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except Exception:
        return _safe_json(value)


def _parse_tool_calls(raw_calls: Any) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for tc in _as_list(raw_calls):
        fn = _get_field(tc, "function")
        name = _enum_or_str(_get_field(fn, "name") if fn is not None else _get_field(tc, "name")) or ""
        raw_args = _get_field(fn, "arguments") if fn is not None else _get_field(tc, "arguments")
        if raw_args is None:
            raw_args = _get_field(tc, "args")
        calls.append(
            ToolCall(
                name=name, arguments=_json_safe(_parse_json_or_raw(raw_args)), id=_enum_or_str(_get_field(tc, "id"))
            )
        )
    return calls


def _to_input_messages(raw: Any) -> tuple[list[InputMessage], list[MessagePart]]:
    """Normalize OpenAI-style message list or plain value into (input_messages, system_instruction)."""
    if raw is None:
        return [], []
    if isinstance(raw, str):
        return ([InputMessage(role="user", parts=[Text(content=raw)])] if raw else []), []

    items = _as_list(raw)
    if items and all(_get_field(m, "role") is not None or _get_field(m, "content") is not None for m in items):
        messages: list[InputMessage] = []
        system_parts: list[MessagePart] = []
        for msg in items:
            role = (_enum_or_str(_get_field(msg, "role")) or "user").lower()
            content = _get_field(msg, "content")
            if role in {"system", "developer"}:
                system_parts.extend(_extract_content_parts(content))
                continue
            if role == "tool":
                call_id = _enum_or_str(_get_field(msg, "tool_call_id") or _get_field(msg, "id"))
                messages.append(
                    InputMessage(role="tool", parts=[ToolCallResponse(response=_json_safe(content), id=call_id)])
                )
                continue
            parts = _extract_content_parts(content)
            reasoning = _get_field(msg, "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                parts.insert(0, Reasoning(content=reasoning))
            parts.extend(_parse_tool_calls(_get_field(msg, "tool_calls")))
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


def _bind_args(
    sig: inspect.Signature | None, strip_param: str | None, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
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


def _populate_llm_output(
    invocation: LLMInvocation,
    result: Any,
    *,
    capture_content: bool,
    backfill_request_model: bool = False,
) -> None:
    """Populate response metadata, OpenAI-compatible output messages, and token usage on LLMInvocation."""
    if result is None:
        return
    resp_model = _enum_or_str(_get_field(result, "model"))
    if resp_model:
        invocation.response_model_name = resp_model
        if backfill_request_model:
            invocation.request_model = resp_model
    resp_id = _enum_or_str(_get_field(result, "id"))
    if resp_id:
        invocation.response_id = resp_id

    usage = _get_field(result, "usage")
    if usage is not None:
        in_tok = _safe_int(_get_field(usage, "prompt_tokens"))
        if in_tok is None:
            in_tok = _safe_int(_get_field(usage, "input_tokens"))
        out_tok = _safe_int(_get_field(usage, "completion_tokens"))
        if out_tok is None:
            out_tok = _safe_int(_get_field(usage, "output_tokens"))
        if in_tok is not None:
            invocation.input_tokens = in_tok
        if out_tok is not None:
            invocation.output_tokens = out_tok

        p_details = _get_field(usage, "prompt_tokens_details") or _get_field(usage, "input_tokens_details")
        cache_read = _safe_int(_get_field(p_details, "cached_tokens"))
        if cache_read is not None:
            invocation.usage_cache_read_input_tokens = cache_read
        cache_create = _safe_int(_get_field(p_details, "cache_creation_tokens"))
        if cache_create is not None:
            invocation.usage_cache_creation_input_tokens = cache_create
        c_details = _get_field(usage, "completion_tokens_details")
        reasoning_tok = _safe_int(_get_field(c_details, "reasoning_tokens"))
        if reasoning_tok is not None:
            invocation.attributes["gen_ai.usage.reasoning.output_tokens"] = reasoning_tok

    choices = _as_list(_get_field(result, "choices"))
    if choices:
        finish_reasons: list[str] = []
        output_msgs: list[OutputMessage] = []
        for choice in choices:
            fr = _enum_or_str(_get_field(choice, "finish_reason")) or ""
            if fr:
                finish_reasons.append(fr)
            if not capture_content:
                continue
            msg = _get_field(choice, "message") or _get_field(choice, "delta")
            if msg is None:
                continue
            role = (_enum_or_str(_get_field(msg, "role")) or "assistant").lower()
            parts: list[MessagePart] = []
            reasoning = _get_field(msg, "reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                parts.append(Reasoning(content=reasoning))
            parts.extend(_extract_content_parts(_get_field(msg, "content")))
            parts.extend(_parse_tool_calls(_get_field(msg, "tool_calls")))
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
    resp_model = _enum_or_str(_get_field(result, "model"))
    if resp_model:
        invocation.response_model_name = resp_model
        invocation.attributes["gen_ai.response.model"] = resp_model
        if backfill_request_model:
            invocation.request_model = resp_model
    usage = _get_field(result, "usage")
    in_tok = _safe_int(_get_field(usage, "prompt_tokens"))
    if in_tok is None:
        in_tok = _safe_int(_get_field(usage, "input_tokens"))
    if in_tok is not None:
        invocation.input_tokens = in_tok
