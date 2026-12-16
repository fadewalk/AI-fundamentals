# 模型仓库与特征存储：Model Registry、Hugging Face Hub、MLflow 与 Feast

训练与推理之间有两条容易被忽略的"资产线"：

- **模型资产**：哪份权重是 v3、它由哪次实验、哪份数据、哪套配置产出、现在线上一共跑着几个版本；
- **特征资产**：离线训练算出来的特征，在线推理时能不能一模一样地取到。

这篇文章覆盖四个组件：**Model Registry**（模型注册中心）管版本与血缘，**Hugging Face Hub** 是公网权重分发与本地缓存的事实标准，**MLflow** 是实验跟踪 + 模型注册的常用实现，**Feast** 是特征存储。它们都不是推理引擎，但决定了推理服务"部署的是什么"和"输入对不对"。

---

## Model Registry：模型版本与血缘的登记处 {#registry}

> 一句话：给模型发"身份证"——名称 + 版本 + 阶段/别名 + 指标 + 产物 URI + 血缘；部署时只认版本号或别名，不认人肉记录的路径。

### 它管理什么

| 字段 | 说明 |
| --- | --- |
| 模型名 | 逻辑名称，如 `customer-risk`、`llama-3-8b-sft` |
| 版本号 | 递增整数或时间戳；每次注册生成一个不可变版本 |
| 阶段 / 别名 | `Staging` / `Production` / `Archived`（MLflow 传统 stages），或更灵活的别名（`champion`、`challenger`、`canary`） |
| 元数据 | 训练指标、超参、数据版本、代码提交、模型签名（输入输出 schema） |
| 产物 URI | `s3://models/...`、`mlflow-artifacts:/...` 或 OCI 制品引用 |
| 血缘 | 来自哪个 Run / Pipeline / Dataset 版本 |

### 常见实现

- **MLflow Model Registry**：与 MLflow Tracking 一体，最普遍的开源选择；
- **Kubeflow Model Registry**：Kubeflow 生态里的独立注册服务，元数据进数据库、产物放对象存储/OCI，强调与 KFP/KServe 联动；
- **OCI 制品仓库**：把模型权重与配置打成 OCI Artifact，用现有镜像仓库（Harbor/Registry）做权限与分发，适合"模型即镜像"的部署流；
- **Hugging Face Hub**：面向公开/半公开模型的分发与版本，见下节。

### 落地闭环

```
训练流水线 → 产出权重 + 指标 → 注册新版本（Staging）
   → 评估/审批 → 修改别名（champion → 新版本）
   → 部署系统按 models:/<name>@champion 拉取权重 → 灰度 → 全量
```

排障时它能回答两个关键问题：**线上这个 Pod 跑的权重对应哪个版本/哪次运行**；**回滚应该切回哪个版本**。所以部署清单里除了镜像 tag，还应记录模型版本号或 digest。

### 常见坑

- **只存 URI 不存元数据**：一年后不知道 `s3://models/v3-final-final.bin` 是怎么来的；
- **别名直接覆盖不保留审计**：至少保留注册事件与操作人（或 CI 任务）记录；
- **跨环境同名版本冲突**：dev/staging/prod 用同一注册中心时靠权限与阶段隔离，生产别名只允许 CI 更新。

---

## Hugging Face Hub：权重分发与本地缓存 {#hf}

> 一句话：开源模型/数据集的分发中心，也是许多训练、微调、推理框架默认的 `from_pretrained` 来源；内网落地时它变成了"下载 + 缓存 + 镜像"问题。

### 仓库模型

- 每个模型/数据集是一个 git 仓库（`repo_id`，如 `meta-llama/Llama-3.1-8B-Instruct`），含权重、`config.json`、tokenizer、`README.md`（Model Card）；
- 权重用 LFS/Xet 等大文件存储，版本用 branch/tag/commit 表示；
- 访问控制：公开仓库、gated 仓库（需在网页同意许可）、私有仓库（`HF_TOKEN`）；
- 国内可用镜像端点（`HF_ENDPOINT=https://hf-mirror.com`）加速，企业内网也可自建代理/对象存储缓存。

### 下载与缓存

```python
from huggingface_hub import snapshot_download

path = snapshot_download(
    repo_id="meta-llama/Llama-3.1-8B-Instruct",
    revision="main",              # 生产锁定 commit SHA
    allow_patterns=["*.safetensors", "*.json", "tokenizer*"],
    local_dir="/models/llama-3.1-8b",
)
```

```sh
hf download meta-llama/Llama-3.1-8B-Instruct --local-dir /models/llama-3.1-8b
```

- 默认缓存目录 `~/.cache/huggingface/hub`，按 `models--org--name/snapshots/<commit>/` 组织，多个版本共享 blob；
- 用 `HF_HOME` 改缓存位置（建议放本地 NVMe 或共享 PVC）；
- **离线模式**：`HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1`，只读本地缓存，不访问网络；
- 生产上**不要用 `revision="main"`**（上游可能强推新提交），用具体 commit SHA 保证可复现。

### K8s 里的几种落地方式

| 方式 | 说明 |
| --- | --- |
| InitContainer 下载 | 镜像轻、权重挂 PVC；缺点是多副本重复下载、启动慢 |
| 节点级缓存 | 每节点一个 HF cache PVC 或 DaemonSet 预拉，所有 Pod 共享，省带宽 |
| 服务侧拉取 | KServe 的 storage initializer、KAITO 的模型下载逻辑把权重拉到节点本地 NVMe |
| 内网制品同步 | 预先把权重同步到 MinIO/S3，推理时用 `storageUri` 或本地路径，不再直连公网 |

### 常见坑

- **没有锁 revision**：上游同名分支更新导致评测结果不可复现；
- **无鉴权拉 gated 模型**：`401/403`，确认已接受许可且 `HF_TOKEN` 注入正确；
- **下载一半断掉**：`snapshot_download` 支持断点续传，但要用同一个 cache 目录，否则每次重新下；
- **`local_dir` 与 cache 混用**：既设 `local_dir` 又期待从 cache 复用会多占一份空间，规划好一个路径策略。

---

## MLflow：实验跟踪 + 模型注册 {#mlflow}

> 一句话：算法与平台团队最常用的 ML 实验记录工具，四个模块里最常用的是 Tracking（参数/指标/产物）与 Model Registry（模型版本）。

### 核心概念

- **Tracking**：`Experiment` 下有多个 `Run`，每个 Run 记录 `params`、`metrics`（按 step）、`artifacts`（文件）、`tags`；
- **Model Registry**：`Registered Model` → `Version` → `Stage/Alias`，与产生它的 Run 建立血缘；
- **Projects**：把代码、环境与入口打包成可复现的项目；
- **后端**：元数据存数据库（SQLite 开发 / PostgreSQL 或 MySQL 生产），产物存 S3/MinIO/GCS 或共享卷。

```python
import mlflow

mlflow.set_tracking_uri("http://mlflow.mlops:5000")
with mlflow.start_run(run_name="sft-lora-v3"):
    mlflow.log_params({"lr": 2e-5, "lora_r": 16})
    mlflow.log_metric("eval_acc", 0.91, step=100)
    mlflow.log_artifact("eval_report.json")
    mlflow.transformers.log_model(model, artifact_path="model")
    mlflow.register_model("runs:/<run_id>/model", "llama-3-8b-sft")
```

### 在 K8s 上部署

```sh
mlflow server \
  --host 0.0.0.0 --port 5000 \
  --backend-store-uri postgresql://mlflow:${PG_PASSWORD}@postgres.mlops:5432/mlflow \
  --default-artifact-root s3://mlflow/
```

- 一个 Deployment + Service 即可，数据库用托管 Postgres 或集群内 Operator，产物走 MinIO/S3；
- 多副本时需要共享后端数据库与一致的 artifact root，并注意 SQLite 不支持多副本；
- 它不负责调度训练，与 KFP/Argo Workflows 是协作关系：流水线里调 MLflow 记录指标、注册模型。

### 和 Model Registry 的关系

MLflow 自带 Registry，是 Registry 概念的一种实现。如果平台已经有独立的模型注册中心，可以只把 MLflow 当 Tracking 用，注册那一步走平台统一的 Registry，避免两套版本系统打架。

---

## Feast：离线在线一致的特征存储 {#feast}

> 一句话：训练时用 `get_historical_features` 做 point-in-time 关联，推理时用 `get_online_features` 低延迟读取——同一份特征定义，避免训练/推理特征不一致（training-serving skew）。

### 核心概念

| 对象 | 说明 |
| --- | --- |
| Entity | 特征主体，如 `user_id`、`item_id` |
| FeatureView | 一组特征的定义：数据源（batch source + 可选 stream source）、schema、TTL、在线存储配置 |
| FeatureService | 对外暴露的一组特征集合（推理服务按名请求） |
| Online Store | 低延迟存储，如 Redis、DynamoDB（在线读） |
| Offline Store | 离线数据源，如 Parquet/S3、BigQuery、Snowflake（历史特征） |
| Registry | 元数据仓库，文件或对象存储，记录所有定义与状态 |

`feature_store.yaml` 示例：

```yaml
project: risk
registry: s3://feast/registry/registry.db
provider: local
offline_store:
  type: file
online_store:
  type: redis
  connection_string: redis.feast:6379
```

```sh
feast apply                         # 注册特征定义
feast materialize-incremental $(date -u +%Y-%m-%dT%H:%M:%S)   # 把离线特征刷进在线存储
feast serve                         # 启动在线特征服务
```

### 在 K8s 上的形态

- 元数据与应用部署：`feast apply` 之后，在线服务可以是 `feast serve`（Feature Server，REST/gRPC）的 Deployment，也可以是推理服务里内嵌 `FeatureStore` SDK；
- FeasT 社区有 feast-operator，用 `FeatureStore` CRD 管理 Feature Server 与定时 materialize 任务；
- 离线部分与训练流水线（KFP/Argo）对接：训练作业用 `get_historical_features` 取与训练时间点对齐的特征快照。

### 什么场景才需要它

- 特征多、跨多个团队复用、离线在线都要用，且在线时效要求秒级到分钟级——用 Feast；
- 只有一个模型、几十个字段、离线批处理完直接落 DB——直接一张表即可，引入特征存储反而重；
- 常见坑：**忘了 materialize 或延迟过大**（在线拿到旧值）、**实体键高基数把 Redis 打爆**、**批次时间戳不对导致 point-in-time join 泄漏未来数据**。

---

## 四个组件怎么配合

| 组件 | 管什么 | 关键问题 |
| --- | --- | --- |
| Model Registry | 模型版本、别名、指标、血缘 | "线上跑的是哪个权重？怎么回滚？" |
| Hugging Face Hub | 开源权重/数据集的获取与缓存 | "模型怎么高效、可复现、内网可用地拉到节点？" |
| MLflow | 实验记录、指标参数、产物与注册 | "这次实验的 lr 和指标是多少？谁是最好的那次？" |
| Feast | 特征定义、离线在线一致性 | "训练见过的特征，线上还能原样取到吗？" |

---

## 相关阅读

- [SFT 实战指南](sft_example/README.md) — 微调产物的记录与验证；
- [训练流水线：Kubeflow、Katib、KFP、Argo Workflows 与 Flyte](../04_cloud_native_ai_platform/k8s/10_training_pipelines.md) — 模型如何通过流水线产出并注册；
- [存储底座：CSI、Fluid、Ceph 与 MinIO](../04_cloud_native_ai_platform/storage/03_csi_fluid_ceph_minio.md) — 权重与特征落盘的对象存储；
- [推理服务平台](../04_cloud_native_ai_platform/k8s/11_serving_platforms.md) — 注册后的模型如何被部署成服务。