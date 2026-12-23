# OpenAI 示例

在 ES 模块中用 `instrumentOpenAI(client)` 包装客户端，开启 `stream_options.include_usage` 并逐帧读取回复。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `OPENAI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-openai`，确认流式调用的首包耗时与 Token 用量。
