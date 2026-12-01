"""Tests for hand-rolled Agent decorators (`@agent`, `@tool`, `@llm`, `@task`, `annotate`)."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import bkm_llm_sdk
from bkm_llm_sdk.decorators import agent, annotate, chain, embedding, llm, task, tool


def test_react_loop_decorators_and_baggage_propagation() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="hand-rolled-react-agent",
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )

    try:

        @tool
        def get_weather(city: str) -> dict[str, object]:
            return {"city": city, "condition": "晴", "temperature_c": 24}

        @llm(model="deepseek-flash", provider="openai")
        def call_model(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "id": "resp-1",
                "model": "deepseek-flash",
                "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": "查一下"}}],
                "usage": {
                    "prompt_tokens": 1200,
                    "completion_tokens": 30,
                    "total_tokens": 1230,
                    "prompt_tokens_details": {"cached_tokens": 1024},
                },
            }

        @task
        def postprocess(raw: str) -> str:
            annotate(tags={"custom.stage": "post"})
            return raw.upper()

        @agent(name="weather_react", session_id="conv-react-1")
        def run_react(query: str) -> str:
            resp = call_model([{"role": "user", "content": query}])
            weather = get_weather("深圳")
            return postprocess(f"{resp['id']}:{weather['condition']}")

        out = run_react("深圳天气如何")
        assert out == "RESP-1:晴"
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    names = {s.name: s for s in spans}
    assert set(names.keys()) == {
        "invoke_agent weather_react",
        "chat deepseek-flash",
        "execute_tool get_weather",
        "task postprocess",
    }

    root = names["invoke_agent weather_react"]
    chat_span = names["chat deepseek-flash"]
    tool_span = names["execute_tool get_weather"]
    task_span = names["task postprocess"]

    assert root.parent is None
    assert chat_span.parent.span_id == root.context.span_id
    assert tool_span.parent.span_id == root.context.span_id
    assert task_span.parent.span_id == root.context.span_id

    # Baggage propagation from @agent(session_id="conv-react-1") to all child spans
    for span in (root, chat_span, tool_span, task_span):
        assert dict(span.attributes or {}).get("gen_ai.conversation.id") == "conv-react-1"

    root_attrs = dict(root.attributes or {})
    assert json.loads(root_attrs["gen_ai.input.messages"]) == [
        {"role": "user", "parts": [{"type": "text", "content": "深圳天气如何"}]}
    ]

    chat_attrs = dict(chat_span.attributes or {})
    assert chat_attrs["gen_ai.operation.name"] == "chat"
    assert chat_attrs["gen_ai.usage.input_tokens"] == 1200
    assert chat_attrs["gen_ai.usage.output_tokens"] == 30
    assert chat_attrs["gen_ai.usage.cache_read.input_tokens"] == 1024
    assert list(chat_attrs["gen_ai.response.finish_reasons"]) == ["tool_call"]

    in_msgs = json.loads(chat_attrs["gen_ai.input.messages"])
    assert in_msgs == [{"role": "user", "parts": [{"type": "text", "content": "深圳天气如何"}]}]

    tool_attrs = dict(tool_span.attributes or {})
    assert tool_attrs["gen_ai.tool.name"] == "get_weather"
    assert json.loads(tool_attrs["gen_ai.tool.call.arguments"]) == {"city": "深圳"}

    task_attrs = dict(task_span.attributes or {})
    assert task_attrs["custom.stage"] == "post"


def test_llm_tool_calls_runtime_model_and_extra_usage() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="tool-call-test", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        @llm(provider="openai")
        def call_openai(messages: list[dict[str, object]], model: str = "gpt-4o-mini") -> object:
            return SimpleNamespace(
                id="resp-tc",
                model=model,
                choices=[
                    SimpleNamespace(
                        finish_reason="tool_calls",
                        message=SimpleNamespace(
                            role="assistant",
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="call_1",
                                    function=SimpleNamespace(name="get_weather", arguments='{"city":"北京"}'),
                                )
                            ],
                        ),
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=20,
                    total_tokens=120,
                    cache_creation_input_tokens=40,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=50),
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=8),
                ),
            )

        call_openai(messages=[{"role": "user", "content": "查北京天气"}], model="gpt-4o-mini")
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    span = spans[0]
    assert span.name == "chat gpt-4o-mini"
    attrs = dict(span.attributes or {})
    assert attrs["gen_ai.usage.cache_write.input_tokens"] == 40
    assert attrs["gen_ai.usage.reasoning.output_tokens"] == 8
    out_msgs = json.loads(attrs["gen_ai.output.messages"])
    assert out_msgs == [
        {
            "role": "assistant",
            "parts": [{"type": "tool_call", "id": "call_1", "name": "get_weather", "arguments": '{"city":"北京"}'}],
            "finish_reason": "tool_call",
        }
    ]


def test_annotate_preserves_custom_output_and_strips_self_cls() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="method-test", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        class WeatherService:
            @tool(name="fetch_weather")
            def fetch(self, city: str) -> str:
                annotate(input_data={"custom_city": city}, output_data="sunny-annotated", tags={"k": "v"})
                return "raw-ignored-for-output"

            @classmethod
            @task(name="cls_step")
            def prepare(cls, target: str) -> str:
                return f"prep:{target}"

        svc = WeatherService()
        assert svc.fetch("上海") == "raw-ignored-for-output"
        assert WeatherService.prepare("杭州") == "prep:杭州"
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    fetch_attrs = dict(spans["execute_tool fetch_weather"].attributes or {})
    assert "self" not in fetch_attrs["gen_ai.tool.call.arguments"]
    assert "sunny-annotated" in fetch_attrs["gen_ai.output.messages"]
    assert "gen_ai.tool.call.result" not in fetch_attrs
    assert fetch_attrs["k"] == "v"

    prep_attrs = dict(spans["task cls_step"].attributes or {})
    assert "cls" not in prep_attrs["gen_ai.input.messages"]


def test_sync_and_async_generators_and_errors() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-test", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        @task(name="sync_stream")
        def gen_tokens() -> object:
            yield "你"
            yield "好"

        @chain(name="async_stream_fail")
        async def async_gen_fail() -> object:
            yield "part1"
            raise ValueError("stream interrupted")

        assert list(gen_tokens()) == ["你", "好"]

        async def consume() -> None:
            with pytest.raises(ValueError, match="stream interrupted"):
                async for _ in async_gen_fail():
                    pass

        asyncio.run(consume())
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    sync_attrs = dict(spans["task sync_stream"].attributes or {})
    assert json.loads(sync_attrs["gen_ai.output.messages"])[0]["parts"][0]["content"] == "你好"

    err_span = spans["invoke_workflow async_stream_fail"]
    assert err_span.status.status_code.name == "ERROR"
    assert dict(err_span.attributes or {})["error.type"] == "ValueError"


def test_llm_stream_proxy_records_ttfc_and_usage() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="stream-proxy-test", disable_batch=True, exporter=mem, instrumentors=[])

    class FakeStream:
        def __init__(self) -> None:
            self._items = iter(
                [
                    SimpleNamespace(
                        id="chatcmpl-1",
                        model="deepseek-flash",
                        choices=[
                            SimpleNamespace(
                                index=0, delta=SimpleNamespace(content="今", tool_calls=None), finish_reason=None
                            )
                        ],
                        usage=None,
                    ),
                    SimpleNamespace(
                        id="chatcmpl-1",
                        model="deepseek-flash",
                        choices=[
                            SimpleNamespace(
                                index=0, delta=SimpleNamespace(content="天晴", tool_calls=None), finish_reason="stop"
                            )
                        ],
                        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5, total_tokens=25),
                    ),
                ]
            )

        def __iter__(self) -> FakeStream:
            return self

        def __next__(self) -> object:
            return next(self._items)

    try:

        @llm(model="deepseek-flash", provider="openai")
        def call_stream(messages: list[dict[str, str]]) -> FakeStream:
            return FakeStream()

        chunks = list(call_stream([{"role": "user", "content": "hi"}]))
        assert len(chunks) == 2
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    attrs = dict(spans[0].attributes or {})
    assert attrs["gen_ai.response.time_to_first_chunk"] >= 0.0
    assert attrs["gen_ai.usage.input_tokens"] == 20
    assert attrs["gen_ai.usage.output_tokens"] == 5
    out_msgs = json.loads(attrs["gen_ai.output.messages"])
    assert out_msgs == [
        {"role": "assistant", "parts": [{"type": "text", "content": "今天晴"}], "finish_reason": "stop"}
    ]


def test_async_decorators_and_error_recording() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="async-agent",
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )

    try:

        @embedding(model="text-embedding-3-small", provider="openai")
        async def embed_text(input: str) -> dict[str, object]:
            return {"model": "text-embedding-3-small", "usage": {"prompt_tokens": 12, "total_tokens": 12}}

        @chain(name="rag_flow")
        async def run_chain(q: str) -> None:
            await embed_text(q)
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(run_chain("hello"))
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    assert "embeddings text-embedding-3-small" in spans
    assert "invoke_workflow rag_flow" in spans
    err_span = spans["invoke_workflow rag_flow"]
    assert err_span.status.status_code.name == "ERROR"
    assert dict(err_span.attributes or {})["error.type"] == "RuntimeError"


def test_capture_content_false_overrides_env_and_suppresses_decorators() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(
        os.environ,
        {"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "SPAN_ONLY"},
        clear=True,
    ):
        bkm_llm_sdk.init(
            app_name="no-content-test",
            capture_content=False,
            disable_batch=True,
            exporter=mem,
            instrumentors=[],
        )
        assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "NO_CONTENT"

        @tool
        def secret_tool(secret: str) -> str:
            return f"secret:{secret}"

        secret_tool("token-123")
        bkm_llm_sdk.shutdown()

    attrs = dict(mem.get_finished_spans()[0].attributes or {})
    assert "gen_ai.tool.call.arguments" not in attrs
    assert "gen_ai.tool.call.result" not in attrs

    with patch.dict(os.environ, {"BKMONITOR_LLM_TRACE_CONTENT": "false"}, clear=True):
        assert bkm_llm_sdk.decorators._should_capture_content() is False


def _tool_attrs(mem: InMemorySpanExporter) -> dict[str, dict[str, object]]:
    return {s.name: dict(s.attributes or {}) for s in mem.get_finished_spans()}


def test_tool_call_id_extracted_from_runtime_args_and_stripped_from_arguments() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="tool-call-id", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        @tool
        def get_weather(city: str, tool_call_id: str | None = None) -> str:
            return city

        @tool
        def lookup(query: str, call_id: str = "") -> str:
            return query

        @tool
        def both(q: str, call_id: str | None = None, tool_call_id: str | None = None) -> str:
            return q

        @tool
        def fallback(q: str, tool_call_id: str = "", call_id: str | None = None) -> str:
            return q

        @tool
        def no_id(city: str) -> str:
            return city

        @tool
        def empty_id(city: str, tool_call_id: str | None = None) -> str:
            return city

        class Toolbox:
            @tool
            def method(self, x: int, tool_call_id: str) -> int:
                return x

            @tool
            def gen(self, n: int, *, call_id: int) -> object:
                yield from range(n)

        assert get_weather("深圳", tool_call_id="call-1") == "深圳"
        lookup("q1", "call-2")
        both("q", call_id="alias", tool_call_id="primary")
        fallback("q", call_id="from-alias")
        no_id("北京")
        empty_id("广州")
        Toolbox().method(1, "call-m")
        assert list(Toolbox().gen(2, call_id=42)) == [0, 1]
    finally:
        bkm_llm_sdk.shutdown()

    attrs = _tool_attrs(mem)

    w = attrs["execute_tool get_weather"]
    assert w["gen_ai.tool.call.id"] == "call-1"
    assert json.loads(w["gen_ai.tool.call.arguments"]) == {"city": "深圳"}

    lk = attrs["execute_tool lookup"]
    assert lk["gen_ai.tool.call.id"] == "call-2"
    assert json.loads(lk["gen_ai.tool.call.arguments"]) == {"query": "q1"}

    b = attrs["execute_tool both"]
    assert b["gen_ai.tool.call.id"] == "primary"
    assert json.loads(b["gen_ai.tool.call.arguments"]) == {"q": "q"}

    fb = attrs["execute_tool fallback"]
    assert fb["gen_ai.tool.call.id"] == "from-alias"
    assert json.loads(fb["gen_ai.tool.call.arguments"]) == {"q": "q"}

    n = attrs["execute_tool no_id"]
    assert "gen_ai.tool.call.id" not in n
    assert json.loads(n["gen_ai.tool.call.arguments"]) == {"city": "北京"}

    e = attrs["execute_tool empty_id"]
    assert "gen_ai.tool.call.id" not in e
    assert json.loads(e["gen_ai.tool.call.arguments"]) == {"city": "广州"}

    m = attrs["execute_tool method"]
    assert m["gen_ai.tool.call.id"] == "call-m"
    assert json.loads(m["gen_ai.tool.call.arguments"]) == {"x": 1}

    g = attrs["execute_tool gen"]
    assert g["gen_ai.tool.call.id"] == "42"
    assert json.loads(g["gen_ai.tool.call.arguments"]) == {"n": 2}


def test_tool_call_id_written_when_content_capture_disabled() -> None:
    mem = InMemorySpanExporter()
    with patch.dict(os.environ, {"BKMONITOR_LLM_TRACE_CONTENT": "false"}, clear=True):
        bkm_llm_sdk.init(
            app_name="tool-call-id-no-content",
            capture_content=False,
            disable_batch=True,
            exporter=mem,
            instrumentors=[],
        )
        try:

            @tool
            def secret_tool(secret: str, tool_call_id: str) -> str:
                return f"secret:{secret}"

            @tool
            def plain_tool(secret: str) -> str:
                return secret

            secret_tool("token-123", tool_call_id="call-1")
            plain_tool("x")
        finally:
            bkm_llm_sdk.shutdown()

    attrs = _tool_attrs(mem)
    s = attrs["execute_tool secret_tool"]
    assert s["gen_ai.tool.call.id"] == "call-1"
    assert "gen_ai.tool.call.arguments" not in s
    assert "gen_ai.tool.call.result" not in s
    assert "gen_ai.tool.call.id" not in attrs["execute_tool plain_tool"]


def test_async_tool_call_id_and_annotate_override() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="async-tool-call-id", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        @tool
        async def search(query: str, tool_call_id: str | None = None) -> list[str]:
            await asyncio.sleep(0)
            return [query]

        @tool
        async def manual(query: str) -> str:
            annotate(tags={"gen_ai.tool.call.id": "call-manual"})
            return query

        assert asyncio.run(search("otel", tool_call_id="call-async")) == ["otel"]
        asyncio.run(manual("x"))
    finally:
        bkm_llm_sdk.shutdown()

    attrs = _tool_attrs(mem)
    s = attrs["execute_tool search"]
    assert s["gen_ai.tool.call.id"] == "call-async"
    assert json.loads(s["gen_ai.tool.call.arguments"]) == {"query": "otel"}
    assert attrs["execute_tool manual"]["gen_ai.tool.call.id"] == "call-manual"


def test_pydantic_iterable_model_not_treated_as_stream() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="dto-test", disable_batch=True, exporter=mem, instrumentors=[])

    class FakePydanticDto:
        model = "custom-model"
        id = "dto-1"
        usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=4)

        def model_dump(self) -> dict[str, str]:
            return {"model": self.model}

        def __iter__(self):
            yield ("model", self.model)

    try:

        @llm(provider="anthropic")
        def call_custom(messages: list[dict[str, str]]) -> FakePydanticDto:
            return FakePydanticDto()

        res = call_custom([{"role": "user", "content": "hi"}])
        assert isinstance(res, FakePydanticDto)
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 1
    attrs = dict(spans[0].attributes or {})
    assert attrs["gen_ai.usage.input_tokens"] == 14
    assert attrs["gen_ai.usage.output_tokens"] == 5
    assert attrs["gen_ai.usage.cache_read.input_tokens"] == 4


def test_generator_context_isolation_and_early_break_not_error() -> None:
    from opentelemetry import trace

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-ctx-test", disable_batch=True, exporter=mem, instrumentors=[])

    try:

        @task(name="chunk_producer")
        def produce_chunks() -> object:
            yield "a"
            yield "b"
            yield "c"

        tracer = trace.get_tracer("caller")
        gen = produce_chunks()
        for chunk in gen:
            with tracer.start_as_current_span("caller_work"):
                pass
            if chunk == "a":
                break
        gen.close()

        @chain(name="async_producer")
        async def async_produce() -> object:
            yield "x"
            yield "y"

        async def run_early_break() -> None:
            agen = async_produce()
            async for item in agen:
                if item == "x":
                    break
            await agen.aclose()

        asyncio.run(run_early_break())
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    assert spans["caller_work"].parent is None
    assert spans["task chunk_producer"].status.status_code.name != "ERROR"
    assert spans["invoke_workflow async_producer"].status.status_code.name != "ERROR"


def test_fail_open_when_return_object_raises_on_getattr() -> None:
    class RaisingProxy:
        def __init__(self, payload: str) -> None:
            self.payload = payload

        def __getattr__(self, name: str) -> object:
            raise RuntimeError(f"proxy does not support {name!r}")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="fail-open-proxy", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def sync_call() -> RaisingProxy:
            return RaisingProxy("ok")

        @llm(model="gpt-4o", provider="openai")
        async def async_call() -> RaisingProxy:
            return RaisingProxy("async-ok")

        res_sync = sync_call()
        res_async = asyncio.run(async_call())
    finally:
        bkm_llm_sdk.shutdown()

    assert res_sync.payload == "ok"
    assert res_async.payload == "async-ok"
    spans = mem.get_finished_spans()
    assert len(spans) == 2
    assert all(s.status.status_code.name != "ERROR" for s in spans)


def test_fail_open_when_generator_chunk_str_raises() -> None:
    class BadStrItem:
        def __init__(self, item_id: int) -> None:
            self.item_id = item_id

        def __str__(self) -> str:
            raise RuntimeError("boom inside __str__")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="fail-open-gen", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @task(name="sync_items")
        def gen_sync():
            yield BadStrItem(1)
            yield BadStrItem(2)

        @task(name="async_items")
        async def gen_async():
            yield BadStrItem(3)
            yield BadStrItem(4)

        async def collect_async() -> list[int]:
            return [item.item_id async for item in gen_async()]

        assert [item.item_id for item in gen_sync()] == [1, 2]
        assert asyncio.run(collect_async()) == [3, 4]
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    assert "task sync_items" in spans
    assert "task async_items" in spans


def test_fail_open_when_span_creation_or_end_fails() -> None:
    from opentelemetry import trace

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="fail-open-otel", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @tool
        def add_sync(a: int, b: int) -> int:
            return a + b

        @tool
        async def add_async(a: int, b: int) -> int:
            return a + b

        # 1. Fail during enter (trace.get_tracer raises)
        with patch.object(trace, "get_tracer", side_effect=RuntimeError("tracer boom")):
            assert add_sync(2, 3) == 5
            assert asyncio.run(add_async(4, 5)) == 9

        # 2. Fail during span.end()
        real_tracer = trace.get_tracer("bkm_llm_sdk.decorators")

        class FailingEndTracer:
            def start_span(self, *args, **kwargs):
                span = real_tracer.start_span(*args, **kwargs)
                span.end = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("end boom"))  # type: ignore[method-assign]
                return span

        with patch.object(trace, "get_tracer", return_value=FailingEndTracer()):
            assert add_sync(10, 20) == 30
            assert asyncio.run(add_async(30, 40)) == 70
    finally:
        bkm_llm_sdk.shutdown()


def test_annotate_broken_span_fails_open() -> None:
    class BrokenSpan:
        def __bool__(self) -> bool:
            raise RuntimeError("broken __bool__")

        def is_recording(self) -> bool:
            raise RuntimeError("broken is_recording")

    annotate(span=BrokenSpan(), input_data="x", output_data="y", tags={"k": "v"})  # type: ignore[arg-type]


def test_dual_protocol_stream_prefers_caller_mode() -> None:
    class DualStream:
        def __init__(self) -> None:
            self._items = [
                SimpleNamespace(
                    id="dual-1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason=None, delta=SimpleNamespace(content="hi", tool_calls=None)
                        )
                    ],
                    usage=None,
                ),
                SimpleNamespace(
                    id="dual-1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason="stop", delta=SimpleNamespace(content="!", tool_calls=None)
                        )
                    ],
                    usage={"prompt_tokens": 3, "completion_tokens": 2},
                ),
            ]
            self._idx = 0

        def __iter__(self) -> DualStream:
            return self

        def __next__(self) -> object:
            if self._idx >= len(self._items):
                raise StopIteration
            item = self._items[self._idx]
            self._idx += 1
            return item

        def __aiter__(self) -> DualStream:
            return self

        async def __anext__(self) -> object:
            if self._idx >= len(self._items):
                raise StopAsyncIteration
            item = self._items[self._idx]
            self._idx += 1
            return item

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="dual-stream", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def call_sync() -> DualStream:
            return DualStream()

        @llm(model="gpt-4o", provider="openai")
        async def call_async() -> DualStream:
            return DualStream()

        sync_chunks = [c.choices[0].delta.content for c in call_sync()]  # type: ignore[attr-defined]
        assert sync_chunks == ["hi", "!"]

        async def collect_async() -> list[str]:
            stream = await call_async()
            return [c.choices[0].delta.content async for c in stream]  # type: ignore[attr-defined]

        assert asyncio.run(collect_async()) == ["hi", "!"]
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    for s in spans:
        attrs = dict(s.attributes or {})
        assert "gen_ai.response.time_to_first_chunk" in attrs
        assert attrs["gen_ai.usage.input_tokens"] == 3
        assert json.loads(str(attrs["gen_ai.output.messages"]))[0]["parts"][0]["content"] == "hi!"


def test_stream_proxy_enter_iter_error_and_raising_getattr() -> None:
    class EnterErrorStream:
        def __iter__(self):
            return iter(())

        def __next__(self):
            raise StopIteration

        def __enter__(self):
            raise RuntimeError("enter failed")

        def __exit__(self, *args):
            return False

    class IterErrorStream:
        def __iter__(self):
            raise RuntimeError("iter failed")

        def __next__(self):
            raise StopIteration

    class WrapperWithInnerStream:
        def __init__(self) -> None:
            self.exited = False
            self._inner = iter(
                [
                    SimpleNamespace(
                        id="inner-1",
                        model="gpt-4o",
                        choices=[
                            SimpleNamespace(
                                index=0, finish_reason="stop", delta=SimpleNamespace(content="ok", tool_calls=None)
                            )
                        ],
                        usage=None,
                    )
                ]
            )

        def __iter__(self):
            return iter(())

        def __next__(self):
            raise StopIteration

        def __enter__(self):
            return self._inner

        def __exit__(self, *args):
            self.exited = True
            return False

    class WeirdGetattrStream:
        def __init__(self) -> None:
            self._inner = iter(
                [
                    SimpleNamespace(
                        id="weird-1",
                        model="gpt-4o",
                        choices=[
                            SimpleNamespace(
                                index=0, finish_reason="stop", delta=SimpleNamespace(content="yo", tool_calls=None)
                            )
                        ],
                        usage=None,
                    )
                ]
            )

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._inner)

        def __getattr__(self, name: str):
            raise RuntimeError(f"bad attr {name}")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="proxy-edge", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def make_stream(obj):
            return obj

        with pytest.raises(RuntimeError, match="enter failed"):
            with make_stream(EnterErrorStream()):
                pass

        with pytest.raises(RuntimeError, match="iter failed"):
            next(make_stream(IterErrorStream()))

        cm = WrapperWithInnerStream()
        with make_stream(cm) as s:
            got = [c.choices[0].delta.content for c in s]
        assert got == ["ok"]
        assert cm.exited is True

        weird = make_stream(WeirdGetattrStream())
        assert [c.choices[0].delta.content for c in weird] == ["yo"]
        weird.close()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 4
    assert spans[0].status.status_code.name == "ERROR"
    assert spans[1].status.status_code.name == "ERROR"
    assert spans[2].status.status_code.name != "ERROR"
    assert json.loads(str((spans[2].attributes or {})["gen_ai.output.messages"]))[0]["parts"][0]["content"] == "ok"
    assert spans[3].status.status_code.name != "ERROR"


def test_generator_error_during_close_records_error() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-close-err", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @task(name="sync_close_err")
        def sync_gen():
            try:
                yield "one"
                yield "two"
            finally:
                raise RuntimeError("cleanup boom")

        @task(name="async_close_err")
        async def async_gen():
            try:
                yield "one"
                yield "two"
            finally:
                raise RuntimeError("async cleanup boom")

        g = sync_gen()
        assert next(g) == "one"
        with pytest.raises(RuntimeError, match="cleanup boom"):
            g.close()

        async def run_async() -> None:
            ag = async_gen()
            assert await ag.__anext__() == "one"
            with pytest.raises(RuntimeError, match="async cleanup boom"):
                await ag.aclose()

        asyncio.run(run_async())
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    assert spans["task sync_close_err"].status.status_code.name == "ERROR"
    assert spans["task async_close_err"].status.status_code.name == "ERROR"


def test_generator_call_arg_error_records_error_and_ends_span() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-bad-args", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @task(name="sync_need_x")
        def sync_gen(x: int):
            yield x

        @task(name="async_need_x")
        async def async_gen(x: int):
            yield x

        with pytest.raises(TypeError):
            next(sync_gen())  # type: ignore[call-arg]

        async def call_bad_async() -> None:
            await async_gen().__anext__()  # type: ignore[call-arg]

        with pytest.raises(TypeError):
            asyncio.run(call_bad_async())
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2
    assert all(s.status.status_code.name == "ERROR" for s in spans)


def test_generator_interrupted_by_throw_or_cancel_closes_inner_generator() -> None:
    sync_closed = False
    async_closed = False

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-throw-close", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @task(name="sync_res_gen")
        def sync_gen():
            nonlocal sync_closed
            try:
                yield "chunk-1"
                yield "chunk-2"
            finally:
                sync_closed = True

        @task(name="async_res_gen")
        async def async_gen():
            nonlocal async_closed
            try:
                yield "chunk-1"
                yield "chunk-2"
            finally:
                async_closed = True

        g = sync_gen()
        assert next(g) == "chunk-1"
        with pytest.raises(RuntimeError, match="abort"):
            g.throw(RuntimeError("abort"))
        assert sync_closed is True

        async def run_cancel() -> None:
            ag = async_gen()
            assert await ag.__anext__() == "chunk-1"
            with pytest.raises(asyncio.CancelledError):
                await ag.athrow(asyncio.CancelledError("cancel"))

        asyncio.run(run_cancel())
        assert async_closed is True
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}
    assert spans["task sync_res_gen"].status.status_code.name == "ERROR"
    assert spans["task async_res_gen"].status.status_code.name == "ERROR"


def test_llm_decorator_on_sync_and_async_yield_generators() -> None:
    def make_chunks():
        return [
            SimpleNamespace(
                id="chatcmpl-gen-1",
                model="gpt-4o-2024",
                choices=[
                    SimpleNamespace(
                        index=0,
                        finish_reason=None,
                        delta=SimpleNamespace(
                            content="Checking ",
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id="call_1",
                                    function=SimpleNamespace(name="get_weather", arguments='{"city":'),
                                )
                            ],
                        ),
                    )
                ],
                usage=None,
            ),
            SimpleNamespace(
                id="chatcmpl-gen-1",
                model="gpt-4o-2024",
                choices=[
                    SimpleNamespace(
                        index=0,
                        finish_reason="tool_calls",
                        delta=SimpleNamespace(
                            content="now.",
                            tool_calls=[
                                SimpleNamespace(
                                    index=0,
                                    id=None,
                                    function=SimpleNamespace(name=None, arguments='"SZ"}'),
                                )
                            ],
                        ),
                    )
                ],
                usage={"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            ),
        ]

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="llm-yield-gen", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def sync_chat(messages):
            for c in make_chunks():
                yield c

        @llm(model="gpt-4o", provider="openai")
        async def async_chat(messages):
            for c in make_chunks():
                yield c

        @llm(model="gpt-4o", provider="openai")
        def sync_str_chat(messages):
            yield "hello "
            yield "world"

        assert len(list(sync_chat([{"role": "user", "content": "hi"}]))) == 2

        async def collect_async() -> list[object]:
            return [c async for c in async_chat([{"role": "user", "content": "hi"}])]

        assert len(asyncio.run(collect_async())) == 2
        assert list(sync_str_chat([{"role": "user", "content": "hi"}])) == ["hello ", "world"]
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 3

    for s in spans[:2]:
        attrs = dict(s.attributes or {})
        assert attrs["gen_ai.response.time_to_first_chunk"] >= 0.0
        assert attrs["gen_ai.response.model"] == "gpt-4o-2024"
        assert attrs["gen_ai.usage.input_tokens"] == 11
        assert attrs["gen_ai.usage.output_tokens"] == 7
        assert list(attrs["gen_ai.response.finish_reasons"]) == ["tool_call"]
        out_msgs = json.loads(str(attrs["gen_ai.output.messages"]))
        assert out_msgs[0]["parts"][0] == {"type": "text", "content": "Checking now."}
        assert out_msgs[0]["parts"][1] == {
            "type": "tool_call",
            "id": "call_1",
            "name": "get_weather",
            "arguments": '{"city":"SZ"}',
        }

    str_attrs = dict(spans[2].attributes or {})
    assert str_attrs["gen_ai.response.time_to_first_chunk"] >= 0.0
    str_msgs = json.loads(str(str_attrs["gen_ai.output.messages"]))
    assert str_msgs[0]["parts"] == [{"type": "text", "content": "hello world"}]


def test_annotate_in_nested_child_spans_does_not_suppress_outer_span_output() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from opentelemetry import trace

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="nested-annotate", disable_batch=True, exporter=mem, instrumentors=[])
    tracer = trace.get_tracer("nested-test")

    try:

        @tool(name="child_tool")
        def child_tool() -> str:
            annotate(output_data="custom-tool-out")
            return "raw-tool-ignored"

        @agent(name="travel_agent")
        def plan_trip(city: str) -> str:
            with tracer.start_as_current_span("query_db"):
                annotate(output_data="查到3家酒店")
            _ = child_tool()
            return "推荐你住深圳湾万豪"

        @agent(name="worker_agent")
        def run_with_worker() -> str:
            outer_span = trace.get_current_span()
            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(lambda: annotate(span=outer_span, output_data="override-from-worker"))
                fut.result()
            return "ignored-return-value"

        assert plan_trip("深圳") == "推荐你住深圳湾万豪"
        assert run_with_worker() == "ignored-return-value"
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: s for s in mem.get_finished_spans()}

    db_msgs = json.loads(str((spans["query_db"].attributes or {})["gen_ai.output.messages"]))
    assert db_msgs[0]["parts"][0]["content"] == "查到3家酒店"

    tool_attrs = dict(spans["execute_tool child_tool"].attributes or {})
    assert "gen_ai.tool.call.result" not in tool_attrs
    tool_msgs = json.loads(str(tool_attrs["gen_ai.output.messages"]))
    assert tool_msgs[0]["parts"][0]["content"] == "custom-tool-out"

    travel_msgs = json.loads(str((spans["invoke_agent travel_agent"].attributes or {})["gen_ai.output.messages"]))
    assert travel_msgs[0]["parts"][0]["content"] == "推荐你住深圳湾万豪"

    worker_msgs = json.loads(str((spans["invoke_agent worker_agent"].attributes or {})["gen_ai.output.messages"]))
    assert worker_msgs[0]["parts"][0]["content"] == "override-from-worker"


def test_explicit_init_capture_content_and_max_length_sync_with_decorators(monkeypatch) -> None:
    monkeypatch.setenv("BKMONITOR_LLM_TRACE_CONTENT", "false")
    monkeypatch.setenv("BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH", "80000")

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="override-sync",
        capture_content=True,
        max_span_attribute_length=120000,
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )
    try:
        assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 120000

        @tool
        def echo(text: str) -> str:
            return f"echo:{text}"

        @llm(model="gpt-4o", provider="openai")
        def stream_long():
            yield "a" * 90000

        assert echo("hello") == "echo:hello"
        assert len("".join(stream_long())) == 90000
    finally:
        bkm_llm_sdk.shutdown()

    # After shutdown, runtime overrides clear and decorators fall back to env vars
    assert bkm_llm_sdk.decorators._should_capture_content() is False
    assert bkm_llm_sdk.decorators._max_stream_capture_chars() == 80000

    spans = mem.get_finished_spans()
    assert len(spans) == 2

    tool_attrs = dict(spans[0].attributes or {})
    assert json.loads(str(tool_attrs["gen_ai.tool.call.arguments"])) == {"text": "hello"}
    assert tool_attrs["gen_ai.tool.call.result"] == "echo:hello"

    llm_attrs = dict(spans[1].attributes or {})
    out_msgs = json.loads(str(llm_attrs["gen_ai.output.messages"]))
    assert len(out_msgs[0]["parts"][0]["content"]) == 90000


def test_stream_accumulator_post_close_on_chunk_noop(caplog) -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="race-10a", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def make_stream():
            def _gen():
                yield SimpleNamespace(
                    id="1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason=None, delta=SimpleNamespace(content="hi", tool_calls=None)
                        )
                    ],
                    usage=None,
                )

            return _gen()

        with caplog.at_level("WARNING"):
            s = make_stream()
            s.close()
            s._acc.on_chunk("late-chunk-after-close")
            assert s._acc._text_parts == {}
    finally:
        bkm_llm_sdk.shutdown()

    assert not any("ended span" in rec.message.lower() for rec in caplog.records)


def test_stream_proxy_gc_deadlock_free_and_preserves_end_time() -> None:
    import gc
    import threading
    import time

    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    unconsumed_holder: list[object] = []

    class LockingExporter(SpanExporter):
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.trigger_gc = False
            self.exported: list[object] = []

        def export(self, spans):
            with self._lock:
                self.exported.extend(spans)
                if self.trigger_gc:
                    self.trigger_gc = False
                    unconsumed_holder.clear()
                    gc.collect()
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    lock_exp = LockingExporter()
    bkm_llm_sdk.init(app_name="gc-10b", disable_batch=True, exporter=lock_exp, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def make_stream():
            def _gen():
                yield SimpleNamespace(
                    id="1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason=None, delta=SimpleNamespace(content="hi", tool_calls=None)
                        )
                    ],
                    usage=None,
                )

            return _gen()

        proxy = make_stream()
        # Consume first chunk so TTFT is recorded in memory, then abandon in a ref cycle
        first = next(proxy)
        assert first.id == "1"
        cycle: list[object] = [proxy]
        cycle.append(cycle)
        unconsumed_holder.append(cycle)
        del proxy, cycle

        def worker() -> None:
            lock_exp.trigger_gc = True
            with trace.get_tracer("gc-worker").start_as_current_span("normal-span"):
                pass

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(timeout=1.0)
        assert not t.is_alive()

        # Sleep before draining to ensure abandoned_end_ns reflects GC time, not flush time
        time.sleep(0.06)
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    spans_by_name = {s.name: s for s in lock_exp.exported}  # type: ignore[attr-defined]
    assert "normal-span" in spans_by_name
    assert "chat gpt-4o" in spans_by_name
    llm_span = spans_by_name["chat gpt-4o"]
    duration_sec = (llm_span.end_time - llm_span.start_time) / 1e9
    assert duration_sec < 0.04
    assert "gen_ai.response.time_to_first_chunk" in dict(llm_span.attributes or {})


def test_anthropic_message_and_plain_dict_boundary() -> None:
    from dataclasses import dataclass

    @dataclass
    class ThinkingBlock:
        type: str
        thinking: str

    @dataclass
    class TextBlock:
        type: str
        text: str

    @dataclass
    class ToolUseBlock:
        type: str
        id: str
        name: str
        input: dict[str, object]

    @dataclass
    class AnthropicMessage:
        id: str
        model: str
        role: str
        content: list[object]
        stop_reason: str
        usage: object

    class DomainDto:
        model_dump = lambda self: {"title": "news", "content": "plain body"}  # noqa: E731

        def __init__(self) -> None:
            self.title = "news"
            self.content = "plain body"

        def __str__(self) -> str:
            return json.dumps({"title": self.title, "content": self.content})

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="anthropic-nonstream", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(provider="anthropic")
        def call_claude(messages):
            return AnthropicMessage(
                id="msg_01",
                model="claude-3-7-sonnet",
                role="assistant",
                content=[
                    ThinkingBlock(type="thinking", thinking="Need Shenzhen weather."),
                    SimpleNamespace(type="redacted_thinking", data="secret"),
                    TextBlock(type="text", text="Checking weather now."),
                    ToolUseBlock(type="tool_use", id="toolu_1", name="get_weather", input={"city": "Shenzhen"}),
                ],
                stop_reason="tool_use",
                usage=SimpleNamespace(input_tokens=15, output_tokens=28),
            )

        @llm(provider="openai")
        def return_plain_dict():
            return {"title": "t", "content": "c"}

        @llm(provider="openai")
        def return_dto():
            return DomainDto()

        call_claude([{"role": "user", "content": "Weather in Shenzhen?"}])
        assert return_plain_dict() == {"title": "t", "content": "c"}
        return_dto()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 3

    a_attrs = dict(spans[0].attributes or {})
    assert list(a_attrs["gen_ai.response.finish_reasons"]) == ["tool_call"]
    assert a_attrs["gen_ai.usage.input_tokens"] == 15
    assert a_attrs["gen_ai.usage.output_tokens"] == 28
    out_msgs = json.loads(str(a_attrs["gen_ai.output.messages"]))
    assert out_msgs == [
        {
            "role": "assistant",
            "parts": [
                {"type": "reasoning", "content": "Need Shenzhen weather."},
                {"type": "text", "content": "Checking weather now."},
                {
                    "type": "tool_call",
                    "id": "toolu_1",
                    "name": "get_weather",
                    "arguments": {"city": "Shenzhen"},
                },
            ],
            "finish_reason": "tool_call",
        }
    ]

    dict_msgs = json.loads(str((spans[1].attributes or {})["gen_ai.output.messages"]))
    assert json.loads(dict_msgs[0]["parts"][0]["content"]) == {"title": "t", "content": "c"}

    dto_msgs = json.loads(str((spans[2].attributes or {})["gen_ai.output.messages"]))
    assert json.loads(json.loads(dto_msgs[0]["parts"][0]["content"])) == {"title": "news", "content": "plain body"}


def test_flat_tool_calls_and_anthropic_stream_events() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="stream-13", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(provider="openai")
        def stream_flat(prompt: str):
            yield {
                "id": "chatcmpl_1",
                "model": "gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "reasoning_content": "Thinking...",
                            "tool_calls": [
                                {"index": 0, "id": "call_1", "name": "get_weather", "arguments": {"city": "SZ"}},
                            ],
                        },
                        "finish_reason": None,
                    }
                ],
            }
            yield {
                "id": "chatcmpl_1",
                "model": "gpt-4o",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "name": "get_weather", "arguments": ""},
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            }

        @llm(provider="anthropic")
        def stream_anthropic(messages):
            # Emulates Anthropic MessageStream yielding start/delta/stop/synthetic events
            yield SimpleNamespace(
                type="message_start",
                message=SimpleNamespace(
                    id="msg_stream_1",
                    model="claude-3-7-sonnet",
                    usage=SimpleNamespace(input_tokens=100, cache_read_input_tokens=40, output_tokens=1),
                ),
            )
            yield SimpleNamespace(
                type="content_block_start",
                index=0,
                content_block=SimpleNamespace(type="thinking", thinking=""),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=0,
                delta=SimpleNamespace(type="thinking_delta", thinking="Check weather."),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=0,
                delta=SimpleNamespace(type="signature_delta", signature="sig_ignored"),
            )
            yield SimpleNamespace(
                type="content_block_stop",
                index=0,
                content_block=SimpleNamespace(type="thinking", thinking="Check weather."),
            )
            yield SimpleNamespace(
                type="content_block_start",
                index=1,
                content_block=SimpleNamespace(type="text", text=""),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=1,
                delta=SimpleNamespace(type="text_delta", text="Calling tool."),
            )
            yield SimpleNamespace(type="text", text="Calling tool.")
            yield SimpleNamespace(
                type="content_block_stop",
                index=1,
                content_block=SimpleNamespace(type="text", text="Calling tool."),
            )
            yield SimpleNamespace(
                type="content_block_start",
                index=2,
                content_block=SimpleNamespace(type="tool_use", id="toolu_s1", name="get_weather", input={}),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=2,
                delta=SimpleNamespace(type="input_json_delta", partial_json='{"city":'),
            )
            yield SimpleNamespace(
                type="content_block_delta",
                index=2,
                delta=SimpleNamespace(type="input_json_delta", partial_json='"Shenzhen"}'),
            )
            yield SimpleNamespace(
                type="content_block_stop",
                index=2,
                content_block=SimpleNamespace(
                    type="tool_use", id="toolu_s1", name="get_weather", input={"city": "Shenzhen"}
                ),
            )
            yield SimpleNamespace(
                type="message_delta",
                delta=SimpleNamespace(stop_reason="tool_use"),
                usage=SimpleNamespace(output_tokens=35),
            )
            yield SimpleNamespace(
                type="message_stop",
                message=SimpleNamespace(
                    id="msg_stream_1",
                    model="claude-3-7-sonnet",
                    content=[SimpleNamespace(type="text", text="Calling tool.")],
                    stop_reason="tool_use",
                ),
            )

        list(stream_flat("hi"))
        list(stream_anthropic([{"role": "user", "content": "hi"}]))
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 2

    flat_attrs = dict(spans[0].attributes or {})
    flat_msgs = json.loads(str(flat_attrs["gen_ai.output.messages"]))
    assert flat_msgs == [
        {
            "role": "assistant",
            "parts": [
                {"type": "reasoning", "content": "Thinking..."},
                {"type": "tool_call", "id": "call_1", "name": "get_weather", "arguments": '{"city":"SZ"}'},
            ],
            "finish_reason": "tool_call",
        }
    ]

    ant_attrs = dict(spans[1].attributes or {})
    assert ant_attrs["gen_ai.response.id"] == "msg_stream_1"
    assert ant_attrs["gen_ai.response.model"] == "claude-3-7-sonnet"
    assert ant_attrs["gen_ai.usage.input_tokens"] == 140
    assert ant_attrs["gen_ai.usage.cache_read.input_tokens"] == 40
    assert ant_attrs["gen_ai.usage.output_tokens"] == 35
    assert list(ant_attrs["gen_ai.response.finish_reasons"]) == ["tool_call"]
    ant_msgs = json.loads(str(ant_attrs["gen_ai.output.messages"]))
    assert ant_msgs == [
        {
            "role": "assistant",
            "parts": [
                {"type": "reasoning", "content": "Check weather."},
                {"type": "text", "content": "Calling tool."},
                {
                    "type": "tool_call",
                    "id": "toolu_s1",
                    "name": "get_weather",
                    "arguments": '{"city":"Shenzhen"}',
                },
            ],
            "finish_reason": "tool_call",
        }
    ]


def test_adversarial_edge_cases_blocks_usage_budget_and_close_errors() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="adv-decorators",
        disable_batch=True,
        exporter=mem,
        instrumentors=[],
    )
    try:

        @llm(provider="openai")
        def call_with_tool_response_and_gemini_parts(messages):
            # Bug 7: non-Mapping Gemini-style mixed Part sequence (thought=True + plain text Part)
            return SimpleNamespace(
                role="model",
                content=[
                    SimpleNamespace(text="thinking...", thought=True),
                    SimpleNamespace(text="final answer"),
                ],
                finish_reason="STOP",
            )

        @llm(provider="openai")
        def return_domain_payloads():
            # Bug 6: DTO dicts with type="message" / role="assistant" without standard content/tool_calls/parts
            return {"type": "message", "body": "important payload", "sender": "alice"}

        @llm(provider="openai")
        def return_rag_docs():
            # Minor 7: sequence of RAG docs containing "text" alongside other keys should not strip id/score
            return [{"id": 1, "text": "doc", "score": 0.9}]

        @llm(provider="openai")
        def stream_budget_and_usage_merge():
            # Bug 3 & Bug 4: stale total_tokens + empty details {} + exhausted max_chars=5 across choices
            yield {
                "id": "u1",
                "model": "gpt-4o",
                "choices": [{"index": 0, "delta": {"content": "hello"}, "finish_reason": None}],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 1,
                    "total_tokens": 101,
                    "input_tokens_details": {"cached_tokens": 40},
                },
            }
            yield {
                "id": "u1",
                "model": "gpt-4o",
                "choices": [{"index": 1, "delta": {"content": "world"}, "finish_reason": None}],
                "usage": {
                    "output_tokens": 35,
                    "input_tokens_details": {},
                },
            }

        @llm(provider="openai")
        def stream_failing_close():
            class BrokenCloseStream:
                def __iter__(self):
                    return self

                def __next__(self):
                    raise StopIteration

                def close(self):
                    raise RuntimeError("close boom")

            return BrokenCloseStream()

        call_with_tool_response_and_gemini_parts(
            [{"role": "tool", "content": [{"type": "tool_call_response", "id": "c1", "response": "42"}]}]
        )
        return_domain_payloads()
        return_rag_docs()
        with patch.object(bkm_llm_sdk.decorators, "_max_stream_capture_chars", return_value=5):
            list(stream_budget_and_usage_merge())
        s_bad = stream_failing_close()
        try:
            s_bad.close()
        except RuntimeError:
            pass
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 5

    # Span 0: Bug 5 (tool_call_response preserves "response") + Bug 7 (mixed Gemini Parts)
    s0_attrs = dict(spans[0].attributes or {})
    assert json.loads(str(s0_attrs["gen_ai.input.messages"])) == [
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "c1", "response": "42"}]}
    ]
    assert json.loads(str(s0_attrs["gen_ai.output.messages"])) == [
        {
            "role": "model",
            "parts": [
                {"type": "reasoning", "content": "thinking..."},
                {"type": "text", "content": "final answer"},
            ],
            "finish_reason": "stop",
        }
    ]

    # Span 1: Bug 6 (domain payload with type="message" preserved intact)
    s1_msgs = json.loads(str((spans[1].attributes or {})["gen_ai.output.messages"]))
    assert json.loads(s1_msgs[0]["parts"][0]["content"]) == {
        "type": "message",
        "body": "important payload",
        "sender": "alice",
    }

    # Span 2: Minor 7 (RAG doc sequence preserves id/score)
    s2_msgs = json.loads(str((spans[2].attributes or {})["gen_ai.output.messages"]))
    assert json.loads(s2_msgs[0]["parts"][0]["content"]) == [{"id": 1, "text": "doc", "score": 0.9}]

    # Span 3: cached_tokens=40 preserved, non-standard total_tokens omitted + no phantom Choice 1
    s3_attrs = dict(spans[3].attributes or {})
    assert s3_attrs["gen_ai.usage.input_tokens"] == 100
    assert s3_attrs["gen_ai.usage.output_tokens"] == 35
    assert "gen_ai.usage.total_tokens" not in s3_attrs
    assert s3_attrs["gen_ai.usage.cache_read.input_tokens"] == 40
    assert json.loads(str(s3_attrs["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "hello"}]}
    ]

    # Span 4: Minor 8 (stream.close() error recorded on span)
    assert spans[4].status.status_code.name == "ERROR"


def test_generator_protocol_send_throw_yield_from_and_gc_deadlock_free() -> None:
    import inspect

    class RecoverableError(Exception):
        pass

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="gen-proto-p0", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @task
        def inner_sync():
            yield "step1"
            return "FINAL_RETURN_VALUE"

        def caller():
            return (yield from inner_sync())

        @task
        def echo_gen():
            got = yield "ready"
            yield f"got:{got}"

        @task
        def resilient_gen():
            try:
                yield "working"
            except RecoverableError:
                yield "recovered!"

        @task
        async def resilient_async_gen():
            try:
                got = yield "async_ready"
                yield f"async_got:{got}"
            except RecoverableError:
                yield "async_recovered!"

        assert inspect.isgeneratorfunction(inner_sync)
        assert inspect.isasyncgenfunction(resilient_async_gen)

        g_yf = caller()
        try:
            while True:
                next(g_yf)
        except StopIteration as stop_exc:
            assert stop_exc.value == "FINAL_RETURN_VALUE"

        g_send = echo_gen()
        assert next(g_send) == "ready"
        assert g_send.send("hello") == "got:hello"
        g_send.close()

        g_throw = resilient_gen()
        assert next(g_throw) == "working"
        assert g_throw.throw(RecoverableError("retry")) == "recovered!"
        g_throw.close()

        async def run_async() -> None:
            ag1 = resilient_async_gen()
            assert await ag1.__anext__() == "async_ready"
            assert await ag1.asend("world") == "async_got:world"
            await ag1.aclose()

            ag2 = resilient_async_gen()
            assert await ag2.__anext__() == "async_ready"
            assert await ag2.athrow(RecoverableError("retry")) == "async_recovered!"
            await ag2.aclose()

        asyncio.run(run_async())
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 5
    assert all(s.status.status_code.name != "ERROR" for s in spans)


def test_sync_generator_cyclic_gc_deadlock_free() -> None:
    import gc
    import threading

    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    holder: list[object] = []

    class LockingExporter(SpanExporter):
        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.trigger_gc = False
            self.exported: list[object] = []

        def export(self, seq):
            with self._lock:
                self.exported.extend(seq)
                if self.trigger_gc:
                    self.trigger_gc = False
                    holder.clear()
                    gc.collect()
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    lock_exp = LockingExporter()
    bkm_llm_sdk.init(app_name="gen-gc-p0", disable_batch=True, exporter=lock_exp, instrumentors=[])
    try:

        @llm(model="gpt-4o", provider="openai")
        def yield_llm():
            yield SimpleNamespace(
                id="g1",
                model="gpt-4o",
                choices=[
                    SimpleNamespace(index=0, finish_reason=None, delta=SimpleNamespace(content="hi", tool_calls=None))
                ],
                usage=None,
            )
            yield SimpleNamespace(
                id="g1",
                model="gpt-4o",
                choices=[
                    SimpleNamespace(index=0, finish_reason="stop", delta=SimpleNamespace(content="!", tool_calls=None))
                ],
                usage=None,
            )

        gen = yield_llm()
        assert next(gen).id == "g1"  # type: ignore[union-attr]
        cyc: list[object] = [gen]
        cyc.append(cyc)
        holder.append(cyc)
        del gen, cyc

        def worker() -> None:
            lock_exp.trigger_gc = True
            with trace.get_tracer("gc-t").start_as_current_span("normal-span"):
                pass

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        t.join(timeout=1.5)
        assert not t.is_alive()
        assert bkm_llm_sdk.force_flush() is True
    finally:
        bkm_llm_sdk.shutdown()

    assert any(s.name == "chat gpt-4o" for s in lock_exp.exported)  # type: ignore[attr-defined]


def test_descriptor_wrappers_callable_instances_and_sync_returning_coroutine() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="p02-desc", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        class Svc:
            @tool
            @classmethod
            def cm_add(cls, x: int) -> int:
                return x + 1

            @tool
            @staticmethod
            async def sm_async_fail(x: int) -> int:
                raise RuntimeError("async static boom")

        class AsyncCallableTool:
            async def __call__(self, x: int) -> int:
                raise RuntimeError("async callable boom")

        @tool
        def delegating_async(x: int):
            async def _inner() -> int:
                return x * 10

            return _inner()

        assert Svc.cm_add(5) == 6
        with pytest.raises(RuntimeError, match="async static boom"):
            asyncio.run(Svc.sm_async_fail(1))
        with pytest.raises(RuntimeError, match="async callable boom"):
            asyncio.run(tool(AsyncCallableTool())(2))
        assert asyncio.run(delegating_async(7)) == 70
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 4
    assert json.loads(str((spans[0].attributes or {})["gen_ai.tool.call.arguments"])) == {"x": 5}
    assert spans[0].attributes["gen_ai.tool.call.result"] == "6"  # type: ignore[index]
    assert spans[1].status.status_code.name == "ERROR"
    assert spans[1].attributes["error.type"] == "RuntimeError"  # type: ignore[index]
    assert spans[2].status.status_code.name == "ERROR"
    assert spans[2].attributes["error.type"] == "RuntimeError"  # type: ignore[index]
    assert spans[3].attributes["gen_ai.tool.call.result"] == "70"  # type: ignore[index]


def test_multiprovider_kwargs_tool_turns_embedding_gemini_responses_and_stream_cm() -> None:
    from collections.abc import Mapping

    class ListKeysMapping(Mapping):
        def __init__(self, d: dict[str, object]) -> None:
            self._d = d

        def __getitem__(self, k):
            return self._d[k]

        def __iter__(self):
            return iter(self._d)

        def __len__(self):
            return len(self._d)

        def keys(self):  # type: ignore[override]
            return list(self._d.keys())

    class SyncStreamCM:
        def __init__(self) -> None:
            self._chunks = iter(
                [
                    SimpleNamespace(
                        id="cm-1",
                        model="gpt-4o",
                        choices=[
                            SimpleNamespace(
                                index=0, finish_reason=None, delta=SimpleNamespace(content="ok", tool_calls=None)
                            )
                        ],
                        usage=SimpleNamespace(
                            prompt_tokens=10,
                            completion_tokens=1,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=6),
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=3),
                        ),
                    ),
                    SimpleNamespace(
                        id="cm-1",
                        model="gpt-4o",
                        choices=[
                            SimpleNamespace(
                                index=0, finish_reason="stop", delta=SimpleNamespace(content="!", tool_calls=None)
                            )
                        ],
                        usage=SimpleNamespace(
                            prompt_tokens=10,
                            completion_tokens=5,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=None),
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=None),
                        ),
                    ),
                ]
            )

        def __enter__(self):
            return iter(self._chunks)

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="p1-multi", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(provider="openai")
        def call_kwargs(**kwargs):
            return {
                "id": "kw-1",
                "model": "gpt-4o",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Hi"}}],
            }

        @tool
        def tool_kwargs(**kwargs) -> str:
            return "ok"

        @embedding(model="text-embedding-3-small", provider="openai")
        def embed_fn(input):
            return SimpleNamespace(
                model="text-embedding-3-small",
                data=[SimpleNamespace(embedding=[0.1, 0.2, 0.3])],
                usage=SimpleNamespace(prompt_tokens=4, total_tokens=4),
            )

        @llm(model="gemini-2.5-pro", provider="google")
        def call_gemini(contents, system_instruction=None):
            return SimpleNamespace(
                model_version="gemini-2.5-pro-001",
                response_id="gem-1",
                candidates=[
                    SimpleNamespace(
                        finish_reason="STOP",
                        content=SimpleNamespace(
                            role="model",
                            parts=[
                                SimpleNamespace(text="plan", thought=True),
                                SimpleNamespace(text="done", thought=None),
                            ],
                        ),
                    )
                ],
                usage_metadata=SimpleNamespace(
                    prompt_token_count=10,
                    candidates_token_count=5,
                    total_token_count=15,
                    cached_content_token_count=3,
                    thoughts_token_count=2,
                ),
            )

        @llm(model="gpt-4.1", provider="openai")
        def call_responses_sync(input):
            return SimpleNamespace(
                id="resp-sync-1",
                object="response",
                model="gpt-4.1",
                status="completed",
                output=[
                    SimpleNamespace(
                        type="message",
                        role="assistant",
                        content=[SimpleNamespace(type="output_text", text="Final.")],
                    ),
                    SimpleNamespace(
                        type="function_call",
                        call_id="call_resp_1",
                        name="lookup",
                        arguments='{"q":"x"}',
                    ),
                ],
                usage=SimpleNamespace(input_tokens=8, output_tokens=4, total_tokens=12),
            )

        @llm(model="gpt-4.1", provider="openai")
        def stream_responses(input):
            yield SimpleNamespace(type="response.output_text.delta", delta="Hello ")
            yield SimpleNamespace(type="response.output_text.delta", delta="world!")
            yield SimpleNamespace(
                type="response.completed",
                response=SimpleNamespace(
                    id="resp-str-1",
                    model="gpt-4.1",
                    status="completed",
                    usage=SimpleNamespace(input_tokens=5, output_tokens=2, total_tokens=7),
                ),
            )

        @llm(model="gpt-4o", provider="openai")
        def open_stream_cm(messages):
            return SyncStreamCM()

        @task
        def annotate_safe():
            annotate(
                output_data=[ListKeysMapping({"text": "clean"})],
                tags={"big_int": 2**80, "ok_tag": "yes"},
            )
            return "ignored"

        call_kwargs(
            model="gpt-4o",
            system="Be concise.",
            messages=[{"role": "tool", "tool_call_id": "call-1", "content": '{"sum":3}'}],
        )
        tool_kwargs(city="Shenzhen")
        embed_fn(["hello"])
        call_gemini("hi", system_instruction="Think carefully.")
        call_responses_sync("hi")
        list(stream_responses("hi"))
        with open_stream_cm([{"role": "user", "content": "hi"}]) as st:
            assert "".join(c.choices[0].delta.content for c in st) == "ok!"
        annotate_safe()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 8

    # 0: **kwargs unpacked + system_instructions + role=tool tool_call_id
    s0 = dict(spans[0].attributes or {})
    assert spans[0].name == "chat gpt-4o"
    assert s0["gen_ai.request.model"] == "gpt-4o"
    assert json.loads(str(s0["gen_ai.system_instructions"])) == [{"type": "text", "content": "Be concise."}]
    assert json.loads(str(s0["gen_ai.input.messages"])) == [
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call-1", "response": '{"sum":3}'}]}
    ]

    # 1: @tool(**kwargs) unpacked
    assert json.loads(str((spans[1].attributes or {})["gen_ai.tool.call.arguments"])) == {"city": "Shenzhen"}

    # 2: @embedding omits output.messages
    s2 = dict(spans[2].attributes or {})
    assert "gen_ai.output.messages" not in s2
    assert s2["gen_ai.usage.input_tokens"] == 4

    # 3: Gemini response + metadata
    s3 = dict(spans[3].attributes or {})
    assert list(s3["gen_ai.response.finish_reasons"]) == ["stop"]
    assert s3["gen_ai.usage.cache_read.input_tokens"] == 3
    assert s3["gen_ai.usage.reasoning.output_tokens"] == 2
    assert json.loads(str(s3["gen_ai.output.messages"])) == [
        {
            "role": "model",
            "parts": [{"type": "reasoning", "content": "plan"}, {"type": "text", "content": "done"}],
            "finish_reason": "stop",
        }
    ]

    # 4 & 5: OpenAI Responses sync & stream (no fabricated finish_reason from status='completed')
    s4 = dict(spans[4].attributes or {})
    assert "gen_ai.response.finish_reasons" not in s4
    assert json.loads(str(s4["gen_ai.output.messages"])) == [
        {
            "role": "assistant",
            "parts": [
                {"type": "text", "content": "Final."},
                {"type": "tool_call", "id": "call_resp_1", "name": "lookup", "arguments": '{"q":"x"}'},
            ],
        }
    ]
    s5 = dict(spans[5].attributes or {})
    assert "gen_ai.response.finish_reasons" not in s5
    assert json.loads(str(s5["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "Hello world!"}]}
    ]

    # 6: .stream() CM + Pydantic streaming usage details preserved
    s6 = dict(spans[6].attributes or {})
    assert s6["gen_ai.usage.cache_read.input_tokens"] == 6
    assert s6["gen_ai.usage.reasoning.output_tokens"] == 3
    assert json.loads(str(s6["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "ok!"}], "finish_reason": "stop"}
    ]

    # 7: annotate ListKeysMapping + big int64 tag stringified
    s7 = dict(spans[7].attributes or {})
    assert s7["ok_tag"] == "yes"
    assert s7["big_int"] == str(2**80)
    assert json.loads(str(s7["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "clean"}]}
    ]


def test_round4_edge_cases_hostile_annotate_dual_cm_responses_aliases_truncation_and_cls() -> None:
    from collections.abc import Mapping

    class HostileMapping(Mapping):
        def __getitem__(self, key):
            raise RuntimeError("boom getitem")

        def __iter__(self):
            raise RuntimeError("boom iter")

        def __len__(self):
            raise RuntimeError("boom len")

    class HostileObj:
        def __len__(self) -> int:
            raise RuntimeError("boom len")

        def __bool__(self) -> bool:
            raise RuntimeError("boom bool")

        def __repr__(self) -> str:
            raise RuntimeError("boom repr")

        def __str__(self) -> str:
            raise RuntimeError("boom str")

    class DualStream:
        def __init__(self) -> None:
            self._items = [
                SimpleNamespace(
                    id="ds-1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason="stop", delta=SimpleNamespace(content="cross", tool_calls=None)
                        )
                    ],
                    usage=None,
                )
            ]
            self._idx = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self._idx >= len(self._items):
                raise StopIteration
            item = self._items[self._idx]
            self._idx += 1
            return item

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._idx >= len(self._items):
                raise StopAsyncIteration
            item = self._items[self._idx]
            self._idx += 1
            return item

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

    class AsyncEnteredStream:
        custom_tag = "entered-async-ok"

        def __init__(self) -> None:
            self._it = [
                SimpleNamespace(
                    id="dcm-1",
                    model="gpt-4o",
                    choices=[
                        SimpleNamespace(
                            index=0, finish_reason="stop", delta=SimpleNamespace(content="cm-async", tool_calls=None)
                        )
                    ],
                    usage=None,
                )
            ]
            self._idx = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._idx >= len(self._it):
                raise StopAsyncIteration
            item = self._it[self._idx]
            self._idx += 1
            return item

    class DualCMOnly:
        def __enter__(self):
            return iter(
                [
                    SimpleNamespace(
                        id="dcm-s",
                        model="gpt-4o",
                        choices=[
                            SimpleNamespace(
                                index=0, finish_reason="stop", delta=SimpleNamespace(content="cm-sync", tool_calls=None)
                            )
                        ],
                        usage=None,
                    )
                ]
            )

        def __exit__(self, exc_type, exc, tb) -> bool:
            return False

        async def __aenter__(self):
            return AsyncEnteredStream()

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

    class StaticClsTool:
        @staticmethod
        @tool(name="static_cls_param")
        def check_category(cls: str, val: int) -> str:
            return f"{cls}:{val}"

        @classmethod
        @tool(name="classmethod_cls_param")
        def class_check(cls, val: int) -> str:
            return f"{cls.__name__}:{val}"

    @tool(name="module_cls_param")
    def classify(cls: str, text: str) -> str:
        return f"{cls}:{text}"

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="round4-edge", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        # 1. Hostile tags in annotate() fail open cleanly
        @agent(name="hostile_annotate_agent")
        def run_hostile() -> str:
            annotate(tags=HostileMapping())
            annotate(tags=HostileObj())  # type: ignore[arg-type]
            annotate(tags={HostileObj(): "val"})  # type: ignore[dict-item]
            return "ok"

        assert run_hostile() == "ok"

        # 2. DualStream from def @llm consumed via async with/async for & DualCMOnly from async def @llm
        @llm(model="gpt-4o", provider="openai")
        def sync_dual_stream():
            return DualStream()

        @llm(model="gpt-4o", provider="openai")
        async def async_dual_cm():
            return DualCMOnly()

        async def run_dual_cases() -> None:
            async with sync_dual_stream() as s1:
                got1 = [c.choices[0].delta.content async for c in s1]
            assert got1 == ["cross"]

            async with await async_dual_cm() as s2:
                assert s2.custom_tag == "entered-async-ok"
                got2 = [c.choices[0].delta.content async for c in s2]
            assert got2 == ["cm-async"]

        asyncio.run(run_dual_cases())

        # 3. OpenAI Responses summary=[] fallback (output & multi-turn input), call_id preference & function_call_output
        @llm(model="o4-mini", provider="openai")
        def responses_summary_empty(input):
            return SimpleNamespace(
                id="resp-r4",
                object="response",
                model="o4-mini",
                status="completed",
                output=[
                    SimpleNamespace(
                        type="reasoning",
                        id="rs_1",
                        summary=[],
                        content=[SimpleNamespace(type="reasoning_text", text="reasoned fallback")],
                    ),
                    SimpleNamespace(
                        type="function_call",
                        id="fc_1",
                        call_id="call_resp_real",
                        name="lookup",
                        arguments='{"q":"a"}',
                    ),
                ],
                usage=SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15),
            )

        responses_summary_empty(
            [
                SimpleNamespace(
                    type="reasoning",
                    id="rs_prev",
                    summary=[],
                    content=[SimpleNamespace(type="reasoning_text", text="prior reasoning")],
                ),
                SimpleNamespace(
                    type="function_call_output",
                    id="fco_1",
                    call_id="call_prev_1",
                    output='{"ok":true}',
                ),
            ]
        )

        # 4. Cross-alias streaming usage merge (completion_tokens=20 -> output_tokens=35, prompt_tokens_details -> input_tokens_details)
        @llm(model="o3-mini", provider="openai")
        def stream_cross_alias_usage():
            yield {
                "id": "ca-1",
                "model": "o3-mini",
                "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 20,
                    "total_tokens": 101,
                    "prompt_tokens_details": {"cached_tokens": 40},
                },
            }
            yield {
                "id": "ca-1",
                "model": "o3-mini",
                "choices": [],
                "usage": {
                    "output_tokens": 35,
                    "input_tokens_details": {"audio_tokens": 5},
                },
            }

        list(stream_cross_alias_usage())

        # 5. Multi-choice truncated stream with finish_reason="stop" vs normal non-truncated empty choice
        @llm(model="gpt-4o-mini", provider="openai")
        def stream_multichoice_trunc_with_fr():
            yield {
                "id": "mc-1",
                "model": "gpt-4o-mini",
                "choices": [{"index": 0, "delta": {"content": "AAAAABBBBB"}, "finish_reason": "stop"}],
            }
            yield {
                "id": "mc-1",
                "model": "gpt-4o-mini",
                "choices": [{"index": 1, "delta": {"content": "DROPPED"}, "finish_reason": "stop"}],
            }

        with patch.object(bkm_llm_sdk.decorators, "_max_stream_capture_chars", return_value=10):
            list(stream_multichoice_trunc_with_fr())

        @llm(model="gpt-4o-mini", provider="openai")
        def stream_empty_with_fr():
            yield {
                "id": "em-1",
                "model": "gpt-4o-mini",
                "choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "stop"}],
            }

        list(stream_empty_with_fr())

        # 6. @staticmethod above @tool with first param named cls + module-level classify(cls) vs @classmethod
        assert StaticClsTool.check_category("cat_a", 7) == "cat_a:7"
        assert classify("bug", "trace") == "bug:trace"
        assert StaticClsTool.class_check(9) == "StaticClsTool:9"
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 10

    # 0: hostile annotate agent succeeded without ERROR
    assert spans[0].status.status_code.name != "ERROR"

    # 1 & 2: dual stream + dual CM
    assert json.loads(str((spans[1].attributes or {})["gen_ai.output.messages"]))[0]["parts"][0]["content"] == "cross"
    assert (
        json.loads(str((spans[2].attributes or {})["gen_ai.output.messages"]))[0]["parts"][0]["content"] == "cm-async"
    )

    # 3: Responses summary=[] fallback on both input & output, call_id preferred over id
    s3 = dict(spans[3].attributes or {})
    s3_in_parts = json.loads(str(s3["gen_ai.input.messages"]))[0]["parts"]
    assert s3_in_parts[0] == {"type": "reasoning", "content": "prior reasoning"}
    assert s3_in_parts[1] == {"type": "tool_call_response", "id": "call_prev_1", "response": '{"ok":true}'}
    s3_out_parts = json.loads(str(s3["gen_ai.output.messages"]))[0]["parts"]
    assert s3_out_parts[0] == {"type": "reasoning", "content": "reasoned fallback"}
    assert s3_out_parts[1]["id"] == "call_resp_real"

    # 4: Cross-alias usage merge (non-standard total_tokens omitted)
    s4 = dict(spans[4].attributes or {})
    assert s4["gen_ai.usage.input_tokens"] == 50
    assert s4["gen_ai.usage.output_tokens"] == 35
    assert "gen_ai.usage.total_tokens" not in s4
    assert s4["gen_ai.usage.cache_read.input_tokens"] == 40

    # 5: Truncated multi-choice with finish_reason="stop" omits empty Choice 1 message but preserves finish_reasons
    s5 = dict(spans[5].attributes or {})
    assert list(s5["gen_ai.response.finish_reasons"]) == ["stop", "stop"]
    assert json.loads(str(s5["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "AAAAABBBBB"}], "finish_reason": "stop"}
    ]

    # 6: Non-truncated empty content with finish_reason="stop" still emits message
    s6 = dict(spans[6].attributes or {})
    assert json.loads(str(s6["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [], "finish_reason": "stop"}
    ]

    # 7, 8, 9: staticmethod/module cls kept; classmethod cls stripped
    assert json.loads(str((spans[7].attributes or {})["gen_ai.tool.call.arguments"])) == {"cls": "cat_a", "val": 7}
    assert json.loads(str((spans[8].attributes or {})["gen_ai.tool.call.arguments"])) == {"cls": "bug", "text": "trace"}
    assert json.loads(str((spans[9].attributes or {})["gen_ai.tool.call.arguments"])) == {"val": 9}


def test_mixed_responses_multiturn_input_and_public_decorators_all() -> None:
    from bkm_llm_sdk import decorators as dec_mod

    assert dec_mod.__all__ == ["agent", "annotate", "chain", "embedding", "llm", "task", "tool"]
    assert not any(name.startswith("_") for name in dec_mod.__all__)

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="mixed-responses-test", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @llm(model="o4-mini", provider="openai")
        def call_responses_mixed(input):
            return SimpleNamespace(
                id="resp-mix-1",
                object="response",
                model="o4-mini",
                status="completed",
                output=[
                    SimpleNamespace(
                        type="message",
                        role="assistant",
                        content=[SimpleNamespace(type="output_text", text="done")],
                    )
                ],
                usage=SimpleNamespace(input_tokens=12, output_tokens=3, total_tokens=15),
            )

        call_responses_mixed(
            [
                {"role": "user", "content": "查一下深圳天气"},
                {
                    "type": "reasoning",
                    "id": "rs_mix",
                    "summary": [{"type": "summary_text", "text": "need weather tool"}],
                },
                {
                    "type": "function_call",
                    "id": "fc_mix",
                    "call_id": "call_mix_1",
                    "name": "get_weather",
                    "arguments": '{"city":"Shenzhen"}',
                },
                {
                    "type": "function_call_output",
                    "call_id": "call_mix_1",
                    "output": '{"temp":25}',
                },
            ]
        )

        call_responses_mixed(
            [{"type": "text", "text": "hello"}, {"type": "image_url", "image_url": {"url": "https://x/y.png"}}]
        )
        call_responses_mixed([{"type": "reasoning", "thinking": "single block thinking"}])
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 3

    mixed_msgs = json.loads(str((spans[0].attributes or {})["gen_ai.input.messages"]))
    assert mixed_msgs == [
        {"role": "user", "parts": [{"type": "text", "content": "查一下深圳天气"}]},
        {"role": "assistant", "parts": [{"type": "reasoning", "content": "need weather tool"}]},
        {
            "role": "assistant",
            "parts": [
                {"type": "tool_call", "id": "call_mix_1", "name": "get_weather", "arguments": '{"city":"Shenzhen"}'}
            ],
        },
        {
            "role": "tool",
            "parts": [{"type": "tool_call_response", "id": "call_mix_1", "response": '{"temp":25}'}],
        },
    ]

    single_multimodal = json.loads(str((spans[1].attributes or {})["gen_ai.input.messages"]))
    assert len(single_multimodal) == 1
    assert single_multimodal[0]["role"] == "user"
    assert len(single_multimodal[0]["parts"]) == 2

    single_reasoning = json.loads(str((spans[2].attributes or {})["gen_ai.input.messages"]))
    assert single_reasoning == [{"role": "user", "parts": [{"type": "reasoning", "content": "single block thinking"}]}]


def test_agent_user_id_annotate_and_identity_normalization(monkeypatch) -> None:
    import uuid

    monkeypatch.setenv("BKMONITOR_LLM_TRACE_CONTENT", "false")
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="identity-decorators-test", disable_batch=True, exporter=mem, instrumentors=[])
    try:
        uid = uuid.UUID("12345678-1234-5678-1234-567812345678")

        @agent(session_id=0, user_id=uid)
        def run_agent() -> str:
            from opentelemetry import baggage as otel_baggage

            assert otel_baggage.get_baggage("gen_ai.session.id") == "0"

            @tool
            def inner_tool() -> str:
                return "ok"

            return inner_tool()

        @agent(session_id="conv-ignored-bool", user_id=True)  # type: ignore[arg-type]
        def run_bool_ignored() -> None:
            annotate(
                session_id="  conv-from-annotate  ",
                user_id=0,
            )
            # Empty / bool / outsized int should fail-open and preserve existing span attributes
            annotate(
                session_id="   ",
                user_id=False,  # type: ignore[arg-type]
            )
            annotate(user_id=10**5000)

        assert run_agent() == "ok"
        run_bool_ignored()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 3

    tool_attrs = spans[0].attributes or {}
    agent_attrs = spans[1].attributes or {}
    ann_attrs = spans[2].attributes or {}

    assert agent_attrs["gen_ai.conversation.id"] == "0"
    assert agent_attrs["user.id"] == "12345678-1234-5678-1234-567812345678"
    assert "gen_ai.session.id" not in agent_attrs
    assert tool_attrs["gen_ai.conversation.id"] == "0"
    assert tool_attrs["user.id"] == "12345678-1234-5678-1234-567812345678"
    assert "gen_ai.session.id" not in tool_attrs

    assert ann_attrs["gen_ai.conversation.id"] == "conv-from-annotate"
    assert ann_attrs["user.id"] == "0"
    assert "gen_ai.input.messages" not in ann_attrs

    # GC callback remains safe during interpreter shutdown when module globals become None
    from bkm_llm_sdk.decorators import _state as dec_state

    with monkeypatch.context() as mp:
        mp.setattr(dec_state, "threading", None)
        dec_state._gc_phase_callback("start", {})
        dec_state._gc_phase_callback("stop", {})


def test_agent_smart_input_extraction_langchain_messages_and_boundaries(monkeypatch) -> None:
    monkeypatch.delenv("BKMONITOR_LLM_TRACE_CONTENT", raising=False)
    monkeypatch.delenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", raising=False)
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="agent-input-test", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        class FakeClient:
            pass

        class FakeGraph:
            pass

        class HostileMapping:
            def items(self):
                raise RuntimeError("boom items")

            def __getitem__(self, _k):
                raise RuntimeError("boom getitem")

            def keys(self):
                raise RuntimeError("boom keys")

        @agent(name="langchain_style")
        def run_prompt_style(prompt: str, msgs: list[object], llm_obj: object) -> str:
            return f"ok:{prompt}"

        @agent(name="query_with_default_prompt")
        def run_query_default(query: str, prompt: str | None = None, client: object = None) -> str:
            return f"ok:{query}"

        @agent(name="langgraph_style")
        def run_langgraph(messages: list[object], app: object, conv_id: str) -> str:
            return "ok"

        @agent(name="state_dict_style")
        def run_state(state: dict[str, object]) -> str:
            return "ok"

        @agent(name="domain_dict_style")
        def run_domain(payload: dict[str, object]) -> str:
            return "ok"

        @agent(name="single_human_msg")
        def run_single_msg(msg: object) -> str:
            return "ok"

        @agent(name="custom_multi_param")
        def run_custom(city_question: str, bot_runner: object) -> str:
            return "ok"

        @agent(name="zero_arg")
        def run_zero() -> str:
            return "ok"

        @agent(name="none_arg")
        def run_none(x: object) -> str:
            return "ok"

        @agent(name="hostile_arg")
        def run_hostile(msgs: object) -> str:
            return "ok"

        run_prompt_style("查一下深圳天气", [{"role": "user", "content": "old"}], FakeClient())
        run_query_default("北京天气", client=FakeClient())

        lc_msgs = [
            SimpleNamespace(type="system", content="你是气象助手"),
            SimpleNamespace(type="human", content="深圳天气？"),
            SimpleNamespace(
                type="ai",
                content="",
                tool_calls=[{"id": "call_1", "name": "get_weather", "args": {"city": "深圳"}}],
            ),
            SimpleNamespace(type="tool", content='{"temp": 25}', tool_call_id="call_1"),
            {"type": "human", "data": {"content": "对比上海"}},
            ("assistant", "上海 22 度"),
        ]
        run_langgraph(lc_msgs, FakeGraph(), "conv-123")
        run_state({"messages": [("system", "sys"), ("user", "杭州如何")]})
        run_domain({"type": "human", "age": 30, "content": "bio"})
        run_single_msg(SimpleNamespace(type="human", content="单条 HumanMessage"))
        run_custom("广州天气", FakeGraph())
        run_zero()
        run_none(None)
        run_hostile(HostileMapping())
    finally:
        bkm_llm_sdk.shutdown()

    spans = {s.name: dict(s.attributes or {}) for s in mem.get_finished_spans()}

    assert json.loads(str(spans["invoke_agent langchain_style"]["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "查一下深圳天气"}]}
    ]
    assert json.loads(str(spans["invoke_agent query_with_default_prompt"]["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "北京天气"}]}
    ]
    assert json.loads(str(spans["invoke_agent langgraph_style"]["gen_ai.input.messages"])) == [
        {"role": "system", "parts": [{"type": "text", "content": "你是气象助手"}]},
        {"role": "user", "parts": [{"type": "text", "content": "深圳天气？"}]},
        {
            "role": "assistant",
            "parts": [
                {"type": "text", "content": ""},
                {"type": "tool_call", "id": "call_1", "name": "get_weather", "arguments": {"city": "深圳"}},
            ],
        },
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call_1", "response": '{"temp": 25}'}]},
        {"role": "user", "parts": [{"type": "text", "content": "对比上海"}]},
        {"role": "assistant", "parts": [{"type": "text", "content": "上海 22 度"}]},
    ]
    assert json.loads(str(spans["invoke_agent state_dict_style"]["gen_ai.input.messages"])) == [
        {"role": "system", "parts": [{"type": "text", "content": "sys"}]},
        {"role": "user", "parts": [{"type": "text", "content": "杭州如何"}]},
    ]
    # Arbitrary domain dict with extra keys (like "age") must NOT be misclassified as LangChain message
    domain_in = json.loads(str(spans["invoke_agent domain_dict_style"]["gen_ai.input.messages"]))
    assert domain_in[0]["role"] == "user"
    assert json.loads(domain_in[0]["parts"][0]["content"]) == {"type": "human", "age": 30, "content": "bio"}

    assert json.loads(str(spans["invoke_agent single_human_msg"]["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "单条 HumanMessage"}]}
    ]
    assert json.loads(str(spans["invoke_agent custom_multi_param"]["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "广州天气"}]}
    ]
    assert "gen_ai.input.messages" not in spans["invoke_agent zero_arg"]
    assert "gen_ai.input.messages" not in spans["invoke_agent none_arg"]
    assert "gen_ai.input.messages" in spans["invoke_agent hostile_arg"]


def test_agent_input_adversarial_edge_cases_and_regressions() -> None:
    import dataclasses

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="adv-agent-input-test",
        disable_batch=True,
        capture_content=True,
        exporter=mem,
        instrumentors=[],
    )
    try:

        class FakeClient:
            pass

        class RaisingProxy:
            def __getattr__(self, name: str):
                raise RuntimeError(f"proxy error: {name}")

        class BadBool:
            def __bool__(self) -> bool:
                raise RuntimeError("boom bool")

            def __str__(self) -> str:
                return "stop"

        class EvilMappingWithRole:
            role = "user"

            def __contains__(self, _k: object) -> bool:
                raise RuntimeError("boom contains")

            def get(self, _k: object, _d: object = None) -> object:
                raise RuntimeError("boom get")

            def keys(self) -> object:
                raise RuntimeError("boom keys")

            def items(self) -> object:
                raise RuntimeError("boom items")

        @dataclasses.dataclass
        class AgentStateDC:
            messages: list[object]
            prompt: str = ""
            step: int = 0

        @dataclasses.dataclass
        class TicketDTO:
            type: str
            content: str
            ticket_id: str
            priority: int

        @dataclasses.dataclass
        class RagDocDTO:
            type: str
            content: str
            source: str
            score: float

        class PydanticStyleState:
            model_fields = {"messages": object, "step": int}

            def __init__(self, messages: list[object], step: int = 1) -> None:
                self.messages = messages
                self.step = step

            def model_dump(self) -> dict[str, object]:
                return {"messages": self.messages, "step": self.step}

        # P1 #1: empty strings / empty lists in earlier keys must not shadow non-empty inputs
        @agent(name="empty_shadow")
        def run_empty_shadow(
            prompt: str = "", messages: list[object] | None = None, chat_history: list[object] | None = None
        ) -> str:
            return "ok"

        run_empty_shadow(prompt="", messages=[], chat_history=[SimpleNamespace(type="human", content="真实提问")])
        run_empty_shadow(prompt="", messages=[SimpleNamespace(type="human", content="来自 messages")])

        @agent(name="state_empty_prompt")
        def run_state_dict(state: dict[str, object]) -> str:
            return "ok"

        run_state_dict({"prompt": "", "messages": [("human", "状态里的消息")]})

        # P1 #2: dataclass and Pydantic-style state containers
        @agent(name="dataclass_state")
        def run_dc_state(state: AgentStateDC, config: dict[str, object]) -> str:
            return "ok"

        run_dc_state(AgentStateDC(messages=[SimpleNamespace(type="human", content="dataclass 消息")]), {"k": "v"})

        @agent(name="pydantic_state")
        def run_pyd_state(input: PydanticStyleState) -> str:
            return "ok"

        run_pyd_state(PydanticStyleState(messages=[SimpleNamespace(type="human", content="pydantic 消息")]))

        # P1 #3: *args (VAR_POSITIONAL) unwrapping & empty *args
        @agent(name="var_pos")
        def run_var_pos(*args: object, **kwargs: object) -> str:
            return "ok"

        run_var_pos("变长单字符串")
        run_var_pos([SimpleNamespace(type="human", content="变长消息列表")], client=FakeClient())
        run_var_pos()

        # P1 #4: non-Mapping domain DTOs with .type/.content must NOT be misclassified
        @agent(name="ticket_dto")
        def run_ticket(item: TicketDTO) -> str:
            return "ok"

        run_ticket(TicketDTO(type="user", content="disk full", ticket_id="INC-1", priority=1))

        @task(name="rag_docs")
        def run_rag(docs: list[RagDocDTO]) -> str:
            return "ok"

        run_rag([RagDocDTO(type="model", content="chunk1", source="wiki", score=0.9)])

        # P1 #5: 2-tuple ("system", "prod") must not swallow question or act as standalone message
        @agent(name="tuple_pair")
        def run_tuple_pair(env_tag: tuple[str, str], city_question: str) -> str:
            return "ok"

        run_tuple_pair(("system", "prod"), "深圳天气")

        @llm(provider="openai")
        def run_llm_pairs(messages: object):
            return {
                "id": "r1",
                "model": "gpt-4o",
                "choices": [{"finish_reason": BadBool(), "message": {"role": "", "content": "ok"}}],
            }

        run_llm_pairs([("model", "gpt-4o"), ("user", "alice")])

        # P1 #6: RaisingProxy + EvilMappingWithRole + unhashable part type
        @agent(name="raising_proxy")
        def run_proxy(proxy: object, topic: str, client: object) -> str:
            return "ok"

        run_proxy(RaisingProxy(), "真实问题", FakeClient())

        @agent(name="evil_role_map")
        def run_evil_role(msg: object) -> str:
            return "ok"

        run_evil_role(EvilMappingWithRole())

        @llm(provider="openai")
        def run_unhashable_parts(messages: object):
            return {"role": "assistant", "parts": [{"type": ["unhashable"]}], "finish_reason": BadBool()}

        run_unhashable_parts([{"role": "user", "content": "hi"}])
    finally:
        bkm_llm_sdk.shutdown()

    finished = mem.get_finished_spans()
    # 15 calls total
    assert len(finished) == 15

    # P1 #1 assertions
    s0 = dict(finished[0].attributes or {})
    assert json.loads(str(s0["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "真实提问"}]}
    ]
    s1 = dict(finished[1].attributes or {})
    assert json.loads(str(s1["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "来自 messages"}]}
    ]
    s2 = dict(finished[2].attributes or {})
    assert json.loads(str(s2["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "状态里的消息"}]}
    ]

    # P1 #2 assertions
    s3 = dict(finished[3].attributes or {})
    assert json.loads(str(s3["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "dataclass 消息"}]}
    ]
    s4 = dict(finished[4].attributes or {})
    assert json.loads(str(s4["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "pydantic 消息"}]}
    ]

    # P1 #3 assertions
    s5 = dict(finished[5].attributes or {})
    assert json.loads(str(s5["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "变长单字符串"}]}
    ]
    s6 = dict(finished[6].attributes or {})
    assert json.loads(str(s6["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "变长消息列表"}]}
    ]
    assert "gen_ai.input.messages" not in dict(finished[7].attributes or {})

    # P1 #4 assertions (domain DTOs preserved as JSON, not stripped to chat message)
    s8_in = json.loads(str((finished[8].attributes or {})["gen_ai.input.messages"]))
    assert s8_in[0]["role"] == "user"
    assert "INC-1" in s8_in[0]["parts"][0]["content"]
    s9_in = json.loads(str((finished[9].attributes or {})["gen_ai.input.messages"]))
    assert s9_in[0]["role"] == "user"
    assert "wiki" in s9_in[0]["parts"][0]["content"]

    # P1 #5 & P2 #7 assertions
    s10_in = json.loads(str((finished[10].attributes or {})["gen_ai.input.messages"]))
    assert s10_in[0]["role"] == "user"
    assert "深圳天气" in s10_in[0]["parts"][0]["content"]
    s11_attrs = dict(finished[11].attributes or {})
    s11_in = json.loads(str(s11_attrs["gen_ai.input.messages"]))
    assert s11_in == [{"role": "user", "parts": [{"type": "text", "content": '[["model","gpt-4o"],["user","alice"]]'}]}]
    s11_out = json.loads(str(s11_attrs["gen_ai.output.messages"]))
    assert s11_out[0]["role"] == "assistant"
    assert s11_out[0]["finish_reason"] == "stop"

    # P1 #6 assertions (fail-open without aborting filter or leaking FakeClient)
    s12_in = json.loads(str((finished[12].attributes or {})["gen_ai.input.messages"]))
    assert s12_in == [{"role": "user", "parts": [{"type": "text", "content": "真实问题"}]}]
    assert "gen_ai.input.messages" in dict(finished[13].attributes or {})
    s14_out = json.loads(str((finished[14].attributes or {})["gen_ai.output.messages"]))
    assert s14_out[0]["finish_reason"] == "stop"

    # P2 #8 assertion: tuple message preserves finish_reason
    from bkm_llm_sdk.decorators._messages import _normalize_single_message

    assert _normalize_single_message(("assistant", "hello"), finish_reason="stop") == {
        "role": "assistant",
        "parts": [{"type": "text", "content": "hello"}],
        "finish_reason": "stop",
    }


def test_agent_input_round2_state_domain_varpos_and_subclass_regressions() -> None:
    import dataclasses

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="adv-r2-test",
        disable_batch=True,
        capture_content=True,
        exporter=mem,
        instrumentors=[],
    )
    try:

        class FakeClient:
            pass

        class FakeGraph:
            pass

        class BadBool:
            def __bool__(self) -> bool:
                raise RuntimeError("boom bool")

            def __str__(self) -> str:
                return "stop"

        @dataclasses.dataclass
        class SearchState:
            messages: list[object] = dataclasses.field(default_factory=list)
            city: str = ""

        # Simulate subclass of a langchain module class defined in user code
        lc_base_mod = type("FakeBaseMessage", (), {"__module__": "langchain_core.messages.human"})

        class AppHumanMessage(lc_base_mod):  # type: ignore[valid-type,misc]
            def __init__(self, content: str, tenant_id: str = "t1") -> None:
                self.type = "human"
                self.content = content
                self.tenant_id = tenant_id

        @agent(name="state_empty_msgs_with_domain")
        def run_state_domain(state: object) -> str:
            return "ok"

        run_state_domain({"messages": [], "city": "深圳", "date": "2026-11-26"})
        run_state_domain(SearchState(city="深圳"))

        @llm(provider="openai")
        def run_prenorm_bad_bool(messages: object):
            return {"role": "assistant", "parts": [{"type": "text", "content": "ok"}], "finish_reason": BadBool()}

        run_prenorm_bad_bool([{"role": "user", "content": "hi"}])

        @agent(name="varpos_only")
        def run_varpos_only(*args: object) -> str:
            return "ok"

        run_varpos_only(FakeClient())

        @agent(name="varpos_extra")
        def run_varpos_extra(*args: object, extra_tag: str | None = None) -> str:
            return "ok"

        run_varpos_extra(FakeClient(), FakeGraph())
        run_varpos_extra([SimpleNamespace(type="human", content="变长带扩展字段")], extra_tag="v1")
        run_varpos_extra(SimpleNamespace(type="human", content="独立消息加meta"), "meta")

        @agent(name="lc_subclass")
        def run_lc_subclass(messages: list[object]) -> str:
            return "ok"

        run_lc_subclass([AppHumanMessage("子类消息", tenant_id="bk")])
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 8

    # R2-P1 #1: empty messages/prompt must not erase city/date in state dict or dataclass
    s0_in = json.loads(str((spans[0].attributes or {})["gen_ai.input.messages"]))
    assert json.loads(s0_in[0]["parts"][0]["content"]) == {"messages": [], "city": "深圳", "date": "2026-11-26"}
    s1_in = json.loads(str((spans[1].attributes or {})["gen_ai.input.messages"]))
    assert "深圳" in s1_in[0]["parts"][0]["content"]

    # R2-P1 #2: pre-normalized parts + BadBool finish_reason succeeds fail-open
    s2_out = json.loads(str((spans[2].attributes or {})["gen_ai.output.messages"]))
    assert s2_out == [{"role": "assistant", "parts": [{"type": "text", "content": "ok"}], "finish_reason": "stop"}]

    # R2-P2 #3: single & multi *args helper omission + extra_tag + message sequence & standalone message
    assert "gen_ai.input.messages" not in dict(spans[3].attributes or {})
    assert "gen_ai.input.messages" not in dict(spans[4].attributes or {})
    assert json.loads(str((spans[5].attributes or {})["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "变长带扩展字段"}]}
    ]
    assert json.loads(str((spans[6].attributes or {})["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "独立消息加meta"}]}
    ]

    # R2-P2 #4: custom subclass inheriting from langchain_core module class recognized cleanly
    assert json.loads(str((spans[7].attributes or {})["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "子类消息"}]}
    ]


def test_p0_spec_compliance_and_stream_bugfixes() -> None:
    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(
        app_name="p0-fixes-test",
        disable_batch=True,
        capture_content=True,
        exporter=mem,
        instrumentors=[],
    )
    try:

        class FakeHttpResponse:
            status_code = 200
            headers = {"content-type": "application/json"}

            def __enter__(self) -> FakeHttpResponse:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def __iter__(self):
                return iter([b"{}"])

            def json(self) -> dict[str, object]:
                return {"ok": True}

        # P0-1: Anthropic inclusive input_tokens & Gemini inclusive output_tokens (no total_tokens)
        @llm(provider="anthropic", model="claude-3-7-sonnet")
        def run_anthropic(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "usage": {
                    "input_tokens": 20,
                    "cache_read_input_tokens": 100,
                    "cache_creation_input_tokens": 30,
                    "output_tokens": 15,
                },
            }

        @llm(provider="gcp.gemini", model="gemini-2.5-flash")
        def run_gemini(messages: list[dict[str, str]]) -> SimpleNamespace:
            return SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        index=0,
                        finish_reason="STOP",
                        content=SimpleNamespace(role="model", parts=[SimpleNamespace(text="done")]),
                    )
                ],
                usage_metadata=SimpleNamespace(
                    prompt_token_count=50,
                    candidates_token_count=12,
                    thoughts_token_count=8,
                ),
            )

        # P0-2: requests.Response-like HTTP response is NOT treated as an LLM stream
        @llm(provider="openai", model="gpt-4o-mini")
        def run_http_resp(messages: list[dict[str, str]]) -> FakeHttpResponse:
            return FakeHttpResponse()

        # P0-3: Responses API non-text string delta (audio) ignored + no fabricated finish_reason
        @llm(provider="openai", model="gpt-4o")
        def run_responses_audio_stream(messages: list[dict[str, str]]):
            yield SimpleNamespace(type="response.output_text.delta", delta="Hi")
            yield SimpleNamespace(type="response.audio.delta", delta="BASE64AUDIO==")
            yield SimpleNamespace(
                type="response.completed",
                response=SimpleNamespace(status="completed", incomplete_details=None),
            )

        # P0-4: Multi-chunk Gemini streaming tool calls allocate distinct slots (no index 0 collision)
        @llm(provider="gcp.gemini", model="gemini-2.5-flash")
        def run_gemini_multi_tool_stream(messages: list[dict[str, str]]):
            yield SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        index=0,
                        finish_reason=None,
                        content=SimpleNamespace(
                            role="model",
                            parts=[
                                SimpleNamespace(
                                    function_call=SimpleNamespace(name="get_weather", args={"city": "深圳"})
                                )
                            ],
                        ),
                    )
                ]
            )
            yield SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        index=0,
                        finish_reason="STOP",
                        content=SimpleNamespace(
                            role="model",
                            parts=[
                                SimpleNamespace(
                                    function_call=SimpleNamespace(name="get_time", args={"tz": "UTC+8"})
                                )
                            ],
                        ),
                    )
                ]
            )

        # P0-5: Partially non-canonical parts dict is NOT bypassed raw (and role-less parts dict gets default role)
        @llm(provider="openai", model="gpt-4o-mini")
        def run_bad_parts_bypass(messages: list[dict[str, str]]) -> dict[str, object]:
            return {
                "role": "assistant",
                "parts": [
                    {"type": "text", "text": "wrong key"},
                    {"type": "tool_use", "id": "tc-1", "name": "lookup", "input": {"k": 1}},
                ],
            }

        # P0-6: @chain emits invoke_workflow + gen_ai.workflow.name
        @chain(name="weather_pipeline")
        def run_wf(query: str) -> str:
            return f"done:{query}"

        run_anthropic([{"role": "user", "content": "hi"}])
        run_gemini([{"role": "user", "content": "hi"}])
        http_res = run_http_resp([{"role": "user", "content": "hi"}])
        assert isinstance(http_res, FakeHttpResponse)
        list(run_responses_audio_stream([{"role": "user", "content": "hi"}]))
        list(run_gemini_multi_tool_stream([{"role": "user", "content": "hi"}]))
        run_bad_parts_bypass([{"role": "user", "content": "hi"}])
        run_wf("深圳天气")
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    assert len(spans) == 7

    # P0-1
    a0 = dict(spans[0].attributes or {})
    assert a0["gen_ai.usage.input_tokens"] == 150
    assert a0["gen_ai.usage.cache_read.input_tokens"] == 100
    assert a0["gen_ai.usage.cache_write.input_tokens"] == 30
    assert a0["gen_ai.usage.output_tokens"] == 15
    assert "gen_ai.usage.total_tokens" not in a0

    a1 = dict(spans[1].attributes or {})
    assert a1["gen_ai.usage.input_tokens"] == 50
    assert a1["gen_ai.usage.output_tokens"] == 20
    assert a1["gen_ai.usage.reasoning.output_tokens"] == 8
    assert "gen_ai.usage.total_tokens" not in a1

    # P0-2: FakeHttpResponse finished synchronously (already in finished_spans)
    assert spans[2].name == "chat gpt-4o-mini"

    # P0-3
    a3 = dict(spans[3].attributes or {})
    assert "gen_ai.response.finish_reasons" not in a3
    assert json.loads(str(a3["gen_ai.output.messages"])) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "Hi"}]}
    ]

    # P0-4
    a4 = dict(spans[4].attributes or {})
    a4_parts = json.loads(str(a4["gen_ai.output.messages"]))[0]["parts"]
    assert len(a4_parts) == 2
    assert a4_parts[0]["name"] == "get_weather"
    assert json.loads(a4_parts[0]["arguments"]) == {"city": "深圳"}
    assert a4_parts[1]["name"] == "get_time"
    assert json.loads(a4_parts[1]["arguments"]) == {"tz": "UTC+8"}

    # P0-5
    from bkm_llm_sdk.decorators._messages import _normalize_single_message

    a5 = dict(spans[5].attributes or {})
    a5_msgs = json.loads(str(a5["gen_ai.output.messages"]))
    assert a5_msgs[0]["role"] == "assistant"
    assert a5_msgs[0]["parts"][0] == {"type": "text", "content": "wrong key"}
    assert a5_msgs[0]["parts"][1]["type"] == "tool_call"
    assert a5_msgs[0]["parts"][1]["name"] == "lookup"
    roleless_norm = _normalize_single_message({"parts": [{"type": "text", "content": "hi"}]}, default_role="user")
    assert roleless_norm == {"role": "user", "parts": [{"type": "text", "content": "hi"}]}

    # P0-6
    a6 = dict(spans[6].attributes or {})
    assert spans[6].name == "invoke_workflow weather_pipeline"
    assert a6["gen_ai.operation.name"] == "invoke_workflow"
    assert a6["gen_ai.workflow.name"] == "weather_pipeline"
    assert json.loads(str(a6["gen_ai.input.messages"])) == [
        {"role": "user", "parts": [{"type": "text", "content": "深圳天气"}]}
    ]


def test_agent_session_and_user_override_outer_trace_context() -> None:
    from bkm_llm_sdk import trace_context

    mem = InMemorySpanExporter()
    bkm_llm_sdk.init(app_name="ctx-override", disable_batch=True, exporter=mem, instrumentors=[])
    try:

        @tool(name="search")
        def search(q: str) -> str:
            return q

        @agent(name="inner_agent", session_id="inner-sess", user_id="inner-user")
        def run_agent() -> str:
            return search("hi")

        @agent(name="outer_agent", session_id="agent-sess", user_id="agent-user")
        def run_outer_agent() -> str:
            with trace_context(session_id="ctx-sess", user_id="ctx-user"):
                search("inside-ctx")
            return search("after-ctx")

        with trace_context(session_id="outer-sess", user_id="outer-user"):
            run_agent()
            search("sibling")

        with trace_context(session_id="no-baggage-sess", user_id="no-baggage-user", as_baggage=False):
            run_agent()

        run_outer_agent()
    finally:
        bkm_llm_sdk.shutdown()

    spans = mem.get_finished_spans()
    # Case 1: outer trace_context -> inner @agent -> @tool, then sibling @tool
    assert spans[0].name == "execute_tool search"
    assert (spans[0].attributes or {})["gen_ai.conversation.id"] == "inner-sess"
    assert (spans[0].attributes or {})["user.id"] == "inner-user"
    assert spans[1].name == "invoke_agent inner_agent"
    assert (spans[1].attributes or {})["gen_ai.conversation.id"] == "inner-sess"
    assert (spans[1].attributes or {})["user.id"] == "inner-user"
    assert spans[2].name == "execute_tool search"
    assert (spans[2].attributes or {})["gen_ai.conversation.id"] == "outer-sess"
    assert (spans[2].attributes or {})["user.id"] == "outer-user"

    # Case 2: outer trace_context(as_baggage=False) -> inner @agent -> @tool
    assert spans[3].name == "execute_tool search"
    assert (spans[3].attributes or {})["gen_ai.conversation.id"] == "inner-sess"
    assert (spans[3].attributes or {})["user.id"] == "inner-user"

    # Case 3: outer @agent -> inner trace_context -> @tool, then @tool after trace_context
    assert spans[5].name == "execute_tool search"
    assert (spans[5].attributes or {})["gen_ai.conversation.id"] == "ctx-sess"
    assert (spans[5].attributes or {})["user.id"] == "ctx-user"
    assert spans[6].name == "execute_tool search"
    assert (spans[6].attributes or {})["gen_ai.conversation.id"] == "agent-sess"
    assert (spans[6].attributes or {})["user.id"] == "agent-user"
