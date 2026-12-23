# LangChain 示例

用 `agent()` 包装天气查询入口，在 `ChatOpenAI.invoke()` 中注册 `langChainCallbacks()`。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `OPENAI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-langchain`，确认模型调用归属于 weather Agent。
