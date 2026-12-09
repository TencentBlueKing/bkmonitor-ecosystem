# Python（LangChain）接入

本指南介绍如何通过 `bkm-llm-sdk` 将 Python LangChain 应用的 Traces 和 Metrics 上报到蓝鲸应用性能监控（APM）。

示例项目位于 <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/examples/python-examples/langchain" target="_blank">examples/python-examples/langchain</a>，支持通过环境变量 `INSTRUMENTATION_MODE` 在**自动接入（`auto`）**与**装饰器接入（`decorator`）**两种方式之间一键切换，帮助您按业务需求快速完成接入与效果对比。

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

```shell
git clone https://github.com/TencentBlueKing/bkmonitor-ecosystem
cd bkmonitor-ecosystem/examples/python-examples/langchain
docker build -t langchain-python-apm:latest .
```

- *[1] Git 用于获取样例，Docker（或兼容容器工具）用于构建和运行容器样例，仅供快速验证。*
- *[2] 数据上报不依赖 Git 或 Docker，业务可参考后文代码或上报协议，自行组织上报方式。*

## 2. 快速接入

### 2.1 创建应用

参考 <a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/scene-apm/apm_monitor_overview.md" target="_blank">APM 接入流程</a> 创建一个应用，接入指引会基于应用生成相应的上报配置，如下：

![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/1-application-setup.png)

关注接入指引提供的两个配置项：

- `TOKEN`：上报唯一凭证。

- `OTLP_ENDPOINT`：数据上报地址。

有任何问题可企微联系 `BK助手` 协助处理。

### 2.2 安装依赖

使用 `pip` 安装支持 LangChain 的 `bkm-llm-sdk`（要求 Python 3.10 及以上版本）：

```shell
pip install "bkm-llm-sdk[langchain]"
```

也可以通过 `uv` 添加依赖：

```shell
uv add "bkm-llm-sdk[langchain]"
```

如果业务仅使用手动装饰器接入（不需要 LangChain 自动插桩插件），只安装基础包 `bkm-llm-sdk` 即可。

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/README.md" target="_blank">bkm-llm-sdk 安装与使用文档</a>

### 2.3 初始化 SDK

在入口模块最顶部、**导入任何 LangChain 包之前**调用 `bkm_llm_sdk.init()`，以确保自动插桩钩子和 OTel Provider 正确生效。若在同一环境中切换到装饰器接入模式，需先将 `langchain` 加入 `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS`，避免自动插桩与装饰器产生重复 Span。

```python
import os
import bkm_llm_sdk

mode = os.getenv("INSTRUMENTATION_MODE", "auto").strip().lower()
if mode == "decorator":
    existing = os.getenv("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", "")
    os.environ["OTEL_PYTHON_DISABLED_INSTRUMENTATIONS"] = ",".join(filter(None, [existing, "langchain"]))

bkm_llm_sdk.init(
    # ❗❗【非常重要】应用服务唯一标识，一个应用可以有多个服务，通过该属性区分
    service_name=os.getenv("SERVICE_NAME", "langchain-demo"),
    # ❗❗【非常重要】数据上报地址，请根据页面指引提供的 HTTP OTLP 接入地址进行填写
    endpoint=os.getenv("OTLP_ENDPOINT", "http://127.0.0.1:4318"),
    # ❗❗【非常重要】请传入蓝鲸 APM 应用 Token，SDK 会自动写入 x-bk-token 请求头
    api_key=os.getenv("TOKEN"),
)
```

短生命周期脚本结束前或服务优雅退出时，调用 `bkm_llm_sdk.shutdown()` 刷盘并释放资源。

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/examples/python-examples/langchain/src/main.py" target="_blank">样例初始化入口 main.py</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/docs/configuration.md" target="_blank">bkm-llm-sdk 扩展配置说明</a>

### 2.4 接入方式切换

样例通过 `INSTRUMENTATION_MODE` 环境变量控制接入方式，两种模式对比如下：

| 模式 | `INSTRUMENTATION_MODE` | 说明 | 适用场景 |
| --- | --- | --- | --- |
| 自动接入 | `auto`（默认） | 由 `bkm_llm_sdk.init()` 自动激活 `loongsuite-instrumentation-langchain`，无需修改模型与工具调用代码，入口仅用 `trace_context()` 透传会话与用户信息。 | 标准 LangChain 链路，希望最小代码改动快速接入。 |
| 装饰器接入 | `decorator` | 关闭 `langchain` 自动插桩，通过 `@agent`、`@llm`、`@tool`、`@task` 和 `annotate()` 精确控制 Span 层级、名称与自定义业务标签。 | 需要自定义 Agent 根 Span、细粒度业务步骤或兼容非标准调用封装。 |

#### 2.4.1 自动接入（`INSTRUMENTATION_MODE=auto`）

完成 `bkm_llm_sdk.init()` 后，直接使用 LangChain 的 `ChatOpenAI` 与 `@tool`，并在请求入口包裹 `bkm_llm_sdk.trace_context()` 关联会话与用户，即可自动采集模型调用与工具执行 Span：

```python
import bkm_llm_sdk
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from opentelemetry import trace


@tool
def get_weather(city: str) -> dict:
    """查询指定城市的实时天气。"""
    return {"city": city, "condition": "晴", "temperature_c": 26}


tracer = trace.get_tracer(__name__)
llm = ChatOpenAI(model="gpt-4o-mini").bind_tools([get_weather])

with (
    bkm_llm_sdk.trace_context(
        session_id="demo-langchain-session",
        user_id="demo-user",
        attributes={"demo.instrumentation_mode": "auto"},
    ),
    tracer.start_as_current_span("chat_turn"),
):
    messages = [
        SystemMessage(content="你是气象顾问，先调用 get_weather 工具再回答。"),
        HumanMessage(content="帮我查一下深圳今天的天气。"),
    ]
    reply = llm.invoke(messages)
    messages.append(reply)
    if reply.tool_calls:
        for tc in reply.tool_calls:
            messages.append(get_weather.invoke(tc))
        reply = llm.invoke(messages)
```

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/examples/python-examples/langchain/src/agent_auto.py" target="_blank">自动接入完整实现 agent_auto.py</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传" target="_blank">会话与用户透传说明</a>

#### 2.4.2 装饰器接入（`INSTRUMENTATION_MODE=decorator`）

禁用 `langchain` 自动插桩后，可以使用 `bkm-llm-sdk` 提供的 `@agent`、`@llm`、`@tool`、`@task` 装饰器与 `annotate()` 编排完整的 Agent 调用树。其中 `@llm` 接收 OpenAI 风格消息列表并返回 OpenAI 兼容响应结构，可自动提取消息、工具调用、响应模型与 Token 用量；`@tool` 声明 `tool_call_id` 形参后会自动关联模型决策与工具执行：

```python
from bkm_llm_sdk import agent, annotate, llm, task, tool


@tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict:
    return {"city": city, "condition": "晴", "temperature_c": 26}


@llm(provider="openai")
def call_model(*, model: str, messages: list[dict]) -> dict:
    # 内部调用 LangChain ChatOpenAI，并将 AIMessage 规范化为 OpenAI 兼容字典返回
    ...


@task
def format_answer(text: str) -> str:
    annotate(tags={"instrumentation.mode": "decorator", "stage": "postprocess"})
    return text.strip()


@agent(name="weather_langchain_agent")
def run_turn(prompt: str) -> str:
    ...
```

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/examples/python-examples/langchain/src/agent_decorator.py" target="_blank">装饰器接入完整实现 agent_decorator.py</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x03-装饰器参数说明" target="_blank">装饰器参数与用法说明</a>

### 2.5 关键配置

🌟 请仔细阅读以下环境变量配置，以确保观测数据能准确上报到 APM。

| 环境变量 | 必需 | 推荐值 | 说明 |
| --- | --- | --- | --- |
| `OTLP_ENDPOINT` | 是 | `"http://127.0.0.1:4318"` | 蓝鲸 APM 页面指引提供的 HTTP OTLP 上报地址。其他环境、跨云场景请根据页面接入指引填写。 |
| `TOKEN` | 是 | `"xxx"` | 蓝鲸 APM 应用 Token，SDK 会自动注入 `x-bk-token` 请求头。 |
| `SERVICE_NAME` | 否 | `"helloworld"` | 服务唯一标识，一个应用可以有多个服务，通过该属性区分；未设置时默认为 `langchain-demo`。 |
| `INSTRUMENTATION_MODE` | 否 | `"auto"` | 接入方式开关：`"auto"`（自动接入）或 `"decorator"`（装饰器接入）。 |
| `OPENAI_API_KEY` | 是 | `<模型 API Key>` | OpenAI 兼容模型服务的 API Key。 |
| `OPENAI_BASE_URL` | 否 | `<OpenAI 兼容 Base URL>` | 可选，自定义 OpenAI 兼容网关地址。 |
| `LLM_MODEL` | 否 | `"gpt-4o-mini"` | 模型名称，默认 `gpt-4o-mini`。 |
| `CAPTURE_CONTENT` | 否 | `"true"` | 是否采集提示词、模型输出及工具调用正文；设为 `"false"` 时仅保留 Token 与耗时等元数据。 |
| `AUTO_QUERY` | 否 | `"true"` | 是否启用后台定时请求自动产生观测流量。 |
| `QUERY_INTERVAL` | 否 | `"15"` | 后台定时请求间隔（单位：秒）。 |
| `RUN_ONCE` | 否 | `"false"` | 设为 `"true"` 时仅执行单次对话并立即刷盘退出，适合本地快速验证。 |

## 3. 快速体验

### 3.1 运行样例

#### 3.1.1 自动接入模式运行

复制以下命令在终端运行（默认 `INSTRUMENTATION_MODE="auto"`）：

```shell
docker run --rm --name langchain-demo \
  -p 8080:8080 \
  -e OTLP_ENDPOINT="http://127.0.0.1:4318" \
  -e TOKEN="xxx" \
  -e SERVICE_NAME="helloworld" \
  -e INSTRUMENTATION_MODE="auto" \
  -e OPENAI_API_KEY="<模型 API Key>" \
  -e LLM_MODEL="gpt-4o-mini" \
  langchain-python-apm:latest
```

#### 3.1.2 装饰器接入模式运行

将 `INSTRUMENTATION_MODE` 切换为 `"decorator"` 即可体验装饰器手动埋点：

```shell
docker run --rm --name langchain-demo \
  -p 8080:8080 \
  -e OTLP_ENDPOINT="http://127.0.0.1:4318" \
  -e TOKEN="xxx" \
  -e SERVICE_NAME="helloworld" \
  -e INSTRUMENTATION_MODE="decorator" \
  -e OPENAI_API_KEY="<模型 API Key>" \
  -e LLM_MODEL="gpt-4o-mini" \
  langchain-python-apm:latest
```

如使用自定义 OpenAI 兼容网关，可在上述命令中额外追加 `-e OPENAI_BASE_URL="https://<your-gateway>/v1"`。

样例启动后会自动定时请求本地 `POST /chat` 接口产生调用链与指标数据，也可以手动发起对话验证：

```shell
curl -X POST http://127.0.0.1:8080/chat \
  -H "Content-Type: application/json" \
  -d '{"prompt": "帮我查一下深圳今天的天气，并给出穿衣建议。", "session_id": "sess-1001", "user_id": "alice"}'
```

### 3.2 查看数据

#### 3.2.1 Traces 检索

Tracing 检索功能主要用于对分布式系统中的请求链路进行跟踪和分析，请参考<a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/data-visualization/explore_traces.md" target="_blank">「应用性能监控 APM/调用链追踪」</a> 进一步了解相关功能。
![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/traces.png)

#### 3.2.2 指标检索

自定义指标功能旨在帮助用户针对特定应用及其服务进行深度性能指标监控，请参考<a href="#" target="_blank">「应用性能监控 APM/自定义指标」</a> 进一步了解相关功能。
![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/custom-metrics.png)

## 4. 了解更多

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem" target="_blank">各语言、框架接入代码样例</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/README.md" target="_blank">bkm-llm-sdk（Python LLM 观测 SDK）</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/examples/python-examples/langchain" target="_blank">本接入样例源码</a>