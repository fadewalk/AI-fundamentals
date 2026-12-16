# 多集群与平台化交付：Karmada 与 KAITO

前面几篇讨论的都是"单个集群里怎么把 GPU 用起来"。到了平台层，还会遇到两类完全不同的需求：

- **多集群**：单集群 GPU 配额不够、业务要按地域就近服务、需要跨机房容灾——一个 `kubectl` 怎么管 N 个集群、工作负载怎么按策略分发？这是 **Karmada** 的问题；
- **平台化交付**：用户只写"我要跑 `phi-4-mini-instruct`"，平台负责估显存、选机型、开 GPU 节点、配 vLLM 并行参数、接路由与弹性——这是 **KAITO** 的问题。

它们都在 L7 平台层，但解决的问题不在一个维度上。

---

## Karmada：多集群调度与容灾 {#karmada}

> 一句话：CNCF 孵化的多集群编排系统——把成员集群注册进 Karmada 控制面，用户在控制面提交原生 K8s 资源，用 `PropagationPolicy` 决定"发到哪些集群、副本怎么分、某集群挂了怎么迁"。

### 架构

Karmada 不复用某一个成员集群的控制面，而是自己起一套控制面：

| 组件 | 职责 |
| --- | --- |
| `karmada-apiserver`（及聚合 apiserver） | 控制面入口，提供原生 API + Karmada CRD |
| `karmada-controller-manager` | 监听资源与策略，派生 `ResourceBinding` / `Work`，同步到成员集群 |
| `karmada-scheduler` | 按策略为工作负载选择目标集群（含多集群调度与重调度） |
| `karmada-webhook` | 校验与默认值 |
| `karmada-agent`（pull 模式） | 在无法被控制面直连的集群里反向拉取 Work |

成员集群接入有两种模式：**push**（控制面持有成员集群 kubeconfig，直连下发）与 **pull**（成员集群装 agent，主动拉取，适合跨云/边缘）。

### 核心对象与流程

1. 用户向 Karmada 控制面提交 Deployment / Service / 自定义资源（和单集群写法一样）；
2. `PropagationPolicy`（命名空间级）或 `ClusterPropagationPolicy`（集群级）通过 `resourceSelectors` 选中资源，在 `placement` 里声明：
   - `clusterAffinity`：候选集群（按名字、标签、区域）；
   - `spreadConstraints`：按 `cluster` / `region` / `zone` 等字段打散，设置 `minGroups` / `maxGroups`；
   - `replicaScheduling`：`Duplicated`（每个候选集群各跑一份全量副本）或 `Divided`（把总副本按权重/动态切分到多个集群）；
3. 控制器为每个资源生成 `ResourceBinding`（集群级资源为 `ClusterResourceBinding`），调度器选出目标集群并写入 `spec.clusters`，再生成 `Work` 下发到成员集群；
4. `OverridePolicy` 可以按集群覆盖差异（镜像仓库、副本数、环境变量、启动参数）——例如上海集群用 A100 池、深圳集群用 H100 池；
5. 容灾：成员集群失联被标记为不可用（taint）时，开启 failover 的资源会按策略迁移到备选集群。

### 示例

```yaml
apiVersion: policy.karmada.io/v1alpha1
kind: PropagationPolicy
metadata:
  name: vllm-propagation
  namespace: inference
spec:
  resourceSelectors:
  - apiVersion: apps/v1
    kind: Deployment
    name: vllm
  placement:
    clusterAffinity:
      clusterNames: [shanghai-a, shanghai-b]
    spreadConstraints:
    - spreadByField: cluster
      maxGroups: 2
      minGroups: 1
    replicaScheduling:
      replicaSchedulingType: Divided
      replicaDivisionPreference: Weighted
      weightPreference:
        staticWeightList:
        - targetCluster:
            clusterNames: [shanghai-a]
          weight: 7
        - targetCluster:
            clusterNames: [shanghai-b]
          weight: 3
```

### 在 AI Infra 里怎么用、哪里不够

- **典型用法**：多地域推理就近接入（入口按地域把请求分到不同集群的 Ingress/网关）；训练任务放到电价/卡型更合适的集群；A 集群 GPU 不够时把无状态推理副本分到 B 集群；
- **它不提供的**：跨集群 Pod 网络、跨集群存储、跨集群 gang 调度。推理服务多发几个副本没问题，但一个需要 64 卡成组启动的训练作业跨两个集群跑，Karmada 本身做不到；
- **数据与模型分发**：多集群的镜像/权重分发要先准备好（镜像同步、对象存储跨区复制、或每集群本地模型缓存），否则分发过去也是拉取失败；
- **常见坑**：成员集群版本差异导致 API 不兼容；`OverridePolicy` 改了副本数又和 `replicaScheduling` 冲突；没有配 failover 容灾，主集群挂了副本不会自动迁走。

---

## KAITO：把"部署一个开源模型"做成一条声明 {#kaito}

> 一句话：Microsoft 开源的 Kubernetes AI Toolchain Operator——用户只写模型名（`preset`）与 GPU 机型，控制器自动估算显存、调 Karpenter 开 GPU 节点、配 vLLM 的并行参数与路由，实现"一条 YAML 部署一个 LLM"。

### 核心对象

| 对象 | 作用 |
| --- | --- |
| `Workspace` | 基础单元：声明资源（机型或指定节点）与推理/微调配置（preset 模型名），控制器据此拉起节点 + vLLM 工作负载 |
| `InferenceSet` | 同一个模型的多个 Workspace 副本集合，配合 KEDA 按 vLLM 指标自动扩缩 |
| `InferencePool` | 为 InferenceSet 创建 Gateway API Inference Extension 的 `InferencePool` + EPP，实现 KV 缓存感知路由 |
| `RAGEngine` | 可选：把 LLM 端点、embedding 服务、向量库组合成 RAG 服务 |

### Workspace 示例

```yaml
apiVersion: kaito.sh/v1beta1
kind: Workspace
metadata:
  name: workspace-phi-4-mini
  namespace: llm
spec:
  resource:
    instanceType: Standard_NC24ads_A100_v4
    labelSelector:
      matchLabels:
        apps: phi-4-mini
  inference:
    preset:
      name: phi-4-mini-instruct
```

控制器会做的事：

1. 根据模型元数据估算显存需求与 GPU 数量（含张量/流水/数据并行的组合）；
2. 通过 Karpenter 的 `NodePool`/`NodeClaim` 申请 GPU 节点（AKS 上由 gpu-provisioner 调用 Azure API；也可接其他兼容 Karpenter 的供给器）；
3. 在节点就绪后启动 vLLM，复用节点本地 NVMe 存放权重（减少卷依赖），支持 LoRA 适配器与 KV Cache 卸载；
4. 更新 Workspace 状态，输出可访问的 OpenAI 兼容端点。

**本地/自建集群**：没有云厂商实例目录时，把已有 GPU 节点名放进 `resource.preferredNodes`，确保节点上 GPU Device Plugin 正常上报资源即可，不需要自动开节点。

### 值得借鉴的产品化思路

- **以模型为中心而不是以 Deployment 为中心**：用户不需要知道 vLLM 的 `tensor-parallel-size` 应该设几、节点要几张卡、max-model-len 取多少；
- **默认值来自 preset，而不是让用户填**：TP/PP/DP、并行策略、显存利用率这些参数由平台按机型与模型预先调好；
- **把 LLM 特有的路由与弹性接进来**：InferencePool + EPP（KV 感知路由）与 KEDA 扩缩说明"部署"和"路由/弹性"正在收敛到同一层控制面，这与 llm-d、AIBrix 的演进方向一致。

### 局限与注意点

- **强绑定与预设模型**：目前推理引擎聚焦 vLLM，模型支持依赖 preset 列表；不在列表里的模型需要自定义配置或等社区支持；
- **云厂商生态绑定**：`instanceType` 与自动开节点主要围绕 Azure/AKS 验证，其他云与自建集群要用 `preferredNodes` 模式；
- **显存估算与真实差异**：KV Cache 随上下文长度与并发变化，preset 的 `max-model-len` 是保守值，压测后再调；
- **不要把它当多集群方案**：KAITO 管的是单集群内按模型交付；跨集群仍需要 Karmada 或多集群网关。

---

## 两个组件放在一起看

| 维度 | Karmada | KAITO |
| --- | --- | --- |
| 解决的问题 | 多集群资源分发、调度、容灾 | 单集群内模型部署自动化 + 自动开 GPU 节点 |
| 用户接口 | 原生 K8s 资源 + Propagation/OverridePolicy | `Workspace` / `InferenceSet`（模型 preset） |
| 依赖 | 成员集群 + kubeconfig / karmada-agent | Karpenter 兼容供给器（或预置节点）+ vLLM + Gateway API Inference Extension |
| 主要边界 | 不提供跨集群网络/存储/gang | 引擎与云生态绑定，预设模型有限 |
| 适配的团队 | 多机房/多地域平台 | 想给算法团队提供"一键部署模型"内部平台的团队 |

---

## 常见坑

- **Karmada 分发过去了但集群选不对**：`clusterAffinity` 用了模糊的标签匹配，实际调度结果要用 `kubectl get resourcebinding -n <ns> -o wide` 核对；
- **多集群 Service 不通**：Karmada 不会自动打通跨集群 Pod 网络，跨集群调用要走公网入口、网关或另配多集群网络方案；
- **KAITO Workspace 一直 `NotReady`**：看 `kubectl describe workspace` 的 condition——节点未就绪（配额/机型不可用）、模型下载失败（网络/鉴权）、显存估算不足导致 OOM 重启，三者排查路径不同；
- **InferenceSet 扩缩指标缺失**：KEDA 依赖 vLLM 的 Prometheus 指标，监控没接好时扩缩不会触发。

---

## 相关阅读

- [KEDA：事件驱动的副本伸缩](08_scheduler_and_autoscaling.md) — KAITO 的 InferenceSet 依赖的扩缩组件；
- [Karpenter：直接调云 API 开最合适的节点](08_scheduler_and_autoscaling.md) — KAITO 自动开 GPU 节点的底座；
- [推理服务平台：KServe、Knative、Ray Serve、NVIDIA Triton 与 AIBrix](11_serving_platforms.md) — EPP/InferencePool 所在的路由层；
- [云原生高性能分布式 LLM 推理框架 llm-d 介绍](05_llm_d_intro.md) — 同属推理控制面的另一条路线。