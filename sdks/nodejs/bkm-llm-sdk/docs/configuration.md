# 扩展配置

常规接入只需向 `init()` 传入 `serviceName`、`endpoint` 和 `apiKey`。其余参数按 `traces`、`logs`、`metrics` 分组配置。省略分组或其 `enabled` 字段时，默认开启对应信号。

## 0x01 `init()` 分组配置

以下配置关闭正文采集，保留模型、Token、工具调用 ID 和耗时。

```js
const sdk = require("@blueking/bkm-llm-sdk");

sdk.init({
  serviceName: "weather-agent",
  endpoint: process.env.BKM_ENDPOINT,
  apiKey: process.env.BKM_API_KEY,
  headers: { "X-Route": "staging" },
  traces: {
    enabled: true,
    exporter: {
      captureContent: false,
      maxExportBatchSize: 256,
    },
  },
  logs: { enabled: true },
  metrics: { enabled: true },
});
```

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `serviceName` | 未设置 | 省略时依次读取 `OTEL_SERVICE_NAME`、`OTEL_RESOURCE_ATTRIBUTES` 中的 `service.name`，缺省为 `bkmonitor-llm-agent` |
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` 或 `http://localhost:4318` | OTLP HTTP/Protobuf 地址，保留前缀并补齐信号路径；省略时支持按 `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT` 回退。生产环境请使用可信的 HTTPS 地址 |
| `apiKey` | 未设置 | 蓝鲸应用 Token，用于设置 `x-bk-token` 请求头 |
| `headers` | 未设置 | 三路信号共用的请求头，支持字符串键值对象或 `k=v,k2=v2` 字符串，显式请求头优先 |
| `enabled` | `true` | 关闭时跳过初始化 |
| `traces.enabled` | `true` | 链路导出及 SDK 的函数包装、框架插桩开关 |
| `traces.exporter.captureContent` | `true` | 采集消息、系统指令、工具参数和结果，敏感业务建议关闭 |
| `traces.exporter.maxContentLength` | 不限 | 单条正文属性的最大长度，按 JavaScript 字符串长度计算。无法容纳最小 JSON 结构时省略该属性 |
| `traces.exporter.maxExportBatchSize` | `512` | 每批导出的最大 Span 数量 |
| `logs.enabled` | `true` | 导出应用通过 OpenTelemetry Logs API 写入的日志 |
| `metrics.enabled` | `true` | 导出 OpenTelemetry 指标。模型和向量调用的耗时、Token 指标依赖对应插桩 |
| `instrumentations.openai` | `true` | 自动包装当前 CommonJS 模块中的 OpenAI Chat Completions 和 Embeddings |

SDK 会导出 `OTEL_RESOURCE_ATTRIBUTES` 中的资源属性，请避免在其中存放密钥。三路信号支持 OTel 的 `OTEL_EXPORTER_OTLP_TIMEOUT` 和 `OTEL_EXPORTER_OTLP_COMPRESSION`，单个信号的配置优先；请求头只使用 `init()` 显式传入的 `apiKey` 和 `headers`，不会自动读取环境变量中的 `OTEL_EXPORTER_OTLP_HEADERS`。

`init()` 返回已启用的自动插桩名称。其他框架在初始化后按 [接入示例](../examples/README.md) 注册。自定义标签、日志和第三方自定义字段请在写入前自行脱敏。

## 0x02 会话与用户透传

`traceContext(options, fn)` 在当前调用链上添加会话和用户信息，返回 `fn` 的执行结果。请使用真实的会话 ID，无会话时省略。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `sessionId` | `string \| number` | 未设置 | 按会话聚合多轮对话 |
| `userId` | `string \| number` | 未设置 | 按用户筛选和检索 |
| `attributes` | OpenTelemetry `Attributes` | 未设置 | 仅在当前进程传递的自定义维度 |
| `asBaggage` | `boolean` | `true` | 跨信任边界时建议设为 `false`，避免将本次传入的身份写入 W3C Baggage |

流式调用应在回调内消费流。使用 `for await...of` 正常结束或提前退出时，包装器会关闭对应 Span。

```js
await sdk.traceContext({ sessionId, userId, asBaggage: false }, async () => {
  const stream = await streamModel({ messages });
  for await (const chunk of stream) {
    process.stdout.write(chunk.choices[0]?.delta.content ?? "");
  }
});
```

- Pi、AI SDK 文本生成和 LangGraph 的回调会生成 Agent 根节点，外层只需传入会话。直接调用 LangChain 聊天模型时可在业务入口使用 `agent()`。
- 使用上层框架回调时建议将 `instrumentations.openai` 设为 `false`，避免重复采集底层模型请求。OpenAI ESM 客户端使用 `instrumentOpenAI(client)`。
- `instrumentPi()`、`instrumentOpenAI()`、`instrumentAnthropic()` 和 `instrumentGemini()` 返回取消订阅或还原实例的方法，释放实例时调用。Anthropic 已启用原生追踪时沿用其采集配置。

## 0x03 手动插桩参数说明

包装器接受 `sdk.agent(fn)` 或 `sdk.agent(options)(fn)` 两种用法，保留原函数参数、返回值和异常。公共选项包括 `name`、`sessionId`、`userId`、`attributes` 和 `asBaggage`。

| 函数 | 其他参数 | 说明 |
| --- | --- | --- |
| `agent` | `agentId`、`description`、`provider` | Agent 入口，`agentId` 标识稳定配置，`description` 写入 `gen_ai.agent.description` |
| `llm` | `model`、`provider` | 对话请求，缺少模型名时尝试读取请求的 `model` |
| `embedding` | `model`、`provider` | 向量请求，省略结果向量 |
| `tool` | `toolCallId`、`toolType`、`description` | 可从第一个对象参数读取 `toolCallId`、`tool_call_id` 或 `call_id`。类型支持 `function`、`extension` 和 `datastore`，`description` 写入 `gen_ai.tool.description` |
| `chain` | — | 工作流入口 |
| `task` | — | 自定义步骤 |
| `annotate(options, span?)` | `inputData`、`outputData`、`tags`、`sessionId`、`userId` | 补充当前或指定 Span。对 SDK 包装器使用 `inputData` 时，将替换自动采集的输入，包括系统指令和工具参数 |

## 0x04 运行注意事项

- 每个进程初始化一次。需要提交缓冲数据时调用 `await sdk.forceFlush()`，服务退出前调用 `await sdk.shutdown()`。
- 已有 TracerProvider 时，未显式提供连接参数的 SDK 调用沿用宿主链路。显式提供上报参数后，SDK 为自己的 Span 创建独立 Provider。宿主原生 Span 继续使用原处理器，可在创建宿主处理器时用 `BkGenAiSpanExporter` 包装导出器。
- Anthropic 客户端启用原生追踪时，Span 通过全局 Provider 导出。若宿主已有 Provider 且希望通过 SDK 的独立 Provider 上报，可在创建客户端时设置 `openTelemetry: false`，再调用 `instrumentAnthropic(client)`。该设置也会关闭客户端原生的上下文传播。
- 宿主已有日志和指标 Provider 时沿用宿主配置。SDK 仅负责关闭自己创建的 Provider。
