// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import { generateText } from "ai";
import { openai } from "@ai-sdk/openai";
import { aiSdkTelemetry } from "@blueking/bkm-llm-sdk";
import { run } from "../run.mjs";
await run("ai-sdk", async (prompt) => {
  const result = await generateText({
    model: openai(process.env.LLM_MODEL || "gpt-4o-mini"),
    prompt,
    telemetry: { integrations: [aiSdkTelemetry("weather")] },
  });
  console.log(result.text);
});
