# Kubernetes GPU 管理与 AI 工作负载

Kubernetes 最初是为无状态 Web 服务设计的，对 AI 负载并不友好：训练任务要求几十张卡同时就绪、不允许部分调度，推理服务要在 Leader-Worker 形态下跨节点协作，而 GPU 既不能随意超分，也没有成熟的换出机制。这一章围绕一个问题展开：要让 Kubernetes 真正跑好 AI 负载，从容器运行时到上层调度器，需要补上哪几块。

## 1. 核心基础设施组件

设备可见、资源上报、故障诊断，这三件事靠的是 NVIDIA Container Toolkit、Device Plugin 和 containerd 日志组成的一套「暗管道」。

- [NVIDIA Container Toolkit 原理分析与代码深度解析](./01_nvidia_container_toolkit_analysis.md) — OCI hook 注入链路、CDI 模式与各容器运行时的集成，含源码级分析与排障路径。
- [Nvidia K8s Device Plugin 原理解析和源码分析](./02_nvidia_k8s_device_plugin_analysis.md) — 设备发现注册、资源分配与健康检查机制，含 ListAndWatch / health 源码走读与 MIG 策略。
- [容易被忽略的 containerd 运行时日志](./06_containerd_log_analysis.md) — runc 运行时日志位置，容器启动失败的深度定位方法。

## 2. 高级调度与资源管理

GPU 有限、任务排队，谁先跑、一张卡能不能切开给几个人用——需要比 kube-scheduler 更懂 AI 负载的队列系统和 GPU 切分机制。

- [Kueue + HAMi：Kubernetes 原生的 AI 工作负载管理与 GPU 虚拟化解决方案](./03_kueue_hami_integration.md) — ClusterQueue/LocalQueue 配额与公平分享，HAMi 显存与算力的细粒度切分，含生产级部署示例。

## 3. 分布式推理框架

推理端把「一份任务、多卡并行」变成「一份服务、跨节点展开」：Leader 负责调度和请求编排，Worker 真正跑模型，KV Cache 与参数都要跨节点协同。

- [vLLM + LWS：Kubernetes 上的多机多卡推理方案](./04_lws_intro.md) — LWS 控制器的 Leader-Worker 编排与 vLLM 多节点推理部署，含完整 YAML 示例。
- [云原生高性能分布式 LLM 推理框架 llm-d 介绍](./05_llm_d_intro.md) — Gateway API + EPP 前缀缓存感知路由、P/D 分离与 LMCache KV 分层，vLLM/SGLang 双后端。

## 4. 设备描述与动态分配

Device Plugin 解决了「卡能不能被看见」，NFD 与 DRA 解决「卡有什么属性、按条件怎么分」。

- [从 NFD 到 DRA：Kubernetes 如何描述与分配异构设备](./07_nfd_dra.md) — NFD 的标签体系与 GPU Feature Discovery，DRA 的 DeviceClass / ResourceSlice / ResourceClaim 与 v1.34 GA 现状，以及两种路线怎么选。

## 5. 调度与弹性的其他版图

除了 Kueue / Volcano / KAI，集群里还有混部、多租户队列、副本弹性与节点弹性这几块拼图。

- [调度与弹性的另一半版图：Koordinator、YuniKorn、KEDA、Cluster Autoscaler 与 Karpenter](./08_scheduler_and_autoscaling.md) — 混部 QoS、层级队列、事件驱动扩缩、节点组扩缩与实例级自动供给的分工与组合。

## 6. 训练编排与流水线

- [Kubernetes 训练编排：TrainJob、JobSet、MPI Operator 与 KubeRay](./09_training_orchestration.md) — TrainJob 与 TrainingRuntime 的分层，JobSet 的多 Job 成组原语，MPIJob 与 KubeRay 的定位。
- [训练流水线：Kubeflow、Katib、Kubeflow Pipelines、Argo Workflows 与 Flyte](./10_training_pipelines.md) — ML 平台组件集合、超参搜索、Python DSL 流水线与通用容器工作流的对比。

## 7. 推理服务平台

- [推理服务平台：KServe、Knative、Ray Serve、NVIDIA Triton 与 AIBrix](./11_serving_platforms.md) — 推理引擎之外的控制面：InferenceService、缩容到零、Python 服务编排、多框架后端与 LLM 感知路由。

## 8. 网络与可观测

- [云原生网络三件套：Multus、SR-IOV CNI 与 Cilium](./12_network_multus_sriov_cilium.md) — 多网卡挂载、VF 直通与 eBPF 数据面在 AI 集群里的分工。
- [可观测与追踪：OpenTelemetry 在 AI 集群里怎么落地](./13_observability_otel.md) — OTel Collector 管道、GPU/引擎指标接入、tail sampling 与高基数治理。

## 9. 多集群与平台化交付

- [多集群与平台化交付：Karmada 与 KAITO](./14_multi_cluster_karmada_kaito.md) — PropagationPolicy / OverridePolicy 的多集群分发与容灾，以及以模型为中心的 Workspace 一键部署。

## 10. 持续交付：GitOps 与 Argo CD

集群装好只是开始，生产上更常问的是「配置从哪来、谁改过、怎么回滚」。GitOps 用 Git 作为唯一期望状态来源，由集群内控制器持续拉取并对账。

- [GitOps 与 Argo CD：声明式交付、漂移修正与渐进发布](./15_gitops_argocd.md) — GitOps 四原则与 Pull/Push 对比，Argo CD 组件与 Application/AppProject/ApplicationSet、Sync Waves 与 Hooks、Flux CD 对照、Argo Rollouts 金丝雀、密钥方案，以及在 GPU Operator、Kueue、vLLM 平台上的落地与排障。
