"""Unit tests for normalizer, 9-param init(), coexistence, metrics/logs, trace_context, and instrumentors."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import threading
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opentelemetry import _logs, baggage, context, metrics, trace
from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk import sdk as sdk_mod
from bkm_llm_sdk._env import _resolve_headers
from bkm_llm_sdk._exporters import _append_http_traces_path
from bkm_llm_sdk._processors import _OtelInternalLogFilter
from bkm_llm_sdk.normalizer import BkGenAiSpanExporter, normalize_attributes


def _init_patched(
    *,
    span_exporter=None,
    metric_reader=None,
    log_exporter=None,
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
        if log_exporter is not None:
            stack.enter_context(patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=log_exporter))
            stack.enter_context(patch.object(sdk_mod, "BatchLogRecordProcessor", SimpleLogRecordProcessor))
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
    assert sdk_mod._DEFAULT_TRACER_PROVIDER is None

    # HTTP path helper
    assert _append_http_traces_path("http://127.0.0.1:4318?token=x") == "http://127.0.0.1:4318/v1/traces?token=x"
    assert _append_http_traces_path("http://127.0.0.1:4318/v1/traces/") == "http://127.0.0.1:4318/v1/traces"

    # Header merging preserves standard OTEL_EXPORTER_OTLP_HEADERS and injects x-bk-token
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-bk-token=env-tok,x-keep=yes")
    assert _resolve_headers(api_key="explicit-tok", headers=None) == {"x-bk-token": "explicit-tok", "x-keep": "yes"}
    assert _resolve_headers(api_key=None, headers=None) is None
    assert _resolve_headers(api_key="tok", headers={"X-Custom": "1"}) == {
        "X-Custom": "1",
        "x-bk-token": "tok",
        "x-keep": "yes",
    }

    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318"}, clear=True):
        _init_patched(span_exporter=mem, service_name="native-app", api_key="tok-1", enable_metrics=False)
        try:
            assert os.environ["OTEL_EXPORTER_OTLP_COMPRESSION"] == "gzip"
            assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "SPAN_ONLY"
            assert "gen_ai_latest_experimental" in os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"]
            with trace.get_tracer("t").start_as_current_span("s") as sp:
                sp.set_attribute("gen_ai.session.id", "s-1")
            assert bkm_llm_sdk.force_flush() is True
        finally:
            bkm_llm_sdk.shutdown()

    finished = mem.get_finished_spans()
    assert len(finished) == 1
    assert finished[0].resource.attributes["service.name"] == "native-app"
    assert finished[0].attributes["gen_ai.conversation.id"] == "s-1"


def test_otel_resource_attributes_service_name_preserved() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {"OTEL_RESOURCE_ATTRIBUTES": "service.name=from-res-attrs,env=prod"}, clear=True):
        _init_patched(span_exporter=mem, enable_metrics=False)
        try:
            with trace.get_tracer("t").start_as_current_span("s"):
                pass
        finally:
            bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    assert sp.resource.attributes["service.name"] == "from-res-attrs"
    assert sp.resource.attributes["env"] == "prod"


def test_coexistence_with_host_tracer_provider_shutdown_and_reinit() -> None:
    host_mem = InMemorySpanExporter()
    host_tp = TracerProvider()
    host_tp.add_span_processor(SimpleSpanProcessor(host_mem))
    trace.set_tracer_provider(host_tp)

    sdk_mem1 = InMemorySpanExporter()
    _init_patched(span_exporter=sdk_mem1, service_name="ignored-host", enable_metrics=False)
    try:
        with trace.get_tracer("coexist").start_as_current_span("span-1"):
            pass
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    # Host provider remains usable after SDK shutdown
    with trace.get_tracer("coexist").start_as_current_span("host-only"):
        pass

    # Re-init attaches cleanly to the same swappable slot
    sdk_mem2 = InMemorySpanExporter()
    _init_patched(span_exporter=sdk_mem2, enable_metrics=False)
    try:
        with trace.get_tracer("coexist").start_as_current_span("span-2"):
            pass
    finally:
        bkm_llm_sdk.shutdown()
        host_tp.shutdown()

    assert [s.name for s in sdk_mem1.get_finished_spans()] == ["span-1"]
    assert [s.name for s in sdk_mem2.get_finished_spans()] == ["span-2"]
    assert [s.name for s in host_mem.get_finished_spans()] == ["span-1", "host-only", "span-2"]


def test_reinit_after_shutdown_and_noop_provider_leak_zero_threads() -> None:
    mem = InMemorySpanExporter()
    _init_patched(span_exporter=mem, service_name="once", enable_metrics=False)
    bkm_llm_sdk.shutdown()

    before = {t.ident for t in threading.enumerate()}
    assert bkm_llm_sdk.init(service_name="twice", enable_metrics=False) == []
    after = {t.ident for t in threading.enumerate()}
    assert after - before == set()


def test_metrics_and_logs_setup_otlp_endpoint_strip_and_host_coexistence() -> None:
    with patch.dict(os.environ, {}, clear=True):
        with patch.object(sdk_mod, "_activate_instrumentors", return_value=[]):
            bkm_llm_sdk.init(
                service_name="prod-app",
                endpoint="http://127.0.0.1:4318/v1/traces",
                api_key="tok-m",
                enable_metrics=True,
                enable_logs=True,
            )
        try:
            mp = metrics.get_meter_provider()
            assert isinstance(mp, MeterProvider)
            reader = mp._metric_readers[0]  # type: ignore[attr-defined]
            assert isinstance(reader, PeriodicExportingMetricReader)
            m_exp = reader._exporter
            assert m_exp._endpoint == "http://127.0.0.1:4318/v1/metrics"  # type: ignore[attr-defined]
            assert m_exp._client._headers.get("x-bk-token") == "tok-m"  # type: ignore[attr-defined]

            lp = _logs.get_logger_provider()
            assert isinstance(lp, LoggerProvider)
        finally:
            bkm_llm_sdk.shutdown()


def test_logs_warning_free_and_internal_log_filter() -> None:
    flt = _OtelInternalLogFilter()
    assert flt.filter(logging.LogRecord("app.biz", logging.INFO, "", 0, "ok", (), None)) is True
    assert flt.filter(logging.LogRecord("opentelemetry.exporter", logging.WARNING, "", 0, "drop", (), None)) is False
    assert flt.filter(logging.LogRecord("bkm_llm_sdk.sdk", logging.INFO, "", 0, "drop", (), None)) is False

    tok = context.attach(context.set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
    try:
        assert flt.filter(logging.LogRecord("app.biz", logging.INFO, "", 0, "suppressed", (), None)) is False
    finally:
        context.detach(tok)

    mem_spans = InMemorySpanExporter()
    mem_logs = InMemoryLogRecordExporter()
    mem_metrics = InMemoryMetricReader()
    _init_patched(
        span_exporter=mem_spans,
        metric_reader=mem_metrics,
        log_exporter=mem_logs,
        service_name="logs-app",
        enable_metrics=True,
        enable_logs=True,
    )
    try:
        biz_logger = logging.getLogger("biz.service")
        biz_logger.setLevel(logging.INFO)
        biz_logger.info("hello-otel-log")
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    assert any("hello-otel-log" in str(r.log_record.body) for r in mem_logs.get_finished_logs())


def test_logs_and_metrics_exporter_cleanup_on_processor_errors() -> None:
    closed: list[str] = []

    class FakeExporter:
        def __init__(self, label: str) -> None:
            self.label = label

        def shutdown(self) -> None:
            closed.append(self.label)

    with (
        patch.object(sdk_mod, "_activate_instrumentors", return_value=[]),
        patch.object(sdk_mod, "_build_otlp_exporter", return_value=InMemorySpanExporter()),
        patch.object(sdk_mod, "BatchSpanProcessor", SimpleSpanProcessor),
        patch.object(sdk_mod, "_build_otlp_metric_exporter", return_value=FakeExporter("metric")),
        patch.object(sdk_mod, "_build_otlp_log_exporter", return_value=FakeExporter("log")),
        patch.object(sdk_mod, "PeriodicExportingMetricReader", side_effect=RuntimeError("reader boom")),
        patch.object(sdk_mod, "BatchLogRecordProcessor", side_effect=RuntimeError("blrp boom")),
    ):
        bkm_llm_sdk.init(service_name="cleanup-test", enable_metrics=True, enable_logs=True)
        bkm_llm_sdk.shutdown()

    assert closed == ["metric", "log"]


def test_trace_context_sync_async_nesting_and_custom_attributes() -> None:
    mem = InMemorySpanExporter()
    _init_patched(span_exporter=mem, service_name="ctx-test", enable_metrics=False)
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


def test_capture_content_matches_upstream_otel_enum(monkeypatch) -> None:
    """Manual decorators must match LoongSuite's ContentCapturingMode semantics (e.g. 'true' -> NO_CONTENT)."""
    from bkm_llm_sdk.decorators._state import _should_capture_content

    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "gen_ai_latest_experimental")
    from opentelemetry.util.genai._configuration import is_experimental_mode

    is_experimental_mode.cache_clear()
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
        SimpleNamespace(name="probe", load=lambda: MissingDepInst),
        SimpleNamespace(name="langchain", load=lambda: GoodInst),
    ]
    with (
        patch.object(sdk_mod, "entry_points", return_value=eps),
        patch.object(sdk_mod, "_has_native_google_adk_otel", return_value=True),
    ):
        assert sdk_mod._activate_instrumentors() == ["langchain"]


def test_normalizer_fail_open_on_broken_span() -> None:
    inner = InMemorySpanExporter()
    wrapped = BkGenAiSpanExporter(inner)
    broken = SimpleNamespace(attributes=None, name="broken")
    assert wrapped.export([broken]) is not None  # type: ignore[list-item]
