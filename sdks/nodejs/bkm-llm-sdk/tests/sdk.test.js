// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

const test = require("node:test");
const assert = require("node:assert/strict");
const { context, trace, propagation, metrics } = require("@opentelemetry/api");
const { logs } = require("@opentelemetry/api-logs");
const { TracerProvider, SimpleSpanProcessor, InMemorySpanExporter } = require("@opentelemetry/sdk-trace");
const sdk = require("..");
const capture = require("./capture");
test("identity is scoped to the current asynchronous call, including native spans", async (t) => {
  const { spans } = capture(t);
  await Promise.all(
    ["a", "b"].map((sessionId) =>
      sdk.traceContext(
        { sessionId, userId: 0, attributes: { tenant: sessionId } },
        sdk.agent(async () => {
          await new Promise((resolve) => setImmediate(resolve));
          const carrier = {};
          propagation.inject(context.active(), carrier);
          assert.match(carrier.baggage, new RegExp(`gen_ai.conversation.id=${sessionId}`));
          assert.ok(!carrier.baggage.includes("tenant"));
          trace.getTracer("app").startSpan("nested").end();
          sdk.annotate({ outputData: "override" });
          return "ignored";
        }),
      ),
    ),
  );
  assert.equal(trace.getActiveSpan(), undefined);
  assert.equal(await sdk.forceFlush(), true);
  assert.equal(spans.length, 4);
  for (const child of spans.filter((s) => s.name === "nested")) {
    const root = spans.find((s) => s.spanContext().spanId === child.parentSpanContext.spanId);
    assert.equal(child.spanContext().traceId, root.spanContext().traceId);
    assert.equal(child.attributes["gen_ai.conversation.id"], root.attributes.tenant);
    assert.equal(child.attributes["user.id"], "0");
    assert.match(root.attributes["gen_ai.output.messages"], /override/);
  }
});
test("method decorators preserve this, method names and the async parent span", async (t) => {
  const { spans } = capture(t);
  // A preceding decorator can replace the function without preserving its name.
  const service = {
    unit: "°C",
    weather: sdk.tool(
      function replacement(temp) {
        return temp + this.unit;
      },
      { kind: "method", name: "weather" },
    ),
    run: sdk.agent({ name: "assistant" })(
      async function () {
        await Promise.resolve();
        return this.weather(26);
      },
      { kind: "method", name: "run" },
    ),
  };
  assert.equal(await service.run(), "26°C");
  await sdk.forceFlush();
  assert.equal(spans.length, 2);
  const tool = spans.find((s) => s.attributes["gen_ai.tool.name"] === "weather");
  const agent = spans.find((s) => s.attributes["gen_ai.operation.name"] === "invoke_agent");
  assert.equal(agent.attributes["gen_ai.agent.name"], "assistant");
  assert.equal(tool.parentSpanContext.spanId, agent.spanContext().spanId);
});
test("stream preserves generator protocol, handles empty choices and tool deltas", async (t) => {
  const { spans } = capture(t);
  const generate = sdk.llm(async function* (request) {
    const sent = yield { choices: [{ delta: { role: "assistant" } }] };
    assert.equal(sent, 42);
    try {
      yield {
        choices: [
          {
            delta: {
              tool_calls: [{ index: 0, id: "c1", function: { name: "lookup", arguments: '{"id":' } }],
            },
          },
        ],
      };
    } catch (error) {
      assert.equal(error.message, "resume");
    }
    yield {
      choices: [
        { finish_reason: "tool_calls", delta: { tool_calls: [{ index: 0, function: { arguments: "1}" } }] } },
      ],
    };
    yield {
      choices: [],
      usage: {
        prompt_tokens: 10,
        completion_tokens: 7,
        prompt_tokens_details: { cached_tokens: 4 },
        completion_tokens_details: { reasoning_tokens: 2 },
      },
    };
    return 99;
  });
  const stream = generate({
    model: "sample",
    messages: [
      { role: "system", content: "rules" },
      { role: "user", content: "hello" },
    ],
  });
  await stream.next();
  await stream.next(42);
  await stream.throw(new Error("resume"));
  await stream.next();
  assert.deepEqual(await stream.next(), { done: true, value: 99 });
  await sdk.forceFlush();
  const a = spans[0].attributes;
  assert.equal(a["gen_ai.usage.input_tokens"], 10);
  assert.equal(a["gen_ai.usage.output_tokens"], 7);
  assert.equal(a["gen_ai.usage.cache_read.input_tokens"], 4);
  assert.equal(a["gen_ai.usage.reasoning.output_tokens"], 2);
  assert.deepEqual(a["gen_ai.response.finish_reasons"], ["tool_call"]);
  assert.ok(a["gen_ai.response.time_to_first_chunk"] >= 0);
  assert.deepEqual(JSON.parse(a["gen_ai.output.messages"])[0].parts[0], {
    type: "tool_call",
    name: "lookup",
    id: "c1",
    arguments: { id: 1 },
  });
  assert.match(a["gen_ai.system_instructions"], /rules/);
});
test("captureContent false keeps identifiers and usage while removing legacy content and errors", async (t) => {
  const { spans, requests } = capture(t, { traces: { exporter: { captureContent: false } } });
  sdk.tool(function lookup() {
    return "secret";
  })({ tool_call_id: "abc", query: "secret" });
  sdk.llm(() => ({ choices: [{ message: { content: "secret" } }], usage: { prompt_tokens: 2 } }))("secret");
  const err = new TypeError("secret");
  assert.throws(
    sdk.task(() => {
      trace
        .getActiveSpan()
        .setAttribute("gcp.vertex.agent.llm_request", "secret")
        .addEvent("test", { "gen_ai.tool.call.arguments": "secret" });
      sdk.annotate({ inputData: "secret" });
      throw err;
    }),
    (e) => e === err,
  );
  await sdk.forceFlush();
  assert.equal(spans.length, 3);
  assert.equal(spans[0].attributes["gen_ai.tool.call.id"], "abc");
  assert.equal(spans[1].attributes["gen_ai.usage.input_tokens"], 2);
  assert.equal(spans[2].attributes["error.type"], "TypeError");
  assert.ok(requests.every((r) => !r.body.includes("secret")));
});
test("normalization preserves canonical values, valid JSON and original attributes", () => {
  const raw = {
    "gen_ai.session.id": "old",
    "gen_ai.conversation.id": "new",
    "gen_ai.response.time_to_first_token": 500000000,
    "gen_ai.input.messages": JSON.stringify([
      { role: "user", parts: [{ type: "base64_blob", content: "a".repeat(100) }] },
    ]),
  };
  const a = sdk.normalizeAttributes(raw, { maxContentLength: 90 });
  assert.equal(a["gen_ai.conversation.id"], "new");
  assert.equal(a["gen_ai.response.time_to_first_chunk"], 0.5);
  assert.equal(JSON.parse(a["gen_ai.input.messages"])[0].parts[0].type, "blob");
  assert.ok(a["gen_ai.input.messages"].length <= 90);
  assert.ok(raw["gen_ai.input.messages"].length > 90);
  assert.equal(sdk.normalizeAttributes(raw, { maxContentLength: 2 })["gen_ai.input.messages"], undefined);
});
test("OpenAI client preserves lazy responses and tracks chat, SSE and embeddings", async (t) => {
  const { ProtobufMetricsSerializer } = require("@opentelemetry/otlp-transformer");
  const serialize = ProtobufMetricsSerializer.serializeRequest;
  const points = [];
  t.mock.method(ProtobufMetricsSerializer, "serializeRequest", (batch) => {
    for (const scope of batch.scopeMetrics) {
      for (const metric of scope.metrics) {
        if (metric.descriptor.name === "gen_ai.client.token.usage") points.push(...metric.dataPoints);
      }
    }
    return serialize(batch);
  });
  const { spans, active } = capture(t);
  assert.deepEqual(active, ["openai"]);
  const { OpenAI } = require("openai");
  const client = new OpenAI({
    apiKey: "fake",
    fetch: async (url, options) => {
      const body = JSON.parse(options.body);
      if (body.stream) {
        return new Response('data: {"choices":[{"delta":{"content":"chunk"}}]}\n\ndata: [DONE]\n\n', {
          headers: { "content-type": "text/event-stream" },
        });
      }
      return Response.json(
        body.input
          ? { data: [], usage: { prompt_tokens: 4 } }
          : {
              choices: [{ message: { content: "hello" } }],
              usage: { prompt_tokens: 100, completion_tokens: 20 },
            },
      );
    },
  });
  const params = { model: "demo", messages: [] };
  const { data } = await client.chat.completions.create(params).withResponse();
  assert.equal(data.choices[0].message.content, "hello");
  const raw = await client.chat.completions.create(params).asResponse();
  assert.deepEqual(await raw.json(), data);
  const stream = await client.chat.completions.create({ ...params, stream: true });
  for await (const part of stream) assert.equal(part.choices[0].delta.content, "chunk");
  await client.embeddings.create({ model: "demo", input: "foo" });
  const rawStream = await client.chat.completions.create({ ...params, stream: true });
  assert.match(await new Response(rawStream.toReadableStream()).text(), /chunk/);
  const split = await client.chat.completions.create({ ...params, stream: true });
  for (const branch of split.tee()) {
    for await (const part of branch) assert.equal(part.choices[0].delta.content, "chunk");
  }
  const parsed = await client.chat.completions.parse(params);
  assert.equal(parsed.choices[0].message.content, "hello");
  await sdk.forceFlush();
  assert.equal(spans.length, 7);
  for (const i of [0, 6]) {
    assert.equal(spans[i].attributes["gen_ai.usage.input_tokens"], 100);
    assert.equal(spans[i].attributes["gen_ai.usage.output_tokens"], 20);
  }
  for (const i of [2, 4, 5]) {
    assert.equal(JSON.parse(spans[i].attributes["gen_ai.output.messages"])[0].parts[0].content, "chunk");
  }
  assert.equal(spans[3].attributes["gen_ai.usage.input_tokens"], 4);
  assert.deepEqual(
    points.map(({ attributes, value }) => [
      attributes["gen_ai.operation.name"],
      attributes["gen_ai.token.type"],
      value.count,
      value.sum,
    ]),
    [
      ["chat", "input", 2, 200],
      ["chat", "output", 2, 40],
      ["embeddings", "input", 1, 4],
    ],
  );
});
test("all three OTLP signals use explicit headers and the same endpoint prefix", async (t) => {
  const { requests } = capture(t, {
    endpoint: "https://collector.invalid/apm/v1/logs/",
    apiKey: "fallback",
    headers: { "X-BK-Token": "explicit" },
  });
  sdk.task(() => 42)();
  logs.getLogger("test").emit({ body: "log message" });
  metrics.getMeter("test").createCounter("work").add(1);
  assert.equal(await sdk.forceFlush(), true);
  assert.deepEqual(requests.map((r) => r.url.pathname).sort(), [
    "/apm/v1/logs",
    "/apm/v1/metrics",
    "/apm/v1/traces",
  ]);
  for (const r of requests) {
    assert.equal(r.headers.get("x-bk-token"), "explicit");
    assert.equal(r.headers.get("content-type"), "application/x-protobuf");
    assert.ok(r.body.length > 0);
  }
});
test("host tracer remains functional after shutdown", async (t) => {
  const memory = new InMemorySpanExporter();
  const host = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: memory })] });
  assert.ok(trace.setGlobalTracerProvider(host));
  t.after(async () => {
    trace.disable();
    await host.shutdown();
  });
  const { requests } = capture(t, { logs: { enabled: false }, metrics: { enabled: false } });
  sdk.task(() => 42)();
  await sdk.shutdown();
  trace.getTracer("host").startSpan("after").end();
  await host.forceFlush();
  assert.equal(memory.getFinishedSpans().length, 2);
  assert.equal(requests.length, 0);
});
test("rejects invalid content policies before registering providers and respects disabled signals", async (t) => {
  assert.throws(() => sdk.init({ traces: { exporter: { capture_content: false } } }), /Unknown/);
  assert.throws(() => sdk.init({ traces: { exporter: { captureContent: "false" } } }), TypeError);
  assert.throws(() => sdk.init({ traces: { exporter: { maxContentLength: 0 } } }), RangeError);
  const { requests } = capture(t, {
    traces: { enabled: false },
    metrics: { enabled: false },
    logs: { enabled: false },
  });
  const original = Promise.resolve(1);
  assert.equal(sdk.llm(() => original)(), original);
  assert.equal(await sdk.forceFlush(), true);
  assert.equal(requests.length, 0);
});
test("sync stream early return closes the span and skips empty role frames", async (t) => {
  const { spans } = capture(t);
  const stream = sdk.llm(function* () {
    yield { choices: [{ delta: { role: "assistant" } }] };
  })();
  stream.next();
  assert.deepEqual(stream.return("done"), { done: true, value: "done" });
  await sdk.forceFlush();
  assert.equal(spans.length, 1);
  assert.equal(spans[0].attributes["gen_ai.response.time_to_first_chunk"], undefined);
});

test("explicit client instrumentation is reversible and avoids duplicate model spans", async (t) => {
  const { spans } = capture(t, { instrumentations: { openai: false } });
  const create = async () => ({ choices: [{ message: { content: "ok" } }] });
  const client = { chat: { completions: { create } }, embeddings: { create } };
  const undo = sdk.instrumentOpenAI(client);
  const run = sdk.llm((body) => client.chat.completions.create(body));
  await sdk.traceContext({ sessionId: "local", userId: "u", asBaggage: false }, () => {
    assert.equal(propagation.getBaggage(context.active()).getEntry("user.id"), undefined);
    return run({ model: "test" });
  });
  undo();
  assert.equal(client.chat.completions.create, create);
  await sdk.forceFlush();
  assert.equal(spans.length, 1);
  assert.equal(spans[0].attributes["gen_ai.conversation.id"], "local");
});
test("public package entry, streamed agent output and string headers", async (t) => {
  assert.throws(() => require("@blueking/bkm-llm-sdk/dist/context"), {
    code: "ERR_PACKAGE_PATH_NOT_EXPORTED",
  });
  assert.equal(require("@blueking/bkm-llm-sdk").runtime, undefined);
  const { spans, requests } = capture(t, {
    headers: "x-route=alpha%20beta,X-BK-Token=explicit",
    apiKey: "unused",
  });
  const run = sdk.agent(function* () {
    yield "first";
    yield "second";
  });
  assert.deepEqual([...run()], ["first", "second"]);
  await sdk.forceFlush();
  assert.match(spans[0].attributes["gen_ai.output.messages"], /firstsecond/);
  assert.equal(requests[0].headers.get("x-route"), "alpha beta");
  assert.equal(requests[0].headers.get("x-bk-token"), "explicit");
});

test("input overrides replace system instructions and tool arguments even on failure", async (t) => {
  const { spans, requests } = capture(t);
  sdk.llm(() => {
    sdk.annotate({ inputData: "safe" });
    return {
      usage: { input_tokens: 8, input_tokens_details: { cached_tokens: 4, cache_creation_tokens: 1 } },
    };
  })({ system: "private", query: "private", max_completion_tokens: 9, temperature: 0 });
  const tool = sdk.tool(() => {
    sdk.annotate({ inputData: "safe" });
    throw new Error("failure");
  });
  assert.throws(() => tool({ call_id: "abc", secret: "private" }), /failure/);
  sdk.agent(() => "ok")({ prompt: "safe", apiKey: "private" });
  await sdk.forceFlush();
  assert.equal(spans.length, 3);
  for (const span of spans) assert.match(span.attributes["gen_ai.input.messages"], /safe/);
  for (const request of requests) assert.ok(!request.body.includes("private"));
  assert.equal(spans[1].attributes["gen_ai.tool.call.id"], "abc");
  const attrs = spans[0].attributes;
  assert.equal(attrs["gen_ai.request.temperature"], 0);
  assert.equal(attrs["gen_ai.request.max_tokens"], 9);
  assert.equal(attrs["gen_ai.usage.cache_read.input_tokens"], 4);
  assert.equal(attrs["gen_ai.usage.cache_write.input_tokens"], 1);
});

test("OTel resource and compression settings do not import environmental headers", async (t) => {
  const env = process.env;
  t.after(() => {
    process.env = env;
  });
  process.env = {
    ...env,
    OTEL_RESOURCE_ATTRIBUTES: "service.name=from-resource,team=demo",
    OTEL_EXPORTER_OTLP_TRACES_COMPRESSION: "gzip",
    OTEL_EXPORTER_OTLP_HEADERS: "x-private=private",
  };
  delete process.env.OTEL_SERVICE_NAME;
  const { spans, requests } = capture(t);
  sdk.task(() => "ok")();
  assert.equal(await sdk.forceFlush(), true);
  assert.equal(spans[0].resource.attributes["service.name"], "from-resource");
  assert.equal(spans[0].resource.attributes.team, "demo");
  const req = requests.find((r) => r.url.pathname.endsWith("/traces"));
  assert.equal(req.headers.get("x-private"), null);
  assert.equal(req.headers.get("content-encoding"), "gzip");
  assert.ok(require("node:zlib").gunzipSync(req.body).includes("from-resource"));
});

test("normalization truncates nested tool arguments and drops oldest messages instead of omitting all", () => {
  const nested = JSON.stringify([
    {
      role: "assistant",
      parts: [
        {
          type: "tool_call",
          id: "c1",
          name: "run_sql",
          arguments: { sql: `SELECT ${"a".repeat(200)}` },
        },
      ],
    },
  ]);
  const a = sdk.normalizeAttributes({ "gen_ai.input.messages": nested }, { maxContentLength: 130 });
  assert.ok(a["gen_ai.input.messages"]);
  assert.ok(a["gen_ai.input.messages"].length <= 130);
  const parsedNested = JSON.parse(a["gen_ai.input.messages"]);
  assert.equal(parsedNested[0].parts[0].name, "run_sql");
  assert.ok(parsedNested[0].parts[0].arguments.sql.startsWith("SELECT"));

  const multiTurn = JSON.stringify(
    Array.from({ length: 1000 }, (_, i) => ({
      role: "user",
      parts: [{ type: "text", content: `turn-${i}-payload` }],
    })),
  );
  const b = sdk.normalizeAttributes({ "gen_ai.input.messages": multiTurn }, { maxContentLength: 160 });
  assert.ok(b["gen_ai.input.messages"]);
  assert.ok(b["gen_ai.input.messages"].length <= 160);
  const parsedTurns = JSON.parse(b["gen_ai.input.messages"]);
  assert.equal(parsedTurns.length, 2);
  assert.match(parsedTurns.at(-1).parts[0].content, /^turn-999/);
});

test("BkGenAiSpanExporter fails open per span and keeps shadowed properties enumerable", () => {
  const exported = [];
  const delegate = {
    export(batch, cb) {
      exported.push(...batch);
      cb({ code: 0 });
    },
    shutdown: async () => {},
  };
  const exporter = new sdk.BkGenAiSpanExporter(delegate);
  const broken = Object.defineProperty({}, "attributes", {
    get() {
      throw new Error("boom");
    },
  });
  const healthy = { attributes: { "gen_ai.system": "openai" }, events: [], links: [] };
  exporter.export([broken, healthy], () => {});
  assert.equal(exported.length, 2);
  assert.equal(exported[0], broken);
  assert.equal(exported[1].attributes["gen_ai.provider.name"], "openai");
  assert.ok(Object.keys(exported[1]).includes("attributes"));

  exported.length = 0;
  const filtered = new sdk.BkGenAiSpanExporter(delegate, { captureContent: false });
  const malformed = {
    attributes: { "gen_ai.input.messages": "private" },
    get events() {
      throw new Error("unreadable events");
    },
  };
  filtered.export([malformed, healthy], () => {});
  assert.equal(exported.length, 1);
  assert.equal(exported[0].attributes["gen_ai.provider.name"], "openai");
});

test("captures reasoning parts, request stream, reasoning level, and tool/agent descriptions", async (t) => {
  const { spans } = capture(t);
  const streamModel = sdk.llm({ model: "r1", provider: "deepseek" })(async function* () {
    yield { choices: [{ delta: { reasoning_content: "step 1, " } }] };
    yield { choices: [{ delta: { reasoning_content: "step 2" } }] };
    yield { choices: [{ delta: { content: "final answer" }, finish_reason: "stop" }] };
  });
  const lookup = sdk.tool({ name: "lookup", description: "look up city weather" })(() => ({ ok: true }));
  const runAgent = sdk.agent({ name: "planner", description: "weather planner" })(async () => {
    for await (const _ of streamModel({ stream: true, reasoning_effort: "high", messages: [] })) {
      /* consume stream */
    }
    return lookup({});
  });
  await runAgent();
  await sdk.forceFlush();
  const chatSpan = spans.find((s) => s.attributes["gen_ai.operation.name"] === "chat");
  const toolSpan = spans.find((s) => s.attributes["gen_ai.operation.name"] === "execute_tool");
  const agentSpan = spans.find((s) => s.attributes["gen_ai.operation.name"] === "invoke_agent");
  assert.equal(chatSpan.attributes["gen_ai.request.stream"], true);
  assert.equal(chatSpan.attributes["gen_ai.request.reasoning.level"], "high");
  assert.deepEqual(JSON.parse(chatSpan.attributes["gen_ai.output.messages"])[0].parts, [
    { type: "reasoning", content: "step 1, step 2" },
    { type: "text", content: "final answer" },
  ]);
  assert.equal(toolSpan.attributes["gen_ai.tool.description"], "look up city weather");
  assert.equal(agentSpan.attributes["gen_ai.agent.description"], "weather planner");
});

test("OTLP endpoint env vars apply when endpoint is omitted and string headers tolerate trailing commas and raw percent", async (t) => {
  const env = process.env;
  t.after(() => {
    process.env = env;
  });
  process.env = {
    ...env,
    OTEL_EXPORTER_OTLP_ENDPOINT: "https://env-collector.invalid/base",
    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT: "https://traces-collector.invalid/custom/traces",
    OTEL_EXPORTER_OTLP_HEADERS: "x-secret=must-not-leak",
  };
  const { requests } = capture(t, {
    apiKey: "tok",
    headers: "x-raw=100%valid, ",
    logs: { enabled: false },
  });
  sdk.task(() => "ok")();
  metrics.getMeter("test").createCounter("c").add(1);
  assert.equal(await sdk.forceFlush(), true);
  const traceReq = requests.find((r) => r.url.hostname === "traces-collector.invalid");
  const metricReq = requests.find((r) => r.url.hostname === "env-collector.invalid");
  assert.ok(traceReq);
  assert.equal(traceReq.url.pathname, "/custom/traces");
  assert.ok(metricReq);
  assert.equal(metricReq.url.pathname, "/base/v1/metrics");
  assert.equal(traceReq.headers.get("x-raw"), "100%valid");
  assert.equal(traceReq.headers.get("x-bk-token"), "tok");
  assert.equal(traceReq.headers.get("x-secret"), null);
});
