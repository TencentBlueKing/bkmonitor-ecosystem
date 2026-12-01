# Qwen-Agent 示例

使用 Qwen-Agent 实现天气查询 Agent（建议搭配阿里云百炼或 DashScope 端点以完整采集 Token 与工具调用）。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
