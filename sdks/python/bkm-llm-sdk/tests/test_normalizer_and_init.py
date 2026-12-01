"""Tests for BkGenAiSpanExporter normalization and sdk.init()."""

from __future__ import annotations

import json
import os
import threading
from unittest.mock import patch

from opentelemetry import baggage, context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk.normalizer import normalize_attributes


def test_normalize_attributes_maps_loongsuite_to_bk_standard() -> None:
    raw = {
        "gen_ai.operation.name": "chat",
        "gen_ai.span.kind": "LLM",
        "gen_ai.system": "openai",
        "gen_ai.session.id": "sess-1",
        "gen_ai.user.id": "alice",
        "gen_ai.response.time_to_first_token": 250_000_000,
        "gen_ai.usage.cache_creation.input_tokens": 120,
        "gen_ai.response.finish_reasons": ["tool_calls", "stop"],
        "gen_ai.input.messages": json.dumps(
            [{"role": "user", "parts": [{"type": "base64_blob", "mime_type": "image/png", "modality": "image", "content": "abc"}]}]
        ),
        "gen_ai.output.messages": json.dumps(
            [{"role": "assistant", "parts": [{"type": "tool_call", "id": "c1", "name": "add", "arguments": {"a": 1}}], "finish_reason": "tool_calls"}]
        ),
    }

    out = normalize_attributes(raw)

    assert "gen_ai.span.kind" not in out
    assert "gen_ai.response.time_to_first_token" not in out
    assert out["gen_ai.response.time_to_first_chunk"] == 0.25
    assert "gen_ai.usage.cache_creation.input_tokens" not in out
    assert out["gen_ai.usage.cache_write.input_tokens"] == 120
    assert out["gen_ai.conversation.id"] == "sess-1"
    assert out["user.id"] == "alice"
    assert out["gen_ai.provider.name"] == "openai"
    assert out["gen_ai.response.finish_reasons"] == ["tool_call", "stop"]

    in_msgs = json.loads(out["gen_ai.input.messages"])
    assert in_msgs[0]["parts"][0]["type"] == "blob"

    out_msgs = json.loads(out["gen_ai.output.messages"])
    assert out_msgs[0]["finish_reason"] == "tool_call"


def test_google_adk_function_tool_type_normalized_to_enum() -> None:
    from bkm_llm_sdk.normalizer import BkGenAiSpanExporter, _NormalizedSpanProxy

    adk_attrs = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "get_weather",
        "gen_ai.tool.type": "FunctionTool",
        "gen_ai.tool.call.id": "adk-call-1",
    }
    out = normalize_attributes(adk_attrs)
    assert out["gen_ai.tool.type"] == "function"
    assert out["gen_ai.tool.call.id"] == "adk-call-1"
    assert adk_attrs["gen_ai.tool.type"] == "FunctionTool"

    for value in ("function", "extension", "datastore", "MyCustomTool"):
        assert normalize_attributes({"gen_ai.tool.type": value})["gen_ai.tool.type"] == value

    for adk_class in (
        "AgentTool",
        "LongRunningFunctionTool",
        "GoogleSearchTool",
        "McpTool",
        "MCPTool",
        "VertexAiSearchTool",
        "TransferToAgentTool",
        "_TaskAgentTool",
    ):
        assert normalize_attributes({"gen_ai.tool.type": adk_class})["gen_ai.tool.type"] == "function"

    provider = TracerProvider()
    mem = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(mem))
    with provider.get_tracer(__name__).start_as_current_span("execute_tool get_weather") as span:
        span.set_attributes(adk_attrs)
    provider.shutdown()

    captured: list[object] = []

    class CapturingExporter(InMemorySpanExporter):
        def export(self, spans_seq):  # type: ignore[override]
            captured.extend(spans_seq)
            return super().export(spans_seq)

    BkGenAiSpanExporter(CapturingExporter()).export(mem.get_finished_spans())
    assert len(captured) == 1
    assert isinstance(captured[0], _NormalizedSpanProxy)
    assert captured[0].attributes["gen_ai.tool.type"] == "function"


def test_init_with_in_memory_exporter_and_default_env() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {}, clear=True):
        activated = bkm_llm_sdk.init(
            app_name="test-agent",
            exporter=mem,
            instrumentors=[],
        )
        assert activated == []
        assert os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] == "gen_ai_latest_experimental"
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "SPAN_ONLY"
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT"] == "false"
        assert os.environ["OTEL_LOGS_EXPORTER"] == "none"

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("chat gpt-4o") as span:
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.span.kind", "LLM")
            span.set_attribute("gen_ai.response.time_to_first_token", 500_000_000)

        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    attrs = dict(spans[0].attributes or {})
    assert "gen_ai.span.kind" not in attrs
    assert attrs["gen_ai.response.time_to_first_chunk"] == 0.5


def test_init_zhiyan_style_args_and_env_fallbacks() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(
        os.environ,
        {
            "BKMONITOR_LLM_APP_NAME": "env-app",
            "BKMONITOR_LLM_TRACE_CONTENT": "false",
        },
        clear=True,
    ):
        bkm_llm_sdk.init(
            app_name="explicit-app",
            api_endpoint="http://127.0.0.1:4318",
            api_key="test-token",
            disable_batch=True,
            exporter=mem,
            instrumentors=[],
        )
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "NO_CONTENT"
        # Duplicate init() is a safe no-op
        assert bkm_llm_sdk.init(app_name="ignored", exporter=mem, instrumentors=[]) == []
        bkm_llm_sdk.shutdown()


def test_init_disabled_via_env() -> None:
    with patch.dict(os.environ, {"BKMONITOR_LLM_TRACING_ENABLED": "false"}, clear=True):
        assert bkm_llm_sdk.init(app_name="disabled-app", instrumentors=[]) == []


def test_gzip_compression_and_batch_size_defaults() -> None:
    from bkm_llm_sdk.sdk import _build_otlp_exporter

    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {}, clear=True):
        bkm_llm_sdk.init(app_name="batch-default-test", exporter=mem, instrumentors=[])
        assert os.environ["OTEL_EXPORTER_OTLP_COMPRESSION"] == "gzip"
        assert "OTEL_BSP_MAX_EXPORT_BATCH_SIZE" not in os.environ
        provider = trace.get_tracer_provider()
        bsp = next(
            p
            for p in provider._active_span_processor._span_processors
            if hasattr(p, "_batch_processor") or hasattr(p, "_max_export_batch_size")
        )
        batch_size = (
            bsp._batch_processor._max_export_batch_size
            if hasattr(bsp, "_batch_processor")
            else bsp._max_export_batch_size
        )
        assert batch_size == 64

        exp_default = _build_otlp_exporter(endpoint="http://127.0.0.1:4318", api_key="tok", protocol="http/protobuf")
        assert exp_default._compression.value == "gzip"

        exp_none = _build_otlp_exporter(
            endpoint="http://127.0.0.1:4318",
            api_key="tok",
            protocol="http/protobuf",
            compression="none",
        )
        assert exp_none._compression.value == "none"
        bkm_llm_sdk.shutdown()

    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False
    with patch.dict(os.environ, {"OTEL_BSP_MAX_EXPORT_BATCH_SIZE": "32"}, clear=True):
        bkm_llm_sdk.init(
            app_name="batch-custom-test",
            exporter=mem,
            instrumentors=[],
        )
        provider = trace.get_tracer_provider()
        bsp = next(
            p
            for p in provider._active_span_processor._span_processors
            if hasattr(p, "_batch_processor") or hasattr(p, "_max_export_batch_size")
        )
        batch_size = (
            bsp._batch_processor._max_export_batch_size
            if hasattr(bsp, "_batch_processor")
            else bsp._max_export_batch_size
        )
        assert batch_size == 32
        bkm_llm_sdk.shutdown()


def test_span_limits_baggage_allowlist_and_exporter_fast_path() -> None:
    from opentelemetry import baggage, context

    from bkm_llm_sdk.normalizer import BkGenAiSpanExporter, _NormalizedSpanProxy
    from bkm_llm_sdk.sdk import _append_http_traces_path

    assert _append_http_traces_path("http://127.0.0.1:4318?token=x") == "http://127.0.0.1:4318/v1/traces?token=x"
    assert _append_http_traces_path("http://127.0.0.1:4318/v1/traces?token=x") == "http://127.0.0.1:4318/v1/traces?token=x"

    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {}, clear=True):
        bkm_llm_sdk.init(
            app_name="limits-test",
            disable_batch=True,
            max_span_attribute_length=32,
            exporter=mem,
            instrumentors=[],
        )
        ctx = baggage.set_baggage("gen_ai.conversation.id", "allowed-conv")
        ctx = baggage.set_baggage("sensitive.secret", "should-not-propagate", context=ctx)
        tok = context.attach(ctx)
        try:
            tracer = trace.get_tracer(__name__)
            with tracer.start_as_current_span("http GET /health") as s:
                s.set_attribute("http.url", "x" * 100)
        finally:
            context.detach(tok)
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    assert not isinstance(spans[0], _NormalizedSpanProxy)
    attrs = dict(spans[0].attributes or {})
    assert len(attrs["http.url"]) == 32
    assert attrs["gen_ai.conversation.id"] == "allowed-conv"
    assert "sensitive.secret" not in attrs

    # Verify _NormalizedSpanProxy.to_json() reflects normalized attributes
    captured: list[object] = []

    class CapturingExporter(InMemorySpanExporter):
        def export(self, spans_seq):  # type: ignore[override]
            captured.extend(spans_seq)
            return super().export(spans_seq)

    exp = BkGenAiSpanExporter(CapturingExporter())
    # Re-use spans[0] vs a span with gen_ai.span.kind
    exp.export(spans)
    assert len(captured) == 1
    assert captured[0] is spans[0]


def test_activate_instrumentors_skips_google_adk_when_native_otel_present() -> None:
    from bkm_llm_sdk import sdk as sdk_mod

    instrument_calls: list[str] = []

    class FakeInstrumentor:
        is_instrumented_by_opentelemetry = False

        def instrument(self) -> None:
            instrument_calls.append("google-adk")
            self.is_instrumented_by_opentelemetry = True

    class FakeEntryPoint:
        name = "google-adk"

        def load(self):
            return FakeInstrumentor

    with (
        patch.object(sdk_mod, "entry_points", return_value=[FakeEntryPoint()]),
        patch.object(sdk_mod, "_has_native_google_adk_otel", return_value=True),
    ):
        assert sdk_mod._activate_instrumentors() == []
        assert instrument_calls == []
        assert sdk_mod._activate_instrumentors(instrumentors=["google-adk"]) == ["google-adk"]
        assert instrument_calls == ["google-adk"]


def test_init_coexists_with_existing_host_tracer_provider() -> None:
    host_exporter = InMemorySpanExporter()
    host_provider = TracerProvider()
    host_provider.add_span_processor(SimpleSpanProcessor(host_exporter))
    trace.set_tracer_provider(host_provider)

    bk_exporter = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="agent", exporter=bk_exporter, disable_batch=True)

    tracer = trace.get_tracer("coexist-test")
    tok = context.attach(baggage.set_baggage("gen_ai.conversation.id", "conv-host-1"))
    try:
        with tracer.start_as_current_span("op"):
            pass
    finally:
        context.detach(tok)

    assert [s.name for s in host_exporter.get_finished_spans()] == ["op"]
    bk_spans = bk_exporter.get_finished_spans()
    assert [s.name for s in bk_spans] == ["op"]
    assert (bk_spans[0].attributes or {}).get("gen_ai.conversation.id") == "conv-host-1"

    # Shutting down bkm_llm_sdk must NOT shut down the host provider.
    bkm_llm_sdk.shutdown()

    with tracer.start_as_current_span("after-sdk-shutdown"):
        pass

    assert [s.name for s in host_exporter.get_finished_spans()] == ["op", "after-sdk-shutdown"]
    assert [s.name for s in bk_exporter.get_finished_spans()] == ["op"]
    host_provider.shutdown()


def test_force_flush_exports_without_killing_provider() -> None:
    exp = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="job", exporter=exp, disable_batch=False)

    tracer = trace.get_tracer("flush-test")
    with tracer.start_as_current_span("span-1"):
        pass
    assert bkm_llm_sdk.force_flush() is True
    assert [s.name for s in exp.get_finished_spans()] == ["span-1"]

    with tracer.start_as_current_span("span-2"):
        pass
    assert bkm_llm_sdk.force_flush() is True
    assert [s.name for s in exp.get_finished_spans()] == ["span-1", "span-2"]


def test_reinit_after_shutdown_warns_and_does_not_leak_threads(caplog) -> None:
    exp1 = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="job1", exporter=exp1, disable_batch=True)
    bkm_llm_sdk.shutdown()

    threads_before = {t.ident for t in threading.enumerate()}
    exp2 = InMemorySpanExporter()
    with caplog.at_level("WARNING", logger="bkm_llm_sdk.sdk"):
        activated = bkm_llm_sdk.init(app_name="job2", exporter=exp2, disable_batch=False)

    new_bsp_threads = [
        t.name
        for t in threading.enumerate()
        if t.ident not in threads_before and "BatchSpan" in t.name
    ]
    assert activated == []
    assert new_bsp_threads == []
    assert any("force_flush" in rec.message for rec in caplog.records)


def test_noop_tracer_provider_warns_and_does_not_leak_threads(caplog) -> None:
    trace.set_tracer_provider(trace.NoOpTracerProvider())
    threads_before = {t.ident for t in threading.enumerate()}
    exp = InMemorySpanExporter()
    with caplog.at_level("WARNING", logger="bkm_llm_sdk.sdk"):
        activated = bkm_llm_sdk.init(app_name="noop", exporter=exp, disable_batch=False)

    new_bsp_threads = [
        t.name
        for t in threading.enumerate()
        if t.ident not in threads_before and "BatchSpan" in t.name
    ]
    assert activated == []
    assert new_bsp_threads == []
    assert any("NoOpTracerProvider" in rec.message for rec in caplog.records)


def test_coexistence_shutdown_detaches_cleanly_and_reinit_reuses_slot(caplog) -> None:
    host_exporter = InMemorySpanExporter()
    host_provider = TracerProvider()
    host_provider.add_span_processor(SimpleSpanProcessor(host_exporter))
    trace.set_tracer_provider(host_provider)

    bk_exp1 = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="agent-1", exporter=bk_exp1, disable_batch=True)
    tracer = trace.get_tracer("coexist-reinit")

    tok1 = context.attach(baggage.set_baggage("gen_ai.conversation.id", "conv-1"))
    try:
        with tracer.start_as_current_span("span-1"):
            pass
    finally:
        context.detach(tok1)

    assert [s.name for s in bk_exp1.get_finished_spans()] == ["span-1"]
    bkm_llm_sdk.shutdown()

    # While SDK is shut down, host spans must not get baggage injected or dead-processor warnings.
    with caplog.at_level("INFO"):
        tok2 = context.attach(baggage.set_baggage("gen_ai.conversation.id", "conv-2"))
        try:
            with tracer.start_as_current_span("span-2"):
                pass
        finally:
            context.detach(tok2)

    host_span_2 = host_exporter.get_finished_spans()[1]
    assert host_span_2.name == "span-2"
    assert "gen_ai.conversation.id" not in (host_span_2.attributes or {})
    assert not any("already shutdown" in rec.message.lower() for rec in caplog.records)
    assert [s.name for s in bk_exp1.get_finished_spans()] == ["span-1"]

    # Re-init in coexistence mode attaches cleanly to the same slot without duplication.
    bk_exp2 = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="agent-2", exporter=bk_exp2, disable_batch=True)
    tok3 = context.attach(baggage.set_baggage("gen_ai.conversation.id", "conv-3"))
    try:
        with tracer.start_as_current_span("span-3"):
            pass
    finally:
        context.detach(tok3)

    bk_spans_2 = bk_exp2.get_finished_spans()
    assert [s.name for s in bk_spans_2] == ["span-3"]
    assert (bk_spans_2[0].attributes or {}).get("gen_ai.conversation.id") == "conv-3"
    assert [s.name for s in bk_exp1.get_finished_spans()] == ["span-1"]
    bkm_llm_sdk.shutdown()
    host_provider.shutdown()


def test_force_flush_in_coexistence_mode() -> None:
    host_exporter = InMemorySpanExporter()
    host_provider = TracerProvider()
    host_provider.add_span_processor(SimpleSpanProcessor(host_exporter))
    trace.set_tracer_provider(host_provider)

    bk_exp = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="coexist-flush", exporter=bk_exp, disable_batch=False)

    tracer = trace.get_tracer("coexist-flush")
    with tracer.start_as_current_span("coexist-span"):
        pass

    assert bkm_llm_sdk.force_flush() is True
    assert [s.name for s in bk_exp.get_finished_spans()] == ["coexist-span"]
    bkm_llm_sdk.shutdown()
    host_provider.shutdown()


def test_endpoint_and_protocol_resolution_edge_cases(monkeypatch) -> None:
    from bkm_llm_sdk import sdk as sdk_mod

    env_keys = (
        "BKMONITOR_LLM_API_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
        "BKMONITOR_LLM_API_KEY",
        "BK_OTLP_TOKEN",
    )
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    assert sdk_mod._append_http_traces_path("http://127.0.0.1:4318/v1/traces/") == "http://127.0.0.1:4318/v1/traces"
    assert sdk_mod._infer_protocol_from_endpoint("http://collector:43170") == "http/protobuf"
    assert sdk_mod._infer_protocol_from_endpoint("http://collector:4318/foo:4317") == "http/protobuf"
    assert sdk_mod._infer_protocol_from_endpoint("http://collector:4317") == "grpc"
    assert sdk_mod._infer_protocol_from_endpoint("collector:4317") == "grpc"

    def reset_between_runs() -> None:
        bkm_llm_sdk.shutdown()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    real_builder = sdk_mod._build_otlp_exporter
    calls: list[dict[str, object]] = []

    def spy_builder(**kwargs):
        calls.append(dict(kwargs))
        return real_builder(**kwargs)

    with patch.object(sdk_mod, "_build_otlp_exporter", side_effect=spy_builder):
        # 1. Empty OTEL_EXPORTER_OTLP_TRACES_ENDPOINT must NOT disable /v1/traces append on general endpoint
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
        bkm_llm_sdk.init(app_name="ep-1", disable_batch=True, instrumentors=[])
        assert calls[-1]["is_traces_endpoint"] is False
        assert calls[-1]["endpoint"] == "http://collector:4318"
        sp1 = sdk_mod._DEFAULT_TRACER_PROVIDER._active_span_processor._span_processors[-1]  # type: ignore[attr-defined]
        assert sp1.span_exporter._inner._endpoint == "http://collector:4318/v1/traces"
        reset_between_runs()

        # 2. Whitespace BKMONITOR_LLM_API_ENDPOINT must NOT mark OTEL_EXPORTER_OTLP_TRACES_ENDPOINT as general
        monkeypatch.setenv("BKMONITOR_LLM_API_ENDPOINT", "   ")
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://collector:4318/custom/traces")
        bkm_llm_sdk.init(app_name="ep-2", disable_batch=True, instrumentors=[])
        assert calls[-1]["is_traces_endpoint"] is True
        assert calls[-1]["endpoint"] == "http://collector:4318/custom/traces"
        sp2 = sdk_mod._DEFAULT_TRACER_PROVIDER._active_span_processor._span_processors[-1]  # type: ignore[attr-defined]
        assert sp2.span_exporter._inner._endpoint == "http://collector:4318/custom/traces"
        reset_between_runs()

        # 3. OTEL_EXPORTER_OTLP_TRACES_PROTOCOL takes precedence over OTEL_EXPORTER_OTLP_PROTOCOL
        monkeypatch.delenv("BKMONITOR_LLM_API_ENDPOINT", raising=False)
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:43170")
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL", "grpc")
        bkm_llm_sdk.init(app_name="ep-3", disable_batch=True, instrumentors=[])
        assert calls[-1]["protocol"] == "grpc"
        reset_between_runs()


def test_resolve_headers_precedence_case_insensitivity_and_grpc_lowercase(monkeypatch) -> None:
    from bkm_llm_sdk import sdk as sdk_mod

    for k in (
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
        "BKMONITOR_LLM_HEADERS",
        "BKMONITOR_LLM_API_KEY",
        "BK_OTLP_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)

    # 1. Merges OTEL_EXPORTER_OTLP_HEADERS + OTEL_EXPORTER_OTLP_TRACES_HEADERS + api_key
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-tenant=t1,x-shared=base")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-shared=traces")
    resolved = sdk_mod._resolve_headers(api_key="bk-tok", headers=None, explicit_api_key=True)
    assert resolved == {
        "x-tenant": "t1",
        "x-shared": "traces",
        "x-bk-token": "bk-tok",
    }

    # 2. Case-insensitive x-bk-token collision avoidance: explicit headers win without duplicate
    monkeypatch.setenv("BKMONITOR_LLM_API_KEY", "env-tok")
    resolved_override = sdk_mod._resolve_headers(
        api_key="env-tok",
        headers={"X-BK-Token": "override-tok", "X-Custom": "1"},
        explicit_api_key=False,
    )
    assert resolved_override is not None
    assert [k.lower() for k in resolved_override].count("x-bk-token") == 1
    assert resolved_override["X-BK-Token"] == "override-tok"
    assert resolved_override["X-Custom"] == "1"

    # 3. Explicit init(api_key=...) overrides env x-bk-token
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-bk-token=old-tok,x-keep=yes")
    resolved_explicit = sdk_mod._resolve_headers(
        api_key="new-tok",
        headers=None,
        explicit_api_key=True,
    )
    assert resolved_explicit == {"x-keep": "yes", "x-bk-token": "new-tok"}

    # 4. Liberal env header parsing (spaces in Authorization Bearer token)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_HEADERS", raising=False)
    monkeypatch.setenv("BKMONITOR_LLM_HEADERS", "Authorization=Bearer secret-123")
    resolved_liberal = sdk_mod._resolve_headers(api_key=None, headers=None)
    assert resolved_liberal == {"authorization": "Bearer secret-123"}

    # 5. gRPC exporter lowercases all header keys
    monkeypatch.delenv("BKMONITOR_LLM_HEADERS", raising=False)
    grpc_exp = sdk_mod._build_otlp_exporter(
        endpoint="127.0.0.1:4317",
        api_key=None,
        protocol="grpc",
        headers={"X-Custom-Header": "val", "X-BK-Token": "tok"},
    )
    assert dict(grpc_exp._headers) == {"x-custom-header": "val", "x-bk-token": "tok"}  # type: ignore[attr-defined]


def test_google_adk_probe_and_instrumentor_activation_fail_open() -> None:
    import sys
    import types

    from bkm_llm_sdk import sdk as sdk_mod

    activated_calls: list[str] = []

    class FakeLangChainInst:
        is_instrumented_by_opentelemetry = False

        def instrument(self) -> None:
            activated_calls.append("langchain")
            self.is_instrumented_by_opentelemetry = True

    class FakeAdkEp:
        name = "google_adk"

        def load(self):
            raise AssertionError("google_adk should have been skipped when telemetry is in sys.modules")

    class FakeBrokenEp:
        def __init__(self, name: str, exc: Exception) -> None:
            self.name = name
            self._exc = exc

        def load(self):
            raise self._exc

    class FakeLcEp:
        name = "langchain"

        def load(self):
            return FakeLangChainInst

    # 1. sys.modules["google.adk.telemetry"] present with __spec__ = None -> detected as native, skips adk, activates langchain
    broken_telemetry_mod = types.ModuleType("google.adk.telemetry")
    broken_telemetry_mod.__spec__ = None
    with (
        patch.object(sdk_mod, "entry_points", return_value=[FakeAdkEp(), FakeBrokenEp("broken", RuntimeError("boom")), FakeLcEp()]),
        patch.dict(sys.modules, {"google.adk.telemetry": broken_telemetry_mod}),
    ):
        assert sdk_mod._has_native_google_adk_otel() is True
        res = sdk_mod._activate_instrumentors()
        assert res == ["langchain"]
        assert activated_calls == ["langchain"]

    # 2. Parent google.adk has __spec__ = None (or find_spec raises ImportError/RuntimeError) -> returns False safely
    class FakeAdkCallableInst:
        is_instrumented_by_opentelemetry = False

        def instrument(self) -> None:
            activated_calls.append("google_adk")
            self.is_instrumented_by_opentelemetry = True

    class FakeAdkCallableEp:
        name = "google_adk"

        def load(self):
            return FakeAdkCallableInst

    broken_pkg = types.ModuleType("google.adk")
    broken_pkg.__spec__ = None
    broken_pkg.__path__ = []  # type: ignore[attr-defined]
    google_pkg = types.ModuleType("google")
    google_pkg.__path__ = []  # type: ignore[attr-defined]
    activated_calls.clear()
    with (
        patch.object(sdk_mod, "entry_points", return_value=[FakeAdkCallableEp(), FakeLcEp()]),
        patch.dict(sys.modules, {"google": google_pkg, "google.adk": broken_pkg}),
    ):
        sys.modules.pop("google.adk.telemetry", None)
        assert sdk_mod._has_native_google_adk_otel() is False
        res2 = sdk_mod._activate_instrumentors()
        assert res2 == ["google_adk", "langchain"]
        assert activated_calls == ["google_adk", "langchain"]

    # 3. find_spec raising ImportError/RuntimeError -> False safely
    with patch("importlib.util.find_spec", side_effect=ImportError("broken dep")):
        assert sdk_mod._has_native_google_adk_otel() is False

    # 4. entry_points() raising unexpected RuntimeError or malformed ep object -> graceful empty/partial list
    with patch.object(sdk_mod, "entry_points", side_effect=RuntimeError("ep broken")):
        assert sdk_mod._activate_instrumentors() == []

    class MalformedEp:
        name = None

    activated_calls.clear()
    with patch.object(sdk_mod, "entry_points", return_value=[MalformedEp(), FakeLcEp()]):
        assert sdk_mod._activate_instrumentors() == ["langchain"]


def test_bsp_env_reconciliation_and_invalid_numeric_fallbacks(caplog, monkeypatch) -> None:
    import logging

    from bkm_llm_sdk import sdk as sdk_mod

    def _reset_and_get_bsp(**init_kwargs):
        mem = InMemorySpanExporter()
        bkm_llm_sdk.init(app_name="bsp-test", exporter=mem, instrumentors=[], **init_kwargs)
        bsp = sdk_mod._ATTACHED_PROCESSORS[-1]
        bp = bsp._batch_processor  # type: ignore[attr-defined]
        return bp._max_queue_size, bp._max_export_batch_size, bp._schedule_delay_millis, bp._export_timeout_millis

    def _cleanup() -> None:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 1. OTEL_BSP_MAX_QUEUE_SIZE=8192 respected; default batch stays 64
    for env_key in (
        "OTEL_BSP_MAX_QUEUE_SIZE",
        "OTEL_BSP_MAX_EXPORT_BATCH_SIZE",
        "OTEL_BSP_SCHEDULE_DELAY",
        "OTEL_BSP_EXPORT_TIMEOUT",
        "OTEL_EXPORTER_OTLP_TRACES_TIMEOUT",
        "OTEL_EXPORTER_OTLP_TIMEOUT",
    ):
        monkeypatch.delenv(env_key, raising=False)

    monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "8192")
    try:
        q, b, d, t = _reset_and_get_bsp()
        assert (q, b, d, t) == (8192, 64, 5000, 30000)
    finally:
        _cleanup()

    # 2. OTEL_BSP_MAX_QUEUE_SIZE=32 (< default batch 64) silently shrinks default batch to 32 with no warning
    monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "32")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="bkm_llm_sdk.sdk"):
        try:
            q, b, _, _ = _reset_and_get_bsp()
            assert (q, b) == (32, 32)
            assert not any("exceeds max_queue_size" in r.message for r in caplog.records)
        finally:
            _cleanup()

    # 3. OTEL_BSP_MAX_EXPORT_BATCH_SIZE=4096 (> default queue 2048) grows default queue to 4096
    monkeypatch.delenv("OTEL_BSP_MAX_QUEUE_SIZE", raising=False)
    monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "4096")
    try:
        q, b, _, _ = _reset_and_get_bsp()
        assert (q, b) == (4096, 4096)
    finally:
        _cleanup()

    # 4. Contradictory env queue=32 and batch=128 clamps batch=32 with warning
    monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "32")
    monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "128")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="bkm_llm_sdk.sdk"):
        try:
            q, b, _, _ = _reset_and_get_bsp()
            assert (q, b) == (32, 32)
            assert any("exceeds max_queue_size" in r.message for r in caplog.records)
        finally:
            _cleanup()

    # 5. Invalid OTEL env values fall back safely
    monkeypatch.delenv("OTEL_BSP_MAX_QUEUE_SIZE", raising=False)
    monkeypatch.delenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", raising=False)
    monkeypatch.setenv("OTEL_BSP_EXPORT_TIMEOUT", "-50")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "abc")
    for bad_delay in ("0", "-10", "nan", "inf"):
        monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", bad_delay)
        try:
            q, b, d, t = _reset_and_get_bsp()
            assert (q, b, d, t) == (2048, 64, 5000, 30000)
        finally:
            _cleanup()

    # Valid env timeouts & exporter timeout resolution (OTEL_EXPORTER_OTLP_TRACES_TIMEOUT > OTEL_EXPORTER_OTLP_TIMEOUT > 10.0)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "-5")
    exp_fallback = sdk_mod._build_otlp_exporter(endpoint="http://127.0.0.1:4318", api_key=None, protocol="http/protobuf")
    assert exp_fallback._client._timeout == 10.0  # type: ignore[attr-defined]

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "15")
    exp_general = sdk_mod._build_otlp_exporter(endpoint="http://127.0.0.1:4318", api_key=None, protocol="http/protobuf")
    assert exp_general._client._timeout == 15.0  # type: ignore[attr-defined]

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT", "22.5")
    exp_traces = sdk_mod._build_otlp_exporter(endpoint="http://127.0.0.1:4318", api_key=None, protocol="http/protobuf")
    assert exp_traces._client._timeout == 22.5  # type: ignore[attr-defined]

    exp_explicit = sdk_mod._build_otlp_exporter(
        endpoint="http://127.0.0.1:4318",
        api_key=None,
        protocol="http/protobuf",
        timeout=4.5,
    )
    assert exp_explicit._client._timeout == 4.5  # type: ignore[attr-defined]


def test_normalizer_anthropic_reasons_to_json_and_broken_span_fail_open() -> None:
    from types import SimpleNamespace

    from opentelemetry.sdk.trace.export import SpanExportResult

    from bkm_llm_sdk.normalizer import BkGenAiSpanExporter, normalize_attributes

    raw = {
        "gen_ai.operation.name": "chat",
        "gen_ai.response.finish_reasons": ("tool_use", "end_turn", "max_tokens"),
        "gen_ai.output.messages": json.dumps(
            [
                {"role": "assistant", "parts": [{"type": "text", "content": "ok"}], "finish_reason": "tool_use"},
                {"role": "assistant", "parts": [{"type": "text", "content": "done"}], "finish_reason": "end_turn"},
                {"role": "assistant", "parts": [{"type": "text", "content": "cut"}], "finish_reason": "max_tokens"},
            ]
        ),
    }
    norm = normalize_attributes(raw)
    assert norm["gen_ai.response.finish_reasons"] == ("tool_call", "stop", "length")
    msgs = json.loads(norm["gen_ai.output.messages"])
    assert [m["finish_reason"] for m in msgs] == ["tool_call", "stop", "length"]

    # Real Span -> BkGenAiSpanExporter -> verify _NormalizedSpanProxy.to_json()
    captured_proxies: list[object] = []

    class CaptureProxyExporter(InMemorySpanExporter):
        def export(self, spans_seq):  # type: ignore[override]
            captured_proxies.extend(spans_seq)
            return super().export(spans_seq)

    cap_inner = CaptureProxyExporter()
    bkm_llm_sdk.init(app_name="proxy-to-json", disable_batch=True, exporter=cap_inner, instrumentors=[])
    try:
        tracer = trace.get_tracer("proxy-test")
        with tracer.start_as_current_span("anthropic-span") as sp:
            sp.set_attribute("gen_ai.operation.name", "chat")
            sp.set_attribute("gen_ai.response.finish_reasons", ["tool_use"])
            sp.set_attribute("gen_ai.response.time_to_first_token", 500_000_000)
    finally:
        bkm_llm_sdk.shutdown()

    assert len(captured_proxies) == 1
    parsed_json = json.loads(captured_proxies[0].to_json())  # type: ignore[attr-defined]
    assert parsed_json["attributes"]["gen_ai.response.finish_reasons"] == ["tool_call"]
    assert parsed_json["attributes"]["gen_ai.response.time_to_first_chunk"] == 0.5
    assert "gen_ai.response.time_to_first_token" not in parsed_json["attributes"]

    # Broken span.attributes raises -> BkGenAiSpanExporter forwards original span without raising
    class BrokenSpan:
        @property
        def attributes(self):
            raise RuntimeError("broken attributes")

    received: list[object] = []
    safe_inner = SimpleNamespace(export=lambda seq: (received.extend(seq), SpanExportResult.SUCCESS)[1])
    broken = BrokenSpan()
    res = BkGenAiSpanExporter(safe_inner).export([broken])  # type: ignore[arg-type, list-item]
    assert res == SpanExportResult.SUCCESS
    assert received == [broken]


def test_otel_resource_attributes_service_name_preserved(monkeypatch) -> None:
    from bkm_llm_sdk import sdk as sdk_mod

    for k in ("BKMONITOR_LLM_APP_NAME", "OTEL_SERVICE_NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "service.name=from-otel-res,deployment.environment=prod")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(disable_batch=True, exporter=mem, instrumentors=[])
    try:
        provider = trace.get_tracer_provider()
        res_attrs = dict(provider.resource.attributes)  # type: ignore[attr-defined]
        assert res_attrs["service.name"] == "from-otel-res"
        assert res_attrs["deployment.environment"] == "prod"
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # Explicit app_name still overrides OTEL_RESOURCE_ATTRIBUTES
    bkm_llm_sdk.init(app_name="explicit-wins", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        provider2 = trace.get_tracer_provider()
        res_attrs2 = dict(provider2.resource.attributes)  # type: ignore[attr-defined]
        assert res_attrs2["service.name"] == "explicit-wins"
        assert res_attrs2["deployment.environment"] == "prod"
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False


def test_adversarial_env_edge_cases_grpc_timeout_capture_leak_and_proxy_deepcopy(monkeypatch) -> None:
    import copy
    from collections.abc import Mapping
    from pathlib import Path

    from opentelemetry.sdk.trace.export import SpanExportResult

    from bkm_llm_sdk import sdk as sdk_mod
    from bkm_llm_sdk.normalizer import BkGenAiSpanExporter

    # 1. Empty/non-numeric OTEL_EXPORTER_OTLP_TRACES_TIMEOUT must not crash gRPC exporter (Bug 1)
    #    and original env must be restored cleanly; whitespace endpoints must not leak to OTLP exporter (Minor 2)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_TIMEOUT", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "   ")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "   ")
    exp_grpc = sdk_mod._build_otlp_exporter(
        endpoint=None,
        api_key=None,
        protocol="grpc",
    )
    assert exp_grpc._timeout == 10.0  # type: ignore[attr-defined]
    assert os.environ["OTEL_EXPORTER_OTLP_TRACES_TIMEOUT"] == ""
    assert os.environ["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == "   "

    # Huge integer -> OverflowError safe fallback (Minor 1)
    assert sdk_mod._parse_positive_number("9" * 400, name="huge") is None

    # Bad first attribute length env var falls back cleanly to OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT (Minor 3)
    monkeypatch.setenv("BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH", "bad")
    monkeypatch.setenv("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT", "1234")
    assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 1234

    # 2. Blank BKMONITOR_LLM_TRACE_CONTENT must not override OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT (Bug 2)
    monkeypatch.setenv("BKMONITOR_LLM_TRACE_CONTENT", "   ")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NO_CONTENT")
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="adv-env", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "NO_CONTENT"
        assert bkm_llm_sdk.decorators._should_capture_content() is False
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 3. _NormalizedSpanProxy deepcopy & custom Mapping with list .keys() (Minor 6)
    class ListKeysMapping(Mapping):
        def __init__(self, data: dict[str, object]) -> None:
            self._data = data

        def __getitem__(self, key):
            return self._data[key]

        def __iter__(self):
            return iter(self._data)

        def __len__(self):
            return len(self._data)

        def keys(self):  # type: ignore[override]
            return list(self._data.keys())

    class FakeReadableSpan:
        def __init__(self, attrs):
            self.attributes = attrs
            self.name = "fake"

        def to_json(self, indent=None):
            return json.dumps({"name": self.name, "attributes": dict(self.attributes)})

    captured: list[object] = []

    class CaptureExp:
        def export(self, seq):
            captured.extend(seq)
            return SpanExportResult.SUCCESS

    BkGenAiSpanExporter(CaptureExp()).export(  # type: ignore[arg-type]
        [FakeReadableSpan(ListKeysMapping({"gen_ai.span.kind": "LLM", "gen_ai.system": "openai"}))]  # type: ignore[list-item]
    )
    assert len(captured) == 1
    copied = copy.deepcopy(captured[0])
    assert copied.attributes["gen_ai.provider.name"] == "openai"  # type: ignore[attr-defined]
    assert "gen_ai.span.kind" not in copied.attributes  # type: ignore[attr-defined]

    # 4. py.typed marker and public __all__ sanity
    pkg_dir = Path(bkm_llm_sdk.__file__).resolve().parent
    assert (pkg_dir / "py.typed").is_file()
    for name in bkm_llm_sdk.__all__:
        assert hasattr(bkm_llm_sdk, name)


def test_semconv_opt_in_comma_merge_capture_alignment_and_scheme_endpoints(monkeypatch) -> None:
    from opentelemetry.util.genai._configuration import is_experimental_mode

    from bkm_llm_sdk import sdk as sdk_mod

    for key in (
        "OTEL_SEMCONV_STABILITY_OPT_IN",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT",
        "BKMONITOR_LLM_TRACE_CONTENT",
        "OTEL_EXPORTER_OTLP_INSECURE",
        "OTEL_EXPORTER_OTLP_TRACES_INSECURE",
    ):
        monkeypatch.delenv(key, raising=False)

    # 1. OTEL_SEMCONV_STABILITY_OPT_IN="http" appends gen_ai_latest_experimental & clears cache (P1-1)
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "http")
    is_experimental_mode.cache_clear()
    assert is_experimental_mode() is False
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="opt-in-merge", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        assert os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] == "http,gen_ai_latest_experimental"
        assert is_experimental_mode() is True
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "SPAN_ONLY"
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False
        is_experimental_mode.cache_clear()

    # Unknown capture enum like NONE aligns fail-closed with LoongSuite
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "NONE")
    assert bkm_llm_sdk.decorators._should_capture_content() is False
    monkeypatch.delenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", raising=False)

    # 2. Schemeless HTTP and gRPC insecure endpoint handling (P1-5)
    exp_http = sdk_mod._build_otlp_exporter("127.0.0.1:4318", api_key="tok", protocol="http/protobuf")
    assert exp_http._endpoint == "http://127.0.0.1:4318/v1/traces"  # type: ignore[attr-defined]

    exp_grpc_scheme = sdk_mod._build_otlp_exporter("grpc://127.0.0.1:4317", api_key="tok", protocol="grpc")
    assert exp_grpc_scheme._endpoint == "127.0.0.1:4317"  # type: ignore[attr-defined]
    assert exp_grpc_scheme._insecure is True  # type: ignore[attr-defined]
    exp_grpc_scheme.shutdown()

    exp_grpc_bare = sdk_mod._build_otlp_exporter("127.0.0.1:4317", api_key="tok", protocol="grpc")
    assert exp_grpc_bare._endpoint == "127.0.0.1:4317"  # type: ignore[attr-defined]
    assert exp_grpc_bare._insecure is True  # type: ignore[attr-defined]
    exp_grpc_bare.shutdown()

    exp_grpcs = sdk_mod._build_otlp_exporter("grpcs://collector.internal:4317", api_key="tok", protocol="grpc")
    assert exp_grpcs._endpoint == "collector.internal:4317"  # type: ignore[attr-defined]
    assert exp_grpcs._insecure is False  # type: ignore[attr-defined]
    exp_grpcs.shutdown()

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_INSECURE", "false")
    exp_env_tls = sdk_mod._build_otlp_exporter("127.0.0.1:4317", api_key="tok", protocol="grpc")
    assert exp_env_tls._insecure is False  # type: ignore[attr-defined]
    exp_env_tls.shutdown()


def test_oversized_ints_logging_guard_and_span_limits_env_fallback(monkeypatch, caplog) -> None:
    import sys

    from bkm_llm_sdk import sdk as sdk_mod

    for key in (
        "OTEL_BSP_MAX_QUEUE_SIZE",
        "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        "BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH",
    ):
        monkeypatch.delenv(key, raising=False)

    # 1. Oversized int (10**400 and 1<<20000 > 4300 digits) falls back safely without OverflowError or logging ValueError
    with caplog.at_level("WARNING", logger="bkm_llm_sdk.sdk"):
        assert sdk_mod._parse_positive_int(10**400, name="max_queue_size") is None
        assert sdk_mod._parse_positive_int(1 << 20000, name="max_queue_size") is None
        assert sdk_mod._parse_positive_int(str(10**400), name="OTEL_BSP_MAX_QUEUE_SIZE") is None
        assert sdk_mod._parse_positive_number(1 << 20000, name="export_timeout_millis", scale_to_sec=1e-3) is None

    # 2. OTEL_BSP_MAX_QUEUE_SIZE="10**400" and OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT="bad" do not crash init()
    monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", str(10**400))
    monkeypatch.setenv("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT", "bad")
    monkeypatch.setenv("BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH", str(10**400))

    assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 65536

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="oversize-guard",
        disable_batch=False,
        max_span_attribute_length=120000,
        exporter=mem,
        instrumentors=[],
    )
    try:
        provider = trace.get_tracer_provider()
        assert provider._span_limits.max_attribute_length == 120000  # type: ignore[attr-defined]
        assert provider._span_limits.max_span_attribute_length == 120000  # type: ignore[attr-defined]
        with trace.get_tracer("t").start_as_current_span("s") as sp:
            sp.set_attribute("k", "v" * 200)
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    assert len(str((spans[0].attributes or {})["k"])) == 200
    assert sdk_mod._parse_positive_int(sys.maxsize, name="max_queue_size") == sys.maxsize


def test_attribute_length_env_unset_and_global_fallback(monkeypatch, caplog) -> None:
    from bkm_llm_sdk import sdk as sdk_mod

    for key in (
        "BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH",
        "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
    ):
        monkeypatch.delenv(key, raising=False)

    # 1. OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT acts as fallback when span-specific env vars are absent
    monkeypatch.setenv("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT", "4096")
    assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 4096

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="attr-fallback", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        provider = trace.get_tracer_provider()
        assert provider._span_limits.max_attribute_length == 4096  # type: ignore[attr-defined]
        assert provider._span_limits.max_span_attribute_length == 4096  # type: ignore[attr-defined]
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 2. OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT="UNSET" lifts SpanLimits without warnings and caps stream capture at 1 MiB
    monkeypatch.setenv("OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT", "UNSET")
    monkeypatch.setenv("OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT", "128")
    assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 1_048_576

    mem2 = InMemorySpanExporter()
    with caplog.at_level("WARNING", logger="bkm_llm_sdk.sdk"):
        bkm_llm_sdk.init(app_name="attr-unset", disable_batch=True, exporter=mem2, instrumentors=[])
    assert not [r for r in caplog.records if "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT" in r.getMessage()]
    try:
        provider2 = trace.get_tracer_provider()
        assert provider2._span_limits.max_attribute_length is None  # type: ignore[attr-defined]
        assert provider2._span_limits.max_span_attribute_length is None  # type: ignore[attr-defined]
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False


def test_metrics_default_in_memory_and_otlp_endpoint_strip() -> None:
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader, PeriodicExportingMetricReader

    from bkm_llm_sdk import sdk as sdk_mod

    # 1. With metric_exporter=InMemoryMetricReader(), MeterProvider shares Resource and exports metrics on force_flush()
    mem_spans = InMemorySpanExporter()
    mem_metrics = InMemoryMetricReader()
    bkm_llm_sdk.init(
        app_name="metrics-app",
        exporter=mem_spans,
        metric_exporter=mem_metrics,
        disable_batch=True,
        instrumentors=[],
    )
    try:
        mp = metrics.get_meter_provider()
        assert isinstance(mp, MeterProvider)

        meter = metrics.get_meter("test.meter")
        dur = meter.create_histogram("gen_ai.client.operation.duration", unit="s")
        tok = meter.create_histogram("gen_ai.client.token.usage", unit="{token}")
        dur.record(0.42, {"gen_ai.request.model": "gpt-4o"})
        tok.record(128, {"gen_ai.token.type": "input"})

        assert bkm_llm_sdk.force_flush() is True
        data = mem_metrics.get_metrics_data()
        assert data is not None
        assert dict(data.resource_metrics[0].resource.attributes).get("service.name") == "metrics-app"
        metric_names = {
            m.name
            for rm in data.resource_metrics
            for sm in rm.scope_metrics
            for m in sm.metrics
        }
        assert "gen_ai.client.operation.duration" in metric_names
        assert "gen_ai.client.token.usage" in metric_names
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
        metrics._internal._METER_PROVIDER = None
        metrics._internal._METER_PROVIDER_SET_ONCE._done = False
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 2. Default OTLP init strips /v1/traces cleanly and sets MeterProvider targeting /v1/metrics with x-bk-token
    with patch.dict(os.environ, {"OTEL_METRIC_EXPORT_INTERVAL": "15000"}, clear=True):
        bkm_llm_sdk.init(
            app_name="prod-metrics-app",
            api_endpoint="http://127.0.0.1:4318/v1/traces",
            api_key="tok-m",
            instrumentors=[],
        )
        try:
            mp = metrics.get_meter_provider()
            assert isinstance(mp, MeterProvider)
            reader = mp._metric_readers[0]  # type: ignore[attr-defined]
            assert isinstance(reader, PeriodicExportingMetricReader)
            m_exp = reader._exporter
            assert m_exp._endpoint == "http://127.0.0.1:4318/v1/metrics"  # type: ignore[attr-defined]
            assert m_exp._client._headers.get("x-bk-token") == "tok-m"  # type: ignore[attr-defined]
            assert m_exp._compression.value == "gzip"  # type: ignore[attr-defined]
        finally:
            bkm_llm_sdk.shutdown()
            sdk_mod._SHUTDOWN_PROVIDERS.clear()
            sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
            metrics._internal._METER_PROVIDER = None
            metrics._internal._METER_PROVIDER_SET_ONCE._done = False
            trace._TRACER_PROVIDER = None
            trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 3. enable_metrics=False / BKMONITOR_LLM_METRICS_ENABLED=false / OTEL_METRICS_EXPORTER=none disable metrics
    for env_patch, kwargs in (
        ({}, {"enable_metrics": False}),
        ({"BKMONITOR_LLM_METRICS_ENABLED": "false"}, {}),
        ({"OTEL_METRICS_EXPORTER": "none"}, {}),
    ):
        with patch.dict(os.environ, env_patch, clear=True):
            bkm_llm_sdk.init(
                app_name="no-metrics",
                api_endpoint="http://127.0.0.1:4318",
                disable_batch=True,
                instrumentors=[],
                **kwargs,  # type: ignore[arg-type]
            )
            try:
                assert type(metrics.get_meter_provider()).__name__ == "_ProxyMeterProvider"
            finally:
                bkm_llm_sdk.shutdown()
                sdk_mod._SHUTDOWN_PROVIDERS.clear()
                metrics._internal._METER_PROVIDER = None
                metrics._internal._METER_PROVIDER_SET_ONCE._done = False
                trace._TRACER_PROVIDER = None
                trace._TRACER_PROVIDER_SET_ONCE._done = False


def test_metrics_and_logs_host_coexistence_opt_in_and_recursion_filter() -> None:
    import logging
    import warnings

    from opentelemetry import _logs, metrics
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from bkm_llm_sdk import sdk as sdk_mod

    # 1. Host MeterProvider is preserved and NOT shut down by bkm_llm_sdk.shutdown()
    host_reader = InMemoryMetricReader()
    host_mp = MeterProvider(metric_readers=[host_reader])
    metrics.set_meter_provider(host_mp)

    mem_spans = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="host-mp", exporter=mem_spans, disable_batch=True, instrumentors=[])
    assert metrics.get_meter_provider() is host_mp
    bkm_llm_sdk.shutdown()
    assert host_mp._shutdown is False
    host_mp.shutdown()
    metrics._internal._METER_PROVIDER = None
    metrics._internal._METER_PROVIDER_SET_ONCE._done = False
    sdk_mod._SHUTDOWN_PROVIDERS.clear()
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 2. Opt-in Logs: trace-correlated logging + internal logger recursion filter + clean handler detach on shutdown()
    mem_logs = InMemoryLogRecordExporter()
    app_logger = logging.getLogger("test.bkm.app")
    app_logger.setLevel(logging.INFO)
    otel_logger = logging.getLogger("opentelemetry.test.internal")
    otel_logger.setLevel(logging.INFO)
    root_prev_handlers = len(logging.getLogger().handlers)

    with patch.dict(os.environ, {}, clear=True):
        bkm_llm_sdk.init(
            app_name="logs-app",
            exporter=InMemorySpanExporter(),
            log_exporter=mem_logs,
            disable_batch=True,
            logger_name=None,
            log_level=logging.INFO,
            instrumentors=[],
        )
        assert os.environ["OTEL_LOGS_EXPORTER"] == "otlp"
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT"] == "false"
        lp = _logs.get_logger_provider()
        assert isinstance(lp, LoggerProvider)
        assert dict(lp.resource.attributes).get("service.name") == "logs-app"
        assert len(logging.getLogger().handlers) == root_prev_handlers + 1

        tracer = trace.get_tracer(__name__)
        with tracer.start_as_current_span("op") as span:
            app_logger.info("hello from app %s", "arg1")
            otel_logger.warning("internal otel warning must be filtered")
            logging.getLogger("bkm_llm_sdk.sdk").warning("internal sdk log must be filtered")
            expected_trace_id = span.get_span_context().trace_id
            expected_span_id = span.get_span_context().span_id

        assert bkm_llm_sdk.force_flush() is True
        finished_logs = mem_logs.get_finished_logs()
        assert len(finished_logs) == 1
        rec = finished_logs[0].log_record
        assert rec.body == "hello from app arg1"
        assert rec.trace_id == expected_trace_id
        assert rec.span_id == expected_span_id

        bkm_llm_sdk.shutdown()
        assert len(logging.getLogger().handlers) == root_prev_handlers
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
        _logs._internal._LOGGER_PROVIDER = None
        _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 3. Host LoggerProvider coexistence attaches swappable proxy and detaches SDK handler without shutting down host
    host_log_exp = InMemoryLogRecordExporter()
    host_lp = LoggerProvider()
    host_lp.add_log_record_processor(SimpleLogRecordProcessor(host_log_exp))
    _logs.set_logger_provider(host_lp)
    coexist_logger = logging.getLogger("test.bkm.coexist")
    coexist_logger.setLevel(logging.INFO)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        host_handler = LoggingHandler(level=logging.INFO, logger_provider=host_lp)
    coexist_logger.addHandler(host_handler)

    try:
        bk_log_exp = InMemoryLogRecordExporter()
        bkm_llm_sdk.init(
            app_name="coexist-logs",
            exporter=InMemorySpanExporter(),
            log_exporter=bk_log_exp,
            disable_batch=True,
            attach_logging_handler=False,
            instrumentors=[],
        )
        coexist_logger.info("both host and bk see this")
        assert len(host_log_exp.get_finished_logs()) == 1
        assert len(bk_log_exp.get_finished_logs()) == 1

        bkm_llm_sdk.shutdown()
        assert coexist_logger.handlers == [host_handler]
        coexist_logger.info("only host sees this after shutdown")
        assert len(host_log_exp.get_finished_logs()) == 2
        assert len(bk_log_exp.get_finished_logs()) == 1
    finally:
        coexist_logger.removeHandler(host_handler)
        host_lp.shutdown()


def test_metrics_reinit_after_shutdown_leaks_zero_threads() -> None:
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult

    from bkm_llm_sdk import sdk as sdk_mod

    class NoopMetricExporter(MetricExporter):
        def export(self, metrics_data, timeout_millis=10000, **kwargs):
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis=10000):
            return True

        def shutdown(self, timeout_millis=30000, **kwargs):
            return None

    bkm_llm_sdk.init(
        app_name="reinit-metrics",
        api_endpoint="http://127.0.0.1:4318",
        metric_exporter=NoopMetricExporter(),
        instrumentors=[],
    )
    bkm_llm_sdk.shutdown()

    before = {t.ident for t in threading.enumerate()}
    ret = bkm_llm_sdk.init(
        app_name="reinit-metrics-2",
        api_endpoint="http://127.0.0.1:4318",
        metric_exporter=NoopMetricExporter(),
        instrumentors=[],
    )
    after = {t.ident for t in threading.enumerate()}
    assert ret == []
    assert after - before == set()
    sdk_mod._SHUTDOWN_PROVIDERS.clear()
    sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
    metrics._internal._METER_PROVIDER = None
    metrics._internal._METER_PROVIDER_SET_ONCE._done = False


def test_logs_warning_free_under_werror_and_internal_filter_suppression() -> None:
    import logging
    import warnings

    from opentelemetry import _logs
    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    from bkm_llm_sdk import sdk as sdk_mod

    # 1. init(enable_logs=True) emits zero DeprecationWarning under -W error and sets shutdown_on_exit=False
    mem_logs = InMemoryLogRecordExporter()
    app_logger = logging.getLogger("test.bkm.werror")
    app_logger.setLevel(logging.INFO)
    prev_root_handlers = len(logging.getLogger().handlers)

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        bkm_llm_sdk.init(
            app_name="werror-logs-app",
            exporter=InMemorySpanExporter(),
            log_exporter=mem_logs,
            enable_metrics=False,
            enable_logs=True,
            disable_batch=True,
            log_level=logging.INFO,
            instrumentors=[],
        )

    try:
        lp = _logs.get_logger_provider()
        assert isinstance(lp, LoggerProvider)
        assert lp._at_exit_handler is None  # type: ignore[attr-defined]
        assert len(logging.getLogger().handlers) == prev_root_handlers + 1

        app_logger.info("werror ok")
        assert bkm_llm_sdk.force_flush() is True
        assert [r.log_record.body for r in mem_logs.get_finished_logs()] == ["werror ok"]
    finally:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
        _logs._internal._LOGGER_PROVIDER = None
        _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 2. _OtelInternalLogFilter drops logs during _SUPPRESS_INSTRUMENTATION_KEY and internal HTTP/OTel/SDK prefixes
    flt = sdk_mod._OtelInternalLogFilter()

    def _rec(name: str) -> logging.LogRecord:
        return logging.LogRecord(name, logging.WARNING, __file__, 1, "msg", (), None)

    tok = context.attach(context.set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
    try:
        assert flt.filter(_rec("custom.exporter")) is False
        assert flt.filter(_rec("py.warnings")) is False
    finally:
        context.detach(tok)

    assert flt.filter(_rec("custom.exporter")) is True
    assert flt.filter(_rec("py.warnings")) is True
    for blocked in (
        "requests",
        "requests.adapters",
        "charset_normalizer",
        "http.client",
        "opentelemetry.sdk",
        "urllib3.connectionpool",
        "grpc",
        "bkm_llm_sdk.sdk",
    ):
        assert flt.filter(_rec(blocked)) is False


def test_logs_transactional_rollback_and_exporter_cleanup_on_errors() -> None:
    import logging
    from typing import Any, cast

    from opentelemetry import _logs, metrics
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import (
        InMemoryLogRecordExporter,
        LogRecordExporter,
        LogRecordExportResult,
        SimpleLogRecordProcessor,
    )
    from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult

    from bkm_llm_sdk import sdk as sdk_mod

    class TrackingLogExporter(LogRecordExporter):
        def __init__(self) -> None:
            self.shutdown_calls = 0

        def export(self, batch: Any) -> LogRecordExportResult:
            return LogRecordExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

        def shutdown(self) -> None:
            self.shutdown_calls += 1

    class TrackingMetricExporter(MetricExporter):
        def __init__(self) -> None:
            self.shutdown_calls = 0

        def export(self, metrics_data: Any, timeout_millis: float = 10000, **kwargs: Any) -> MetricExportResult:
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis: float = 10000) -> bool:
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            self.shutdown_calls += 1

    def _reset_otel_globals() -> None:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
        _logs._internal._LOGGER_PROVIDER = None
        _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
        metrics._internal._METER_PROVIDER = None
        metrics._internal._METER_PROVIDER_SET_ONCE._done = False
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 1. Proxy path: invalid log_level rolls back BLRP thread, shuts down SDK log exporter, leaves ProxyLoggerProvider
    fake_log_exp = TrackingLogExporter()
    before_threads = {t.ident for t in threading.enumerate()}
    with patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=fake_log_exp):
        bkm_llm_sdk.init(
            app_name="bad-level-proxy",
            exporter=InMemorySpanExporter(),
            enable_metrics=False,
            enable_logs=True,
            disable_batch=False,
            log_level=cast(Any, "NOT_A_LEVEL"),
            instrumentors=[],
        )
    try:
        # Only Trace's BatchSpanProcessor thread may be live; BLRP thread must have been stopped & joined
        after_threads = {t.ident for t in threading.enumerate()}
        assert len(after_threads - before_threads) == 1
        assert type(_logs.get_logger_provider()).__name__ == "ProxyLoggerProvider"
        assert sdk_mod._DEFAULT_LOGGER_PROVIDER is None
        assert sdk_mod._ATTACHED_LOG_PROCESSORS == []
        assert sdk_mod._ATTACHED_LOGGING_HANDLERS == []
        assert fake_log_exp.shutdown_calls == 1
    finally:
        _reset_otel_globals()
    assert {t.ident for t in threading.enumerate()} - before_threads == set()

    # 2. Early logger_name validation prevents creating log exporter at all
    build_calls = 0

    def _should_not_build_exporter(*args: Any, **kwargs: Any) -> TrackingLogExporter:
        nonlocal build_calls
        build_calls += 1
        return TrackingLogExporter()

    with patch.object(sdk_mod, "_build_otlp_log_exporter", side_effect=_should_not_build_exporter):
        bkm_llm_sdk.init(
            app_name="bad-logger-name",
            exporter=InMemorySpanExporter(),
            enable_metrics=False,
            enable_logs=True,
            logger_name=cast(Any, 123),
            instrumentors=[],
        )
    try:
        assert build_calls == 0
        assert sdk_mod._DEFAULT_LOGGER_PROVIDER is None
    finally:
        _reset_otel_globals()

    # 3. Proxy path: addHandler failure after set_logger_provider marks lp shut down & blocks re-wrapping it
    fake_log_exp_add = TrackingLogExporter()
    bad_logger = logging.getLogger("test.bkm.fail_add_handler")
    with (
        patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=fake_log_exp_add),
        patch.object(bad_logger, "addHandler", side_effect=RuntimeError("addHandler failed")),
    ):
        bkm_llm_sdk.init(
            app_name="fail-add-handler",
            exporter=InMemorySpanExporter(),
            enable_metrics=False,
            enable_logs=True,
            logger_name="test.bkm.fail_add_handler",
            instrumentors=[],
        )
    try:
        assert fake_log_exp_add.shutdown_calls == 1
        assert _logs.get_logger_provider() in sdk_mod._SHUTDOWN_LOGGER_PROVIDERS
        assert sdk_mod._DEFAULT_LOGGER_PROVIDER is None
        assert sdk_mod._ATTACHED_LOGGING_HANDLERS == []
    finally:
        _reset_otel_globals()

    # 4. Host LoggerProvider path: invalid log_level or addHandler failure rolls back host proxy & stops BLRP thread
    host_exp = InMemoryLogRecordExporter()
    host_lp = LoggerProvider()
    host_lp.add_log_record_processor(SimpleLogRecordProcessor(host_exp))
    _logs.set_logger_provider(host_lp)
    fail_host_logger = logging.getLogger("test.bkm.fail_host_add")
    fake_host_sdk_exp = TrackingLogExporter()
    before_host_threads = {t.ident for t in threading.enumerate()}
    try:
        with (
            patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=fake_host_sdk_exp),
            patch.object(fail_host_logger, "addHandler", side_effect=RuntimeError("boom")),
        ):
            bkm_llm_sdk.init(
                app_name="host-rollback",
                exporter=InMemorySpanExporter(),
                enable_metrics=False,
                enable_logs=True,
                disable_batch=False,
                logger_name="test.bkm.fail_host_add",
                instrumentors=[],
            )
        after_host_threads = {t.ident for t in threading.enumerate()}
        assert len(after_host_threads - before_host_threads) == 1
        assert fake_host_sdk_exp.shutdown_calls == 1
        assert sdk_mod._DEFAULT_LOGGER_PROVIDER is None
        assert sdk_mod._ACTIVE_HOST_LOG_PROXY is None
        assert sdk_mod._ATTACHED_LOG_PROCESSORS == []
        # Host provider still emits normally without dispatching to shut-down SDK processor
        _logs.get_logger("host.ok").emit(body="still works")  # type: ignore[call-arg]
        assert len(host_exp.get_finished_logs()) == 1
    finally:
        _reset_otel_globals()
        host_lp.shutdown()
    assert {t.ident for t in threading.enumerate()} - before_host_threads == set()

    # 5. PeriodicExportingMetricReader & BatchLogRecordProcessor failures still shut down SDK-built exporters
    fake_m_exp = TrackingMetricExporter()
    fake_l_exp = TrackingLogExporter()
    with (
        patch.object(sdk_mod, "_build_otlp_metric_exporter", return_value=fake_m_exp),
        patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=fake_l_exp),
        patch.object(sdk_mod, "PeriodicExportingMetricReader", side_effect=RuntimeError("reader boom")),
        patch.object(sdk_mod, "BatchLogRecordProcessor", side_effect=RuntimeError("blrp boom")),
    ):
        bkm_llm_sdk.init(
            app_name="exporter-leak-guard",
            exporter=InMemorySpanExporter(),
            enable_metrics=True,
            enable_logs=True,
            disable_batch=False,
            instrumentors=[],
        )
    try:
        assert fake_m_exp.shutdown_calls == 1
        assert fake_l_exp.shutdown_calls == 1
    finally:
        _reset_otel_globals()

    # 6. BatchSpanProcessor failure during init() still shuts down SDK-built trace exporter
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    class TrackingSpanExporter(SpanExporter):
        def __init__(self) -> None:
            self.shutdown_calls = 0

        def export(self, spans: Any) -> SpanExportResult:
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            self.shutdown_calls += 1

    fake_span_exp = TrackingSpanExporter()
    with (
        patch.object(sdk_mod, "_build_otlp_exporter", return_value=fake_span_exp),
        patch.object(sdk_mod, "BatchSpanProcessor", side_effect=RuntimeError("bsp boom")),
    ):
        try:
            bkm_llm_sdk.init(
                app_name="trace-exporter-leak-guard",
                enable_metrics=False,
                enable_logs=False,
                disable_batch=False,
                instrumentors=[],
            )
            raise AssertionError("Expected RuntimeError from mocked BatchSpanProcessor")
        except RuntimeError:
            pass
    try:
        assert fake_span_exp.shutdown_calls == 1
    finally:
        _reset_otel_globals()


def test_blrp_env_validation_and_otel_logs_exporter_precedence() -> None:
    from opentelemetry import _logs
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, InMemoryLogRecordExporter

    from bkm_llm_sdk import sdk as sdk_mod

    # 1. Invalid OTEL_BLRP_SCHEDULE_DELAY="0" / EXPORT_TIMEOUT="-1" fall back safely and clamp queue/batch
    env = {
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_BLRP_SCHEDULE_DELAY": "0",
        "OTEL_BLRP_EXPORT_TIMEOUT": "-1",
        "OTEL_BLRP_MAX_QUEUE_SIZE": "50",
        "OTEL_BLRP_MAX_EXPORT_BATCH_SIZE": "100",
    }
    mem_logs = InMemoryLogRecordExporter()
    with patch.dict(os.environ, env, clear=True):
        bkm_llm_sdk.init(
            app_name="blrp-env-app",
            exporter=InMemorySpanExporter(),
            enable_metrics=False,
            enable_logs=True,
            log_exporter=mem_logs,
            disable_batch=False,
            instrumentors=[],
        )
        try:
            # Explicit enable_logs=True overrides stale OTEL_LOGS_EXPORTER=none
            assert os.environ["OTEL_LOGS_EXPORTER"] == "otlp"
            lp = _logs.get_logger_provider()
            assert isinstance(lp, LoggerProvider)
            assert len(sdk_mod._ATTACHED_LOG_PROCESSORS) == 1
            proc = sdk_mod._ATTACHED_LOG_PROCESSORS[0]
            assert isinstance(proc, BatchLogRecordProcessor)
            bp = proc._batch_processor  # type: ignore[attr-defined]
            assert bp._max_queue_size == 50
            assert bp._max_export_batch_size == 50
            assert bp._schedule_delay_millis == 1000
            assert bp._export_timeout_millis == 30000
        finally:
            bkm_llm_sdk.shutdown()
            sdk_mod._SHUTDOWN_PROVIDERS.clear()
            sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
            _logs._internal._LOGGER_PROVIDER = None
            _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
            trace._TRACER_PROVIDER = None
            trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 2. User-configured non-"none" OTEL_LOGS_EXPORTER (e.g. "console") is preserved when enable_logs=True
    with patch.dict(os.environ, {"OTEL_LOGS_EXPORTER": "console"}, clear=True):
        bkm_llm_sdk.init(
            app_name="blrp-console-keep",
            exporter=InMemorySpanExporter(),
            enable_metrics=False,
            enable_logs=True,
            log_exporter=InMemoryLogRecordExporter(),
            disable_batch=True,
            instrumentors=[],
        )
        try:
            assert os.environ["OTEL_LOGS_EXPORTER"] == "console"
        finally:
            bkm_llm_sdk.shutdown()
            sdk_mod._SHUTDOWN_PROVIDERS.clear()
            sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
            _logs._internal._LOGGER_PROVIDER = None
            _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
            trace._TRACER_PROVIDER = None
            trace._TRACER_PROVIDER_SET_ONCE._done = False


def test_logs_attr_limits_and_metrics_invalid_env_fallbacks() -> None:
    from typing import Any

    import pytest
    from opentelemetry import _logs, metrics
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, PeriodicExportingMetricReader

    from bkm_llm_sdk import sdk as sdk_mod

    class NoopMetricExporter(MetricExporter):
        def export(self, metrics_data: Any, timeout_millis: float = 10000, **kwargs: Any) -> MetricExportResult:
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis: float = 10000) -> bool:
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            return None

    def _reset_all() -> None:
        bkm_llm_sdk.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
        sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
        _logs._internal._LOGGER_PROVIDER = None
        _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
        metrics._internal._METER_PROVIDER = None
        metrics._internal._METER_PROVIDER_SET_ONCE._done = False
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    # 1. OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT="UNSET" and "bad" work cleanly with enable_logs=True
    for raw_limit in ("UNSET", "bad"):
        with patch.dict(os.environ, {"OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT": raw_limit}, clear=True):
            bkm_llm_sdk.init(
                app_name=f"logs-limit-{raw_limit}",
                exporter=InMemorySpanExporter(),
                log_exporter=InMemoryLogRecordExporter(),
                enable_metrics=False,
                enable_logs=True,
                disable_batch=True,
                instrumentors=[],
            )
            try:
                lp = _logs.get_logger_provider()
                assert isinstance(lp, LoggerProvider)
                assert lp._log_record_limits.max_attribute_length is None  # type: ignore[attr-defined]
                assert lp._log_record_limits.max_log_record_attribute_length is None  # type: ignore[attr-defined]
            finally:
                _reset_all()

    # 2. Explicit positive global & log-record limits apply accurately
    with patch.dict(
        os.environ,
        {
            "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT": "256",
            "OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT": "128",
        },
        clear=True,
    ):
        bkm_llm_sdk.init(
            app_name="logs-limit-int",
            exporter=InMemorySpanExporter(),
            log_exporter=InMemoryLogRecordExporter(),
            enable_metrics=False,
            enable_logs=True,
            disable_batch=True,
            instrumentors=[],
        )
        try:
            lp = _logs.get_logger_provider()
            assert isinstance(lp, LoggerProvider)
            assert lp._log_record_limits.max_attribute_length == 256  # type: ignore[attr-defined]
            assert lp._log_record_limits.max_log_record_attribute_length == 128  # type: ignore[attr-defined]
        finally:
            _reset_all()

    # 3. Invalid OTEL_METRIC_EXPORT_INTERVAL / TIMEOUT values fall back cleanly to 60000ms / 30000ms
    for bad_val in ("0", "-1", "bad", "inf"):
        with patch.dict(
            os.environ,
            {
                "OTEL_METRIC_EXPORT_INTERVAL": bad_val,
                "OTEL_METRIC_EXPORT_TIMEOUT": bad_val,
            },
            clear=True,
        ):
            bkm_llm_sdk.init(
                app_name=f"bad-metric-env-{bad_val}",
                exporter=InMemorySpanExporter(),
                metric_exporter=NoopMetricExporter(),
                enable_metrics=True,
                enable_logs=False,
                disable_batch=True,
                instrumentors=[],
            )
            try:
                mp = metrics.get_meter_provider()
                assert isinstance(mp, MeterProvider)
                reader = mp._metric_readers[0]  # type: ignore[attr-defined]
                assert isinstance(reader, PeriodicExportingMetricReader)
                assert reader._export_interval_millis == pytest.approx(60000)  # type: ignore[attr-defined]
                assert reader._export_timeout_millis == pytest.approx(30000)  # type: ignore[attr-defined]
            finally:
                _reset_all()


def test_trace_context_sync_async_nesting_and_composed_baggage_predicate() -> None:
    import asyncio
    import uuid

    import pytest
    from opentelemetry import baggage as otel_baggage
    from opentelemetry import context as otel_context
    from opentelemetry import trace as otel_trace

    assert "trace_context" in bkm_llm_sdk.__all__

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="trace-context-test",
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )
    try:
        tracer = otel_trace.get_tracer("test.trace_context")

        # 1. Sync nested partial override & restore (non-default baggage keys are ignored)
        outer_ctx = otel_baggage.set_baggage("tenant.id", "t-99", context=otel_context.get_current())
        tok = otel_context.attach(outer_ctx)
        try:
            with bkm_llm_sdk.trace_context(session_id="conv-1", user_id="user-1"):
                assert otel_baggage.get_baggage("gen_ai.session.id") == "conv-1"
                with tracer.start_as_current_span("sync-outer"):
                    pass
                with bkm_llm_sdk.trace_context(user_id="user-2"):
                    assert otel_baggage.get_baggage("gen_ai.session.id") == "conv-1"
                    with tracer.start_as_current_span("sync-inner"):
                        pass
                with tracer.start_as_current_span("sync-restored"):
                    pass
                with pytest.raises(ValueError, match="boom"):
                    with bkm_llm_sdk.trace_context(session_id="conv-err", user_id=0):
                        assert otel_baggage.get_baggage("gen_ai.session.id") == "conv-err"
                        with tracer.start_as_current_span("sync-err"):
                            raise ValueError("boom")
                assert otel_baggage.get_baggage("gen_ai.session.id") == "conv-1"
                with tracer.start_as_current_span("sync-after-err"):
                    pass
        finally:
            otel_context.detach(tok)

        # 2. Async context + UUID + ignored invalid values + concurrent shared-instance safety
        uid = uuid.UUID("abcdefab-1234-5678-1234-567812345678")
        shared_cm = bkm_llm_sdk.trace_context(session_id="shared-conv", user_id="shared-user")

        async def _shared_worker(idx: int) -> None:
            async with shared_cm:
                await asyncio.sleep(0.01 if idx == 0 else 0.002)
                with tracer.start_as_current_span(f"shared-worker-{idx}"):
                    pass

        async def _run_async() -> None:
            async with bkm_llm_sdk.trace_context(session_id=42, user_id=uid):
                async with bkm_llm_sdk.trace_context(
                    session_id="  ",
                    user_id=True,  # type: ignore[arg-type]
                ):
                    async with bkm_llm_sdk.trace_context(user_id=10**5000):
                        with tracer.start_as_current_span("async-span"):
                            pass
            await asyncio.gather(_shared_worker(0), _shared_worker(1))

        asyncio.run(_run_async())

        # Outside trace_context -> no leaked conversation_id or user.id
        with tracer.start_as_current_span("outside-span"):
            pass
    finally:
        bkm_llm_sdk.shutdown()

    by_name = {span.name: (span.attributes or {}) for span in mem.get_finished_spans()}
    assert by_name["sync-outer"]["gen_ai.conversation.id"] == "conv-1"
    assert by_name["sync-outer"]["user.id"] == "user-1"
    assert "tenant.id" not in by_name["sync-outer"]
    assert "gen_ai.session.id" not in by_name["sync-outer"]

    assert by_name["sync-inner"]["gen_ai.conversation.id"] == "conv-1"
    assert by_name["sync-inner"]["user.id"] == "user-2"

    assert by_name["sync-restored"]["gen_ai.conversation.id"] == "conv-1"
    assert by_name["sync-restored"]["user.id"] == "user-1"

    assert by_name["sync-err"]["gen_ai.conversation.id"] == "conv-err"
    assert by_name["sync-err"]["user.id"] == "0"

    assert by_name["sync-after-err"]["gen_ai.conversation.id"] == "conv-1"
    assert by_name["sync-after-err"]["user.id"] == "user-1"

    assert by_name["async-span"]["gen_ai.conversation.id"] == "42"
    assert by_name["async-span"]["user.id"] == "abcdefab-1234-5678-1234-567812345678"

    for idx in (0, 1):
        assert by_name[f"shared-worker-{idx}"]["gen_ai.conversation.id"] == "shared-conv"
        assert by_name[f"shared-worker-{idx}"]["user.id"] == "shared-user"

    assert "gen_ai.conversation.id" not in by_name["outside-span"]
    assert "user.id" not in by_name["outside-span"]


def test_trace_context_custom_attributes_as_baggage_isolation_and_coexistence() -> None:
    import asyncio
    import math
    import uuid

    from opentelemetry import baggage as otel_baggage
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    class _HostileMapping:
        def items(self):
            raise RuntimeError("broken items")

    class _BadTupleItems:
        def items(self):
            return [("k", 1, 2)]

    class _BadStr:
        def __str__(self) -> str:
            raise RuntimeError("bad str")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="trace-ctx-attrs-test",
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )
    try:
        tracer = otel_trace.get_tracer("test.trace_context.attrs")
        uid = uuid.UUID("11112222-3333-4444-5555-666677778888")

        # 1. as_baggage=False suppresses W3C baggage completely while enriching all spans + precedence + primitives
        with bkm_llm_sdk.trace_context(
            session_id="conv-explicit",
            user_id="user-explicit",
            attributes={
                "user.id": "should-be-overridden",
                "gen_ai.session.id": "sess-should-be-overridden",
                "tenant.id": "bk-cloud",
                "count.zero": 0,
                "flag.ok": False,
                "score": 1.25,
                "nan_val": float("nan"),
                "big_int": 10**30,
                "uuid_attr": uid,
                "meta": {"tier": "vip", "k": 1},
                "ignored_none": None,
                "  ": "blank-key-ignored",
            },
            as_baggage=False,
        ):
            assert otel_baggage.get_all() == {}
            with tracer.start_as_current_span("isolated-span"):
                pass

        # 2. Inner as_baggage=False overrides outer as_baggage=True on local spans, restores outer on exit, and fails open on hostile attrs
        async def _run_nested() -> None:
            async with bkm_llm_sdk.trace_context(
                session_id="outer-conv",
                user_id="outer-user",
                attributes={"tenant.id": "t-outer", "env": "prod"},
                as_baggage=True,
            ):
                assert otel_baggage.get_baggage("user.id") == "outer-user"
                async with bkm_llm_sdk.trace_context(
                    user_id="inner-user",
                    attributes={"tenant.id": "t-inner", "bad_obj": _BadStr()},
                    as_baggage=False,
                ):
                    with tracer.start_as_current_span("inner-override"):
                        pass
                # Hostile mapping / malformed items() fails open
                async with bkm_llm_sdk.trace_context(
                    attributes=_HostileMapping(),  # type: ignore[arg-type]
                ):
                    async with bkm_llm_sdk.trace_context(
                        attributes=_BadTupleItems(),  # type: ignore[arg-type]
                    ):
                        with tracer.start_as_current_span("restored-outer"):
                            pass

        asyncio.run(_run_nested())
    finally:
        bkm_llm_sdk.shutdown()

    by_name = {span.name: (span.attributes or {}) for span in mem.get_finished_spans()}
    iso = by_name["isolated-span"]
    assert iso["gen_ai.conversation.id"] == "conv-explicit"
    assert iso["user.id"] == "user-explicit"
    assert "gen_ai.session.id" not in iso
    assert iso["tenant.id"] == "bk-cloud"
    assert iso["count.zero"] == 0
    assert iso["flag.ok"] is False
    assert iso["score"] == 1.25
    assert iso["nan_val"] == "nan" or (isinstance(iso["nan_val"], float) and math.isnan(iso["nan_val"]))
    assert iso["big_int"] == str(10**30)
    assert iso["uuid_attr"] == "11112222-3333-4444-5555-666677778888"
    assert iso["meta"] == '{"tier":"vip","k":1}'
    assert "ignored_none" not in iso
    assert "  " not in iso

    inner = by_name["inner-override"]
    assert inner["user.id"] == "inner-user"
    assert inner["gen_ai.conversation.id"] == "outer-conv"
    assert inner["tenant.id"] == "t-inner"
    assert inner["env"] == "prod"

    restored = by_name["restored-outer"]
    assert restored["user.id"] == "outer-user"
    assert restored["tenant.id"] == "t-outer"
    assert restored["env"] == "prod"

    # 3. Host coexistence TracerProvider receives _ContextAttributesSpanProcessor too
    from bkm_llm_sdk import sdk as sdk_mod

    sdk_mod._SHUTDOWN_PROVIDERS.clear()
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False

    host_mem = InMemorySpanExporter()
    host_tp = TracerProvider()
    host_tp.add_span_processor(SimpleSpanProcessor(host_mem))
    trace.set_tracer_provider(host_tp)

    bk_mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="coexist-attrs-test",
        disable_batch=True,
        exporter=bk_mem,
        instrumentors=[],
    )
    try:
        tracer = trace.get_tracer("test.coexist.attrs")
        with bkm_llm_sdk.trace_context(
            session_id="conv-coexist",
            user_id="user-coexist",
            attributes={"tenant.id": "t-coexist"},
            as_baggage=False,
        ):
            with tracer.start_as_current_span("coexist-span"):
                pass
    finally:
        bkm_llm_sdk.shutdown()
        host_tp.shutdown()
        sdk_mod._SHUTDOWN_PROVIDERS.clear()
        trace._TRACER_PROVIDER = None
        trace._TRACER_PROVIDER_SET_ONCE._done = False

    coexist_spans = bk_mem.get_finished_spans()
    assert len(coexist_spans) == 1
    cattrs = coexist_spans[0].attributes or {}
    assert cattrs["gen_ai.conversation.id"] == "conv-coexist"
    assert cattrs["user.id"] == "user-coexist"
    assert cattrs["tenant.id"] == "t-coexist"


def test_capture_content_matches_upstream_otel_enum(monkeypatch) -> None:
    """Manual decorators must match LoongSuite's ContentCapturingMode semantics (e.g. 'true' -> NO_CONTENT)."""
    from bkm_llm_sdk.decorators._state import _should_capture_content

    monkeypatch.delenv("BKMONITOR_LLM_TRACE_CONTENT", raising=False)
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "gen_ai_latest_experimental")
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    for raw_val, expected in (
        ("true", False),
        ("TRUE", False),
        ("NO_CONTENT", False),
        ("EVENT_ONLY", False),
        ("SPAN_ONLY", True),
        ("SPAN_AND_EVENT", True),
    ):
        monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", raw_val)
        assert _should_capture_content() is expected, f"mismatch for {raw_val!r}"


def test_activate_instrumentors_skips_unactivated_on_dependency_conflict() -> None:
    """BaseInstrumentor skipping on missing dependencies must not be reported as activated."""
    from opentelemetry.instrumentation.instrumentor import BaseInstrumentor

    from bkm_llm_sdk import sdk as sdk_mod

    class MissingDepInstrumentor(BaseInstrumentor):
        def instrumentation_dependencies(self):
            return ("nonexistent-pkg-for-bkm-test >= 99.0.0",)

        def _instrument(self, **kwargs):
            pass

        def _uninstrument(self, **kwargs):
            pass

    class ProbeEp:
        name = "probe"

        def load(self):
            return MissingDepInstrumentor

    with patch.object(sdk_mod, "entry_points", return_value=[ProbeEp()]):
        assert sdk_mod._activate_instrumentors() == []
