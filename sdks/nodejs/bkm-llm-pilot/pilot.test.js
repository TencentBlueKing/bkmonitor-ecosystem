// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import timers from 'node:timers/promises';
import normalizer from './normalizer.mjs';
import {
  agentIds,
  command,
  configure,
  download,
  endpointUrl,
  selection,
  run,
  runInstaller,
  startUnixService,
  waitForPilot,
} from './pilot.js';

const options = {
  endpoint: 'https://collector.example.com/v1/traces',
  supported: ['antigravity', 'codex', 'copilot', 'cursor', 'cursor-cli', 'dsh', 'hermes-agent', 'trae-agent'],
  agents: ['codex'],
  token: 'test-only',
};

const disabled = { bkmLlmPilot: true, enabled: false };
const retained = '{"bkmLlmPilot":true,"enabled":true,"otlpTrace":{"headers":{"x-bk-token":"previous"}}}\n';

function sandbox(t) {
  const home = mkdtempSync(join(tmpdir(), 'pilot test-'));
  t.after(() => rmSync(home, { force: true, recursive: true }));
  const root = join(home, '.bkm-llm-pilot');
  const cache = join(home, '.loongsuite-pilot');
  mkdirSync(root);
  mkdirSync(cache);
  return { home, root, cache, path: join(root, 'config.json') };
}

test('首次启动前写入蓝鲸导出策略，未选中的 Agent 默认关闭', async (t) => {
  const { home, path } = sandbox(t);
  const agents = selection(
    ['codex', 'cursor', 'dsh', 'hermes-agent', 'antigravity', 'cursor'],
    options.supported,
  );
  await configure(home, { ...options, agents }, () => {
    const c = JSON.parse(readFileSync(path));
    assert.equal(c.collectLog, true);
    assert.equal(c.collectTrace, true);
    assert.equal(c.enableStatusBarApp, false);
    assert.equal(c.dashboard.enabled, false);
    assert.equal(c.autoUpdate.enabled, false);
    assert.deepEqual(c.otlpTrace, {
      spanEnrichers: [join(import.meta.dirname, 'normalizer.mjs')],
      endpoint: options.endpoint,
      compression: 'gzip',
      headers: { 'x-bk-token': options.token },
    });
    assert.deepEqual(
      Object.keys(c.agents).filter((id) => c.agents[id].enabled),
      ['antigravity', 'codex', 'cursor', 'cursor-cli', 'dsh', 'hermes-agent'],
    );
    assert.equal(c.agents.copilot.enabled, false);
    assert.equal(c.agents['trae-agent'].enabled, false);
    if (process.platform !== 'win32') assert.equal(statSync(path).mode & 0o777, 0o600);
  });
});

test('重新安装替换旧的导出配置和 Agent 范围，保留用户策略', async (t) => {
  const { home, path } = sandbox(t);
  const agents = { dsh: { enabled: true, captureMessageContent: false } };
  writeFileSync(
    path,
    JSON.stringify({ bkmLlmPilot: true, userId: 'demo', agents, otlpTrace: { headers: { old: 'value' } } }),
  );
  await configure(home, options, () => {});
  const config = JSON.parse(readFileSync(path));
  assert.equal(config.userId, 'demo');
  assert.deepEqual(config.agents.dsh, { enabled: false, captureMessageContent: false });
  assert.deepEqual(config.otlpTrace.headers, { 'x-bk-token': options.token });
  await configure(home, undefined, () => assert.equal(existsSync(path), true));
});

test('多个 Agent 共用指定服务名，重装时省略则恢复按 Agent 命名', async (t) => {
  const { home, path } = sandbox(t);
  const install = { ...options, agents: ['codex', 'dsh'] };
  await configure(home, { ...install, serviceName: 'coding-assistant' }, () => {
    const config = JSON.parse(readFileSync(path));
    assert.equal(config.serviceName, 'coding-assistant');
    assert.equal(config.agents.codex.enabled, true);
    assert.equal(config.agents.dsh.enabled, true);
  });
  await configure(home, install, () => {
    const config = JSON.parse(readFileSync(path));
    assert.equal(config.serviceName, undefined);
    assert.equal(config.serviceNamePrefix, 'bkm-llm-pilot');
  });
});

test('安装器失败时恢复原文件，首次安装失败不遗留 Token', async (t) => {
  const { home, path } = sandbox(t);
  const fail = () => {
    throw new Error('failed');
  };
  await assert.rejects(configure(home, options, fail), /failed/);
  assert.equal(existsSync(path), false);
  const old = '{"bkmLlmPilot":true}\n';
  writeFileSync(path, old);
  await assert.rejects(configure(home, options, fail), /failed/);
  assert.equal(readFileSync(path, 'utf8'), old);
});

test('首次部署后启动失败仍可重试和卸载，不保留 Token', async (t) => {
  const { home, root, cache, path } = sandbox(t);
  const current = join(process.platform === 'win32' ? root : cache, 'current');
  const start = () => {
    writeFileSync(current, 'managed');
    return waitForPilot(root, Date.now(), 1);
  };
  await assert.rejects(configure(home, options, start), /心跳/);
  assert.deepEqual(JSON.parse(readFileSync(path)), disabled);
  await assert.rejects(run('status', undefined, home), /未启用/);
  const uninstall = t.mock.fn();
  await configure(home, undefined, uninstall);
  assert.equal(uninstall.mock.callCount(), 1);
  await configure(home, options, () => {});
  const config = JSON.parse(readFileSync(path));
  assert.equal(config.enabled, true);
  assert.equal(config.otlpTrace.headers['x-bk-token'], options.token);
});

test('拒绝覆盖或卸载独立安装及损坏的配置', async (t) => {
  const { home, cache, path } = sandbox(t);
  writeFileSync(join(cache, 'current'), 'independent');
  await assert.rejects(configure(home, options, assert.fail), /仅管理|冲突/);
  rmSync(join(cache, 'current'));
  for (const content of ['{}', 'null', '{"token":"secret"']) {
    writeFileSync(path, content);
    for (const action of [options, undefined]) {
      await assert.rejects(configure(home, action, assert.fail), /配置/);
      assert.equal(readFileSync(path, 'utf8'), content);
    }
  }
});

test('拒绝错误地址、未知 Agent 和空 Token', () => {
  for (const url of ['file:///tmp', 'https://user@host', 'https://host?token=x', 'https://host/#x']) {
    assert.throws(() => endpointUrl(url));
  }
  assert.equal(endpointUrl(options.endpoint), options.endpoint);
  for (const ids of [[], ['codex', ''], ['codex', 'typo'], ['all', 'codex']]) {
    assert.throws(() => selection(ids, options.supported));
  }
  assert.deepEqual(selection(['cursor-cli'], options.supported), ['cursor-cli', 'cursor']);
  const result = spawnSync(
    process.execPath,
    ['cli.js', 'install', '--endpoint', options.endpoint, '--agents', 'codex'],
    { input: '\n', encoding: 'utf8' },
  );
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Token/);
});

test('Qoder 的 JetBrains 插件需要显式选择共用的采集器', () => {
  const supported = ['qoder', 'qoder-jetbrains'];
  assert.throws(() => selection(['qoder-jetbrains'], supported), /--agents qoder,qoder-jetbrains/);
  assert.deepEqual(selection(supported, supported), supported);
});

test('安装和卸载都指定蓝鲸目录，卸载保留数据', (t) => {
  const { root } = sandbox(t);
  const file = join(root, 'archive');
  for (const windows of [true, false]) {
    const args = command(windows, 'installer', root, file, ['codex']);
    const flag = windows ? '-DataDir' : '--data-dir';
    assert.equal(args[args.indexOf(flag) + 1], root);
    assert.deepEqual(command(windows, 'installer', root).slice(-3), ['uninstall', flag, root]);
    if (windows) assert.equal(args[args.indexOf('-PackageUrl') + 1], file);
    else {
      assert.match(args[args.indexOf('--package-url') + 1], /^file:.*pilot%20test.*archive$/);
      assert.ok(args.includes('--no-start'));
    }
  }
});

function backupDir(cache) {
  const name = readdirSync(cache).find((entry) => entry.startsWith('backup-'));
  return join(cache, name);
}

test('迁移只合并显式启用且受支持的 Agent，重装可缩小范围', async (t) => {
  const { home, root, cache, path } = sandbox(t);
  const legacy = join(cache, 'config.json');
  const current = join(cache, 'current');
  const old = {
    agents: {
      codex: { enabled: true },
      dsh: { enabled: true, captureMessageContent: false },
      'cursor-cli': { enabled: true },
      copilot: { enabled: false },
      antigravity: {},
      retired: { enabled: true },
    },
    userId: 'old-user',
    otlpTrace: { endpoint: 'https://old.example.com', headers: { token: 'old-token' } },
  };
  const original = `\uFEFF${JSON.stringify(old)}`;
  writeFileSync(legacy, original);
  writeFileSync(current, 'legacy');
  const calls = [];
  await configure(home, options, (target, agents) => {
    calls.push([target, agents]);
    if (target === cache) {
      assert.ok(existsSync(legacy));
      rmSync(current);
    }
  });
  assert.deepEqual(calls, [
    [cache, undefined],
    [root, ['codex', 'cursor-cli', 'dsh', 'cursor']],
  ]);
  const config = JSON.parse(readFileSync(path));
  assert.deepEqual(
    Object.keys(config.agents).filter((id) => config.agents[id].enabled),
    ['codex', 'cursor', 'cursor-cli', 'dsh'],
  );
  assert.deepEqual(config.agents.dsh, { enabled: true });
  assert.equal(config.userId, undefined);
  assert.equal(config.otlpTrace.endpoint, options.endpoint);
  assert.deepEqual(config.otlpTrace.headers, { 'x-bk-token': options.token });
  assert.ok(!existsSync(legacy));
  const backup = backupDir(cache);
  assert.equal(readFileSync(join(backup, 'config.json'), 'utf8'), original);
  assert.ok(!existsSync(join(backup, 'runtime')));
  await configure(home, options, (_, agents) => assert.deepEqual(agents, ['codex']));
  assert.equal(JSON.parse(readFileSync(path)).agents.dsh.enabled, false);
});

test('不恢复全局停用的采集，显式 all 保留自动发现', () => {
  const legacy = { enabled: false, agents: { dsh: { enabled: true } } };
  assert.deepEqual(selection(options.agents, options.supported, legacy), ['codex']);
  assert.equal(selection('all', options.supported, { ...legacy, enabled: true }), 'all');
});

test('旧服务卸载失败时停止迁移，不把旧版本标记为蓝鲸安装', async (t) => {
  const { home, cache, path } = sandbox(t);
  const legacy = join(cache, 'config.json');
  writeFileSync(legacy, '{}');
  writeFileSync(join(cache, 'current'), 'legacy');
  await assert.rejects(
    configure(home, options, (target) => {
      assert.equal(target, cache);
      throw new Error('failed');
    }),
    /failed/,
  );
  assert.ok(!existsSync(path));
  assert.equal(readFileSync(legacy, 'utf8'), '{}');
});

test('日志路径冲突时在卸载旧服务前退出', async (t) => {
  const { home, cache, path } = sandbox(t);
  writeFileSync(join(cache, 'config.json'), '{"agents":{"opencode":{"enabled":true}}}');
  writeFileSync(join(cache, 'current'), 'legacy');
  mkdirSync(join(cache, 'logs'));
  writeFileSync(join(cache, 'logs/opencode'), 'other');
  await assert.rejects(
    configure(home, { ...options, supported: ['codex', 'opencode'] }, assert.fail),
    /opencode/,
  );
  assert.ok(!existsSync(path));
  assert.equal(readFileSync(join(cache, 'logs/opencode'), 'utf8'), 'other');
});

test('新日志目录不可用时不卸载旧服务', async (t) => {
  const { home, root, cache, path } = sandbox(t);
  writeFileSync(join(cache, 'config.json'), '{}');
  writeFileSync(join(cache, 'current'), 'legacy');
  writeFileSync(join(root, 'logs'), 'other');
  const execute = t.mock.fn();
  await assert.rejects(configure(home, { ...options, agents: 'all' }, execute), /logs/);
  assert.equal(execute.mock.callCount(), 0);
  assert.ok(!existsSync(path));
});

test('旧进程存活但心跳过期或缺失时，迁移不改写配置或卸载旧服务', async (t) => {
  const { home, cache, path } = sandbox(t);
  const legacy = join(cache, 'config.json');
  const heartbeat = join(cache, 'logs/runtime.json');
  mkdirSync(join(cache, 'logs'));
  writeFileSync(legacy, '{}');
  writeFileSync(join(cache, 'current'), 'legacy');
  const execute = t.mock.fn();
  const blocked = () => assert.rejects(configure(home, options, execute), /旧版.*运行状态/);
  writeFileSync(heartbeat, JSON.stringify({ status: 'active', pid: process.pid, updatedAt: new Date(0) }));
  await blocked();
  writeFileSync(join(cache, 'loongsuite-pilot.pid'), `${process.pid}\n`);
  await blocked();
  rmSync(heartbeat);
  await blocked();
  assert.equal(execute.mock.callCount(), 0);
  assert.equal(readFileSync(legacy, 'utf8'), '{}');
  assert.ok(!existsSync(path));
});

test('新服务启动失败时先卸载新服务，再用原版本和配置恢复旧服务', async (t) => {
  const { home, root, cache, path } = sandbox(t);
  writeFileSync(path, retained);
  const bin = join(home, '.local/bin');
  const win = process.platform === 'win32';
  const launcher = join(bin, win ? 'loongsuite-pilot-service.ps1' : 'loongsuite-pilot');
  const current = join(cache, 'current');
  const heartbeat = join(cache, 'logs/runtime.json');
  const legacy = join(cache, 'config.json');
  const content = '{"agents":{"opencode":{"enabled":true}}}';
  mkdirSync(bin, { recursive: true });
  mkdirSync(join(cache, 'logs/opencode'), { recursive: true });
  writeFileSync(legacy, content);
  writeFileSync(current, '1.24.0');
  writeFileSync(
    heartbeat,
    JSON.stringify({ status: 'active', packageVersion: '1.24.0', pid: process.pid, updatedAt: new Date() }),
  );
  const script = win
    ? '& node "$PSScriptRoot/boot.cjs" $args[0]'
    : '#!/bin/sh\nnode "$(dirname "$0")/boot.cjs" "$1"';
  writeFileSync(launcher, script, { mode: 0o755 });
  writeFileSync(
    join(bin, 'boot.cjs'),
    `
    const fs = require('node:fs');
    const root = require('node:path').resolve(__dirname, '../../.loongsuite-pilot');
    const config = JSON.parse(fs.readFileSync(root + '/config.json'));
    if (process.argv[2] !== 'start' || !config.agents.opencode.enabled) process.exit(1);
    const packageVersion = fs.readFileSync(root + '/current', 'utf8');
    fs.writeFileSync(root + '/logs/runtime.json', JSON.stringify({
      status: 'active', packageVersion, pid: ${process.pid}, updatedAt: new Date()
    }));
  `,
  );
  const calls = [];
  const execute = (target, agents) => {
    calls.push([target, agents]);
    const pointer = join(win ? target : cache, 'current');
    if (agents) {
      writeFileSync(pointer, 'new');
      writeFileSync(launcher, 'new');
      throw new Error('failed');
    }
    if (target === root) assert.deepEqual(JSON.parse(readFileSync(path)), disabled);
    rmSync(launcher);
    rmSync(pointer);
    if (target === cache) rmSync(heartbeat);
  };
  await assert.rejects(configure(home, { ...options, agents: 'all' }, execute), /旧版采集服务已恢复/);
  assert.deepEqual(calls, [
    [cache, undefined],
    [root, 'all'],
    [root, undefined],
  ]);
  assert.equal(readFileSync(legacy, 'utf8'), content);
  assert.equal(readFileSync(path, 'utf8'), retained);
  assert.equal(readFileSync(launcher, 'utf8'), script);
  assert.equal(JSON.parse(readFileSync(heartbeat)).packageVersion, '1.24.0');
  assert.ok(!readdirSync(cache).some((name) => name.startsWith('backup-')));
});

test('版本部署中断时还原停用的旧安装，不启动服务', async (t) => {
  const { home, cache } = sandbox(t);
  const current = join(cache, 'current');
  const versions = join(cache, 'versions');
  mkdirSync(versions);
  writeFileSync(join(versions, 'old'), 'original');
  writeFileSync(join(cache, 'config.json'), '{"enabled":false}');
  writeFileSync(current, 'old');
  const execute = (target) => {
    if (target === cache) {
      rmSync(current);
      rmSync(versions, { recursive: true });
      return;
    }
    mkdirSync(versions);
    throw new Error('failed');
  };
  await assert.rejects(configure(home, options, execute), /已恢复旧配置和日志/);
  assert.equal(readFileSync(current, 'utf8'), 'old');
  assert.equal(readFileSync(join(versions, 'old'), 'utf8'), 'original');
});

for (const prior of [undefined, retained]) {
  test(`清理失败时保留备份和无 Token 的停用标记（${prior ? '有' : '无'}原蓝鲸配置）`, async (t) => {
    const { home, root, cache, path } = sandbox(t);
    if (prior) writeFileSync(path, prior);
    const old = join(cache, 'current');
    const config = '{"agents":{"codex":{"enabled":true}}}';
    writeFileSync(join(cache, 'config.json'), config);
    writeFileSync(old, 'legacy');
    const execute = (target, agents) => {
      if (target === cache) {
        if (prior) assert.ok(existsSync(join(backupDir(cache), 'runtime/bkm-config.json')));
        return rmSync(old);
      }
      if (!agents) {
        assert.deepEqual(JSON.parse(readFileSync(path)), disabled);
        throw new Error('cleanup failed');
      }
      writeFileSync(join(process.platform === 'win32' ? root : cache, 'current'), 'new');
      throw new Error('start failed');
    };
    await assert.rejects(configure(home, options, execute), /start failed.*未能完整恢复.*cleanup failed/);
    const backup = backupDir(cache);
    assert.ok(!existsSync(join(cache, 'config.json')));
    assert.equal(readFileSync(join(backup, 'config.json'), 'utf8'), config);
    assert.equal(readFileSync(join(backup, 'runtime/current'), 'utf8'), 'legacy');
    if (prior) assert.equal(readFileSync(join(backup, 'runtime/bkm-config.json'), 'utf8'), prior);
    assert.deepEqual(JSON.parse(readFileSync(path)), disabled);
  });
}

test('旧插件日志不进入新目录，启动失败可原样恢复后重试', async (t) => {
  const { home, cache, root, path } = sandbox(t);
  const legacy = join(cache, 'config.json');
  const old = '{"agents":{"opencode":{"enabled":true}}}';
  const dir = join(cache, 'logs/opencode');
  const event = join(dir, 'old.jsonl');
  const opts = { ...options, supported: ['opencode', 'codex'] };
  writeFileSync(legacy, old);
  mkdirSync(dir, { recursive: true });
  writeFileSync(event, 'old');
  await assert.rejects(
    configure(home, opts, () => {
      assert.ok(!existsSync(event));
      writeFileSync(join(dir, 'new.jsonl'), 'new');
      throw new Error('failed');
    }),
    /已恢复旧配置和日志/,
  );
  assert.equal(readFileSync(legacy, 'utf8'), old);
  assert.equal(readFileSync(event, 'utf8'), 'old');
  assert.equal(readFileSync(join(root, 'logs/opencode/new.jsonl'), 'utf8'), 'new');
  assert.ok(!existsSync(path));
  assert.ok(!readdirSync(cache).some((name) => name.startsWith('backup-')));
  await configure(home, opts, (_, ids) => assert.deepEqual(ids, ['codex', 'opencode']));
  assert.ok(!existsSync(event));
});

test('卸载、无效配置或非法选择不会接管旧版 Pilot', async (t) => {
  const { home, cache, path } = sandbox(t);
  const legacy = join(cache, 'config.json');
  writeFileSync(legacy, '{}');
  await assert.rejects(configure(home, undefined, assert.fail), /冲突/);
  await assert.rejects(configure(home, { ...options, agents: ['typo'] }, assert.fail), /Agent/);
  assert.ok(!existsSync(path));
  writeFileSync(path, '{"bkmLlmPilot":true}');
  await assert.rejects(configure(home, undefined, assert.fail), /冲突/);
  for (const body of ['null', '[]', '{"agents":[]}', '{"token":"secret"']) {
    writeFileSync(legacy, body);
    await assert.rejects(configure(home, options, assert.fail), /配置/);
    assert.equal(readFileSync(legacy, 'utf8'), body);
    assert.equal(readFileSync(path, 'utf8'), '{"bkmLlmPilot":true}');
  }
});

test('兼容写入默认日志路径的插件，切换范围和卸载时只移除自己的链接', async (t) => {
  const { home, root, cache } = sandbox(t);
  const plugin = join(cache, 'logs/opencode');
  const own = join(root, 'logs/opencode');
  const foreign = join(cache, 'logs/openclaw');
  const opts = { ...options, agents: ['opencode'], supported: ['opencode', 'openclaw', 'codex'] };
  mkdirSync(foreign, { recursive: true });
  await configure(home, opts, () => {});
  writeFileSync(join(plugin, 'event.jsonl'), '{}');
  assert.equal(readFileSync(join(own, 'event.jsonl'), 'utf8'), '{}');
  await assert.rejects(configure(home, { ...opts, agents: 'all' }, assert.fail), /openclaw/);
  assert.ok(!existsSync(join(cache, 'logs/mimo-code')));
  await configure(home, options, () => {});
  assert.ok(!existsSync(plugin));
  await configure(home, opts, () => {});
  await configure(home, undefined, () => {});
  assert.ok(!existsSync(plugin));
  assert.ok(existsSync(foreign));
  assert.ok(existsSync(join(own, 'event.jsonl')));
});

test('Windows 可解压 ZIP，安装和卸载共用蓝鲸缓存目录', { skip: process.platform !== 'win32' }, (t) => {
  const { home, root } = sandbox(t);
  const script = join(home, 'installer.ps1');
  const archive = join(home, 'package.zip');
  writeFileSync(
    script,
    `param($Action, $DataDir, $Version, $PackageUrl, [switch]$PreferSystemNode, [switch]$AllAgents)
$ErrorActionPreference = 'Stop'
if ($env:LOONGSUITE_PILOT_CACHE_DIR -ne $DataDir) { exit 1 }
& node -e 'if (typeof require("fs").readFileSync !== "function") process.exit(1)'
if ($LASTEXITCODE -ne 0) { exit 1 }
if ($PackageUrl) { Expand-Archive -LiteralPath $PackageUrl -DestinationPath $DataDir -Force }
Set-Content -Path (Join-Path $DataDir $Action) -Value 'ok'
`,
  );
  const tar = join(process.env.SystemRoot, 'System32', 'tar.exe');
  execFileSync(tar, ['-acf', archive, 'installer.ps1'], { cwd: home });
  runInstaller(root, script, archive, 'all');
  assert.ok(existsSync(join(root, 'installer.ps1')));
  runInstaller(root, script);
  assert.ok(existsSync(join(root, 'install')));
  assert.ok(existsSync(join(root, 'uninstall')));
});

test('Unix 服务在全新环境重启时仍使用蓝鲸目录', { skip: process.platform === 'win32' }, (t) => {
  const { home, root, cache } = sandbox(t);
  const launcher = join(home, '.local/bin/loongsuite-pilot');
  mkdirSync(join(home, '.local/bin'), { recursive: true });
  mkdirSync(join(cache, 'bin'));
  writeFileSync(join(root, 'node-bin'), process.execPath);
  writeFileSync(launcher, '#!/bin/sh\necho "$LOONGSUITE_PILOT_DATA_DIR" > "$HOME/$1"\n', { mode: 0o755 });
  const env = {
    HOME: home,
    PATH: process.env.PATH,
    AGENT_DATA_COLLECTION_CONFIG: join(cache, 'config.json'),
  };
  startUnixService(home);
  assert.equal(readFileSync(join(home, 'start'), 'utf8').trim(), root);
  execFileSync(launcher, ['run'], { env });
  assert.equal(readFileSync(join(home, 'run'), 'utf8').trim(), root);
  assert.equal(readFileSync(join(cache, 'node-bin'), 'utf8'), process.execPath);
  assert.equal(existsSync(join(cache, 'config.json')), false);
});

test('旧安装或缓存校验失败时重新下载卸载脚本', async (t) => {
  const { home, root, path } = sandbox(t);
  const installer = process.platform === 'win32' ? 'installer.ps1' : 'installer.sh';
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('invalid'));
  await assert.rejects(run('uninstall', undefined, home), /仅管理/);
  assert.equal(fetch.mock.callCount(), 0);

  writeFileSync(path, JSON.stringify({ bkmLlmPilot: true }));
  await assert.rejects(run('uninstall', undefined, home), /SHA-256/);
  writeFileSync(join(root, installer), 'exit 0');
  await assert.rejects(run('uninstall', undefined, home), /SHA-256/);
  assert.equal(fetch.mock.callCount(), 2);
  for (const call of fetch.mock.calls) assert.ok(call.arguments[0].endsWith(`/${installer}`));
});

test('校验失败时不保留安装器或临时文件', async (t) => {
  const { root } = sandbox(t);
  t.mock.method(globalThis, 'fetch', async () => new Response('invalid'));
  await assert.rejects(download(root, 'installer.sh'), /SHA-256/);
  assert.deepEqual(readdirSync(root), []);
});

test('下载中断时清理不完整的文件', async (t) => {
  const { root } = sandbox(t);
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array([1, 2, 3]));
    },
    pull(controller) {
      controller.error(new Error('interrupted'));
    },
  });
  t.mock.method(globalThis, 'fetch', async () => new Response(body));
  await assert.rejects(download(root, 'installer.sh'), /interrupted/);
  assert.deepEqual(readdirSync(root), []);
});

test('忽略旧心跳，首次启动超过 10 秒仍能识别新心跳', async (t) => {
  const { home, root, path } = sandbox(t);
  mkdirSync(join(root, 'logs'));
  const file = join(root, 'logs/runtime.json');
  const publish = (time) =>
    writeFileSync(
      file,
      JSON.stringify({
        status: 'active',
        pid: process.pid,
        packageVersion: '1.25.1',
        updatedAt: new Date(time),
      }),
    );
  publish(0);
  const started = Date.now();
  await assert.rejects(waitForPilot(root, started, 1), /心跳/);

  let elapsed = 0;
  t.mock.method(timers, 'setTimeout', async (ms) => {
    elapsed += ms;
    if (elapsed >= 16_000) publish(started + elapsed);
  });
  await waitForPilot(root, started);
  writeFileSync(path, '{"bkmLlmPilot":true}');
  await run('status', undefined, home);
});

test('额外的托管配置可能改变上报目标，安装前拒绝执行', async (t) => {
  const { home, root, path } = sandbox(t);
  mkdirSync(join(root, 'configs/inner'), { recursive: true });
  writeFileSync(join(root, 'configs/inner/data_config.json'), '{}');
  await assert.rejects(run('install', options, home), /冲突/);
  assert.equal(existsSync(path), false);
});

function packageAgents(root) {
  const dir = join(root, 'package', 'agents.d');
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(root, 'package', 'package.json'), '{}');
  for (const id of ['new-client', 'codex', 'codebuddy-ide']) {
    writeFileSync(join(dir, `${id}.json`), JSON.stringify({ id }));
  }
  const archive = join(root, 'agents.tar');
  execFileSync('tar', ['-cf', 'agents.tar', 'package'], { cwd: root });
  return agentIds(archive);
}

test('从发行包发现新增的 Agent，忽略其他目录的文件', (t) => {
  const supported = packageAgents(sandbox(t).root);
  assert.deepEqual(supported, ['codebuddy-ide', 'codebuddy-ide-intl', 'codex', 'new-client', 'wukong']);
  assert.deepEqual(selection(['new-client'], supported), ['new-client']);
});

test('从 all 切回 Codex 时关闭没有独立定义文件的监听器', async (t) => {
  const { home, root, path } = sandbox(t);
  const supported = packageAgents(root);
  for (const agents of ['all', ['codex'], ['codebuddy-ide-intl', 'wukong']]) {
    await configure(home, { ...options, supported, agents: selection(agents, supported) }, () => {});
    const config = JSON.parse(readFileSync(path));
    const enabled = supported.filter((id) => config.agents[id]?.enabled !== false);
    assert.deepEqual(enabled, agents === 'all' ? supported : agents);
  }
});

test('显式选择 all 时移除范围限制，保留单个客户端的采集策略', async (t) => {
  const { home, root, path } = sandbox(t);
  const agents = { dsh: { enabled: false, captureMessageContent: false } };
  writeFileSync(path, JSON.stringify({ bkmLlmPilot: true, agents }));
  await configure(home, { ...options, agents: selection('all', options.supported) }, () => {
    const config = JSON.parse(readFileSync(path));
    assert.deepEqual(config.agents.dsh, { captureMessageContent: false });
    assert.equal(config.dataDir, root);
  });
  assert.equal(command(true, 'setup', root, 'package.zip', 'all').at(-1), '-AllAgents');
  assert.equal(command(false, 'setup', root, 'package.tar.gz', 'all').at(-1), '--all-agents');
  await configure(home, options, () => {});
  assert.equal(JSON.parse(readFileSync(path)).agents.dsh.enabled, false);
});

test('安装时可省略 Agent，拒绝显式空值且不回显 Token', (t) => {
  const { path } = sandbox(t);
  writeFileSync(path, JSON.stringify({ endpoint: options.endpoint }));
  const args = ['--endpoint', options.endpoint];
  for (const [flags, expected] of [
    [args, /Token/],
    [['--config', path], /Token/],
    [[...args, '--agents', ''], /Agent/],
    [[...args, '--token', options.token, '--service-name', '  '], /服务名/],
    [[...args, '--token', 'test-only invalid'], /Token/],
  ]) {
    const result = spawnSync(process.execPath, ['cli.js', 'install', ...flags], {
      input: '',
      encoding: 'utf8',
    });
    assert.equal(result.status, 1);
    assert.match(result.stderr, expected);
    assert.doesNotMatch(result.stderr, /test-only/);
  }
});

test('配置文件和命令行参数互斥，错误信息不泄漏 Token', (t) => {
  const { path } = sandbox(t);
  for (const [body, args] of [
    ['{"token":"test-only"', []],
    [JSON.stringify(options), ['--agents', 'all']],
    [JSON.stringify(options), ['--token', options.token]],
    [JSON.stringify(options), ['--service-name', 'custom']],
    [JSON.stringify({ ...options, serviceName: 42 }), []],
    [JSON.stringify({ ...options, agents: [] }), []],
  ]) {
    writeFileSync(path, body);
    const result = spawnSync(process.execPath, ['cli.js', 'install', '--config', path, ...args], {
      encoding: 'utf8',
    });
    assert.equal(result.status, 1);
    assert.doesNotMatch(result.stderr, /test-only/);
  }
});

test('补齐标准属性，保留零值、已有字段和原始输入', () => {
  const attributes = Object.freeze({
    'gen_ai.session.id': 'session',
    'gen_ai.conversation.id': 'conversation',
    'gen_ai.user.id': 'user',
    'gen_ai.system': 'provider',
    'gen_ai.usage.cache_creation.input_tokens': 0,
    'gen_ai.response.time_to_first_token': 250_000_000,
    'gen_ai.tool.type': 'custom',
  });
  assert.deepEqual(normalizer.enrich({ attributes }), {
    'user.id': 'user',
    'gen_ai.provider.name': 'provider',
    'gen_ai.usage.cache_write.input_tokens': 0,
    'gen_ai.response.time_to_first_chunk': 0.25,
  });
});

test('工具类型按原值上报，缺失时不补默认值', () => {
  for (const type of ['custom', 'function', 'extension', 'datastore', 'vendor_tool']) {
    const attributes = Object.freeze({ 'gen_ai.tool.type': type });
    assert.equal(normalizer.enrich({ attributes }), undefined);
  }
  assert.equal(normalizer.enrich({ attributes: { 'gen_ai.tool.name': 'functions.exec' } }), undefined);
});

test('统一结束原因和消息类型，单个消息解析失败不影响其他字段', () => {
  const messages = '[{"finish_reason":"tool_calls","parts":[{"type":"base64_blob","content":"AA=="}]}]';
  const attributes = {
    'gen_ai.response.finish_reasons': ['tool_use', 'end_turn', 'MAX_TOKENS', 'unknown'],
    'gen_ai.output.messages': messages,
    'gen_ai.input.messages': '[{"finish_reason":',
    'gen_ai.tool.type': 'extension',
    'gen_ai.response.time_to_first_chunk': 0,
    'gen_ai.response.time_to_first_token': 10,
  };
  assert.deepEqual(normalizer.enrich({ attributes }), {
    'gen_ai.response.finish_reasons': ['tool_call', 'stop', 'length', 'unknown'],
    'gen_ai.output.messages': '[{"finish_reason":"tool_call","parts":[{"type":"blob","content":"AA=="}]}]',
  });
});

test('标准消息和结束原因无需解析或复制，即使正文含有旧字段示例', (t) => {
  const text = `${'x'.repeat(1024 * 1024)}{"finish_reason":"tool_use","type":"base64_blob"}`;
  const message = { role: 'assistant', parts: [{ type: 'text', content: text }] };
  message['finish_reason'] = 'stop';
  const attributes = Object.freeze({
    'gen_ai.output.messages': JSON.stringify([message]),
    'gen_ai.response.finish_reasons': Object.freeze(['stop', 'tool_call']),
  });
  const parse = t.mock.method(JSON, 'parse');
  const stringify = t.mock.method(JSON, 'stringify');
  assert.equal(normalizer.enrich({ attributes }), undefined);
  assert.equal(parse.mock.callCount(), 0);
  assert.equal(stringify.mock.callCount(), 0);
});

test('Windows 路径和中文转义不触发消息解析', (t) => {
  const inputs = [
    JSON.stringify([{ role: 'user', parts: [{ type: 'text', content: 'C:\\users\\test' }] }]),
    '[{"role":"user","parts":[{"type":"text","content":"\\u4e2d\\u6587"}]}]',
  ];
  const parse = t.mock.method(JSON, 'parse');
  for (const raw of inputs) {
    assert.equal(normalizer.enrich({ attributes: { 'gen_ai.input.messages': raw } }), undefined);
  }
  assert.equal(parse.mock.callCount(), 0);
});

test('工具参数里的同名字段保持原样，不重新序列化消息', (t) => {
  const raw = '[ { "parts": [{"type":"tool_call","arguments":{"finish_reason":"tool_use"}}] } ]';
  const attributes = { 'gen_ai.input.messages': raw };
  const stringify = t.mock.method(JSON, 'stringify');
  assert.equal(normalizer.enrich({ attributes }), undefined);
  assert.equal(stringify.mock.callCount(), 0);
});

test('处理转义、空白和多个候选值，只更新需要转换的属性', () => {
  const raw = '[{"finish_reason":"stop"}, {"finish_reason" : "tool\\u005fuse"}]';
  const attributes = {
    'gen_ai.output.messages': raw,
    'gen_ai.response.finish_reasons': ['stop'],
    'gen_ai.session.id': 's',
  };
  assert.deepEqual(normalizer.enrich({ attributes }), {
    'gen_ai.conversation.id': 's',
    'gen_ai.output.messages': '[{"finish_reason":"stop"},{"finish_reason":"tool_call"}]',
  });
  assert.equal(attributes['gen_ai.output.messages'], raw);
});

test('转义的字段名和类型在消息及其 parts 中都能转换', () => {
  const raw = '[{"\\u0074ype":"base64\\u005fblob","parts":[{"type":"base64\\u005fblob"},{"type":"text"}]}]';
  const attributes = { 'gen_ai.output.messages': raw };
  assert.deepEqual(normalizer.enrich({ attributes }), {
    'gen_ai.output.messages': '[{"type":"blob","parts":[{"type":"blob"},{"type":"text"}]}]',
  });
});

test('分别识别旧版结束原因和顶层图片类型', () => {
  const attributes = {
    'gen_ai.output.messages': '[{"finish_reason" : "max_tokens"}]',
    'gen_ai.system_instructions': '[{"type":"base64_blob"}]',
  };
  assert.deepEqual(normalizer.enrich({ attributes }), {
    'gen_ai.output.messages': '[{"finish_reason":"length"}]',
    'gen_ai.system_instructions': '[{"type":"blob"}]',
  });
});

test('标量结束原因和供应商特有字段仍映射到标准数组', () => {
  for (const [attributes, expected] of [
    [{ 'gen_ai.response.finish_reasons': 'stop' }, ['stop']],
    [{ 'gen_ai.response.finish_reasons': [0, 'tool_calls'] }, ['0', 'tool_call']],
    [{ 'anthropic.message.stop_reason': 'end_turn' }, ['stop']],
    [{ 'anthropic.message.stop_reason': ['stop'] }, ['stop']],
  ]) {
    assert.deepEqual(normalizer.enrich({ attributes }), { 'gen_ai.response.finish_reasons': expected });
  }
});
