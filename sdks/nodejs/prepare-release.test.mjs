import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { test } from 'node:test';

const pkg = basename(process.cwd());
const prefix = `sdks/nodejs/${pkg}/v`;

test('prepare the package from its release tag', (t) => {
  const root = mkdtempSync(join(tmpdir(), 'npm-release-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const cwd = join(root, pkg);
  mkdirSync(cwd);
  for (const file of ['package.json', 'package-lock.json']) {
    if (existsSync(file)) copyFileSync(file, join(cwd, file));
  }

  function prepare(tag, prerelease) {
    const event = join(root, 'event.json');
    writeFileSync(event, JSON.stringify({ release: { tag_name: tag, prerelease } }));
    return spawnSync(process.execPath, [join(import.meta.dirname, 'prepare-release.mjs')], {
      cwd, env: { ...process.env, GITHUB_EVENT_PATH: event }, encoding: 'utf8',
    });
  }

  const read = (file) => JSON.parse(readFileSync(join(cwd, file), 'utf8'));
  for (const version of [read('package.json').version, '1.2.3', '1.2.4-rc.1']) {
    const result = prepare(prefix + version, version.includes('-'));
    assert.equal(result.status, 0, result.stderr);
    assert.equal(read('package.json').version, version);
    if (existsSync('package-lock.json')) {
      const lock = read('package-lock.json');
      assert.equal(lock.version, version);
      assert.equal(lock.packages[''].version, version);
    }
  }

  assert.notEqual(prepare('sdks/nodejs/other/v1.2.3', false).status, 0);
  assert.notEqual(prepare(prefix + '01.2.3', false).status, 0);
  assert.notEqual(prepare(prefix + '1.2.3-rc.1', false).status, 0);
  assert.notEqual(prepare(prefix + '1.2.3', true).status, 0);
});
