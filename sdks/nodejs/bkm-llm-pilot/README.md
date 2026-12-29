# @blueking/bkm-llm-pilot

使用 [LoongSuite Pilot](https://github.com/alibaba/loongsuite-pilot/releases/tag/v1.25.1) 采集本机 Agent 会话，通过 OTLP/HTTP 上报到蓝鲸 APM。一个安装命令可以接入多个 Agent。

## 0x01 安装

准备 Node.js 22.13+、npm 和蓝鲸 APM 应用的上报地址、Token。迁移前先停用同一 Agent 的旧采集插件，避免重复上报。安装和卸载需要访问 GitHub Releases。

在本目录打包并安装命令行工具，将下方地址换成应用的 OTLP/HTTP 地址，按需选择 Agent。

```bash
npm pack
npm install -g ./blueking-bkm-llm-pilot-0.1.0.tgz
bkm-llm-pilot install --endpoint https://collector.example.com --agents codex,cursor,dsh,hermes-agent,antigravity
```

按提示输入 Token，终端不会回显。自动化安装可通过标准输入传入一行 Token。地址可以包含 `/v1/traces`。重新执行安装命令可更换应用或调整采集范围，`--agents` 每次都传入完整列表。

| 客户端 | Agent ID | 接入方式 |
| --- | --- | --- |
| Codex | `codex` | 读取会话记录，桌面端首次使用时需信任 Hook |
| Cursor | `cursor` | 桌面端和 CLI 共用 Hook，同时启用 |
| DeepSeek Harness | `dsh` | 加载 Pilot 插件 |
| Hermes Agent | `hermes-agent` | 通过 Hermes CLI 启用插件 |
| Antigravity | `antigravity` | 读取本地会话数据库和对话记录 |

安装器使用当前用户的 `~/.loongsuite-pilot/config.json`，其中包含明文 Token。已有独立 Pilot 配置时会停止安装。采集内容可能包含对话和工具参数，请确认所选 Agent 的数据允许上报。

## 0x02 验证

重新打开终端，执行 `loongsuite-pilot status` 确认服务运行。重启所选客户端并完成一次新对话，在蓝鲸 APM 中按服务名查询 Trace，例如 `bkm-llm-pilot-codex`。Hermes 对应的服务名为 `bkm-llm-pilot-hermes`。

默认启用 `collectTrace` 和 `collectLog`，关闭本地面板、菜单栏和自动更新。Trace 使用 gzip 压缩，Token 通过 `x-bk-token` 请求头发送。`collectLog` 控制 Pilot 的 SLS 日志导出，本工具仅配置蓝鲸 Trace 目的地。

## 0x03 卸载

先卸载 Pilot 服务和接入插件，再移除命令行工具。Pilot 会保留本地配置（含 Token）和日志。

```bash
bkm-llm-pilot uninstall
npm uninstall -g @blueking/bkm-llm-pilot
```
