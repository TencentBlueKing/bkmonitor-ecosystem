# 蓝盾事件说明

## 1. 概述

蓝盾构建事件记录流水线及其各阶段、作业和步骤的执行过程与结果。
在「事件检索」中选择「蓝盾构建事件数据」查看构建记录。

排查失败步骤时，先查看 `dimensions.stepName` 确认步骤名称，再查看 `dimensions.errorMessage` 了解失败原因。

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
| `dimensions.stepName` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 步骤名称 | `"Build"` |
| `dimensions.errorMessage` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 错误信息 | `"Script command execution failed with exit code(1)。"` |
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
| `event.extra.bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件大小（字节） | `1024` |
| `event.extra.elapsed` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件耗时（毫秒） | `125000` |
| `event.extra.value` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件值 | `1` |

**[1] `event_name`**

| 值 | 描述 |
| --- | --- |
| `pipeline_status_info` | 流水线整体执行状态 |
| `pipeline_stage_status_info` | 阶段（Stage）执行状态 |
| `pipeline_job_status_info` | 作业（Job）或构建机（Agent）状态 |
| `pipeline_step_status_info` | 步骤（Step）执行状态 |

当 `event_name` 为 `pipeline_job_status_info` 时，查看 `dimensions.level` 区分事件对象。`JOB` 表示作业，`AGENT` 表示构建机。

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

## 3. 查看构建结果和耗时

按 `dimensions.projectId`、`dimensions.pipelineId` 和 `dimensions.buildId` 定位构建。
选择 `event_name` 为 `pipeline_status_info` 且 `dimensions.eventType` 为 `BUILD_END` 的记录。

- **构建结果**：查看 `dimensions.status`，例如 `SUCCEED` 表示成功，`FAILED` 表示失败。
- **总耗时**：查看 `event.extra.duration`，单位为毫秒。
- **执行耗时**：查看 `event.extra.executeDuration`，单位为毫秒。
