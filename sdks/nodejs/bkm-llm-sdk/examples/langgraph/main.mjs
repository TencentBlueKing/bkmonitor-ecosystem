// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { ChatOpenAI } from "@langchain/openai";
import { StateGraph, MessagesAnnotation, START, END } from "@langchain/langgraph";
import { langChainCallbacks } from "@blueking/bkm-llm-sdk";
import { run } from "../run.mjs";
await run("langgraph", async (question) => {
  const model = new ChatOpenAI({ model: process.env.LLM_MODEL || "gpt-4o-mini" });
  const graph = new StateGraph(MessagesAnnotation)
    .addNode("ask", async (state, config) => ({ messages: [await model.invoke(state.messages, config)] }))
    .addEdge(START, "ask")
    .addEdge("ask", END)
    .compile();
  const result = await graph.invoke(
    { messages: [{ role: "user", content: question }] },
    { callbacks: [langChainCallbacks("weather")] },
  );
  console.log(result.messages.at(-1).content);
});
