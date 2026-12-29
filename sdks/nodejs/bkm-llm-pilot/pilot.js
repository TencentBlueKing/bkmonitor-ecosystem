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
  copyFileSync,
  createWriteStream,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readlinkSync,
  renameSync,
  rmdirSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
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

const dataDir = '.bkm-llm-pilot';
const pilotDir = '.loongsuite-pilot';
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

export function selection(agents, supported, legacy) {
  if (agents === 'all') return agents;
  const ids = new Set(agents);
  if (!ids.size || [...ids].some((id) => !supported.includes(id))) {
    throw new Error('请用 bkm-llm-pilot agents 查看可用的 Agent ID');
  }
  if (legacy?.agents && legacy.enabled !== false) {
    for (const id of supported) {
      if (legacy.agents[id]?.enabled === true) ids.add(id);
    }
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

function settings(current, { endpoint, agents, token, serviceName, supported }, root) {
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
    dataDir: root,
    enabled: true,
    agents: Object.fromEntries(policies),
    collectLog: true,
    collectTrace: true,
    enableStatusBarApp: false,
    dashboard: { ...current.dashboard, enabled: false },
    autoUpdate: { enabled: false },
    serviceName,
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

export function command(windows, script, root, archive, agents) {
  const powershell = [
    'powershell.exe',
    '-NoProfile',
    '-NonInteractive',
    '-ExecutionPolicy',
    'Bypass',
    '-File',
  ];
  const args = windows ? powershell : ['bash'];
  args.push(script, archive ? 'install' : 'uninstall', windows ? '-DataDir' : '--data-dir', root);
  if (!archive) return args;
  if (windows) {
    args.push('-Version', version, '-PackageUrl', archive, '-PreferSystemNode');
  } else {
    args.push('--version', version, '--package-url', pathToFileURL(archive).href);
    args.push('--prefer-system-node', '--no-start');
  }
  if (agents === 'all') args.push(windows ? '-AllAgents' : '--all-agents');
  else args.push(windows ? '-Agents' : '--agents', agents.join(','));
  return args;
}

function save(path, data, mode = 0o600) {
  const temp = `${path}.${process.pid}`;
  try {
    writeFileSync(temp, data, { mode, flag: 'wx' });
    renameSync(temp, path);
  } finally {
    rmSync(temp, { force: true });
  }
}

function readConfig(path) {
  try {
    const content = readFileSync(path, 'utf8');
    const config = JSON.parse(content.replace(/^\uFEFF/, ''));
    const isObject = (value) => value && typeof value === 'object' && !Array.isArray(value);
    if (isObject(config) && (config.agents === undefined || isObject(config.agents))) {
      return { content, config };
    }
  } catch (error) {
    if (error.code === 'ENOENT') return { config: {} };
  }
  throw new Error('无法读取采集配置，请检查 config.json');
}

// 这些客户端独立启动时仍向 Pilot 默认目录写日志。
const pluginIds = ['kiro-cli', 'mimo-code', 'openclaw', 'opencode'];

function ownsLink(link, target) {
  return lstatSync(link, { throwIfNoEntry: false })?.isSymbolicLink() && readlinkSync(link) === target;
}

async function withPluginLogs(root, cache, agents, execute) {
  const added = [];
  const obsolete = [];
  try {
    for (const id of pluginIds) {
      const selected = agents === 'all' || agents.includes(id);
      const link = join(cache, 'logs', id);
      const target = join(root, 'logs', id);
      const remove = () => {
        if (ownsLink(link, target)) unlinkSync(link);
      };
      if (!selected) {
        if (ownsLink(link, target)) obsolete.push(remove);
        continue;
      }
      if (ownsLink(link, target)) continue;
      if (existsSync(link)) throw new Error(`已有 ${id} 日志目录，请先解除冲突`);
      mkdirSync(join(cache, 'logs'), { recursive: true, mode: 0o700 });
      mkdirSync(target, { recursive: true, mode: 0o700 });
      symlinkSync(target, link, 'junction');
      added.push(remove);
    }
    await execute();
  } catch (error) {
    for (const remove of added) remove();
    throw error;
  }
  for (const remove of obsolete) remove();
}

function legacyConfig(cache, installing) {
  const path = join(cache, 'config.json');
  const file = lstatSync(path, { throwIfNoEntry: false });
  const orphaned = windows && !file && existsSync(join(cache, 'current'));
  if (orphaned || existsSync(join(cache, 'configs/inner/data_config.json'))) {
    throw new Error('检测到其他 LoongSuite Pilot 配置，请先解除冲突');
  }
  if (!file) return;
  if (!installing) throw new Error('与旧版 Pilot 配置冲突，无法卸载');
  const logs = lstatSync(join(cache, 'logs'), { throwIfNoEntry: false });
  if (!file.isFile() || !lstatSync(cache).isDirectory() || (logs && !logs.isDirectory())) {
    throw new Error('请检查旧版 Pilot 的配置和日志目录');
  }
  return readConfig(path).config;
}

// 默认目录仍是插件的写入路径，移走旧日志，避免把历史事件上报到新应用。
async function backupLegacy(cache, root, execute, rollback) {
  const dirs = pluginIds.filter((id) => {
    const dir = join(cache, 'logs', id);
    const stat = lstatSync(dir, { throwIfNoEntry: false });
    if (stat?.isDirectory()) return true;
    if (!stat || ownsLink(dir, join(root, 'logs', id))) return false;
    throw new Error(`请检查旧版 Pilot 的 ${id} 日志目录`);
  });
  const backup = mkdtempSync(join(cache, 'backup-'));
  rollback.push(() => rmdirSync(backup));
  const move = (source, name) => {
    const target = join(backup, name);
    renameSync(source, target);
    rollback.push(() => renameSync(target, source));
  };
  // 先用旧数据目录正常卸载，清理共享服务和客户端 Hook，保留数据。
  if (existsSync(join(cache, 'current'))) await execute(cache);
  for (const id of dirs) move(join(cache, 'logs', id), id);
  move(join(cache, 'config.json'), 'config.json');
  return backup;
}

export async function configure(home, options, execute) {
  const root = join(home, dataDir);
  const path = join(root, 'config.json');
  const cache = join(home, pilotDir);
  const legacy = legacyConfig(cache, Boolean(options));
  // Unix 安装器固定在默认目录写入版本指针。各平台仍共用服务名。
  const current = join(windows ? root : cache, 'current');
  const { content, config } = readConfig(path);
  const existing = content !== undefined || ((windows || !legacy) && existsSync(current));
  if ((existing || !options) && config.bkmLlmPilot !== true) {
    throw new Error('仅管理由 bkm-llm-pilot 创建的配置');
  }
  if (!options) return withPluginLogs(root, cache, [], () => execute(root));

  const agents = selection(options.agents, options.supported, legacy);
  // 安装器会合并配置并立即启动服务，首次启动前就要写入导出策略。
  mkdirSync(root, { recursive: true, mode: 0o700 });
  const saveConfig = (value) => save(path, `${JSON.stringify(value, null, 2)}\n`);
  saveConfig(settings(config, { ...options, agents }, root));
  const rollback = [];
  let backup;
  try {
    if (legacy) backup = await backupLegacy(cache, root, execute, rollback);
    await withPluginLogs(root, cache, agents, () => execute(root, agents));
  } catch (error) {
    // 首次部署可能已写入版本指针。保留归属标记，以便重试或卸载。
    if (content !== undefined) save(path, content);
    else if ((!legacy || backup) && existsSync(current)) saveConfig({ bkmLlmPilot: true, enabled: false });
    else rmSync(path, { force: true });
    for (const restore of rollback.reverse()) restore();
    if (backup) throw new Error(`已恢复旧配置和日志。${error.message}`, { cause: error });
    throw error;
  }
  if (backup) console.log(`采集范围为 ${agents}，旧版 Pilot 配置已备份到 ${backup}`);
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

// Pilot 1.25.1 的 launchd 和 systemd 启动器不会继承安装参数（上游 #576）。
export function startUnixService(home) {
  const launcher = join(home, '.local/bin/loongsuite-pilot');
  const cache = join(home, pilotDir);
  copyFileSync(join(home, dataDir, 'node-bin'), join(cache, 'node-bin'));
  copyFileSync(launcher, join(cache, 'bin/loongsuite-pilot'));
  const wrapper = `#!/usr/bin/env bash
export LOONGSUITE_PILOT_DATA_DIR="$HOME/${dataDir}"
exec "$HOME/${pilotDir}/bin/loongsuite-pilot" "$@"
`;
  save(launcher, wrapper, 0o755);
  execFileSync(launcher, ['start'], { stdio: 'ignore', env: { ...process.env, HOME: home } });
}

export function runInstaller(root, script, archive, agents) {
  const [program, ...args] = command(windows, script, root, archive, agents);
  // Windows 卸载会清空独立的缓存目录，不能让它指向其他安装的默认目录。
  const env = { ...process.env, LOONGSUITE_PILOT_DATA_DIR: root };
  if (windows) env.LOONGSUITE_PILOT_CACHE_DIR = root;
  try {
    execFileSync(program, args, { stdio: 'ignore', env });
    if (archive && !windows) startUnixService(dirname(root));
  } catch (error) {
    throw new Error(`采集服务${archive ? '安装' : '卸载'}失败（${error.code || error.status}）`);
  }
}

export async function run(action, options, home = homedir()) {
  const root = join(home, dataDir);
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
    let archive;
    let install;
    if (action !== 'uninstall') {
      archive = await download(dir, windows ? 'loongsuite-pilot.zip' : 'loongsuite-pilot.tar.gz');
      const supported = agentIds(archive);
      if (action === 'agents') return supported;
      install = { ...options, supported };
    }
    const script = await download(dir, windows ? 'installer.ps1' : 'installer.sh');
    await configure(home, install, async (target, agents) => {
      if (!agents) return runInstaller(target, script);
      const started = Date.now();
      runInstaller(target, script, archive, agents);
      await waitForPilot(target, started);
    });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
