# 从 NFD 到 DRA：Kubernetes 如何描述与分配异构设备

`Device Plugin` 把 GPU 变成了一个可计数的扩展资源（`nvidia.com/gpu: 1`），这是 K8s 跑 GPU 的第一层基础。但它留下两个结构性缺口：

1. **节点描述不足**：调度器只知道节点有 8 张卡，不知道是哪一款、驱动什么版本、挂在哪个 NUMA 节点、PCIe 拓扑怎么连。
2. **分配语义太弱**：只能表达"给我 N 张卡"，不能表达"要一张显存 ≥ 40GiB、和网卡同 PCIe Switch 的卡"，具体分配哪个设备由 kubelet 侧的 Device Plugin 决定，调度器不参与。

前一个缺口由 **Node Feature Discovery（NFD）** 补，后一个缺口由 **Dynamic Resource Allocation（DRA）** 补。两者合起来，才是异构集群调度的完整前提。

---

## Node Feature Discovery（NFD）：给节点贴标签 {#nfd}

> 做的是什么：探测每个节点的 CPU 指令集、内核、OS、PCI/USB 设备、自定义特征，写成 `feature.node.kubernetes.io/` 前缀的 Node Label，供调度器用 `nodeSelector` / `nodeAffinity` 选节点。

### 架构

| 组件 | 形态 | 职责 |
| --- | --- | --- |
| `nfd-master` | Deployment（通常每集群 1 副本） | 接收 worker 上报的特征，汇总后写回 Node 对象的 labels / annotations |
| `nfd-worker` | DaemonSet（每个节点一份） | 运行各类 feature source，本机探测，定期上报 |
| `nfd-topology-updater` | DaemonSet（可选） | 采集 NUMA / CPU / 设备拓扑，生成 `NodeResourceTopology` CRD，供拓扑感知调度器读取 |

worker 的 feature source 按层划分：

- `system`：CPU ID、指令集（AVX512/AMX 等）、内核版本、OS release；
- `pci` / `usb`：扫描 PCI/USB 设备，按 vendor/device ID 判定 GPU、网卡、加速卡；
- `custom`：节点上放 hook 脚本或 drop-in 配置，输出自定义特征；
- `local`：读取节点本地文件作为特征源。

### 标签长什么样

NFD 自身产生的标签都是 `feature.node.kubernetes.io/` 前缀，例如：

- `feature.node.kubernetes.io/cpu-cpuid.AVX512F=true`
- `feature.node.kubernetes.io/pci-10de.present=true`（`10de` 是 NVIDIA 的 PCI vendor ID）
- `feature.node.kubernetes.io/system-os_release.ID=ubuntu`

GPU 的"型号 / 显存 / 驱动版本"这类更贴近调度的标签，通常由 **NVIDIA GPU Feature Discovery（GFD）** 产生，GPU Operator 会把它作为独立 DaemonSet 部署，标签形如：

- `nvidia.com/gpu.product=NVIDIA-H100-80GB-HBM3`
- `nvidia.com/gpu.count=8`
- `nvidia.com/cuda.driver.major=550`

所以实际集群里通常是 **NFD + GFD 一起用**：NFD 描述主机与设备存在性，GFD 描述 GPU 型号与驱动栈。

### 用标签做调度

```yaml
spec:
  template:
    spec:
      nodeSelector:
        nvidia.com/gpu.product: NVIDIA-H100-80GB-HBM3
      containers:
      - name: trainer
        resources:
          limits:
            nvidia.com/gpu: 8
```

排查时先看标签是不是对的：`kubectl get nodes --show-labels | grep nvidia`。标签错了，上层所有 GPU 调度策略、拓扑亲和、共享策略都建在沙子上。

> 注意：NFD 只负责"描述节点"，不参与"分配设备"。调度器读标签做节点筛选，真正设备分配仍然走 Device Plugin 或 DRA。

---

## DRA 动态资源分配：让驱动参与分配 {#dra}

> 做的是什么：把"要一张卡"升级为"要一张满足条件的卡"。工作负载用 `ResourceClaim` 声明结构化需求（属性、容量、拓扑），调度器按 `DeviceClass` 的规则匹配设备，由 DRA 驱动完成设备准备与绑定。

### 核心 API 对象

| 对象 | 作用域 | 谁创建 | 说明 |
| --- | --- | --- | --- |
| `DeviceClass` | 集群级 | 管理员 / 驱动安装时 | 定义一类设备的选择条件（CEL 表达式）与配置 |
| `ResourceSlice` | 集群级 | DRA 驱动自动发布 | 驱动向集群汇报自己管哪些设备、每条属性是什么 |
| `ResourceClaim` | 命名空间级 | 平台模板或用户 | 一次具体的设备申请，状态里记录最终分配了哪个设备 |
| `ResourceClaimTemplate` | 命名空间级 | 平台 / 用户 | 为每个 Pod 自动生成一份独立 Claim 的模板 |
| Pod `.spec.resourceClaims` | — | 用户 | 声明 Pod 使用哪份 Claim；容器里用 `resources.claims` 引用 |

### 一次分配怎么发生

1. 节点上的 DRA 驱动启动，把本机设备发布成一条 `ResourceSlice`（GPU 型号、显存、PCI 地址、是否可切分、健康状态等）；
2. 用户提交 ResourceClaim（或 Template），指向 `DeviceClass`，用 CEL 写需求；
3. `kube-scheduler` 进入 DRA 调度阶段：同时满足 Pod 资源与设备条件，把具体设备写入 Claim 的 `status.allocation`；
4. 对应节点的 DRA 驱动做设备准备（例如生成 CDI 设备 ID、把 MIG 实例切出来）；
5. `kubelet` 把 CDI 设备 ID 交给容器运行时，容器启动后看到被分配的设备。

与 Device Plugin 最大的区别：**分配决策从 kubelet 前移到了调度器**，分配规则从驱动写死变成了集群里可声明的结构化参数。

### 最小示例

管理员已装好 GPU 的 DRA 驱动并创建好 `DeviceClass`（假设名为 `gpu.nvidia.com`）。工作负载侧：

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: gpu-claim
  namespace: ml
spec:
  spec:
    devices:
      requests:
      - name: gpu
        exactly:
          deviceClassName: gpu.nvidia.com
          selectors:
          - cel:
              expression: device.driver == "gpu.nvidia.com"
---
apiVersion: v1
kind: Pod
metadata:
  name: trainer
  namespace: ml
spec:
  resourceClaims:
  - name: gpu
    resourceClaimTemplateName: gpu-claim
  containers:
  - name: trainer
    image: pytorch/pytorch:2.5.0-cuda12.4-cudnn9-runtime
    resources:
      claims:
      - name: gpu
```

更细的条件直接写在 `selectors[].cel.expression` 里，例如按显存阈值、按产品名、按是否可切分。具体属性名由驱动定义，用下面两条命令查看：

```sh
kubectl get deviceclasses
kubectl get resourceslices -o yaml | less   # 看设备有哪些 attributes / capacity
```

### 版本与特性现状

- Kubernetes **v1.34 起 DRA 核心能力 GA**，`resource.k8s.io/v1` 成为默认 API，默认开启；
- `v1.30` 起主流路径是 **structured parameters**（驱动只发布结构化的设备与容量，K8s 核心负责分配，不再回调驱动做调度决策）；
- v1.34 中值得关注的周边能力：优先级备选列表 `firstAvailable`（beta）、`adminAccess` 受控管理访问（beta）、可消耗容量 `DRAConsumableCapacity`（alpha，允许多个 Claim 按容量共享同一设备）、扩展资源映射（alpha，把 DRA 设备映射回 `nvidia.com/gpu` 这种扩展资源以兼容老工作负载）。

### DRA 与 Device Plugin 怎么选

| 维度 | Device Plugin | DRA |
| --- | --- | --- |
| 表达需求 | 整数计数（1 张、8 张） | 属性 / 容量 / CEL 条件，可多备选方案 |
| 分配决策 | kubelet 调用插件 `Allocate` | kube-scheduler 统一调度 + 驱动准备 |
| 拓扑与多设备 | 需要额外组件与插件自定义逻辑 | 原生按设备属性、Pod 级 Claim 描述 |
| 共享 / 切分 | 靠插件配置 time-slicing、MIG 策略 | 驱动发布切分后的设备（如 MIG 实例），可消耗容量仍在 alpha |
| 生态成熟度 | 事实标准，所有 GPU 发行版默认 | v1.34 GA；驱动仍在快速迭代，落地要先核对集群版本与驱动版本 |
| 适合场景 | 通用训练/推理，追求稳定与兼容 | 异构混布、多卡拓扑强约束、按显存/型号精准匹配 |

**稳妥的落地路径**：新集群、K8s ≥ 1.34 且有对应 GPU 的 DRA 驱动（NVIDIA 已提供 GPU DRA 驱动）时，先从无状态推理或单卡任务试点；老集群、依赖 time-slicing/MPS 共享的训练集群继续用 Device Plugin + GPU Operator，不必为了上 DRA 而迁移。

### 常见坑

- **没有 ResourceSlice**：最常见的原因是 DRA 驱动没装或没起来，`kubectl get resourceslices` 为空，调度器无从匹配；
- **CEL 表达式引用不存在的属性**：属性由驱动定义，换驱动版本会变，先在 ResourceSlice 里确认字段名；
- **以为 DRA 会自动共享**：默认一个设备只分给一个 Claim，共享（consumable capacity）在 1.34 仍是 alpha，生产共享仍靠 MIG / time-slicing / MPS；
- **Pod 删除后 Claim 释放延迟**：Claim 未释放前设备不可再分配，排查时把 Claim 与 Pod 一起看；
- **Device Plugin 与 DRA 混用同一张卡**：同一张 GPU 不要同时被两种机制纳管，否则会出现超卖与状态不一致。

---

## 相关阅读

- [Nvidia K8s Device Plugin 原理解析和源码分析](02_nvidia_k8s_device_plugin_analysis.md) — Device Plugin 侧的资源注册、ListAndWatch 与分配流程；
- [NVIDIA Container Toolkit 原理](01_nvidia_container_toolkit_analysis.md) — 设备最终如何被注入容器，DRA 同样走 CDI；
- [GPU 虚拟化与资源管理（三）：资源管理与优化](../gpu_manager/03_resource_management.md) — MIG / MPS / time-slicing 等共享方案的底层机制；
- [拓扑感知调度](../../03_ai_cluster_ops/04_gpu_scheduling/03_topology_aware_scheduling.md) — NFD Topology Updater 产出的拓扑信息如何被调度器使用。