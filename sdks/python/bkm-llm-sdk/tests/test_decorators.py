"""Unit tests for LoongSuite-backed manual decorators (@agent, @llm, @tool, @embedding, @chain, @task, annotate)."""

from __future__ import annotations

import asyncio
import gc
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk import agent, annotate, chain, embedding, llm, task, tool
from bkm_llm_sdk.decorators import _streams


def _init_mem(**kwargs):
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="dec-test", disable_batch=True, exporter=mem, instrumentors=[], **kwargs)
    return mem


def test_public_decorators_all_has_no_private_symbols() -> None:
    assert not any(name.startswith("_") for name in bkm_llm_sdk.decorators.__all__)
    assert set(bkm_llm_sdk.decorators.__all__) == {"agent", "annotate", "chain", "embedding", "llm", "task", "tool"}


def test_sync_and_async_full_hierarchy_with_loongsuite_handlers() -> None:
    mem = _init_mem()
    try:

        @tool(name="get_weather")
        def fetch_weather(city: str, tool_call_id: str | None = None) -> dict[str, object]:
            return {"city": city, "temp": 26}

        @llm(provider="openai")
        def call_model(messages: list[dict[str, object]], model: str = "gpt-4o-mini") -> dict[str, object]:
            return {
                "id": "chatcmpl-1",
                "model": model,
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "reasoning_content": "Need weather data",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "get_weather", "arguments": '{"city":"Shenzhen"}'},
                                }
                            ],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 45,
                    "prompt_tokens_details": {"cached_tokens": 30},
                    "completion_tokens_details": {"reasoning_tokens": 12},
                },
            }

        @embedding(provider="openai")
        def embed_text(input: str, model: str = "text-embedding-3-small") -> dict[str, object]:
            return {"model": model, "usage": {"prompt_tokens": 18}}

        @task
        def format_reply(text: str) -> str:
            return text.strip()

        @chain(name="weather_pipeline")
        def run_pipeline(query: str) -> str:
            return format_reply(query)

        @agent(name="weather_bot", session_id="sess-1", user_id="alice")
        def run_agent(query: str) -> str:
            call_model(
                [
                    {"role": "system", "content": "You are a weather helper."},
                    {"role": "user", "content": query},
                ],
                model="gpt-4o-mini",
            )
            fetch_weather("Shenzhen", tool_call_id="call_1")
            embed_text(query)
            return run_pipeline(f" {query} -> 26C ")

        assert run_agent("深圳天气") == "深圳天气 -> 26C"
    finally:
        bkm_llm_sdk.shutdown()

    by_op = {s.attributes["gen_ai.operation.name"]: s for s in mem.get_finished_spans()}
    assert set(by_op) == {"invoke_agent", "chat", "execute_tool", "embeddings", "invoke_workflow", "task"}

    ag = by_op["invoke_agent"]
    assert ag.attributes["gen_ai.agent.name"] == "weather_bot"
    assert ag.attributes["gen_ai.conversation.id"] == "sess-1"
    assert ag.attributes["user.id"] == "alice"

    ch = by_op["chat"]
    assert ch.name == "chat gpt-4o-mini"
    assert ch.attributes["gen_ai.request.model"] == "gpt-4o-mini"
    assert ch.attributes["gen_ai.response.model"] == "gpt-4o-mini"
    assert ch.attributes["gen_ai.response.id"] == "chatcmpl-1"
    assert list(ch.attributes["gen_ai.response.finish_reasons"]) == ["tool_call"]
    assert ch.attributes["gen_ai.usage.input_tokens"] == 120
    assert ch.attributes["gen_ai.usage.output_tokens"] == 45
    assert ch.attributes["gen_ai.usage.cache_read.input_tokens"] == 30
    assert ch.attributes["gen_ai.usage.reasoning.output_tokens"] == 12
    assert ch.attributes["gen_ai.agent.name"] == "weather_bot"
    out_msgs = json.loads(ch.attributes["gen_ai.output.messages"])
    assert out_msgs[0]["parts"][0] == {"type": "reasoning", "content": "Need weather data"}
    assert out_msgs[0]["parts"][1]["type"] == "tool_call"
    assert out_msgs[0]["parts"][1]["name"] == "get_weather"

    tl = by_op["execute_tool"]
    assert tl.attributes["gen_ai.tool.name"] == "get_weather"
    assert tl.attributes["gen_ai.tool.call.id"] == "call_1"
    assert "tool_call_id" not in str(tl.attributes["gen_ai.tool.call.arguments"])
    assert "Shenzhen" in str(tl.attributes["gen_ai.tool.call.arguments"])
    assert "26" in str(tl.attributes["gen_ai.tool.call.result"])

    emb = by_op["embeddings"]
    assert emb.name == "embeddings text-embedding-3-small"
    assert emb.attributes["gen_ai.usage.input_tokens"] == 18

    wf = by_op["invoke_workflow"]
    assert wf.attributes["gen_ai.workflow.name"] == "weather_pipeline"


def test_llm_kwargs_model_and_annotate_override() -> None:
    mem = _init_mem()
    try:

        @llm(provider="openai")
        def call_kwargs(**kwargs: object) -> dict[str, object]:
            annotate(
                output_data="custom-override",
                tags={"custom.scene": "qa", "custom.score": 99},
                session_id="sess-annotated",
                user_id="bob",
            )
            return {"raw": "ignored-because-annotated"}

        call_kwargs(model="gpt-4o", messages=[{"role": "user", "content": "hi"}])
    finally:
        bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    assert sp.name == "chat gpt-4o"
    assert sp.attributes["gen_ai.conversation.id"] == "sess-annotated"
    assert sp.attributes["user.id"] == "bob"
    assert sp.attributes["custom.scene"] == "qa"
    assert sp.attributes["custom.score"] == 99
    out_msgs = json.loads(sp.attributes["gen_ai.output.messages"])
    assert out_msgs[0]["parts"][0]["content"] == "custom-override"


def test_streaming_sync_async_and_dual_cm_proxies() -> None:
    mem = _init_mem()
    try:

        class DualStreamCM:
            def __init__(self, chunks: list[object]) -> None:
                self._chunks = chunks
                self.closed = False

            def __enter__(self):
                return iter(self._chunks)

            def __exit__(self, *args):
                self.closed = True
                return False

            async def __aenter__(self):
                async def _agen():
                    for c in self._chunks:
                        yield c

                return _agen()

            async def __aexit__(self, *args):
                self.closed = True
                return False

            def __iter__(self):
                return iter(self._chunks)

            def __aiter__(self):
                async def _agen():
                    for c in self._chunks:
                        yield c

                return _agen()

        chunks = [
            SimpleNamespace(
                id="cmpl-s1",
                model="gpt-4o-mini",
                choices=[
                    SimpleNamespace(
                        finish_reason=None,
                        delta=SimpleNamespace(content=None, reasoning_content="Think.", tool_calls=None),
                    )
                ],
                usage=None,
            ),
            SimpleNamespace(
                id="cmpl-s1",
                model="gpt-4o-mini",
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        delta=SimpleNamespace(content="Hello!", reasoning_content=None, tool_calls=None),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            ),
        ]

        @llm(model="gpt-4o-mini", provider="openai")
        def stream_call(messages: list[dict[str, str]]) -> DualStreamCM:
            return DualStreamCM(chunks)

        with stream_call([{"role": "user", "content": "hi"}]) as s:
            assert len(list(s)) == 2

        async def _run_async() -> None:
            async with stream_call([{"role": "user", "content": "hi"}]) as s:
                got = [c async for c in s]
                assert len(got) == 2

        asyncio.run(_run_async())
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    for sp in spans:
        assert sp.attributes["gen_ai.usage.input_tokens"] == 10
        assert sp.attributes["gen_ai.usage.output_tokens"] == 5
        assert list(sp.attributes["gen_ai.response.finish_reasons"]) == ["stop"]
        assert "gen_ai.response.time_to_first_chunk" in sp.attributes
        out_msgs = json.loads(sp.attributes["gen_ai.output.messages"])
        assert out_msgs[0]["parts"] == [
            {"type": "reasoning", "content": "Think."},
            {"type": "text", "content": "Hello!"},
        ]


def test_sync_and_async_yield_generators_and_close_error() -> None:
    mem = _init_mem()
    try:

        @llm(model="gpt-4o-mini", provider="openai")
        def sync_gen(prompt: str):
            yield "Hel"
            yield "lo"

        @llm(model="gpt-4o-mini", provider="openai")
        async def async_gen(prompt: str):
            yield "Asy"
            yield "nc"

        @agent(name="closing_err_gen")
        def err_on_close():
            try:
                yield "first"
            finally:
                raise RuntimeError("close-boom")

        assert "".join(sync_gen("hi")) == "Hello"

        async def _consume() -> str:
            return "".join([c async for c in async_gen("hi")])

        assert asyncio.run(_consume()) == "Async"

        g = err_on_close()
        assert next(g) == "first"
        with pytest.raises(RuntimeError, match="close-boom"):
            g.close()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 3
    assert json.loads(spans[0].attributes["gen_ai.output.messages"])[0]["parts"][0]["content"] == "Hello"
    assert json.loads(spans[1].attributes["gen_ai.output.messages"])[0]["parts"][0]["content"] == "Async"
    assert spans[2].status.status_code.name == "ERROR"


def test_capture_content_false(monkeypatch) -> None:
    monkeypatch.delenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", raising=False)
    mem = _init_mem(capture_content=False)
    try:

        @tool
        def secret_tool(secret: str, call_id: str | None = None) -> str:
            return f"secret:{secret}"

        @llm(model="gpt-4o-mini", provider="openai")
        def secret_llm(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "model": "gpt-4o-mini",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "classified"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        secret_tool("top-secret", call_id="cid-9")
        secret_llm([{"role": "user", "content": "classified"}])
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert spans[0].attributes["gen_ai.tool.call.id"] == "cid-9"
    assert "gen_ai.tool.call.arguments" not in spans[0].attributes
    assert "gen_ai.tool.call.result" not in spans[0].attributes
    assert "gen_ai.input.messages" not in spans[1].attributes
    assert "gen_ai.output.messages" not in spans[1].attributes
    assert spans[1].attributes["gen_ai.usage.input_tokens"] == 5


def test_stream_truncation() -> None:
    mem = _init_mem(capture_content=True)
    try:
        with patch.object(bkm_llm_sdk.decorators._state, "_max_stream_capture_chars", return_value=5):

            @llm(model="gpt-4o-mini", provider="openai")
            def long_stream(prompt: str):
                yield "1234"
                yield "5678"

            assert "".join(long_stream("hi")) == "12345678"
    finally:
        bkm_llm_sdk.shutdown()

    out_msgs = json.loads(mem.get_finished_spans()[0].attributes["gen_ai.output.messages"])
    assert out_msgs[0]["parts"][0]["content"] == "12345"


def test_http_response_not_proxied_and_abandoned_stream_gc() -> None:
    mem = _init_mem()
    try:

        class FakeHttpResponse:
            status_code = 200

            def iter_content(self):
                yield b"ok"

            def __iter__(self):
                return iter([b"ok"])

            def __next__(self):
                raise StopIteration

        @llm(model="gpt-4o-mini", provider="openai")
        def raw_http(messages: list[dict[str, str]]) -> FakeHttpResponse:
            return FakeHttpResponse()

        @llm(model="gpt-4o-mini", provider="openai")
        def abandoned_stream(messages: list[dict[str, str]]):
            return iter(["chunk-1", "chunk-2"])

        res = raw_http([{"role": "user", "content": "hi"}])
        assert isinstance(res, FakeHttpResponse)

        s = abandoned_stream([{"role": "user", "content": "hi"}])
        assert isinstance(s, _streams._SyncLLMStreamProxy)
        assert next(s) == "chunk-1"
        del s
        gc.collect()
        bkm_llm_sdk.force_flush()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    assert json.loads(spans[1].attributes["gen_ai.output.messages"])[0]["parts"][0]["content"] == "chunk-1"


def test_methods_classmethod_staticmethod_callable_and_error_recording() -> None:
    mem = _init_mem()
    try:

        class Worker:
            @task(name="inst_method")
            def run(self, text: str) -> str:
                return f"ok:{text}"

            @classmethod
            @task(name="cls_method")
            def from_cls(cls, text: str) -> str:
                return f"{cls.__name__}:{text}"

            @staticmethod
            @task(name="static_method")
            def helper(text: str) -> str:
                return f"s:{text}"

        @agent(name="boom_agent")
        async def failing_agent(prompt: str) -> str:
            raise ValueError("agent-failed")

        assert Worker().run("a") == "ok:a"
        assert Worker.from_cls("b") == "Worker:b"
        assert Worker.helper("c") == "s:c"
        with pytest.raises(ValueError, match="agent-failed"):
            asyncio.run(failing_agent("boom"))
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 4
    # self / cls must be stripped from bound input args
    assert "Worker" not in str(spans[0].attributes.get("gen_ai.input.messages", ""))
    assert spans[3].status.status_code.name == "ERROR"
    assert spans[3].attributes["error.type"] == "ValueError"


def test_annotate_outside_span_and_unawaited_coroutine_cleanup() -> None:
    # annotate() outside any span fails open
    annotate(input_data="x", output_data="y", tags={"k": "v"})

    mem = _init_mem()
    try:

        @task(name="returns_coro")
        def make_coro(x: str):
            async def _inner() -> str:
                return f"done:{x}"

            return _inner()

        assert asyncio.run(make_coro("ok")) == "done:ok"

        # Returned coroutine that is awaited vs unawaited does not crash
        coro = make_coro("drop")
        coro.close()
        del coro
        gc.collect()
        bkm_llm_sdk.force_flush()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    # Only check that the awaited coroutine span recorded output cleanly
    assert any(
        "done:ok" in str((s.attributes or {}).get("gen_ai.output.messages", ""))
        for s in spans
    )


def test_trace_context_propagates_to_decorators() -> None:
    mem = _init_mem()
    try:

        @tool
        def ping(val: str) -> str:
            return val

        with bkm_llm_sdk.trace_context(session_id="ctx-sess", user_id="ctx-user", attributes={"tenant.id": "t1"}):
            assert ping("ok") == "ok"
            assert trace.get_current_span() is not None
    finally:
        bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    assert sp.attributes["gen_ai.conversation.id"] == "ctx-sess"
    assert sp.attributes["user.id"] == "ctx-user"
    assert sp.attributes["tenant.id"] == "t1"
    assert time.time() > 0


def test_p0_cyclic_gc_abandoned_agent_generator_does_not_leak_context() -> None:
    """P0-1: Cyclic GC of an abandoned @agent generator must not leave its span attached on the GC thread."""
    mem = _init_mem()
    try:

        @agent(name="abandoned_cyclic_agent")
        def gen_with_cycle():
            holder: list[object] = []
            holder.append(holder)
            yield holder
            yield "never-reached"

        g = gen_with_cycle()
        holder = next(g)
        assert isinstance(holder, list)
        holder.append(g)
        del g, holder
        gc.collect()

        # Current span on this thread must NOT be the abandoned generator's span
        assert not trace.get_current_span().is_recording()
        bkm_llm_sdk.force_flush()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].attributes["gen_ai.agent.name"] == "abandoned_cyclic_agent"


def test_p0_annotate_input_and_user_id_not_overwritten_by_stop() -> None:
    """P0-2: annotate(input_data=..., user_id=...) must survive handler.stop_invoke_agent / stop_llm."""
    mem = _init_mem()
    try:

        @agent(name="a1", user_id="initial-user")
        def run_agent(raw: str) -> str:
            annotate(input_data="OVERRIDDEN-INPUT", output_data="OVERRIDDEN-OUT", user_id="overridden-user")
            return raw.upper()

        assert run_agent("original-input") == "ORIGINAL-INPUT"
    finally:
        bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    in_msgs = json.loads(sp.attributes["gen_ai.input.messages"])
    out_msgs = json.loads(sp.attributes["gen_ai.output.messages"])
    assert in_msgs[0]["parts"][0]["content"] == "OVERRIDDEN-INPUT"
    assert out_msgs[0]["parts"][0]["content"] == "OVERRIDDEN-OUT"
    assert sp.attributes["user.id"] == "overridden-user"


def test_p0_streaming_agent_propagates_agent_name_baggage_to_children() -> None:
    """P0-3: Streaming @agent generator must keep gen_ai.agent.name baggage for child @llm/@tool spans."""
    mem = _init_mem()
    try:

        @llm(model="gpt-4o-mini", provider="openai")
        def child_llm(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "model": "gpt-4o-mini",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }

        @agent(name="streaming_agent")
        def stream_agent(prompt: str):
            child_llm([{"role": "user", "content": prompt}])
            yield "done"

        assert list(stream_agent("hi")) == ["done"]
    finally:
        bkm_llm_sdk.shutdown()

    by_op = {s.attributes["gen_ai.operation.name"]: s for s in mem.get_finished_spans()}
    assert by_op["chat"].attributes["gen_ai.agent.name"] == "streaming_agent"


def test_p1_response_model_backfill_streaming_tool_calls_and_callable_instance(monkeypatch) -> None:
    """P1-1, P1-4, P1-5, P2: experimental-mode parity, model backfill, streaming tool_calls, callable instance."""
    from bkm_llm_sdk.decorators._state import _should_capture_content

    # P1-1: when is_experimental_mode() is False, _should_capture_content() returns False like LoongSuite
    monkeypatch.delenv("BKMONITOR_LLM_TRACE_CONTENT", raising=False)
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY")
    from opentelemetry.util.genai._configuration import is_experimental_mode

    is_experimental_mode.cache_clear()
    assert _should_capture_content() is False

    mem = _init_mem(capture_content=True)
    try:

        @llm(provider="openai")
        def llm_resp_only_model(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "model": "deepseek-chat",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            }

        @embedding(provider="openai")
        def emb_resp_only_model(text: str) -> dict[str, object]:
            return {"model": "text-embedding-3-large", "usage": {"prompt_tokens": 7}}

        @llm(model="gpt-4o-mini", provider="openai")
        def stream_tool_call(messages: list[dict[str, str]]):
            return iter(
                [
                    {
                        "id": "tc-stream-1",
                        "model": "gpt-4o-mini",
                        "choices": [
                            {
                                "finish_reason": None,
                                "delta": {
                                    "tool_calls": [
                                        {"index": 0, "id": "call_9", "function": {"name": "get_weather", "arguments": '{"city":'}}
                                    ]
                                },
                            }
                        ],
                    },
                    {
                        "id": "tc-stream-1",
                        "model": "gpt-4o-mini",
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"SZ"}'}}]},
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 9,
                            "completion_tokens": 4,
                            "completion_tokens_details": {"reasoning_tokens": 2},
                        },
                    },
                ]
            )

        class CallableTask:
            def __call__(self, x: str) -> str:
                return f"called:{x}"

        decorated_callable = task(name="callable_obj")(CallableTask())

        llm_resp_only_model([{"role": "user", "content": "hi"}])
        emb_resp_only_model("hello")
        assert len(list(stream_tool_call([{"role": "user", "content": "sz"}]))) == 2
        assert decorated_callable("ok") == "called:ok"
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert spans[0].name == "chat deepseek-chat"
    assert spans[0].attributes["gen_ai.request.model"] == "deepseek-chat"
    assert spans[1].name == "embeddings text-embedding-3-large"
    assert spans[1].attributes["gen_ai.request.model"] == "text-embedding-3-large"
    assert spans[1].attributes["gen_ai.response.model"] == "text-embedding-3-large"
    assert spans[2].attributes["gen_ai.usage.reasoning.output_tokens"] == 2
    tc_out = json.loads(spans[2].attributes["gen_ai.output.messages"])
    assert tc_out[0]["parts"][0]["name"] == "get_weather"
    assert tc_out[0]["parts"][0]["arguments"] == {"city": "SZ"}
    assert spans[3].name == "task callable_obj"
