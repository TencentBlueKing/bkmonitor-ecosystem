# CrewAI 示例

使用 CrewAI 任务编排实现多轮天气查询 Agent，模型侧需开启 `is_litellm=True` 以采集模型与工具子步骤。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
