# 本机 Agent（LLM Pilot）接入

本指南介绍如何通过 `@blueking/bkm-llm-pilot` 将本机 Agent 的会话、模型调用和工具调用上报到蓝鲸应用性能监控（APM）。一次安装即可接入多个客户端。

## 1. 前置准备

### 1.1 术语介绍

{{TERM_INTRO}}

### 1.2 检查运行环境

准备 Node.js `22.13+`、npm 和 tar。安装、查看支持列表和卸载时需要访问 GitHub Releases。

采集内容可能包含对话、代码和工具参数。请确认这些数据允许上报，并停用同一客户端的旧采集插件，避免重复上报。

## 2. 快速接入

### 2.1 创建应用

{{APPLICATION_SET_UP}}

### 2.2 安装命令行工具

使用运行客户端的系统账户安装，查看当前版本支持的全部 Agent ID。

```shell
npm install -g @blueking/bkm-llm-pilot
bkm-llm-pilot agents
```

### 2.3 选择客户端

以下命令接入 Codex 和 Antigravity 桌面端。将上报地址替换为应用的 OTLP/HTTP 地址，按提示输入 Token。终端不会回显 Token。

```shell
bkm-llm-pilot install --endpoint "{{access_config.otlp.http_endpoint}}" --agents codex,antigravity
```

## 3. 调整采集范围

重新执行安装命令时，`--agents` 会替换上一次的选择。多个 ID 用英文逗号分隔，完整列表以 `bkm-llm-pilot agents` 的输出为准。

| 接入场景 | 参数示例 | 说明 |
| --- | --- | --- |
| 按需选择 | `--agents claude-code,opencode` | 仅采集 Claude Code 和 OpenCode。 |
| 区分桌面端和命令行 | `--agents antigravity-cli` | 仅采集 Antigravity 命令行，桌面端使用 `antigravity`。 |
| 共用 Hook | `--agents cursor` | Cursor 桌面端和命令行同时启用，指定 `cursor-cli` 效果相同。 |
| 自动发现 | `--agents all` | 接入当前及后续安装的所有受支持客户端。 |

## 4. 快速体验

### 4.1 发起新对话

执行 `bkm-llm-pilot status` 确认采集服务正在运行。重启所选客户端，按提示确认 Hook 或插件权限，然后发起一次新对话，例如“查看当前工作目录”。

### 4.2 查看数据

{{VIEW_LLM_DATA}}

上例中，Codex 和 Antigravity 的服务名分别为 `bkm-llm-pilot-codex` 和 `bkm-llm-pilot-antigravity`。可查看的字段取决于客户端提供的会话数据。

## 5. 了解更多

{{LEARN_MORE}}
* <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-pilot/README.md" target="_blank">LLM Pilot 使用说明</a>，了解配置文件、调整采集范围和卸载方法。
* <a href="{{REFER_AGENT_LLM_URL}}" target="_blank">Agent 与 LLM 通用接入及核心字段</a>，查看蓝鲸 APM 的 OpenTelemetry GenAI 字段说明。
