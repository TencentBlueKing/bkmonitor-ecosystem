// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

// node --expose-gc benchmark.mjs [待比较的模块路径]
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const source = process.argv[2] ? pathToFileURL(resolve(process.argv[2])) : './normalizer.mjs';
const { default: normalizer } = await import(source);

function median(samples) {
  return samples.sort((a, b) => a - b)[Math.floor(samples.length / 2)];
}

function measure(name, attributes, expected = attributes) {
  const span = { attributes: Object.freeze(attributes) };
  const times = [];
  const heap = [];
  for (let i = 0; i < 4; i++) normalizer.enrich(span);
  for (let i = 0; i < 11; i++) {
    global.gc();
    const before = process.memoryUsage().heapUsed;
    const start = performance.now();
    const patch = normalizer.enrich(span);
    times.push(performance.now() - start);
    heap.push((process.memoryUsage().heapUsed - before) / 1024);
    assert.deepEqual({ ...attributes, ...patch }, expected);
  }
  console.log(name, median(times).toFixed(3), 'ms', median(heap).toFixed(1), 'KiB heap delta');
}

function output(part, reason) {
  return {
    'gen_ai.output.messages': JSON.stringify([
      { role: 'assistant', parts: [part], ['finish_reason']: reason },
    ]),
    'gen_ai.response.finish_reasons': [reason],
  };
}

const text = 'x'.repeat(8 * 1024 * 1024);
function input(suffix) {
  return {
    'gen_ai.input.messages': `[{"role":"user","parts":[{"type":"text","content":"${text}${suffix}"}]}]`,
  };
}

measure('8 MiB plain input', input(''));
measure('8 MiB Windows path', input(String.raw`C:\\users\\test`));
measure('8 MiB Unicode escape', input(String.raw`\u4e2d\u6587`));
measure('8 MiB text', output({ type: 'text', content: text }, 'stop'));
measure(
  '1M tool arguments',
  output({ type: 'tool_call', arguments: Array(1_000_000).fill(12345) }, 'tool_call'),
);

const legacy = { type: 'text', content: 'x'.repeat(1024 * 1024) };
measure('1 MiB legacy', output(legacy, 'end_turn'), output(legacy, 'stop'));
