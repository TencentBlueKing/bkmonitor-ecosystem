# 本机 Agent（LLM Pilot）接入

本指南介绍如何通过 `@blueking/bkm-llm-pilot` 将本机 Agent 的会话、模型调用和工具调用上报到蓝鲸应用性能监控（APM）。一次安装即可接入多个客户端。

## 1. 前置准备

### 1.1 术语介绍

* Traces：<a href="https://opentelemetry.io/docs/concepts/signals/traces/" target="_blank">调用链</a>，表示请求在应用程序的执行路径。
* Metrics：<a href="https://opentelemetry.io/docs/concepts/signals/metrics/" target="_blank">指标</a>，表示对运行服务的测量。
* Logs: <a href="https://opentelemetry.io/docs/concepts/signals/logs/" target="_blank">日志</a>，表示对事件的记录。
* Profiling: <a href="https://grafana.com/docs/pyroscope/latest/introduction/profiling/" target="_blank">性能分析</a>，表示对应用程序运行时资源的持续测量。
* Telemetry Data：观测数据，指代 Traces、Metrics、Logs、Profiling 等。
* APM：蓝鲸观测平台应用性能监控，提供四类观测数据开箱即用的观测能力。
* <a href="https://github.com/TencentBlueKing/bkmonitor-datalink/tree/main/pkg/collector" target="_blank">bk-collector</a>：腾讯蓝鲸的 APM 服务端组件，负责接收 Prometheus、OpenTelemetry、Jaeger、Skywalking 等主流开源组件的观测数据，并对数据进行清洗转发到观测平台链路。

### 1.2 检查运行环境

准备 Node.js `22.13+`、npm 和 tar。安装、查看支持列表和卸载时需要访问 GitHub Releases。

采集内容可能包含对话、代码和工具参数。请确认这些数据允许上报，并停用同一客户端的旧采集插件，避免重复上报。

## 2. 快速接入

### 2.1 创建应用

参考 <a href="https://bk.tencent.com/docs/markdown/ZH/Monitor/3.9/UserGuide/ProductFeatures/scene-apm/apm_monitor_overview.md" target="_blank">APM 接入流程</a> 创建一个应用，接入指引会基于应用生成相应的上报配置，如下：

![](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/images/1-application-setup.png)

关注接入指引提供的两个配置项：

- `TOKEN`：上报唯一凭证。

- `OTLP_ENDPOINT`：数据上报地址。

有任何问题可企微联系 `BK助手` 协助处理。

### 2.2 安装命令行工具

使用运行客户端的系统账户安装，查看当前版本支持的全部 Agent ID。

```shell
npm install -g @blueking/bkm-llm-pilot
bkm-llm-pilot agents
```

### 2.3 选择客户端

以下命令接入 Codex 和 Antigravity 桌面端。将上报地址替换为应用的 OTLP/HTTP 地址，按提示输入 Token。终端不会回显 Token。

```shell
bkm-llm-pilot install --endpoint "http://127.0.0.1:4318" --agents codex,antigravity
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

上报成功后，进入蓝鲸监控 APM 对应应用的 **LLM 观测** 页面，按服务名筛选即可查看观测数据：

- Agent 执行线：展示 `invoke_agent`、`chat`（模型调用）与 `execute_tool`（工具执行）的父子链路和耗时分布。
- 输入输出与工具详情：在节点详情中查看标准 `parts` 结构的对话输入输出摘要、工具入参及返回结果。
- Token 与缓存统计：查看单次及会话维度的输入 Token、输出 Token、缓存读写 Token 与推理 Token 用量，并支持按会话 ID 聚合多轮对话。

上例中，Codex 和 Antigravity 的服务名分别为 `bkm-llm-pilot-codex` 和 `bkm-llm-pilot-antigravity`。可查看的字段取决于客户端提供的会话数据。

## 5. 了解更多

* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem" target="_blank">各语言、框架接入代码样例</a>
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/tree/master/sdks/nodejs/bkm-llm-pilot/README.md" target="_blank">LLM Pilot 使用说明</a>，了解配置文件、调整采集范围和卸载方法。
* <a href="https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/common/ai/agent-llm.md" target="_blank">Agent 与 LLM 通用接入及核心字段</a>，查看蓝鲸 APM 的 OpenTelemetry GenAI 字段说明。