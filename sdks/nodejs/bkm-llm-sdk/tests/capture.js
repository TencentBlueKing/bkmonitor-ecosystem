// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

const { ProtobufTraceSerializer } = require("@opentelemetry/otlp-transformer");
const sdk = require("..");

function capture(t, options = {}) {
  const spans = [],
    requests = [];
  const serialize = ProtobufTraceSerializer.serializeRequest;
  t.mock.method(ProtobufTraceSerializer, "serializeRequest", (batch) => {
    spans.push(...batch);
    return serialize(batch);
  });
  const { Writable, Readable } = require("node:stream");
  const { syncBuiltinESMExports } = require("node:module");
  for (const transport of [require("node:http"), require("node:https")]) {
    t.mock.method(transport, "request", (url, { headers }, reply) => {
      const chunks = [];
      const req = new Writable({
        write(chunk, encoding, done) {
          chunks.push(chunk);
          done();
        },
        final(done) {
          requests.push({ url, headers: new Headers(headers), body: Buffer.concat(chunks) });
          reply(Object.assign(Readable.from([]), { statusCode: 200, headers: {} }));
          done();
        },
      });
      req.setHeader = (key, value) => {
        headers[key] = value;
      };
      req.setTimeout = () => req;
      return req;
    });
  }
  syncBuiltinESMExports();
  const active = sdk.init(options);
  t.after(async () => {
    await sdk.shutdown();
    t.mock.restoreAll();
    syncBuiltinESMExports();
  });
  return { spans, requests, active };
}

module.exports = capture;
