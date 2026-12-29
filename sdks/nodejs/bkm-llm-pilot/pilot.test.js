// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { command, configure, download, endpointUrl, selection, run, waitForPilot } from './pilot.js';

const options = {
  endpoint: 'https://collector.example.com/v1/traces',
  agents: ['codex'],
  token: 'test-only',
};

function sandbox(t) {
  const root = mkdtempSync(join(tmpdir(), 'pilot test-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  return { root, path: join(root, 'config.json') };
}

test('首次启动前写入蓝鲸导出策略，未选中的 Agent 默认关闭', (t) => {
  const { root, path } = sandbox(t);
  const agents = selection('codex, cursor,dsh,hermes-agent,antigravity,cursor');
  configure(root, { ...options, agents }, () => {
    const c = JSON.parse(readFileSync(path));
    assert.equal(c.collectLog, true);
    assert.equal(c.collectTrace, true);
    assert.equal(c.enableStatusBarApp, false);
    assert.equal(c.dashboard.enabled, false);
    assert.equal(c.autoUpdate.enabled, false);
    assert.deepEqual(c.otlpTrace, {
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

test('重新安装替换旧的导出配置和 Agent 范围，保留用户策略', (t) => {
  const { root, path } = sandbox(t);
  const agents = { dsh: { enabled: true, captureMessageContent: false } };
  writeFileSync(
    path,
    JSON.stringify({ bkmLlmPilot: true, userId: 'demo', agents, otlpTrace: { headers: { old: 'value' } } }),
  );
  configure(root, options, () => {});
  const config = JSON.parse(readFileSync(path));
  assert.equal(config.userId, 'demo');
  assert.deepEqual(config.agents.dsh, { enabled: false, captureMessageContent: false });
  assert.deepEqual(config.otlpTrace.headers, { 'x-bk-token': options.token });
  configure(root, undefined, () => assert.equal(existsSync(path), true));
});

test('安装器失败时恢复原文件，首次安装失败不遗留 Token', (t) => {
  const { root, path } = sandbox(t);
  const fail = () => {
    throw new Error('failed');
  };
  assert.throws(() => configure(root, options, fail), /failed/);
  assert.equal(existsSync(path), false);
  const old = '{"bkmLlmPilot":true}\n';
  writeFileSync(path, old);
  assert.throws(() => configure(root, options, fail), /failed/);
  assert.equal(readFileSync(path, 'utf8'), old);
});

test('拒绝覆盖或卸载独立安装及损坏的配置', (t) => {
  const { root, path } = sandbox(t);
  for (const content of ['{}', 'null', '{"token":"secret"']) {
    writeFileSync(path, content);
    for (const action of [options, undefined]) {
      assert.throws(() => configure(root, action, assert.fail), /配置/);
      assert.equal(readFileSync(path, 'utf8'), content);
    }
  }
});

test('拒绝错误地址、未知 Agent 和空 Token', () => {
  for (const url of ['file:///tmp', 'https://user@host', 'https://host?token=x', 'https://host/#x']) {
    assert.throws(() => endpointUrl(url));
  }
  assert.equal(endpointUrl(options.endpoint), options.endpoint);
  for (const ids of [undefined, 'codex,', 'codex,typo']) assert.throws(() => selection(ids));
  assert.deepEqual(selection('cursor-cli'), ['cursor-cli', 'cursor']);
  const result = spawnSync(
    process.execPath,
    ['cli.js', 'install', '--endpoint', options.endpoint, '--agents', 'codex'],
    { input: '\n', encoding: 'utf8' },
  );
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Token/);
});

test('安装器按平台传入本地包路径，卸载保留数据', () => {
  const file = join(tmpdir(), 'pilot test', 'archive');
  const unix = command(false, 'installer.sh', file, 'codex');
  assert.match(unix[unix.indexOf('--package-url') + 1], /^file:.*pilot%20test\/archive$/);
  const win = command(true, 'installer.ps1', file, 'codex');
  assert.equal(win[win.indexOf('-PackageUrl') + 1], file);
  for (const windows of [true, false]) assert.equal(command(windows, 'installer').at(-1), 'uninstall');
});

test('校验失败时不落盘或执行安装器', async (t) => {
  const { root } = sandbox(t);
  t.mock.method(globalThis, 'fetch', async () => new Response('invalid'));
  await assert.rejects(download(root, 'installer.sh'), /SHA-256/);
  assert.equal(existsSync(join(root, 'installer.sh')), false);
});

test('检查当前版本的运行心跳，忽略上次进程的状态', async (t) => {
  const { root } = sandbox(t);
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
  publish(started);
  await waitForPilot(root, started, 1);
});

test('额外的托管配置可能改变上报目标，安装前拒绝执行', async (t) => {
  const { root, path } = sandbox(t);
  mkdirSync(join(root, 'configs/inner'), { recursive: true });
  writeFileSync(join(root, 'configs/inner/data_config.json'), '{}');
  await assert.rejects(run(root, options), /冲突/);
  assert.equal(existsSync(path), false);
});
