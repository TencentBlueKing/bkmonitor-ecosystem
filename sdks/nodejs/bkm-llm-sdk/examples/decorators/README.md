# 其他 Agent（手动插桩）示例

通过 `agent()`、`llm()`、`tool()` 和 `annotate()` 记录一次天气查询。模拟模型返回工具请求，调用本地 `weather` 工具并添加 `scene=weather` 标签。

## 启动

1. 按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，在 `examples/.env.local` 中配置 `BKM_ENDPOINT`、`BKM_API_KEY`，无需模型密钥。
2. 在当前目录运行 [main.mjs](main.mjs)。

```bash
node --env-file=../.env.local main.mjs
```

在蓝鲸 APM 中查看服务 `weather-manual`，确认 1 次模型调用与 1 次工具执行通过 `call-1` 关联。
