// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { runtime } from "../context";
import { observe } from "../messages";
import { AgentRun, blocks } from "./events";

type Event = {
  callId: string;
  operationId?: string;
  functionId?: string;
  recordInputs?: boolean;
  recordOutputs?: boolean;
  modelId?: string;
  provider?: string;
  messages?: unknown;
  instructions?: unknown;
  content?: Parameters<typeof blocks>[0];
  text?: string;
  responseId?: string;
  finishReason?: string;
  usage?: {
    inputTokens?: number;
    outputTokens?: number;
    inputTokenDetails?: { cacheReadTokens?: number; cacheWriteTokens?: number };
    outputTokenDetails?: { reasoningTokens?: number };
  };
  performance?: { timeToFirstOutputMs?: number };
  toolCall?: { toolCallId: string; toolName: string; input: unknown };
  toolOutput?: { type: string; output?: unknown };
};

function inputMessages(messages: unknown) {
  if (!Array.isArray(messages)) return messages;
  return messages.map((msg) => {
    if (!Array.isArray(msg?.content) || !["assistant", "tool"].includes(msg.role)) return msg;
    const content: NonNullable<Event["content"]> = msg.content;
    const parts = content.flatMap((part) => {
      const output = part.output;
      if (part.type === "tool-result" && output && typeof output === "object" && "value" in output)
        return blocks([{ ...part, output: output.value }]);
      const converted = blocks([part]);
      return converted.length ? converted : [part];
    });
    return { role: msg.role, parts };
  });
}

// AI SDK's telemetry dispatcher provides a stable callId across multiple model
// invocations. Use per-call usage, never the accumulated onEnd totalUsage.
export function aiSdkTelemetry(name = "ai-sdk") {
  const runs = new Map<string, AgentRun>();
  function finish(event: Pick<Event, "callId" | "text" | "recordOutputs">, error?: string) {
    const run = runs.get(event.callId);
    runs.delete(event.callId);
    run?.end(event.recordOutputs === false ? undefined : event.text, error);
  }
  return {
    onStart(e: Event) {
      observe(() => {
        if (!runtime.tracer || !["ai.generateText", "ai.streamText"].includes(e.operationId ?? "")) return;
        const input =
          e.recordInputs === false || runtime.options.captureContent === false
            ? undefined
            : inputMessages(e.messages);
        runs.set(e.callId, new AgentRun(e.functionId ?? name, input, e.operationId === "ai.streamText"));
      });
    },
    onLanguageModelCallStart(e: Event) {
      observe(() => {
        const capture = e.recordInputs !== false && runtime.options.captureContent !== false;
        const { messages, instructions } = capture ? e : {};
        runs.get(e.callId)?.modelStart(e.modelId, e.provider, inputMessages(messages), instructions);
      });
    },
    onLanguageModelCallEnd(e: Event) {
      const run = runs.get(e.callId);
      if (!run) return;
      const u = e.usage;
      observe(() =>
        run.modelEnd(
          {
            id: e.responseId,
            model: e.modelId,
            usage: {
              input_tokens: u?.inputTokens,
              output_tokens: u?.outputTokens,
              cache_read_input_tokens: u?.inputTokenDetails?.cacheReadTokens,
              cache_creation_input_tokens: u?.inputTokenDetails?.cacheWriteTokens,
              completion_tokens_details: { reasoning_tokens: u?.outputTokenDetails?.reasoningTokens },
            },
            finishReason: e.finishReason === "tool-calls" ? "tool_call" : e.finishReason,
            parts: e.recordOutputs === false ? [] : blocks(e.content),
          },
          e.finishReason === "error" ? "model_error" : undefined,
          e.performance?.timeToFirstOutputMs,
        ),
      );
    },
    onToolExecutionStart(e: Event) {
      observe(() => {
        const tool = e.toolCall;
        if (!tool) return;
        const input = e.recordInputs === false ? undefined : tool.input;
        runs.get(e.callId)?.toolStart(tool.toolCallId, tool.toolName, input);
      });
    },
    onToolExecutionEnd(e: Event) {
      observe(() => {
        if (!e.toolCall) return;
        const output = e.recordOutputs === false ? undefined : e.toolOutput?.output;
        runs.get(e.callId)?.toolEnd(e.toolCall.toolCallId, output, e.toolOutput?.type === "tool-error");
      });
    },
    onEnd(e: Pick<Event, "callId" | "text" | "recordOutputs">) {
      observe(() => finish(e));
    },
    onError(e: unknown) {
      observe(() => {
        if (e && typeof e === "object" && "callId" in e && typeof e.callId === "string")
          finish({ callId: e.callId }, "generation_error");
      });
    },
    onAbort(e: Pick<Event, "callId">) {
      observe(() => finish(e, "aborted"));
    },
  };
}
