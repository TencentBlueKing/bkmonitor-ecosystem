# 主机事件说明

## 1. 概述

主机系统事件记录主机运行过程中发生的异常。bkmonitorbeat 采集磁盘写满、磁盘只读、OOM 和 CoreDump 文件生成事件，GSE 上报 Agent 心跳丢失和 Ping 不可达事件。在事件检索中选择「主机事件」（`gse_system_event`）即可查看。

## 2. 事件字段

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 事件名 | `"DiskFull"` |
| `time` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 数据上报时间（Unix 毫秒） | `1700000000000` |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件目标 | `"000000000000000a00000000000000000001"` |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件内容 | `"挂载点 /data 磁盘已满"` |
| `event.count` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件数 | `1` |
| `type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件等级 | `"Warning"` |
| `dimensions.bk_biz_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 业务 ID | `"123"` |
| `dimensions.bk_target_ip` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 目标主机 IP | `"192.0.2.10"` |
| `dimensions.ip` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 主机 IP | `"192.0.2.10"` |
| `dimensions.bk_target_cloud_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 目标管控区域 ID | `"0"` |
| `dimensions.bk_cloud_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 管控区域 ID | `"0"` |

**[1] `event_name`**

| 值 | 描述 |
| --- | --- |
| `OOM` | 主机发生 OOM，进程因内存不足被终止 |
| `DiskFull` | 磁盘写满 |
| `DiskReadOnly` | 文件系统只读 |
| `CoreFile` | 进程生成 CoreDump 文件 |
| `AgentLost` | Agent 心跳丢失 |
| `PingUnreachable` | 主机 Ping 不可达 |

## 3. 各类事件的专属字段

### 3.1 OOM

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `dimensions.process` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 进程 | `"worker"` |
| `dimensions.message` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | OOM 详情 | `"total-vm:524288kB, anon-rss:262144kB"` |
| `dimensions.task` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 任务名 | `"worker"` |
| `dimensions.constraint` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | OOM 约束类型 | `"CONSTRAINT_MEMCG"` |
| `dimensions.task_memcg` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 被终止进程所属内存组 | `"/batch/worker"` |
| `dimensions.oom_memcg` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 触发 OOM 的内存组 | `"/batch"` |

**[1] `dimensions.task_memcg`**：父内存组达到内存限制时，内核可能终止子内存组中的进程。例如 `dimensions.oom_memcg=/batch`、`dimensions.task_memcg=/batch/worker`，前者定位触发限制的内存组，后者定位被终止进程所属的内存组。

### 3.2 DiskFull

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `dimensions.disk` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 磁盘挂载点 | `"/data"` |
| `dimensions.file_system` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 文件系统设备 | `"/dev/vdb1"` |
| `dimensions.fstype` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 文件系统类型 | `"ext4"` |

按 `dimensions.disk` 定位写满的挂载点。需要查看写满前的可用空间和使用率走势时，查询同一主机、同一挂载点的磁盘指标。

### 3.3 DiskReadOnly

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `dimensions.fs` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 只读文件系统 | `"tmpfs"` |
| `dimensions.position` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 挂载位置 | `"/sys/fs/cgroup"` |
| `dimensions.type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 只读详情类型 | `"tmpfs"` |

查看原始记录时，用 `dimensions.type` 读取只读事件维度。事件列表的 `type` 列展示事件等级。

### 3.4 CoreFile

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `dimensions.corefile` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | CoreDump 文件路径 | `"/data/core/core.worker"` |
| `dimensions.executable` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 可执行文件名 | `"worker"` |
| `dimensions.executable_path` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 可执行文件路径 | `"/usr/bin/worker"` |
| `dimensions.signal` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 异常信号 | `"SIGFPE"` |

### 3.5 AgentLost

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `dimensions.bk_agent_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | Agent ID | `"000000000000000a00000000000000000001"` |
