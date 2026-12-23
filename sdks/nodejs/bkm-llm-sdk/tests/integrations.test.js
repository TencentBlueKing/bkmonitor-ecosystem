// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

const test = require("node:test");
const assert = require("node:assert/strict");
const sdk = require("..");
const capture = require("./capture");
const op = (s) => s.attributes["gen_ai.operation.name"];

test("Pi Agent Core associates parallel tool calls and separates usage across turns", async (t) => {
  const { Agent } = await import("@earendil-works/pi-agent-core");
  const { createAssistantMessageEventStream } = await import("@earendil-works/pi-ai");
  const { spans } = capture(t);
  let round = 0;
  const agent = new Agent({
    sessionId: "pi-session",
    initialState: {
      systemPrompt: "be helpful",
      tools: [
        {
          name: "lookup",
          label: "lookup",
          description: "test",
          parameters: { type: "object", properties: {} },
          execute: async () => ({ content: [{ type: "text", text: "ok" }], details: {} }),
        },
      ],
    },
    streamFn(model) {
      const s = createAssistantMessageEventStream();
      const first = round++ === 0;
      const message = {
        role: "assistant",
        model: model.id,
        provider: model.provider,
        api: model.api,
        content: first
          ? ["a", "b"].map((id) => ({ type: "toolCall", name: "lookup", id, arguments: {} }))
          : [{ type: "text", text: "answer" }],
        usage: { input: 7, output: 3, cacheRead: 2, cacheWrite: 1, reasoning: 1 },
        stopReason: first ? "toolUse" : "stop",
        timestamp: Date.now(),
      };
      s.push({ type: "start", partial: message });
      if (!first) s.push({ type: "text_delta", delta: "answer", partial: message, contentIndex: 0 });
      s.push({ type: "done", reason: message.stopReason, message });
      s.end();
      return s;
    },
  });
  const original = agent.streamFunction;
  const detach = sdk.instrumentPi(agent);
  assert.equal(sdk.instrumentPi(agent), detach);
  await sdk.traceContext({ userId: "alice" }, () => agent.prompt("hello"));
  await agent.prompt("follow up");
  detach();
  assert.equal(agent.streamFunction, original);
  await agent.prompt("not recorded");
  await sdk.forceFlush();
  assert.equal(spans.length, 7);
  const [followUp, secondRoot] = spans.splice(5);
  assert.match(followUp.attributes["gen_ai.system_instructions"], /be helpful/);
  const inputs = JSON.parse(followUp.attributes["gen_ai.input.messages"]);
  assert.deepEqual(
    inputs.map((m) => m.role),
    ["user", "assistant", "tool", "tool", "assistant", "user"],
  );
  assert.equal(inputs.at(-1).parts[0].content, "follow up");
  assert.deepEqual(JSON.parse(secondRoot.attributes["gen_ai.input.messages"]), inputs.slice(-1));
  const root = spans.find((s) => op(s) === "invoke_agent");
  assert.match(root.attributes["gen_ai.output.messages"], /answer/);
  for (const s of spans) {
    assert.equal(s.attributes["gen_ai.conversation.id"], "pi-session");
    assert.equal(s.attributes["user.id"], "alice");
    if (s !== root) assert.equal(s.parentSpanContext.spanId, root.spanContext().spanId);
  }
  const chats = spans.filter((s) => op(s) === "chat");
  assert.equal(chats.length, 2);
  assert.equal(chats[0].attributes["gen_ai.agent.name"], "pi");
  assert.equal(chats[0].attributes["gen_ai.usage.input_tokens"], 10);
  assert.equal(chats[1].attributes["gen_ai.usage.output_tokens"], 3);
  assert.ok(chats[1].attributes["gen_ai.response.time_to_first_chunk"] >= 0);
  assert.deepEqual(chats[0].attributes["gen_ai.response.finish_reasons"], ["tool_call"]);
  assert.deepEqual(
    spans
      .filter((s) => op(s) === "execute_tool")
      .map((s) => s.attributes["gen_ai.tool.call.id"])
      .sort(),
    ["a", "b"],
  );
});
test("Vercel AI SDK generates and streams isolated concurrent runs", async (t) => {
  const { generateText, streamText } = await import("ai");
  const { MockLanguageModelV4 } = await import("ai/test");
  const { spans } = capture(t);
  const telemetry = { integrations: [sdk.aiSdkTelemetry()] };
  const finish = {
    finishReason: { unified: "stop" },
    usage: { inputTokens: { total: 7, cacheRead: 2 }, outputTokens: { total: 3, reasoning: 1 } },
  };
  const model = new MockLanguageModelV4({
    doGenerate: async () => ({ ...finish, content: [{ type: "text", text: "ok" }], warnings: [] }),
    doStream: async () => ({
      stream: new ReadableStream({
        start(c) {
          for (const part of [
            { type: "text-start", id: "1" },
            { type: "text-delta", id: "1", delta: "hello" },
            { type: "text-end", id: "1" },
            { type: "finish", ...finish },
          ]) {
            c.enqueue(part);
          }
          c.close();
        },
      }),
    }),
  });
  const [, text] = await Promise.all([
    generateText({ model, telemetry, prompt: "hello" }),
    streamText({ model, telemetry, prompt: "hi" }).text,
  ]);
  assert.equal(text, "hello");
  await sdk.forceFlush();
  assert.equal(spans.length, 4);
  assert.equal(new Set(spans.map((s) => s.spanContext().traceId)).size, 2);
  for (const span of spans.filter((s) => op(s) === "chat")) {
    assert.equal(span.attributes["gen_ai.usage.input_tokens"], 7);
    assert.equal(span.attributes["gen_ai.usage.cache_read.input_tokens"], 2);
    assert.ok(span.parentSpanContext);
  }
});
test("LangGraph and LangChain share callback ancestry", async (t) => {
  const { FakeListChatModel } = await import("@langchain/core/utils/testing");
  const { StateGraph, MessagesAnnotation, START, END } = await import("@langchain/langgraph");
  const { spans } = capture(t);
  const model = new FakeListChatModel({ responses: ["answer"] });
  const graph = new StateGraph(MessagesAnnotation)
    .addNode("ask", async (state, config) => ({ messages: [await model.invoke(state.messages, config)] }))
    .addEdge(START, "ask")
    .addEdge("ask", END)
    .compile();
  await graph.invoke(
    { messages: [{ role: "user", content: "hello" }] },
    { callbacks: [sdk.langChainCallbacks("graph")] },
  );
  await sdk.forceFlush();
  assert.deepEqual(spans.map(op), ["chat", "invoke_agent"]);
  assert.equal(spans[0].parentSpanContext.spanId, spans[1].spanContext().spanId);
  assert.match(spans[0].attributes["gen_ai.output.messages"], /answer/);
});
test("LangChain records only the model-facing tool content", async (t) => {
  const { tool } = await import("@langchain/core/tools");
  const { spans } = capture(t);
  const weather = tool(async () => ["26°C", { debug: "private" }], {
    name: "weather",
    description: "weather",
    schema: { type: "object", properties: {} },
    responseFormat: "content_and_artifact",
  });
  const result = await weather.invoke(
    { type: "tool_call", id: "call1", name: "weather", args: {} },
    { callbacks: [sdk.langChainCallbacks()] },
  );
  assert.equal(result.artifact.debug, "private");
  await sdk.forceFlush();
  assert.equal(spans[0].attributes["gen_ai.tool.call.id"], "call1");
  assert.equal(JSON.parse(spans[0].attributes["gen_ai.tool.call.result"]), "26°C");
});

for (const captureContent of [false, true]) {
  test(`Anthropic Tool Runner respects captureContent=${captureContent} and length limits`, async (t) => {
    const { Anthropic } = require("@anthropic-ai/sdk");
    const { spans } = capture(t, { traces: { exporter: { captureContent, maxContentLength: 48 } } });
    let calls = 0;
    const client = new Anthropic({
      apiKey: "fake",
      openTelemetry: { traces: { enabled: true, contentMode: "content" } },
      fetch: async () => {
        const first = calls++ === 0;
        return Response.json({
          id: `msg${calls}`,
          type: "message",
          role: "assistant",
          model: "claude",
          usage: { input_tokens: 1, output_tokens: 1 },
          stop_reason: first ? "tool_use" : "end_turn",
          content: first
            ? [{ type: "tool_use", id: "call1", name: "weather", input: {} }]
            : [{ type: "text", text: "done" }],
        });
      },
    });
    await client.beta.messages.toolRunner({
      model: "claude",
      max_tokens: 100,
      messages: [{ role: "user", content: "hello" }],
      tools: [
        {
          name: "weather",
          input_schema: { type: "object", properties: {} },
          run: async () => "secret-tool".repeat(20),
        },
      ],
    });
    await sdk.forceFlush();
    const attrs = spans.find((s) => s.attributes["gen_ai.tool.call.id"] === "call1").attributes;
    const content = attrs["anthropic.tool_result.content"];
    if (captureContent) {
      assert.match(content, /secret-tool/);
      assert.ok(content.length <= 48);
    } else {
      assert.equal(content, undefined);
      assert.doesNotMatch(JSON.stringify(spans.map((s) => s.attributes)), /secret-tool/);
    }
  });
}
test("Anthropic and Gemini retain their native responses and report inclusive totals", async (t) => {
  const { Anthropic } = require("@anthropic-ai/sdk");
  const { GoogleGenAI } = require("@google/genai");
  const { spans } = capture(t);
  const a = new Anthropic({
    apiKey: "fake",
    fetch: async () =>
      Response.json({
        model: "claude",
        content: [{ type: "text", text: "hi" }],
        stop_reason: "end_turn",
        usage: {
          input_tokens: 3,
          cache_creation_input_tokens: 1,
          cache_read_input_tokens: 2,
          output_tokens: 4,
        },
      }),
  });
  const undo = sdk.instrumentAnthropic(a);
  const answer = await a.messages.create({
    model: "claude",
    max_tokens: 10,
    messages: [{ role: "user", content: "q" }],
  });
  assert.equal(answer.content[0].text, "hi");
  undo();
  const g = new GoogleGenAI({ apiKey: "fake" });
  const result = {
    candidates: [{ finishReason: "STOP", content: { parts: [{ text: "hello" }] } }],
    usageMetadata: { promptTokenCount: 6, candidatesTokenCount: 2, thoughtsTokenCount: 2 },
  };
  g.models.generateContent = async () => result;
  const detach = sdk.instrumentGemini(g);
  assert.equal(await g.models.generateContent({ model: "gemini", contents: "hello" }), result);
  detach();
  await sdk.forceFlush();
  assert.equal(spans.length, 2);
  for (const s of spans) {
    assert.equal(s.attributes["gen_ai.usage.input_tokens"], 6);
    assert.equal(s.attributes["gen_ai.usage.output_tokens"], 4);
    assert.deepEqual(s.attributes["gen_ai.response.finish_reasons"], ["stop"]);
  }
});
test("Pi extension honors session context, strips payloads and detaches listeners", async (t) => {
  const { spans, requests } = capture(t, { traces: { exporter: { captureContent: false } } });
  const listeners = new Map();
  const pi = {
    on(type, fn) {
      listeners.set(type, fn);
      return () => listeners.delete(type);
    },
  };
  const detach = sdk.instrumentPi(pi);
  const ctx = {
    sessionManager: { getSessionId: () => "pi-extension" },
    model: { id: "example", provider: "demo" },
  };
  const emit = (type, event = {}) => listeners.get(type)({ type, ...event }, ctx);
  emit("agent_start");
  emit("turn_start");
  emit("message_end", { message: { role: "user", content: "private-input" } });
  emit("message_end", { message: { role: "assistant", stopReason: "aborted", content: "private-output" } });
  emit("agent_end");
  detach();
  assert.equal(listeners.size, 0);
  await sdk.forceFlush();
  assert.equal(spans.length, 2);
  for (const s of spans) {
    assert.equal(s.attributes["gen_ai.conversation.id"], "pi-extension");
    assert.equal(s.attributes["error.type"], "aborted");
  }
  assert.ok(requests.every((r) => !r.body.includes("private-")));
});
test("AI SDK tool results correlate by id and totals are not accumulated twice", async (t) => {
  const { generateText, tool, jsonSchema, stepCountIs } = await import("ai");
  const { MockLanguageModelV4 } = await import("ai/test");
  const { spans } = capture(t);
  let i = 0;
  const model = new MockLanguageModelV4({
    doGenerate: async () => {
      const first = i++ === 0;
      return {
        content: first
          ? [{ type: "tool-call", toolCallId: "call1", toolName: "weather", input: "{}" }]
          : [{ type: "text", text: "ok" }],
        finishReason: { unified: first ? "tool-calls" : "stop" },
        usage: { inputTokens: { total: 2 }, outputTokens: { total: 3 } },
        warnings: [],
      };
    },
  });
  await generateText({
    telemetry: { integrations: [sdk.aiSdkTelemetry()] },
    model,
    prompt: "hi",
    tools: {
      weather: tool({ inputSchema: jsonSchema({ type: "object", properties: {} }), execute: async () => 42 }),
    },
    stopWhen: stepCountIs(2),
  });
  await sdk.forceFlush();
  assert.deepEqual(spans.map(op), ["chat", "execute_tool", "chat", "invoke_agent"]);
  assert.equal(spans[1].attributes["gen_ai.tool.call.id"], "call1");
  assert.equal(spans[1].attributes["gen_ai.tool.call.result"], "42");
  const input = JSON.parse(spans[2].attributes["gen_ai.input.messages"]);
  assert.deepEqual(
    input.slice(-2).flatMap((m) => m.parts),
    [
      { type: "tool_call", id: "call1", name: "weather", arguments: {} },
      { type: "tool_call_response", id: "call1", response: 42 },
    ],
  );
  assert.equal(spans[2].attributes["gen_ai.usage.input_tokens"], 2);
});

test("Anthropic adapter (openTelemetry: false) handles non-stream and stream with thinking, tools, and cache tokens", async (t) => {
  const { Anthropic } = require("@anthropic-ai/sdk");
  const { spans } = capture(t, { instrumentations: { openai: false } });
  const a = new Anthropic({
    apiKey: "fake",
    openTelemetry: false,
    fetch: async (_url, options) => {
      const body = JSON.parse(options.body);
      if (body.stream) {
        const sse = [
          'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_s1","model":"claude-sonnet","usage":{"input_tokens":5,"cache_read_input_tokens":3,"cache_creation_input_tokens":2,"output_tokens":1}}}\n\n',
          'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}\n\n',
          'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"plan first"}}\n\n',
          'event: content_block_start\ndata: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"tu_1","name":"weather","input":{}}}\n\n',
          'event: content_block_delta\ndata: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"city\\":\\"SZ\\"}"}}\n\n',
          'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":9}}\n\n',
          'event: message_stop\ndata: {"type":"message_stop"}\n\n',
        ].join("");
        return new Response(sse, { headers: { "content-type": "text/event-stream" } });
      }
      return Response.json({
        id: "msg_1",
        model: "claude-sonnet",
        content: [
          { type: "thinking", thinking: "let me think" },
          { type: "text", text: "sunny" },
        ],
        stop_reason: "end_turn",
        usage: {
          input_tokens: 4,
          cache_read_input_tokens: 2,
          cache_creation_input_tokens: 1,
          output_tokens: 6,
        },
      });
    },
  });
  const undo = sdk.instrumentAnthropic(a);
  const res = await a.messages.create({
    model: "claude-sonnet",
    max_tokens: 64,
    system: "be brief",
    messages: [{ role: "user", content: "weather?" }],
  });
  assert.equal(res.content[1].text, "sunny");
  const stream = await a.messages.create({
    model: "claude-sonnet",
    max_tokens: 64,
    stream: true,
    messages: [{ role: "user", content: "weather?" }],
  });
  for await (const _ of stream) {
    /* consume SSE */
  }
  undo();
  await sdk.forceFlush();
  assert.equal(spans.length, 2);
  const syncSpan = spans[0].attributes;
  assert.equal(syncSpan["gen_ai.usage.input_tokens"], 7);
  assert.equal(syncSpan["gen_ai.usage.output_tokens"], 6);
  assert.equal(syncSpan["gen_ai.usage.cache_read.input_tokens"], 2);
  assert.equal(syncSpan["gen_ai.usage.cache_write.input_tokens"], 1);
  assert.deepEqual(JSON.parse(syncSpan["gen_ai.output.messages"])[0].parts, [
    { type: "reasoning", content: "let me think" },
    { type: "text", content: "sunny" },
  ]);
  const streamSpan = spans[1].attributes;
  assert.equal(streamSpan["gen_ai.request.stream"], true);
  assert.equal(streamSpan["gen_ai.usage.input_tokens"], 10);
  assert.equal(streamSpan["gen_ai.usage.output_tokens"], 9);
  assert.deepEqual(streamSpan["gen_ai.response.finish_reasons"], ["tool_call"]);
  assert.deepEqual(JSON.parse(streamSpan["gen_ai.output.messages"])[0].parts, [
    { type: "reasoning", content: "plan first" },
    { type: "tool_call", id: "tu_1", name: "weather", arguments: { city: "SZ" } },
  ]);
});

test("Gemini streaming preserves separate tool calls, reasoning text, and multi-turn functionResponse", async (t) => {
  const { spans } = capture(t, { instrumentations: { openai: false } });
  const fakeGemini = {
    models: {
      generateContent: async () => ({
        responseId: "g1",
        modelVersion: "gemini-2.5",
        candidates: [
          {
            index: 0,
            finishReason: "STOP",
            content: {
              parts: [{ thought: true, text: "checking both cities" }, { text: "all clear" }],
            },
          },
        ],
        usageMetadata: { promptTokenCount: 8, candidatesTokenCount: 3, thoughtsTokenCount: 2 },
      }),
      generateContentStream: async function* () {
        yield {
          candidates: [
            {
              index: 0,
              content: {
                parts: [
                  { thought: true, text: "need two lookups" },
                  { functionCall: { id: "c1", name: "toolA", args: { x: 1 } } },
                ],
              },
            },
          ],
        };
        yield {
          responseId: "g2",
          modelVersion: "gemini-2.5",
          candidates: [
            {
              index: 0,
              finishReason: "STOP",
              content: {
                parts: [{ functionCall: { id: "c2", name: "toolB", args: { y: 2 } } }],
              },
            },
          ],
          usageMetadata: { promptTokenCount: 5, candidatesTokenCount: 4 },
        };
      },
    },
  };
  const detach = sdk.instrumentGemini(fakeGemini);
  await fakeGemini.models.generateContent({
    model: "gemini-2.5",
    contents: [
      { role: "user", parts: [{ text: "hi" }] },
      { role: "user", parts: [{ functionResponse: { id: "c1", name: "toolA", response: { temp: 25 } } }] },
    ],
  });
  for await (const _ of fakeGemini.models.generateContentStream({ model: "gemini-2.5", contents: "hi" })) {
    /* consume stream */
  }
  detach();
  await sdk.forceFlush();
  assert.equal(spans.length, 2);
  const syncIn = JSON.parse(spans[0].attributes["gen_ai.input.messages"]);
  assert.equal(syncIn[1].role, "tool");
  assert.deepEqual(syncIn[1].parts[0], { type: "tool_call_response", id: "c1", response: { temp: 25 } });
  assert.deepEqual(JSON.parse(spans[0].attributes["gen_ai.output.messages"])[0].parts, [
    { type: "reasoning", content: "checking both cities" },
    { type: "text", content: "all clear" },
  ]);
  const streamOut = JSON.parse(spans[1].attributes["gen_ai.output.messages"]);
  assert.equal(spans[1].attributes["gen_ai.request.stream"], true);
  assert.deepEqual(streamOut[0].parts, [
    { type: "reasoning", content: "need two lookups" },
    { type: "tool_call", id: "c1", name: "toolA", arguments: { x: 1 } },
    { type: "tool_call", id: "c2", name: "toolB", arguments: { y: 2 } },
  ]);
});

test("LangChain callbacks fail open on malformed events and AI SDK stream marks request.stream", async (t) => {
  const { streamText } = await import("ai");
  const { MockLanguageModelV4 } = await import("ai/test");
  const { spans } = capture(t, { instrumentations: { openai: false } });
  const cb = sdk.langChainCallbacks("safe");
  assert.doesNotThrow(() => cb.handleLLMEnd(null, "missing"));
  assert.doesNotThrow(() => cb.handleToolStart(null, "{bad", "t1"));
  assert.doesNotThrow(() => cb.handleChainEnd(null, "missing"));

  const model = new MockLanguageModelV4({
    doStream: async () => ({
      stream: new ReadableStream({
        start(c) {
          c.enqueue({ type: "reasoning-start", id: "r1" });
          c.enqueue({ type: "reasoning-delta", id: "r1", delta: "thinking..." });
          c.enqueue({ type: "reasoning-end", id: "r1" });
          c.enqueue({ type: "text-start", id: "t1" });
          c.enqueue({ type: "text-delta", id: "t1", delta: "done" });
          c.enqueue({ type: "text-end", id: "t1" });
          c.enqueue({
            type: "finish",
            finishReason: { unified: "stop" },
            usage: { inputTokens: { total: 2 }, outputTokens: { total: 4 } },
          });
          c.close();
        },
      }),
    }),
  });
  assert.equal(
    await streamText({ model, prompt: "hi", telemetry: { integrations: [sdk.aiSdkTelemetry()] } }).text,
    "done",
  );
  await sdk.forceFlush();
  const chat = spans.find((s) => op(s) === "chat");
  assert.equal(chat.attributes["gen_ai.request.stream"], true);
  const parts = JSON.parse(chat.attributes["gen_ai.output.messages"])[0].parts;
  assert.ok(parts.some((p) => p.type === "reasoning" && p.content === "thinking..."));
});
