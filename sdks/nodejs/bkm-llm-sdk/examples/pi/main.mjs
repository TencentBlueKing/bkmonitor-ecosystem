// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { Agent } from "@earendil-works/pi-agent-core";
import { createModels } from "@earendil-works/pi-ai";
import { openaiProvider } from "@earendil-works/pi-ai/providers/openai";
import { instrumentPi } from "@blueking/bkm-llm-sdk";
import { run } from "../run.mjs";

await run("pi", async (question) => {
  const models = createModels();
  models.setProvider(openaiProvider());
  const model = models.getModel("openai", process.env.LLM_MODEL || "gpt-4o-mini");
  if (!model) throw new Error("请检查 LLM_MODEL");
  const agent = new Agent({ initialState: { model }, streamFn: models.streamSimple.bind(models) });
  const detach = instrumentPi(agent, "weather");
  try {
    await agent.prompt(question);
    const reply = agent.state.messages.at(-1);
    if (reply.stopReason === "error") throw new Error("Pi 模型请求失败");
    console.log(
      reply.content
        .filter((part) => part.type === "text")
        .map((part) => part.text)
        .join(""),
    );
  } finally {
    detach();
  }
});
