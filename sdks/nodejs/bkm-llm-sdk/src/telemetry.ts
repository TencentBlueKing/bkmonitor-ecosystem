// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { type Context, type Span, type Tracer, SpanStatusCode } from "@opentelemetry/api";
import {
  ExtendedTelemetryHandler,
  createLLMInvocation,
  createEmbeddingInvocation,
  createExecuteToolInvocation,
  createInvokeAgentInvocation,
  type LLMInvocation,
} from "@loongsuite/opentelemetry-util-genai";
import type { SpanOptions } from "./wrappers";

/** @internal */
export type Operation = "chat" | "embeddings" | "execute_tool" | "invoke_agent" | "invoke_workflow" | "task";
type Recording = {
  span: Span;
  context?: Context | null;
  model?: LLMInvocation;
  finish: (errorType?: string) => void;
};

// Keep payloads outside the handler so environment-driven event capture cannot
// circumvent the application's redaction and serialized size limits.
/** @internal */
export function begin(
  handler: ExtendedTelemetryHandler,
  tracer: Tracer,
  operation: Operation,
  options: SpanOptions,
  parent: Context,
): Recording {
  const { provider, model, name = operation } = options;
  function recording<T extends { span?: Span | null; contextToken?: Context | null }>(
    inv: T,
    stop: (value: T) => unknown,
    fail: (value: T, error: { type: string; message: string }) => unknown,
  ): Recording {
    if (!inv.span) throw new Error("Missing LoongSuite span");
    return {
      span: inv.span,
      context: inv.contextToken,
      finish(type) {
        if (type) fail.call(handler, inv, { type, message: type });
        else stop.call(handler, inv);
      },
    };
  }
  switch (operation) {
    case "chat": {
      const inv = handler.startLlm(createLLMInvocation({ requestModel: model, provider }), parent);
      return { ...recording(inv, handler.stopLlm, handler.failLlm), model: inv };
    }
    case "embeddings": {
      const inv = handler.startEmbedding(createEmbeddingInvocation(model ?? "", { provider }), parent);
      return { ...recording(inv, handler.stopEmbedding, handler.failEmbedding), model: inv };
    }
    case "execute_tool": {
      const inv = handler.startExecuteTool(
        createExecuteToolInvocation(name, {
          toolType: options.toolType ?? "function",
          toolCallId: options.toolCallId,
        }),
        parent,
      );
      return recording(inv, handler.stopExecuteTool, handler.failExecuteTool);
    }
    case "invoke_agent": {
      const inv = handler.startInvokeAgent(
        createInvokeAgentInvocation(provider ?? "", { agentName: name, agentId: options.agentId }),
        parent,
      );
      return recording(inv, handler.stopInvokeAgent, handler.failInvokeAgent);
    }
    default: {
      const span = tracer.startSpan(operation + " " + name, {}, parent);
      return {
        span,
        finish(type) {
          if (type) {
            span.setAttribute("error.type", type);
            span.setStatus({ code: SpanStatusCode.ERROR });
          }
          span.end();
        },
      };
    }
  }
}
