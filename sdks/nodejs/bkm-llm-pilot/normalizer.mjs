// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

const aliases = Object.entries({
  'gen_ai.usage.cache_creation.input_tokens': 'gen_ai.usage.cache_write.input_tokens',
  'gen_ai.session.id': 'gen_ai.conversation.id',
  'gen_ai.user.id': 'user.id',
  'gen_ai.system': 'gen_ai.provider.name',
});
const messageKeys = ['gen_ai.input.messages', 'gen_ai.output.messages', 'gen_ai.system_instructions'];
const reasons = new Map([
  ['tool_calls', 'tool_call'],
  ['tool_use', 'tool_call'],
  ['end_turn', 'stop'],
  ['stop_sequence', 'stop'],
  ['STOP', 'stop'],
  ['max_tokens', 'length'],
  ['MAX_TOKENS', 'length'],
]);

const legacyReason = new RegExp(String.raw`"finish_reason"\s*:\s*"(?:${[...reasons.keys()].join('|')})"`);

function needsMapping(reason) {
  return typeof reason !== 'string' || reasons.has(reason);
}

function finishReason(value) {
  const reason = String(value);
  return reasons.get(reason) ?? reason;
}

function normalizeMessages(raw) {
  if (typeof raw !== 'string') return;
  // 常规消息跳过整段解析。Unicode 转义可能隐藏字段名或旧值，交给 JSON 解析器判断。
  if (!legacyReason.test(raw) && !raw.includes('"base64_blob"') && !raw.includes('\\u')) return;
  try {
    const messages = JSON.parse(raw);
    if (!Array.isArray(messages)) return;
    let changed = false;
    for (const message of messages) {
      const reason = reasons.get(message?.finish_reason);
      if (reason) {
        message['finish_reason'] = reason;
        changed = true;
      }
      if (message?.type === 'base64_blob') {
        message.type = 'blob';
        changed = true;
      }
      if (!Array.isArray(message?.parts)) continue;
      for (const part of message.parts) {
        if (part?.type !== 'base64_blob') continue;
        part.type = 'blob';
        changed = true;
      }
    }
    if (changed) return JSON.stringify(messages);
  } catch {
    // 保留无法解析的原始消息，不影响其他属性。
  }
}

// 导出扩展只合并属性，保留客户端原始字段，标准字段优先。
export default {
  enrich({ attributes }) {
    const patch = {};
    for (const [source, target] of aliases) {
      if (attributes[target] == null && attributes[source] != null) patch[target] = attributes[source];
    }
    const ns = attributes['gen_ai.response.time_to_first_token'];
    if (Number.isFinite(ns) && ns >= 0 && attributes['gen_ai.response.time_to_first_chunk'] == null) {
      patch['gen_ai.response.time_to_first_chunk'] = ns / 1e9;
    }
    const finishKey = 'gen_ai.response.finish_reasons';
    const finish = attributes[finishKey] ?? attributes['anthropic.message.stop_reason'];
    if (Array.isArray(finish)) {
      if (attributes[finishKey] == null || finish.some(needsMapping)) {
        patch[finishKey] = finish.map(finishReason);
      }
    } else if (finish != null) {
      patch[finishKey] = [finishReason(finish)];
    }
    const tool = attributes['gen_ai.tool.type'];
    if (tool != null && !['function', 'extension', 'datastore'].includes(tool)) {
      patch['gen_ai.tool.type'] = 'function';
    }
    for (const key of messageKeys) {
      const value = normalizeMessages(attributes[key]);
      if (value !== undefined) patch[key] = value;
    }
    // 无变更时返回 undefined，采集器可以直接复用原 Span。
    return Object.keys(patch).length ? patch : undefined;
  },
};
