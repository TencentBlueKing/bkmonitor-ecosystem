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
import normalizer from './normalizer.mjs';
import {
  agentIds,
  command,
  configure,
  download,
  endpointUrl,
  selection,
  run,
  waitForPilot,
} from './pilot.js';

const options = {
  endpoint: 'https://collector.example.com/v1/traces',
  supported: ['antigravity', 'codex', 'copilot', 'cursor', 'cursor-cli', 'dsh', 'hermes-agent', 'trae-agent'],
  agents: ['codex'],
  token: 'test-only',
};

function sandbox(t) {
  const root = mkdtempSync(join(tmpdir(), 'pilot test-'));
  t.after(() => rmSync(root, { force: true, recursive: true }));
  return { root, path: join(root, 'config.json') };
}

test('首次启动前写入蓝鲸导出策略，未选中的 Agent 默认关闭', async (t) => {
  const { root, path } = sandbox(t);
  const agents = selection(
    ['codex', 'cursor', 'dsh', 'hermes-agent', 'antigravity', 'cursor'],
    options.supported,
  );
  await configure(root, { ...options, agents }, () => {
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
  const { root, path } = sandbox(t);
  const agents = { dsh: { enabled: true, captureMessageContent: false } };
  writeFileSync(
    path,
    JSON.stringify({ bkmLlmPilot: true, userId: 'demo', agents, otlpTrace: { headers: { old: 'value' } } }),
  );
  await configure(root, options, () => {});
  const config = JSON.parse(readFileSync(path));
  assert.equal(config.userId, 'demo');
  assert.deepEqual(config.agents.dsh, { enabled: false, captureMessageContent: false });
  assert.deepEqual(config.otlpTrace.headers, { 'x-bk-token': options.token });
  await configure(root, undefined, () => assert.equal(existsSync(path), true));
});

test('安装器失败时恢复原文件，首次安装失败不遗留 Token', async (t) => {
  const { root, path } = sandbox(t);
  const fail = () => {
    throw new Error('failed');
  };
  await assert.rejects(configure(root, options, fail), /failed/);
  assert.equal(existsSync(path), false);
  const old = '{"bkmLlmPilot":true}\n';
  writeFileSync(path, old);
  await assert.rejects(configure(root, options, fail), /failed/);
  assert.equal(readFileSync(path, 'utf8'), old);
});

test('首次部署后启动失败仍可重试和卸载，不保留 Token', async (t) => {
  const { root, path } = sandbox(t);
  const current = join(root, 'current');
  const start = () => {
    writeFileSync(current, 'managed');
    return waitForPilot(root, Date.now(), 1);
  };
  await assert.rejects(configure(root, options, start), /心跳/);
  assert.deepEqual(JSON.parse(readFileSync(path)), { bkmLlmPilot: true, enabled: false });
  await assert.rejects(run('status', undefined, root), /未启用/);
  const uninstall = t.mock.fn();
  await configure(root, undefined, uninstall);
  assert.equal(uninstall.mock.callCount(), 1);
  await configure(root, options, () => {});
  const config = JSON.parse(readFileSync(path));
  assert.equal(config.enabled, true);
  assert.equal(config.otlpTrace.headers['x-bk-token'], options.token);
});

test('拒绝覆盖或卸载独立安装及损坏的配置', async (t) => {
  const { root, path } = sandbox(t);
  writeFileSync(join(root, 'current'), 'independent');
  await assert.rejects(configure(root, options, assert.fail), /仅管理/);
  rmSync(join(root, 'current'));
  for (const content of ['{}', 'null', '{"token":"secret"']) {
    writeFileSync(path, content);
    for (const action of [options, undefined]) {
      await assert.rejects(configure(root, action, assert.fail), /配置/);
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

test('安装器按平台传入本地包路径，卸载保留数据', () => {
  const file = join(tmpdir(), 'pilot test', 'archive');
  const unix = command(false, 'installer.sh', file, ['codex']);
  assert.match(unix[unix.indexOf('--package-url') + 1], /^file:.*pilot%20test\/archive$/);
  const win = command(true, 'installer.ps1', file, ['codex']);
  assert.equal(win[win.indexOf('-PackageUrl') + 1], file);
  for (const windows of [true, false]) assert.equal(command(windows, 'installer').at(-1), 'uninstall');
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
  await assert.rejects(run('install', options, root), /冲突/);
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
  const { root, path } = sandbox(t);
  const supported = packageAgents(root);
  for (const agents of ['all', ['codex'], ['codebuddy-ide-intl', 'wukong']]) {
    await configure(root, { ...options, supported, agents: selection(agents, supported) }, () => {});
    const config = JSON.parse(readFileSync(path));
    const enabled = supported.filter((id) => config.agents[id]?.enabled !== false);
    assert.deepEqual(enabled, agents === 'all' ? supported : agents);
  }
});

test('显式选择 all 时移除范围限制，保留单个客户端的采集策略', async (t) => {
  const { root, path } = sandbox(t);
  const agents = { dsh: { enabled: false, captureMessageContent: false } };
  writeFileSync(path, JSON.stringify({ bkmLlmPilot: true, agents }));
  await configure(root, { ...options, agents: selection('all', options.supported) }, () => {
    const config = JSON.parse(readFileSync(path));
    assert.deepEqual(config.agents.dsh, { captureMessageContent: false });
    writeFileSync(path, JSON.stringify({ ...config, dataDir: root }));
  });
  assert.equal(JSON.parse(readFileSync(path)).dataDir, undefined);
  assert.equal(command(true, 'setup', 'package.zip', 'all').at(-1), '-AllAgents');
  assert.equal(command(false, 'setup', 'package.tar.gz', 'all').at(-1), '--all-agents');
  await configure(root, options, () => {});
  assert.equal(JSON.parse(readFileSync(path)).agents.dsh.enabled, false);
});

test('配置文件和命令行参数互斥，错误信息不泄漏 Token', (t) => {
  const { path } = sandbox(t);
  for (const [body, args] of [
    ['{"token":"test-only"', []],
    [JSON.stringify(options), ['--agents', 'all']],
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
    'gen_ai.tool.type': 'function',
  });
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
