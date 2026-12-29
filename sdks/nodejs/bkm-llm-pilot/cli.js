#!/usr/bin/env node
// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { createInterface } from 'node:readline/promises';
import { parseArgs } from 'node:util';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { endpointUrl, run, selection } from './pilot.js';

async function readToken() {
  const input = process.stdin;
  const lines = createInterface({ input, terminal: !!input.isTTY });
  try {
    if (input.isTTY) process.stderr.write('蓝鲸 APM Token（输入不回显）> ');
    for await (const line of lines) return line.trim();
    return '';
  } finally {
    lines.close();
    if (input.isTTY) process.stderr.write('\n');
  }
}

const root = join(homedir(), '.loongsuite-pilot');
const [action, ...args] = process.argv.slice(2);
try {
  if (action === 'install') {
    const { values } = parseArgs({
      args,
      options: { endpoint: { type: 'string' }, agents: { type: 'string' } },
    });
    const endpoint = endpointUrl(values.endpoint);
    const agents = selection(values.agents);
    const token = await readToken();
    if (!/^[!-~]+$/.test(token)) throw new Error('请提供有效的蓝鲸 APM Token');
    await run(root, { endpoint, agents, token });
  } else if (action === 'uninstall' && !args.length) {
    await run(root);
  } else {
    console.log('bkm-llm-pilot install --endpoint <URL> --agents <ID,...>\nbkm-llm-pilot uninstall');
    console.log('示例 --agents codex,cursor,dsh,hermes-agent,antigravity');
    if (action && !['--help', '-h'].includes(action)) process.exitCode = 1;
  }
} catch (error) {
  console.error(
    error.code?.startsWith('ERR_PARSE_ARGS') ? '参数错误，请执行 bkm-llm-pilot --help' : error.message,
  );
  process.exitCode = 1;
}
