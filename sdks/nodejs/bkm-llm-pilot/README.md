# @blueking/bkm-llm-pilot

采集本机 Agent 的会话、模型调用和工具调用，通过 OTLP/HTTP 上报到蓝鲸 APM。创建应用和查看数据见[接入指南](https://github.com/TencentBlueKing/bkmonitor-ecosystem/blob/master/docs/open/js/bkm-llm-pilot/README.md)。

## 0x01 安装

准备 Node.js `22.13+`、npm 和 tar。安装、查看支持列表和卸载需要访问 GitHub Releases。使用运行客户端的系统账户执行以下命令。

```shell
npm install -g @blueking/bkm-llm-pilot
bkm-llm-pilot agents
```

从列表中选择 Agent ID。确认对话、代码和工具参数允许上报，并停用同一客户端的旧采集插件。将示例地址替换为应用的 OTLP/HTTP 地址，按提示输入 Token。

```shell
bkm-llm-pilot install --endpoint https://collector.example.com --agents codex,antigravity
bkm-llm-pilot status
```

重启所选客户端并发起新对话。在蓝鲸 APM 的 **LLM 观测** 页面按服务名查询，例如 `bkm-llm-pilot-codex`。

## 0x02 配置

重新执行 `install` 可以更换应用或调整采集范围。每次传入完整的 Agent ID 列表，多个 ID 用英文逗号分隔。指定 `--agents all` 会自动接入当前及后续安装的所有受支持客户端。

也可以将以下内容保存为 `config.json`，执行 `bkm-llm-pilot install --config config.json`。

```json
{
  "endpoint": "https://collector.example.com",
  "agents": ["codex", "antigravity"]
}
```

`endpoint` 可包含 `/v1/traces`。`agents` 可填写 ID 数组或字符串 `"all"`。可选字段 `token` 省略时，从标准输入读取一行 Token，交互输入不回显。采集服务在本地保存明文 Token。

上报默认使用 gzip 压缩，通过 `x-bk-token` 请求头传递 Token。默认关闭本地面板、菜单栏和自动更新。

## 0x03 卸载

先卸载采集服务和接入插件，再移除命令行工具。本地配置（含 Token）和日志会保留。

```shell
bkm-llm-pilot uninstall
npm uninstall -g @blueking/bkm-llm-pilot
```
