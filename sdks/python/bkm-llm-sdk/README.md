# bkm-llm-sdk

`bkm-llm-sdk` 基于阿里巴巴开源 [loongsuite-python](https://github.com/alibaba/loongsuite-python)（Apache-2.0 协议）封装，为蓝鲸监控提供 llm agent 观测能力。

## 0x01 安装

在蓝鲸监控 APM 应用配置中获取上报地址（Endpoint）和 Token，再按所用产品选择 Python Package：

| 产品 | Python Package | 完整示例 |
| --- | --- | --- |
| LangChain | `bkm-llm-sdk[langchain]` | [examples/langchain](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/langchain) |
| LangGraph | `bkm-llm-sdk[langgraph,langchain]` | [examples/langgraph](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/langgraph) |
| LiteLLM | `bkm-llm-sdk[litellm]` | [examples/litellm](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/litellm) |
| AgentScope | `bkm-llm-sdk[agentscope]` | [examples/agentscope](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/agentscope) |
| DashScope | `bkm-llm-sdk[dashscope]` | — |
| CrewAI | `bkm-llm-sdk[crewai,litellm]` | [examples/crewai](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/crewai) |
| Qwen-Agent | `bkm-llm-sdk[qwen-agent]` | [examples/qwen-agent](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/qwen-agent) |
| Google ADK | `bkm-llm-sdk[google-adk]` | [examples/google-adk](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/google-adk) |
| 其他 Agent（手动插桩） | `bkm-llm-sdk` | [examples/decorators](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/python/bkm-llm-sdk/examples/decorators) |

通过 `uv` 安装（Python `3.10+`，以下以 LangChain 为例，按需替换为上表对应包名）：

```bash
uv add "bkm-llm-sdk[langchain]"
```

或通过 `pip` 安装：

```bash
pip install "bkm-llm-sdk[langchain]"
```

## 0x02 初始化

在入口模块最顶部、导入任何框架包**之前**调用 `bkm_llm_sdk.init()`：

```python
import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name="my-llm-agent",
    endpoint="http://<bk-collector-host>:4318",
    api_key="<你的应用Token>",
)

# 之后再导入框架，例如：
from langchain_openai import ChatOpenAI
```

更多 `init()` 可选参数见 [扩展配置](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md)。

## 0x03 传入会话与用户

在请求入口包裹 `trace_context()`，即可把多轮对话按会话聚合，并附带用户 ID 与自定义业务标签：

```python
import bkm_llm_sdk

with bkm_llm_sdk.trace_context(
    session_id="sess-1001",
    user_id="alice",
    attributes={"tenant.id": "bk-cloud"},
):
    result = agent_app.invoke({"messages": [("user", "查一下深圳天气")]})
```

异步、流式及各框架注意事项见 [会话与用户透传](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传)。

## 0x04 手动插桩（其他 Agent）

未覆盖的框架或原生 HTTP 调用，初始化后在函数上添加装饰器即可。

### a. `@agent` — Agent 入口

用于 Agent 入口函数，记录会话输入输出并自动向下传递 `session_id` 与 `user_id`：

```python
from bkm_llm_sdk import agent


@agent(name="weather_assistant", session_id="sess-1", user_id="alice")
def run_agent(query: str) -> str:
    return call_model([{"role": "user", "content": query}])
```

### b. `@llm` — 大模型调用

支持 OpenAI 兼容响应对象、字典与流式生成器（如 OpenAI、DeepSeek、通义千问、vLLM 等兼容接口）；其他原生 HTTP 格式可通过 `annotate()` 显式补充：

- **非流式响应**：自动提取消息、工具调用、响应模型/ID 以及 `usage` 中的输入/输出/缓存命中 Token。
- **流式响应（`yield` 生成器）**：除逐帧提取最新 `usage` 与响应元数据外，还会自动计算首包耗时（TTFT，从请求开始到首个有效输出帧到达）。

```python
import requests
from bkm_llm_sdk import llm


# 非流式调用（提取消息、工具调用、Token 与缓存命中）
@llm(model="gpt-4o-mini", provider="openai")
def call_model(messages: list[dict]) -> dict:
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": "Bearer <模型APIKey>"},
        json={"model": "gpt-4o-mini", "messages": messages},
        timeout=30,
    )
    return resp.json()


# 流式调用（额外自动统计首包耗时 TTFT，并在末帧提取 usage）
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

### c. `@tool` — 工具调用

用于供模型调用的工具函数，自动记录入参与返回值：

```python
from bkm_llm_sdk import tool


@tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict:
    return {"city": city, "temp": "26°C"}
```

### d. `annotate()` — 自定义补充或覆盖

入参或出参为非标准格式，或需补充自定义标签与会话、用户标识时，在函数内调用 `annotate()`：

```python
from bkm_llm_sdk import annotate, agent


@agent(name="custom_agent")
def handle_request(raw: str) -> str:
    annotate(
        input_data=raw,
        output_data=raw.upper(),
        tags={"scene": "qa"},
    )
    return raw.upper()
```

`@embedding`、`@chain`、`@task` 用法及完整参数见 [装饰器参数说明](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md#0x03-装饰器参数说明)。

## 0x05 进阶文档

- [扩展配置](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/docs/configuration.md)：`init()` 常用可选参数、异步/流式会话透传、全部装饰器说明与运行注意事项。
- [各产品接入示例](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/python/bkm-llm-sdk/examples/README.md)：`8` 个可运行的多轮工具调用示例。
