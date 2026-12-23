# Vercel AI SDK 示例

在 `generateText()` 的 `telemetry.integrations` 中注册 `aiSdkTelemetry("weather")`，采集文本生成过程。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `OPENAI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-ai-sdk`，确认文本生成步骤与模型调用。
