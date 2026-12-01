# 天气查询 Agent 示例集

`examples/` 目录包含 `8` 个最小可运行天气查询 Agent，内置 `get_weather(city)` Mock 工具与多轮会话示例。所有示例统一从仓库 `src/bkm_llm_sdk` 以可编辑模式安装，通过环境变量注入蓝鲸 `x-bk-token` 与 OTLP 上报地址。

| 示例目录 | 验证状态 | 接入要点 |
| --- | --- | --- |
| [langchain](langchain) | 端到端实测通过 | 搭配 `langchain-openai`，通过 `trace_context()` 关联会话 |
| [langgraph](langgraph) | 端到端实测通过 | 需同时启用 `[langgraph,langchain]` extra |
| [litellm](litellm) | 端到端实测通过 | `init()` 后再导入 `litellm` |
| [google-adk](google-adk) | 端到端实测通过 | 自动识别原生 `google.adk.telemetry` OTel |
| [agentscope](agentscope) | 端到端实测通过 | 异步 ReAct 循环与 `Toolkit` 工具调用 |
| [crewai](crewai) | 端到端实测通过 | 任务编排接入，开启 `is_litellm=True` |
| [qwen-agent](qwen-agent) | 需搭配百炼端点 | 标准 OpenAI 接口严格校验 `tool_call_id` 时存在框架限制 |
| [decorators](decorators) | 端到端实测通过 | 纯 `requests` + `@agent` / `@llm` / `@tool` / `@task` / `annotate()` 手动插桩 |

## 0x01 准备环境变量

从仓库提供的模板文件复制一份本地配置，填入蓝鲸监控 APM 地址、Token 与模型密钥：

```bash
cp examples/.env.example examples/.env.local
```

模板包含以下常用变量：

| 环境变量 | 必填 | 说明 |
| --- | --- | --- |
| [a] `BKMONITOR_LLM_API_ENDPOINT`<br />[b] `OTEL_EXPORTER_OTLP_ENDPOINT` | 是 | 蓝鲸 APM 上报地址（例如 `http://<bk-collector-host>:4318`） |
| [a] `BKMONITOR_LLM_API_KEY`<br />[b] `OTEL_EXPORTER_OTLP_HEADERS` | 是 | 应用 Token（或完整头 `x-bk-token=<应用Token>`） |
| [a] `BKMONITOR_LLM_APP_NAME`<br />[b] `OTEL_SERVICE_NAME` | 否 | 蓝鲸 APM 服务名（各示例默认为 `bkmonitor-llm-sdk-<框架>`） |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | 否 | 上报协议，默认 `http/protobuf`（端口 `:4317` 自动走 `grpc`） |
| `OPENAI_API_KEY` | 是 | 模型服务 API Key |
| [a] `OPENAI_BASE_URL`<br />[b] `LLM_MODEL` | 否 | 自定义 OpenAI 兼容网关地址与模型名 |

## 0x02 本地运行

使用 `uv` 在对应示例目录直接运行（命令自动加载 `examples/.env.local`）：

```bash
cd examples/langchain
uv run --env-file ../.env.local main.py
```

运行其它框架示例时将路径中的 `langchain` 替换为目标目录名即可。
