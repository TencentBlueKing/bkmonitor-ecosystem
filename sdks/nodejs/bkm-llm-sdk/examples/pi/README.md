# Pi Agent Core 示例

通过 `instrumentPi(agent, "weather")` 订阅 Agent 事件，向 OpenAI 发起一轮天气查询。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `OPENAI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-pi`，确认 Agent 下的模型调用与用量。
