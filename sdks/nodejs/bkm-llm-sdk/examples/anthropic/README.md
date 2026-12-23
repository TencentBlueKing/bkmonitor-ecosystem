# Anthropic 示例

通过 `instrumentAnthropic(client)` 接入 Messages API。示例复用客户端原生 OpenTelemetry 追踪，并关闭客户端的上下文传播。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `ANTHROPIC_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-anthropic`，确认每次模型请求只生成一个模型 Span。
