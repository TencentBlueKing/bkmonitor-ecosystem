// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { agent, annotate, llm, tool } from "@blueking/bkm-llm-sdk";
import { run } from "../run.mjs";

// 固定模型响应，便于在没有模型凭据时核对工具调用关联。
const ask = llm({ model: "demo", provider: "openai" })(() => ({
  choices: [
    {
      message: {
        role: "assistant",
        tool_calls: [{ id: "call-1", function: { name: "weather", arguments: '{"city":"深圳"}' } }],
      },
      finish_reason: "tool_calls",
    },
  ],
  usage: { prompt_tokens: 10, completion_tokens: 6 },
}));
const weather = tool(function weather({ city }) {
  return { city, temperature: "26°C" };
});
const assistant = agent({ name: "weather_assistant" })((question) => {
  const response = ask({ messages: [{ role: "user", content: question }] });
  const [call] = response.choices[0].message.tool_calls;
  const result = weather({ ...JSON.parse(call.function.arguments), toolCallId: call.id });
  annotate({ tags: { scene: "weather" }, outputData: result });
  return result;
});
await run("manual", (question) => console.log(assistant(question)));
