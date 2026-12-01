# LiteLLM 示例

使用 LiteLLM 统一网关调用模型与工具，展示 `init()` 后再导入 `litellm` 的接入方式。

## 启动

1. 如尚未准备环境变量，先在 `examples/` 目录复制模板并填入配置：

```bash
cp ../.env.example ../.env.local
```

2. 运行示例：

```bash
uv run --env-file ../.env.local main.py
```
