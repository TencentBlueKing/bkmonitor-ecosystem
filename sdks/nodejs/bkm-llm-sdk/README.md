# @blueking/bkm-llm-sdk

`@blueking/bkm-llm-sdk` 基于阿里巴巴开源的 [LoongSuite JS](https://github.com/alibaba/loongsuite-js) 和 [OpenTelemetry JS](https://github.com/open-telemetry/opentelemetry-js)（Apache-2.0 协议）封装，为蓝鲸监控提供 LLM 和 Agent 观测能力。

## 0x01 安装

在蓝鲸监控 APM 应用配置中获取上报地址（Endpoint）和 Token，再安装 `@blueking/bkm-llm-sdk` 和所用产品对应的 npm 包。

| 产品 | 额外依赖 | 完整示例 |
| --- | --- | --- |
| Pi Agent Core | `@earendil-works/pi-agent-core`、`@earendil-works/pi-ai` | [examples/pi](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/pi) |
| Pi Coding Agent | `@earendil-works/pi-coding-agent` | [examples/pi-extension](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/pi-extension) |
| Vercel AI SDK | `ai`、`@ai-sdk/openai` | [examples/ai-sdk](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/ai-sdk) |
| LangChain | `@langchain/core`、`@langchain/openai` | [examples/langchain](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/langchain) |
| LangGraph | `@langchain/langgraph`、`@langchain/core`、`@langchain/openai` | [examples/langgraph](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/langgraph) |
| OpenAI | `openai` | [examples/openai](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/openai) |
| Anthropic | `@anthropic-ai/sdk` | [examples/anthropic](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/anthropic) |
| Google Gen AI | `@google/genai` | [examples/gemini](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/gemini) |
| 其他 Agent（手动插桩） | — | [examples/decorators](https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-sdk/examples/decorators) |

SDK 支持 Node.js `20.6+`，通过 `npm` 安装（以下以 OpenAI 为例，按需替换为上表对应依赖）：

```bash
npm install @blueking/bkm-llm-sdk openai
```

如需从源码打包本地安装，可在 SDK 根目录（Node.js `22.19+`）执行 `npm ci && npm pack`，再进入应用目录，执行 `npm install /path/to/blueking-bkm-llm-sdk-0.1.0.tgz`。请将路径和版本号替换为实际打包结果。

## 0x02 初始化

使用 CommonJS 时，在入口模块加载 OpenAI 之前调用 `sdk.init()`，SDK 会自动采集模型调用。

```js
const sdk = require("@blueking/bkm-llm-sdk");

sdk.init({
  serviceName: "my-llm-agent",
  endpoint: process.env.BKM_ENDPOINT,
  apiKey: process.env.BKM_API_KEY,
});

const { OpenAI } = require("openai");
const client = new OpenAI();
```

使用 ES 模块时，在创建客户端后调用 [`instrumentOpenAI(client)`](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/examples/openai/main.mjs)。更多 `init()` 可选参数见 [扩展配置](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/docs/configuration.md)。Pi、AI SDK 和 LangChain 等框架的事件订阅或回调注册方式见 [各产品接入示例](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/examples/README.md)。

## 0x03 传入会话与用户

在请求入口使用 `traceContext()`，即可把多轮对话按会话聚合，并附带用户 ID 与自定义业务标签。

```js
async function ask(question, sessionId, userId) {
  return sdk.traceContext(
    { sessionId, userId, attributes: { "tenant.id": "bk-cloud" } },
    () => client.chat.completions.create({
      model: "gpt-4o-mini",
      messages: [{ role: "user", content: question }],
    }),
  );
}
```

异步、流式及跨信任边界（`asBaggage: false`）注意事项见 [会话与用户透传](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/docs/configuration.md#0x02-会话与用户透传)。

## 0x04 手动插桩（其他 Agent）

对于未覆盖的框架或原生 HTTP 调用，可在初始化后使用以下函数包装业务方法。以下示例手动包装 OpenAI 调用，需在 `init()` 中设置 `instrumentations: { openai: false }`，避免重复采集。

### a. `agent()` — Agent 入口

记录会话输入输出并向下传递 `sessionId` 与 `userId`。

```js
const runAgent = sdk.agent({ name: "weather_assistant", sessionId: "sess-1", userId: "alice" })(
  (query) => callModel({ messages: [{ role: "user", content: query }] }),
);
```

### b. `llm()` — 大模型调用

支持 OpenAI 兼容响应对象和流式生成器。其他响应格式可通过 `annotate()` 显式补充。

- **非流式响应**：自动提取消息、推理过程、工具调用、响应模型和 ID，以及输入、输出和缓存 Token。
- **流式响应**：逐帧提取最新用量与响应元数据，并计算从请求开始到首个有效输出帧到达的耗时（TTFT）。

```js
const options = { model: "gpt-4o-mini", provider: "openai" };
const callModel = sdk.llm(options)(({ messages }) =>
  client.chat.completions.create({ model: options.model, messages }),
);

const streamModel = sdk.llm(options)(async function* ({ messages }) {
  const stream = await client.chat.completions.create({
    model: options.model, messages, stream: true, stream_options: { include_usage: true },
  });
  yield* stream;
});
```

### c. `tool()` — 工具调用

记录工具入参与返回值，使用模型返回的 `toolCallId` 关联工具请求。

```js
const getWeather = sdk.tool(function getWeather({ city, toolCallId }) {
  return { city, temperature: "26°C" };
});
```

TypeScript 5+ 项目也可以在类方法上使用标准装饰器（需关闭 `experimentalDecorators`）。

```ts
import { tool } from "@blueking/bkm-llm-sdk";

class WeatherService {
  @tool
  getWeather(city: string) {
    return { city, temperature: "26°C" };
  }
}
```

### d. `annotate()` — 自定义补充或覆盖

在函数内调用 `annotate()`，可补充非标准格式的输入输出、自定义标签和会话、用户标识。

```js
const handleRequest = sdk.agent({ name: "custom_agent" })((raw) => {
  const result = raw.toUpperCase();
  sdk.annotate({ inputData: raw, outputData: result, tags: { scene: "qa" } });
  return result;
});
```

`embedding()`、`chain()`、`task()` 用法及完整参数见 [手动插桩参数说明](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/docs/configuration.md#0x03-手动插桩参数说明)。

## 0x05 进阶文档

- [扩展配置](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/docs/configuration.md)：介绍信号分组、会话透传、手动插桩和运行注意事项。
- [各产品接入示例](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/examples/README.md)：包含 8 个天气查询示例和 1 个 Pi Coding Agent 扩展。
- [发布指南](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/sdks/nodejs/bkm-llm-sdk/docs/releasing.md)：说明 npm 授权、版本标签和发布验证方式。
