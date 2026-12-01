# LangGraph 示例

使用 LangGraph 编排多轮天气查询 Agent（需同时启用 `[langgraph,langchain]` extra）。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
