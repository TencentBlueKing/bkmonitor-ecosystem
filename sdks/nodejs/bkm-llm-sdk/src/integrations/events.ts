// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import type { Response } from "../messages";
import { runtime } from "../context";
import { start, type Invocation } from "../wrappers";

type ModelResult = Pick<Response, "id" | "model" | "usage"> & {
  parts: unknown[];
  finishReason?: string;
};

// One instance per framework run. Model and parallel tool callbacks may execute
// outside the async context that opened the agent.
/** @internal */
export class AgentRun {
  readonly root?: Invocation;
  model?: Invocation;
  private tools = new Map<string, Invocation>();
  constructor(
    name: string,
    input?: unknown,
    readonly stream = false,
  ) {
    this.root = start("invoke_agent", { name }, [input]);
  }
  modelStart(model?: string, provider?: string, messages?: unknown, system?: unknown) {
    this.model?.end(undefined, "interrupted");
    const request = { messages, system, stream: this.stream };
    this.model = start("chat", { model, provider }, [request], this.root?.ctx);
  }
  modelEnd(result: ModelResult, error?: string, firstMs?: number) {
    const invocation = this.model;
    this.model = undefined;
    if (!invocation) return;
    if (firstMs != null && Number.isFinite(firstMs) && firstMs >= 0) invocation.firstOutput(firstMs);
    const { parts, finishReason, ...response } = result;
    const choices = [{ message: { parts }, finish_reason: finishReason }];
    invocation.end({ ...response, choices }, error);
  }
  toolStart(id: string, name: string, args: unknown, parentId?: string) {
    const tool = start(
      "execute_tool",
      { toolCallId: id, name },
      [args],
      (parentId ? this.tools.get(parentId)?.ctx : undefined) ?? this.root?.ctx,
    );
    if (tool) this.tools.set(id, tool);
  }
  toolEnd(id: string, result: unknown, failed = false) {
    const tool = this.tools.get(id);
    this.tools.delete(id);
    tool?.end(result, failed ? "tool_error" : undefined);
  }
  end(output?: unknown, error?: string) {
    const reason = error ?? "interrupted";
    this.model?.end(undefined, reason);
    for (const tool of this.tools.values()) tool.end(undefined, reason);
    this.tools.clear();
    this.root?.end(output, error);
  }
}

type Block = {
  type: string;
  text?: string;
  thinking?: string;
  id?: string;
  toolCallId?: string;
  tool_use_id?: string;
  content?: unknown;
  name?: string;
  toolName?: string;
  arguments?: unknown;
  input?: unknown;
  output?: unknown;
};
export function blocks(content?: readonly Block[]) {
  if (runtime.options.captureContent === false) return [];
  return (content ?? []).flatMap((part): unknown[] => {
    switch (part.type) {
      case "text":
        return [{ type: "text", content: part.text }];
      case "thinking":
        return part.thinking || part.text ? [{ type: "reasoning", content: part.thinking ?? part.text }] : [];
      case "reasoning":
        return part.text || part.content ? [{ type: "reasoning", content: part.text ?? part.content }] : [];
      case "toolCall":
      case "tool-call":
      case "tool_use":
        return [
          {
            type: "tool_call",
            id: part.toolCallId ?? part.id,
            name: part.toolName ?? part.name,
            arguments: part.arguments ?? part.input,
          },
        ];
      case "tool_result":
        return [{ type: "tool_call_response", id: part.tool_use_id, response: part.content }];
      case "tool-result":
        return [{ type: "tool_call_response", id: part.toolCallId, response: part.output }];
      default:
        return [];
    }
  });
}
