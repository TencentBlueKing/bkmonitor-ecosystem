# 蓝盾事件说明

## 1. 概述

蓝盾事件记录流水线的执行过程与结果。BKCI 上报流水线和流水线 Stage 的执行事件，事件类别为 `cicd_event`，事件来源为 `BKCI`，事件域为 `CICD`。在事件检索中检索「蓝盾」关键词即可查看对应相关事件。

## 2. 事件字段

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 事件名 | `"pipeline_status_info"` |
| `time` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 数据上报时间（Unix 毫秒） | `1700000000000` |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源标识 | `"p-1a2b3c4d5e6f"` |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件内容 | `"流水线执行"` |
| `event.count` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件数 | `1` |
| `type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件类型 | `"Warning"` |
| `event.extra.duration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 持续时间（毫秒） | `125000` |
| `event.extra.queueDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 排队时间（毫秒） | `125000` |
| `event.extra.reviewDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 审核时间（毫秒） | `125000` |
| `event.extra.executeDuration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 执行时间（毫秒） | `125000` |
| `event.extra.startTime` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 启动时间（Unix 毫秒） | `1700000000000` |
| `event.extra.endTime` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件结束时间（Unix 毫秒） | `1700000000000` |
| `event.extra.elapsed` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件耗时（毫秒） | `125000` |
| `event.extra.rate` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `float` | 事件速率 | `1.0` |
| `event.extra.bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件大小（字节） | `1024` |
| `dimensions.domain` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件域 | `"CICD"` |
| `dimensions.source` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源 | `"BKCI"` |
| `dimensions.level` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线组件层级 | `"PIPELINE"` |
| `dimensions.projectId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 项目 ID | `"demo-project"` |
| `dimensions.pipelineId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线 ID | `"p-1a2b3c4d5e6f"` |
| `dimensions.pipelineName` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 流水线名称 | `"daily-build"` |
| `dimensions.buildId` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 构建 ID | `"b-1a2b3c4d5e6f7a8b9c0d"` |
| `dimensions.trigger` *[2]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 任务类型 | `"MANUAL"` |
| `dimensions.triggerUser` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 任务创建用户 | `"admin"` |
| `dimensions.status` *[3]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 任务状态 | `"FAILED"` |
| `dimensions.duration` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 执行耗时（毫秒） | `125000` |
| `dimensions.startTime` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 启动时间（Unix 毫秒） | `1700000000000` |

**[1] `event_name`**

| 值 | 描述 |
| --- | --- |
| `pipeline_status_info` | 流水线执行 |
| `pipeline_step_status_info` | 流水线 Stage 执行 |

`event_name` 为 `pipeline_status_info` 时上报流水线整体执行状态；为 `pipeline_step_status_info` 时上报单个 Stage 的执行状态，两者字段结构一致。

**[2] `dimensions.trigger`**

| 值 | 描述 |
| --- | --- |
| `TIME_TRIGGER` | 定时 |
| `MANUAL` | 手动 |
| `WEB_HOOK` | 代码变更 |
| `SERVICE` | 第三方启动 |
| `PIPELINE` | 流水线 |
| `REMOTE` | 远程触发 |

**[3] `dimensions.status`**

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
