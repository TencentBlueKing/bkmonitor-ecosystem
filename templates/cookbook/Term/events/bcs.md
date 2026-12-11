# 容器事件说明

## 1. 概述

容器事件记录 Kubernetes 集群运行过程中产生的异常与状态变更。`bkmonitor-operator` 从集群 Kubernetes APIServer 采集 Pod、Job、Deployment、Node 等资源对象的事件并上报，每个 BCS 集群独立对应一个事件源（数据标签 `data_label` 为 `k8s_event`），在事件检索中选择对应集群的事件源即可查看。

## 2. 事件字段

按 `dimensions.bcs_cluster_id` + `dimensions.namespace` + `dimensions.kind` + `dimensions.name` 定位出问题的资源对象（`Node` 等集群级资源的 `dimensions.namespace` 为空）。

| 字段 | 状态 | 类型 | 描述 | 备注 |
| --- | --- | --- | --- | --- |
| `event_name` *[1]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件名 | `"FailedMount"` |
| `time` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 数据上报时间（Unix 毫秒） | `1700000000000` |
| `target` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件来源标识 | `"kubelet"` |
| `event.content` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 事件内容 | `"MountVolume.SetUp failed for volume \"reloader-config\" : failed to sync configmap cache: timed out waiting for the condition"` |
| `event.count` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `int` | 事件数 | `1` |
| `dimensions.type` *[2]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `enum` | 事件等级 | 底层类型为 `string`，例如 `"Warning"`。 |
| `dimensions.bk_biz_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 业务 ID | `"123"` |
| `dimensions.bcs_cluster_id` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 集群 ID | `"BCS-K8S-00000"` |
| `dimensions.host` *[3]* | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 节点名称 | `"node-127-0-0-1"` |
| `dimensions.namespace` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 命名空间 | `"default"` |
| `dimensions.kind` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源类型 | `"Pod"` |
| `dimensions.apiVersion` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | API 版本 | `"v1"` |
| `dimensions.name` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源名称 | `"bk-xxx-webserver-6cc9f4c689-dcwwr"` |
| `dimensions.uid` | ![stable](https://img.shields.io/badge/-stable-lightgreen) | `string` | 资源标识 | `"e541de1c-45eb-4e8a-85ce-a2761fa6f4f1"` |
| `dimensions.pod` *[4]* | ![development](https://img.shields.io/badge/-development-blue) | `string` | Pod 名称 | `"bk-xxx-webserver-6cc9f4c689-dcwwr"` |
| `dimensions.job` *[4]* | ![development](https://img.shields.io/badge/-development-blue) | `string` | Job 名称 | `"bcs-blackbox-2decae66"` |
| `dimensions.node` *[4]* | ![development](https://img.shields.io/badge/-development-blue) | `string` | Node 名称 | `"node-127-0-0-1"` |
| `dimensions.deployment` *[4]* | ![development](https://img.shields.io/badge/-development-blue) | `string` | Deployment 名称 | `"bk-xxx-webserver"` |
| `dimensions.<kind>` *[4]* | ![development](https://img.shields.io/badge/-development-blue) | `string` | 其他资源同名维度 | 按小写 `dimensions.kind` 生成，如 `dimensions.service` |

**[1] `event_name`**：对应 Kubernetes Event 的 `reason`，与资源类型（`dimensions.kind`）相关。下表列出各资源类型的常见事件名，实际检索中还可能包含网络插件、控制器或 CRD 自定义的事件名。

| 资源类型（`dimensions.kind`） | 常见事件名 |
| --- | --- |
| `Pod` | `FailedKillPod`（Pod 停止失败）、`FailedPostStartHook`（PostStart 回调失败）、`FailedPreStopHook`（PreStop 回调失败）、`Failed`（拉取/创建/启动失败）、`FailedCreatePodContainer`（容器创建失败）、`Preempting`（抢占中）、`Preempted`（被抢占）、`ExceededGracePeriod`（Pod 指定期限内停止失败）、`InspectFailed`（镜像检查失败）、`ErrImageNeverPull`（设置 Never 拉取策略且无本地镜像）、`InvalidEnvironmentVariableNames`（环境变量名无效）、`FailedValidation`（Pod 配置验证失败）、`UnexpectedAdmissionError`（Pod 无法被创建）、`OOMKilled`（内存溢出终止）、`NetworkNotReady`（网络未就绪）、`NetworkFailed`（Pod 网络接口丢失即将停止）、`FailedScheduling`（Pod 调度失败）、`Evicted`（Pod 被驱逐）、`TopologyAffinityError`（无满足 Pod 亲和性节点）、`FailedCreatePodSandBox`（Pod 沙箱创建失败）、`FailedPodSandBoxStatus`（Pod 沙箱状态获取失败）、`FailedMount`（卷挂载失效）、`AlreadyMountedVolume`（卷已挂载）、`FailedAttachVolume`（卷附加失败）、`FailedMapVolume`（卷映射失败）、`VolumeResizeFailed`（卷扩展/缩减失败）、`FailedBinding`（无可用持久卷）、`VolumeConditionAbnormal`（卷状态异常）、`FileSystemResizeFailed`（文件系统扩展/缩减失败）、`Unhealthy`（容器异常）、`ProbeWarning`（健康检查异常）、`SysctlForbidden`（使用禁止的系统调用）、`AppArmor`（AppArmor 强制失败）、`NoNewPrivs`（NoNewPrivs 无法强制执行）、`ProcMount`（ProcMount 无法强制执行）、`InvalidNodeInfo`（节点信息无效）、`BackOff`（容器启动/镜像拉取重试中）、`TaintManagerEviction`（污点驱逐）、`Killing`（容器终止中）、`Pulling`（镜像拉取中）、`Pulled`（镜像拉取）、`Created`（容器创建）、`Started`（容器启动）、`Scheduled`（Pod 已调度） |
| `Job` | `BackoffLimitExceeded`（退避超限）、`SuccessfulCreate`（Pod 创建）、`SuccessfulDelete`（Pod 删除）、`Completed`（已完成） |
| `CronJob` | `BackoffLimitExceeded`（退避超限）、`SuccessfulCreate`（Pod 创建）、`SuccessfulDelete`（Pod 删除）、`SawCompletedJob`（已完成） |
| `Deployment` | `FailedRollover`（滚动更新失败）、`ScalingReplicaSet`（副本数调整中）、`ScaledReplicaSet`（副本数已调整）、`SuccessfulRollover`（滚动更新成功） |
| `ReplicaSet` | `FailedCreate`（Pod 创建失败）、`FailedDelete`（Pod 销毁失败）、`SuccessfulCreate`（Pod 创建成功）、`SuccessfulDelete`（Pod 销毁成功） |
| `HorizontalPodAutoscaler` | `FailedGetResourceMetric`（指标获取失败）、`FailedComputeMetricsReplicas`（副本计算失败）、`SelectorRequired`（依赖选择器）、`InvalidSelector`（选择器转换失败）、`FailedGetObjectMetric`（HPA 副本计算失败）、`InvalidMetricSourceType`（未知指标类型）、`FailedConvertHPA`（HPA 转换失败）、`FailedGetScale`（规模获取失败）、`FailedUpdateStatus`（状态更新失败）、`SuccessfulRescale`（副本数已调整）、`ValidMetricFound`（HPA 副本计算成功）、`SucceededGetScale`（规模获取成功） |
| `DaemonSet` | `FailedCreate`（Pod 创建失败）、`FailedPlacement`（Pod 部署到节点失败）、`FailedDaemonPod`（异常 Pod 停止失败） |
| `Node` | `SystemOOM`（内存不足）、`Rebooted`（已重启）、`KubeletSetupFailed`（kubelet 初始化失败）、`EvictionThresholdMet`（资源压力达到驱逐阈值）、`InvalidDiskCapacity`（磁盘容量无效或不足）、`FreeDiskSpaceFailed`（磁盘可用空间检测失败）、`readOnlySysFS`（磁盘只读）、`ContainerGCFailed`（容器垃圾回收失败）、`ImageGCFailed`（镜像垃圾回收失败）、`MissingClusterDNS`（缺少 ClusterDNS IP 设置）、`FailedToCreateRoute`（网络路由创建失败）、`FailedToStartProxierHealthcheck`（网络代理健康检查失败）、`HostNetworkNotSupported`（主机网络不支持）、`HostPortConflict`（端口冲突）、`NilShaper`（未定义整形器）、`NodeNetworkUnavailable`（节点网络不可用）、`VolumeAttachmentStuck`（卷挂载卡住）、`CheckLimitsForResolvConf`（resolv.conf 限制检查失败）、`OwnerRefInvalidNamespace`（命名空间 ownerRef 不存在）、`FailedNodeAllocatableEnforcement`（未能强制实施系统保留的 Cgroup 限制）、`KernelDeadlock`（内核死锁）、`DockerHung`（Docker 无响应）、`CorruptDockerOverlay2`（Docker overlay2 损坏）、`NodeUnderDiskPressure`（节点存在磁盘压力）、`NodeUnderMemoryPressure`（节点存在内存压力）、`NodeUnderPIDPressure`（节点存在 PID 压力）、`NodeNotReady`（节点未就绪）、`NodeNotSchedulable`（节点不可调度）、`NodeHasInsufficientPID`（节点 PID 不足）、`NodeHasInsufficientMemory`（节点内存不足）、`NodeHasInsufficientDisk`（节点磁盘不足）、`NodeReady`（节点就绪）、`NodeSchedulable`（节点可调度）、`NodeHasSufficientMemory`（节点内存充足）、`NodeHasSufficientDisk`（节点磁盘充足）、`NodeHasSufficientPID`（节点 PID 充足） |
| `Service` | `EnsuringLoadBalancer`（负载均衡器准备中）、`EnsuredLoadBalancer`（负载均衡器已就绪）、`DeletingLoadBalancer`（负载均衡器删除中）、`DeletedLoadBalancer`（负载均衡器已删除）、`FailedToCreateLoadBalancer`（负载均衡器创建失败）、`FailedToDeleteLoadBalancer`（负载均衡器删除失败）、`PortConflict`（端口冲突）、`ProtocolNotSupported`（协议不支持）、`FailedToAllocateExternalIP`（外部 IP 分配失败）、`ExternalIPConflict`（外部 IP 冲突）、`NoEndpoints`（无可用 Endpoints）、`FailedToUpdateEndpointSlices`（EndpointSlices 更新失败）、`CloudProviderRateLimited`（云提供商 API 限频）、`QuotaExceeded`（云资源配额不足）、`SessionAffinityConflict`（会话亲和性配置冲突）、`AllocationFailed`（资源分配失败）、`InvalidExternalName`（ExternalName 格式错误）、`ClusterIPNotAllocated`（ClusterIP 未分配） |
| `Endpoints` | `FailedToUpdateEndpoint`（Endpoints 更新失败）、`FailedToCreateEndpoint`（Endpoints 创建失败）、`FailedToDeleteEndpoint`（Endpoints 删除失败）、`NoMatchingPods`（无匹配的 Pod）、`PortConflict`（端口冲突）、`AddressNotReady`（Pod IP 未就绪）、`ResourceExhausted`（资源不足）、`InvalidTopology`（拓扑约束不满足） |
| `Ingress` | `SyncLoadBalancerFailed`（负载均衡器同步失败）、`CreateLoadBalancerFailed`（负载均衡器创建失败）、`UpdateLoadBalancerFailed`（负载均衡器更新失败）、`DeleteLoadBalancerFailed`（负载均衡器删除失败）、`NoServersAvailable`（无可用后端服务）、`BackendNotFound`（后端服务未找到）、`InvalidTLSSecret`（证书 Secret 无效）、`CertificateExpired`（证书已过期）、`MissingTLSSecret`（证书 Secret 缺失）、`PathConflict`（路径规则冲突）、`AddressNotAssigned`（域名未分配）、`InvalidIngressClass`（IngressClass 配置无效）、`InvalidHost`（Host 域名格式错误）、`InvalidPath`（路径规则格式错误）、`UnsupportedProtocol`（协议不支持）、`FailedToUpdateStatus`（状态更新失败）、`QuotaExceeded`（云资源配额不足）、`NetworkPolicyConflict`（网络策略冲突） |

**[2] `dimensions.type`**

| 值 | 描述 |
| --- | --- |
| `Normal` | 正常事件 |
| `Warning` | 告警事件 |

若原始事件未上报或取值不在上述范围内，事件检索列表默认展示为 `Default`。

**[3] `dimensions.host`**：记录上报事件所在的节点名称（格式因集群而异，如 `node-127-0-0-1`）。资源尚未调度到节点，或 `Job`、`Deployment` 等控制器产生的事件中该字段可能为空。

**[4] `dimensions.<kind>`**：部分集群会按小写资源类型附加同名维度（如 `dimensions.pod`、`dimensions.job`、`dimensions.node` 等），其值与 `dimensions.name` 一致。
