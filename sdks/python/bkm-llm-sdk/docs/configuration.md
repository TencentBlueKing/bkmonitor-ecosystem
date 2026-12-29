# 扩展配置

`bkm_llm_sdk.init()` 常规接入只需传入 `service_name`、`endpoint` 和 `api_key`，其余能力按 `traces`、`logs`、`metrics` 分组按需配置。省略任意信号配置或其 `enabled` 字段时，默认全部开启。

## 0x01 `init()` 分组配置

```python
import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name="weather-agent",  # 默认 None，沿用 OTel 资源服务名，缺省为 bkmonitor-llm-agent
    endpoint="http://<bk-collector-host>:4318",  # 默认 None，交由 OTLP Exporter 原生配置处理
    api_key="<蓝鲸应用 Token>",  # 默认 None，传入时补充 x-bk-token 请求头
    headers={"X-Route": "staging"},  # 默认 None，自定义请求头，三路信号共用
    traces={
        "enabled": True,  # 默认 True，开启链路导出
        "exporter": {
            "capture_content": True,  # 默认 True，采集消息与工具正文；设为 False 关闭
            "max_content_length": None,  # 默认 None，SDK 不主动截断；正整数按 JSON 安全裁剪
            "max_export_batch_size": 256,  # 可选，透传给 BatchSpanProcessor（省略沿用默认 512）
        },
    },
    logs={"enabled": True},  # 默认 True，开启 OTLP Logs 导出
    metrics={"enabled": True},  # 默认 True，开启 OTLP Metrics 导出
)
```

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `service_name` | `None` | 服务名；省略时沿用 OTel 资源服务名，缺省为 `bkmonitor-llm-agent` |
| `endpoint` | `None` | OTLP HTTP 上报地址；省略时交由 OTLP Exporter 原生配置处理 |
| `api_key` | `None` | 蓝鲸应用 Token；传入时补充 `x-bk-token` 请求头 |
| `enabled` | `True` | 总开关，设为 `False` 时跳过所有初始化 |
| `headers` | `None` | 自定义上报请求头，支持字典或 `k=v,k2=v2` 字符串（三路信号共用） |
| `compression` | `None` | 三类信号共用，传入 `"gzip"` 开启压缩，传入 `"none"` 关闭压缩。省略时沿用 OTel 压缩环境变量，未配置时默认使用 gzip。 |
| `traces.enabled` | `True` | 是否开启链路导出 |
| `traces.exporter.capture_content` | `True` | 是否采集消息与工具正文，设为 `False` 时仍记录 Token 与耗时 |
| `traces.exporter.max_content_length` | `None` | 单条正文属性字符上限，`None` 表示 SDK 不截断，正整数在序列化前安全裁剪 |
| `traces.exporter.max_export_batch_size` | `None` | 透传给 OTel `BatchSpanProcessor` 的每批最大 span 数 |
| `logs.enabled` | `True` | 是否开启 OTLP Logs 导出 |
| `metrics.enabled` | `True` | 是否开启 OTLP Metrics 导出 |

## 0x02 会话与用户透传

`bkm_llm_sdk.trace_context()` 用于在请求入口为整条调用链注入会话 ID、用户 ID 和自定义业务维度：

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `session_id` | `str \| int \| UUID \| None` | `None` | 会话 ID，用于蓝鲸监控按会话聚合多轮对话 |
| `user_id` | `str \| int \| UUID \| None` | `None` | 用户 ID，用于按用户筛选和检索 |
| `attributes` | `Mapping[str, Any] \| None` | `None` | 自定义业务维度（如 `tenant.id`），仅当前进程内生效 |
| `as_baggage` | `bool` | `True` | 是否将 `session_id` 与 `user_id` 自动透传给下游微服务 |

异步流式响应需将 `trace_context()` 放在生成器迭代内部：

```python
from collections.abc import AsyncIterator
import bkm_llm_sdk


async def event_generator(sess_id: str, uid: str) -> AsyncIterator[str]:
    async with bkm_llm_sdk.trace_context(session_id=sess_id, user_id=uid):
        async for chunk in my_agent.astream({"messages": [("user", "你好")]}):
            yield f"data: {chunk}\n\n"
```

- LangChain、LiteLLM 与手写 LangGraph `StateGraph` 默认无 Agent 根节点，可按需在入口叠加 `@agent` 和 `trace_context()`。
- Google ADK、AgentScope、CrewAI 与 LangGraph `create_react_agent` 自带 Agent 根节点，直接外包 `trace_context()` 即可，勿再叠加 `@agent`。
- Google ADK 原生埋点不写入 `user.id`，需通过 `trace_context(user_id=...)` 补充；提交线程池任务时需配合 `contextvars.copy_context().run(...)` 传递上下文。

## 0x03 装饰器参数说明

所有装饰器参数均为可选关键字参数（`name` 默认取函数名），支持无参使用，兼容同步函数、异步函数与生成器。

| 装饰器或函数 | 可选参数 | 说明 |
| --- | --- | --- |
| `@agent` | `name`、`session_id`、`user_id` | Agent 入口，`session_id` 与 `user_id` 自动向下透传 |
| `@llm` | `name`、`model`、`provider` | 模型调用，`model` 不传时从入参或响应中自动提取 |
| `@embedding` | `name`、`model`、`provider` | 向量化调用，自动提取模型名与输入 Token 用量 |
| `@tool` | `name` | 工具函数调用，声明 `tool_call_id`（优先）或 `call_id` 形参时自动写入关联 ID *[1]* |
| `@chain` | `name` | 工作流编排节点 |
| `@task` | `name` | 自定义处理子步骤 |
| `annotate()` | `span`、`input_data`、`output_data`、`tags`、`session_id`、`user_id` | 向指定或当前活跃步骤补充或覆盖输入、输出、自定义标签与身份标识 |

- *[1] `@tool` 提取的 `tool_call_id` 或 `call_id` 自动写入 `gen_ai.tool.call.id` 且不计入工具参数，不受 `capture_content=False` 影响。*

当上游以 Python 字典字符串上报 `gen_ai.tool.call.arguments` 时，SDK 会尝试将其转换为 JSON，再执行长度限制。只转换可无损表示且不超过 16,384 个字符的标准字典表示，已有 JSON 和普通文本跳过转换。

`@embedding`、`@chain` 与 `@task` 示例：

```python
import requests
from bkm_llm_sdk import chain, embedding, task


@embedding(model="text-embedding-3-small", provider="openai")
def get_embeddings(input: str | list[str]) -> dict:
    resp = requests.post(
        "https://api.openai.com/v1/embeddings",
        headers={"Authorization": "Bearer <模型APIKey>"},
        json={"model": "text-embedding-3-small", "input": input},
        timeout=30,
    )
    return resp.json()


@task
def format_answer(text: str) -> str:
    return text.strip()


@chain(name="qa_workflow")
def run_workflow(query: str) -> str:
    return format_answer(query)
```

## 0x04 运行注意事项

- `init()` 必须在导入任何框架包之前调用，否则自动插桩钩子不会生效。
- 短生命周期脚本结束前调用 `bkm_llm_sdk.shutdown()` 优雅刷盘并退出，长驻服务退出时自动刷盘并关闭。
- 流式调用需完整消费返回的迭代器，才能正确结束记录并统计首包耗时。
- 进程内已初始化其他 OpenTelemetry SDK 时，本 SDK 会自动复用并共存，不会覆盖宿主配置。
- CrewAI 需同时安装 `crewai[litellm]` 并在模型上开启 `is_litellm=True`，否则执行线缺少模型与工具调用子步骤；Qwen-Agent 同时使用原生 DashScope 模型时追加 `dashscope` extra（`bkm-llm-sdk[qwen-agent,dashscope]`）。
- 请勿在同一 Python 环境中同时安装社区版 `opentelemetry-util-genai`，以免与 `loongsuite-otel-util-genai` 冲突。
