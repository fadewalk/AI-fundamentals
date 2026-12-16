# 云原生网络三件套：Multus、SR-IOV CNI 与 Cilium

AI 集群的网络通常不是"一张网卡到底"，而是三张网各干各的：

| 网络 | 用途 | 典型实现 |
| --- | --- | --- |
| 业务 / 管理网 | API 调用、镜像、监控、调度通信 | Cilium / Calico 等 CNI |
| 存储网 | 读数据集、写 checkpoint | RDMA / 独立存储网卡 |
| 参数网（训练网） | AllReduce、AllToAll、KV 传输 | InfiniBand 或 RoCE，GPUDirect RDMA |

Kubernetes 默认只给 Pod 挂一张网卡、走默认 CNI。要让训练 Pod 同时拥有业务网卡和高速 RDMA 网卡，需要 **Multus**；要让网卡绕过内核协议栈直达 Pod，需要 **SR-IOV CNI**；要把大集群的 Pod 间策略、负载均衡与可观测做好，通常用 **Cilium**。三者不是三选一，而是分别解决"多网卡挂载 / 高性能网卡虚拟化 / 默认数据面"三件事。

---

## Multus：给一个 Pod 挂多张网卡 {#multus}

> 一句话：CNI 元插件（meta-plugin），在默认 CNI 之外按声明给 Pod 追加任意数量的网络接口。

### 工作方式

1. Multus 以 DaemonSet 运行在每个节点，改写节点的 CNI 配置，让 kubelet 的"默认 CNI 调用"先落到 Multus；
2. Multus 按顺序调用：先调主 CNI（如 Cilium）创建 `eth0`，再按 Pod 注解调用其他 CNI（如 `sriov`、`macvlan`、`ipvlan`、`bridge`）创建 `net1`、`net2`；
3. 额外网络用 `NetworkAttachmentDefinition`（简称 NAD）描述，属于 `k8s.cni.cncf.io/v1` 资源。

### 创建一个 RDMA 附加网络

```yaml
apiVersion: k8s.cni.cncf.io/v1
kind: NetworkAttachmentDefinition
metadata:
  name: rdma-net
  namespace: train
spec:
  config: |
    {
      "cniVersion": "1.0.0",
      "type": "sriov",
      "ipam": { "type": "whereabouts", "range": "10.20.0.0/16" }
    }
```

Pod 用注解声明要挂的网络（推荐用 JSON 形式，能显式指定网卡名与命名空间）：

```yaml
metadata:
  annotations:
    k8s.v1.cni.cncf.io/networks: '[
      {"name": "rdma-net", "namespace": "train", "interface": "net1"}
    ]'
```

进入容器确认：`kubectl exec <pod> -- ip -br addr`，应该能看到 `eth0` 与 `net1` 两张网卡。

### 使用要点

- **默认路由**：Pod 默认路由仍然走主 CNI 的 `eth0`；如果希望某个附加网络承担默认路由，可在注解里用 `"default-route": ["192.168.0.1"]` 显式指定，但要小心把管理流量切走；
- **设备型 CNI 需要 `resourceName`**：SR-IOV 这类 CNI 的资源由 Device Plugin 分配，NAD 注解里要带 `"resourceName": "sriov_rdma"` 之类，且 Pod 的 requests/limits 要申请同名扩展资源，否则 VF 申请不下来；
- **排障顺序**：先看 NAD 是否创建成功（`kubectl get net-attach-def -n train`），再看 Pod 注解是否拼写正确，最后进容器看 `ip a` / `ip route`；
- Multus 本身只是编排调用，不提供 IPAM 与数据面，性能与功能取决于被调用的 CNI。

---

## SR-IOV CNI：把 VF 直通给 Pod {#sriov}

> 一句话：把一块支持 SR-IOV 的物理网卡（PF）切成多个虚拟功能（VF），每个 VF 通过 Device Plugin 分配给 Pod，流量绕过内核协议栈。

### 先理解 SR-IOV

- **PF（Physical Function）**：物理网卡本体，管理 VF 数量与全局配置；
- **VF（Virtual Function）**：从 PF 切出来的轻量设备，拥有独立的 PCI 地址、队列与 MAC/VLAN；对 Pod 来说就是一张独立网卡；
- 优点：接近线速、低延迟、绕过 vSwitch/内核转发；限制：VF 数量有限（取决于网卡型号）、每个 VF 的配置要在节点层提前创建。

### 在 K8s 里的组件

| 组件 | 作用 |
| --- | --- |
| SR-IOV Network Operator（可选） | 自动发现 PF、同步 VF 配置；CRD：`SriovNetworkNodePolicy`、`SriovNetwork`、`SriovNetworkNodeState`、`SriovOperatorConfig` |
| SR-IOV Device Plugin | 向 kubelet 上报可分配的 VF 资源（如 `sriov_rdma`），处理 VF 分配与清理 |
| SR-IOV CNI | 在 Pod 创建/销毁时把 VF 移入 Pod 网络命名空间并配置 IP/VLAN |
| Multus | 让 Pod 在默认网卡之外额外挂上 VF 网卡 |

不用 Operator 时，也可以手写 Device Plugin 的 `config.json`（列出 PF 下的 `rootDevices`、驱动类型与 `resourceList`）并自行创建 VF；Operator 的价值是把"改一个节点的 VF 数量"变成声明式对象。

### 关键配置

```yaml
apiVersion: sriovnetwork.openshift.io/v1
kind: SriovNetworkNodePolicy
metadata:
  name: rdma-policy
  namespace: sriov-network-operator
spec:
  resourceName: sriov_rdma
  deviceType: netdevice
  numVfs: 8
  priority: 90
  nicSelector:
    vendor: "15b3"
    pfNames: ["ens1f0np0"]
  nodeSelector:
    feature.node.kubernetes.io/network-sriov.capable: "true"
```

- **`deviceType`**：`netdevice`（VF 以内核驱动暴露，适合 RDMA 网卡）或 `vfio-pci`（直通给虚拟机/需要用户态驱动时用）；
- **`numVfs`**：每个 PF 切出的 VF 数；上调需要节点重载驱动，生产上先规划好；
- **`nicSelector`**：按 vendor / deviceID / pfNames / rootDevices 选定 PF；
- **`SriovNetworkNodeState`**：节点侧同步状态，VF 是否创建成功、所在 NUMA 节点都看它（`kubectl get sriovnetworknodestates -n sriov-network-operator -o yaml`）；
- **节点前置条件**：BIOS 开启 VT-d / SR-IOV、内核开启 IOMMU（通常 `intel_iommu=on iommu=pt`）、HugePages 与 RDMA 驱动（如 Mellanox OFED / `mlx5_core`）按网卡厂商要求配置。

### 性能与排障

- VF 硬件队列固定，带宽按队列划分；RDMA 场景要确认网卡工作模式（IB / RoCE）与交换机 PFC/ECN 配置一致；
- VF 的 NUMA 位置要跟 GPU 对齐，否则 PCIe 跨 NUMA 会吃掉带宽；
- 常见坑：只建了 `SriovNetwork` 却没建 `SriovNetworkNodePolicy` → 节点上没有 VF；或 Pod 只写了注解但没在 `resources.limits` 申请扩展资源 → 调度器分配不到 VF；
- 验证：进 Pod `ibv_devices`、`rdma link`、`ip link show net1`。

---

## Cilium：eBPF 数据面 {#cilium}

> 一句话：以 eBPF 为核心的 CNI 与网络策略/负载均衡层：替代 kube-proxy 的 Service 转发、按身份做 L3/L4/L7 网络策略、内置 Hubble 可观测。

### 核心能力

- **eBPF 数据面**：绕过 iptables 规则链，包转发与 SNAT/DNAT 在 socket 层与 tc/XDP 层完成；大规模 Service 数量下延迟与规则更新成本更稳定；
- **网络策略**：标准 Kubernetes NetworkPolicy，加上 CiliumNetworkPolicy（FQDN 过滤、L7 HTTP/DNS 策略、基于身份而非 IP 的策略）；
- **Hubble**：流量级可观测（谁在访问谁、被哪条策略拒绝），大规模训练任务排障时非常有用；
- **Service 负载均衡**：`kubeProxyReplacement` 模式下接管 ClusterIP / NodePort / LoadBalancer，支持 DSR（Direct Server Return）与 Maglev 一致性哈希；
- **Gateway API / Ingress**：可选的入口控制器路径（替代部分 Ingress 场景）；
- **ClusterMesh**：多集群 Pod 互通与全局服务发现；
- **CNI 链式调用**：可以作为 Multus 的主 CNI，与 SR-IOV 等附加网络共存。

### 在 AI 集群里的定位

- 负责业务流量与服务发现：调度器、API Server、监控、推理网关、Pod 间 RPC；
- 用 Hubble 排查"为什么这个 Pod 连不上那个 Service"、哪条策略拦了监控采集；
- **不要指望它对 RDMA 生效**：RDMA/GPUDirect 绕过内核协议栈，数据面不走 Cilium，网络策略与 Hubble 都看不到这部分流量；高速网性能评估要直接看 NCCL 基准与网卡计数器。

### 常见坑

- **与 kube-proxy 并存**：开启 kube-proxy replacement 前确认集群没有依赖 iptables 的旧组件或自定义规则；
- ** tunnel / native routing 选择**：VXLAN/Geneve 封装会带来 MTU 损耗（隧道路由要调小 Pod MTU），大规模集群常用 native routing + BGP；
- **监控采集被策略拦截**：打开网络策略后忘记给 Prometheus/DCGM 采集器放行，表现为 GPU 指标偶发断点。

---

## 三张网的落地检查表

| 检查项 | 命令 / 对象 | 通过标准 |
| --- | --- | --- |
| Pod 有多张网卡 | `kubectl exec … -- ip -br addr` | `eth0` + `net1` 都在，状态 `UP` |
| 附加网络定义 | `kubectl get net-attach-def -n <ns>` | NAD 存在且 `config` 合法 |
| VF 分配 | `kubectl get sriovnetworknodestates` | `syncStatus: Succeeded`，VF 数与策略一致 |
| RDMA 可用 | `kubectl exec … -- ibv_devices` / `rdma link` | 能看到 VF 设备，端口 ACTIVE |
| 业务网络策略 | `hubble observe -n <ns>` | 请求放行、拒绝原因符合预期 |
| 带宽实测 | `nccl-benchmark` / `ib_write_bw` | 达到网卡与拓扑的理论区间 |

---

## 相关阅读

- [InfiniBand 网络理论与实践](../../03_ai_cluster_ops/02_infiniband/01_ib_network_theory.md) — IB/RoCE 的底层机制；
- [GPUDirect 技术详解](../../01_hardware_architecture/gpudirect/01_gpudirect_technology.md) — GPU 与网卡之间的数据直通；
- [拓扑感知调度](../../03_ai_cluster_ops/04_gpu_scheduling/03_topology_aware_scheduling.md) — PCIe/NUMA 对齐为什么影响带宽；
- [NIXL 简介](../../09_inference_system/kv_cache/02_systems/05_nixl/01_nixl_introduction.md) — 推理侧 KV 传输库如何复用 RDMA。