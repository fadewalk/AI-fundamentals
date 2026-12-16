# 推理服务平台：KServe、Knative、Ray Serve、NVIDIA Triton 与 AIBrix

推理栈里最容易混淆的一点，是 **引擎** 和 **服务框架** 不是一回事：

- **推理引擎**（vLLM、SGLang、TensorRT-LLM）负责"一个模型怎么跑得快"：显存管理、PagedAttention、连续批处理、并行切分；
- **服务框架 / 控制面**（KServe、Knative、Ray Serve、Triton、AIBrix）负责"请求怎么进来、副本怎么扩、版本怎么切、能不能缩到零、多模型怎么编排"。

同一个引擎可以放在不同控制面后面；同一个控制面也可以托管不同引擎。这一篇按它们在链路里的不同位置来梳理。

---

## KServe：Kubernetes 原生的模型服务 CRD {#kserve}

> 一句话：用 `InferenceService` 声明"我要服务一个模型"，控制器负责创建 Deployment 或 Knative Service、挂载模型、暴露 OpenAI/KServe V2 兼容接口。

### 核心对象

| 对象 | 作用 |
| --- | --- |
| `InferenceService` | 一个可服务的推理端点，包含 `predictor`、可选 `transformer`、可选 `explainer` |
| `ServingRuntime` / `ClusterServingRuntime` | 可复用的运行时模板（镜像、启动命令、支持的模型格式），例如 HuggingFace、vLLM、Triton、ONNX |
| `LLMInferenceService` | 新版面向 vLLM 的大模型服务封装（P/D 分离、LWS 等能力的入口） |
| `InferenceGraph` | 把多个 InferenceService 串成 DAG（预处理 → 推理 → 后处理） |

### 两种部署模式

- **Serverless（默认）**：为每个 InferenceService 创建 Knative Service，支持缩容到零与按流量比例切分；
- **RawDeployment**：直接创建标准 Deployment + Service + HPA，不依赖 Knative，冷启动稳定、适合大模型常驻服务。

### 示例

```yaml
apiVersion: serving.kserve.io/v1beta1
kind: InferenceService
metadata:
  name: llama-3-8b
  namespace: inference
spec:
  predictor:
    model:
      modelFormat:
        name: huggingface
      storageUri: s3://models/llama-3-8b
      resources:
        requests:
          cpu: "8"
          memory: 32Gi
        limits:
          nvidia.com/gpu: 1
```

- `storageUri` 支持 S3 / GCS / PVC / Hugging Face 等协议，由存储初始化器或模型缓存机制把权重拉到本地，避免每个 Pod 重复下载；
- 协议上支持 KServe V2（OpenAI 兼容扩展由运行时决定），监控指标按 KServe 约定暴露（`request_total`、`request_latency` 等）；
- 与 Knative 的关系：Serverless 模式把 Knative Service 当执行底座；RawDeployment 模式你可以自己配 HPA/KEDA。

---

## Knative Serving：请求驱动的扩缩与版本切分 {#knative}

> 一句话：把每个工作负载版本变成一个 Revision，用流量切分做灰度；用 KPA 实现并发驱动的扩缩容，包括缩到零。

### 对象模型

```
InferenceService / Service
        └── Configuration ──► Revision（不可变的版本，每个 Revision 一个 Deployment）
        └── Route（按百分比把流量分到多个 Revision）
```

- **Revision**：不可变，每个版本一个 Kubernetes Service（按请求量自动扩缩）；
- **Autoscaler（KPA）**：按每 Pod 并发目标（`containerConcurrency`）、RPS 或 CPU 扩缩；从 0 扩容时由 **Activator** 缓冲请求，等 Pod 就绪后转发；
- **Queue-proxy**：每个 Pod 内置 sidecar，做并发控制、指标上报与超时管理；
- **网络层**：Kourier、Contour、Istio 或 Gateway API（按集群选择）；
- **缩容到零**：`minScale` 的默认值就是 0，`minScale=1` 常驻需要改注解（`autoscaling.knative.dev/min-scale`）。

### 在 GPU 推理里的现实边界

- 大模型镜像几十 GB，从零启动的冷启动时间是"拉镜像 + 加载权重 + 初始化显存"，分钟级；所以 vLLM/TensorRT-LLM 这类常驻服务通常设 `minScale=1` 或改用 KServe RawDeployment；
- 真正能把 scale-to-zero 用起来的是小模型、低频率模型（例如内部文档分类、小参数量 embedding 模型），配合节点镜像预热与模型缓存；
- 流量切分（`traffic` 里按百分比或 tag 分流）是灰度/回滚的常用手段，每次改动生成新 Revision，没有就绪前旧 Revision 继续承压。

---

## Ray Serve：Python 原生服务编排 {#rayserve}

> 一句话：用 Python 对象描述推理服务，多个 Deployment 通过 handle 组合；副本、批处理、路由都交给 Ray，部署在 KubeRay 的 RayService 里。

### 核心写法

```python
from ray import serve

@serve.deployment(num_replicas=2, ray_actor_options={"num_gpus": 1})
class Embedder:
    def __call__(self, request):
        return {"ok": True}

serve.run(Embedder.bind())
```

- **Deployment**：一个 Python 类就是一个服务副本，支持 `num_replicas`、自动扩缩指标（Ray 侧 metrics）与资源声明；
- **组合**：服务 A 拿到服务 B 的 handle 直接调用，检索 + 重排 + 生成的链路可以在一个 Python 进程模型里写出来；
- **Ingress**：FastAPI 应用负责 HTTP 入口、批处理与参数分发；Ray Serve LLM 提供 OpenAI 兼容接口；
- **运行载体**：KubeRay 的 `RayService` 负责 RayCluster + Serve 应用的生命周期与零停机升级（见 [训练编排](09_training_orchestration.md)）。

适合复合推理链路（多模型串接、Python 后处理多）和算法团队自己维护服务的场景。它不负责节点扩缩，副本扩出来没有 GPU 时仍然要靠 Karpenter / Cluster Autoscaler 补节点。

---

## NVIDIA Triton：多框架推理服务的老牌选手 {#triton}

> 一句话：面向多模型、多后端的通用推理服务：同一进程托管 TensorRT、ONNX、PyTorch、Python 后端，支持动态批处理与 ensemble。

### 模型仓库结构

```
model_repository/
└── resnet50/
    ├── config.pbtxt
    ├── 1/
    │   └── model.onnx
    └── 2/
        └── model.onnx
```

`config.pbtxt` 声明后端类型、输入输出张量、`max_batch_size`、实例组并发数（`instance_group`）等。

### 关键能力

- **多种后端**：TensorRT、ONNX Runtime、PyTorch（LibTorch）、TensorFlow、Python（自定义前后处理）、OpenVINO、FIL，以及 LLM 后端（TensorRT-LLM、vLLM 等）；
- **动态批处理（Dynamic Batching）**：在服务端把短时间内到达的请求合成一个 batch，提高 GPU 利用率；
- **Ensemble**：把多个模型和前后处理节点串成 DAG，一次请求完成预处理→检测→后处理；
- **协议**：HTTP/gRPC，支持 KServe V2 协议与 C API；
- **指标**：原生 Prometheus 指标（`nv_inference_*`），推理延迟、队列、批大小可直接进 Grafana。

### 和 vLLM / SGLang 怎么选

- 传统模型（CV/推荐/向量模型、ONNX/TensorRT 产物）多模型混布、需要 ensemble 和动态批处理 → Triton；
- 大语言模型需要连续批处理、PagedAttention、前缀缓存 → vLLM / SGLang，或 Triton 的 TensorRT-LLM 后端；
- Triton 在 K8s 上没有一等公民 Operator，通常以 Deployment 形式部署；KServe 里有 Triton 的 ServingRuntime 集成。

---

## AIBrix：面向 LLM 的 Kubernetes 控制面 {#aibrix}

> 一句话：字节跳动开源的云原生 LLM 推理控制系统，围绕 vLLM 补齐网关路由、分布式 KV 缓存、LLM 感知弹性与运行时。

它的模块划分与 llm-d 的思路接近：

- **Gateway 插件**：基于 Envoy `ext_proc` 做推理感知路由（前缀缓存命中、LoRA 适配、模型版本分流）；
- **分布式 KV Cache**：KV 缓存卸载/共享，降低 P/D 之间的重复计算与显存占用（具体复用 LMCache 等机制）；
- **Autoscaler**：按 LLM 特定指标（队列长度、KV 缓存使用率、TTFT）伸缩副本；
- **运行时与模型分发**：模型缓存、镜像预热与 GPU 侧共享能力，减少多副本重复加载。

如果团队已经在用 vLLM 且想要一套"控制面 + 路由 + 缓存 + 弹性"的参考实现，AIBrix 是值得读的工程样本；不过它的迭代速度快，落地前要锁定版本并核对与 vLLM 版本的兼容性。

---

## 一张选型表

| 组件 | 位置 | 强项 | 注意点 |
| --- | --- | --- | --- |
| KServe | K8s 模型服务 CRD | `InferenceService` 统一模型交付，Serverless/Raw 双模式 | Serverless 模式依赖 Knative；大模型常用 RawDeployment |
| Knative | 无服务器服务运行时 | 缩到零、流量切分、Revision 不可变 | 大模型冷启动慢，常驻服务需 `minScale` |
| Ray Serve | Python 服务编排 | 多模型组合、批处理、Python 生态 | 不负责节点伸缩；依托 KubeRay |
| NVIDIA Triton | 多框架推理服务 | 多后端、动态批处理、ensemble、指标完善 | 无 K8s Operator；LLM 场景要另配后端 |
| AIBrix | LLM 推理控制面 | 前缀感知路由、分布式 KV、LLM 扩缩 | 新项目，版本兼容需谨慎验证 |

---

## 相关阅读

- [vLLM + LWS：Kubernetes 上的多机多卡推理方案](04_lws_intro.md)
- [云原生高性能分布式 LLM 推理框架 llm-d 介绍](05_llm_d_intro.md)
- [推理服务架构设计](../../09_inference_system/reference_design/06-推理服务架构设计.md)
- [vLLM 推理系统](../../09_inference_system/vllm/README.md)