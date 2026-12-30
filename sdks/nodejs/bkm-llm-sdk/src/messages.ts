// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { type LLMInvocation, getLlmRequestAttributes } from '@loongsuite/opentelemetry-util-genai';
import { trace, type Attributes, type Span } from '@opentelemetry/api';
import { sanitizeAttributes } from '@opentelemetry/core';
import { identity, runtime, type TraceContext } from './context';
import { normalizeAttributes, type TraceExporterConfig } from './normalizer';

export interface Annotation extends Pick<TraceContext, 'sessionId' | 'userId'> {
  inputData?: unknown;
  outputData?: unknown;
  tags?: Attributes;
}
const overriddenInputs = new WeakSet<Span>();
const overriddenOutputs = new WeakSet<Span>();
const input = 'gen_ai.input.messages',
  output = 'gen_ai.output.messages';
type ToolCall = { index?: number; id?: string; function?: { name?: string; arguments?: string } };
type Message = {
  role?: string;
  content?: unknown;
  parts?: unknown[];
  tool_call_id?: string;
  tool_calls?: ToolCall[];
  reasoning_content?: string;
  reasoning?: string;
  audio?: { data?: string };
};
/** @internal */
export type Response = {
  id?: string;
  model?: string;
  usage?: {
    prompt_tokens?: number;
    completion_tokens?: number;
    input_tokens?: number;
    output_tokens?: number;
    prompt_tokens_details?: { cached_tokens?: number; cache_creation_tokens?: number };
    input_tokens_details?: { cached_tokens?: number; cache_creation_tokens?: number };
    output_tokens_details?: { reasoning_tokens?: number };
    completion_tokens_details?: { reasoning_tokens?: number };
    cache_read_input_tokens?: number;
    cache_creation_input_tokens?: number;
  };
  choices?: { index?: number; finish_reason?: string; message?: Message; delta?: Message; text?: string }[];
};
function parse(value?: unknown) {
  if (typeof value !== 'string' || !value) return value;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}
function text(value: unknown) {
  return { type: 'text', content: typeof value === 'string' ? value : JSON.stringify(value) };
}
function parts(msg: Message) {
  if (msg.parts) return msg.parts;
  if (msg.role === 'tool')
    return [{ type: 'tool_call_response', id: msg.tool_call_id, response: msg.content }];
  const result: unknown[] = [];
  const reasoning = msg.reasoning_content ?? msg.reasoning;
  if (typeof reasoning === 'string' && reasoning) result.push({ type: 'reasoning', content: reasoning });
  if (Array.isArray(msg.content)) {
    for (const part of msg.content)
      result.push(part?.type === 'text' ? text(part.text ?? part.content) : part);
  } else if (msg.content != null && msg.content !== '') result.push(text(msg.content));
  for (const call of msg.tool_calls ?? [])
    result.push({
      type: 'tool_call',
      id: call.id,
      name: call.function?.name,
      arguments: parse(call.function?.arguments),
    });
  return result;
}
function messages(raw: unknown, role: string): { role: string; parts: unknown[]; finish_reason?: string }[] {
  if (Array.isArray(raw) && raw.every((m) => m?.role))
    return raw.map((m) => ({ role: m.role, parts: parts(m), finish_reason: m.finish_reason }));
  return [{ role, parts: [text(raw)] }];
}
function encoded(key: string, data: unknown, options: TraceExporterConfig): Attributes {
  if (options.captureContent === false || data == null) return {};
  return normalizeAttributes({ [key]: JSON.stringify(data) }, options);
}
function record(span: Span, key: string, data: unknown, options: TraceExporterConfig) {
  span.setAttributes(encoded(key, data, options));
}
/** @internal */
export function observe(fn: () => void) {
  try {
    fn();
  } catch {
    /* A malformed response or circular argument must not fail a business call. */
  }
}
export function annotate(options: Annotation, span = trace.getActiveSpan()) {
  if (!runtime.tracer || !span?.isRecording()) return;
  const policy = runtime.options;
  observe(() => span.setAttributes(normalizeAttributes({ ...options.tags, ...identity(options) }, policy)));
  if (policy.captureContent === false) return;
  for (const [key, data, role, overridden] of [
    [input, options.inputData, 'user', overriddenInputs],
    [output, options.outputData, 'assistant', overriddenOutputs],
  ] as const) {
    if (data == null) continue;
    overridden.add(span);
    observe(() => record(span, key, messages(data, role), policy));
  }
}

type Request = Record<string, unknown>;

function toolRequest(span: Span, args: unknown[], policy: TraceExporterConfig) {
  const first = args[0] as Request | undefined;
  let raw: unknown = args.length > 1 ? args : first;
  const id = first?.toolCallId ?? first?.tool_call_id ?? first?.call_id;
  if (typeof id === 'string') span.setAttribute('gen_ai.tool.call.id', id);
  if (policy.captureContent === false) return {};
  if (id != null && first) {
    const params = { ...first };
    for (const key of ['toolCallId', 'tool_call_id', 'call_id']) delete params[key];
    raw = args.length > 1 ? [params, ...args.slice(1)] : params;
  }
  return encoded('gen_ai.tool.call.arguments', raw, policy);
}

function recordModelOptions(span: Span, first: Request) {
  const number = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);
  span.setAttributes(
    sanitizeAttributes(
      getLlmRequestAttributes({
        temperature: number(first.temperature),
        topP: number(first.top_p),
        topK: number(first.top_k),
        maxTokens: number(first.max_completion_tokens) ?? number(first.max_tokens),
        frequencyPenalty: number(first.frequency_penalty),
        presencePenalty: number(first.presence_penalty),
        seed: number(first.seed),
        choiceCount: number(first.n),
      }),
    ),
  );
  if (first.stream === true) span.setAttribute('gen_ai.request.stream', true);
  const reasoningLevel =
    typeof first.reasoning_effort === 'string'
      ? first.reasoning_effort
      : typeof (first.reasoning as { effort?: unknown } | undefined)?.effort === 'string'
        ? (first.reasoning as { effort: string }).effort
        : undefined;
  if (reasoningLevel) span.setAttribute('gen_ai.request.reasoning.level', reasoningLevel);
}

function messageInput(first: Request | undefined, model: boolean, fallback: unknown) {
  const selected =
    first?.messages ??
    first?.input ??
    first?.prompt ??
    first?.query ??
    first?.question ??
    first?.message ??
    first?.text ??
    first?.content;
  if (selected != null) return selected;
  if (!model) return fallback;
  return typeof first === 'string' || Array.isArray(first) ? first : undefined;
}

function request(span: Span, operation: string, args: unknown[], policy: TraceExporterConfig): Attributes {
  if (operation === 'execute_tool') return toolRequest(span, args, policy);
  const first = args[0] as Request | undefined;
  const model = operation === 'chat' || operation === 'embeddings';
  if (model && first) recordModelOptions(span, first);
  if (policy.captureContent === false) return {};
  let raw: unknown = args.length > 1 ? args : first;
  if (model || operation === 'invoke_agent' || operation === 'invoke_workflow')
    raw = messageInput(first, model, raw);
  const instructions = first?.system ?? first?.system_prompt;
  return encodeMessages(raw, operation === 'task' ? undefined : instructions, policy);
}

function encodeMessages(raw: unknown, instructions: unknown, policy: TraceExporterConfig) {
  const list = raw == null ? [] : messages(raw, 'user');
  if (instructions != null) {
    const items = Array.isArray(instructions) ? instructions : [instructions];
    const systemParts = items.flatMap((item) =>
      parts({ content: item?.role === 'system' ? item.content : item }),
    );
    list.unshift({ role: 'system', parts: systemParts });
  }
  const isInstruction = (m: { role: string }) => m.role === 'system' || m.role === 'developer';
  const system = list.filter(isInstruction);
  const rest = list.filter((m) => !isInstruction(m));
  return {
    ...encoded(
      'gen_ai.system_instructions',
      system.length ? system.flatMap((m) => m.parts) : undefined,
      policy,
    ),
    ...encoded(input, rest.length ? rest : undefined, policy),
  };
}

function metadata(span: Span, { id, model, usage }: Response, inv: LLMInvocation) {
  if (typeof id === 'string') inv.responseId = id;
  if (typeof model === 'string') inv.responseModelName = model;
  if (!usage) return;
  // Preserve partial usage from earlier chunks. LoongSuite emits the totals
  // when the invocation stops, including on error.
  const input = usage.prompt_tokens ?? usage.input_tokens;
  const output = usage.completion_tokens ?? usage.output_tokens;
  const read =
    usage.prompt_tokens_details?.cached_tokens ??
    usage.input_tokens_details?.cached_tokens ??
    usage.cache_read_input_tokens;
  const write =
    usage.prompt_tokens_details?.cache_creation_tokens ??
    usage.input_tokens_details?.cache_creation_tokens ??
    usage.cache_creation_input_tokens;
  const reasoning =
    usage.completion_tokens_details?.reasoning_tokens ?? usage.output_tokens_details?.reasoning_tokens;
  const valid = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0;
  if (valid(input)) inv.inputTokens = input;
  if (valid(output)) inv.outputTokens = output;
  if (valid(read)) inv.usageCacheReadInputTokens = read;
  if (valid(write)) span.setAttribute('gen_ai.usage.cache_write.input_tokens', write);
  if (valid(reasoning)) span.setAttribute('gen_ai.usage.reasoning.output_tokens', reasoning);
}

function hasOutput(msg: Message) {
  return Boolean(
    (Array.isArray(msg.content) ? msg.content.length : msg.content) ||
    msg.reasoning_content ||
    msg.reasoning ||
    msg.audio?.data ||
    msg.tool_calls?.length,
  );
}

type Choice = { message: Message; finish_reason?: string; calls: Map<number, ToolCall> };
/** @internal */
export class ResponseCollector {
  // Snapshot inputs before business code can mutate them. Only publish after annotate() has had a chance to override.
  private inputs: Attributes = {};
  input(args: unknown[]) {
    this.inputs = request(this.span, this.operation, args, this.policy);
  }
  private readonly embeddingMetrics = runtime.embeddingMetrics;
  private first = true;
  private chunks: string[] = [];
  private captured = 0;

  private choices = new Map<number, Choice>();
  constructor(
    private span: Span,
    private operation: string,
    private policy: TraceExporterConfig,
    private invocation: LLMInvocation | undefined,
  ) {}
  private append(prev = '', delta = '') {
    const limit = this.policy.maxContentLength;
    return limit === undefined ? prev + delta : prev + delta.slice(0, limit - prev.length);
  }
  firstOutput(firstMs?: number) {
    if (!this.first) return;
    this.first = false;
    const start = this.invocation?.monotonicStartS;
    if (firstMs == null && start != null) firstMs = Math.max(0, performance.now() - start * 1000);
    if (firstMs != null) this.span.setAttribute('gen_ai.response.time_to_first_chunk', firstMs / 1000);
  }
  accept(value: unknown, stream: boolean) {
    if (value == null) return;
    if (this.operation === 'embeddings') return this.acceptEmbedding(value as Response);
    if (this.operation !== 'chat') return this.acceptOutput(value, stream);
    const response = value as Response;
    if (stream) this.span.setAttribute('gen_ai.request.stream', true);
    metadata(this.span, response, this.invocation!);
    const choices = response.choices ?? (typeof value === 'string' ? [{ text: value }] : []);
    for (const [i, choice] of choices.entries()) {
      const msg: Message = choice.delta ?? choice.message ?? { content: choice.text };
      if (stream && this.first && hasOutput(msg)) this.firstOutput();
      const index = choice.index ?? i;
      const state: Choice = this.choices.get(index) ?? { message: { role: 'assistant' }, calls: new Map() };
      this.choices.set(index, state);
      if (choice.finish_reason) state.finish_reason = choice.finish_reason;
      if (this.policy.captureContent === false) continue;
      if (!stream) {
        state.message = msg;
        continue;
      }
      this.appendDelta(state, msg);
    }
  }
  private acceptEmbedding(response: Response) {
    const inv = this.invocation!;
    metadata(this.span, response, inv);
    if (inv.responseId) this.span.setAttribute('gen_ai.response.id', inv.responseId);
    if (inv.responseModelName) this.span.setAttribute('gen_ai.response.model', inv.responseModelName);
  }
  private acceptOutput(value: unknown, stream: boolean) {
    if (this.policy.captureContent === false) return;
    if (stream && typeof value === 'string') {
      const remaining = (this.policy.maxContentLength ?? Infinity) - this.captured;
      if (remaining > 0) {
        this.chunks.push(value.slice(0, remaining));
        this.captured += value.length;
      }
    }
    if (!stream && !overriddenOutputs.has(this.span)) {
      const tool = this.operation === 'execute_tool';
      record(
        this.span,
        tool ? 'gen_ai.tool.call.result' : output,
        tool ? value : messages(value, 'assistant'),
        this.policy,
      );
    }
  }
  private appendDelta(state: Choice, msg: Message) {
    if (typeof msg.content === 'string')
      state.message.content = this.append(state.message.content as string, msg.content);
    const reasoningDelta = msg.reasoning_content ?? msg.reasoning;
    if (typeof reasoningDelta === 'string' && reasoningDelta)
      state.message.reasoning_content = this.append(state.message.reasoning_content, reasoningDelta);
    if (msg.tool_calls) this.appendToolCalls(state.calls, msg.tool_calls);
  }
  private appendToolCalls(calls: Map<number, ToolCall>, deltas: ToolCall[]) {
    for (const [j, call] of deltas.entries()) {
      let slot = call.index ?? j;
      if (call.index == null) {
        const existing = calls.get(slot);
        if (
          existing &&
          (call.id != null || call.function?.name != null) &&
          (existing.id != null || existing.function?.name != null)
        ) {
          slot = calls.size;
          while (calls.has(slot)) slot++;
        }
      }
      const prev = calls.get(slot);
      calls.set(slot, {
        id: call.id ?? prev?.id,
        function: {
          name: call.function?.name ?? prev?.function?.name,
          arguments: this.append(prev?.function?.arguments, call.function?.arguments),
        },
      });
    }
  }
  finish(errorType?: string) {
    if (!overriddenInputs.has(this.span)) this.span.setAttributes(this.inputs);
    this.inputs = {};
    if (this.operation === 'embeddings' && this.invocation) {
      // LoongSuite 0.1.1 records chat only. Its recorder defaults to chat unless explicitly overridden.
      this.embeddingMetrics?.record(
        this.span,
        {
          ...this.invocation,
          outputTokens: undefined,
          metricAttributes: { 'gen_ai.operation.name': 'embeddings' },
        },
        { errorType },
      );
      return;
    }
    if (this.chunks.length) this.accept(this.chunks.join(''), false);
    if (!this.choices.size) return;
    const list = [...this.choices.values()];
    const reasons = list.flatMap((c) => (c.finish_reason ? [c.finish_reason] : []));
    if (reasons.length)
      this.span.setAttributes(normalizeAttributes({ 'gen_ai.response.finish_reasons': reasons }));
    if (this.policy.captureContent === false || overriddenOutputs.has(this.span)) return;
    record(
      this.span,
      output,
      list.map(({ message, finish_reason, calls }) => {
        if (calls.size) message.tool_calls = [...calls.values()];
        return { role: message.role ?? 'assistant', parts: parts(message), finish_reason };
      }),
      this.policy,
    );
  }
}
