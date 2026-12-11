# Python（bkm-llm-sdk / LLM Agent）接入

本指南介绍如何通过 `bkm-llm-sdk` 将 Python LLM 与 Agent 应用的调用链、指标和日志上报到蓝鲸应用性能监控（APM）。

`bkm-llm-sdk` 基于阿里巴巴开源 <a href="https://github.com/alibaba/loongsuite-python" target="_blank">loongsuite-python</a>（Apache-2.0 协议）封装，支持主流 Agent 框架零代码自动插桩与装饰器手动埋点。

## 1. 前置准备

### 1.1 术语介绍

{{TERM_INTRO}}

### 1.2 接入样例获取

SDK 仓库内置 `8` 个可运行的多轮工具调用 Agent 示例（位于 `sdks/python/bkm-llm-sdk/examples`），克隆后进入示例目录即可体验：

```shell
git clone {{ECOSYSTEM_REPOSITORY_URL}}
cd {{ECOSYSTEM_REPOSITORY_NAME}}/sdks/python/bkm-llm-sdk/examples
```

- *[1] Git 与 `uv` 仅用于获取和运行示例，便于本地验证。*
- *[2] 业务服务接入不依赖示例目录，直接安装 `bkm-llm-sdk` 并在应用入口初始化即可。*

## 2. 快速接入

### 2.1 创建应用

{{APPLICATION_SET_UP}}

### 2.2 安装 SDK

按所用框架选择对应的 Python Package（要求 Python `3.10+`，其中 `agentscope` 需 `3.11+`）：

| 产品 | Python Package | 完整示例 |
| --- | --- | --- |
| LangChain | `bkm-llm-sdk[langchain]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/langchain" target="_blank">examples/langchain</a> |
| LangGraph | `bkm-llm-sdk[langgraph,langchain]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/langgraph" target="_blank">examples/langgraph</a> |
| LiteLLM | `bkm-llm-sdk[litellm]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/litellm" target="_blank">examples/litellm</a> |
| AgentScope | `bkm-llm-sdk[agentscope]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/agentscope" target="_blank">examples/agentscope</a> |
| DashScope | `bkm-llm-sdk[dashscope]` | — |
| CrewAI | `bkm-llm-sdk[crewai,litellm]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/crewai" target="_blank">examples/crewai</a> |
| Qwen-Agent | `bkm-llm-sdk[qwen-agent]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/qwen-agent" target="_blank">examples/qwen-agent</a> |
| Google ADK | `bkm-llm-sdk[google-adk]` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/google-adk" target="_blank">examples/google-adk</a> |
| 其他 Agent（手动插桩） | `bkm-llm-sdk` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/python/bkm-llm-sdk/examples/decorators" target="_blank">examples/decorators</a> |

通过 `uv` 安装（以 LangChain 为例，按需替换为上表对应包名）：

```shell
uv add "bkm-llm-sdk[langchain]"
```

或通过 `pip` 安装：

```shell
pip install "bkm-llm-sdk[langchain]"
```

### 2.3 初始化

在入口模块最顶部、导入任何框架包之前调用 `bkm_llm_sdk.init()`，以确保自动插桩正常挂载：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `service_name` | 否 | 服务名称，依次回退 `OTEL_SERVICE_NAME` 与默认值 `bkmonitor-llm-agent` |
| `endpoint` | 否 | 蓝鲸 APM HTTP OTLP 上报地址（来自 2.1 节接入指引），未通过 `OTEL_EXPORTER_OTLP_ENDPOINT` 注入时必填 |
| `api_key` | 否 | 蓝鲸 APM 应用 Token，SDK 会自动作为 `x-bk-token` Header 发送，未通过 `OTEL_EXPORTER_OTLP_HEADERS` 注入时必填 |

```python
import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name="{{service_name}}",
    endpoint="{{access_config.otlp.http_endpoint}}",
    api_key="{{access_config.token}}",
)

# 之后再导入框架，例如：
from langchain_openai import ChatOpenAI
```

如果已通过标准环境变量 `OTEL_SERVICE_NAME`、`OTEL_EXPORTER_OTLP_ENDPOINT` 和 `OTEL_EXPORTER_OTLP_HEADERS` 注入配置，代码中直接调用 `bkm_llm_sdk.init()` 即可。更多可选参数见 <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md" target="_blank">扩展配置</a>。

### 2.4 传入会话与用户

在请求入口包裹 `trace_context()`，可将多轮对话按会话聚合，并向下游 Span 透传用户 ID 与自定义业务标签：

```python
import bkm_llm_sdk

with bkm_llm_sdk.trace_context(
    session_id="sess-1001",
    user_id="alice",
    attributes={"tenant.id": "bk-cloud"},
):
    result = agent_app.invoke({"messages": [("user", "查一下深圳天气")]})
```

异步、流式及各框架透传注意事项见 <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传" target="_blank">会话与用户透传</a>。

## 3. 使用场景

### 3.1 主流框架自动插桩

安装对应 extras 并在导入框架前初始化后，SDK 会自动发现已安装的插桩插件，采集 Agent 调用、模型请求与响应、Token 用量（含缓存读写与推理 Token）以及工具执行链路。

- LangChain 与 LangGraph 会自动捕获链、图节点、模型调用和工具执行。多轮对话通过 `trace_context()` 聚合。
- Google ADK 优先复用 ADK 原生 OpenTelemetry 埋点，由 SDK 统一对齐内容采集策略和 Token 口径。
- 其余支持框架（见 2.2 节）无需改动业务调用代码即可自动采集。

### 3.2 手动插桩（装饰器）

未覆盖的框架、自研编排逻辑或原生 HTTP 调用，可在初始化后直接使用装饰器埋点。

#### 3.2.1 `@agent`：Agent 入口

用于 Agent 入口函数，记录会话输入输出并自动向下传递 `session_id` 与 `user_id`：

```python
from bkm_llm_sdk import agent


@agent(name="weather_assistant", session_id="sess-1", user_id="alice")
def run_agent(query: str) -> str:
    return call_model([{"role": "user", "content": query}])
```

#### 3.2.2 `@llm`：大模型调用

支持 OpenAI 兼容响应对象、字典和流式生成器（如 OpenAI、DeepSeek、通义千问、vLLM 等接口）。非标准 HTTP 响应可通过 `annotate()` 补充字段。

非流式调用自动提取消息、工具调用、响应模型和 `usage` 中的输入、输出及缓存命中 Token。流式调用（`yield` 生成器）除在末帧提取 `usage` 外，还会自动计算首包耗时（TTFT，从请求发出到首个有效输出帧到达）。

```python
import requests
from bkm_llm_sdk import llm


# 非流式调用
@llm(model="gpt-4o-mini", provider="openai")
def call_model(messages: list[dict]) -> dict:
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": "Bearer <模型APIKey>"},
        json={"model": "gpt-4o-mini", "messages": messages},
        timeout=30,
    )
    return resp.json()


# 流式调用（自动统计 TTFT 并在末帧提取 usage）
@llm(model="gpt-4o-mini", provider="openai")
def stream_model(client, messages: list[dict]):
    for chunk in client.chat.completions.create(
        model="gpt-4o-mini",
        messages=messages,
        stream=True,
        stream_options={"include_usage": True},
    ):
        yield chunk
```

#### 3.2.3 `@tool`：工具调用

用于供模型调用的工具函数，自动记录工具入参、返回值及 `tool_call_id` 关联：

```python
from bkm_llm_sdk import tool


@tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict:
    return {"city": city, "temp": "26°C"}
```

#### 3.2.4 `annotate()`：自定义补充或覆盖

当入参或出参为非标准格式，或需要补充自定义标签与会话、用户标识时，在函数内调用 `annotate()`：

```python
from bkm_llm_sdk import agent, annotate


@agent(name="custom_agent")
def handle_request(raw: str) -> str:
    annotate(
        input_data=raw,
        output_data=raw.upper(),
        tags={"scene": "qa"},
    )
    return raw.upper()
```

`@embedding`、`@chain`、`@task` 用法及完整参数见 <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x03-装饰器参数说明" target="_blank">装饰器参数说明</a>。

### 3.3 脱敏与共存配置

| 场景 | 配置方式 | 行为说明 |
| --- | --- | --- |
| 隐私脱敏（不采集正文） | `bkm_llm_sdk.init(..., traces={"exporter": {"capture_content": False}})` | 仅上报链路拓扑、耗时、模型名与 Token 用量，不采集消息正文及工具入参出参 |
| 禁用指定框架插件 | `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=<name>`（支持逗号分隔） | 跳过对应框架的自动插桩 |
| 宿主已初始化 OTel | 保持业务既有 `TracerProvider`，直接调用 `bkm_llm_sdk.init()` | SDK 自动挂载处理器，不覆盖或关闭宿主 Provider |

## 4. 快速体验

### 4.1 运行样例

#### 4.1.1 运行

在 `sdks/python/bkm-llm-sdk/examples` 目录（如已完成 1.2 节则已在当前目录）复制环境变量模板，填入蓝鲸 APM 地址、应用 Token 与模型 API Key：

```shell
cp .env.example .env.local
# 编辑 .env.local 填入真实 OTLP 与模型凭据
```

使用 `uv` 运行任意框架示例（以下以 `langchain` 为例，可替换为 `langgraph`、`google-adk`、`litellm`、`agentscope`、`crewai`、`qwen-agent` 或 `decorators`）：

```shell
uv run --directory langchain --env-file ../.env.local main.py
```

#### 4.1.2 运行参数说明

| 环境变量 | 必填 | 推荐值 / 说明 |
| --- | --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 是 | `"{{access_config.otlp.http_endpoint}}"`，蓝鲸 APM HTTP OTLP 上报地址 |
| `OTEL_EXPORTER_OTLP_HEADERS` | 是 | `"x-bk-token={{access_config.token}}"`，蓝鲸 APM 应用 Token 认证头 |
| `OTEL_SERVICE_NAME` | 否 | 蓝鲸 APM 服务名（各示例默认为 `bkmonitor-llm-sdk-<框架>`） |
| `OPENAI_API_KEY` | 是 | 大模型服务 API Key |
| `OPENAI_BASE_URL` | 否 | 自定义 OpenAI 兼容网关地址 |
| `LLM_MODEL` | 否 | 模型名称（如 `gpt-4o-mini`） |
| `EXERCISE_PROMPT_CACHE` | 否 | 设为 `1` 可构造长前缀验证 Prompt Cache 命中率，适用于框架示例（`decorators` 除外） |

各示例的预期轮数与核对要点见 <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/sdks/python/bkm-llm-sdk/examples/README.md" target="_blank">examples/README.md</a>。

### 4.2 查看数据

#### 4.2.1 Traces 检索

{{VIEW_TRACES_DATA}}

上报成功后，可在蓝鲸监控 APM 应用的 **LLM 观测** 与 **调用链（Traces）** 页面中，按服务名查看完整的 Agent 执行线、模型调用、工具执行、输入输出摘要以及 Token 和缓存命中统计。

#### 4.2.2 指标检索

{{VIEW_CUSTOM_METRICS_DATA}}

#### 4.2.3 日志检索

{{VIEW_LOG_DATA}}

## 5. 了解更多

* <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md" target="_blank">bkm-llm-sdk 扩展配置</a>：`init()` 分组参数、异步与流式会话透传、全部装饰器说明及运行注意事项。
* <a href="{{ECOSYSTEM_REPOSITORY_URL}}/blob/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>：蓝鲸 APM OpenTelemetry GenAI 协议字段参考。

{{LEARN_MORE}}
