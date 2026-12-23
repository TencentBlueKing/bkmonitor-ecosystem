// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import type { Attributes } from '@opentelemetry/api';
import type { SpanExporter, ReadableSpan } from '@opentelemetry/sdk-trace';

export interface TraceExporterConfig {
  captureContent?: boolean;
  maxContentLength?: number;
  maxExportBatchSize?: number;
}

const aliases = {
  'gen_ai.usage.cache_creation.input_tokens': 'gen_ai.usage.cache_write.input_tokens',
  'gen_ai.session.id': 'gen_ai.conversation.id',
  'gen_ai.user.id': 'user.id',
  'gen_ai.system': 'gen_ai.provider.name',
};
const reasons = new Map(
  Object.entries({
    tool_calls: 'tool_call',
    tool_use: 'tool_call',
    end_turn: 'stop',
    stop_sequence: 'stop',
    STOP: 'stop',
    max_tokens: 'length',
    MAX_TOKENS: 'length',
  }),
);
const messageKeys = new Set([
  'gen_ai.input.messages',
  'gen_ai.output.messages',
  'gen_ai.system_instructions',
]);
const contentKeys = new Set([
  ...messageKeys,
  'anthropic.tool_result.content',
  'gen_ai.tool.call.arguments',
  'gen_ai.tool.call.result',
  'gen_ai.tool.definitions',
  'gen_ai.prompt',
  'gen_ai.completion',
  'gcp.vertex.agent.llm_request',
  'gcp.vertex.agent.llm_response',
  'gcp.vertex.agent.tool_call_args',
  'gcp.vertex.agent.tool_response',
]);
const textFields = new Set(['content', 'text', 'arguments', 'response', 'data']);

function trimJsonValue(val: unknown, remaining: [number]): unknown {
  if (typeof val === 'string') {
    const take = Math.min(val.length, remaining[0]);
    remaining[0] -= take;
    return val.slice(0, take);
  }
  if (Array.isArray(val)) return val.map((item) => trimJsonValue(item, remaining));
  if (val && typeof val === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(val)) out[k] = trimJsonValue(v, remaining);
    return out;
  }
  return val;
}

function trimMessageObject(obj: Record<string, unknown>, remaining: [number]): Record<string, unknown> {
  const out: Record<string, unknown> = { ...obj };
  for (const field of textFields) {
    const val = out[field];
    if (typeof val === 'string' || (val && typeof val === 'object')) {
      out[field] = trimJsonValue(val, remaining);
    }
  }
  if (Array.isArray(out.parts)) {
    out.parts = out.parts.map((part) =>
      part && typeof part === 'object' && !Array.isArray(part)
        ? trimMessageObject(part as Record<string, unknown>, remaining)
        : part,
    );
  }
  return out;
}

function fitBudget(limit: number, render: (budget: number) => string): string | undefined {
  const shell = render(0);
  if (shell.length > limit) return undefined;
  let low = 0;
  let high = limit - shell.length;
  let best = shell;
  while (low <= high) {
    const mid = Math.floor((low + high) / 2);
    const candidate = render(mid);
    if (candidate.length <= limit) {
      best = candidate;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }
  return best;
}

function truncateMessages(list: unknown[], limit: number): string | undefined {
  const render = (subset: unknown[], budget: number) => {
    const remaining: [number] = [budget];
    return JSON.stringify(
      subset.map((item) =>
        item && typeof item === 'object' && !Array.isArray(item)
          ? trimMessageObject(item as Record<string, unknown>, remaining)
          : item,
      ),
    );
  };
  // Count the array brackets once and one separator per additional message.
  let size = 2;
  let start = list.length;
  while (start > 0) {
    const shell = render([list[start - 1]], 0);
    size += shell.length - 2 + (start < list.length ? 1 : 0);
    if (size > limit) break;
    start--;
  }
  if (start === list.length) return undefined;
  const kept = list.slice(start);
  return fitBudget(limit, (budget) => render(kept, budget));
}

// Keep the message envelope intact. Budget the serialized value, including JSON escapes.
function content(key: string, raw: unknown, limit?: number) {
  let value = raw;
  if (typeof raw === 'string') {
    try {
      value = JSON.parse(raw);
    } catch {
      return messageKeys.has(key) ? undefined : raw.slice(0, limit);
    }
  }
  if (messageKeys.has(key)) {
    if (!Array.isArray(value)) return;
    value = value.map((msg) => {
      if (!msg || typeof msg !== 'object') return msg;
      const copy = { ...msg };
      if (msg.finish_reason) copy.finish_reason = reasons.get(msg.finish_reason) ?? msg.finish_reason;
      if (msg.type === 'base64_blob') copy.type = 'blob';
      if (Array.isArray(msg.parts))
        copy.parts = msg.parts.map((part: unknown) =>
          part && typeof part === 'object' && 'type' in part && part.type === 'base64_blob'
            ? { ...part, type: 'blob' }
            : part,
        );
      return copy;
    });
  }
  const json = JSON.stringify(value);
  if (limit === undefined || json.length <= limit) return json;
  if (messageKeys.has(key)) return truncateMessages(value as unknown[], limit);
  if (value && typeof value === 'object') {
    return fitBudget(limit, (budget) => JSON.stringify(trimJsonValue(value, [budget])));
  }
  return typeof raw === 'string' ? raw.slice(0, limit) : json.slice(0, limit);
}

export function normalizeAttributes(attributes: Attributes, options: TraceExporterConfig = {}): Attributes {
  const out = { ...attributes };
  for (const [key, target] of Object.entries(aliases)) {
    if (out[key] != null) out[target] ??= out[key];
    delete out[key];
  }
  delete out['gen_ai.span.kind'];
  const ns = out['gen_ai.response.time_to_first_token'];
  if (typeof ns === 'number' && ns >= 0) out['gen_ai.response.time_to_first_chunk'] ??= ns / 1e9;
  delete out['gen_ai.response.time_to_first_token'];
  const finish = out['gen_ai.response.finish_reasons'] ?? out['anthropic.message.stop_reason'];
  delete out['anthropic.message.stop_reason'];
  if (finish != null)
    out['gen_ai.response.finish_reasons'] = (Array.isArray(finish) ? finish : [finish])
      .map(String)
      .map((r) => reasons.get(r) ?? r);
  const tool = out['gen_ai.tool.type'];
  if (tool != null && !['function', 'extension', 'datastore'].includes(String(tool)))
    out['gen_ai.tool.type'] = 'function';
  for (const key of Object.keys(out)) {
    if (!contentKeys.has(key) && !/^gen_ai\.(prompt|completion)\./.test(key)) continue;
    const raw = out[key];
    delete out[key];
    if (options.captureContent === false) continue;
    try {
      const encoded = content(key, raw, options.maxContentLength);
      if (encoded !== undefined) out[key] = encoded;
    } catch {
      /* Ignore invalid payloads without dropping the span. */
    }
  }
  return out;
}

export class BkGenAiSpanExporter implements SpanExporter {
  constructor(
    private delegate: SpanExporter,
    private options: TraceExporterConfig = {},
  ) {}
  export(spans: ReadableSpan[], callback: Parameters<SpanExporter['export']>[1]) {
    const normalize = (attrs: Attributes) => normalizeAttributes(attrs, this.options);
    // ReadableSpan can contain prototype getters. Shadow only the fields being exported,
    // and isolate normalization failures to the affected span.
    this.delegate.export(
      spans.flatMap((span) => {
        try {
          return Object.create(span, {
            attributes: { value: normalize(span.attributes), enumerable: true },
            events: {
              value: (span.events ?? []).map((event) => ({
                ...event,
                attributes: normalize(event.attributes ?? {}),
              })),
              enumerable: true,
            },
            links: {
              value: (span.links ?? []).map((link) => ({
                ...link,
                attributes: normalize(link.attributes ?? {}),
              })),
              enumerable: true,
            },
          });
        } catch {
          // Never forward unfiltered content when capture is disabled.
          return this.options.captureContent === false ? [] : span;
        }
      }),
      callback,
    );
  }
  async forceFlush() {
    await this.delegate.forceFlush?.();
  }
  shutdown() {
    return this.delegate.shutdown();
  }
}
