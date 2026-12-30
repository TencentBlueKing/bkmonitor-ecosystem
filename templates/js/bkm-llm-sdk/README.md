# JavaScript（LLM SDK）接入

本指南介绍如何通过 `@blueking/bkm-llm-sdk` 将 Node.js LLM 与 Agent 应用的调用链、指标和日志上报到蓝鲸应用性能监控（APM）。

## 1. 前置准备

### 1.1 术语介绍

{{TERM_INTRO}}

### 1.2 接入样例获取

SDK 仓库内置 `8` 个可运行的天气查询示例与 `1` 个 Pi Coding Agent 扩展（位于 `sdks/nodejs/bkm-llm-sdk/examples`），克隆后进入示例目录即可体验：

```shell
git clone {{ECOSYSTEM_REPOSITORY_URL}}
cd {{ECOSYSTEM_REPOSITORY_NAME}}/sdks/nodejs/bkm-llm-sdk
```

- *[1] Git 与源码构建仅用于获取和运行示例，便于本地验证。*
- *[2] 业务服务接入不依赖示例目录，直接安装 `@blueking/bkm-llm-sdk` 并在应用入口初始化即可。*

## 2. 快速接入

### 2.1 创建应用

{{APPLICATION_SET_UP}}

### 2.2 安装 SDK

SDK 要求 Node.js `20.6+`（部分第三方框架如 Pi 1.x、AI SDK 7.x、Google Gen AI 3.x 需 `22+`），按所用产品安装 `@blueking/bkm-llm-sdk` 及对应 npm 依赖：

| 产品 | 额外依赖 | 完整示例 |
| --- | --- | --- |
| Pi Agent Core | `@earendil-works/pi-agent-core`、`@earendil-works/pi-ai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/pi" target="_blank">examples/pi</a> |
| Pi Coding Agent | `@earendil-works/pi-coding-agent` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/pi-extension" target="_blank">examples/pi-extension</a> |
| Vercel AI SDK | `ai`、`@ai-sdk/openai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/ai-sdk" target="_blank">examples/ai-sdk</a> |
| LangChain | `@langchain/core`、`@langchain/openai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/langchain" target="_blank">examples/langchain</a> |
| LangGraph | `@langchain/langgraph`、`@langchain/core`、`@langchain/openai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/langgraph" target="_blank">examples/langgraph</a> |
| OpenAI | `openai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/openai" target="_blank">examples/openai</a> |
| Anthropic | `@anthropic-ai/sdk` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/anthropic" target="_blank">examples/anthropic</a> |
| Google Gen AI | `@google/genai` | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/gemini" target="_blank">examples/gemini</a> |
| 其他 Agent（手动插桩） | — | <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/decorators" target="_blank">examples/decorators</a> |

通过 `npm` 安装（以 OpenAI 为例，按需替换为上表对应依赖）：

```shell
npm install @blueking/bkm-llm-sdk openai
```

### 2.3 初始化

在入口模块最顶部调用 `sdk.init()`。使用 CommonJS 时，在加载 `openai` 之前初始化即可自动采集 OpenAI 调用；使用 ES 模块时，在创建客户端后调用 `instrumentOpenAI(client)`：

| 参数 | 必填 | 示例值 | 说明 |
| --- | --- | --- | --- |
| `serviceName` | 否 | `"{{service_name}}"` | 未指定时沿用 OTel 资源的服务名，缺省为 `bkmonitor-llm-agent`。 |
| `endpoint` | 是 | `"{{access_config.otlp.http_endpoint}}"` | {{endpoint_guide.http}} |
| `apiKey` | 是 | `"{{access_config.token}}"` | 蓝鲸 APM 应用 Token。 |

```javascript
const sdk = require("@blueking/bkm-llm-sdk");

sdk.init({
  serviceName: "{{service_name}}",
  endpoint: "{{access_config.otlp.http_endpoint}}",
  apiKey: "{{access_config.token}}",
});

// 之后再加载模型客户端，例如：
const { OpenAI } = require("openai");
const client = new OpenAI();
```

更多可选参数见 <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/docs/configuration.md" target="_blank">扩展配置</a>。

### 2.4 传入会话与用户

在请求入口包裹 `traceContext()`，可将多轮对话按会话聚合，并向下游 Span 透传用户 ID 与自定义业务标签：

```javascript
const sdk = require("@blueking/bkm-llm-sdk");

async function ask(question, sessionId, userId) {
  return sdk.traceContext(
    {
      sessionId,
      userId,
      attributes: { "tenant.id": "bk-cloud" },
    },
    () =>
      client.chat.completions.create({
        model: "gpt-4o-mini",
        messages: [{ role: "user", content: question }],
      }),
  );
}
```

异步、流式及跨信任边界（`asBaggage: false`）注意事项见 <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传" target="_blank">会话与用户透传</a>。

## 3. 使用场景

### 3.1 主流框架与模型 SDK 接入

初始化后，按所用框架选择对应的接入方式即可采集 Agent 调用、模型请求与响应（含推理过程与缓存读写 Token）以及工具执行链路：

- **OpenAI**：CommonJS 默认自动插桩；ESM 或多实例场景调用 `instrumentOpenAI(client)`。
- **Anthropic / Google Gen AI**：调用 `instrumentAnthropic(client)` 或 `instrumentGemini(client)`；Anthropic 开启原生追踪时自动复用并统一归一化。
- **Pi Agent Core / Pi Coding Agent**：通过 `instrumentPi(agentOrExtension, name)` 订阅事件。
- **Vercel AI SDK**：在 `generateText()` / `streamText()` 的 `telemetry.integrations` 中注册 `aiSdkTelemetry()`。
- **LangChain / LangGraph**：在 `invoke()` 的 `callbacks` 中注册 `langChainCallbacks()`。

### 3.2 手动插桩（函数包装器）

未覆盖的框架、自研编排逻辑或原生 HTTP 调用，可在初始化后使用包装器埋点。

#### 3.2.1 `agent()`：Agent 入口

用于 Agent 入口函数，记录会话输入输出并自动向下传递 `sessionId` 与 `userId`：

```javascript
const { agent } = require("@blueking/bkm-llm-sdk");

const runAgent = agent({ name: "weather_assistant", sessionId: "sess-1", userId: "alice" })(
  (query) => callModel({ messages: [{ role: "user", content: query }] }),
);
```

#### 3.2.2 `llm()`：大模型调用

支持 OpenAI 兼容响应对象与流式异步生成器，自动提取消息、推理过程、工具调用、`usage` 用量以及流式首包耗时（TTFT）：

```javascript
const { llm } = require("@blueking/bkm-llm-sdk");

const options = { model: "gpt-4o-mini", provider: "openai" };

// 非流式调用
const callModel = llm(options)(({ messages }) =>
  client.chat.completions.create({ model: options.model, messages }),
);

// 流式调用（自动统计 TTFT 并在末帧提取 usage）
const streamModel = llm(options)(async function* ({ messages }) {
  const stream = await client.chat.completions.create({
    model: options.model,
    messages,
    stream: true,
    stream_options: { include_usage: true },
  });
  yield* stream;
});
```

#### 3.2.3 `tool()`：工具调用

用于供模型调用的工具函数，自动记录工具入参、返回值及 `toolCallId` 关联：

```javascript
const { tool } = require("@blueking/bkm-llm-sdk");

const getWeather = tool(function getWeather({ city, toolCallId }) {
  return { city, temperature: "26°C" };
});
```

#### 3.2.4 `annotate()`：自定义补充或覆盖

当入参或出参为非标准格式，或需要补充自定义标签与会话、用户标识时，在函数内调用 `annotate()`：

```javascript
const { agent, annotate } = require("@blueking/bkm-llm-sdk");

const handleRequest = agent({ name: "custom_agent" })((raw) => {
  const result = raw.toUpperCase();
  annotate({
    inputData: raw,
    outputData: result,
    tags: { scene: "qa" },
  });
  return result;
});
```

`embedding()`、`chain()`、`task()` 用法及完整参数见 <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/docs/configuration.md#0x03-手动插桩参数说明" target="_blank">手动插桩参数说明</a>。

### 3.3 脱敏与共存配置

| 场景 | 配置方式 | 行为说明 |
| --- | --- | --- |
| 隐私脱敏（不采集正文） | `sdk.init({ ..., traces: { exporter: { captureContent: false } } })` | 仅上报链路拓扑、耗时、模型名与 Token 用量，不采集消息正文及工具入参出参 |
| 禁用 OpenAI 自动插桩 | `sdk.init({ ..., instrumentations: { openai: false } })` 或 `OTEL_NODE_DISABLED_INSTRUMENTATIONS=openai` | 避免与上层框架回调重复采集底层 OpenAI 请求 |
| 宿主已初始化 OTel | 保持业务既有 `TracerProvider`，按需调用 `sdk.init()` | 未传连接参数时沿用宿主 Provider；显式传入上报参数时创建独立 Provider，不关闭宿主 Provider |

## 4. 快速体验

### 4.1 运行样例

```shell
cd sdks/nodejs/bkm-llm-sdk
npm ci
npm run build
cd examples
cp .env.example .env.local
# 编辑 .env.local 填入上报配置与模型凭据
node --env-file=.env.local decorators/main.mjs
```

可将命令中的 `decorators` 替换为 `pi`、`ai-sdk`、`langchain`、`langgraph`、`openai`、`anthropic` 或 `gemini`。各示例参数说明与核对要点见 <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/examples/README.md" target="_blank">examples/README.md</a>。

### 4.2 查看数据

{{VIEW_LLM_DATA}}

## 5. 了解更多

{{LEARN_MORE}}
* <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-sdk/docs/configuration.md" target="_blank">@blueking/bkm-llm-sdk 扩展配置</a>：`init()` 分组参数、异步与流式会话透传、全部包装器说明及运行注意事项。
* <a href="{{REFER_AGENT_LLM_URL}}" target="_blank">Agent 与 LLM 通用接入及核心字段</a>：蓝鲸 APM OpenTelemetry GenAI 协议字段参考。
