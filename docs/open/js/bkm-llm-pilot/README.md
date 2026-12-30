# AI Agent 客户端接入

通过 `@blueking/bkm-llm-pilot` 一次接入多个本机 Agent，将会话、模型调用和工具调用上报到蓝鲸应用性能监控（APM）。

## 1. 前置准备

### 1.1 术语介绍

* Traces：<a href="https://opentelemetry.io/docs/concepts/signals/traces/" target="_blank">调用链</a>，表示请求在应用程序的执行路径。
* Metrics：<a href="https://opentelemetry.io/docs/concepts/signals/metrics/" target="_blank">指标</a>，表示对运行服务的测量。
* Logs: <a href="https://opentelemetry.io/docs/concepts/signals/logs/" target="_blank">日志</a>，表示对事件的记录。
* Profiling: <a href="https://grafana.com/docs/pyroscope/latest/introduction/profiling/" target="_blank">性能分析</a>，表示对应用程序运行时资源的持续测量。
* Telemetry Data：观测数据，指代 Traces、Metrics、Logs、Profiling 等。
* APM：蓝鲸观测平台应用性能监控，提供四类观测数据开箱即用的观测能力。
* <a href="https://github.com/TencentBlueKing/bkmonitor-datalink/tree/main/pkg/collector" target="_blank">bk-collector</a>：腾讯蓝鲸的 APM 服务端组件，负责接收 Prometheus、OpenTelemetry、Jaeger、Skywalking 等主流开源组件的观测数据，并对数据进行清洗转发到观测平台链路。

### 1.2 环境要求

请确保本机已安装以下工具。

- <a href="https://nodejs.org/zh-cn/download" target="_blank">Node.js</a> 22.13 或更高版本
- npm 和 tar
- Bash 和 curl（仅 macOS 和 Linux）
- <a href="https://learn.microsoft.com/zh-cn/powershell/scripting/install/install-powershell-on-windows" target="_blank">PowerShell</a> 7.3 或更高版本（仅 Windows）

执行 `install` 和 `agents` 时需要访问 GitHub Releases。`uninstall` 可离线执行，仅在本地卸载脚本缺失或校验失败时重新下载。

## 2. 快速接入

### 2.1 创建应用

参考 <a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/scene-apm/apm_monitor_overview.md" target="_blank">APM 接入流程</a> 创建一个应用，接入指引会基于应用生成相应的上报配置，如下：

![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/1-application-setup.png)

关注接入指引提供的两个配置项：

- `TOKEN`：上报唯一凭证。

- `OTLP_ENDPOINT`：数据上报地址。

有任何问题可企微联系 `BK助手` 协助处理。

### 2.2 安装和配置

```shell
npm install -g @blueking/bkm-llm-pilot

bkm-llm-pilot install --endpoint "http://127.0.0.1:4318" --token "xxx" --service-name "helloworld"

bkm-llm-pilot status
```

| 配置 | 描述 | 备注 |
| --- | --- | --- |
| `--endpoint` | 调用链上报地址 | 国内站点请填写「`http://127.0.0.1:4318`」，<br />其他环境、跨云场景请按页面接入指引填写。 |
| `--token` | 应用 Token | 替换前文提及的应用 `TOKEN` |
| `--service-name` | 服务名（可选） | 请填写为 `helloworld`。<br />默认为 `bkm-llm-pilot-<Agent 类型>`，如 `bkm-llm-pilot-codex`。 |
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

上报成功后，进入蓝鲸监控 APM 对应应用的 **LLM 观测** 页面，按服务名筛选即可查看观测数据：

- Agent 执行线：展示 `invoke_agent`、`chat`（模型调用）与 `execute_tool`（工具执行）的父子链路和耗时分布。
- 输入输出与工具详情：在节点详情中查看标准 `parts` 结构的对话输入输出摘要、工具入参及返回结果。
- Token 与缓存统计：查看单次及会话维度的输入 Token、输出 Token、缓存读写 Token 与推理 Token 用量，并支持按会话 ID 聚合多轮对话。

按上例接入时，选择服务 `helloworld` 即可查看已接入 Agent 的调用链。

## 4. 了解更多

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem" target="_blank">各语言、框架接入代码样例</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-pilot/README.md" target="_blank">LLM Pilot 使用说明</a>，了解配置文件、调整采集范围和卸载方法。
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>，查看蓝鲸 APM 的 OpenTelemetry GenAI 字段说明。