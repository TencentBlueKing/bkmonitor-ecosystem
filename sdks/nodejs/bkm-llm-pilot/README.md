# @blueking/bkm-llm-pilot

采集本机 Agent 的会话、模型调用和工具调用，通过 OTLP/HTTP 上报到蓝鲸 APM。创建应用和查看数据见[接入指南](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/js/bkm-llm-pilot/README.md)。

## 0x01 安装

请确保本机已安装以下工具。

- [Node.js](https://nodejs.org/zh-cn/download) 22.13 或更高版本
- npm 和 tar
- Bash 和 curl（仅 macOS 和 Linux）
- [PowerShell](https://learn.microsoft.com/zh-cn/powershell/scripting/install/install-powershell-on-windows) 7.3 或更高版本（仅 Windows）

执行 `install` 和 `agents` 时需要访问 GitHub Releases。`uninstall` 可离线执行，仅在本地卸载脚本缺失或校验失败时重新下载。

```shell
npm install -g @blueking/bkm-llm-pilot

bkm-llm-pilot install --endpoint "<OTLP_ENDPOINT>" --token "<TOKEN>" --service-name "coding-assistant"

bkm-llm-pilot status
```

| 配置 | 描述 | 备注 |
| --- | --- | --- |
| `--endpoint` | 调用链上报地址 | 国内站点请填写「`<OTLP_ENDPOINT>`」，<br />其他环境、跨云场景请按页面接入指引填写。 |
| `--token` | 应用 Token | 替换前文提及的应用 `TOKEN` |
| `--service-name` | 服务名（可选） | 请填写为 `coding-assistant`。<br />默认为 `bkm-llm-pilot-<Agent 类型>`，如 `bkm-llm-pilot-codex`。 |
| `--agents` | Agent 代号（可选） | 默认为 `all`，自动发现本机已安装的 Agent。<br />多个代号用英文逗号分隔，如 `codex,antigravity`。 |

## 0x02 支持的 Agent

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

## 0x03 使用配置文件

将以下内容保存为 `config.json`，执行 `bkm-llm-pilot install --config config.json`。

```json
{
  "endpoint": "<OTLP_ENDPOINT>",
  "token": "<TOKEN>",
  "serviceName": "coding-assistant",
  "agents": ["codex", "antigravity"]
}
```

`--config` 与命令行安装参数互斥。省略 `token` 时从标准输入读取，交互输入不回显。

上报使用 gzip 压缩，通过 `x-bk-token` 请求头传递 Token。默认关闭本地面板、菜单栏和自动更新。

## 0x04 卸载

先卸载采集服务和接入插件，再移除命令行工具。本地配置（含 Token）和日志会保留。

```shell
bkm-llm-pilot uninstall
npm uninstall -g @blueking/bkm-llm-pilot
```
