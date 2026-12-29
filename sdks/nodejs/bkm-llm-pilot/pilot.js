// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

const version = '1.25.1';
const hashes = {
  'installer.sh': '6cb3af15377d087c76552bf91e8b5b5b5728345146b1b381bfa5bbd37c6233e0',
  'installer.ps1': 'f516991f4a4db27b6e9a50b03b20d0ff8232c26f1bb6503fe8d7748491ba87c0',
  'loongsuite-pilot.tar.gz': 'd7e173ca429da21fa0b12a0615a556fdf95b42ad2f885221ceea2c2810746d22',
  'loongsuite-pilot.zip': 'acd7a81bb81f9494371561a002a2cbe59c34e0b4e4538ceb37c0f25e7171991e',
};

// 与固定版本的 agents.d 一致。Pilot 探测失败时会默认开启未声明的 Agent。
const agentIds = `
  antigravity antigravity-cli claude-code codebuddy-ide codex copilot cursor cursor-cli doubao doubao-work
  dsh grok-build hermes-agent kiro-cli mimo-code openclaw opencode pi-coding-agent qoder qoder-cn
  qoder-jetbrains qoder-work qoder-work-cn qwen-code-cli qwen-work-cn trae-agent trae-cn workbuddy workbuddy-ai
`
  .trim()
  .split(/\s+/);

export function selection(agents) {
  const ids = new Set(agents?.split(',').map((id) => id.trim()));
  if (!ids.size || [...ids].some((id) => !agentIds.includes(id))) {
    throw new Error('请用 --agents 指定有效的 Agent ID');
  }
  // Cursor 桌面端和 CLI 共用一组 Hook。
  if (ids.has('cursor-cli') || ids.has('cursor')) ids.add('cursor').add('cursor-cli');
  return [...ids];
}

export function endpointUrl(value) {
  const url = URL.parse(value);
  const http = url && ['http:', 'https:'].includes(url.protocol);
  if (!http || url.username || url.password || /[?#]/.test(value)) {
    throw new Error('请提供不含凭据、查询参数或片段的 OTLP/HTTP 地址');
  }
  return url.href;
}

function settings(current, { endpoint, agents, token }) {
  const policies = agentIds.map((id) => [id, { ...current.agents?.[id], enabled: agents.includes(id) }]);
  return {
    ...current,
    bkmLlmPilot: true,
    agents: Object.fromEntries(policies),
    collectLog: true,
    collectTrace: true,
    enableStatusBarApp: false,
    dashboard: { ...current.dashboard, enabled: false },
    autoUpdate: { enabled: false },
    serviceNamePrefix: 'bkm-llm-pilot',
    otlpTrace: { endpoint, headers: { 'x-bk-token': token }, compression: 'gzip' },
  };
}

export async function download(dir, name) {
  const url = `https://github.com/alibaba/loongsuite-pilot/releases/download/v${version}/${name}`;
  const response = await fetch(url, { signal: AbortSignal.timeout(120_000) });
  if (!response.ok) throw new Error(`${name} 下载失败，HTTP ${response.status}`);
  const data = Buffer.from(await response.arrayBuffer());
  if (createHash('sha256').update(data).digest('hex') !== hashes[name]) {
    throw new Error(`${name} SHA-256 校验失败`);
  }
  const file = join(dir, name);
  writeFileSync(file, data);
  return file;
}

export function command(windows, script, archive, agents) {
  const powershell = [
    'powershell.exe',
    '-NoProfile',
    '-NonInteractive',
    '-ExecutionPolicy',
    'Bypass',
    '-File',
  ];
  const args = windows ? powershell : ['bash'];
  if (!archive) return [...args, script, 'uninstall'];
  args.push(script, 'install');
  if (windows) {
    args.push('-Version', version, '-PackageUrl', archive, '-Agents', agents, '-PreferSystemNode');
  } else {
    args.push('--version', version, '--package-url', pathToFileURL(archive).href);
    args.push('--agents', agents, '--prefer-system-node');
  }
  return args;
}

function save(path, data) {
  const temp = `${path}.${process.pid}`;
  try {
    writeFileSync(temp, data, { mode: 0o600, flag: 'wx' });
    renameSync(temp, path);
  } finally {
    rmSync(temp, { force: true });
  }
}

function readConfig(path) {
  try {
    const content = readFileSync(path, 'utf8');
    return { content, config: JSON.parse(content) };
  } catch (error) {
    if (error.code === 'ENOENT') return { config: {} };
    throw new Error('无法读取 Pilot 配置，请检查 config.json');
  }
}

export function configure(root, options, execute) {
  const path = join(root, 'config.json');
  const { content, config } = readConfig(path);
  const existing = content !== undefined || existsSync(join(root, 'current'));
  if ((existing || !options) && config?.bkmLlmPilot !== true) {
    throw new Error('仅管理由 bkm-llm-pilot 创建的配置');
  }
  if (!options) return execute();

  // 安装器会合并配置并立即启动服务，首次启动前就要写入导出策略。
  mkdirSync(root, { recursive: true, mode: 0o700 });
  save(path, `${JSON.stringify(settings(config, options), null, 2)}\n`);
  try {
    execute();
  } catch (error) {
    if (content === undefined) rmSync(path, { force: true });
    else save(path, content);
    throw error;
  }
}

// Unix 安装器可能在服务启动失败时仍返回 0。
export async function waitForPilot(root, started, attempts = 20) {
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      const state = JSON.parse(readFileSync(join(root, 'logs/runtime.json'), 'utf8'));
      const active = state.status === 'active' && state.packageVersion === version;
      if (active && Date.parse(state.updatedAt) >= started) {
        process.kill(state.pid, 0);
        return;
      }
    } catch {
      // 首次启动时尚未写入心跳。
    }
    if (attempt + 1 < attempts) await delay(500);
  }
  throw new Error('未检测到 Pilot 运行心跳，请执行 loongsuite-pilot status 检查服务');
}

export async function run(root, options) {
  const overrides = /^(AGENT_DATA_COLLECTION_CONFIG$|HTTP_REPORT_URL$|LOONGSUITE_(PILOT|SLS)_)/i;
  const conflict = Object.keys(process.env).some((key) => overrides.test(key) && process.env[key]);
  if (conflict || existsSync(join(root, 'configs/inner/data_config.json'))) {
    throw new Error('检测到其他 Pilot 配置或环境变量，请先解除冲突');
  }
  const windows = process.platform === 'win32';
  const dir = mkdtempSync(join(tmpdir(), 'bkm-llm-pilot-'));
  try {
    const script = await download(dir, windows ? 'installer.ps1' : 'installer.sh');
    const name = windows ? 'loongsuite-pilot.zip' : 'loongsuite-pilot.tar.gz';
    const archive = options && (await download(dir, name));
    const [program, ...args] = command(windows, script, archive, options?.agents.join(','));
    const started = Date.now();
    configure(root, options, () => execFileSync(program, args, { stdio: ['ignore', 'inherit', 'inherit'] }));
    if (options) await waitForPilot(root, started);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
