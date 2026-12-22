# LangGraph 示例

用 `StateGraph` 编排天气查询。在图入口注册 `langChainCallbacks("weather")`，在 `ask` 节点将运行配置传给模型。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY` 和 `OPENAI_API_KEY`。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-langgraph`，确认图执行与模型调用位于同一条链路。
