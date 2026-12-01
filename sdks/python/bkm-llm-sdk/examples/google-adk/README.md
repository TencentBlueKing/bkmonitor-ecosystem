# Google ADK 示例

使用 Google ADK 实现多轮天气查询 Agent，SDK 会自动识别原生 OpenTelemetry 埋点并通过 `trace_context()` 透传 `user_id`。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
