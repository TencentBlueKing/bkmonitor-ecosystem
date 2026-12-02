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
        "gen_ai.tool.type",
    }
)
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


def normalize_attributes(attrs: Mapping[str, Any] | None) -> dict[str, Any]:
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

    reasons = out.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, tuple):
        out["gen_ai.response.finish_reasons"] = tuple(_normalize_finish_reason(r) for r in reasons)
    elif isinstance(reasons, list):
        out["gen_ai.response.finish_reasons"] = [_normalize_finish_reason(r) for r in reasons]

    tool_type = out.get("gen_ai.tool.type")
    if isinstance(tool_type, str) and tool_type not in _VALID_TOOL_TYPES:
        out["gen_ai.tool.type"] = "function"

    for msg_key in ("gen_ai.input.messages", "gen_ai.output.messages"):
        if msg_key in out:
            out[msg_key] = _normalize_message_list(out[msg_key])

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

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        out_spans: list[Any] = []
        for span in spans:
            try:
                attrs = span.attributes
                if not attrs or _TARGET_NORMALIZE_KEYS.isdisjoint(attrs):
                    out_spans.append(span)
                else:
                    out_spans.append(_NormalizedSpanProxy(span, normalize_attributes(attrs)))
            except Exception as exc:
                logger.debug("Span attribute normalization failed; forwarding original span: %s", exc)
                out_spans.append(span)
        return self._inner.export(out_spans)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)
