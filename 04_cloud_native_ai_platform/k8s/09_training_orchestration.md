# Kubernetes 训练编排：TrainJob、JobSet、MPI Operator 与 KubeRay

Kubernetes 原生 `Job` 只有"一个 Pod 模板、跑 N 份"的语义，而分布式训练要的是另一套东西：

- **角色不同**：launcher / rank-0 / worker 的镜像、命令、资源可能不一样；
- **成组语义**：8 个节点必须一起起来，少一个就全部等；
- **稳定身份**：节点之间要能按 `rank-0`、`rank-1` 互相找到，而不是一串随机 Pod 名；
- **失败语义**：一个 worker 挂了，是重启整个作业还是只补那一个 Pod。

这一篇梳理 K8s 上训练编排的四个常见组件：Kubeflow Trainer v2、JobSet、MPI Operator 与 KubeRay。它们处在不同抽象层，很多平台是组合使用的。

---

## Kubeflow Trainer v2：用 TrainJob 统一所有框架 {#trainer}

> 一句话：把 PyTorchJob / TFJob / MPIJob 这些"框架专属 CRD"收进 TrainingRuntime 里，用户只写一个 `TrainJob`。

### 从 v1 到 v2 的变化

v1 的 Training Operator 为每个框架提供一套 CRD：`PyTorchJob`、`TFJob`、`MPIJob`、`XGBoostJob`、`PaddleJob`……平台要为每种框架维护 YAML 与集成。v2 把用户面收敛成两个对象：

| 对象 | 谁来写 | 内容 |
| --- | --- | --- |
| `TrainJob` | 用户 / SDK | 要跑什么：镜像、命令、节点数、每节点资源、数据集与模型初始化 |
| `TrainingRuntime` / `ClusterTrainingRuntime` | 平台管理员 | 怎么跑：框架策略（`mlPolicy`）、Gang 调度策略（`podGroupPolicy`）、底层的 JobSet 模板 |

也就是说，TrainJob 最终被 Trainer 控制器翻译成一个 JobSet 去执行；框架差异、Gang 调度对接（coscheduling / Volcano）都封装在 Runtime 里。

### 示例

平台预置了名为 `torch-distributed` 的 `ClusterTrainingRuntime`，用户提交：

```yaml
apiVersion: trainer.kubeflow.org/v1alpha1
kind: TrainJob
metadata:
  name: pytorch-distributed
  namespace: kubeflow-user-example-com
spec:
  runtimeRef:
    apiGroup: trainer.kubeflow.org
    kind: ClusterTrainingRuntime
    name: torch-distributed
  trainer:
    image: pytorch/pytorch:2.5.0-cuda12.4-cudnn9-runtime
    command: ["torchrun", "--nproc-per-node=8", "train.py"]
    numNodes: 2
    resourcesPerNode:
      limits:
        nvidia.com/gpu: 8
```

也可以用 Python SDK（`kubeflow.trainer`）提交：

```python
from kubeflow.trainer import TrainerClient, CustomTrainer

client = TrainerClient()
job = client.train(
    runtime="torch-distributed",
    trainer=CustomTrainer(func=train_fn, num_nodes=2, resources_per_node={"gpu": 8}),
)
```

常见操作：`kubectl get trainjobs`、`kubectl describe trainjob <name>` 看各 step 状态；作业默认要通过队列（如 Kueue）才能在忙时排队——给 TrainJob 加 `kueue.x-k8s.io/queue-name` 标签即可接入 Kueue。

---

## JobSet：多 Job 成组编排的底座 {#jobset}

> 一句话：把多个 Job 组合成一个工作负载——不同角色模板、副本数、启动依赖、稳定 DNS、统一失败策略。TrainJob 底层就是它。

### 核心字段

`apiVersion: jobset.x-k8s.io/v1alpha2`，`JobSet.spec` 里最重要的是：

- `replicatedJobs`：一组 Job 模板，每个有 `name`、`replicas`、`template`（内部就是标准 Job spec）；
- `failurePolicy.maxRestarts`：整个 JobSet 失败后允许整体重启的次数；
- `successPolicy`：`operator`（`All` / `Any`）+ `targetReplicatedJobs`，定义哪些 Job 成功算整个作业成功；
- `startupPolicy`：通过 `dependsOn` 让某些角色等另一个角色就绪后再启动（先起 coordinator，再起 worker）；
- `network.enableDNSHostnames`：为每个 Job 与 Pod 提供可预测的 DNS 名称（如 `worker-0.worker.<jobset>`），供 rank 之间互相发现。

### 示例

```yaml
apiVersion: jobset.x-k8s.io/v1alpha2
kind: JobSet
metadata:
  name: llama-pretrain
spec:
  failurePolicy:
    maxRestarts: 3
  network:
    enableDNSHostnames: true
  replicatedJobs:
  - name: worker
    replicas: 2
    template:
      spec:
        parallelism: 4
        completions: 4
        backoffLimit: 0
        template:
          spec:
            containers:
            - name: trainer
              image: pytorch/pytorch:2.5.0-cuda12.4-cudnn9-runtime
              command:
              - torchrun
              - --nnodes=8
              - --nproc-per-node=8
              - --rdzv-endpoint=worker-0-0.worker:29500
              - train.py
```

### 什么时候直接用它

需要自定义多角色编排（例如 trainer + evaluator + 数据预处理 Job），或者团队已经在用 Kueue 的 gang 调度，JobSet 是比手写多个 Job 更稳的一层；如果只是标准 PyTorch 训练，用 Trainer v2 的 `TrainJob` 更省事。

---

## MPI Operator：HPC 式训练的原生路径 {#mpi-operator}

> 一句话：在 K8s 上跑标准 MPI 程序——一个 Launcher Pod + N 个 Worker Pod，由 `mpirun` 分发 rank。

### 工作方式

- CRD 为 `MPIJob`（`kubeflow.org/v2beta1`），`spec.mpiReplicaSpecs` 里声明 `Launcher` 与 `Worker` 两类模板；
- Operator 按 `slotsPerWorker` 计算总 rank 数；
- Launcher 负责执行 `mpirun`（由镜像里的 `mpi-operator` 入口脚本接管），Worker 提供 rank 执行环境；
- 需要配置共享的 SSH 密钥或使用 operator 自带的协调方式，镜像内要有 `mpirun`（OpenMPI / MPICH 均可）。

```yaml
apiVersion: kubeflow.org/v2beta1
kind: MPIJob
metadata:
  name: mpi-mnist
spec:
  slotsPerWorker: 1
  runPolicy:
    backoffLimit: 3
  mpiReplicaSpecs:
    Launcher:
      replicas: 1
      template:
        spec:
          containers:
          - name: mpi-launcher
            image: horovod/tensorflow-mpi:latest
            command: ["mpirun"]
            args: ["-n", "2", "python", "/examples/tensorflow_mnist.py"]
    Worker:
      replicas: 2
      template:
        spec:
          containers:
          - name: mpi-worker
            image: horovod/tensorflow-mpi:latest
```

### 适合谁

科学计算、传统 MPI/C++ 训练代码、Horovod 类框架；新的 PyTorch 训练更常用 `torchrun` + JobSet/Trainer。MPI Operator 在 Kueue 里也有原生集成（作业可排队、走 gang 调度）。

---

## KubeRay：把 Ray 运行时搬上 K8s {#kuberay}

> 一句话：用 Operator 管理 RayCluster / RayJob / RayService，把 Ray 的 head/worker、自动扩缩和 Ray Serve 推理服务在 K8s 上原生地跑起来。

### 三个 CRD

| CRD | 用途 |
| --- | --- |
| `RayCluster` | 一个 Ray 集群：head Pod（GCS、Dashboard、Dashboard API）+ 若干 worker group（`minReplicas` / `maxReplicas`、`rayStartParams`、资源声明） |
| `RayJob` | 提交一次 Ray 作业（submitter 调 Ray Job API），支持 `JobSubmission` 等提交模式，可随作业生命周期创建/销毁 RayCluster |
| `RayService` | 长时间运行的推理服务：RayCluster + `serveConfigV2`（Ray Serve 应用），支持零停机升级与流量切换 |

```yaml
apiVersion: ray.io/v1
kind: RayCluster
metadata:
  name: ray-gpu
spec:
  headGroupSpec:
    rayStartParams:
      dashboard-host: "0.0.0.0"
    template:
      spec:
        containers:
        - name: ray-head
          image: rayproject/ray:2.40.0-gpu
          resources:
            limits:
              cpu: "8"
              memory: 32Gi
  workerGroupSpecs:
  - groupName: gpu-workers
    replicas: 2
    minReplicas: 0
    maxReplicas: 8
    rayStartParams: {}
    template:
      spec:
        containers:
        - name: ray-worker
          image: rayproject/ray:2.40.0-gpu
          resources:
            limits:
              nvidia.com/gpu: 8
```

### 关键点

- **自动扩缩**：KubeRay 的 autoscaler 监听 Ray 侧的扩缩请求，调整 worker group 副本数，再配合 Pending Pod 触发 Cluster Autoscaler / Karpenter 补 GPU 节点；
- **Gang 与队列**：RayCluster 的 head/worker 可通过 `podGroup`/Kueue 集成成组调度；
- **Ray Serve**：把多个模型（检索、重排、生成）串成 Python 服务图，每个 deployment 独立配副本与批处理——这是 KubeRay 相对 Triton 的差异化场景；
- **GPU 拓扑**：跨节点 TP/PP 时，worker 间的 NCCL 走 RDMA，部署前要先确认网络与 NCCL 环境（参考 [InfiniBand 网络理论](../../03_ai_cluster_ops/02_infiniband/01_ib_network_theory.md)）。

---

## 四个组件怎么配合

| 组件 | 抽象层 | 适合的作业 |
| --- | --- | --- |
| Kubeflow Trainer v2 | 用户面：TrainJob + Runtime | 标准 PyTorch/DeepSpeed/MLX 训练，平台化提交 |
| JobSet | 编排原语：多 Job 成组 | 多角色、依赖顺序、稳定 DNS |
| MPI Operator | 框架适配：MPIJob | HPC 科学计算、传统 MPI 代码 |
| KubeRay | 运行时：Ray 集群/作业/服务 | Python 分布式、超参搜索、复合推理服务 |

---

## 常见坑

- **只写 Job 不配队列**：8 节点的 gang 需求没有 Kueue/Volcano 时，会一个个占卡，互相等死；
- **rendezvous 地址写死 Pod IP**：Pod 重建后 IP 变化，用 JobSet 的稳定 DNS 或 Service（headless）暴露 rank-0；
- **`backoffLimit: 0` 与 `maxRestarts` 配反**：到底是单 Job 重启还是整个作业重启，上线前先做故障演练；
- **KubeRay head 单点**：head 挂了整个集群不可用，生产上要用 RayService 的双集群升级机制或平台侧兜底；
- **MPI Operator 的 ssh 凭据**：Launcher 与 Worker 之间的免密没有配好，表现为 launcher 一直重试 `Connection refused`。

---

## 相关阅读

- [训练为什么需要 Gang 调度](../../03_ai_cluster_ops/04_gpu_scheduling/02_gang_scheduling_for_training.md) — 成组调度的动机与实现；
- [torchrun 与 PyTorch 分布式训练](../../05_model_training_and_fine_tuning/torchrun_distributed.md) — 编排之下最后一步是怎么拉起进程的；
- [Kueue + HAMi](03_kueue_hami_integration.md) — 队列层与 GPU 共享；
- [Ray / vLLM LWS 多机多卡推理方案](04_lws_intro.md) — 推理侧另一种 Leader-Worker 编排。