"""Message, content-block, usage, and streaming-delta normalization helpers."""

from __future__ import annotations

import dataclasses
import inspect
import uuid
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from enum import Enum
from pathlib import Path
from typing import Any

from opentelemetry.trace import Span

from ._state import (
    _enum_or_str,
    _extract_attr,
    _iter_seq,
    _safe_int,
    _safe_json,
    _safe_str,
    get_should_capture_content,
)

_SENTINEL = object()

_KNOWN_BLOCK_TYPES = frozenset(
    {
        "text",
        "output_text",
        "input_text",
        "thinking",
        "redacted_thinking",
        "reasoning",
        "reasoning_text",
        "summary_text",
        "tool_use",
        "tool_call",
        "function_call",
        "tool_result",
        "tool_call_response",
        "function_response",
        "function_call_output",
        "image",
        "image_url",
        "blob",
        "base64_blob",
        "file",
        "uri",
    }
)

_NON_SELF_BUILTIN_TYPES = frozenset(
    {
        str,
        bytes,
        bytearray,
        int,
        float,
        complex,
        bool,
        list,
        dict,
        tuple,
        set,
        frozenset,
        type(None),
    }
)

_LANGCHAIN_ROLE_MAP = {
    "human": "user",
    "user": "user",
    "ai": "assistant",
    "assistant": "assistant",
    "model": "assistant",
    "system": "system",
    "developer": "system",
    "tool": "tool",
    "function": "tool",
}

_LANGCHAIN_TUPLE_ROLE_MAP = {k: v for k, v in _LANGCHAIN_ROLE_MAP.items() if k != "model"}

_LANGCHAIN_DICT_ALLOWED_KEYS = frozenset(
    {
        "type",
        "content",
        "additional_kwargs",
        "response_metadata",
        "name",
        "id",
        "example",
        "tool_calls",
        "invalid_tool_calls",
        "usage_metadata",
        "tool_call_id",
        "status",
        "artifact",
    }
)

_AGENT_PROMPT_KEYS = ("prompt", "query", "question", "user_input", "input", "message")
_AGENT_MESSAGES_KEYS = ("messages", "msgs", "contents", "chat_history", "history")
_AGENT_STATE_KEYS = (*_AGENT_PROMPT_KEYS, *_AGENT_MESSAGES_KEYS)
_AGENT_HELPER_PARAM_NAMES = frozenset(
    {
        "llm",
        "model",
        "client",
        "app",
        "graph",
        "agent",
        "runner",
        "session_service",
        "toolkit",
        "checkpointer",
        "config",
        "runnable",
    }
)

_USAGE_SCALAR_ALIAS_GROUPS = (
    ("prompt_tokens", "input_tokens", "prompt_token_count"),
    ("completion_tokens", "output_tokens", "candidates_token_count"),
    ("total_tokens", "total_token_count"),
    ("cache_read_input_tokens", "prompt_cache_hit_tokens", "cached_content_token_count"),
)

_USAGE_DETAIL_ALIAS_PAIRS = (
    ("prompt_tokens_details", "input_tokens_details"),
    ("completion_tokens_details", "output_tokens_details"),
)

_USAGE_DETAIL_FIELDS = (
    "cached_tokens",
    "reasoning_tokens",
)

_USAGE_DETAIL_KEYS = frozenset(
    {
        "prompt_tokens_details",
        "input_tokens_details",
        "completion_tokens_details",
        "output_tokens_details",
    }
)

_USAGE_FIELDS = (
    "prompt_tokens",
    "input_tokens",
    "prompt_token_count",
    "completion_tokens",
    "output_tokens",
    "candidates_token_count",
    "total_tokens",
    "total_token_count",
    "prompt_tokens_details",
    "input_tokens_details",
    "cache_read_input_tokens",
    "prompt_cache_hit_tokens",
    "cached_content_token_count",
    "cache_creation_input_tokens",
    "completion_tokens_details",
    "output_tokens_details",
    "thoughts_token_count",
)


def _convert_tool_call(tc: Any) -> dict[str, Any]:
    tc_id = _extract_attr(tc, "call_id") or _extract_attr(tc, "id")
    func = _extract_attr(tc, "function")
    if func is not None:
        name = _extract_attr(func, "name")
        arguments = _extract_attr(func, "arguments")
    else:
        name = _extract_attr(tc, "name")
        arguments = _extract_attr(tc, "arguments")
        if arguments is None:
            arguments = _extract_attr(tc, "input")
        if arguments is None:
            arguments = _extract_attr(tc, "args")
    part: dict[str, Any] = {"type": "tool_call"}
    if tc_id is not None:
        part["id"] = _safe_str(tc_id)
    if name is not None:
        part["name"] = _enum_or_str(name)
    if arguments is not None:
        part["arguments"] = arguments
    return part


def _has_content_blocks(content: Any) -> bool:
    try:
        items = _iter_seq(content)
        if not items:
            return False
        has_block_marker = False
        has_bare_text_candidate = False
        for item in items:
            if isinstance(item, (str, bytes, bytearray)):
                return False
            btype_raw = _extract_attr(item, "type")
            if btype_raw is not None:
                if _enum_or_str(btype_raw).strip().lower() in _KNOWN_BLOCK_TYPES:
                    has_block_marker = True
                    continue
                return False
            if _extract_attr(item, "function_call") is not None or _extract_attr(item, "function_response") is not None:
                has_block_marker = True
                continue
            if _extract_attr(item, "thought", _SENTINEL) is not _SENTINEL and (
                _extract_attr(item, "text") is not None or _extract_attr(item, "thought") is True
            ):
                has_block_marker = True
                continue
            if isinstance(item, Mapping):
                if set(item).issubset({"text", "thinking", "thought"}) and ("text" in item or "thinking" in item):
                    has_bare_text_candidate = True
                    continue
                return False
            if isinstance(_extract_attr(item, "text"), str) or _extract_attr(item, "thinking") is not None:
                has_bare_text_candidate = True
                continue
            return False
        if has_block_marker:
            return True
        return has_bare_text_candidate and all(isinstance(item, Mapping) for item in items)
    except Exception:
        return False


def _extract_reasoning_parts(reasoning: Any) -> list[dict[str, Any]]:
    if reasoning is None:
        return []
    if isinstance(reasoning, str):
        return [{"type": "reasoning", "content": reasoning}] if reasoning else []
    items = _iter_seq(reasoning)
    if items is not None:
        parts: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item, str):
                if item:
                    parts.append({"type": "reasoning", "content": item})
                continue
            val = _extract_attr(item, "thinking")
            if val is None:
                val = _extract_attr(item, "text")
            if val is None:
                val = _extract_attr(item, "content")
            if val is not None:
                text_val = _safe_json(val)
                if text_val:
                    parts.append({"type": "reasoning", "content": text_val})
        return parts
    text_val = _safe_json(reasoning)
    return [{"type": "reasoning", "content": text_val}] if text_val else []


def _extract_content_parts(content: Any, *, force_blocks: bool = False) -> list[dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "content": content}]
    items = _iter_seq(content)
    if items is None:
        return [{"type": "text", "content": _safe_json(content)}]
    if not items:
        return []
    if not force_blocks and not _has_content_blocks(items):
        return [{"type": "text", "content": _safe_json(items)}]

    parts: list[dict[str, Any]] = []
    for block in items:
        btype_raw = _extract_attr(block, "type")
        btype = _enum_or_str(btype_raw).strip().lower() if btype_raw is not None else ""
        if btype == "redacted_thinking":
            continue
        fc = _extract_attr(block, "function_call")
        if fc is not None or btype in {"tool_use", "tool_call", "function_call"}:
            parts.append(_convert_tool_call(fc if fc is not None else block))
            continue
        fr_obj = _extract_attr(block, "function_response")
        if fr_obj is not None or btype in {
            "tool_result",
            "tool_call_response",
            "function_response",
            "function_call_output",
        }:
            target = fr_obj if fr_obj is not None else block
            resp_part: dict[str, Any] = {"type": "tool_call_response"}
            call_id = (
                _extract_attr(target, "tool_use_id")
                or _extract_attr(target, "call_id")
                or _extract_attr(target, "id")
                or _extract_attr(target, "name")
            )
            if call_id is not None:
                resp_part["id"] = _safe_str(call_id)
            resp_val = _extract_attr(target, "content")
            if resp_val is None:
                resp_val = _extract_attr(target, "response")
            if resp_val is None:
                resp_val = _extract_attr(target, "result")
            if resp_val is None:
                resp_val = _extract_attr(target, "output")
            if resp_val is not None:
                resp_part["response"] = resp_val
            parts.append(resp_part)
            continue
        if (
            btype in {"thinking", "reasoning", "reasoning_text", "summary_text"}
            or _extract_attr(block, "thought") is True
        ):
            extracted_r: list[dict[str, Any]] = []
            for attr_name in ("thinking", "summary", "text", "content"):
                cand_val = _extract_attr(block, attr_name)
                if cand_val is None:
                    continue
                if isinstance(cand_val, Sequence) and not isinstance(cand_val, (str, bytes, bytearray)):
                    extracted_r = _extract_reasoning_parts(cand_val)
                else:
                    text_s = _safe_json(cand_val)
                    if text_s:
                        extracted_r = [{"type": "reasoning", "content": text_s}]
                if extracted_r:
                    break
            parts.extend(extracted_r)
        elif btype in {"text", "output_text", "input_text"} or (not btype and _extract_attr(block, "text") is not None):
            txt = _extract_attr(block, "text")
            if txt is None:
                txt = _extract_attr(block, "content")
            if txt is not None:
                parts.append({"type": "text", "content": _safe_json(txt)})
        elif not btype and _extract_attr(block, "thinking") is not None:
            val = _extract_attr(block, "thinking")
            if val is not None:
                parts.append({"type": "reasoning", "content": _safe_json(val)})
        elif isinstance(block, Mapping):
            parts.append(dict(block.items()))
        else:
            parts.append({"type": btype or "text", "content": _safe_json(block)})
    return parts


def _has_truthy_value(value: Any) -> bool:
    if value is None:
        return False
    try:
        return bool(value)
    except Exception:
        return True


def _is_role_content_tuple(item: Any) -> bool:
    try:
        if not isinstance(item, tuple) or len(item) != 2:
            return False
        role_raw, body = item
        if not isinstance(role_raw, str):
            return False
        if role_raw.strip().lower() not in _LANGCHAIN_TUPLE_ROLE_MAP:
            return False
        return isinstance(body, str) or _has_content_blocks(body)
    except Exception:
        return False


def _is_message_to_dict(item: Any) -> bool:
    try:
        if not isinstance(item, Mapping):
            return False
        keys = set(item.keys())
        if not keys.issubset({"type", "data"}) or "type" not in keys or "data" not in keys:
            return False
        msg_type = item.get("type")
        data = item.get("data")
        if msg_type is None or not isinstance(data, Mapping):
            return False
        if _enum_or_str(msg_type).strip().lower() not in _LANGCHAIN_ROLE_MAP:
            return False
        return _has_extractable_message_body(data)
    except Exception:
        return False


def _object_field_keys(item: Any) -> set[str] | None:
    try:
        if dataclasses.is_dataclass(item) and not isinstance(item, type):
            return {f.name for f in dataclasses.fields(item)}
    except Exception:
        pass
    try:
        cls = type(item)
        model_fields = getattr(cls, "model_fields", None)
        if not isinstance(model_fields, Mapping):
            model_fields = getattr(cls, "__fields__", None)
        if isinstance(model_fields, Mapping):
            return {str(k) for k in model_fields.keys()}
    except Exception:
        pass
    try:
        obj_dict = getattr(item, "__dict__", None)
        if isinstance(obj_dict, Mapping):
            return {str(k) for k in obj_dict.keys()}
    except Exception:
        pass
    return None


def _infer_langchain_role(item: Any) -> str | None:
    if item is None or isinstance(item, (str, bytes, bytearray, tuple)):
        return None
    try:
        role_attr = _extract_attr(item, "role")
        if role_attr is not None and _enum_or_str(role_attr).strip():
            return None
        if isinstance(item, Mapping):
            if _is_message_to_dict(item):
                return _LANGCHAIN_ROLE_MAP[_enum_or_str(item["type"]).strip().lower()]
            if not set(item.keys()).issubset(_LANGCHAIN_DICT_ALLOWED_KEYS):
                return None
        else:
            is_lc_mod = any(
                isinstance(getattr(base, "__module__", None), str) and base.__module__.startswith("langchain")
                for base in type(item).__mro__
            )
            if not is_lc_mod:
                field_keys = _object_field_keys(item)
                if field_keys is None or not field_keys.issubset(_LANGCHAIN_DICT_ALLOWED_KEYS):
                    return None
        msg_type = _extract_attr(item, "type")
        if msg_type is None:
            return None
        mapped = _LANGCHAIN_ROLE_MAP.get(_enum_or_str(msg_type).strip().lower())
        if mapped is None:
            return None
        if not _has_extractable_message_body(item):
            return None
        return mapped
    except Exception:
        return None


def _is_message_item(item: Any) -> bool:
    if item is None or isinstance(item, (str, bytes, bytearray)):
        return False
    return (
        _is_role_content_tuple(item)
        or _extract_attr(item, "role") is not None
        or _extract_attr(item, "parts") is not None
        or _infer_langchain_role(item) is not None
        or _is_standalone_responses_item(item) is not None
    )


def _normalize_single_message(
    msg: Any,
    *,
    default_role: str = "user",
    finish_reason: Any = None,
    force_blocks: bool = False,
) -> dict[str, Any]:
    if _is_role_content_tuple(msg):
        role_raw, body = msg
        out_tuple: dict[str, Any] = {
            "role": _LANGCHAIN_TUPLE_ROLE_MAP[role_raw.strip().lower()],
            "parts": _extract_content_parts(body),
        }
        if _has_truthy_value(finish_reason):
            out_tuple["finish_reason"] = _enum_or_str(finish_reason)
        return out_tuple

    if _is_message_to_dict(msg):
        default_role = _LANGCHAIN_ROLE_MAP[_enum_or_str(msg["type"]).strip().lower()]
        msg = msg["data"]

    try:
        parts_candidate = msg.get("parts") if isinstance(msg, Mapping) else _SENTINEL
    except Exception:
        parts_candidate = _SENTINEL

    if parts_candidate is not _SENTINEL and _iter_seq(parts_candidate) is not None:
        raw_parts = _iter_seq(parts_candidate)
        role_check_raw = _extract_attr(msg, "role")
        has_valid_role = role_check_raw is not None and bool(_enum_or_str(role_check_raw).strip())
        canonical_part_types = {"text", "reasoning", "tool_call", "tool_call_response", "blob", "uri"}

        def _is_canonical_part(p: Any) -> bool:
            if not isinstance(p, Mapping):
                return False
            ptype = _extract_attr(p, "type")
            if not isinstance(ptype, str) or ptype not in canonical_part_types:
                return False
            if ptype in {"text", "reasoning"} and "content" not in p:
                return False
            return True

        # Distinguish pre-normalized BlueKing dicts from Gemini Content(role=..., parts=[Part(...)]) or raw provider blocks
        if has_valid_role and raw_parts is not None and all(_is_canonical_part(p) for p in raw_parts):
            try:
                out = dict(msg.items())
                has_fr = "finish_reason" in out
            except Exception:
                out = {}
                has_fr = False
            if out and not has_fr:
                fr_val = finish_reason if finish_reason is not None else _extract_attr(msg, "finish_reason")
                if not _has_truthy_value(fr_val):
                    fr_val = _extract_attr(msg, "stop_reason")
                if _has_truthy_value(fr_val):
                    out["finish_reason"] = _enum_or_str(fr_val)
            if out:
                return out

    role_raw = _extract_attr(msg, "role")
    role_candidate = _enum_or_str(role_raw) if role_raw is not None else ""
    if role_candidate.strip():
        role_str = role_candidate
    else:
        role_str = _infer_langchain_role(msg) or default_role
    tc_call_id = _extract_attr(msg, "tool_call_id")

    raw_content = _extract_attr(msg, "content")
    gemini_parts = _iter_seq(_extract_attr(msg, "parts")) if raw_content is None else None
    content_source = gemini_parts if gemini_parts is not None else raw_content

    parts: list[dict[str, Any]] = []
    if tc_call_id is not None or (role_str.strip().lower() == "tool" and not _has_content_blocks(content_source)):
        resp_part: dict[str, Any] = {"type": "tool_call_response"}
        if tc_call_id is not None:
            resp_part["id"] = _safe_str(tc_call_id)
        if content_source is not None:
            resp_part["response"] = content_source
        parts.append(resp_part)
    else:
        reasoning_val = _extract_attr(msg, "reasoning_content")
        if reasoning_val is None:
            reasoning_val = _extract_attr(msg, "reasoning")
        parts.extend(_extract_reasoning_parts(reasoning_val))
        parts.extend(
            _extract_content_parts(
                content_source,
                force_blocks=(force_blocks or gemini_parts is not None),
            )
        )

        tc_items = _iter_seq(_extract_attr(msg, "tool_calls"))
        if tc_items:
            for tc in tc_items:
                parts.append(_convert_tool_call(tc))

    normalized: dict[str, Any] = {"role": role_str, "parts": parts}
    fr_val = finish_reason if finish_reason is not None else _extract_attr(msg, "finish_reason")
    if fr_val is None:
        fr_val = _extract_attr(msg, "stop_reason")
    if _has_truthy_value(fr_val):
        normalized["finish_reason"] = _enum_or_str(fr_val)
    return normalized


def _is_standalone_responses_item(item: Any) -> str | None:
    if isinstance(item, (str, bytes, bytearray)):
        return None
    if _extract_attr(item, "role") is not None or _extract_attr(item, "parts") is not None:
        return None
    btype_raw = _extract_attr(item, "type")
    if btype_raw is None:
        return None
    btype = _enum_or_str(btype_raw).strip().lower()
    if btype in {"function_call", "reasoning"}:
        return "assistant"
    if btype == "function_call_output":
        return "tool"
    return None


def _format_parts_messages(role: str, content: Any) -> str:
    items = _iter_seq(content)
    if (
        items
        and not _is_role_content_tuple(content)
        and all(_is_message_item(item) for item in items)
        and any(
            _is_role_content_tuple(item)
            or _extract_attr(item, "role") is not None
            or _extract_attr(item, "parts") is not None
            or _infer_langchain_role(item) is not None
            for item in items
        )
    ):
        normalized_items: list[dict[str, Any]] = []
        for item in items:
            if (
                _is_role_content_tuple(item)
                or _extract_attr(item, "role") is not None
                or _extract_attr(item, "parts") is not None
                or _infer_langchain_role(item) is not None
            ):
                normalized_items.append(_normalize_single_message(item))
            else:
                inferred_role = _is_standalone_responses_item(item) or "assistant"
                normalized_items.append(
                    {"role": inferred_role, "parts": _extract_content_parts([item], force_blocks=True)}
                )
        return _safe_json(normalized_items)
    return _safe_json([{"role": role, "parts": _extract_content_parts(content)}])


def _is_standalone_chat_message(value: Any) -> bool:
    if value is None or isinstance(value, (str, bytes, bytearray, tuple)):
        return False
    if _infer_langchain_role(value) is not None:
        return True
    role_val = _extract_attr(value, "role")
    if role_val is not None:
        if _enum_or_str(role_val).strip().lower() in _LANGCHAIN_ROLE_MAP and (
            _has_extractable_message_body(value) or _iter_seq(_extract_attr(value, "parts")) is not None
        ):
            return True
    return False


def _is_message_sequence(value: Any) -> bool:
    items = _iter_seq(value)
    if not items or _is_role_content_tuple(value):
        return False
    return all(_is_message_item(item) for item in items) and any(
        _is_role_content_tuple(item)
        or _extract_attr(item, "role") is not None
        or _extract_attr(item, "parts") is not None
        or _infer_langchain_role(item) is not None
        for item in items
    )


def _is_empty_agent_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (bytes, bytearray)):
        return len(value) == 0
    if isinstance(value, (Mapping, Sequence, AbstractSet)):
        try:
            return len(value) == 0
        except Exception:
            return False
    return False


def _is_state_container(value: Any) -> bool:
    if value is None or isinstance(value, (str, bytes, bytearray, tuple)):
        return False
    if isinstance(value, Mapping):
        return True
    try:
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return True
    except Exception:
        pass
    return callable(_extract_attr(value, "model_dump")) or callable(_extract_attr(value, "dict"))


def _is_opaque_runtime_helper(value: Any) -> bool:
    if value is None or isinstance(
        value,
        (
            str,
            bytes,
            bytearray,
            int,
            float,
            complex,
            bool,
            Mapping,
            Sequence,
            AbstractSet,
            Enum,
            uuid.UUID,
            Path,
        ),
    ):
        return False
    if callable(value):
        return True
    try:
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return False
    except Exception:
        pass
    if callable(_extract_attr(value, "model_dump")) or callable(_extract_attr(value, "dict")):
        return False
    if _is_standalone_chat_message(value):
        return False
    return True


def _unwrap_agent_state(container: Any) -> Any:
    if _is_standalone_chat_message(container):
        return container
    is_map = isinstance(container, Mapping)
    for key in _AGENT_STATE_KEYS:
        val: Any = None
        if is_map:
            try:
                val = container.get(key)
            except Exception:
                val = None
        else:
            val = _extract_attr(container, key)
        if val is not None and not _is_empty_agent_value(val):
            return val
    return container


def _unwrap_var_positional(values: tuple[Any, ...]) -> Any:
    if not values:
        return None
    for val in values:
        if _is_message_sequence(val):
            return val
    filtered = [val for val in values if val is not None and not callable(val) and not _is_opaque_runtime_helper(val)]
    if len(filtered) == 1:
        val = filtered[0]
        return _unwrap_agent_state(val) if _is_state_container(val) else val
    if filtered:
        for val in filtered:
            if _is_standalone_chat_message(val):
                return val
        return filtered
    return None


def _select_agent_input_payload(
    bound_args: Mapping[str, Any],
    *,
    var_pos_param: str | None = None,
) -> Any:
    fallback_empty: Any = _SENTINEL

    for key in _AGENT_PROMPT_KEYS:
        val = bound_args.get(key)
        if val is None:
            continue
        resolved = _unwrap_agent_state(val) if _is_state_container(val) else val
        if not _is_empty_agent_value(resolved):
            return resolved
        if fallback_empty is _SENTINEL:
            fallback_empty = resolved

    for key in _AGENT_MESSAGES_KEYS:
        val = bound_args.get(key)
        if val is None:
            continue
        if not _is_empty_agent_value(val):
            return val
        if fallback_empty is _SENTINEL:
            fallback_empty = val

    if len(bound_args) == 1:
        only_key, only_val = next(iter(bound_args.items()))
        if var_pos_param is not None and only_key == var_pos_param and isinstance(only_val, tuple):
            return _unwrap_var_positional(only_val)
        if only_val is None:
            return None
        return _unwrap_agent_state(only_val) if _is_state_container(only_val) else only_val

    for val in bound_args.values():
        if _is_message_sequence(val):
            return val

    filtered: dict[str, Any] = {}
    for k, val in bound_args.items():
        if val is None or callable(val):
            continue
        if isinstance(k, str) and k.strip().lower() in _AGENT_HELPER_PARAM_NAMES:
            continue
        if isinstance(k, str) and k in _AGENT_STATE_KEYS and _is_empty_agent_value(val):
            continue
        if _is_opaque_runtime_helper(val):
            continue
        if var_pos_param is not None and k == var_pos_param and isinstance(val, tuple):
            unwrapped_pos = _unwrap_var_positional(val)
            if unwrapped_pos is None:
                continue
            filtered[k] = unwrapped_pos
            continue
        filtered[k] = val

    if len(filtered) == 1:
        only_val = next(iter(filtered.values()))
        return _unwrap_agent_state(only_val) if _is_state_container(only_val) else only_val
    if filtered:
        for val in filtered.values():
            if _is_message_sequence(val):
                return val
        for val in filtered.values():
            if _is_standalone_chat_message(val):
                return val
        return filtered
    if fallback_empty is not _SENTINEL:
        return fallback_empty
    return None


def _populate_agent_input(
    span: Span,
    bound_args: Mapping[str, Any],
    *,
    var_pos_param: str | None = None,
) -> None:
    if not bound_args:
        return
    try:
        payload = _select_agent_input_payload(bound_args, var_pos_param=var_pos_param)
    except Exception:
        payload = dict(bound_args)
    if payload is None:
        return
    try:
        if _is_standalone_chat_message(payload):
            formatted = _format_parts_messages("user", [payload])
        else:
            formatted = _format_parts_messages("user", payload)
    except Exception:
        formatted = _safe_json([{"role": "user", "parts": [{"type": "text", "content": _safe_str(payload)}]}])
    span.set_attribute("gen_ai.input.messages", formatted)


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
        explicitly_bound = set(bound.arguments)
        bound.apply_defaults()
        arguments = dict(bound.arguments)
        if strip_param is not None and args:
            if unconditional_strip:
                arguments.pop(strip_param, None)
            elif strip_param == "cls":
                if isinstance(args[0], type):
                    arguments.pop(strip_param, None)
            elif strip_param == "self":
                if type(args[0]) not in _NON_SELF_BUILTIN_TYPES:
                    arguments.pop(strip_param, None)
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD and param.name in arguments:
                var_kw = arguments.pop(param.name, None)
                if isinstance(var_kw, Mapping):
                    for k, v in var_kw.items():
                        if k not in arguments or k not in explicitly_bound:
                            arguments[k] = v
                break
        return arguments
    except Exception:
        return {"args": args, **kwargs}


def _populate_usage(span: Span, usage: Any) -> None:
    if usage is None:
        return
    openai_prompt = _safe_int(_extract_attr(usage, "prompt_tokens"))
    anthropic_or_responses_input = _safe_int(_extract_attr(usage, "input_tokens"))
    gemini_prompt = _safe_int(_extract_attr(usage, "prompt_token_count"))

    openai_completion = _safe_int(_extract_attr(usage, "completion_tokens"))
    anthropic_or_responses_output = _safe_int(_extract_attr(usage, "output_tokens"))
    gemini_candidates = _safe_int(_extract_attr(usage, "candidates_token_count"))

    prompt_details = _extract_attr(usage, "prompt_tokens_details") or _extract_attr(usage, "input_tokens_details")
    cached_from_details = (
        _safe_int(_extract_attr(prompt_details, "cached_tokens")) if prompt_details is not None else None
    )
    anthropic_cache_read = _safe_int(_extract_attr(usage, "cache_read_input_tokens"))
    cached = cached_from_details
    if cached is None:
        cached = anthropic_cache_read
    if cached is None:
        cached = _safe_int(_extract_attr(usage, "prompt_cache_hit_tokens"))
    if cached is None:
        cached = _safe_int(_extract_attr(usage, "cached_content_token_count"))

    cache_write = _safe_int(_extract_attr(usage, "cache_creation_input_tokens"))

    completion_details = _extract_attr(usage, "completion_tokens_details") or _extract_attr(
        usage, "output_tokens_details"
    )
    reasoning_from_details = (
        _safe_int(_extract_attr(completion_details, "reasoning_tokens")) if completion_details is not None else None
    )
    gemini_thoughts = _safe_int(_extract_attr(usage, "thoughts_token_count"))
    reasoning = reasoning_from_details if reasoning_from_details is not None else gemini_thoughts

    # OTel GenAI invariant: input_tokens includes cache_read + cache_write; output_tokens includes reasoning.
    # Anthropic Usage.input_tokens excludes cache tokens; Gemini candidates_token_count excludes thoughts_token_count.
    if openai_prompt is not None:
        input_tokens: int | None = openai_prompt
    elif anthropic_or_responses_input is not None:
        is_anthropic_cache_shape = prompt_details is None and (
            anthropic_cache_read is not None or cache_write is not None
        )
        input_tokens = (
            anthropic_or_responses_input + (anthropic_cache_read or 0) + (cache_write or 0)
            if is_anthropic_cache_shape
            else anthropic_or_responses_input
        )
    else:
        input_tokens = gemini_prompt

    if openai_completion is not None:
        output_tokens: int | None = openai_completion
    elif anthropic_or_responses_output is not None:
        output_tokens = anthropic_or_responses_output
    elif gemini_candidates is not None:
        output_tokens = gemini_candidates + (gemini_thoughts or 0)
    else:
        output_tokens = None

    if input_tokens is not None:
        span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    if output_tokens is not None:
        span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    if cached is not None:
        span.set_attribute("gen_ai.usage.cache_read.input_tokens", cached)
    if cache_write is not None:
        span.set_attribute("gen_ai.usage.cache_write.input_tokens", cache_write)
    if reasoning is not None:
        span.set_attribute("gen_ai.usage.reasoning.output_tokens", reasoning)


def _populate_llm_input(
    span: Span,
    operation: str,
    bound_args: dict[str, Any],
    model: str | None,
    provider: str | None,
) -> None:
    req_model = model or bound_args.get("model")
    if req_model:
        req_model_str = _safe_str(req_model)
        span.set_attribute("gen_ai.request.model", req_model_str)
        span.update_name(f"{operation} {req_model_str}")
    if provider:
        span.set_attribute("gen_ai.provider.name", _safe_str(provider))
    if get_should_capture_content():
        for sys_key in ("system", "instructions", "system_instruction"):
            sys_val = bound_args.get(sys_key)
            if sys_val is not None:
                sys_parts = _extract_content_parts(sys_val)
                if sys_parts:
                    span.set_attribute("gen_ai.system_instructions", _safe_json(sys_parts))
                break

        msg_input: Any = bound_args
        for key in ("messages", "input", "contents"):
            if key in bound_args and bound_args[key] is not None:
                msg_input = bound_args[key]
                break
        span.set_attribute("gen_ai.input.messages", _format_parts_messages("user", msg_input))


def _build_assistant_message_from_choice(choice: Any) -> dict[str, Any] | None:
    msg = _extract_attr(choice, "message")
    if msg is None:
        msg = _extract_attr(choice, "delta")
    if msg is None:
        return None
    fr = _extract_attr(choice, "finish_reason")
    if not _has_truthy_value(fr):
        fr = _extract_attr(choice, "stop_reason")
    return _normalize_single_message(msg, default_role="assistant", finish_reason=fr)


def _build_assistant_message_from_candidate(candidate: Any) -> tuple[dict[str, Any] | None, Any]:
    fr = _extract_attr(candidate, "finish_reason")
    content = _extract_attr(candidate, "content")
    if content is None:
        return None, fr
    msg = _normalize_single_message(content, default_role="model", finish_reason=fr, force_blocks=True)
    return msg, fr


def _extract_responses_output_message(output_items: list[Any], result: Any) -> tuple[dict[str, Any] | None, Any]:
    parts: list[dict[str, Any]] = []
    for item in output_items:
        itype_raw = _extract_attr(item, "type")
        itype = _enum_or_str(itype_raw).strip().lower() if itype_raw is not None else ""
        if itype == "reasoning":
            summary = _extract_attr(item, "summary")
            content = _extract_attr(item, "content")
            parts.extend(_extract_reasoning_parts(summary) or _extract_reasoning_parts(content))
        elif itype == "function_call":
            parts.append(_convert_tool_call(item))
        elif itype == "message":
            msg_content = _extract_attr(item, "content")
            parts.extend(_extract_content_parts(msg_content))
        else:
            parts.extend(_extract_content_parts([item]))
    if not parts:
        return None, None
    incomplete = _extract_attr(result, "incomplete_details")
    fr = _extract_attr(incomplete, "reason") if incomplete is not None else None
    out_msg: dict[str, Any] = {"role": "assistant", "parts": parts}
    if _has_truthy_value(fr):
        out_msg["finish_reason"] = _enum_or_str(fr)
    return out_msg, fr


def _has_extractable_message_body(result: Any) -> bool:
    if _extract_attr(result, "parts", _SENTINEL) is not _SENTINEL:
        return True
    if _extract_attr(result, "content") is not None:
        return True
    if _extract_attr(result, "tool_calls") is not None:
        return True
    return _extract_attr(result, "reasoning_content") is not None or _extract_attr(result, "reasoning") is not None


def _is_direct_message_response(result: Any) -> bool:
    if result is None or isinstance(result, (str, bytes, bytearray, Sequence, set, frozenset)):
        return False
    content = _extract_attr(result, "content")
    if _has_content_blocks(content):
        return True
    if not _has_extractable_message_body(result):
        return False
    msg_type = _extract_attr(result, "type")
    if msg_type is not None and _enum_or_str(msg_type).strip().lower() == "message":
        return True
    role = _extract_attr(result, "role")
    if role is not None and _enum_or_str(role).strip().lower() in {"assistant", "model"}:
        return True
    if _extract_attr(result, "tool_calls") is not None:
        return True
    if _extract_attr(result, "stop_reason") is not None or _extract_attr(result, "finish_reason") is not None:
        return True
    return _extract_attr(result, "reasoning_content") is not None


def _populate_embedding_output(span: Span, result: Any) -> None:
    if result is None:
        return
    resp_model = _extract_attr(result, "model") or _extract_attr(result, "model_version")
    if resp_model:
        span.set_attribute("gen_ai.response.model", _safe_str(resp_model))
    resp_id = _extract_attr(result, "id") or _extract_attr(result, "response_id")
    if resp_id:
        span.set_attribute("gen_ai.response.id", _safe_str(resp_id))
    usage = _extract_attr(result, "usage")
    if usage is None:
        usage = _extract_attr(result, "usage_metadata")
    _populate_usage(span, usage)


def _populate_llm_output(span: Span, result: Any, *, skip_output_messages: bool = False) -> None:
    if result is None:
        return
    resp_model = _extract_attr(result, "model") or _extract_attr(result, "model_version")
    if resp_model:
        span.set_attribute("gen_ai.response.model", _safe_str(resp_model))
    resp_id = _extract_attr(result, "id") or _extract_attr(result, "response_id")
    if resp_id:
        span.set_attribute("gen_ai.response.id", _safe_str(resp_id))

    usage = _extract_attr(result, "usage")
    if usage is None:
        usage = _extract_attr(result, "usage_metadata")
    _populate_usage(span, usage)

    capture = get_should_capture_content() and not skip_output_messages

    choices = _iter_seq(_extract_attr(result, "choices"))
    if choices:
        reasons: list[str] = []
        for c in choices:
            r = _extract_attr(c, "finish_reason")
            if not _has_truthy_value(r):
                r = _extract_attr(c, "stop_reason")
            if _has_truthy_value(r):
                reasons.append(_enum_or_str(r))
        if reasons:
            span.set_attribute("gen_ai.response.finish_reasons", reasons)
        if capture:
            out_msgs = [m for m in (_build_assistant_message_from_choice(c) for c in choices) if m is not None]
            if out_msgs:
                span.set_attribute("gen_ai.output.messages", _safe_json(out_msgs))
            else:
                span.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", result))
        return

    candidates = _iter_seq(_extract_attr(result, "candidates"))
    if candidates:
        built = [_build_assistant_message_from_candidate(c) for c in candidates]
        reasons = [_enum_or_str(fr) for _, fr in built if _has_truthy_value(fr)]
        if reasons:
            span.set_attribute("gen_ai.response.finish_reasons", reasons)
        if capture:
            out_msgs = [m for m, _ in built if m is not None]
            if out_msgs:
                span.set_attribute("gen_ai.output.messages", _safe_json(out_msgs))
        return

    resp_output = _iter_seq(_extract_attr(result, "output"))
    if resp_output and (
        _extract_attr(result, "object") == "response"
        or any(_extract_attr(item, "type") in {"message", "function_call", "reasoning"} for item in resp_output)
    ):
        resp_msg, resp_fr = _extract_responses_output_message(resp_output, result)
        if _has_truthy_value(resp_fr):
            span.set_attribute("gen_ai.response.finish_reasons", [_enum_or_str(resp_fr)])
        if capture and resp_msg is not None:
            span.set_attribute("gen_ai.output.messages", _safe_json([resp_msg]))
        return

    if _is_direct_message_response(result):
        direct_fr = _extract_attr(result, "stop_reason")
        if not _has_truthy_value(direct_fr):
            direct_fr = _extract_attr(result, "finish_reason")
        if _has_truthy_value(direct_fr):
            span.set_attribute("gen_ai.response.finish_reasons", [_enum_or_str(direct_fr)])
        if capture:
            out_msg = _normalize_single_message(result, default_role="assistant", finish_reason=direct_fr)
            span.set_attribute("gen_ai.output.messages", _safe_json([out_msg]))
    elif capture:
        span.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", result))


def _extract_usage_details_dict(details: Any) -> dict[str, Any] | None:
    if details is None:
        return None
    out: dict[str, Any] = {}
    if isinstance(details, Mapping):
        for k, v in details.items():
            if v is not None:
                out[k] = v
        return out or None
    for key in _USAGE_DETAIL_FIELDS:
        val = _extract_attr(details, key)
        if val is not None:
            out[key] = val
    return out or None


def _extract_usage_dict(usage: Any) -> dict[str, Any] | None:
    if usage is None:
        return None
    out: dict[str, Any] = {}
    items = usage.items() if isinstance(usage, Mapping) else ((k, _extract_attr(usage, k)) for k in _USAGE_FIELDS)
    for k, v in items:
        if v is None:
            continue
        if k in _USAGE_DETAIL_KEYS or isinstance(v, Mapping):
            sub = _extract_usage_details_dict(v)
            if sub:
                out[k] = sub
        elif hasattr(v, "model_dump") or (not isinstance(v, (bool, int, float, str, bytes, Sequence))):
            sub = _extract_usage_details_dict(v)
            if sub:
                out[k] = sub
        else:
            out[k] = v
    return out or None


def _merge_usage_dict(existing: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    if existing is None:
        return dict(incoming)
    merged = dict(existing)
    if (
        "total_tokens" not in incoming
        and "total_token_count" not in incoming
        and any(
            k in incoming
            for k in (
                "input_tokens",
                "prompt_tokens",
                "prompt_token_count",
                "output_tokens",
                "completion_tokens",
                "candidates_token_count",
            )
        )
    ):
        merged.pop("total_tokens", None)
        merged.pop("total_token_count", None)
    for group in _USAGE_SCALAR_ALIAS_GROUPS:
        if any(k in incoming for k in group):
            for k in group:
                merged.pop(k, None)
    for k_a, k_b in _USAGE_DETAIL_ALIAS_PAIRS:
        if (
            k_a in incoming
            and k_b not in incoming
            and isinstance(merged.get(k_b), dict)
            and isinstance(incoming[k_a], dict)
        ):
            old_other = merged.pop(k_b)
            prev_same = merged.get(k_a)
            merged[k_a] = {**old_other, **(prev_same if isinstance(prev_same, dict) else {})}
        elif (
            k_b in incoming
            and k_a not in incoming
            and isinstance(merged.get(k_a), dict)
            and isinstance(incoming[k_b], dict)
        ):
            old_other = merged.pop(k_a)
            prev_same = merged.get(k_b)
            merged[k_b] = {**old_other, **(prev_same if isinstance(prev_same, dict) else {})}
    for k, v in incoming.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = {**merged[k], **v}
        else:
            merged[k] = v
    return merged


def _format_tool_arg_chunk(raw_args: Any) -> str | None:
    if raw_args is None:
        return None
    if isinstance(raw_args, str):
        return raw_args or None
    if isinstance(raw_args, Mapping) and len(raw_args) == 0:
        return None
    return _safe_json(raw_args)


def _parse_tool_call_delta(
    tc: Any,
    fallback_idx: int,
    *,
    capture_content: bool,
) -> tuple[int, str | None, str | None, str | None]:
    if not capture_content:
        return fallback_idx, None, None, None
    tc_idx_val = _safe_int(_extract_attr(tc, "index"))
    tc_idx = tc_idx_val if tc_idx_val is not None else fallback_idx
    tc_id = _extract_attr(tc, "call_id") or _extract_attr(tc, "id")
    tc_id_str = _safe_str(tc_id) if tc_id else None
    func = _extract_attr(tc, "function")
    if func is not None:
        fname = _extract_attr(func, "name")
        fargs = _extract_attr(func, "arguments")
    else:
        fname = _extract_attr(tc, "name")
        fargs = _extract_attr(tc, "arguments")
        if fargs is None:
            fargs = _extract_attr(tc, "input")
        if fargs is None:
            fargs = _extract_attr(tc, "args")
    fname_str = _enum_or_str(fname) if fname else None
    fargs_str = _format_tool_arg_chunk(fargs)
    return tc_idx, tc_id_str, fname_str, fargs_str


def _extract_delta_pieces(
    delta: Any,
    *,
    capture_content: bool,
    fallback_block_idx: int = 0,
    event_type: str | None = None,
) -> tuple[list[str], list[str], list[tuple[int, str | None, str | None, str | None]]]:
    reasoning_pieces: list[str] = []
    text_pieces: list[str] = []
    parsed_tcs: list[tuple[int, str | None, str | None, str | None]] = []
    if delta is None:
        return reasoning_pieces, text_pieces, parsed_tcs

    if isinstance(delta, str):
        if capture_content and delta:
            ev = (event_type or "").lower()
            if "reasoning" in ev or "thinking" in ev:
                reasoning_pieces.append(delta)
            elif "arguments" in ev:
                parsed_tcs.append((fallback_block_idx, None, None, delta))
            elif not ev or "text" in ev or "content" in ev or "refusal" in ev:
                text_pieces.append(delta)
        return reasoning_pieces, text_pieces, parsed_tcs

    dtype_raw = _extract_attr(delta, "type")
    dtype = _enum_or_str(dtype_raw).strip().lower() if dtype_raw is not None else None

    if dtype == "signature_delta":
        return reasoning_pieces, text_pieces, parsed_tcs
    if dtype == "thinking_delta":
        if capture_content:
            val = _extract_attr(delta, "thinking")
            if val is None:
                val = _extract_attr(delta, "text")
            if val is None:
                val = _extract_attr(delta, "content")
            if isinstance(val, str) and val:
                reasoning_pieces.append(val)
        return reasoning_pieces, text_pieces, parsed_tcs
    if dtype == "text_delta":
        if capture_content:
            val = _extract_attr(delta, "text")
            if val is None:
                val = _extract_attr(delta, "content")
            if isinstance(val, str) and val:
                text_pieces.append(val)
        return reasoning_pieces, text_pieces, parsed_tcs
    if dtype == "input_json_delta":
        if capture_content:
            raw_json = _extract_attr(delta, "partial_json")
            if raw_json is None:
                raw_json = _extract_attr(delta, "arguments")
            if raw_json is None:
                raw_json = _extract_attr(delta, "input")
            fargs_str = _format_tool_arg_chunk(raw_json)
            if fargs_str is not None:
                parsed_tcs.append((fallback_block_idx, None, None, fargs_str))
        return reasoning_pieces, text_pieces, parsed_tcs

    if capture_content:
        r_val = _extract_attr(delta, "reasoning_content")
        if r_val is None:
            r_val = _extract_attr(delta, "reasoning")
        if isinstance(r_val, str) and r_val:
            reasoning_pieces.append(r_val)
        elif r_val is not None:
            for part in _extract_reasoning_parts(r_val):
                if isinstance(part.get("content"), str) and part["content"]:
                    reasoning_pieces.append(part["content"])

        c_val = _extract_attr(delta, "content")
        if isinstance(c_val, str):
            if c_val:
                text_pieces.append(c_val)
        elif _has_content_blocks(c_val):
            for part in _extract_content_parts(c_val):
                ptype = part.get("type")
                if ptype == "reasoning" and isinstance(part.get("content"), str) and part["content"]:
                    reasoning_pieces.append(part["content"])
                elif ptype == "text" and isinstance(part.get("content"), str) and part["content"]:
                    text_pieces.append(part["content"])
                elif ptype == "tool_call":
                    parsed_tcs.append(
                        (
                            -1,
                            part.get("id"),
                            part.get("name"),
                            _format_tool_arg_chunk(part.get("arguments")),
                        )
                    )
        elif c_val is None:
            t_val = _extract_attr(delta, "text")
            if isinstance(t_val, str) and t_val:
                text_pieces.append(t_val)

    delta_tcs = _iter_seq(_extract_attr(delta, "tool_calls"))
    if delta_tcs:
        for tc_pos, tc in enumerate(delta_tcs):
            parsed_tcs.append(_parse_tool_call_delta(tc, tc_pos, capture_content=capture_content))

    return reasoning_pieces, text_pieces, parsed_tcs
