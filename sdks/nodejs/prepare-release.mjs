import assert from 'node:assert/strict';
import { execSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { basename } from 'node:path';

const readJson = (path) => JSON.parse(readFileSync(path, 'utf8'));
const pkg = basename(process.cwd());
const { name, version } = readJson('package.json');
assert.equal(name, `@blueking/${pkg}`);
if (pkg === 'bkm-llm-sdk') {
  const lock = readJson('package-lock.json');
  for (const entry of [lock, lock.packages['']]) {
    assert.equal(entry.name, name);
    assert.equal(entry.version, version);
  }
}

const { tag_name: tag, prerelease } = readJson(process.env.GITHUB_EVENT_PATH).release;
const prefix = `sdks/nodejs/${pkg}/v`;
assert.ok(tag.startsWith(prefix), `Expected a tag starting with ${prefix}`);
const target = tag.slice(prefix.length);
assert.match(target, /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-(alpha|beta|rc)\.(0|[1-9]\d*))?$/);
assert.equal(prerelease, target.includes('-'), 'Release type does not match tag');

execSync(`npm version ${target} --no-git-tag-version --allow-same-version --ignore-scripts`, { stdio: 'inherit' });
