# 本机 Agent（LLM Pilot）接入

通过 `@blueking/bkm-llm-pilot` 一次接入多个本机 Agent，将会话、模型调用和工具调用上报到蓝鲸应用性能监控（APM）。

## 1. 前置准备

### 1.1 支持的 Agent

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

### 1.2 检查运行环境

准备 Node.js `22.13+`、npm 和 tar。macOS 和 Linux 还需 Bash 和 curl。安装、查看支持列表和卸载时需要访问 GitHub Releases。

同一系统账户下仅支持一套 LoongSuite Pilot。采集内容可能包含对话、代码和工具参数。请确认这些数据允许上报，并停用同一客户端的旧采集插件，避免重复上报。

## 2. 快速接入

### 2.1 创建应用

参考 <a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/scene-apm/apm_monitor_overview.md" target="_blank">APM 接入流程</a> 创建一个应用，接入指引会基于应用生成相应的上报配置，如下：

![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/1-application-setup.png)

关注接入指引提供的两个配置项：

- `TOKEN`：上报唯一凭证。

- `OTLP_ENDPOINT`：数据上报地址。

有任何问题可企微联系 `BK助手` 协助处理。

### 2.2 安装和配置

如果已有 `~/.loongsuite-pilot/config.json`，`install` 会替换旧服务，将其中明确启用且仍受支持的 Agent 与本次选择合并。旧配置备份在 `~/.loongsuite-pilot/backup-*/`，上报地址和 Token 使用本次输入的值。

请用运行客户端的系统账户执行以下命令，接入 Codex 和 Antigravity 桌面端。将示例地址替换为应用的 OTLP/HTTP 地址，按提示输入 Token。

```shell
npm install -g @blueking/bkm-llm-pilot
bkm-llm-pilot install --endpoint "http://127.0.0.1:4318" --agents codex,antigravity
bkm-llm-pilot status
```

配置保存在 `~/.bkm-llm-pilot/config.json`，其中包含明文 Token。重新执行 `install` 会替换上次的选择。多个代号用英文逗号分隔，使用 `--agents all` 可自动发现本机可用的客户端。

## 3. 验证上报

重启所选客户端，按提示确认 Hook 或插件权限，然后发起一次新对话，例如“查看当前工作目录”。

上报成功后，进入蓝鲸监控 APM 对应应用的 **LLM 观测** 页面，按服务名筛选即可查看观测数据：

- Agent 执行线：展示 `invoke_agent`、`chat`（模型调用）与 `execute_tool`（工具执行）的父子链路和耗时分布。
- 输入输出与工具详情：在节点详情中查看标准 `parts` 结构的对话输入输出摘要、工具入参及返回结果。
- Token 与缓存统计：查看单次及会话维度的输入 Token、输出 Token、缓存读写 Token 与推理 Token 用量，并支持按会话 ID 聚合多轮对话。

上例中，Codex 和 Antigravity 的服务名分别为 `bkm-llm-pilot-codex` 和 `bkm-llm-pilot-antigravity`。可查看的字段取决于客户端提供的会话数据。

## 4. 了解更多

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem" target="_blank">各语言、框架接入代码样例</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-pilot/README.md" target="_blank">LLM Pilot 使用说明</a>，了解配置文件、调整采集范围和卸载方法。
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>，查看蓝鲸 APM 的 OpenTelemetry GenAI 字段说明。