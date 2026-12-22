# Google Gen AI 示例

用 `instrumentGemini(client)` 包装 Google Gen AI 客户端，通过 `generateContent()` 查询天气。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `GEMINI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-gemini`，确认 Gemini 模型名与 Token 用量。
