# 天气查询 Agent 示例集

`examples/` 包含 8 个天气查询示例和 1 个 Pi Coding Agent 扩展。天气查询示例共用 [run.mjs](run.mjs)，使用会话 ID `weather-demo` 和用户 ID `alice`，服务名以 `weather-` 开头。示例默认开启正文采集，便于在蓝鲸 APM 中核对对话与工具详情（可通过 `BKM_CAPTURE_CONTENT=false` 关闭）。

| 示例目录 | 框架版本 | 运行命令（在 `examples/` 下） | 核对要点 |
| --- | --- | --- | --- |
| [pi](pi/README.md) | Pi Agent Core 1.x | `node --env-file=.env.local pi/main.mjs` | Agent 下的模型调用与用量 |
| [ai-sdk](ai-sdk/README.md) | Vercel AI SDK 7.x | `node --env-file=.env.local ai-sdk/main.mjs` | 文本生成步骤与模型调用 |
| [langchain](langchain/README.md) | LangChain 1.x | `node --env-file=.env.local langchain/main.mjs` | 模型调用归属于 weather Agent |
| [langgraph](langgraph/README.md) | LangGraph 1.x | `node --env-file=.env.local langgraph/main.mjs` | 图执行与模型调用位于同一条链路 |
| [openai](openai/README.md) | OpenAI 5.x / 6.x | `node --env-file=.env.local openai/main.mjs` | 流式调用的首包耗时与 Token 用量 |
| [anthropic](anthropic/README.md) | Anthropic 1.x | `node --env-file=.env.local anthropic/main.mjs` | 同一次模型调用只记录一次 |
| [gemini](gemini/README.md) | Google Gen AI 3.x | `node --env-file=.env.local gemini/main.mjs` | Gemini 模型名与 Token 用量 |
| [decorators](decorators/README.md) | 其他 Agent（手动插桩） 无框架依赖 | `node --env-file=.env.local decorators/main.mjs` | 1 次模型调用与 1 次工具执行通过 `call-1` 关联 |
| [pi-extension](pi-extension/README.md) | Pi Coding Agent 1.x | `pi -e ./pi-extension/index.ts`（需先设置环境变量） | 交互会话中的模型与工具调用 |

## 0x01 准备环境变量

在 SDK 根目录（`sdks/nodejs/bkm-llm-sdk`）使用 Node.js 22.19+ 安装示例依赖并构建 SDK。Pi 1.x 需要 Node.js 22.19+，AI SDK 7.x 和 Google Gen AI 3.x 需要 Node.js 22+。

```bash
npm ci
npm run build
cd examples
cp .env.example .env.local
```

在 `.env.local` 中填写蓝鲸监控 APM 配置及所选模型的密钥。请勿提交含密钥的文件。

| 环境变量 | 必填 | 说明 |
| --- | --- | --- |
| `BKM_ENDPOINT` | 是 | 蓝鲸 APM 的 OTLP HTTP 上报地址 |
| `BKM_API_KEY` | 是 | 蓝鲸应用 Token，用于设置 `x-bk-token` 请求头 |
| `BKM_CAPTURE_CONTENT` | 否 | 默认 `true`，设为 `false` 关闭正文采集 |
| `OPENAI_API_KEY` | 按示例 | Pi Agent Core、Vercel AI SDK、LangChain、LangGraph 和 OpenAI |
| `OPENAI_BASE_URL` | 否 | 自定义 OpenAI 兼容网关地址（如 DeepSeek 或内部网关） |
| `ANTHROPIC_API_KEY` | 按示例 | Anthropic |
| `GEMINI_API_KEY` | 按示例 | Google Gen AI |
| `LLM_MODEL` | 否 | 覆盖天气查询示例的默认模型名 |

## 0x02 本地运行

在 `examples/` 下进入对应目录运行。以下以 LangChain 为例，命令会加载上一级目录的 `.env.local`。

```bash
cd langchain
node --env-file=../.env.local main.mjs
```

调用真实模型会产生用量。[手动插桩示例](decorators/README.md)使用固定响应，只需蓝鲸配置。[Pi Coding Agent 扩展](pi-extension/README.md)由 Pi CLI 加载，沿用 Pi 的模型配置。
