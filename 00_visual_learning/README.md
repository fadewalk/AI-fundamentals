# 可视化学习课程 · AI Fundamentals 小白版

> **📢 本课程已发展为独立站点**：[AI Infra 可视化学习课程](https://fadewalk.github.io/ai-infra-visual-course/)（源码 [fadewalk/ai-infra-visual-course](https://github.com/fadewalk/ai-infra-visual-course)），后续更新都在那边进行；本目录为首批内容存档。

> **写给谁**：有 Linux / Kubernetes / 云原生基础的工程师（SRE、运维、平台工程），熟悉 CPU / 内存 / 操作系统，但对 GPU 训练、推理、调度陌生，想转入 AI SRE / AI Infra 方向。
>
> **是什么**：对原仓库每个章节的"小白化"重述——动画、流程图、类比、测验，先建立直觉再回原文深入。**目录与原仓库一比一对齐**，每章一个小节，每篇原文都有对应的可理解版本（交互 HTML 或导读 Markdown）。
>
> **怎么用**：浏览器直接打开 HTML（双击即可，无任何依赖），或从本页目录点进去。每课 10~15 分钟，课末测验自检，"延伸阅读"链回硬核原文。

---

## 一、入门四课（✅ 已完成，从这里开始）

| 课 | 内容 | 打开 |
| --- | --- | --- |
| 第 1 课 | **GPU 是什么** —— CPU vs GPU 赛跑动画、SM/Warp/显存带宽/Tensor Core 六关键词、为何 AI 吃 GPU | [打开](01_hardware_architecture/01_gpu_vs_cpu.html) |
| 第 2 课 | **训练是怎么回事** —— 训练循环步进、梯度下降与学习率（可调参）、8 卡环形 AllReduce 动画、7B 显存账 | [打开](05_model_training_and_fine_tuning/01_training_loop.html) |
| 第 3 课 | **推理是怎么回事** —— Prefill/Decode 动画、KV Cache 开关对比、并发×显存红线、TTFT/TPOT | [打开](09_inference_system/01_inference_pipeline.html) |
| 第 4 课 | **K8s 上跑 GPU** —— Pod 申请 GPU 的 6 步旅程、整卡/时间切片/MPS/MIG 四模式对比、SRE 概念映射表、故障速查 | [打开](04_cloud_native_ai_platform/01_k8s_gpu.html) |

## 二、六阶段学习路径（SRE → AI SRE / AI Infra）

| 阶段 | 目标 | 学什么 | 对应课程 / 原仓库 |
| --- | --- | --- | --- |
| 0 · 建立直觉 | 1 小时看懂全景 | GPU、训练、推理、调度四大块 | **本目录入门四课** |
| 1 · 硬件 | 看懂一块卡和它的总线 | SM/Tensor Core、NVLink、PCIe、GPUDirect、延迟金字塔 | [01_hardware_architecture](../01_hardware_architecture/README.md) |
| 2 · 单机运维 | nvidia-smi 时代的基本功 | 利用率误区、DCGM、健康检查、XID 故障 | [03_ai_cluster_ops/01_gpu_ops](../03_ai_cluster_ops/01_gpu_ops/README.md) |
| 3 · 集群与云原生 | 你的主场移植到 GPU | Device Plugin、HAMi/Kueue、Gang Scheduling、IB 网络、NCCL | [04_cloud_native_ai_platform](../04_cloud_native_ai_platform/README.md) + [03 集群](../03_ai_cluster_ops/README.md) |
| 4 · 训练 | 看懂训练作业在干什么 | 并行策略（DP/TP/PP）、checkpoint、SFT、显存账 | [05_model_training](../05_model_training_and_fine_tuning/README.md) + [09 并行可视化](../09_inference_system/parallelism/parallelism_visual.html) |
| 5 · 推理 | 看懂推理系统三大矛盾 | Prefill/Decode、KV Cache、PagedAttention、vLLM/SGLang | [09_inference_system](../09_inference_system/README.md) |
| 6 · 成本与容量 | 用 CFO 语言说话 | token 成本、KV 容量规划、$/token | [09.6 成本](../09_inference_system/README.md#96-推理成本与容量规划) |

**自测标准**：能对同事讲清楚 —— ① 为什么训练 7B 模型一张 80GB 卡放不下；② 为什么 decode 慢在带宽不在算力；③ `nvidia.com/gpu` 从 Pod 到卡经过了谁；④ GPU-Util 90% 为什么不代表忙。答不上来就回到对应课重看动画。

## 三、全量章节映射总表（与原仓库 1:1）

> 状态：✅ 已有小白版 · 🕐 待制作（P1 = 下一批优先，与转岗直接相关；P2 = 次优先；P3 = 后置）。
> 本表由总门户统一维护；每完成一批更新一次状态。

### 01_hardware_architecture（硬件架构与互连）— [原目录](../01_hardware_architecture/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| 深入理解 GPU 架构 | [第 1 课：GPU 是什么](01_hardware_architecture/01_gpu_vs_cpu.html) | ✅ |
| AI 基础设施延迟金字塔 | 🕐 P1 · 计划形式：分层交互图（寄存器→HBM→PCIe→NVLink→IB） | 🕐 |
| PCIe 总线技术大全 / P2PDMA / CXL 系列 | 🕐 P1 · 计划形式：带宽对比动画 + "绕不绕 CPU"流程图 | 🕐 |
| NVLink 技术入门 / NVLink-C2C / GB300 NVL72 | 🕐 P1 · 计划形式：卡间互连拓扑动图 | 🕐 |
| GPUDirect P2P / RDMA / Storage | 🕐 P1 · 计划形式：有/无 GPUDirect 的数据路径对比动画 | 🕐 |
| TPU 101 / GPGPU vs NPU / Ascend950 | 🕐 P2 · 计划形式：三类芯片对比卡片 | 🕐 |

### 02_gpu_programming（GPU 编程基础）— [原目录](../02_gpu_programming/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| GPU 编程入门 / CUDA 核心概念 / CUDA 流 | 🕐 P1 · 计划形式：线程网格动画 + 流并发时间轴（仓库已有 [gpu-memory-visual](../02_gpu_programming/02_cuda/gpu-memory-visual.html) 等可先用） | 🕐 |
| SIMT vs Tile-Based | 🕐 P2 | 🕐 |
| nvbandwidth / Nsight 调优 | 🕐 P2 | 🕐 |

### 02_npu_programming（华为 NPU）/ 02_dpu_programming（DPU）

| 内容 | 小白版 | 状态 |
| --- | --- | --- |
| NPU 14 个子模块（环境→微架构→推理→微调） | 🕐 P2 · 建议先做"昇腾 vs CUDA 生态对照表"一篇统领 | 🕐 |
| DOCA 编程入门 | 🕐 P3 | 🕐 |

### 03_ai_cluster_ops（AI 集群运维与通信）— [原目录](../03_ai_cluster_ops/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| GPU 运维三件套（device query / nvidia-smi / nvtop） | [单机运维小白速查](03_ai_cluster_ops/01_gpu_ops_xiaobai.md) | ✅ |
| GPU 利用率误区 / 健康检查 / 驱动故障 | 同上速查已覆盖主干；深度版 🕐 P1 | 🕐 |
| IB 网络理论 / 健康检查 | 🕐 P1 · 计划形式：RDMA vs TCP 数据路径动画 | 🕐 |
| NCCL 理论 / 实战 | 🕐 P1 · 第 2 课 AllReduce 动画已打底 | 🕐 |
| GPU 调度问题总览 / Gang Scheduling | 🕐 P1 · 第 4 课已打底 | 🕐 |
| 中国数据中心模型精读 | 🕐 P3 | 🕐 |

### 04_cloud_native_ai_platform（云原生 AI 平台）— [原目录](../04_cloud_native_ai_platform/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| K8s GPU 管理全景 / Device Plugin / Container Toolkit | [第 4 课：K8s 上跑 GPU](04_cloud_native_ai_platform/01_k8s_gpu.html) | ✅ |
| Kueue + HAMi / GPU 虚拟化四部曲 / KAI vs HAMi | 🕐 P1 · 计划形式：切分模式交互（第 4 课四模式扩展） | 🕐 |
| LWS / llm-d 分布式推理调度 | 🕐 P2 | 🕐 |
| JuiceFS / 3FS / ICMS 存储三篇 | 🕐 P2 | 🕐 |

### 05_model_training_and_fine_tuning（训练与微调）— [原目录](../05_model_training_and_fine_tuning/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| 训练循环 / 梯度下降 / AllReduce / 显存账 | [第 2 课：训练是怎么回事](05_model_training_and_fine_tuning/01_training_loop.html) | ✅ |
| SFT 微调实战 / 垂域微调 | 🕐 P1 · 计划形式：LoRA 显存对比计算器 | 🕐 |
| 70B 从零训练四部曲 / RL 后训练 | 🕐 P2 | 🕐 |

### 06_llm_theory_and_fundamentals（LLM 理论）

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| Transformer 架构详解 | 🕐 P1 · 计划形式：token 流经各组件动画（仓库已有 [transformer_block_visual](../06_llm_theory_and_fundamentals/llm_basic_concepts/transformer/transformer_block_visual.html) 可先用） | 🕐 |
| Tokenizer / Embedding / MoE / 量化 | 🕐 P2 · MoE/量化原文已有可视化指南 | 🕐 |
| Scaling Laws / CoT / 幻觉 / 评估 / 文件格式 | 🕐 P3 | 🕐 |

### 07_rag_and_tools（RAG）/ 08_agentic_system（智能体）/ 98_llm_programming（LLM 编程）/ 11_ai_native_everything

| 内容 | 小白版 | 状态 |
| --- | --- | --- |
| RAG 基础 / GraphRAG / 文档解析 | 🕐 P3 · 计划形式：RAG 检索流程图 | 🕐 |
| Agent 理论 / MCP / 上下文工程 / 记忆系统 | 🕐 P3 | 🕐 |
| Spring AI / LangGraph / 工作流编排 | 🕐 P3 | 🕐 |

### 09_inference_system（推理系统）— [原目录](../09_inference_system/README.md)

| 原文章 | 小白版 | 状态 |
| --- | --- | --- |
| Prefill / Decode / KV Cache 基础 | [第 3 课：推理是怎么回事](09_inference_system/01_inference_pipeline.html) | ✅ |
| 并行策略 DP/TP/PP/EP | 原文已有[交互可视化](../09_inference_system/parallelism/parallelism_visual.html)，小白导读 🕐 P1 | 🕐 |
| PagedAttention / Prefix Caching / Continuous Batching | 🕐 P1 · 第 3 课已打底 | 🕐 |
| KV Cache 容量规划 / 成本分析（$/token） | 🕐 P1 · 计划形式：并发-显存计算器 | 🕐 |
| vLLM / SGLang 源码系列（30+ 篇） | 🕐 P2 · 每系列先做"一张图看懂引擎架构" | 🕐 |
| LMCache / Mooncake / Tair / DeepInfer | 🕐 P2 | 🕐 |
| 参考设计 15 篇 / 部署实践 | 🕐 P3 | 🕐 |

### 10_ai_related_course（课程）/ 99_misc（杂项）

| 内容 | 小白版 | 状态 |
| --- | --- | --- |
| AI Infra 90 分钟入门讲座 / Token Factory | 🕐 P2 · 本身就是入门向，做导读即可 | 🕐 |
| mac 跑大模型 / Ollama / 书单 | 🕐 P3 | 🕐 |

## 四、GitHub 上值得跟的学习仓库

| 仓库 | 是什么 | 对你的用法 |
| --- | --- | --- |
| [datawhalechina](https://github.com/datawhalechina)（Datawhale） | 中文开源学习社区，按技能组织的教程仓库 + 组队学习 | 重点看 `happy-llm`（从零理解 LLM）、`llm-cookbook`（吴恩达课汉化）、`self-llm`（各模型 Linux 部署复现） |
| [microsoft/AI-System](https://github.com/microsoft/AI-System) | 微软《AI 系统》课程，系统视角讲 AI 栈 | 和本仓库 01/03/09 章互补，课件质量高 |
| [chenzomi12/AISystem](https://github.com/chenzomi12/AISystem) | ZOMI 酱 AI 系统全栈（本仓库已收录） | 配 B 站视频，硬件→编译器→推理 |
| [xlite-dev/CUDA-Learn-Notes](https://github.com/xlite-dev/CUDA-Learn-Notes) | 200+ CUDA 优化内核 | 想写 Kernel 时再看，运维向可跳过 |
| [NVIDIA/k8s-device-plugin](https://github.com/NVIDIA/k8s-device-plugin) · [Project-HAMi/HAMi](https://github.com/Project-HAMi/HAMi) | 生产组件源码 | 配合本仓库第 4 课与 gpu_manager 专题读源码 |
| [codecrafters-io/build-your-own-x](https://github.com/codecrafters-io/build-your-own-x) | "自己动手写 X"合集 | 想做学习项目时选材（如 build your own database/redis 思路迁移到 KV Cache） |
| [Egonex-AI/Understand-Anything](https://github.com/Egonex-AI/Understand-Anything) | 把代码库变成交互式知识图谱的 Claude Code 插件（87k★） | **不是教程，是工具**：装好后对 vLLM 或本仓库跑 `/understand`，用图谱导览陌生代码；入门阶段不必依赖 |

## 五、制作规范（供后续批量生产对齐）

- **目录**：`00_visual_learning/<原目录名>/`，与原仓库一一对应；每章一个 `README.md` 导读。
- **形态**：概念/流程类 → 单文件交互 HTML（原生 JS/CSS，无外部依赖，可离线、可 GitHub Pages）；梳理/速查类 → Markdown 导读（含类比表与"下一步读什么"）。
- **结构**：每课固定六段 —— ① 这课解决什么问题 ② 动手交互 ③ 关键词卡（含 SRE 记忆锚点）④ 与原硬核文章的差异声明 ⑤ 小测验 ⑥ 延伸阅读链接回原文。
- **数字口径**：示例数字标注"厂商口径 / 估算"，与本仓库写作规范一致。
- **进度**：完成一批更新本表状态 + 对应章节 README；总门户不改结构只改状态。
