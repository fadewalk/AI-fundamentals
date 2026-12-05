# 单机 GPU 运维小白速查（对应原仓库 01_gpu_ops 系列）

> 原文：《设备查询》《GPU 利用率误区》《nvidia-smi 指南》《nvtop 指南》《DCGM 监控》《健康检查》《驱动故障》《进程管理》。
> 本页是把它们压成一页 SRE 能直接上手的速查，深度内容请点原文。

## 一、和 Linux 主机运维对照着学

| 你在 Linux 上习惯做的 | GPU 世界的等价命令 | 备注 |
| --- | --- | --- |
| `lscpu` 看核数 | `nvidia-smi -q` 看卡参数（SM 数、显存、驱动版本） | 首次接手一台 GPU 机器先跑这个 |
| `top` / `htop` | `nvtop`（交互式 TUI，推荐） | 能看到每进程显存和 SM 占用 |
| `systemctl status` | `nvidia-smi` 本身可用 = 驱动正常的最快信号 | `NVIDIA-SMI has failed` → 直接进驱动排障流程 |
| `dmesg` 看硬件报错 | `dmesg | grep -i xid` | **XID 是 GPU 的内核错误码**，排障第一线索 |
| Prometheus node-exporter | DCGM-Exporter | 集群级 GPU 监控标准方案 |

## 二、三个最容易踩的坑

1. **GPU-Util ≠ 算力利用率**。`nvidia-smi` 的 GPU-Util 只说明"这段时间有 Kernel 在执行"，可能 100 个 SM 只有 1 个在干活。判断"真忙假忙"要用 DCGM 的 SM Active / DRAM Active，或 Nsight 采样。→ 详见[原文：利用率误区](../../03_ai_cluster_ops/01_gpu_ops/02_gpu_utilization_myth.md)
2. **显存占用高 ≠ 有问题**。模型权重、KV Cache 本来就要常驻显存（第 1/3 课）；先分清"业务驻留"和"泄漏残留"再动手。
3. **推理服务突然变慢，往往不是卡坏了**。优先查：是不是被同卡进程挤占、PCIe/NVLink 带宽是否被打满、温度降频（`nvidia-smi -q | grep -i "gpu current temp"`）。

## 三、健康检查最小集（照抄可用）

```bash
# 1. 卡都在吗、驱动对吗
nvidia-smi
# 2. 有没有内核级错误
dmesg -T | grep -i xid
# 3. 显存/利用率快照（每 2 秒刷新）
watch -n 2 nvidia-smi
# 4. 谁在用这张卡（Linux）
fuser -v /dev/nvidia*
# 5. 温度与功耗墙（降频排查）
nvidia-smi -q -d TEMPERATURE,POWER
```

## 四、下一步

- 深入单个主题 → [01_gpu_ops 目录](../../03_ai_cluster_ops/01_gpu_ops/README.md)（每篇都按场景组织）
- 多机 / 网络 / NCCL → 见课程总表 [03 章待制作条目](../README.md#03_ai_cluster_opsai-集群运维与通信--原目录)
- 回[课程目录](../README.md)
