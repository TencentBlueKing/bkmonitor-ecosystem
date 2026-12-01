# 其他 Agent（手动插桩）示例

使用原生 `requests` HTTP 客户端配合 `@agent`、`@llm`、`@tool`、`@task` 与 `annotate()` 实现多轮天气查询 Agent。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
