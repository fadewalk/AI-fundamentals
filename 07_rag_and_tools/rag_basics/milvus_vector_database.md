# 向量数据库 Milvus：架构、索引与在 RAG 里的位置

RAG 链路的检索层负责回答"给定这个问题，应该把哪几段上下文喂给模型"。当文档量从几千涨到几千万、还要带标量过滤、多租户隔离与实时更新时，向量检索就需要一个专门的系统——**Milvus** 是开源生态里最常被提到的一个。

它和前面那些组件不在一个层面：Milvus 是 **有状态数据系统**，关心的是索引、段合并、查询节点内存、一致性与副本。

---

## 架构：计算存储分离 {#milvus}

Milvus 2.x 按云原生数据库的经典思路拆成四层：

| 层 | 组件 | 职责 |
| --- | --- | --- |
| 接入层 | Proxy | 统一入口：校验请求、路由到对应 Coordinator、返回结果 |
| 协调层 | Root / Data / Query / Index Coordinator | 元数据管理、数据分配、查询调度、索引构建调度 |
| 执行层 | Query Node、Data Node、Index Node | 查询、写入与流式消费、构建向量索引；可独立水平扩展 |
| 存储层 | 元数据（etcd）、对象存储（MinIO/S3）、消息队列（Pulsar/Kafka/Woodpecker） | 元数据、段数据与日志 |

- **存算分离**：向量索引与数据保存在对象存储，Query Node 通过 `load` 把需要的段加载进内存提供服务；
- **日志即数据**：写入走消息队列，Data Node 消费后落成不可变的**段（Segment）**，小段通过 compaction 合并成大段，后续建立索引；
- **独立扩展**：读多就加 Query Node 副本，写入多就加 Data Node，索引构建慢加 Index Node。

### 部署形态

- **Milvus Lite**：嵌入式 Python 包，开发/小规模验证，不包含集群组件；
- **Standalone**：单进程 Docker Compose，适合测试与小规模生产；
- **Distributed（集群）**：K8s 上用 **Milvus Operator**（`Milvus` CRD 定义 components：`queryNode`、`dataNode`、`indexNode`、`proxy`、etcd、MinIO、Pulsar/Kafka，各自 replicas 与资源）或 Helm 部署；
- GPU：Query Node 支持 GPU 索引（如 `GPU_CAGRA`、`GPU_IVF_FLAT`、`GPU_IVF_PQ`），在集群里给 Query Node 申请 `nvidia.com/gpu`，并用对应的 GPU 索引类型建索引。

---

## 数据模型与使用

### 基本对象

```python
from pymilvus import MilvusClient

client = MilvusClient(uri="http://milvus.milvus:19530")

client.create_collection(
    collection_name="docs",
    dimension=768,
    metric_type="COSINE",
    auto_id=True,
)

client.insert(collection_name="docs", data=[
    {"text": "Kueue 的 ClusterQueue 与 LocalQueue", "embedding": emb_1, "source": "atlas"},
    {"text": "DRA 用 ResourceClaim 描述设备需求", "embedding": emb_2, "source": "atlas"},
])

client.create_index(
    collection_name="docs",
    index_params=client.prepare_index_params(
        field_name="embedding",
        index_type="HNSW",
        metric_type="COSINE",
        params={"M": 16, "efConstruction": 200},
    ),
)

hits = client.search(
    collection_name="docs",
    data=[query_emb],
    limit=5,
    search_params={"params": {"ef": 128}},
    filter="source == 'atlas'",
)
```

### 关键概念

- **Collection / Field / Partition**：集合是表，字段有主键、向量与标量；Partition 可按租户/时间切片，查询时指定 partition 减少扫描量；
- **索引类型**：
  - `HNSW`：图索引，高召回、内存占用较高，适合中小规模低延迟；
  - `IVF_FLAT` / `IVF_SQ8` / `IVF_PQ`：倒排聚类 + 压缩量化，内存友好，牺牲部分召回；
  - `DISKANN`：SSD 图索引，大规模省内存；
  - GPU 索引（`GPU_CAGRA`、`GPU_IVF_*`）：用 GPU 建索引与查询加速，需要 Query Node 有显卡；CAGRA 构建快、高吞吐；
- **度量**：`L2`、`IP`、`COSINE`——embedding 用归一化后的向量时 COSINE 与 IP 基本等价，选型要和 embedding 模型的训练方式一致；
- **一致性等级**：`Strong`、`Bounded`（默认，有界延迟）、`Session`、`Eventually`——要求"写入立即可搜"用 Session/Strong，批量导入后查询用 Bounded 即可；
- **load / release**：集合加载进 Query Node 内存后才能查询；集群模式要关注 Query Node 内存规格与副本数（`replica_number` 提高查询可用性与吞吐）。

---

## 在 RAG 链路里的位置

```
文档 → 解析/分块 → Embedding 模型 → 写入 Milvus（向量 + 标量 + 原文 ID）
用户问题 → Embedding → Milvus 检索（top-k + 标量过滤）→ Rerank → 拼进 Prompt → 生成
```

和 RAG 其他部分的协作：

- **分块与 embedding**：切分策略与 embedding 维度决定 collection schema，换 embedding 模型等于要重建 collection；
- **标量过滤**：`filter` 表达式做权限/来源过滤（如租户 ID、文档日期），把权限控制放在检索阶段，避免把不该看的内容拼进 prompt；
- **混合检索**：Milvus 2.5+ 支持稠密 + 稀疏向量的多路检索融合（RRF/加权），适合"关键词精确匹配 + 语义召回"并存的场景；
- **Rerank**：Milvus 返回候选后交给 rerank 模型二次排序，检索召回率不够时先调索引参数，不是先换 reranker。

---

## 选型与调优要点

| 关注点 | 建议 |
| --- | --- |
| 规模 < 100 万向量 | 单机 Milvus Lite / Standalone 足够，先别上集群 |
| 千万级以上 | 集群模式，按内存规划 Query Node：HNSW 常驻内存，PQ/DiskANN 换内存空间 |
| 召回率下降 | 查 `ef`（HNSW 搜索宽度）、`nprobe`（IVF 扫描簇数）、分段合并是否完成、索引构建进度 |
| 查询延迟抖动 | Query Node  GC / 段合并 / 大 `top-k` 与标量过滤都会放大延迟；看 Query Node 指标与 segment 数 |
| 写入后搜不到 | 检查一致性等级与 `flush`；数据写入到可搜有延迟 |
| GPU 利用率低 | GPU 索引主要在查询密集时才有意义，低 QPS 场景 GPU 反而浪费 |

### 常见坑

- **collection 建完后忘了 load**：集群模式直接 `search` 报 `collection not loaded`；
- **标量过滤没有过滤字段的索引**：大集合上的高选择性过滤会变成全扫描，给过滤字段建标量索引或做 partition key；
- **内存没算够**：把 HNSW 索引的段数据估小，Query Node OOM 重启，查询整体抖动；
- **把 Milvus 当 OLTP 用**：高频单条更新/删除不适合，向量数据库面向"批量写入 + 读取为主"，更新走 upsert + 段合并；
- **忽略备份**：对象存储 + etcd 的备份策略要单独配，向量索引可以重建，原始数据丢了就真没了。

---

## 相关阅读

- [RAG 基础](README.md) — 分块、embedding 与整体链路；
- [RAG 策略对比](rag_comparison.md) — 不同 RAG 架构下检索层的位置；
- [中文 RAG Embedding 模型选型](chinese_rag_embedding_model_selection.md) — 维度与检索质量如何影响 collection 设计；
- [AI 平台与模型服务](../../04_cloud_native_ai_platform/k8s/11_serving_platforms.md) — 检索之后生成阶段的模型服务。