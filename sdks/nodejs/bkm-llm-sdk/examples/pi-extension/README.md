# Pi Coding Agent 示例

通过 `instrumentPi(pi, "pi-coding-agent")` 订阅 Pi 的会话事件，在 `session_shutdown` 时取消订阅并关闭 SDK。

## 启动

1. 使用 Node.js 22.19+，按 [环境准备说明](../README.md#0x01-准备环境变量) 构建 SDK，确认 Pi CLI 已配置模型和凭据。
2. 在当前终端设置 `BKM_ENDPOINT` 和 `BKM_API_KEY` 环境变量。Pi CLI 启动命令不会自动加载示例的 `.env.local`。
3. 在当前目录加载 [扩展入口](index.ts)。

```bash
pi -e ./index.ts
```

在 Pi 中发起一次对话，退出会话后在蓝鲸 APM 中查看服务 `pi-coding-agent` 的模型调用。如对话触发了工具执行，可同时核对工具调用。
