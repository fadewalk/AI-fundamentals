# 调度与弹性的另一半版图：Koordinator、YuniKorn、KEDA、Cluster Autoscaler 与 Karpenter

讨论 GPU 调度时，Kueue、Volcano、KAI 往往占了大部分版面——它们解决"任务怎么排队、怎么 gang 起来"。但在真实集群里还有两类问题经常被忽略：

- **混部与多租户**：在线服务、离线训练、大数据作业跑在同一批节点上，QoS 怎么分、资源怎么超卖、干扰怎么发现；
- **节点层弹性**：Pending 的 Pod 不是因为没有配额，而是根本没有节点装得下——谁来把节点加上去、加什么规格、空了以后怎么收回。

这一篇把五个常被拿来比较的组件放在一起：Koordinator、Apache YuniKorn 属于调度器/混部侧，KEDA 属于副本弹性侧，Cluster Autoscaler 与 Karpenter 属于节点弹性侧。它们和 Kueue/Volcano/KAI 不是替代关系，很多集群是组合使用的。

---

## Koordinator：在线与离线混部的 QoS 体系 {#koordinator}

> 一句话：阿里云开源的混部调度套件，核心是"把在线服务的空闲资源安全地借给离线任务"。

### 组成

| 组件 | 形态 | 职责 |
| --- | --- | --- |
| `koord-scheduler` | Deployment | 扩展 kube-scheduler 的调度器：QoS 感知、超卖、资源预留、coscheduling、设备调度 |
| `koord-manager` | Deployment | 控制器集合：NodeResourceTopology（NUMA 拓扑）、Pod 迁移、弹性配额等 |
| `koordlet` | DaemonSet | 节点代理：采集容器指标、干扰检测、设置 cgroup 与资源隔离参数 |

### 关键概念

- **QoS 分级**：`LSE`（Latency Sensitive Exclusive，独占核，延迟敏感）、`LS`（Latency Sensitive，可共享）、`BE`（Best Effort，离线任务，用空闲资源）。Pod 通过 `koordinator.sh/qosClass` 标签声明；节点上的 `koordlet` 负责把 QoS 落到 cgroup 隔离上。
- **资源超卖**：节点 `Node` 的 `status.allocatable` 之外，用 `koordinator.sh/batch-cpu` 这类扩展资源表达"可超卖给 BE 的部分"，scheduler 按节点实际负载决定放不放。
- **干扰检测**：`koordlet` 周期性采集在线服务的延迟/CPU 指标，超过阈值时驱逐同节点上的 BE Pod（`BEVictim`/干扰检测策略）。
- **增强调度能力**：coscheduling（多 Pod 成组）、GPU 共享与细粒度拓扑（结合设备调度）、资源预留（Reservation CRD）、`PodMigrationJob` 等。

### 适合谁

机房里在线业务与训练/离线任务必须共用的场景（例如白天推理、夜里训练，或集群利用率长期卡在 30%–40%）。如果集群本身就是纯训练专用、GPU 独占且没有混部诉求，引入 Koordinator 的收益有限，直接用 Kueue/Volcano 排队即可。

---

## Apache YuniKorn：来自大数据世界的队列调度器 {#yunikorn}

> 一句话：把 Hadoop YARN 的层级队列与公平分享语义带进 Kubernetes，适合 Spark/Flink/多租户批处理。

### 组成

- `yunikorn-scheduler`：独立调度器（替换默认 scheduler 的部分职责），负责队列、容量、优先级与抢占；
- `yunikorn-admission-controller`：webhook，给 Pod 打队列与任务信息；
- `yunikorn-web-ui`：队列资源与应用的观测面板。

### 核心语义

- **层级队列**：根队列下挂父队列、叶子队列，每个队列有 `guaranteed`（保底）与 `max`（上限）资源，支持权重与公平分享；租户配额在队列树上统一管理。
- **任务组与 Gang**：同一个应用的多个 Pod 归为一个 Application/TaskGroup，要么一起调度、要么都不调度，避免 Spark Driver 起了 Executor 起不来。
- **优先级与抢占**：高优队列/应用可以抢占低优队列的资源；抢占策略按队列与优先级配置。
- **应用放置规则**：按命名空间、用户、标签把工作负载自动路由到对应队列（placement rules），管理员不用逐个改 YAML。

### 和 Kueue 怎么区分

| | Kueue | YuniKorn |
| --- | --- | --- |
| 定位 | K8s SIG 原生作业排队层，不替换调度器 | 独立调度器，队列语义更接近 YARN |
| 队列 | ClusterQueue / LocalQueue，配额借用与抢占 | 层级队列树，guaranteed/max、公平分享 |
| 典型用户 | 原生 K8s 团队、Kubeflow/JobSet 生态 | Spark/Flink 等大数据平台迁移过来的团队 |
| 上手成本 | 低，和现有 kube-scheduler 共存 | 中，需要理解队列树与调度器替换 |

---

## KEDA：事件驱动的副本伸缩 {#keda}

> 一句话：把"按什么指标扩缩副本"从 HPA 的 CPU/内存扩展到几十种事件源；推理服务流量抖动大，它是比 CPU 阈值更贴近真实负载的弹性入口。

### 组成

- `keda-operator`：监听 `ScaledObject` / `ScaledJob`，负责创建和维护 HPA 对象、伸缩逻辑；
- `keda-metrics-apiserver`：实现外部指标 API（External Metrics），把各种 trigger 转成 HPA 可消费的指标；
- admission webhook：校验、补全 CRD。

### 核心 CRD

```yaml
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: vllm-scaler
  namespace: inference
spec:
  scaleTargetRef:
    name: vllm-deployment
  minReplicaCount: 1
  maxReplicaCount: 8
  pollingInterval: 15
  cooldownPeriod: 300
  triggers:
  - type: prometheus
    metadata:
      serverAddress: http://prometheus.monitoring:9090
      query: sum(vllm:num_requests_waiting)
      threshold: "20"
```

- `ScaledObject` 面向 Deployment/StatefulSet，`ScaledJob` 面向 Job（每个事件起一个任务，适合批量推理/离线处理）；
- `trigger` 内置几十种：`prometheus`、`cpu`、`memory`、`cron`、`kafka`、`rabbitmq`、`postgresql`、`aws-sqs` 等；
- 通过 `TriggerAuthentication` 统一管理凭证；
- 支持 `scaleToZero`（配合 HTTP 附加组件或事件驱动）。

### GPU 推理弹性的现实约束

KEDA 只解决"扩几个副本"，不解决"扩出来的 Pod 有没有卡"：

1. **冷启动**：GPU Pod 要拉镜像、加载权重（几十 GB）、初始化 CUDA 与 KV Cache，常见 1–5 分钟；扩缩指标要能容忍这段延迟，或提前保留 warm pool；
2. **指标选择**：`vllm:num_requests_waiting`、`vllm:kv_cache_usage_perc`、队列长度比 CPU 利用率更贴近饱和点；
3. **缩容抖动**：`cooldownPeriod` 拉长，避免长请求被误杀；
4. **资源供给**：扩出的副本由 Cluster Autoscaler / Karpenter 补节点，二者是上下游关系。

---

## Cluster Autoscaler：调节点组的经典方案 {#cluster-autoscaler}

> 一句话：发现 Pending 的 Pod 时，按节点组（ASG / 托管节点池 / MIG）扩容；节点长期空闲时缩容。

### 工作流程

1. 监听集群中没有被调度成功的 Pod；
2. 对每个节点组模拟：如果加一台节点，这些 Pod 能不能排上去（资源、亲和、污点、拓扑约束）；
3. 选择最合适的节点组调用云 API 扩容（expander：`random`、`most-pods`、`least-waste`、`priority`）；
4. 缩容侧扫描空闲节点：连续一段时间（默认 10 分钟）利用率低于阈值（默认 50%）、其上 Pod 可迁移、不违反 PDB、没有本地存储等，才驱逐并释放节点。

常用参数：

- `--scale-down-utilization-threshold`（默认 `0.5`）
- `--scale-down-unneeded-time`（默认 `10m`）
- `--expander`（扩容决策策略）
- Pod 注解 `cluster-autoscaler.kubernetes.io/safe-to-evict: "false"` 可阻止节点被缩容（Checkpoint 写入中的节点常用）。

### 局限

- 只能"按节点组"扩容：节点组里是什么实例类型就开什么，不能临时从几十种 GPU 规格里挑最便宜的那台；
- GPU 节点组通常很贵，缩容策略又偏保守，容易出现"扩容慢、缩容慢、账单高"；
- 多规格混用要预先建多个节点组并维护优先级。

---

## Karpenter：直接调云 API 开最合适的节点 {#karpenter}

> 一句话：不听节点组的，直接看 Pending Pod 的形状，从云厂商实例目录里算出最贴合、最便宜的机型，立即开一台。

### 核心对象（以 AWS 为例）

| 对象 | 作用 |
| --- | --- |
| `NodePool` | 集群侧约束：允许的实例类型/系列、架构、容量类型、上限、权重、合并策略 |
| `EC2NodeClass`（云厂商模板） | 云侧配置：AMI 选择、子网、安全组、IAM、磁盘、userData |
| `NodeClaim` | 控制器为每个节点创建的申请单，记录实例规格与生命周期 |

### 关键能力

- **Just-in-time provisioning**：无节点组概念，不预建池子；调度约束（`nodeSelector`、`nodeAffinity`、`topologySpreadConstraints`、taints、资源请求）全部参与选型；
- **实例目录感知**：根据 GPU 需求自动筛出匹配的 GPU 机型（AWS 上可用 `karpenter.k8s.aws/instance-gpu-count`、`instance-gpu-manufacturer`、`instance-gpu-name` 等标签筛选）；
- **Consolidation**：定期评估"是否可以用更少/更便宜的节点装下现有 Pod"，支持删除空闲节点、替换节点、整组合并；
- **Drift**：节点配置偏离 NodePool 时自动替换；
- **Expiration**：节点达到 TTL 后滚动替换，避免长期运行漂移。

### Cluster Autoscaler vs Karpenter

| 维度 | Cluster Autoscaler | Karpenter |
| --- | --- | --- |
| 伸缩单位 | 节点组（ASG / 节点池） | 单个节点（直接调云 API） |
| 实例选择 | 组内固定机型，靠多个节点组与 expander | 从全部可用实例里按 Pod 需求与价格自动选 |
| 扩容速度 | 依赖云厂商 ASG 流程，通常数分钟 | 直接创建实例，通常更快 |
| 缩容/整理 | 基于利用率阈值与 unneeded-time | Consolidation + Drift + Expiration，更主动 |
| 云厂商绑定 | 几乎所有云 | 目前以 AWS 最成熟（Azure/其他云有社区实现），跨云支持弱 |
| 适合场景 | 多云、已有成熟节点池、变动平稳 | 单云、GPU 规格多、频繁弹性、成本敏感 |

**组合方式**：KEDA 负责"副本数随负载变化"→ 副本扩出来没有节点装 → Karpenter 负责"补一台规格最贴合的 GPU 节点"→ 没有 Pod 装得下就交给 Kueue/KAI 在队列层等资源或做 gang 调度。四层各管一段，这一整套才构成 GPU 推理服务的弹性闭环。

---

## 相关阅读

- [Kueue + HAMi：Kubernetes 原生的 AI 工作负载管理与 GPU 虚拟化解决方案](03_kueue_hami_integration.md) — 队列层与 GPU 共享；
- [训练为什么需要 Gang 调度](../../03_ai_cluster_ops/04_gpu_scheduling/02_gang_scheduling_for_training.md) — coscheduling 的来龙去脉；
- [推理服务架构设计](../../09_inference_system/reference_design/06-推理服务架构设计.md) — 推理集群容量规划与弹性策略的业务侧上下文。