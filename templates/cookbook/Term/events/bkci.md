# 蓝盾事件说明

## 1. 概述

蓝盾事件记录流水线的执行过程与结果。BKCI 上报流水线和流水线 Stage 的执行事件，事件类别为 `cicd_event`，事件来源为 `BKCI`，事件域为 `CICD`。在事件检索中检索「蓝盾」关键词即可查看对应相关事件。

## 2. 事件字段

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `time` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 数据上报时间（Unix 毫秒） | `1700000000000` |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 事件名 | `"pipeline_status_info"` |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源标识 | `"p-1a2b3c4d5e6f"` |
| `event.count` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件数 | `1` |
| `type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件类型 | `"Warning"` |
| `dimensions.buildId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 构建 ID | `"b-1a2b3c4d5e6f7a8b9c0d"` |
| `dimensions.buildNum` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 构建号 | `1` |
| `dimensions.domain` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件域 | `"CICD"` |
| `dimensions.eventType` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件状态类型 | `"BUILD_END"` |
| `dimensions.executeCount` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 执行次数 | `1` |
| `dimensions.gitRepoUrl` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 仓库地址 | `"https://github.com/xxx/yyy"` |
| `dimensions.gitType` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 仓库类型 | `"GIT"` |
| `dimensions.level` *[2]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线组件层级 | `"PIPELINE"` |
| `dimensions.pipelineId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线 ID | `"p-1a2b3c4d5e6f"` |
| `dimensions.pipelineName` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线名称 | `"daily-build"` |
| `dimensions.projectId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 项目 ID | `"demo-project"` |
| `dimensions.source` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源 | `"BKCI"` |
| `dimensions.trigger` *[3]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 任务类型 | `"MANUAL"` |
| `dimensions.status` *[4]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 任务状态 | `"SUCCEED"` |
| `dimensions.triggerUser` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 任务创建用户 | `"admin"` |
| `dimensions.type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件类型 | `"Normal"` |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件内容 | `"build status for SUCCEED"` |
| `event.extra.duration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 持续时间（毫秒） | `125000` |
| `event.extra.executeDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 执行耗时（毫秒） | `125000` |
| `event.extra.queueDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 排队耗时（毫秒） | `125000` |
| `event.extra.reviewDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 审核耗时（毫秒） | `125000` |
| `event.extra.startTime` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 启动时间（Unix 毫秒） | `1700000000000` |
| `event.extra.systemDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 系统耗时（毫秒） | `125000` |
| `dimensions.agent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 请求来源 | `"BUILDER"` |
| `dimensions.clientIp` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 客户端 IP | `"1.2.3.4"` |
| `dimensions.env` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 环境 | `"test"` |
| `dimensions.fullPath` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 完整路径 | `"https://github.com/xxx/yyy/zzz/xxx.log"` |
| `dimensions.host` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 主机 | `"1.2.3.4"` |
| `dimensions.instance` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 实例 | `"1.2.3.4"` |
| `dimensions.repoName` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 仓库名称 | `"xxx/yyy"` |
| `dimensions.serverIp` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 服务器 IP | `"1.2.3.4"` |
| `dimensions.service` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 服务 | `"1.2.3.4"` |
| `dimensions.sha256` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | SHA256 | `"1234567890"` |
| `dimensions.storage` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 存储 | `"1.2.3.4"` |
| `dimensions.userId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 用户 ID | `"admin"` |
| `event.extra.bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件大小（字节） | `1024` |
| `event.extra.elapsed` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件耗时（毫秒） | `125000` |
| `event.extra.value` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件值 | `1` |

**[1] `event_name`**

| 值 | 描述 |
| --- | --- |
| `pipeline_status_info` | 流水线执行 |
| `pipeline_job_status_info` | 流水线 Job 执行 |
| `pipeline_step_status_info` | 流水线 Stage 执行 |
| `pipeline_stage_status_info` | 流水线 Stage 执行 |

`event_name` 为 `pipeline_status_info` 时上报流水线整体执行状态；为 `pipeline_step_status_info` 时上报单个 Stage 的执行状态，两者字段结构一致。

**[2] `dimensions.level`**

| 值 | 描述 |
| --- | --- |
| `PIPELINE` | 流水线层级事件 |
| `STAGE` | STAGE 层级事件 |
| `JOB` | JOB 层级事件 |
| `AGENT` | 构建机层级事件 |
| `STEP` | STEP 层级事件 |

**[3] `dimensions.trigger`**

| 值 | 描述 |
| --- | --- |
| `TIME_TRIGGER` | 定时 |
| `MANUAL` | 手动 |
| `WEB_HOOK` | 代码变更 |
| `SERVICE` | 第三方启动 |
| `PIPELINE` | 流水线 |
| `REMOTE` | 远程触发 |

**[4] `dimensions.status`**

| 值 | 描述 |
| --- | --- |
| `QUEUE` | 排队 |
| `QUEUE_CACHE` | 排队待处理 |
| `RUNNING` | 运行中 |
| `SUCCEED` | 成功 |
| `FAILED` | 失败 |
| `TERMINATE` | 终止 |
| `QUEUE_TIMEOUT` | 排队超时 |
| `STAGE_SUCCESS` | 阶段性完成 |

按 `dimensions.projectId` + `dimensions.pipelineId` + `dimensions.buildId` 定位一次具体的构建。结合 `dimensions.status` 可筛选失败、终止或排队超时的构建，配合 `dimensions.duration` 分析执行耗时异常。
