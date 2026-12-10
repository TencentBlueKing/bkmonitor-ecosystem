# 容器事件说明

## 1. 概述

容器事件记录 Kubernetes 集群运行过程中产生的异常与状态变更。BCS 上报集群内 Pod、Job、Deployment、Node 等资源对象的事件，事件类别为 `k8s_event`。

## 2. 事件字段

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 事件名 | `"FailedMount"` |
| `time` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 数据上报时间（Unix 毫秒） | `1700000000000` |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源标识 | `"kubelet"` |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件内容 | `"MountVolume.SetUp failed for volume "reloader-config" : failed to sync configmap cache: timed out waiting for the condition"` |
| `event.count` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件数 | `1` |
| `dimensions.type` *[2]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件等级 | `"Warning"` |
| `dimensions.bcs_cluster_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 集群 ID | `"BCS-K8S-00000"` |
| `dimensions.host` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 主机 IP | `"node-127-0-0-1"` |
| `dimensions.namespace` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 命名空间 | `"default"` |
| `dimensions.kind` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源类型 | `"Pod"` |
| `dimensions.apiVersion` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | API 版本 | `"v1"` |
| `dimensions.name` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源名称 | `"bk-xxx-webserver-6cc9f4c689-dcwwr"` |
| `dimensions.uid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源标识 | `"e541de1c-45eb-4e8a-85ce-a2761fa6f4f1"` |

**[1] `event_name`**：事件名与资源类型（`dimensions.kind`）相关，各类资源的取值见下文。

**[2] `dimensions.type`**

| 值 | 描述 |
| --- | --- |
| `Normal` | 正常事件 |
| `Warning` | 告警事件 |

按 `dimensions.bcs_cluster_id` + `dimensions.kind` + `dimensions.name` 定位出问题的资源对象。存在 `bcs_cluster_id` 时，`host` 形如 `node-127-0-0-1`，可点击容器监控查看节点详情。

## 3. 各类资源的事件名

### 3.1 Pod

| 值 | 描述 |
| --- | --- |
| `FailedKillPod` | Pod 停止失败 |
| `FailedPostStartHook` | PostStart 回调失败 |
| `FailedPreStopHook` | PreStop 回调失败 |
| `Failed` | 拉取/创建/启动失败 |
| `FailedCreatePodContainer` | 容器创建失败 |
| `Preempting` | 抢占中 |
| `Preempted` | 被抢占 |
| `ExceededGracePeriod` | Pod 指定期限内停止失败 |
| `InspectFailed` | 镜像检查失败 |
| `ErrImageNeverPull` | 设置 Never 拉取策略且无本地镜像 |
| `InvalidEnvironmentVariableNames` | 环境变量名无效 |
| `FailedValidation` | Pod 配置验证失败 |
| `UnexpectedAdmissionError` | Pod 无法被创建 |
| `OOMKilled` | 内存溢出终止 |
| `NetworkNotReady` | 网络未就绪 |
| `NetworkFailed` | Pod 网络接口丢失即将停止 |
| `FailedScheduling` | Pod 调度失败 |
| `Evicted` | Pod 被驱逐 |
| `TopologyAffinityError` | 无满足 Pod 亲和性节点 |
| `FailedCreatePodSandBox` | Pod 沙箱创建失败 |
| `FailedPodSandBoxStatus` | Pod 沙箱状态获取失败 |
| `FailedMount` | 卷挂载失效 |
| `AlreadyMountedVolume` | 卷已挂载 |
| `FailedAttachVolume` | 卷附加失败 |
| `FailedMapVolume` | 卷映射失败 |
| `VolumeResizeFailed` | 卷扩展/缩减失败 |
| `FailedBinding` | 无可用持久卷 |
| `VolumeConditionAbnormal` | 卷状态异常 |
| `FileSystemResizeFailed` | 文件系统扩展/缩减失败 |
| `Unhealthy` | 容器异常 |
| `ProbeWarning` | 健康检查异常 |
| `SysctlForbidden` | 使用禁止的系统调用 |
| `AppArmor` | AppArmor 强制失败 |
| `NoNewPrivs` | NoNewPrivs 无法强制执行 |
| `ProcMount` | ProcMount 无法强制执行 |
| `InvalidNodeInfo` | 节点信息无效 |
| `BackOff` | 容器启动/镜像拉取重试中 |
| `TaintManagerEviction` | 污点驱逐 |
| `Killing` | 容器终止中 |
| `Pulling` | 镜像拉取中 |
| `Pulled` | 镜像拉取 |
| `Created` | 容器创建 |
| `Started` | 容器启动 |
| `Scheduled` | Pod 已调度 |

### 3.2 Job / CronJob

| 值 | 描述 |
| --- | --- |
| `BackoffLimitExceeded` | 退避超限 |
| `SuccessfulCreate` | Pod 创建 |
| `SuccessfulDelete` | Pod 删除 |
| `Completed` | 已完成 |
| `SawCompletedJob` | 已完成（CronJob） |

### 3.3 Deployment

| 值 | 描述 |
| --- | --- |
| `FailedRollover` | 滚动更新失败 |
| `ScalingReplicaSet` | 副本数调整中 |
| `ScaledReplicaSet` | 副本数已调整 |
| `SuccessfulRollover` | 滚动更新成功 |

### 3.4 ReplicaSet

| 值 | 描述 |
| --- | --- |
| `FailedCreate` | Pod 创建失败 |
| `FailedDelete` | Pod 销毁失败 |
| `SuccessfulCreate` | Pod 创建成功 |
| `SuccessfulDelete` | Pod 销毁成功 |

### 3.5 HorizontalPodAutoscaler

| 值 | 描述 |
| --- | --- |
| `FailedGetResourceMetric` | 指标获取失败 |
| `FailedComputeMetricsReplicas` | 副本计算失败 |
| `SelectorRequired` | 依赖选择器 |
| `InvalidSelector` | 选择器转换失败 |
| `FailedGetObjectMetric` | HPA 副本计算失败 |
| `InvalidMetricSourceType` | 未知指标类型 |
| `FailedConvertHPA` | HPA 转换失败 |
| `FailedGetScale` | 规模获取失败 |
| `FailedUpdateStatus` | 状态更新失败 |
| `SuccessfulRescale` | 副本数已调整 |
| `ValidMetricFound` | HPA 副本计算成功 |
| `SucceededGetScale` | 规模获取成功 |

### 3.6 DaemonSet

| 值 | 描述 |
| --- | --- |
| `FailedCreate` | Pod 创建失败 |
| `FailedPlacement` | Pod 部署到节点失败 |
| `FailedDaemonPod` | 异常 Pod 停止失败 |

### 3.7 Node

| 值 | 描述 |
| --- | --- |
| `SystemOOM` | 内存不足 |
| `Rebooted` | 已重启 |
| `KubeletSetupFailed` | kubelet 初始化失败 |
| `EvictionThresholdMet` | 资源压力达到驱逐阈值 |
| `InvalidDiskCapacity` | 磁盘容量无效或不足 |
| `FreeDiskSpaceFailed` | 磁盘可用空间检测失败 |
| `readOnlySysFS` | 磁盘只读 |
| `ContainerGCFailed` | 容器垃圾回收失败 |
| `ImageGCFailed` | 镜像垃圾回收失败 |
| `MissingClusterDNS` | 缺少 ClusterDNS IP 设置 |
| `FailedToCreateRoute` | 网络路由创建失败 |
| `FailedToStartProxierHealthcheck` | 网络代理健康检查失败 |
| `HostNetworkNotSupported` | 主机网络不支持 |
| `HostPortConflict` | 端口冲突 |
| `NilShaper` | 未定义整形器 |
| `NodeNetworkUnavailable` | 节点网络不可用 |
| `VolumeAttachmentStuck` | 卷挂载卡住 |
| `CheckLimitsForResolvConf` | resolv.conf 限制检查失败 |
| `OwnerRefInvalidNamespace` | 命名空间 ownerRef 不存在 |
| `FailedNodeAllocatableEnforcement` | 未能强制实施系统保留的 Cgroup 限制 |
| `KernelDeadlock` | 内核死锁 |
| `DockerHung` | Docker 无响应 |
| `CorruptDockerOverlay2` | Docker overlay2 损坏 |
| `NodeUnderDiskPressure` | 节点存在磁盘压力 |
| `NodeUnderMemoryPressure` | 节点存在内存压力 |
| `NodeUnderPIDPressure` | 节点存在 PID 压力 |
| `NodeNotReady` | 节点未就绪 |
| `NodeNotSchedulable` | 节点不可调度 |
| `NodeHasInsufficientPID` | 节点 PID 不足 |
| `NodeHasInsufficientMemory` | 节点内存不足 |
| `NodeHasInsufficientDisk` | 节点磁盘不足 |
| `NodeReady` | 节点就绪 |
| `NodeSchedulable` | 节点可调度 |
| `NodeHasSufficientMemory` | 节点内存充足 |
| `NodeHasSufficientDisk` | 节点磁盘充足 |
| `NodeHasSufficientPID` | 节点 PID 充足 |

### 3.8 Service

| 值 | 描述 |
| --- | --- |
| `EnsuringLoadBalancer` | 负载均衡器准备中 |
| `EnsuredLoadBalancer` | 负载均衡器已就绪 |
| `DeletingLoadBalancer` | 负载均衡器删除中 |
| `DeletedLoadBalancer` | 负载均衡器已删除 |
| `FailedToCreateLoadBalancer` | 负载均衡器创建失败 |
| `FailedToDeleteLoadBalancer` | 负载均衡器删除失败 |
| `PortConflict` | 端口冲突 |
| `ProtocolNotSupported` | 协议不支持 |
| `FailedToAllocateExternalIP` | 外部 IP 分配失败 |
| `ExternalIPConflict` | 外部 IP 冲突 |
| `NoEndpoints` | 无可用 Endpoints |
| `FailedToUpdateEndpointSlices` | EndpointSlices 更新失败 |
| `CloudProviderRateLimited` | 云提供商 API 限频 |
| `QuotaExceeded` | 云资源配额不足 |
| `SessionAffinityConflict` | 会话亲和性配置冲突 |
| `AllocationFailed` | 资源分配失败 |
| `InvalidExternalName` | ExternalName 格式错误 |
| `ClusterIPNotAllocated` | ClusterIP 未分配 |

### 3.9 Endpoints

| 值 | 描述 |
| --- | --- |
| `FailedToUpdateEndpoint` | Endpoints 更新失败 |
| `FailedToCreateEndpoint` | Endpoints 创建失败 |
| `FailedToDeleteEndpoint` | Endpoints 删除失败 |
| `NoMatchingPods` | 无匹配的 Pod |
| `PortConflict` | 端口冲突 |
| `AddressNotReady` | Pod IP 未就绪 |
| `ResourceExhausted` | 资源不足 |
| `InvalidTopology` | 拓扑约束不满足 |

### 3.10 Ingress

| 值 | 描述 |
| --- | --- |
| `SyncLoadBalancerFailed` | 负载均衡器同步失败 |
| `CreateLoadBalancerFailed` | 负载均衡器创建失败 |
| `UpdateLoadBalancerFailed` | 负载均衡器更新失败 |
| `DeleteLoadBalancerFailed` | 负载均衡器删除失败 |
| `NoServersAvailable` | 无可用后端服务 |
| `BackendNotFound` | 后端服务未找到 |
| `InvalidTLSSecret` | 证书 Secret 无效 |
| `CertificateExpired` | 证书已过期 |
| `MissingTLSSecret` | 证书 Secret 缺失 |
| `PathConflict` | 路径规则冲突 |
| `AddressNotAssigned` | 域名未分配 |
| `InvalidIngressClass` | IngressClass 配置无效 |
| `InvalidHost` | Host 域名格式错误 |
| `InvalidPath` | 路径规则格式错误 |
| `UnsupportedProtocol` | 协议不支持 |
| `FailedToUpdateStatus` | 状态更新失败 |
| `QuotaExceeded` | 云资源配额不足 |
| `NetworkPolicyConflict` | 网络策略冲突 |
