# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Span attribute & payload normalizer aligning LoongSuite output to BlueKing OTel GenAI spec."""
# pylint: disable=broad-except

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

logger = logging.getLogger(__name__)

_TARGET_NORMALIZE_KEYS = frozenset(
    {
        "gen_ai.span.kind",
        "gen_ai.response.time_to_first_token",
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.session.id",
        "gen_ai.user.id",
        "gen_ai.system",
        "gen_ai.response.finish_reasons",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        "gen_ai.tool.type",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "gcp.vertex.agent.llm_request",
        "gcp.vertex.agent.llm_response",
        "gcp.vertex.agent.tool_call_args",
        "gcp.vertex.agent.tool_response",
    }
)
_JSON_MESSAGE_KEYS = ("gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions")
_STRING_CONTENT_KEYS = (
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
    "gcp.vertex.agent.llm_request",
    "gcp.vertex.agent.llm_response",
    "gcp.vertex.agent.tool_call_args",
    "gcp.vertex.agent.tool_response",
)
_CONTENT_CAPTURE_KEYS = (*_JSON_MESSAGE_KEYS, *_STRING_CONTENT_KEYS)
_TRUNCATE_TEXT_FIELDS = ("content", "text", "arguments", "response")
_VALID_TOOL_TYPES = frozenset({"function", "extension", "datastore"})
_FINISH_REASON_MAP: dict[str, str] = {
    "tool_calls": "tool_call",
    "tool_use": "tool_call",
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "STOP": "stop",
    "MAX_TOKENS": "length",
}
_RAW_NORMALIZE_TOKENS = (*_FINISH_REASON_MAP, "base64_blob")


def _normalize_finish_reason(value: Any) -> Any:
    return _FINISH_REASON_MAP.get(value, value) if isinstance(value, str) else value


def _normalize_single_message(msg: Any) -> tuple[Any, bool]:
    if not isinstance(msg, dict):
        return msg, False
    msg_copy = dict(msg)
    changed = False
    fr = msg_copy.get("finish_reason")
    mapped_fr = _normalize_finish_reason(fr)
    if mapped_fr != fr:
        msg_copy["finish_reason"] = mapped_fr
        changed = True
    parts = msg_copy.get("parts")
    if isinstance(parts, list):
        new_parts = [
            {**p, "type": "blob"} if (isinstance(p, dict) and p.get("type") == "base64_blob") else p for p in parts
        ]
        if new_parts != parts:
            msg_copy["parts"] = new_parts
            changed = True
    return msg_copy, changed


def _normalize_message_list(raw: Any) -> Any:
    """Normalize finish_reason (e.g. 'tool_calls'/'tool_use' -> 'tool_call') and part type ('base64_blob' -> 'blob')."""
    was_str = isinstance(raw, str)
    if was_str:
        if not any(tok in raw for tok in _RAW_NORMALIZE_TOKENS):
            return raw
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return raw
    else:
        data = raw

    if not isinstance(data, list):
        return raw

    pairs = [_normalize_single_message(msg) for msg in data]
    if not any(changed for _, changed in pairs):
        return raw
    out = [msg for msg, _ in pairs]
    return json.dumps(out, ensure_ascii=False, separators=(",", ":")) if was_str else out


def _trim_dict_fields(obj: dict[str, Any], remaining: list[int]) -> dict[str, Any]:
    out = dict(obj)
    for field in _TRUNCATE_TEXT_FIELDS:
        val = out.get(field)
        if isinstance(val, str | dict | list):
            out[field] = _trim_json_value(val, remaining)
    parts = out.get("parts")
    if isinstance(parts, list):
        out["parts"] = [_trim_dict_fields(p, remaining) if isinstance(p, dict) else p for p in parts]
    return out


def _dump_compact(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _fit_messages_shell(data: list[Any], limit: int) -> tuple[list[Any], int] | None:
    for start in range(len(data)):
        subset = data[start:]
        shell = [_trim_dict_fields(item, [0]) if isinstance(item, dict) else item for item in subset]
        shell_len = len(_dump_compact(shell))
        if shell_len <= limit:
            return subset, limit - shell_len
    return None


def _truncate_messages_json(raw: str, limit: int) -> str | None:
    """Truncate OTel GenAI message list JSON to <= limit chars while preserving valid JSON."""
    if len(raw) <= limit:
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    fitted = _fit_messages_shell(data, limit)
    if fitted is None:
        return None
    subset, budget = fitted
    for _ in range(3):
        rem = [max(0, budget)]
        trimmed = [_trim_dict_fields(item, rem) if isinstance(item, dict) else item for item in subset]
        encoded = _dump_compact(trimmed)
        if len(encoded) <= limit:
            return encoded
        budget -= len(encoded) - limit
    return None


def _trim_json_value(val: Any, remaining: list[int]) -> Any:
    if isinstance(val, str):
        take = min(len(val), remaining[0])
        remaining[0] -= take
        return val[:take]
    if isinstance(val, dict):
        return {k: _trim_json_value(v, remaining) for k, v in val.items()}
    if isinstance(val, list):
        return [_trim_json_value(item, remaining) for item in val]
    return val


def _truncate_json_or_text(raw: str, limit: int) -> str | None:
    """Truncate JSON string preserving valid JSON (or omit if shell won't fit); slice plain text."""
    if len(raw) <= limit:
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return raw[:limit]
    if not isinstance(parsed, dict | list):
        return raw[:limit]
    shell_len = len(_dump_compact(_trim_json_value(parsed, [0])))
    if shell_len > limit:
        return None
    budget = limit - shell_len
    for _ in range(3):
        encoded = _dump_compact(_trim_json_value(parsed, [max(0, budget)]))
        if len(encoded) <= limit:
            return encoded
        budget -= len(encoded) - limit
    return None


def _fit_input_tail(message: Any, limit: int) -> str | None:
    """只剩一条也放不下时保留文本尾部，结构化参数沿用 JSON 裁剪规则。"""
    parts = message.get("parts", [message]) if isinstance(message, dict) else None
    if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
        part = parts[0]
        for key in ("content", "text", "response"):
            value = part.get(key)
            if not isinstance(value, str):
                continue
            # 去掉正文后的长度已经包含引号，后续只计算转义后的字符数。
            part[key] = ""
            budget = limit - len(_dump_compact(message))
            if budget < 0:
                part[key] = value
                break
            low, high = 0, min(len(value), budget)
            while low < high:
                mid = (low + high + 1) // 2
                if len(_dump_compact(value[-mid:])) - 2 <= budget:
                    low = mid
                else:
                    high = mid - 1
            part[key] = value[-low:] if low else ""
            return _dump_compact(message)
    trimmed = _truncate_messages_json(_dump_compact([message]), limit + 2)
    return trimmed[1:-1] if trimmed else None


def _limit_input_messages(out: dict[str, Any], limit: int) -> None:
    """从最近一轮向前保留完整消息，避免旧提示词占满预算。"""
    key = "gen_ai.input.messages"
    raw = out.get(key)
    if not isinstance(raw, str) or len(raw) <= limit:
        return
    try:
        messages = json.loads(raw)
    except (ValueError, RecursionError):
        messages = None
    if not isinstance(messages, list):
        out.pop(key)
        out["bk.gen_ai.input.messages.truncated"] = True
        return

    remaining = limit - 2  # 数组括号
    kept: list[str] = []
    for message in reversed(messages):
        encoded = _dump_compact(message)
        if len(encoded) > remaining:
            out["bk.gen_ai.input.messages.truncated"] = True
            if not kept and remaining > 0:
                tail = _fit_input_tail(message, remaining)
                if tail:
                    kept.append(tail)
            break
        kept.append(encoded)
        remaining -= len(encoded) + 1  # 下一条前的逗号
    if kept or (not messages and limit >= 2):
        out[key] = "[" + ",".join(reversed(kept)) + "]"
    else:
        out.pop(key)
        out["bk.gen_ai.input.messages.truncated"] = True


def _apply_content_length_limit(out: dict[str, Any], limit: int) -> None:
    _limit_input_messages(out, limit)
    for key in _JSON_MESSAGE_KEYS:
        val = out.get(key)
        if isinstance(val, str) and len(val) > limit:
            truncated = _truncate_messages_json(val, limit)
            if truncated is None:
                out.pop(key, None)
            else:
                out[key] = truncated
    for key in _STRING_CONTENT_KEYS:
        val = out.get(key)
        if isinstance(val, str) and len(val) > limit:
            truncated = _truncate_json_or_text(val, limit)
            if truncated is None:
                out.pop(key, None)
            else:
                out[key] = truncated


def _normalize_finish_reasons_attr(out: dict[str, Any]) -> None:
    reasons = out.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, tuple):
        out["gen_ai.response.finish_reasons"] = tuple(_normalize_finish_reason(r) for r in reasons)
    elif isinstance(reasons, list):
        out["gen_ai.response.finish_reasons"] = [_normalize_finish_reason(r) for r in reasons]


def _apply_content_policy(out: dict[str, Any], *, capture_content: bool, max_content_length: int | None) -> None:
    if not capture_content:
        for key in _CONTENT_CAPTURE_KEYS:
            out.pop(key, None)
        return
    if max_content_length is not None and max_content_length > 0:
        _apply_content_length_limit(out, max_content_length)


def normalize_attributes(
    attrs: Mapping[str, Any] | None,
    *,
    capture_content: bool = True,
    max_content_length: int | None = None,
) -> dict[str, Any]:
    """Convert LoongSuite GenAI attributes into BlueKing standard OTel GenAI attributes."""
    out = dict(attrs.items()) if attrs is not None else {}

    if "gen_ai.response.time_to_first_token" in out:
        raw_ttft = out.pop("gen_ai.response.time_to_first_token")
        if isinstance(raw_ttft, int | float) and not isinstance(raw_ttft, bool):
            out.setdefault("gen_ai.response.time_to_first_chunk", float(raw_ttft) / 1_000_000_000.0)

    for old_key, new_key in (
        ("gen_ai.usage.cache_creation.input_tokens", "gen_ai.usage.cache_write.input_tokens"),
        ("gen_ai.session.id", "gen_ai.conversation.id"),
        ("gen_ai.user.id", "user.id"),
        ("gen_ai.system", "gen_ai.provider.name"),
    ):
        if old_key in out:
            out.setdefault(new_key, out.pop(old_key))

    out.pop("gen_ai.span.kind", None)
    _normalize_finish_reasons_attr(out)

    tool_type = out.get("gen_ai.tool.type")
    if isinstance(tool_type, str) and tool_type not in _VALID_TOOL_TYPES:
        out["gen_ai.tool.type"] = "function"

    for msg_key in ("gen_ai.input.messages", "gen_ai.output.messages"):
        if msg_key in out:
            out[msg_key] = _normalize_message_list(out[msg_key])

    _apply_content_policy(out, capture_content=capture_content, max_content_length=max_content_length)
    return out


class _NormalizedSpanProxy:
    """Lightweight ReadableSpan wrapper exposing normalized attributes without mutating the source span."""

    def __init__(self, span: ReadableSpan, attributes: dict[str, Any]) -> None:
        self._span = span
        self._attributes = MappingProxyType(attributes)

    @property
    def attributes(self) -> Mapping[str, Any]:
        return self._attributes

    def __getattr__(self, item: str) -> Any:
        return getattr(self._span, item)


class BkGenAiSpanExporter(SpanExporter):
    """SpanExporter wrapper that normalizes LoongSuite spans before forwarding to inner exporter."""

    def __init__(
        self,
        inner: SpanExporter,
        *,
        capture_content: bool = True,
        max_content_length: int | None = None,
    ) -> None:
        self._inner = inner
        self._capture_content = bool(capture_content)
        self._max_content_length = (
            max_content_length if (max_content_length is not None and max_content_length > 0) else None
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        out_spans: list[Any] = []
        for span in spans:
            try:
                attrs = span.attributes
                if not attrs or _TARGET_NORMALIZE_KEYS.isdisjoint(attrs):
                    out_spans.append(span)
                else:
                    out_spans.append(
                        _NormalizedSpanProxy(
                            span,
                            normalize_attributes(
                                attrs,
                                capture_content=self._capture_content,
                                max_content_length=self._max_content_length,
                            ),
                        )
                    )
            except Exception as exc:
                logger.debug("Span attribute normalization failed; forwarding original span: %s", exc)
                out_spans.append(span)
        return self._inner.export(out_spans)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)
