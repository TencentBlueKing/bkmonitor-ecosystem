# 天气查询 Agent 示例集

`examples/` 目录包含 `8` 个最小可运行天气查询 Agent，内置 `get_weather(city)` Mock 工具与多轮会话示例。所有示例统一从仓库 `src/bkm_llm_sdk` 以可编辑模式安装，通过环境变量注入蓝鲸 `x-bk-token` 与 OTLP 上报地址。

| 示例目录 | 框架版本 | Python 版本 | 运行命令（在 `examples/` 下） | 完成轮数 | 工具 span 数 | 核对要点 |
| --- | --- | --- | --- | --- | --- | --- |
| [langchain](langchain) | `langchain>=0.3` / `loongsuite-langchain>=0.9` | `>=3.10` | `uv run --directory langchain --env-file ../.env.local main.py` | 3 轮 | 3 | 6 个模型 span，含输入/输出及缓存读取 token |
| [langgraph](langgraph) | `langgraph>=0.2` / `loongsuite-langgraph>=0.9` | `>=3.10` | `uv run --directory langgraph --env-file ../.env.local main.py` | 3 轮 | 3 | 6 个模型 span + 图节点 span，含缓存读取 token |
| [litellm](litellm) | `litellm>=1.60` / `loongsuite-litellm>=0.9` | `>=3.10` | `uv run --directory litellm --env-file ../.env.local main.py` | 3 轮 | 3（`@tool`） | 6 个模型 span + 3 个关联 `tool_call_id` 的工具 span |
| [google-adk](google-adk) | `google-adk>=1.0` | `>=3.10` | `uv run --directory google-adk --env-file ../.env.local main.py` | 3 轮 | 3 | 原生 ADK OTel，含会话 ID 与修正后的输出 token |
| [agentscope](agentscope) | `agentscope>=2,<3` | `>=3.11` | `uv run --directory agentscope --env-file ../.env.local main.py` | 3 轮 | 3 | 异步 ReAct 循环与 `Toolkit` 工具 span |
| [crewai](crewai) | `crewai>=0.100`（`is_litellm=True`） | `>=3.10` | `uv run --directory crewai --env-file ../.env.local main.py` | 3 轮 | 按框架回调 | 按轮创建 `LLM` 与 `Agent`，每轮用量独立不翻倍 |
| [qwen-agent](qwen-agent) | `qwen-agent>=0.0.18`（原生 `use_raw_api`） | `>=3.10` | `uv run --directory qwen-agent --env-file ../.env.local main.py` | 3 轮 | 3 | 严格 OpenAI 端点 `tool_call_id` 闭环通过（流式模式下框架自身不上报 token） |
| [decorators](decorators) | 纯 `requests` + 手动装饰器 | `>=3.10` | `uv run --directory decorators --env-file ../.env.local main.py` | 2 轮 | 2 | 4 个模型 span + 2 个工具 span，覆盖 `@agent` / `@llm` / `@tool` / `@task` / `annotate()` |

## 0x01 准备环境变量

从 **SDK 根目录**（`sdks/python/bkm-llm-sdk`）复制环境变量模板，填入蓝鲸监控 APM 地址、Token 与模型密钥：

```bash
cd examples
cp .env.example .env.local
```

> 默认提示词保持简短以节省模型调用成本；如需测试 Prompt Cache 缓存命中率，可在运行前设置 `EXERCISE_PROMPT_CACHE=1`。

模板包含以下常用变量：

| 环境变量 | 必填 | 说明 |
| --- | --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 是 | 蓝鲸 APM 上报地址（例如 `http://<bk-collector-host>:4318`） |
| `OTEL_EXPORTER_OTLP_HEADERS` | 是 | 上报认证头（`x-bk-token=<应用Token>`） |
| `OTEL_SERVICE_NAME` | 否 | 蓝鲸 APM 服务名（各示例默认为 `bkmonitor-llm-sdk-<框架>`） |
| `OPENAI_API_KEY` | 是 | 模型服务 API Key |
| [a] `OPENAI_BASE_URL`<br />[b] `LLM_MODEL` | 否 | 自定义 OpenAI 兼容网关地址与模型名 |

## 0x02 本地运行

使用 `uv` 在对应示例目录直接运行（命令自动加载 `examples/.env.local`）：

```bash
cd examples/langchain
uv run --env-file ../.env.local main.py
```

运行其它框架示例时将路径中的 `langchain` 替换为目标目录名即可。
