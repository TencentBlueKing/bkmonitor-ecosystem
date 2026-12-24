// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import type { Adapter } from '../wrappers';
import { blocks } from './events';
import { runtime } from '../context';

function anthropicMessage(m: { role: string; content: string | Parameters<typeof blocks>[0] }) {
  return typeof m.content === 'string' ? m : { role: m.role, parts: blocks(m.content) };
}

/** @internal */
export const anthropic: Adapter = {
  request({ messages, system, temperature, top_p, max_tokens, stream }) {
    const input = runtime.options.captureContent === false ? [] : (messages ?? []).map(anthropicMessage);
    if (system && runtime.options.captureContent !== false)
      input.unshift({ role: 'system', content: system });
    return { messages: input, temperature, top_p, max_tokens, stream };
  },
  response(event, stream) {
    const m = event.message ?? event;
    const u = m.usage;
    // Anthropic, like Pi, excludes the cache from input_tokens.
    const usage = u && {
      ...u,
      input_tokens:
        u.input_tokens == null
          ? undefined
          : u.input_tokens + (u.cache_read_input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0),
    };
    const result = { id: m.id, model: m.model, usage };
    if (!stream)
      return {
        ...result,
        choices: [{ message: { parts: blocks(m.content) }, finish_reason: m.stop_reason }],
      };
    const part = event.content_block ?? event.delta;
    if (!part) return result;
    const tool = part.type === 'tool_use' || part.type === 'input_json_delta';
    const delta = {
      content: part.text,
      reasoning_content: part.thinking,
      tool_calls: tool
        ? [{ index: event.index, id: part.id, function: { name: part.name, arguments: part.partial_json } }]
        : undefined,
    };
    return { ...result, choices: [{ delta, finish_reason: part.stop_reason }] };
  },
};

type GeminiPart = {
  text?: string;
  thought?: boolean;
  functionCall?: { id?: string; name: string; args: unknown };
  functionResponse?: { id?: string; name?: string; response: unknown };
};
function geminiParts(parts: GeminiPart[] = []) {
  const result: unknown[] = [];
  for (const p of parts) {
    if (p.text) result.push({ type: p.thought ? 'reasoning' : 'text', content: p.text });
    if (p.functionCall) {
      result.push({
        type: 'tool_call',
        id: p.functionCall.id,
        name: p.functionCall.name,
        arguments: p.functionCall.args,
      });
    }
    if (p.functionResponse) {
      result.push({
        type: 'tool_call_response',
        id: p.functionResponse.id,
        response: p.functionResponse.response,
      });
    }
  }
  return result;
}
function geminiDelta(parts: GeminiPart[] = []) {
  let content = '',
    reasoning = '';
  const toolCalls = [];
  for (const { text, thought, functionCall } of parts) {
    if (thought) reasoning += text ?? '';
    else content += text ?? '';
    if (functionCall)
      toolCalls.push({
        id: functionCall.id,
        function: { name: functionCall.name, arguments: JSON.stringify(functionCall.args) },
      });
  }
  return { content, tool_calls: toolCalls, reasoning_content: reasoning || undefined };
}
/** @internal */
export const gemini: Adapter = {
  request({ contents, config }) {
    const settings = {
      temperature: config?.temperature,
      top_p: config?.topP,
      top_k: config?.topK,
      max_tokens: config?.maxOutputTokens,
    };
    if (runtime.options.captureContent === false) return settings;
    const messages = [contents]
      .flat()
      .filter((item) => item != null)
      .map((item) => {
        if (typeof item === 'string') return { role: 'user', content: item };
        const mapped = geminiParts(item.parts ?? [item]);
        const isToolResponse =
          mapped.length > 0 && mapped.every((p) => (p as { type?: string }).type === 'tool_call_response');
        const role = item.role === 'model' ? 'assistant' : isToolResponse ? 'tool' : 'user';
        return { role, parts: mapped };
      });
    if (config?.systemInstruction) messages.unshift({ role: 'system', content: config.systemInstruction });
    return { messages, ...settings };
  },
  response(value, stream) {
    const u = value.usageMetadata;
    const usage = u && {
      input_tokens: u.promptTokenCount,
      output_tokens:
        u.candidatesTokenCount == null && u.thoughtsTokenCount == null
          ? undefined
          : (u.candidatesTokenCount ?? 0) + (u.thoughtsTokenCount ?? 0),
      cache_read_input_tokens: u.cachedContentTokenCount,
      completion_tokens_details: { reasoning_tokens: u.thoughtsTokenCount },
    };
    const choices = value.candidates?.map(
      (c: { index?: number; finishReason?: string; content?: { parts: GeminiPart[] } }) => {
        const rawParts = c.content?.parts ?? [];
        const hasToolCalls = rawParts.some((p) => p.functionCall != null);
        const finishReason = hasToolCalls && c.finishReason === 'STOP' ? 'tool_call' : c.finishReason;
        if (stream) return { index: c.index, delta: geminiDelta(rawParts), finish_reason: finishReason };
        return {
          index: c.index,
          message: { role: 'assistant', parts: geminiParts(rawParts) },
          finish_reason: finishReason,
        };
      },
    );
    return { id: value.responseId, model: value.modelVersion, usage, choices };
  },
};
