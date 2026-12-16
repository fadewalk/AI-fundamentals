# torchrun 与 PyTorch 分布式训练：DDP、FSDP 与启动排障

不管上层用的是 Kubeflow Trainer、JobSet、MPI Operator 还是 KubeRay，到了每台机器上，PyTorch 训练最终都落到一条 `torchrun` 命令。它负责三件看似简单、出问题却最频繁的事：

1. **会合（rendezvous）**：所有节点按约定的地址与 ID 找到彼此，组成一个进程组；
2. **确定身份**：给每个进程分配全局 `RANK`、`WORLD_SIZE`，以及本机 `LOCAL_RANK`；
3. **拉起进程**：在每台机器上启动 `--nproc-per-node` 个训练进程，并传递 `MASTER_ADDR` / `MASTER_PORT` 等环境变量。

理解 torchrun 之后，K8s 训练编排里的很多问题（主机名解析、端口冲突、NCCL 卡死、world size 对不上）才有排查抓手。

---

## 从两条命令开始 {#torchrun}

### 单机多卡

```sh
torchrun --standalone --nproc-per-node=8 train.py
```

`--standalone` 等价于本机启动一个会合后端，只适合单机。

### 多机多卡

```sh
torchrun \
  --nnodes=2 \
  --nproc-per-node=8 \
  --rdzv-backend=c10d \
  --rdzv-endpoint=train-job-0.train-job:29500 \
  --rdzv-id=llama-pretrain-v1 \
  train.py
```

- `--rdzv-backend`：默认 `c10d`（基于 TCPStore，自带会合与心跳），也支持 `etcd` 等外部后端；
- `--rdzv-endpoint`：会合服务地址，通常是 rank-0 Pod 的稳定 DNS（headless Service 或 JobSet 的 `network.enableDNSHostnames`），**不要写 Pod IP**；
- `--rdzv-id`：会合的唯一 ID，同一个作业的节点必须一致，用于隔离不同作业；
- `--max-restarts`：弹性训练时 worker 挂掉后允许的最大重启次数（默认 0，不弹性）。

### 环境变量约定

torchrun 会在每个进程中注入：

| 变量 | 含义 |
| --- | --- |
| `RANK` | 全局进程编号（0 到 world_size-1） |
| `LOCAL_RANK` | 节点内 GPU/进程编号（0 到 nproc_per_node-1） |
| `WORLD_SIZE` | 全局进程总数（= nnodes × nproc_per_node） |
| `GROUP_RANK` | 节点（node group）编号 |
| `LOCAL_WORLD_SIZE` | 本节点进程数 |
| `MASTER_ADDR` / `MASTER_PORT` | 会合服务地址与端口 |

---

## 训练脚本里要做什么

```python
import os
import torch
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel as DDP

def main():
    local_rank = int(os.environ["LOCAL_RANK"])
    torch.cuda.set_device(local_rank)

    dist.init_process_group(
        backend="nccl",
        init_method="env://",   # 读取 MASTER_ADDR / MASTER_PORT / RANK / WORLD_SIZE
        device_id=torch.device("cuda", local_rank),
    )

    model = Model().cuda(local_rank)
    model = DDP(model, device_ids=[local_rank])

    # 数据集按 rank 切分
    sampler = torch.utils.data.distributed.DistributedSampler(dataset)

    # 训练循环……
    loss.backward()
    optimizer.step()

    dist.barrier()
    dist.destroy_process_group()

if __name__ == "__main__":
    main()
```

要点：

- **`torch.cuda.set_device(local_rank)` 必须在建 CUDA context 之前调用**，否则所有进程都会挤到 `cuda:0`；
- `init_process_group` 用 `device_id` 指定本进程的 GPU（新版 PyTorch 推荐写法），避免 NCCL 选错卡；
- `DistributedSampler` 的 `set_epoch(epoch)` 要调用，否则每个 epoch 的切分顺序相同；
- 只有 `RANK == 0` 做 checkpoint 保存与日志上传（或用 `barrier()` 同步后再写）。

---

## DDP、FSDP、TP/PP 的分工

torchrun 只解决"进程怎么起来"，模型怎么切分是并行策略的事：

| 策略 | 切什么 | 通信模式 | 适用 |
| --- | --- | --- | --- |
| **DDP** | 不切分模型，每卡一份完整副本 | 反向传播时 all-reduce 梯度 | 模型放得进单卡，追求简单高效 |
| **FSDP**（ZeRO-2/3 思路） | 参数、梯度、优化器状态分片 | forward 时 all-gather 参数，backward 时 reduce-scatter 梯度 | 单卡放不下、节点内 NVLink 带宽足够 |
| **TP（张量并行）** | 单层矩阵乘按列/行切到多卡 | 每层内部的 all-reduce / all-gather | 节点内多卡（NVLink），常见于 Megatron-LM |
| **PP（流水线并行）** | 按层切成多个 stage | 相邻 stage 点对点激活传递 | 跨节点；需要微批次（micro-batch）调度 |
| **EP（专家并行）** | MoE 专家分到不同卡 | all-to-all（需要高速互联） | MoE 模型 |

更详细的并行策略拆解见 [并行策略总览](../09_inference_system/parallelism/parallelism_strategies.md) 与 [专家并行深挖](../09_inference_system/parallelism/expert_parallelism_deep_dive.md)。训练时常见组合是：**节点内 TP=8（NVLink） + 节点间 PP/DP（IB/RoCE）**，FSDP 则常用在中小集群的全分片训练里。

---

## 在 Kubernetes 上跑 torchrun 的几个要点

1. **会合地址用稳定 DNS**
   - headless Service：`<name>.<namespace>.svc.cluster.local`；
   - JobSet：`spec.network.enableDNSHostnames: true` 后，可以用 `worker-0-0.worker.<jobset>` 这类稳定域名；
   - 让 Pod 通过 Downward API / 环境变量拿到自己的序号，再拼出 rank-0 的地址，避免硬编码。
2. **Gang 调度**
   - torchrun 的节点会互相等：先起来的节点会在 rendezvous 处阻塞直到所有节点加入；没有成组调度时，部分节点可能占着 GPU 白等，甚至超时。用 Kueue/Volcano 的 gang 语义保证"要么全起，要么全不起"。
3. **NCCL 与网络**
   - 跨节点走 RDMA 时要确认容器内可见 IB/RoCE 设备（Multus + SR-IOV 挂载），NCCL 日志会打印选中的 HCA 与网卡；
   - 调试时加 `NCCL_DEBUG=INFO`、`NCCL_DEBUG_SUBSYS=INIT,NET`，看 NCCL 选了哪张网卡、是否走了 IB；多网卡时用 `NCCL_SOCKET_IFNAME` 排除管理网卡。
4. **共享内存与 IPC**
   - 默认容器 `/dev/shm` 只有 64MB，DDP + 多 worker 的数据加载或 NCCL 会报 `Bus error` / `No space left on device`；给容器挂大 shm（`emptyDir` + `medium: Memory`）或设置足够的 `--shm-size`；
5. **GPU 可见性**
   - 容器里的 `CUDA_VISIBLE_DEVICES` 由 Device Plugin/DRA 分配决定，`nproc-per-node` 必须等于容器实际分到的 GPU 数（少于申请的卡数时，后半部分进程会报 `invalid device ordinal`）。

---

## 排障速查

| 现象 | 优先检查 |
| --- | --- |
| `Connection refused` / rendezvous 超时 | rank-0 地址是否正确、headless Service/JobSet DNS 是否可解析、端口是否被占、节点是否全部就位 |
| `Address already in use` | `MASTER_PORT`（默认 29500）冲突，换端口或确认同节点没有残留进程 |
| 卡在 `init_process_group` / NCCL hang | `NCCL_DEBUG=INFO` 看报了哪个网卡；IB/RoCE 配置、MTU、PFC；是否有节点 GPU 数不一致 |
| `world_size` 不匹配 | `nnodes` 与实际 Pod 数不一致；弹性重启后旧进程未退出；检查日志里的 `[rank]` 数量 |
| OOM | 全局 batch size ÷ world_size 得到每卡 batch；FSDP/TP 配置是否生效；是否有进程占着上一轮显存 |
| `CUDA error: invalid device ordinal` | 容器申请 GPU 数与 `--nproc-per-node` 不一致，或 `LOCAL_RANK` 超过可见卡数 |
| `Bus error` / `/dev/shm` 满 | 给容器挂载内存型 `emptyDir` 或加大 shm |
| 训练偶发超时 | `TORCH_NCCL_BLOCKING_WAIT` / `TORCH_NCCL_ASYNC_ERROR_HANDLING` 调整；网卡丢包、链路抖动 |

---

## 相关阅读

- [Kubernetes 训练编排：TrainJob、JobSet、MPI Operator 与 KubeRay](../04_cloud_native_ai_platform/k8s/09_training_orchestration.md) — 谁在拉起 torchrun；
- [NCCL 技术理论深度解析](../03_ai_cluster_ops/03_nccl/01_nccl_theory.md) — 集合通信的底层机制；
- [InfiniBand 网络理论与实践](../03_ai_cluster_ops/02_infiniband/01_ib_network_theory.md) — 跨节点通信的物理基础；
- [并行策略总览](../09_inference_system/parallelism/parallelism_strategies.md) — DP/TP/PP/EP 的取舍。