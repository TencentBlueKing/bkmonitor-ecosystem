// Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
// Copyright (C) 2017-2025 Tencent. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at http://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { init, instrumentPi, shutdown } from "@blueking/bkm-llm-sdk";

export default function (pi: ExtensionAPI) {
  const { BKM_ENDPOINT: endpoint, BKM_API_KEY: apiKey } = process.env;
  if (!endpoint || !apiKey) throw new Error("请配置 BKM_ENDPOINT 和 BKM_API_KEY");
  init({
    serviceName: "pi-coding-agent",
    endpoint,
    apiKey,
    instrumentations: { openai: false },
    traces: { exporter: { captureContent: process.env.BKM_CAPTURE_CONTENT !== "false" } },
  });
  const detach = instrumentPi(pi, "pi-coding-agent");
  pi.on("session_shutdown", async () => {
    detach();
    await shutdown();
  });
}
