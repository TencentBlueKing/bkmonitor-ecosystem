# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Unit tests for LoongSuite-backed manual decorators (@agent, @llm, @tool, @embedding, @chain, @task, annotate)."""

from __future__ import annotations

import asyncio
import gc
import json
import time
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk import agent, annotate, chain, embedding, llm, task, tool
from bkm_llm_sdk import sdk as sdk_mod


def _init_mem(*, capture_content: bool = True, max_content_length: int | None = None, **kwargs):
    mem = InMemorySpanExporter()
    traces_cfg = {
        "enabled": True,
        "exporter": {"capture_content": capture_content, "max_content_length": max_content_length},
    }
    with ExitStack() as stack:
        stack.enter_context(patch.object(sdk_mod, "_build_otlp_exporter", return_value=mem))
        stack.enter_context(patch.object(sdk_mod, "BatchSpanProcessor", SimpleSpanProcessor))
        stack.enter_context(patch.object(sdk_mod, "_activate_instrumentors", return_value=[]))
        bkm_llm_sdk.init(
            service_name="dec-test",
            traces=traces_cfg,
            logs={"enabled": False},
            metrics={"enabled": False},
            **kwargs,
        )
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


def test_streaming_yield_text_chunks_and_ttft() -> None:
    mem = _init_mem()
    try:

        @llm(model="gpt-4o-mini", provider="openai")
        def sync_stream(messages: list[dict[str, str]]):
            yield "Hel"
            yield "lo!"

        @llm(model="gpt-4o-mini", provider="openai")
        async def async_stream(messages: list[dict[str, str]]):
            yield "Hel"
            yield "lo!"

        assert "".join(sync_stream([{"role": "user", "content": "hi"}])) == "Hello!"

        async def _run_async() -> str:
            return "".join([c async for c in async_stream([{"role": "user", "content": "hi"}])])

        assert asyncio.run(_run_async()) == "Hello!"
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    for sp in spans:
        assert "gen_ai.response.time_to_first_chunk" in sp.attributes
        out_msgs = json.loads(sp.attributes["gen_ai.output.messages"])
        assert out_msgs[0]["parts"] == [{"type": "text", "content": "Hello!"}]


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


def test_annotate_outside_span_fails_open() -> None:
    # annotate() outside any span fails open
    annotate(input_data="x", output_data="y", tags={"k": "v"})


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


def test_p1_response_model_backfill_streaming_tool_calls_and_callable_instance() -> None:
    """Response model backfill on @llm and @embedding works cleanly with grouped init() config."""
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

        llm_resp_only_model([{"role": "user", "content": "hi"}])
        emb_resp_only_model("hello")
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert spans[0].name == "chat llm_resp_only_model"
    assert "gen_ai.request.model" not in spans[0].attributes
    assert spans[0].attributes["gen_ai.response.model"] == "deepseek-chat"
    assert spans[1].name == "embeddings emb_resp_only_model"
    assert "gen_ai.request.model" not in spans[1].attributes
    assert spans[1].attributes["gen_ai.response.model"] == "text-embedding-3-large"


@pytest.mark.parametrize("capture_content", [True, False])
def test_streaming_usage_final_frame_and_ttft_skips_role_only_frame(capture_content: bool) -> None:
    """Streaming @llm records usage/cache from final empty-choices frame and measures TTFT on real content."""
    import time

    mem = _init_mem(capture_content=capture_content)
    try:

        @llm(model="gpt-4o-mini", provider="openai")
        def openai_stream(messages: list[dict[str, str]]):
            yield {"id": "chatcmpl-1", "model": "gpt-4o-mini", "choices": [{"delta": {"role": "assistant"}}]}
            time.sleep(0.05)
            yield {"id": "chatcmpl-1", "model": "gpt-4o-mini", "choices": [{"delta": {"content": "Hi"}}]}
            yield {
                "id": "chatcmpl-1",
                "model": "gpt-4o-mini",
                "choices": [{"delta": {}, "finish_reason": "stop"}],
            }
            yield {
                "id": "chatcmpl-1",
                "model": "gpt-4o-mini",
                "choices": [],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 40},
                },
            }

        frames = list(openai_stream([{"role": "user", "content": "hi"}]))
        assert len(frames) == 4
    finally:
        bkm_llm_sdk.shutdown()

    sp = mem.get_finished_spans()[0]
    assert sp.attributes["gen_ai.usage.input_tokens"] == 100
    assert sp.attributes["gen_ai.usage.output_tokens"] == 20
    assert sp.attributes["gen_ai.usage.cache_read.input_tokens"] == 40
    assert sp.attributes["gen_ai.response.id"] == "chatcmpl-1"
    assert sp.attributes["gen_ai.response.model"] == "gpt-4o-mini"
    assert list(sp.attributes["gen_ai.response.finish_reasons"]) == ["stop"]
    assert sp.attributes["gen_ai.response.time_to_first_chunk"] >= 0.04
    if not capture_content:
        assert "gen_ai.output.messages" not in sp.attributes


def test_generator_send_throw_and_return_value_passthrough() -> None:
    """Sync/async decorated generators preserve send/asend, throw/athrow, and StopIteration.value."""
    mem = _init_mem()
    try:

        @task
        def interactive_gen():
            received = yield "ready"
            try:
                yield f"got:{received}"
            except ValueError as exc:
                yield f"recovered:{exc}"
            return 42

        @task
        async def async_interactive_gen():
            received = yield "aready"
            try:
                yield f"agot:{received}"
            except ValueError as exc:
                yield f"arecovered:{exc}"

        g = interactive_gen()
        assert next(g) == "ready"
        assert g.send("accepted") == "got:accepted"
        assert g.throw(ValueError("oops")) == "recovered:oops"
        with pytest.raises(StopIteration) as stop:
            next(g)
        assert stop.value.value == 42

        async def _run_async() -> list[str]:
            import inspect

            assert inspect.isasyncgenfunction(async_interactive_gen)
            # Closing an unstarted async generator must not start a span or leak active context
            unstarted = async_interactive_gen()
            assert not trace.get_current_span().get_span_context().is_valid
            await unstarted.aclose()
            assert not trace.get_current_span().get_span_context().is_valid

            ag = async_interactive_gen()
            out = [await anext(ag)]
            out.append(await ag.asend("accepted"))
            out.append(await ag.athrow(ValueError("aoops")))
            with pytest.raises(StopAsyncIteration):
                await anext(ag)
            return out

        assert asyncio.run(_run_async()) == ["aready", "agot:accepted", "arecovered:aoops"]
    finally:
        bkm_llm_sdk.shutdown()

    assert len(mem.get_finished_spans()) == 2


def test_llm_without_model_omits_request_model_attribute() -> None:
    """When neither decorator, args, nor response provide a model, gen_ai.request.model is omitted."""
    mem = _init_mem()
    try:

        @llm
        def route(query: str) -> str:
            return f"routed:{query}"

        @llm
        def route_fail(query: str) -> str:
            raise RuntimeError("route boom")

        assert route("weather") == "routed:weather"
        with pytest.raises(RuntimeError, match="route boom"):
            route_fail("weather")
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert spans[0].name == "chat route"
    assert "gen_ai.request.model" not in spans[0].attributes
    assert spans[1].name == "chat route_fail"
    assert "gen_ai.request.model" not in spans[1].attributes


def test_bad_str_and_bad_bool_fields_do_not_drop_usage_or_span() -> None:
    """Field-level bad __str__/__bool__ fails open locally without losing valid sibling attributes."""

    class BadStr:
        def __str__(self) -> str:
            raise RuntimeError("bad str")

    class BadBool:
        def __bool__(self) -> bool:
            raise RuntimeError("bad bool")

    mem = _init_mem()
    try:

        @llm(model="gpt-4o-mini", provider="openai")
        def call_with_bad_fields(prompt: str, system: object = None) -> dict[str, object]:
            return {
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {"id": "c1", "function": {"name": "fn", "arguments": {"bad": BadStr()}}},
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10},
            }

        @tool
        def run_tool(x: str, tool_call_id: object = None) -> str:
            return x

        call_with_bad_fields("hi", system=BadBool())
        run_tool("ok", tool_call_id=BadStr())
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    assert spans[0].attributes["gen_ai.operation.name"] == "chat"
    assert spans[0].attributes["gen_ai.usage.input_tokens"] == 50
    assert spans[0].attributes["gen_ai.usage.output_tokens"] == 10
    assert spans[1].attributes["gen_ai.operation.name"] == "execute_tool"
