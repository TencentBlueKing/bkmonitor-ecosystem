"""Span attribute & payload normalizer aligning LoongSuite output to BlueKing OTel GenAI spec."""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from .decorators._state import _mark_export_enter, _mark_export_exit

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

# Google ADK native telemetry writes the tool class name into gen_ai.tool.type
# (google/adk/telemetry/tracing.py: `tool.__class__.__name__`); map it to the closed enum.
# Built-in BaseTool subclasses collected from google-adk 2.15.0 source; all map to "function".
_ADK_TOOL_CLASS_NAMES: frozenset[str] = frozenset(
    {
        "AgentTool",
        "AuthenticatedFunctionTool",
        "BaseAuthenticatedTool",
        "BaseRetrievalTool",
        "BaseTool",
        "BigQueryTool",
        "BigtableParameterizedViewTool",
        "ComputerUseTool",
        "CrewaiTool",
        "DiscoveryEngineSearchTool",
        "EditFileTool",
        "EnterpriseWebSearchTool",
        "ExampleTool",
        "ExecuteBashTool",
        "ExecuteTool",
        "FilesRetrieval",
        "FinishTaskTool",
        "FunctionTool",
        "GoogleApiTool",
        "GoogleMapsGroundingTool",
        "GoogleSearchAgentTool",
        "GoogleSearchTool",
        "GoogleTool",
        "IntegrationConnectorTool",
        "LangchainTool",
        "ListSkillsTool",
        "LlamaIndexRetrieval",
        "LoadArtifactsTool",
        "LoadMcpResourceTool",
        "LoadMemoryTool",
        "LoadSkillResourceTool",
        "LoadSkillTool",
        "LongRunningFunctionTool",
        "MCPTool",
        "McpTool",
        "ModelConsultTool",
        "NodeTool",
        "PreloadMemoryTool",
        "ReadFileTool",
        "RestApiTool",
        "RunSkillScriptTool",
        "SearchSkillsTool",
        "SetModelResponseTool",
        "TransferToAgentTool",
        "UnloadSkillTool",
        "UrlContextTool",
        "VertexAiLoadProfilesTool",
        "VertexAiRagRetrieval",
        "VertexAiSearchTool",
        "WriteFileTool",
        "_BigtableQueryTool",
        "_MongoDbTool",
        "_SingleTurnAgentTool",
        "_TaskAgentTool",
    }
)
_TOOL_TYPE_MAP: dict[str, str] = dict.fromkeys(_ADK_TOOL_CLASS_NAMES, "function")


_FINISH_REASON_MAP: dict[str, str] = {
    "tool_calls": "tool_call",
    "tool_use": "tool_call",
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "STOP": "stop",
    "MAX_TOKENS": "length",
}
_RAW_NORMALIZE_TOKENS = (
    "tool_calls",
    "tool_use",
    "end_turn",
    "stop_sequence",
    "max_tokens",
    "STOP",
    "MAX_TOKENS",
    "base64_blob",
)


def _normalize_finish_reason(value: Any) -> Any:
    if isinstance(value, str):
        return _FINISH_REASON_MAP.get(value, value)
    return value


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

    changed = False
    out: list[Any] = []
    for msg in data:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        msg_copy = dict(msg)
        fr = msg_copy.get("finish_reason")
        mapped_fr = _normalize_finish_reason(fr)
        if mapped_fr != fr:
            msg_copy["finish_reason"] = mapped_fr
            changed = True
        parts = msg_copy.get("parts")
        if isinstance(parts, list):
            new_parts = []
            parts_changed = False
            for part in parts:
                if isinstance(part, dict) and part.get("type") == "base64_blob":
                    p_copy = dict(part)
                    p_copy["type"] = "blob"
                    new_parts.append(p_copy)
                    parts_changed = True
                else:
                    new_parts.append(part)
            if parts_changed:
                msg_copy["parts"] = new_parts
                changed = True
        out.append(msg_copy)

    if not changed:
        return raw
    return json.dumps(out, ensure_ascii=False, separators=(",", ":")) if was_str else out


def normalize_attributes(attrs: Mapping[str, Any] | None) -> dict[str, Any]:
    """Convert LoongSuite GenAI attributes into BlueKing standard OTel GenAI attributes."""
    out = dict(attrs.items()) if attrs is not None else {}

    # 1. TTFT: LoongSuite emits nanoseconds int -> BlueKing standard expects seconds float
    if "gen_ai.response.time_to_first_token" in out:
        raw_ttft = out.pop("gen_ai.response.time_to_first_token")
        if isinstance(raw_ttft, (int, float)) and not isinstance(raw_ttft, bool):
            out.setdefault("gen_ai.response.time_to_first_chunk", float(raw_ttft) / 1_000_000_000.0)

    # 2. Cache write token naming: cache_creation -> cache_write
    if "gen_ai.usage.cache_creation.input_tokens" in out:
        val = out.pop("gen_ai.usage.cache_creation.input_tokens")
        out.setdefault("gen_ai.usage.cache_write.input_tokens", val)

    # 3. Entry identity alignment: gen_ai.session.id / gen_ai.user.id -> standard keys
    if "gen_ai.session.id" in out:
        val = out.pop("gen_ai.session.id")
        out.setdefault("gen_ai.conversation.id", val)
    if "gen_ai.user.id" in out:
        val = out.pop("gen_ai.user.id")
        out.setdefault("user.id", val)

    # 4. Legacy provider fallback: gen_ai.system -> gen_ai.provider.name
    if "gen_ai.system" in out:
        val = out.pop("gen_ai.system")
        out.setdefault("gen_ai.provider.name", val)

    # 5. Strip non-standard gen_ai.span.kind (standard spec uses gen_ai.operation.name)
    out.pop("gen_ai.span.kind", None)

    # 6. Normalize finish_reasons enum ('tool_calls'/'tool_use' -> 'tool_call', etc.)
    if "gen_ai.response.finish_reasons" in out:
        reasons = out["gen_ai.response.finish_reasons"]
        if isinstance(reasons, tuple):
            out["gen_ai.response.finish_reasons"] = tuple(_normalize_finish_reason(r) for r in reasons)
        elif isinstance(reasons, list):
            out["gen_ai.response.finish_reasons"] = [_normalize_finish_reason(r) for r in reasons]

    # 7. Normalize tool type class names (e.g. Google ADK 'FunctionTool' -> 'function')
    tool_type = out.get("gen_ai.tool.type")
    if isinstance(tool_type, str) and tool_type in _TOOL_TYPE_MAP:
        out["gen_ai.tool.type"] = _TOOL_TYPE_MAP[tool_type]

    # 8. Normalize message JSON payloads (finish_reason + base64_blob)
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

    def to_json(self, indent: int | None = 4) -> str:
        payload = json.loads(self._span.to_json(indent=None))
        payload["attributes"] = dict(self._attributes.items())
        return json.dumps(payload, ensure_ascii=False, indent=indent, default=str)

    def __deepcopy__(self, memo: dict[int, Any]) -> _NormalizedSpanProxy:
        return _NormalizedSpanProxy(
            copy.deepcopy(self._span, memo),
            copy.deepcopy(dict(self._attributes.items()), memo),
        )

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
                    continue
                out_spans.append(_NormalizedSpanProxy(span, normalize_attributes(attrs)))
            except Exception as exc:
                logger.debug("Span attribute normalization failed; forwarding original span: %s", exc)
                out_spans.append(span)
        _mark_export_enter()
        try:
            return self._inner.export(out_spans)
        finally:
            _mark_export_exit()

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)
