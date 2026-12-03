# 主机事件说明

## RUM 语义约定

两份文档不重复维护同一套字段规范：一个记录实现现状，一个定义稳定承诺。

<a href="{{docs.events.TelemetryFieldDict}}" target="_blank">「遥测字段字典」</a>对照当前 src/ 列出 SDK 实际产出的 Span 与 Attribute。它回答现在上报了哪些字段；其中可以包含新增、灰度和待废弃字段，不代表这些字段都已形成稳定承诺。

<a href="{{docs.events.rumSemanticConventions}}" target="_blank">「RUM 语义约定」</a>是前后端共同遵循的语义契约。字段经过评审并标记为 Stable 后，才成为对外稳定承诺。本页字段口径与当前浏览器 SDK 实现对齐；后端入库后派生的字段单独标记为 Backend。

如果两份文档对不上，先查「遥测字段字典」确认 SDK 现在上报了什么。代码中出现了某个字段，并不表示它已经稳定；只有在本页标记为 Stable，前后端才需要长期兼容这个字段。

| 状态 | 描述 |
| ------------ | ------------ |
| ![stable](https://img.shields.io/badge/-stable-lightgreen) | 当前 SDK 已上报，保持现状。 |
| ![deprecated](https://img.shields.io/badge/-deprecated-red) | 已上报，但需要废弃。 |
| ![development](https://img.shields.io/badge/-development-blue) | 新补充或字段位置变更。 |
| ![backend](https://img.shields.io/badge/-backend-orange) | 由后端生成，前端不直接上报。 |

原则：

* 浏览器 SDK 只上报原始 RUM Span（OTLP/HTTP JSON Trace），不创建 Metric 或 Log Provider。
* Web Vitals 由 SDK 以 `span_type=vital` 的 Span 上报（`vital.metric` = `cls` / `fcp` / `inp` / `lcp` / `ttfb`）；分位数和跨会话聚合由接收端派生。
* 控制字段规模：只约定当前实现真正使用的字段；未上报字段不要当作采集端契约。

## 协议字段

| 字段 | 状态 | 类型 | 备注 |
| ------------ | ------------ | ------------ | ------------ |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 事件名，如「OOM」「DiskFull」「AgentLost」。 |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 事件内容，如「CPU 告警: 85%」。 |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 事件来源标识，如「127.0.0.1」。 |
| `timestamp` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 毫秒级时间戳，如「16916686860000」。 |
| `dimension` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Map | 维度，k-v 格式，如「module: db, location: guangdong」。 |
| `dimensions.ip` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 事件来源 IP，如「127.0.0.1」。 |
| `dimensions.bk_target_ip` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 事件来源 IP，如「127.0.0.1」。 |
| `dimensions.bk_biz_id` | ![backend](https://img.shields.io/badge/-backend-orange) | Long | 业务 ID，如「1234567890」。 |
| `dimensions.bk_biz_name` | ![backend](https://img.shields.io/badge/-backend-orange) | String | 业务名称，如「test」。 |
| `dimensions.bk_cloud_id` | ![backend](https://img.shields.io/badge/-backend-orange) | Long | 管控区域，如「1234567890」。 |
| `dimensions.bk_target_cloud_id` | ![backend](https://img.shields.io/badge/-backend-orange) | Long | 云 ID，如「1234567890」。 |
| `dimensions.bk_module_id` | ![backend](https://img.shields.io/badge/-backend-orange) | Long | 模块 ID，如「1234567890」。 |
| `dimensions.bk_module_name` | ![backend](https://img.shields.io/badge/-backend-orange) | String | 模块名称，如「test」。 |
| `dimensions.bk_location` | ![backend](https://img.shields.io/badge/-backend-orange) | String | 位置，如「guangdong」。 |
| `dimensions.bk_module_type` | ![development](https://img.shields.io/badge/-development-blue) | String | 模块类型，如「db」。 |
| `dimensions.bk_module_version` | ![development](https://img.shields.io/badge/-development-blue) | String | 模块版本，如「1.0.0」。 |
| `dimensions.bk_module_status` | ![development](https://img.shields.io/badge/-development-blue) | String | 模块状态，如「running」。 |
| `dimensions.bk_module_status_detail` | ![development](https://img.shields.io/badge/-development-blue) | String | 模块状态详情，如「running」。 |

**[1] `event_name`**：

| 值 | 描述 |
| ------------ | ------------ |
| `OOM` | OOM 异常事件告警。 |
| `DiskFull` | 磁盘写满。 |
| `DiskReadOnly` | 磁盘只读。 |
| `CoreFile` | Corefile 产生。 |
| `AgentLost` | Agent 心跳丢失。 |
| `PingUnreachable` | PING 不可达告警。 |

## 事件类型字段

### OOM

| 字段 | 状态 | 类型 | 备注 |
| ------------ | ------------ | ------------ | ------------ |
| `process_name` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 进程名，如「test」。 |
| `process_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程 ID，如「1234567890」。 |
| `process_pid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程 PID，如「1234567890」。 |
| `process_ppid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程 PPID，如「1234567890」。 |
| `process_uid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程 UID，如「1234567890」。 |
| `process_gid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程 GID，如「1234567890」。 |
| `process_user` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 进程用户，如「root」。 |
| `process_group` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 进程组，如「root」。 |
| `process_session` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Integer | 进程会话，如「1234567890」。 |

### AgentLost

| 字段 | 状态 | 类型 | 备注 |
| ------------ | ------------ | ------------ | ------------ |
| `bk_agent_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | Agent ID，如「1234567890」。 |
| `bk_agent_name` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | Agent 名称，如「test」。 |
| `bk_agent_version` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | Agent 版本，如「1.0.0」。 |
| `bk_agent_status` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | Agent 状态，如「running」。 |
| `bk_agent_status_detail` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | Agent 状态详情，如「running」。 |

### DiskFull

| 字段 | 状态 | 类型 | 备注 |
| ------------ | ------------ | ------------ | ------------ |
| `file_system` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统，如「/dev/sda1」。 |
| `file_system_type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统类型，如「ext4」。 |
| `file_system_size` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统大小，如「100GB」。 |
| `file_system_used` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用，如「100GB」。 |
| `file_system_free` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用，如「100GB」。 |
| `file_system_used_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用百分比，如「100%」。 |
| `file_system_free_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用百分比，如「100%」。 |
| `file_system_used_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 文件系统已使用字节数，如「100GB」。 |
| `file_system_free_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 文件系统可用字节数，如「100GB」。 |
| `file_system_used_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用百分比字节数，如「100%」。 |
| `file_system_free_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用百分比字节数，如「100%」。 |
| `fstype` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统类型，如「ext4」。 |
| `fstype_version` | ![development](https://img.shields.io/badge/-development-blue) | String | 文件系统版本，如「1.0.0」。 |
| `fstype_status` | ![development](https://img.shields.io/badge/-development-blue) | String | 文件系统状态，如「running」。 |
| `fstype_status_detail` | ![development](https://img.shields.io/badge/-development-blue) | String | 文件系统状态详情，如「running」。 |
| `fstype_size` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统大小，如「100GB」。 |
| `fstype_used` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用，如「100GB」。 |
| `fstype_free` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用，如「100GB」。 |
| `fstype_used_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用百分比，如「100%」。 |
| `fstype_free_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用百分比，如「100%」。 |
| `fstype_used_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 文件系统已使用字节数，如「100GB」。 |
| `fstype_free_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 文件系统可用字节数，如「100GB」。 |
| `fstype_used_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统已使用百分比字节数，如「100%」。 |
| `fstype_free_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 文件系统可用百分比字节数，如「100%」。 |
| `disk` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘，如「/dev/sda1」。 |
| `disk_type` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘类型，如「ext4」。 |
| `disk_type_version` | ![development](https://img.shields.io/badge/-development-blue) | String | 磁盘版本，如「1.0.0」。 |
| `disk_type_status` | ![development](https://img.shields.io/badge/-development-blue) | String | 磁盘状态，如「running」。 |
| `disk_type_status_detail` | ![development](https://img.shields.io/badge/-development-blue) | String | 磁盘状态详情，如「running」。 |
| `disk_size` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘大小，如「100GB」。 |
| `disk_used` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘已使用，如「100GB」。 |
| `disk_free` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘可用，如「100GB」。 |
| `disk_used_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘已使用百分比，如「100%」。 |
| `disk_free_percent` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘可用百分比，如「100%」。 |
| `disk_used_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 磁盘已使用字节数，如「100GB」。 |
| `disk_free_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | Long | 磁盘可用字节数，如「100GB」。 |
| `disk_used_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘已使用百分比字节数，如「100%」。 |
| `disk_free_percent_bytes` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | String | 磁盘可用百分比字节数，如「100%」。 |
