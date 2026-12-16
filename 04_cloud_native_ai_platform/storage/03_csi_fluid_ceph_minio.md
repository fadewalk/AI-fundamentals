# 存储底座：CSI、Fluid、Ceph 与 MinIO，以及模型仓库与特征存储

训练和推理对存储的诉求分成两种：

- **数据面**：数据集、权重、Checkpoint、KV 缓存需要高性能、大容量、可共享——靠 CSI 接入 POSIX/块存储，靠 Fluid 做数据缓存与亲和调度，靠 Ceph/MinIO 做集群级共享存储；
- **元数据与制品面**：模型版本、指标、血缘、特征定义——靠 Model Registry、Hugging Face Hub、MLflow、Feast 记录"这份权重/特征是什么、从哪来、能不能复现"。

两者经常被混在一起谈（"把模型放到存储里"），但排障与选型时最好分开看。

---

## CSI：存储接入 K8s 的标准接口 {#csi}

> 一句话：任何块存储、文件存储、对象存储想挂进 Pod，都要实现 CSI 规定的几组 gRPC 接口，再配套一个 Driver。

### 三个服务与一个 Driver

| 接口组 | 谁实现 | 关键方法 |
| --- | --- | --- |
| Identity | 所有 Driver | `GetPluginInfo`、`Probe` |
| Controller | 控制器 Deployment | `CreateVolume`、`DeleteVolume`、`ControllerPublishVolume`、`CreateSnapshot` |
| Node | 节点 DaemonSet（每个节点一份） | `NodeStageVolume`、`NodePublishVolume`、`NodeGetInfo` |

K8s 侧的挂载流程：用户创建 `PVC` → 调度器把 Pod 绑定到节点 → 控制器侧 external-provisioner 调 `CreateVolume` → kubelet 调 `NodeStageVolume`（挂到节点全局目录）→ `NodePublishVolume`（bind mount 到 Pod 目录）。所有持久化存储的 Controller/Node sidecar（provisioner、attacher、resizer、snapshotter、node-driver-registrar）都是围绕 CSI 接口的标准组件。

### K8s 侧对象

- **StorageClass**：`provisioner`（驱动名，如 `rbd.csi.ceph.com`）、`parameters`、`reclaimPolicy`、`volumeBindingMode`（`WaitForFirstConsumer` 用于带可用区/节点拓扑的盘）、`allowVolumeExpansion`；
- **PersistentVolumeClaim / PersistentVolume**：容量、访问模式（`ReadWriteOnce` / `ReadOnlyMany` / `ReadWriteMany` / `ReadWriteOncePod`）、StorageClass；
- **CSINode**：节点侧驱动注册与拓扑信息。

```yaml
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: fast-rwx
provisioner: cephfs.csi.ceph.com
volumeBindingMode: Immediate
allowVolumeExpansion: true
reclaimPolicy: Retain
parameters:
  clusterID: ceph-cluster
  fsName: cephfs
  pool: cephfs_data
  secretName: ceph-csi-config
```

### AI 场景怎么选

| 需求 | 推荐访问模式 | 常见方案 |
| --- | --- | --- |
| 多 GPU 节点共享数据集 / 代码 | `ReadWriteMany`（POSIX） | CephFS CSI、JuiceFS CSI、NFS |
| 单节点高速 checkpoint / 本地 NVMe | `ReadWriteOnce`（块设备） | 本地盘 + LVM LocalPV、Ceph RBD、云盘 |
| 权重/数据集制品分发 | 不挂载，走对象存储 SDK | S3 / MinIO / OSS，或 CSI 挂载对象存储网关 |
| 数据集版本快照 | VolumeSnapshot | 支持 snapshot 的 CSI 驱动 |

### 常见坑

- **RWX 不是所有驱动都支持**：块存储一般只有 RWO；多个 Pod 同时写一个 RWO 卷会挂载失败或数据损坏；
- **`reclaimPolicy: Delete` 误删数据**：Checkpoint 和数据集卷用 `Retain`，删除 PVC 前先确认数据已备份；
- **挂载超时**：`NodeStageVolume` 卡住要先看节点侧驱动 Pod 日志（DaemonSet）与存储网络连通性；
- **权限问题**：容器内非 root 用户写 PVC 报 `Permission denied`，检查 StorageClass 的 `fsGroup` 策略或挂载权限；
- **吞吐瓶颈**：CSI 只是接入层，性能取决于后端（Ceph 的 PG 数/OSD 介质、云盘的 IOPS 上限），不要在 CSI 层找加速。

---

## Fluid：把数据提前拉到 GPU 旁边 {#fluid}

> 一句话：Kubernetes 原生的数据集编排与缓存层——声明一个 `Dataset`，Fluid 自动调度缓存 Runtime（Alluxio / JindoFS / JuiceFS 等），并通过 FUSE 把缓存挂进训练 Pod，配合数据亲和调度让计算靠近数据。

### 核心对象

| 对象 | 作用 |
| --- | --- |
| `Dataset` | 描述数据源（UFS，如 S3/OSS/HDFS/PVC）与格式、挂载参数；与 Runtime 绑定 |
| `Runtime`（如 `Alluxioruntime`、`JindofsxRuntime`、`ThinRuntime`） | 缓存引擎的部署模板：worker 数量、缓存介质（HDD/SSD/MEM）、容量、副本策略、FUSE 配置 |
| `DataLoad` / `DataMigrate` / `DataProcess` | 预热数据、迁移数据、数据预处理任务 |
| ThinRuntime | 用薄引擎接入任意 FUSE 文件系统（例如把 JuiceFS 等挂进 Fluid 的数据集体系） |

```yaml
apiVersion: data.fluid.io/v1alpha1
kind: Dataset
metadata:
  name: imagenet
spec:
  mounts:
  - mountPoint: s3://datasets/imagenet
    name: imagenet
    options:
      endpoint: http://minio.storage:9000
    encryptOptions:
    - name: accessKeyId
      valueFrom:
        secretKeyRef: {name: minio-cred, key: accessKeyId}
---
apiVersion: data.fluid.io/v1alpha1
kind: AlluxioRuntime
metadata:
  name: imagenet
spec:
  replicas: 4
  tieredstore:
    levels:
    - mediumtype: SSD
      quota: 200Gi
      level: 0
```

### 工作方式与价值

1. Fluid 调度器把 Cache Worker 尽量放到有 GPU 作业的节点上（或按节点池/拓扑分布）；
2. 训练 Pod 通过 Fluid 注入的 FUSE sidecar 挂载 `/data/imagenet`，读请求先命中本地/近端缓存，未命中再回源 S3/OSS/HDFS；
3. `DataLoad` 可在训练开始前主动预热热点数据；
4. 配合调度器的数据亲和（data-aware scheduling），减少"每个人都在从远端读同一份数据"的带宽风暴；
5. 训练加速最便宜的一招：不用改代码、不用动存储，给数据集加一层缓存。

### 常见坑

- **缓存容量算错**：`tieredstore.quota` 是每 Worker 的缓存量，数据集远大于缓存会持续回源，要结合访问模式估计热数据体积；
- **FUSE 性能开销**：缓存命中后仍有 FUSE 路径开销，超大顺序读场景要与直接客户端/对象存储 SDK 对比压测；
- **Runtime 起不来**：节点资源（内存/本地盘）不足或镜像拉取失败，先看 Runtime 的状态与它的 worker 日志。

---

## Ceph：自建统一分布式存储 {#ceph}

> 一句话：一套 RADOS 集群同时提供块（RBD）、文件（CephFS）、对象（RGW）三种接口；自建机房的老牌选择，重运维，但对块设备和统一容量池的支撑最好。

### 架构速记

- **RADOS**：底层对象存储，一切数据最终切成对象存在 OSD 上；
- **MON**：维护集群 Map（monitor map、OSD map、CRUSH map 等），需要奇数个保持 quorum；
- **OSD**：每个磁盘一个 OSD 守护进程，负责数据存储、复制、恢复；
- **MGR**：指标、仪表盘与插件（如 RGW 管理）；
- **MDS**：CephFS 的元数据服务（多个 Active/Standby，文件多时先看 MDS）；
- **RGW**：RADOS Gateway，提供 S3/Swift 兼容对象接口；
- **CRUSH**：按规则把 PG 映射到 OSD；数据分布与故障域靠它，不靠中心元数据服务器。

### 在 K8s 里的部署方式

常见是 **Rook Operator**（`CephCluster`、`CephBlockPool`、`CephFilesystem`、`CephObjectStore` 以及对应的 StorageClass），CSI 驱动由 Rook 部署；也可以用 cephadm 在集群外独立部署 Ceph，再在 K8s 里单独装 Ceph CSI（`rbd.csi.ceph.com`、`cephfs.csi.ceph.com`）。

### 三种接口与 AI 负载的匹配

| 接口 | 特点 | 适合 |
| --- | --- | --- |
| RBD（块） | 单挂载高吞吐，RWO；支持快照/克隆 | 单节点 checkpoint、训练中间数据、临时 scratch |
| CephFS（文件） | POSIX，RWX；依赖 MDS 元数据服务 | 多节点共享数据集、代码、模型目录 |
| RGW（对象） | S3 兼容，无限扩展；HTTP 协议 | 模型仓库、数据集归档、MLflow/KFP 产物 |

### 性能与排障要点

- **PG 数量**：PG 太少分布不均，太多影响恢复；部署前按 OSD 数量规划 `pg_num` / `pg_autoscaler`；
- **介质**：BlueStore 直接管理裸盘（NVMe 优先）；HDD 做容量池，纠删码适合冷数据，三副本适合高性能块；
- **CephFS 的元数据瓶颈**：海量小文件（如数亿张图片）训练时，先看 MDS 延迟与 `mds_max_file_size`/客户端缓存，必要时用小文件合并格式（WebDataset / TFRecord / RecordIO）；
- **客户端版本**：内核 RBD 客户端版本老会踩兼容坑，K8s 里优先用 CSI 挂载而不是节点直接 `mount`；
- **不要混淆**：RBD 不是共享文件系统，多挂载只有只读或 `rwxa` 等受限模式。

---

## MinIO：S3 兼容对象存储的默认底座 {#minio}

> 一句话：轻量 S3 兼容对象存储，几乎所有训练框架、推理引擎与服务框架都优先支持 S3 协议；集群内自建时，它是模型权重与数据集最常见的落点。

### 部署形态

- **单机/单盘**：开发测试用，无高可用；
- **分布式纠删码（Erasure Code）**：最少 4 个节点/盘，按一组驱动（erasure set）做条带与校验；允许一定数量盘/节点故障；读修复与奇偶校验开销与 `parity` 配置相关；
- **K8s**：StatefulSet + PVC（每 Pod 一块盘），或使用社区 Operator 以 `Tenant` CRD 管理；
- 客户端：`mc`（`mc alias set myminio http://minio:9000 access key secret`、`mc mb`、`mc cp`、`mc admin info`），SDK 走 S3 API。

### 与 AI 链路的对接点

- **KServe**：`storageUri: s3://models/...` 由存储初始化器下载权重；
- **KFP / Argo Workflows**：流水线产物与 Artifact Repository（`artifactRepository` 指向 MinIO bucket）；
- **MLflow**：`--default-artifact-root s3://mlflow/`；
- **训练**：数据集以 S3 接口读取（`boto3`、`s3fs`、`fsspec`），Checkpoint 写入后由其他节点拉取；
- **推理**：模型权重与 tokenizer 放到 bucket，由模型缓存/下载组件拉到本地 NVMe。

### 常见坑

- **对象存储不是文件系统**：不能直接 `open()` 读文件，必须走 SDK 或挂 FUSE（性能与语义都不同）；
- **单桶热点**：所有任务读同一个 bucket 的同一个对象，带宽会成为瓶颈，按数据集分桶或加本地缓存（Fluid）；
- **纠删码容量与性能权衡**：`parity` 越高可用容量越少、写放大越大，训练 checkpoint 写入频繁时要压测；
- **许可与发行版**：MinIO 社区版与商业版的发行策略近年变化较快，生产环境先确认版本来源与升级路径；
- **认证信息**：Access Key/Secret 放 Secret，别写进 YAML 或镜像；按 bucket 粒度做最小权限策略。

---

## 相关阅读

- [AI 存储：训练 I/O 和推理 KV Cache 的数据底座](../storage/README.md)
- [JuiceFS 分布式文件系统](../storage/juicefs/README.md)
- [DeepSeek 3FS 设计笔记](../storage/deepseek_3fs/01_deepseek_3fs_design_notes.md)
- [模型仓库与特征存储：Model Registry、Hugging Face Hub、MLflow、Feast](../../05_model_training_and_fine_tuning/model_registry_and_features.md)