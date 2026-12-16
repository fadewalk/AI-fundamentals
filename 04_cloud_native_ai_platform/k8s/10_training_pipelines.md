# 训练流水线：Kubeflow、Katib、Kubeflow Pipelines、Argo Workflows 与 Flyte

一次训练脚本跑通不算完。数据版本、超参、指标、产物、部署状态如果没有被记录和串起来，结果就不可复现；模型上线后也回答不了"线上跑的是哪次实验的产物"。这一层把零散的容器任务组织成 **可复现的流水线**，并在一定范围内自动搜索超参。

本篇覆盖五个相关组件：

| 组件 | 定位 |
| --- | --- |
| Kubeflow | 端到端 ML 平台集合（Notebook / Trainer / Katib / Pipelines / KServe 等） |
| Katib | 超参搜索与早停 |
| Kubeflow Pipelines（KFP） | ML 流水线编排（Python DSL） |
| Argo Workflows | K8s 原生容器工作流引擎（KFP 的执行底座之一） |
| Flyte | 强类型、数据感知的 ML 工作流平台 |

---

## Kubeflow：组件集合，而不是一个单体 {#kubeflow}

Kubeflow 是 "Kubernetes 上的 ML 平台" 的总称，由一组可独立安装的组件构成：

- **Central Dashboard**：各组件入口导航；
- **Notebooks**：JupyterHub 管理多人 Notebook，支持 GPU 配额与闲置回收；
- **Trainer**：TrainJob 编排（见前一篇）；
- **Katib**：超参搜索；
- **Pipelines (KFP)**：流水线编排与运行历史；
- **KServe**：模型服务（见 [推理服务平台](11_serving_platforms.md)）；
- **MPI Operator**：MPI 作业支持。

它的价值是"有一套开箱即用的组件组合与统一的用户命名空间（Profile）"；代价是组件多、依赖重、升级折腾。生产上更常见的做法是**按需裁剪**：只装 Trainer + KFP，或者用其他项目替换其中几件。判断标准很简单——平台要不要多租户 Notebook？要不要内置超参搜索？不需要就别把整个 Kubeflow 搬上去。

安装通常来自 `kubeflow/manifests` 仓库，用 `kustomize build` 分组件部署；各组件版本相对独立，升级前先核对组件兼容矩阵。

---

## Katib：把超参搜索变成声明式对象 {#katib}

> 一句话：写一个 `Experiment`（搜索空间 + 目标指标 + 算法），Katib 自动创建一堆 `Trial`，根据指标持续调整搜索方向，并在指标变差时提前终止 Trial。

### 三个核心对象

| 对象 | 作用 |
| --- | --- |
| `Experiment` | 搜索任务：目标指标、搜索空间、算法、并发数、最大 Trial 数 |
| `Suggestion` | 一次超参建议：由算法服务（Suggestion）算出的具体取值 |
| `Trial` | 一次具体的运行：由 `trialTemplate` 定义的 Job 执行，向指标采集器上报指标 |

### 示例

```yaml
apiVersion: kubeflow.org/v1beta1
kind: Experiment
metadata:
  name: lr-search
spec:
  objective:
    type: maximize
    goal: 0.98
    objectiveMetricName: accuracy
  algorithm:
    algorithmName: bayesianoptimization
  parallelTrialCount: 4
  maxTrialCount: 20
  maxFailedTrialCount: 4
  metricsCollectorSpec:
    source:
      fileSystemPath:
        path: /train/metrics.json
        kind: File
    collector:
      kind: File
  parameters:
  - name: lr
    parameterType: double
    feasibleSpace:
      min: "0.001"
      max: "0.01"
  trialTemplate:
    primaryContainerName: training-container
    trialParameters:
    - name: learningRate
      description: learning rate
      reference: lr
    trialSpec:
      apiVersion: batch/v1
      kind: Job
      spec:
        template:
          spec:
            containers:
            - name: training-container
              image: registry.example.com/trainer:1.0
              command: ["python", "train.py", "--lr=${trialParameters.learningRate}"]
            restartPolicy: Never
```

- **算法**：`random`、`grid`、`tpe`、`bayesianoptimization`、`hyperband`、`cmaes` 等；`algorithmName` 也可接自定义 Suggestion 服务；
- **早停**：可配置 early stopping 策略，按中位数规则、截断中位数等方法终止明显更差的 Trial，省下的 GPU 通常比调参带来的提升更直观；
- **指标采集**：支持文件（JSON 格式的指标路径）、stdout（`metrics` 行）、Prometheus 等；指标名要和方法里上报的 key 对齐。

Katib 适合"搜索空间不大、但单次训练很贵"的场景；如果只是两三个超参的网格，手写脚本 + KFP 就够，不必上 Katib。

---

## Kubeflow Pipelines（KFP）：Python 写流水线 {#kfp}

> 一句话：用 Python DSL 把多个步骤（组件）写成 DAG，编译成流水线包提交执行，记录每一步的输入输出与产物。

### 核心写法

```python
from kfp import dsl

@dsl.component
def prepare() -> str:
    return "data-ready"

@dsl.component
def train(tag: str) -> str:
    return f"model-{tag}"

@dsl.pipeline(name="demo-pipeline")
def demo_pipeline():
    a = prepare()
    b = train(tag=a.output)
```

- `@dsl.component` 把函数打包成容器化的组件（KFP v2 使用 `PipelineSpec` + Kubernetes 执行后端）；
- `@dsl.pipeline` 描述步骤依赖与参数传递，输出/输入按 artifact 类型传递；
- 用 `kfp.compiler.Compiler().compile(demo_pipeline, "demo.yaml")` 生成 YAML，再 `kfp.Client().create_run_from_pipeline_package("demo.yaml", arguments={})` 或上传到 UI 运行；
- 每一次 Run 都记录步骤状态、参数、指标、Artifact 与缓存（相同输入可复用上次输出）。

### 执行机制

KFP 的运行后端在 K8s 上用工作流引擎跑每一个组件 Pod（历史上默认就是 Argo Workflows 的 Workflow CRD，后续版本也提供自定义调度器/驱动来执行组件），因此需要一个 K8s 集群与对象存储（S3/MinIO）保存流水线产物；UI 提供 Run 对比、Artifact 浏览与实验分组。

---

## Argo Workflows：K8s 上的容器工作流引擎 {#argo}

> 一句话：每个步骤就是一个 Pod，天然跑在 K8s 上；KFP 的组件执行、数据预处理的批任务、模型评估的定期跑批都常用它。

### 核心概念

- **`Workflow`**：一次工作流定义与运行；
- **`WorkflowTemplate` / `ClusterWorkflowTemplate`**：可复用模板；
- **`CronWorkflow`**：定时触发；
- **两种编排结构**：`steps`（有序列表，内置并行）与 `dag`（按 `dependencies` 声明依赖，更清晰）；
- **参数与产物**：`parameters`、`artifacts`（产物通常放 S3/MinIO，需配置 `artifactRepository`）；
- **容错**：`retryStrategy`（limit、backoff、retryPolicy）、`exit handlers`、`continueOn`、`onExit`。

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Workflow
metadata:
  generateName: eval-
  namespace: argo
spec:
  entrypoint: dag
  templates:
  - name: dag
    dag:
      tasks:
      - name: prepare
        template: run-step
        arguments:
          parameters: [{name: cmd, value: "python prepare.py"}]
      - name: train
        depends: prepare
        template: run-step
        arguments:
          parameters: [{name: cmd, value: "python train.py"}]
  - name: run-step
    inputs:
      parameters:
      - name: cmd
    container:
      image: registry.example.com/ml-tools:1.0
      command: [sh, -c]
      args: ["{{inputs.parameters.cmd}}"]
```

```sh
argo submit -n argo --watch eval.yaml
kubectl get wf -n argo
```

注意区分：**Argo Workflows 是工作流引擎，Argo CD 是 GitOps 持续部署**，两者同属 Argo 项目但解决不同问题。

---

## Flyte：强类型的数据与 ML 工作流 {#flyte}

> 一句话：和 KFP 同属"Python 写 ML 流水线"，但更强调类型系统、任务级缓存与数据血缘，属于 Linux 基金会生态。

### 核心写法

```python
from flytekit import task, workflow

@task
def preprocess(threshold: float) -> str:
    return f"cleaned-{threshold}"

@workflow
def pipeline(threshold: float = 0.5) -> str:
    return preprocess(threshold=threshold)
```

- **强类型**：输入输出都要有类型标注，类型错误在提交阶段就会被挡住；
- **组件**：`flytepropeller`（K8s Operator，事件驱动的 DAG 执行器）、`flyteadmin`（元数据、调度、注册）、`flyteconsole`、`datacatalog`（任务缓存与数据血缘）、`flyteagent`（插件任务）；
- **缓存与版本**：任务按输入与代码版本缓存，重复运行直接命中缓存；`pyflyte run` 本地跑，`pyflyte register` / `flytectl register` 注册到集群；
- **数据流**：任务间通过文件/目录/DataFrame 等类型传递，Sidecar（CoPilot）负责 I/O 卸载。

### KFP vs Argo Workflows vs Flyte

| 维度 | KFP | Argo Workflows | Flyte |
| --- | --- | --- | --- |
| 用户界面 | Python DSL（KFP SDK） | YAML（或 Hera 等 Python SDK） | Python DSL（flytekit） |
| 强项 | ML 流水线、实验对比、与 Kubeflow 生态集成 | 通用容器工作流、DAG 灵活、生态成熟 | 强类型、数据血缘、任务缓存 |
| 执行底座 | K8s Pod（工作流驱动） | 直接是 K8s CRD + 控制器 | FlytePropeller |
| 上手门槛 | 低 | 中（YAML 较多） | 中 |
| 典型用户 | Kubeflow 平台、算法团队 | 平台工程、数据工程 | 数据团队主导的 ML 平台 |

---

## 常见坑

- **只记录指标不记录产物**：流水线跑过很多次，但模型文件找不到对应的数据与代码版本——每次运行把数据集版本、代码提交、产物 URI 一起记录；
- **KFP 组件镜像不可变标签**：用 `latest` 会导致缓存命中错乱，镜像必须用 digest 或唯一 tag；
- **Argo 的 RBAC**：工作流 ServiceAccount 没有创建 Pod 的权限，表现为 Workflow 卡在 Pending；
- **Katib 指标采集对不上**：采集到的指标名与 `objectiveMetricName` 不一致，Experiment 一直跑但找不到最优 Trial；
- **把 Kubeflow 当单体升级**：各组件版本独立，升级前按组件逐个验证，别整套一起升。

---

## 相关阅读

- [Kubernetes 训练编排：TrainJob、JobSet、MPI Operator 与 KubeRay](09_training_orchestration.md) — 流水线里每一步的训练作业由谁编排；
- [推理服务架构设计](../../09_inference_system/reference_design/06-推理服务架构设计.md) — 流水线最后的部署环节；
- [JuiceFS 后端存储迁移指南](../storage/juicefs/02_juicefs_backend_storage_migration_guide.md) — 流水线产物与 S3 兼容存储的落地实践。