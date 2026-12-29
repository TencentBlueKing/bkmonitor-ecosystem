// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  createWriteStream,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  renameSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

const version = '1.25.1';
const hashes = {
  'installer.sh': '6cb3af15377d087c76552bf91e8b5b5b5728345146b1b381bfa5bbd37c6233e0',
  'installer.ps1': 'f516991f4a4db27b6e9a50b03b20d0ff8232c26f1bb6503fe8d7748491ba87c0',
  'loongsuite-pilot.tar.gz': 'd7e173ca429da21fa0b12a0615a556fdf95b42ad2f885221ceea2c2810746d22',
  'loongsuite-pilot.zip': 'acd7a81bb81f9494371561a002a2cbe59c34e0b4e4538ceb37c0f25e7171991e',
};

const rootDir = join(homedir(), '.loongsuite-pilot');
const windows = process.platform === 'win32';

// 从校验过的发行包读取定义，覆盖尚未在本机安装的客户端。
export function agentIds(archive) {
  // Windows 自带的 tar 支持 ZIP，PATH 中的 GNU tar 未必支持。
  const tar = windows ? join(process.env.SystemRoot, 'System32', 'tar.exe') : 'tar';
  const entries = execFileSync(tar, ['-tf', archive], { encoding: 'utf8' });
  const ids = [...entries.matchAll(/^[^/]+\/agents\.d\/([^/\r\n]+)\.json\r?$/gm)].map((match) => match[1]);
  if (!ids.length) throw new Error('未找到可用的 Agent 定义');
  // 这两个监听器由运行时单独注册，没有 agents.d 文件。漏写时会默认启用。
  ids.push('codebuddy-ide-intl', 'wukong');
  return [...new Set(ids)].sort();
}

export function selection(agents, supported) {
  if (agents === 'all') return agents;
  const ids = new Set(agents);
  if (!ids.size || [...ids].some((id) => !supported.includes(id))) {
    throw new Error('请用 bkm-llm-pilot agents 查看可用的 Agent ID');
  }
  if (ids.has('qoder-jetbrains') && !ids.has('qoder')) {
    throw new Error('JetBrains 插件与 Qoder IDE 共用采集器，请指定 --agents qoder,qoder-jetbrains');
  }
  // Cursor 桌面端和 CLI 共用一组 Hook。
  if (ids.has('cursor-cli') || ids.has('cursor')) ids.add('cursor').add('cursor-cli');
  return [...ids];
}

export function endpointUrl(value) {
  const url = typeof value === 'string' && URL.parse(value);
  const http = url && ['http:', 'https:'].includes(url.protocol);
  if (!http || url.username || url.password || /[?#]/.test(value)) {
    throw new Error('请提供不含凭据、查询参数或片段的 OTLP/HTTP 地址');
  }
  return url.href;
}

function settings(current, { endpoint, agents, token, supported }) {
  // 探测失败时安装器默认启用未声明的 Agent，启动前先写入完整的选择范围。
  const policies = supported.map((id) => {
    const policy = { ...current.agents?.[id] };
    if (agents === 'all') delete policy.enabled;
    else policy.enabled = agents.includes(id);
    return [id, policy];
  });
  return {
    ...current,
    bkmLlmPilot: true,
    enabled: true,
    agents: Object.fromEntries(policies),
    collectLog: true,
    collectTrace: true,
    enableStatusBarApp: false,
    dashboard: { ...current.dashboard, enabled: false },
    autoUpdate: { enabled: false },
    serviceNamePrefix: 'bkm-llm-pilot',
    otlpTrace: {
      endpoint,
      headers: { 'x-bk-token': token },
      compression: 'gzip',
      spanEnrichers: [join(import.meta.dirname, 'normalizer.mjs')],
    },
  };
}

export async function download(dir, name) {
  const url = `https://github.com/alibaba/loongsuite-pilot/releases/download/v${version}/${name}`;
  const response = await fetch(url, { signal: AbortSignal.timeout(120_000) });
  if (!response.ok || !response.body) throw new Error(`安装文件下载失败，HTTP ${response.status}`);
  const file = join(dir, name);
  const temp = `${file}.part`;
  const hash = createHash('sha256');
  try {
    const source = Readable.fromWeb(response.body);
    source.on('data', (chunk) => hash.update(chunk));
    await pipeline(source, createWriteStream(temp, { mode: 0o600 }));
    if (hash.digest('hex') !== hashes[name]) throw new Error('安装文件 SHA-256 校验失败');
    renameSync(temp, file);
    return file;
  } finally {
    rmSync(temp, { force: true });
  }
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
  if (windows) args.push('-Version', version, '-PackageUrl', archive, '-PreferSystemNode');
  else args.push('--version', version, '--package-url', pathToFileURL(archive).href, '--prefer-system-node');
  if (agents === 'all') args.push(windows ? '-AllAgents' : '--all-agents');
  else args.push(windows ? '-Agents' : '--agents', agents.join(','));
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
    throw new Error('无法读取采集配置，请检查 config.json');
  }
}

export async function configure(root, options, execute) {
  const path = join(root, 'config.json');
  const current = join(root, 'current');
  const { content, config } = readConfig(path);
  const existing = content !== undefined || existsSync(current);
  if ((existing || !options) && config?.bkmLlmPilot !== true) {
    throw new Error('仅管理由 bkm-llm-pilot 创建的配置');
  }
  if (!options) return execute();

  // 安装器会合并配置并立即启动服务，首次启动前就要写入导出策略。
  mkdirSync(root, { recursive: true, mode: 0o700 });
  const saveConfig = (value) => save(path, `${JSON.stringify(value, null, 2)}\n`);
  saveConfig(settings(config, options));
  try {
    await execute();
    // 安装器会回填默认目录，无需将它固化到配置中。
    const installed = readConfig(path).config;
    if (installed.dataDir === root) {
      delete installed.dataDir;
      saveConfig(installed);
    }
  } catch (error) {
    // 首次部署可能已写入版本指针。保留归属标记，以便重试或卸载。
    if (content !== undefined) save(path, content);
    else if (existsSync(current)) saveConfig({ bkmLlmPilot: true, enabled: false });
    else rmSync(path, { force: true });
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
  throw new Error('未检测到采集服务的运行心跳，请重新安装');
}

function runInstaller(script, archive, agents) {
  const [program, ...args] = command(windows, script, archive, agents);
  try {
    execFileSync(program, args, { stdio: 'ignore' });
  } catch (error) {
    throw new Error(`采集服务${archive ? '安装' : '卸载'}失败（${error.code || error.status}）`);
  }
}

export async function run(action, options, root = rootDir) {
  if (action === 'status') {
    const { config } = readConfig(join(root, 'config.json'));
    if (config?.bkmLlmPilot !== true || config.enabled === false) throw new Error('采集服务未启用');
    return waitForPilot(root, Date.now() - 90_000, 1);
  }
  const overrides = /^(AGENT_DATA_COLLECTION_CONFIG$|HTTP_REPORT_URL$|LOONGSUITE_(PILOT|SLS)_)/i;
  const conflict = Object.keys(process.env).some((key) => overrides.test(key) && process.env[key]);
  if (action !== 'agents' && (conflict || existsSync(join(root, 'configs/inner/data_config.json')))) {
    throw new Error('检测到其他采集配置或环境变量，请先解除冲突');
  }
  const dir = mkdtempSync(join(tmpdir(), 'bkm-llm-pilot-'));
  try {
    const installer = windows ? 'installer.ps1' : 'installer.sh';
    if (action === 'uninstall') {
      const script = await download(dir, installer);
      await configure(root, undefined, () => runInstaller(script));
      return;
    }

    const archive = await download(dir, windows ? 'loongsuite-pilot.zip' : 'loongsuite-pilot.tar.gz');
    const supported = agentIds(archive);
    if (action === 'agents') return supported;

    const agents = selection(options.agents, supported);
    const script = await download(dir, installer);
    await configure(root, { ...options, agents, supported }, async () => {
      const started = Date.now();
      runInstaller(script, archive, agents);
      await waitForPilot(root, started);
    });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
