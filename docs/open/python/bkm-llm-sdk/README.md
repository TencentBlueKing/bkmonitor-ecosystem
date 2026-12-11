# Python（bkm-llm-sdk / LLM Agent）接入

本指南介绍如何通过 `bkm-llm-sdk` 将 Python LLM 与 Agent 应用的调用链、指标和日志上报到蓝鲸应用性能监控（APM）。

`bkm-llm-sdk` 基于阿里巴巴开源 <a href="https://github.com/alibaba/loongsuite-python" target="_blank">loongsuite-python</a>（Apache-2.0 协议）封装，支持主流 Agent 框架零代码自动插桩与装饰器手动埋点。

## 1. 前置准备

### 1.1 术语介绍

* Traces：<a href="https://opentelemetry.io/docs/concepts/signals/traces/" target="_blank">调用链</a>，表示请求在应用程序的执行路径。
* Metrics：<a href="https://opentelemetry.io/docs/concepts/signals/metrics/" target="_blank">指标</a>，表示对运行服务的测量。
* Logs: <a href="https://opentelemetry.io/docs/concepts/signals/logs/" target="_blank">日志</a>，表示对事件的记录。
* Profiling: <a href="https://grafana.com/docs/pyroscope/latest/introduction/profiling/" target="_blank">性能分析</a>，表示对应用程序运行时资源的持续测量。
* Telemetry Data：观测数据，指代 Traces、Metrics、Logs、Profiling 等。
* APM：蓝鲸观测平台应用性能监控，提供四类观测数据开箱即用的观测能力。
* <a href="https://github.com/TencentBlueKing/bkmonitor-datalink/tree/main/pkg/collector" target="_blank">bk-collector</a>：腾讯蓝鲸的 APM 服务端组件，负责接收 Prometheus、OpenTelemetry、Jaeger、Skywalking 等主流开源组件的观测数据，并对数据进行清洗转发到观测平台链路。

### 1.2 接入样例获取

SDK 仓库内置 `8` 个可运行的多轮工具调用 Agent 示例（位于 `sdks/python/bkm-llm-sdk/examples`），克隆后进入示例目录即可体验：

```shell
git clone https://github.com/TencentBlueKing/bkmonitor-ecosystem
cd bkmonitor-ecosystem/sdks/python/bkm-llm-sdk/examples
```

- *[1] Git 与 `uv` 仅用于获取和运行示例，便于本地验证。*
- *[2] 业务服务接入不依赖示例目录，直接安装 `bkm-llm-sdk` 并在应用入口初始化即可。*

## 2. 快速接入

### 2.1 创建应用

参考 <a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/scene-apm/apm_monitor_overview.md" target="_blank">APM 接入流程</a> 创建一个应用，接入指引会基于应用生成相应的上报配置，如下：

![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/1-application-setup.png)

关注接入指引提供的两个配置项：

- `TOKEN`：上报唯一凭证。

- `OTLP_ENDPOINT`：数据上报地址。

有任何问题可企微联系 `BK助手` 协助处理。

### 2.2 安装 SDK

按所用框架选择对应的 Python Package（要求 Python `3.10+`，其中 `agentscope` 需 `3.11+`）：

| 产品 | Python Package | 完整示例 |
| --- | --- | --- |
| LangChain | `bkm-llm-sdk[langchain]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/langchain" target="_blank">examples/langchain</a> |
| LangGraph | `bkm-llm-sdk[langgraph,langchain]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/langgraph" target="_blank">examples/langgraph</a> |
| LiteLLM | `bkm-llm-sdk[litellm]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/litellm" target="_blank">examples/litellm</a> |
| AgentScope | `bkm-llm-sdk[agentscope]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/agentscope" target="_blank">examples/agentscope</a> |
| DashScope | `bkm-llm-sdk[dashscope]` | — |
| CrewAI | `bkm-llm-sdk[crewai,litellm]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/crewai" target="_blank">examples/crewai</a> |
| Qwen-Agent | `bkm-llm-sdk[qwen-agent]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/qwen-agent" target="_blank">examples/qwen-agent</a> |
| Google ADK | `bkm-llm-sdk[google-adk]` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/google-adk" target="_blank">examples/google-adk</a> |
| 其他 Agent（手动插桩） | `bkm-llm-sdk` | <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/decorators" target="_blank">examples/decorators</a> |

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
    service_name="helloworld",
    endpoint="http://127.0.0.1:4318",
    api_key="xxx",
)

# 之后再导入框架，例如：
from langchain_openai import ChatOpenAI
```

如果已通过标准环境变量 `OTEL_SERVICE_NAME`、`OTEL_EXPORTER_OTLP_ENDPOINT` 和 `OTEL_EXPORTER_OTLP_HEADERS` 注入配置，代码中直接调用 `bkm_llm_sdk.init()` 即可。更多可选参数见 <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md" target="_blank">扩展配置</a>。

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

异步、流式及各框架透传注意事项见 <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传" target="_blank">会话与用户透传</a>。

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

`@embedding`、`@chain`、`@task` 用法及完整参数见 <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x03-装饰器参数说明" target="_blank">装饰器参数说明</a>。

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
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 是 | `"http://127.0.0.1:4318"`，蓝鲸 APM HTTP OTLP 上报地址 |
| `OTEL_EXPORTER_OTLP_HEADERS` | 是 | `"x-bk-token=xxx"`，蓝鲸 APM 应用 Token 认证头 |
| `OTEL_SERVICE_NAME` | 否 | 蓝鲸 APM 服务名（各示例默认为 `bkmonitor-llm-sdk-<框架>`） |
| `OPENAI_API_KEY` | 是 | 大模型服务 API Key |
| `OPENAI_BASE_URL` | 否 | 自定义 OpenAI 兼容网关地址 |
| `LLM_MODEL` | 否 | 模型名称（如 `gpt-4o-mini`） |
| `EXERCISE_PROMPT_CACHE` | 否 | 设为 `1` 可构造长前缀验证 Prompt Cache 命中率，适用于框架示例（`decorators` 除外） |

各示例的预期轮数与核对要点见 <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/examples/README.md" target="_blank">examples/README.md</a>。

### 4.2 查看数据

#### 4.2.1 Traces 检索

Tracing 检索功能主要用于对分布式系统中的请求链路进行跟踪和分析，请参考<a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/data-visualization/explore_traces.md" target="_blank">「应用性能监控 APM/调用链追踪」</a> 进一步了解相关功能。
![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/traces.png)

上报成功后，可在蓝鲸监控 APM 应用的 **LLM 观测** 与 **调用链（Traces）** 页面中，按服务名查看完整的 Agent 执行线、模型调用、工具执行、输入输出摘要以及 Token 和缓存命中统计。

#### 4.2.2 指标检索

自定义指标功能旨在帮助用户针对特定应用及其服务进行深度性能指标监控，请参考<a href="#" target="_blank">「应用性能监控 APM/自定义指标」</a> 进一步了解相关功能。
![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/custom-metrics.png)

#### 4.2.3 日志检索

日志功能主要用于查看和分析对应服务（应用程序）运行过程中产生的各类日志信息，请参考<a href="#" target="_blank">「应用性能监控 APM/日志分析」</a> 进一步了解相关功能。
![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/logs.png)

## 5. 了解更多

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md" target="_blank">bkm-llm-sdk 扩展配置</a>：`init()` 分组参数、异步与流式会话透传、全部装饰器说明及运行注意事项。
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>：蓝鲸 APM OpenTelemetry GenAI 协议字段参考。

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem" target="_blank">各语言、框架接入代码样例</a>