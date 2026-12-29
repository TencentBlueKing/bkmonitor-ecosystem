# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Unit tests for normalizer, 9-param init(), coexistence, metrics/logs, trace_context, and instrumentors."""

from __future__ import annotations

import asyncio
import math
import os
import threading
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opentelemetry import baggage, metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk import sdk as sdk_mod
from bkm_llm_sdk._exporters import LoggerProvider, _append_http_signal_path, _resolve_headers
from bkm_llm_sdk._exporters import otel_logs as _logs
from bkm_llm_sdk.normalizer import BkGenAiSpanExporter, normalize_attributes


def _init_patched(
    *,
    span_exporter=None,
    metric_reader=None,
    **init_kwargs,
) -> list[str]:
    """Call public init() with optional in-memory OTel backends patched in."""
    with ExitStack() as stack:
        stack.enter_context(patch.object(sdk_mod, "_activate_instrumentors", return_value=[]))
        if span_exporter is not None:
            stack.enter_context(patch.object(sdk_mod, "_build_otlp_exporter", return_value=span_exporter))
            stack.enter_context(patch.object(sdk_mod, "BatchSpanProcessor", SimpleSpanProcessor))
        if metric_reader is not None:
            stack.enter_context(patch.object(sdk_mod, "_build_otlp_metric_exporter", return_value=object()))
            stack.enter_context(patch.object(sdk_mod, "PeriodicExportingMetricReader", lambda _exp: metric_reader))
        return bkm_llm_sdk.init(**init_kwargs)


def test_normalize_attributes_maps_loongsuite_to_bk_standard() -> None:
    attrs = {
        "gen_ai.operation.name": "chat",
        "gen_ai.session.id": "sess-123",
        "gen_ai.response.time_to_first_token": 250_000_000,
        "gen_ai.response.finish_reasons": ["tool_calls", "length"],
        "gen_ai.usage.input_tokens": 100,
        "gen_ai.usage.output_tokens": 20,
        "gen_ai.tool.type": "FunctionTool",
    }
    normalized = normalize_attributes(attrs)
    assert normalized["gen_ai.conversation.id"] == "sess-123"
    assert "gen_ai.session.id" not in normalized
    assert normalized["gen_ai.response.time_to_first_chunk"] == pytest.approx(0.25)
    assert list(normalized["gen_ai.response.finish_reasons"]) == ["tool_call", "length"]
    assert normalized["gen_ai.tool.type"] == "function"


def test_init_defaults_disabled_and_native_otel_env(monkeypatch) -> None:
    # enabled=False skips initialization completely
    assert bkm_llm_sdk.init(enabled=False) == []
    assert sdk_mod._TRACER_PROVIDER is None

    # HTTP path helper (traces & metrics)
    for suffix in ("/v1/traces", "/v1/metrics"):
        assert (
            _append_http_signal_path("http://127.0.0.1:4318?token=x", suffix)
            == f"http://127.0.0.1:4318{suffix}?token=x"
        )
        assert _append_http_signal_path("http://127.0.0.1:4318/v1/traces/", suffix) == f"http://127.0.0.1:4318{suffix}"

    # Header resolution only uses caller headers & api_key (does NOT read OTEL_EXPORTER_OTLP_HEADERS)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-bk-token=env-tok,x-keep=yes")
    assert _resolve_headers(api_key="explicit-tok", headers=None) == {"x-bk-token": "explicit-tok"}
    assert _resolve_headers(api_key=None, headers=None) is None
    assert _resolve_headers(api_key="tok", headers={"X-Custom": "1"}) == {"X-Custom": "1", "x-bk-token": "tok"}
    assert _resolve_headers(api_key="tok", headers={"X-BK-TOKEN": "override"}) == {"X-BK-TOKEN": "override"}

    # init() does NOT mutate os.environ and shutdown() leaves os.environ completely clean
    mem = InMemorySpanExporter()
    base_env = {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}
    with patch.dict(os.environ, base_env, clear=True):
        _init_patched(
            span_exporter=mem,
            service_name="native-app",
            api_key="tok-1",
            logs={"enabled": False},
            metrics={"enabled": False},
        )
        try:
            assert dict(os.environ) == base_env
            with trace.get_tracer("t").start_as_current_span("s") as sp:
                sp.set_attribute("gen_ai.session.id", "s-1")
                sp.set_attribute("gen_ai.input.messages", "x" * 70_000)
            assert bkm_llm_sdk.force_flush() is True
        finally:
            bkm_llm_sdk.shutdown()
        assert dict(os.environ) == base_env

    finished = mem.get_finished_spans()
    assert len(finished) == 1
    assert finished[0].resource.attributes["service.name"] == "native-app"
    assert finished[0].attributes["gen_ai.conversation.id"] == "s-1"
    # max_content_length=None -> SDK does not truncate at 65,536
    assert len(finished[0].attributes["gen_ai.input.messages"]) == 70_000


def test_otel_resource_attributes_service_name_preserved() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {"OTEL_RESOURCE_ATTRIBUTES": "service.name=from-res-attrs,env=prod"}, clear=True):
        _init_patched(span_exporter=mem, logs={"enabled": False}, metrics={"enabled": False})
        try:
            with trace.get_tracer("t").start_as_current_span("s"):
                pass
        finally:
            bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    assert sp.resource.attributes["service.name"] == "from-res-attrs"
    assert sp.resource.attributes["env"] == "prod"


def test_coexistence_with_host_tracer_provider_shutdown() -> None:
    # Case 1: Host provider without explicit endpoint/api_key/headers -> no duplicate exporter attached
    host_mem = InMemorySpanExporter()
    host_tp = TracerProvider()
    host_tp.add_span_processor(SimpleSpanProcessor(host_mem))
    trace.set_tracer_provider(host_tp)

    sdk_mem_unused = InMemorySpanExporter()
    _init_patched(
        span_exporter=sdk_mem_unused,
        service_name="ignored-host",
        compression="gzip",
        logs={"enabled": False},
        metrics={"enabled": False},
    )
    try:
        with bkm_llm_sdk.trace_context(user_id="host-u1"):
            with trace.get_tracer("coexist").start_as_current_span("span-no-dup"):
                pass
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    assert [s.name for s in sdk_mem_unused.get_finished_spans()] == []
    assert [s.name for s in host_mem.get_finished_spans()] == ["span-no-dup"]
    assert host_mem.get_finished_spans()[0].attributes["user.id"] == "host-u1"
    host_tp.shutdown()

    # Case 2: Host provider WITH explicit endpoint -> secondary exporter attached and cleaned up cleanly
    sdk_mod._SHUTDOWN_TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False
    trace._TRACER_PROVIDER = None
    host_mem2 = InMemorySpanExporter()
    host_tp2 = TracerProvider()
    host_tp2.add_span_processor(SimpleSpanProcessor(host_mem2))
    trace.set_tracer_provider(host_tp2)

    sdk_mem2 = InMemorySpanExporter()
    _init_patched(
        span_exporter=sdk_mem2,
        endpoint="http://127.0.0.1:4318",
        logs={"enabled": False},
        metrics={"enabled": False},
    )
    try:
        with trace.get_tracer("coexist").start_as_current_span("span-1"):
            pass
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    with trace.get_tracer("coexist").start_as_current_span("host-only"):
        pass
    host_tp2.shutdown()

    assert [s.name for s in sdk_mem2.get_finished_spans()] == ["span-1"]
    assert [s.name for s in host_mem2.get_finished_spans()] == ["span-1", "host-only"]


def test_reinit_after_shutdown_and_noop_provider_leak_zero_threads() -> None:
    mem = InMemorySpanExporter()
    _init_patched(span_exporter=mem, service_name="once", logs={"enabled": False}, metrics={"enabled": False})
    bkm_llm_sdk.shutdown()

    before = {t.ident for t in threading.enumerate()}
    assert bkm_llm_sdk.init(service_name="twice", logs={"enabled": False}, metrics={"enabled": False}) == []
    after = {t.ident for t in threading.enumerate()}
    assert after - before == set()


def test_traces_logs_metrics_grouped_config_and_batch_size() -> None:
    """Grouped traces/logs/metrics config sets up all three signals and forwards max_export_batch_size."""
    with patch.dict(os.environ, {"OTEL_METRICS_EXPORTER": "none"}, clear=True):
        with patch.object(sdk_mod, "_activate_instrumentors", return_value=[]):
            bkm_llm_sdk.init(
                service_name="prod-app",
                endpoint="http://127.0.0.1:4318/v1/traces",
                api_key="tok-m",
                headers={"X-Route": "staging"},
                traces={"enabled": True, "exporter": {"max_export_batch_size": 256}},
                logs={"enabled": True},
                metrics={"enabled": True},
            )
        try:
            # BatchSpanProcessor received max_export_batch_size=256
            bsp = sdk_mod._ATTACHED_PROCESSORS[-1]
            assert bsp._batch_processor._max_export_batch_size == 256  # type: ignore[attr-defined]

            # Metrics initialized even when OTEL_METRICS_EXPORTER=none
            mp = metrics.get_meter_provider()
            assert isinstance(mp, MeterProvider)
            reader = mp._metric_readers[0]  # type: ignore[attr-defined]
            assert isinstance(reader, PeriodicExportingMetricReader)
            m_exp = reader._exporter
            assert m_exp._endpoint == "http://127.0.0.1:4318/v1/metrics"  # type: ignore[attr-defined]
            assert m_exp._client._headers.get("x-bk-token") == "tok-m"  # type: ignore[attr-defined]
            assert m_exp._client._headers.get("x-route") == "staging"  # type: ignore[attr-defined]

            # Logs initialized and pointing to /v1/logs
            lp = _logs.get_logger_provider()
            assert isinstance(lp, LoggerProvider)
            l_proc = lp._multi_log_record_processor._log_record_processors[0]  # type: ignore[attr-defined]
            l_exp = l_proc._batch_processor._exporter  # type: ignore[attr-defined]
            assert l_exp._endpoint == "http://127.0.0.1:4318/v1/logs"  # type: ignore[attr-defined]
            assert l_exp._client._headers.get("x-bk-token") == "tok-m"  # type: ignore[attr-defined]
        finally:
            bkm_llm_sdk.shutdown()


def test_metrics_exporter_cleanup_on_reader_error() -> None:
    closed: list[str] = []

    class FakeExporter:
        def __init__(self, label: str) -> None:
            self.label = label

        def shutdown(self) -> None:
            closed.append(self.label)

    with ExitStack() as stack:
        stack.enter_context(patch.object(sdk_mod, "_activate_instrumentors", return_value=[]))
        stack.enter_context(patch.object(sdk_mod, "_build_otlp_exporter", return_value=InMemorySpanExporter()))
        stack.enter_context(patch.object(sdk_mod, "BatchSpanProcessor", SimpleSpanProcessor))
        stack.enter_context(patch.object(sdk_mod, "_build_otlp_metric_exporter", return_value=FakeExporter("metric")))
        stack.enter_context(
            patch.object(sdk_mod, "PeriodicExportingMetricReader", side_effect=RuntimeError("reader boom"))
        )
        bkm_llm_sdk.init(service_name="cleanup-test", logs={"enabled": False}, metrics={"enabled": True})
        bkm_llm_sdk.shutdown()

    assert closed == ["metric"]


def test_trace_context_sync_async_nesting_and_custom_attributes() -> None:
    mem = InMemorySpanExporter()
    _init_patched(span_exporter=mem, service_name="ctx-test", logs={"enabled": False}, metrics={"enabled": False})
    try:
        tracer = trace.get_tracer("test.ctx")
        uid = uuid.UUID("abcdefab-1234-5678-1234-567812345678")

        with bkm_llm_sdk.trace_context(
            session_id="conv-1",
            user_id="user-1",
            attributes={"tenant.id": "bk", "score": 1.25, "nan_val": float("nan"), "meta": {"tier": "vip"}},
        ):
            assert baggage.get_baggage("gen_ai.session.id") == "conv-1"
            with tracer.start_as_current_span("sync-outer"):
                pass
            with bkm_llm_sdk.trace_context(user_id="user-2", attributes={"tenant.id": "bk-inner"}):
                with tracer.start_as_current_span("sync-inner"):
                    pass
            with tracer.start_as_current_span("sync-restored"):
                pass

        async def _run_async() -> None:
            async with bkm_llm_sdk.trace_context(session_id=42, user_id=uid, as_baggage=False):
                assert baggage.get_baggage("gen_ai.conversation.id") is None
                with tracer.start_as_current_span("async-isolated"):
                    pass

        asyncio.run(_run_async())
    finally:
        bkm_llm_sdk.shutdown()

    by_name = {s.name: (s.attributes or {}) for s in mem.get_finished_spans()}
    assert by_name["sync-outer"]["gen_ai.conversation.id"] == "conv-1"
    assert by_name["sync-outer"]["user.id"] == "user-1"
    assert by_name["sync-outer"]["tenant.id"] == "bk"
    assert by_name["sync-outer"]["nan_val"] == "nan" or math.isnan(by_name["sync-outer"]["nan_val"])
    assert by_name["sync-outer"]["meta"] == '{"tier":"vip"}'

    assert by_name["sync-inner"]["user.id"] == "user-2"
    assert by_name["sync-inner"]["tenant.id"] == "bk-inner"
    assert by_name["sync-restored"]["user.id"] == "user-1"
    assert by_name["sync-restored"]["tenant.id"] == "bk"

    assert by_name["async-isolated"]["gen_ai.conversation.id"] == "42"
    assert by_name["async-isolated"]["user.id"] == str(uid)


def test_capture_content_runtime_config_ignores_process_env(monkeypatch) -> None:
    """Decorators use traces.exporter.capture_content resolved at init(), never process env vars."""
    from bkm_llm_sdk.decorators._state import _should_capture_content

    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT")
    mem = InMemorySpanExporter()
    _init_patched(
        span_exporter=mem,
        traces={"enabled": True, "exporter": {"capture_content": True}},
        logs={"enabled": False},
        metrics={"enabled": False},
    )
    try:
        assert _should_capture_content() is True
    finally:
        bkm_llm_sdk.shutdown()

    sdk_mod._SHUTDOWN_TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False
    trace._TRACER_PROVIDER = None
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY")
    _init_patched(
        span_exporter=mem,
        traces={"enabled": True, "exporter": {"capture_content": False}},
        logs={"enabled": False},
        metrics={"enabled": False},
    )
    try:
        assert _should_capture_content() is False
    finally:
        bkm_llm_sdk.shutdown()


def test_activate_instrumentors_skips_google_adk_and_missing_dep() -> None:
    """Skips google-adk when native telemetry is present and ignores BaseInstrumentor dependency conflicts."""
    from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

    class GoodInst:
        is_instrumented_by_opentelemetry = False

        def instrument(self) -> None:
            self.is_instrumented_by_opentelemetry = True

    class MissingDepInst(BaseInstrumentor):
        def instrumentation_dependencies(self):
            return ("nonexistent-pkg-for-bkm-test >= 99.0.0",)

        def _instrument(self, **kwargs):
            pass

        def _uninstrument(self, **kwargs):
            pass

    eps = [
        SimpleNamespace(name="google-adk", load=lambda: GoodInst),
        SimpleNamespace(name="litellm", load=lambda: MissingDepInst),
        SimpleNamespace(name="requests", load=lambda: GoodInst),
        SimpleNamespace(name="langchain", load=lambda: GoodInst),
        SimpleNamespace(name="crewai", load=lambda: GoodInst),
    ]
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"OTEL_PYTHON_DISABLED_INSTRUMENTATIONS": "crewai"}, clear=False))
        stack.enter_context(patch.object(sdk_mod, "entry_points", return_value=eps))
        stack.enter_context(patch.object(sdk_mod, "_has_native_google_adk_otel", return_value=True))
        assert sdk_mod._activate_instrumentors() == ["langchain"]


def test_max_content_length_preserves_valid_json_or_omits() -> None:
    """max_content_length truncates message content while keeping valid JSON, or omits if shell won't fit."""
    import json

    big_msg = json.dumps(
        [{"role": "user", "parts": [{"type": "text", "content": "x" * 500}]}],
        separators=(",", ":"),
    )
    norm = normalize_attributes({"gen_ai.input.messages": big_msg}, max_content_length=128)
    val = norm["gen_ai.input.messages"]
    assert len(val) <= 128
    parsed = json.loads(val)
    assert parsed[0]["role"] == "user"
    assert len(parsed[0]["parts"][0]["content"]) > 0

    # Too small even for minimal JSON shell -> omit attribute cleanly
    tiny = normalize_attributes({"gen_ai.input.messages": big_msg}, max_content_length=20)
    assert "gen_ai.input.messages" not in tiny

    # Tool arguments JSON also stays valid JSON after truncation (or omitted if too small)
    tool_args = json.dumps({"city": "北京", "note": "x" * 200}, ensure_ascii=False, separators=(",", ":"))
    norm_tool = normalize_attributes({"gen_ai.tool.call.arguments": tool_args}, max_content_length=50)
    assert len(norm_tool["gen_ai.tool.call.arguments"]) <= 50
    assert json.loads(norm_tool["gen_ai.tool.call.arguments"])["city"] == "北京"
    tiny_tool = normalize_attributes({"gen_ai.tool.call.arguments": tool_args}, max_content_length=10)
    assert "gen_ai.tool.call.arguments" not in tiny_tool

    # Nested dict tool_call.arguments inside gen_ai.output.messages stays valid JSON instead of dropping
    nested_msg = json.dumps(
        [{"role": "assistant", "parts": [{"type": "tool_call", "arguments": {"city": "北京", "note": "z" * 300}}]}],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    norm_nested = normalize_attributes(
        {"gen_ai.output.messages": nested_msg, "gcp.vertex.agent.llm_request": "q" * 500},
        max_content_length=128,
    )
    assert len(norm_nested["gen_ai.output.messages"]) <= 128
    assert json.loads(norm_nested["gen_ai.output.messages"])[0]["parts"][0]["arguments"]["city"] == "北京"
    assert len(norm_nested["gcp.vertex.agent.llm_request"]) == 128


@pytest.mark.parametrize(
    ("compression", "env", "expected"),
    [
        (None, {}, ("gzip", "gzip", "gzip")),
        ("invalid", {}, ("gzip", "gzip", "gzip")),
        ("none", {}, ("none", "none", "none")),
        (None, {"OTEL_EXPORTER_OTLP_COMPRESSION": "none"}, ("none", "none", "none")),
        (None, {"OTEL_EXPORTER_OTLP_LOGS_COMPRESSION": "none"}, ("gzip", "none", "gzip")),
        ("gzip", {"OTEL_EXPORTER_OTLP_TRACES_COMPRESSION": "none"}, ("gzip", "gzip", "gzip")),
    ],
)
def test_otlp_compression(compression, env, expected) -> None:
    with patch.dict(os.environ, env, clear=True):
        _init_patched(compression=compression)
        span = sdk_mod._ATTACHED_PROCESSORS[-1]._batch_processor._exporter._inner
        log = sdk_mod._LOGGER_PROVIDER._multi_log_record_processor._log_record_processors[0]._batch_processor._exporter
        metric = sdk_mod._METER_PROVIDER._metric_readers[0]._exporter
        assert tuple(exp._compression.value for exp in (span, log, metric)) == expected
        assert {key: value for key, value in os.environ.items() if key.startswith("OTEL_")} == env


def test_all_disabled_and_config_validation(caplog) -> None:
    # All 3 signals disabled -> no-op, zero patches
    assert bkm_llm_sdk.init(traces={"enabled": False}, logs={"enabled": False}, metrics={"enabled": False}) == []
    assert sdk_mod._INITIALIZED is False
    assert sdk_mod._GENAI_PATCHES == []

    # Unknown keys & non-bool warn clearly
    mem = InMemorySpanExporter()
    with caplog.at_level("WARNING", logger="bkm_llm_sdk.sdk"):
        _init_patched(
            span_exporter=mem,
            traces={"enabled": True, "capture_content": False, "exporter": {"max_batch_size": 10}},
            logs={"enabled": False},
            metrics={"enabled": False},
        )
        bkm_llm_sdk.shutdown()
    assert "Unknown key(s) in traces config" in caplog.text
    assert "Unknown key(s) in traces.exporter config" in caplog.text


def test_extract_langchain_cache_tokens() -> None:
    run1 = SimpleNamespace(outputs={"llm_output": {"token_usage": {"prompt_tokens_details": {"cached_tokens": 40}}}})
    assert sdk_mod._extract_langchain_cache_tokens(run1) == (40, None)
    msg = SimpleNamespace(usage_metadata={"input_token_details": {"cache_read": 35}})
    run2 = SimpleNamespace(outputs={"generations": [[{"message": msg}]]})
    assert sdk_mod._extract_langchain_cache_tokens(run2) == (35, None)


def test_capture_content_false_strips_adk_legacy_without_mutating_env() -> None:
    """capture_content=False strips GenAI and Google ADK legacy content attributes without touching os.environ."""
    with patch.dict(os.environ, {}, clear=True):
        norm = normalize_attributes(
            {
                "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"secret"}]}]',
                "gcp.vertex.agent.llm_request": '{"secret": 1}',
                "gcp.vertex.agent.llm_response": '{"secret": 2}',
                "gcp.vertex.agent.tool_response": '{"secret": 3}',
                "gen_ai.usage.input_tokens": 100,
            },
            capture_content=False,
        )
        assert "gen_ai.input.messages" not in norm
        assert "gcp.vertex.agent.llm_request" not in norm
        assert "gcp.vertex.agent.llm_response" not in norm
        assert "gcp.vertex.agent.tool_response" not in norm
        assert norm["gen_ai.usage.input_tokens"] == 100
        assert dict(os.environ) == {}


def test_normalizer_fail_open_on_broken_span() -> None:
    inner = InMemorySpanExporter()
    wrapped = BkGenAiSpanExporter(inner)
    broken = SimpleNamespace(attributes=None, name="broken")
    assert wrapped.export([broken]) is not None  # type: ignore[list-item]
