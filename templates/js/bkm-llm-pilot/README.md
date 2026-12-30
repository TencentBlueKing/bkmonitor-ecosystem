# AI Agent 客户端接入

通过 `@blueking/bkm-llm-pilot` 一次接入多个本机 Agent，将会话、模型调用和工具调用上报到蓝鲸应用性能监控（APM）。

## 1. 前置准备

### 1.1 术语介绍

{{TERM_INTRO}}

### 1.2 环境要求

请确保本机已安装以下工具。

- <a href="https://nodejs.org/zh-cn/download" target="_blank">Node.js</a> 22.13 或更高版本
- npm 和 tar
- Bash 和 curl（仅 macOS 和 Linux）
- <a href="https://learn.microsoft.com/zh-cn/powershell/scripting/install/install-powershell-on-windows" target="_blank">PowerShell</a> 7.3 或更高版本（仅 Windows）

执行 `install` 和 `agents` 时需要访问 GitHub Releases。`uninstall` 可离线执行，仅在本地卸载脚本缺失或校验失败时重新下载。

## 2. 快速接入

### 2.1 创建应用

{{APPLICATION_SET_UP}}

### 2.2 安装和配置

```shell
npm install -g @blueking/bkm-llm-pilot

bkm-llm-pilot install --endpoint "{{access_config.otlp.http_endpoint}}" --token "{{access_config.token}}" --service-name "{{service_name}}"

bkm-llm-pilot status
```

| 配置 | 描述 | 备注 |
| --- | --- | --- |
| `--endpoint` | 调用链上报地址 | 国内站点请填写「`{{access_config.otlp.http_endpoint}}`」，<br />其他环境、跨云场景请按页面接入指引填写。 |
| `--token` | 应用 Token | 替换前文提及的应用 `TOKEN` |
| `--service-name` | 服务名（可选） | 请填写为 `{{service_name}}`。<br />默认为 `bkm-llm-pilot-<Agent 类型>`，如 `bkm-llm-pilot-codex`。 |
| `--agents` | Agent 代号（可选） | 默认为 `all`，自动发现本机已安装的 Agent。<br />多个代号用英文逗号分隔，如 `codex,antigravity`。 |

### 2.3 支持的 Agent

| Agent / 客户端 *[1]* | `--agents` 代号 | macOS | Linux *[2]* | Windows |
| --- | --- | :---: | :---: | :---: |
| **WorkBuddy** | [a] **WorkBuddy** 国内版：`workbuddy`<br />[b] **WorkBuddy** 国际版：`workbuddy-ai` | ✅ | ✅ | ✅ |
| **CodeBuddy** | [a] **CodeBuddy IDE** 国内版：`codebuddy-ide`<br />[b] **CodeBuddy IDE** 国际版：`codebuddy-ide-intl` | ✅ | ❌ | ❌ |
| **Codex** | CLI、桌面端、IDE 扩展：`codex` | ✅ | ✅ | ✅ |
| **Claude Code** | CLI：`claude-code` | ✅ | ✅ | ✅ |
| **Cursor** *[3]* | [a] **Cursor** IDE：`cursor`<br />[b] **Cursor** CLI：`cursor-cli` | ✅ | ✅ | ✅ |
| **Antigravity** | [a] **Antigravity** App、IDE：`antigravity`<br />[b] **Antigravity** CLI：`antigravity-cli` | ✅ | ✅ | ✅ |
| **DeepSeek Harness** | `dsh` | ✅ | ✅ | ✅ |
| **GitHub Copilot** | CLI：`copilot` | ✅ | ✅ | ✅ |
| **OpenCode** | `opencode` | ✅ | ✅ | ✅ |
| **Doubao** | [a] **Doubao** App：`doubao`<br />[b] **Doubao** Work：`doubao-work` | ✅ | ❌ | ✅ |
| **Grok Build** | `grok-build` | ✅ | ✅ | ✅ |
| **Hermes Agent** | `hermes-agent` | ✅ | ✅ | ✅ |
| **Kiro** | CLI：`kiro-cli` | ✅ | ✅ | ❌ |
| **MiMo Code** | `mimo-code` | ✅ | ✅ | ✅ |
| **OpenClaw** | `openclaw` | ✅ | ✅ | ✅ |
| **Pi Coding Agent** | `pi-coding-agent` | ✅ | ✅ | ✅ |
| **Qoder** *[4]* | [a] **Qoder** IDE、CLI、桌面端：`qoder`<br />[b] **Qoder** 国内版 IDE、CLI、桌面端：`qoder-cn`<br />[c] **Qoder Work**：`qoder-work`<br />[d] **Qoder Work** 国内版：`qoder-work-cn`<br />[e] **Qoder** JetBrains 插件：`qoder-jetbrains` | ✅ | ✅ | [a] Qoder ✅<br />[b] Qoder 国内版 ✅<br />[c] Work ✅<br />[d] Work 国内版 ✅<br />[e] JetBrains ❌ |
| **Qwen** | [a] **Qwen Code** CLI：`qwen-code-cli`<br />[b] **Qwen Work** 国内版：`qwen-work-cn` | ✅ | ✅ | ✅ |
| **TRAE** *[5]* | [a] **TRAE** 国内版 IDE：`trae-cn`<br />[b] **trae-agent** CLI：`trae-agent` | ✅ | ✅ | ✅ |
| **Wukong** | `wukong` | ✅ | ✅ | ❌ |

- *[1] 可用 `--agents` 指定表中的代号。✅ 表示支持采集，❌ 表示暂不支持或尚未验证。*
- *[2] 客户端和采集服务都在 WSL 中运行时，请查看 Linux 列。*
- *[3] 指定任一代号即可同时接入 Cursor IDE 和 CLI。*
- *[4] 接入 Qoder 的 JetBrains 插件时，请同时指定 `--agents qoder,qoder-jetbrains`。*
- *[5] 如果在接入后才安装 `trae-cli`，请重新执行 `install`。*

## 3. 验证上报

重启所选客户端，按提示确认 Hook 或插件权限，然后发起一次新对话，例如“查看当前工作目录”。

{{VIEW_LLM_DATA}}

按上例接入时，选择服务 `{{service_name}}` 即可查看已接入 Agent 的调用链。

## 4. 了解更多

{{LEARN_MORE}}
* <a href="{{ECOSYSTEM_CODE_ROOT_URL}}/sdks/nodejs/bkm-llm-pilot/README.md" target="_blank">LLM Pilot 使用说明</a>，了解配置文件、调整采集范围和卸载方法。
* <a href="{{REFER_AGENT_LLM_URL}}" target="_blank">Agent 与 LLM 通用接入及核心字段</a>，查看蓝鲸 APM 的 OpenTelemetry GenAI 字段说明。
