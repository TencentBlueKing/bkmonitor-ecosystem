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
import { readFileSync } from 'node:fs';
import { endpointUrl, run } from './pilot.js';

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

function installOptions(args) {
  const { values } = parseArgs({
    args,
    options: {
      config: { type: 'string' },
      endpoint: { type: 'string' },
      token: { type: 'string' },
      'service-name': { type: 'string' },
      agents: { type: 'string' },
    },
  });
  if (values.config !== undefined) {
    if (Object.keys(values).length > 1) throw new Error('--config 不能与其他安装参数同时使用');
    try {
      return JSON.parse(readFileSync(values.config, 'utf8'));
    } catch {
      throw new Error('无法读取 JSON 配置文件');
    }
  }
  const { endpoint, token, 'service-name': serviceName, agents } = values;
  return {
    endpoint,
    token,
    serviceName,
    agents: agents === 'all' ? agents : agents?.split(',').map((id) => id.trim()),
  };
}

const [action, ...args] = process.argv.slice(2);
try {
  if (action === 'install') {
    const options = installOptions(args);
    const endpoint = endpointUrl(options?.endpoint);
    const { agents = 'all', serviceName } = options;
    const hasText = (value) => typeof value === 'string' && value.trim();
    const valid = Array.isArray(agents) && agents.length && agents.every(hasText);
    if (agents !== 'all' && !valid) {
      throw new Error('请指定 Agent ID 或 all');
    }
    if (serviceName !== undefined && !hasText(serviceName)) {
      throw new Error('服务名必须为非空字符串');
    }
    const token = options.token ?? (await readToken());
    if (typeof token !== 'string' || !/^[!-~]+$/.test(token)) throw new Error('请提供有效的蓝鲸 APM Token');
    await run(action, { endpoint, agents, token, serviceName: serviceName?.trim() });
    console.log('采集服务已启动，请重启所选客户端并发起新对话。');
  } else if (action === 'agents' && !args.length) {
    console.log((await run(action)).join('\n'));
  } else if (action === 'status' && !args.length) {
    await run(action);
    console.log('采集服务运行中');
  } else if (action === 'uninstall' && !args.length) {
    await run(action);
    console.log('采集服务已卸载，本地配置和日志已保留。');
  } else {
    console.log(`bkm-llm-pilot agents
bkm-llm-pilot install --endpoint <URL> [--token <TOKEN>] [--service-name <NAME>] [--agents <ID,...|all>]
bkm-llm-pilot install --config <file.json>
bkm-llm-pilot status
bkm-llm-pilot uninstall`);
    if (action && !['--help', '-h'].includes(action)) process.exitCode = 1;
  }
} catch (error) {
  console.error(
    error.code?.startsWith('ERR_PARSE_ARGS') ? '参数错误，请执行 bkm-llm-pilot --help' : error.message,
  );
  process.exitCode = 1;
}
