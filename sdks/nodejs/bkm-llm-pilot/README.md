# @blueking/bkm-llm-pilot

采集本机 Agent 的会话、模型调用和工具调用，通过 OTLP/HTTP 上报到蓝鲸 APM。创建应用和查看数据见[接入指南](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/js/bkm-llm-pilot/README.md)。

## 0x01 安装

准备 Node.js `22.13+`、npm 和 tar。macOS 和 Linux 还需 Bash 和 curl。安装、查看支持列表和卸载时需要访问 GitHub Releases。

使用运行客户端的系统账户执行以下命令。同一账户下仅支持一套 LoongSuite Pilot。确认对话、代码和工具参数允许上报，并停用同一客户端的旧采集插件。

```shell
npm install -g @blueking/bkm-llm-pilot
bkm-llm-pilot agents
```

如果已有 `~/.loongsuite-pilot/config.json`，`install` 会替换旧服务，将其中明确启用且仍受支持的 Agent 与本次选择合并。旧配置备份在 `~/.loongsuite-pilot/backup-*/`，上报地址和 Token 使用本次输入的值。

将示例地址替换为应用的 OTLP/HTTP 地址，按提示输入 Token。服务启动后，重启所选客户端并发起新对话。

```shell
bkm-llm-pilot install --endpoint https://collector.example.com --agents codex,antigravity
bkm-llm-pilot status
```

## 0x02 支持的 Agent

使用 `--agents` 指定表中的代号。✅ 表示支持采集，❌ 表示暂不支持或尚未验证。客户端和采集服务都在 WSL 中运行时，请查看 Linux 列。

| Agent / 客户端 | `--agents` 代号 | macOS | Linux | Windows |
| --- | --- | :---: | :---: | :---: |
| **WorkBuddy** | [a] **WorkBuddy** 国内版：`workbuddy`<br />[b] **WorkBuddy** 国际版：`workbuddy-ai` | ✅ | ✅ | ✅ |
| **CodeBuddy** | [a] **CodeBuddy IDE** 国内版：`codebuddy-ide`<br />[b] **CodeBuddy IDE** 国际版：`codebuddy-ide-intl` | ✅ | ❌ | ❌ |
| **Codex** | CLI、桌面端、IDE 扩展：`codex` | ✅ | ✅ | ✅ |
| **Claude Code** | CLI：`claude-code` | ✅ | ✅ | ✅ |
| **Cursor** | [a] **Cursor** IDE：`cursor`<br />[b] **Cursor** CLI：`cursor-cli` | ✅ | ✅ | ✅ |
| **Antigravity** | [a] **Antigravity** App、IDE：`antigravity`<br />[b] **Antigravity** CLI：`antigravity-cli` | ✅ | ✅ | ✅ |
| **DeepSeek Harness** | `dsh` | ✅ | ✅ | ✅ |
| **GitHub Copilot** | CLI：`copilot` | ✅ | ✅ | ✅ |
| **OpenCode** | `opencode` | ✅ | ✅ | ✅ |

<details>
<summary>查看更多 Agent</summary>

| Agent / 客户端 | `--agents` 代号 | macOS | Linux | Windows |
| --- | --- | :---: | :---: | :---: |
| **Doubao** | [a] **Doubao** App：`doubao`<br />[b] **Doubao** Work：`doubao-work` | ✅ | ❌ | ✅ |
| **Grok Build** | `grok-build` | ✅ | ✅ | ✅ |
| **Hermes Agent** | `hermes-agent` | ✅ | ✅ | ✅ |
| **Kiro** | CLI：`kiro-cli` | ✅ | ✅ | ❌ |
| **MiMo Code** | `mimo-code` | ✅ | ✅ | ✅ |
| **OpenClaw** | `openclaw` | ✅ | ✅ | ✅ |
| **Pi Coding Agent** | `pi-coding-agent` | ✅ | ✅ | ✅ |
| **Qoder** | [a] **Qoder** IDE、CLI、桌面端：`qoder`<br />[b] **Qoder** 国内版 IDE、CLI、桌面端：`qoder-cn`<br />[c] **Qoder Work**：`qoder-work`<br />[d] **Qoder Work** 国内版：`qoder-work-cn`<br />[e] **Qoder** JetBrains 插件：`qoder-jetbrains` | ✅ | ✅ | [a] Qoder ✅<br />[b] Qoder 国内版 ✅<br />[c] Work ✅<br />[d] Work 国内版 ✅<br />[e] JetBrains ❌ |
| **Qwen** | [a] **Qwen Code** CLI：`qwen-code-cli`<br />[b] **Qwen Work** 国内版：`qwen-work-cn` | ✅ | ✅ | ✅ |
| **TRAE** | [a] **TRAE** 国内版 IDE：`trae-cn`<br />[b] **trae-agent** CLI：`trae-agent` | ✅ | ✅ | ✅ |
| **Wukong** | `wukong` | ✅ | ✅ | ❌ |

- Qoder 的 JetBrains 插件与 IDE 共用采集器，请同时指定 `--agents qoder,qoder-jetbrains`。
- 如果在接入后才安装 `trae-cli`，请重新执行 `install`。

</details>

Cursor 的 IDE 和 CLI 共用 Hook，指定任一代号会同时启用两者。

## 0x03 配置

重新执行 `install` 可更换应用或替换采集范围。多个代号用英文逗号分隔，使用 `--agents all` 可自动发现本机可用的客户端。

也可以将以下内容保存为 `config.json`，执行 `bkm-llm-pilot install --config config.json`。

```json
{
  "endpoint": "https://collector.example.com",
  "agents": ["codex", "antigravity"]
}
```

`endpoint` 可包含 `/v1/traces`。`agents` 可填写代号数组或字符串 `"all"`。省略 `token` 时，从标准输入读取一行 Token，交互输入不回显。采集服务将 Token 明文保存在 `~/.bkm-llm-pilot/config.json` 中。

上报使用 gzip 压缩，通过 `x-bk-token` 请求头传递 Token。默认关闭本地面板、菜单栏和自动更新。

## 0x04 卸载

先卸载采集服务和接入插件，再移除命令行工具。本地配置（含 Token）和日志会保留。

```shell
bkm-llm-pilot uninstall
npm uninstall -g @blueking/bkm-llm-pilot
```
