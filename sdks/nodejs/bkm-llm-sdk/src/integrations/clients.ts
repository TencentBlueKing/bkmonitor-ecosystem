// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { wrap, type Adapter } from "../wrappers";
import { anthropic, gemini } from "./providers";
type Resource = { create: (...args: any[]) => any };
type Client = { chat: { completions: Resource }; embeddings: Resource };

const patched = new WeakSet<Resource["create"]>();
function instrument(provider: string, methods: [object, string, "chat" | "embeddings"][], adapter?: Adapter) {
  const restore: Array<() => void> = [];
  function patch(target: object, key: string, operation: "chat" | "embeddings") {
    const original = Reflect.get(target, key);
    if (typeof original !== "function") throw new TypeError("Missing client method " + key);
    if (patched.has(original)) return;
    const descriptor = Object.getOwnPropertyDescriptor(target, key);
    const wrapped = wrap(operation, original, { provider }, true, adapter);
    patched.add(wrapped);
    Object.defineProperty(target, key, {
      configurable: true,
      writable: true,
      enumerable: descriptor?.enumerable ?? false,
      value: wrapped,
    });
    restore.push(() => {
      if (Reflect.get(target, key) !== wrapped) return;
      if (descriptor) Object.defineProperty(target, key, descriptor);
      else Reflect.deleteProperty(target, key);
    });
  }
  const undo = () => {
    for (const reset of restore.splice(0).reverse()) reset();
  };
  try {
    for (const method of methods) patch(...method);
    return undo;
  } catch (error) {
    undo();
    throw error;
  }
}

// For ESM or a separate copy of openai, instrument just this client instance.
export function instrumentOpenAI(client: Client) {
  const completions = client.chat.completions;
  const methods: [object, string, "chat" | "embeddings"][] = [
    [completions, "create", "chat"],
    [client.embeddings, "create", "embeddings"],
  ];
  // parse returns its own APIPromise, bypassing the nested create promise.
  if (typeof Reflect.get(completions, "parse") === "function") methods.push([completions, "parse", "chat"]);
  return instrument("openai", methods);
}

export function instrumentAnthropic(client: {
  messages: Resource;
  openTelemetry?: { traces?: { enabled?: boolean } };
}) {
  // Current Anthropic clients create native GenAI spans by default.
  if (client.openTelemetry?.traces?.enabled) return () => {};
  return instrument("anthropic", [[client.messages, "create", "chat"]], anthropic);
}
export function instrumentGemini(client: {
  models: { generateContent: Function; generateContentStream: Function };
}) {
  return instrument(
    "gcp.gemini",
    [
      [client.models, "generateContent", "chat"],
      [client.models, "generateContentStream", "chat"],
    ],
    gemini,
  );
}

/** @internal */
export function installOpenAI(cleanup: Array<() => void>) {
  if (process.env.OTEL_NODE_DISABLED_INSTRUMENTATIONS?.split(",").some((name) => name.trim() === "openai"))
    return false;
  try {
    const { OpenAI } = require("openai");
    cleanup.push(
      instrumentOpenAI({
        chat: { completions: OpenAI.Chat.Completions.prototype },
        embeddings: OpenAI.Embeddings.prototype,
      }),
    );
    return true;
  } catch {
    return false;
  }
}
