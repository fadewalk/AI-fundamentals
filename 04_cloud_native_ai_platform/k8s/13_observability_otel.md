# 可观测与追踪：OpenTelemetry 在 AI 集群里怎么落地

AI 负载的排障对象天然是分布式的：一个请求从网关进来，经过路由/EPP、推理引擎、KV 传输、对象存储，背后还有 GPU、网卡、节点与训练作业。出了问题，你需要的不是某一个组件的日志，而是"一条链路上每一跳发生了什么"。

**OpenTelemetry（OTel）** 解决的是**采集与传输的规范问题**：统一 traces、metrics、logs 的埋点 API、数据模型与导出协议（OTLP）。它不存数据，也不画图——存储交给 Prometheus / Tempo / Jaeger / Loki，展示交给 Grafana。

---

## 三个信号与一条管道 {#otel}

| 信号 | 说明 | AI 场景里的典型数据 |
| --- | --- | --- |
| **Traces** | 一次请求的调用树，每个 Span 带耗时与属性 | 网关 → 路由 → 推理引擎 → KV 缓存/存储的每一跳耗时 |
| **Metrics** | 可聚合的数值时间序列 | GPU 利用率/显存/功耗、请求队列、TTFT/TPOT、KV Cache 命中率 |
| **Logs** | 带上下文的结构化日志 | 引擎错误日志、NCCL 超时、调度失败事件 |

OTel 的数据模型里，三者都可以带同一组 `Resource` 属性（服务名、Pod、节点、GPU 型号）与 `trace_id`，从而在 Grafana 里从一条慢 trace 直接跳到对应时间点的指标与日志。

---

## Collector：接收 → 处理 → 导出

OTel Collector 是整条链路的核心进程，配置分成三段：

```yaml
receivers:
  otlp:
    protocols:
      grpc:
      http:
  prometheus:
    config:
      scrape_configs:
      - job_name: vllm
        static_configs:
        - targets: ["vllm:8000"]

processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 2048
  batch: {}
  tail_sampling:
    decision_wait: 10s
    policies:
    - name: errors
      type: status_code
      status_code: {status_codes: [ERROR]}
    - name: slow
      type: latency
      latency: {threshold_ms: 2000}

exporters:
  prometheusremotewrite:
    endpoint: http://prometheus.monitoring:9090/api/v1/write
  otlp/tempo:
    endpoint: tempo.monitoring:4317
    tls:
      insecure: true

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, batch, tail_sampling]
      exporters: [otlp/tempo]
    metrics:
      receivers: [otlp, prometheus]
      processors: [memory_limiter, batch]
      exporters: [prometheusremotewrite]
```

- **Receivers**：`otlp` 接收应用主动上报；`prometheus` 抓取已有 `/metrics` 端点；`filelog` / `k8s_events` 采集日志与事件；
- **Processors**：`memory_limiter` 防止 Collector 自身 OOM（必加）、`batch` 合并发送、`tail_sampling` 只保留慢请求与错误链路、`attributes`/`resource` 改写标签；
- **Exporters**：OTLP 到 Tempo/Jaeger，`prometheusremotewrite` 写入 Prometheus（或 Mimir/VictoriaMetrics），日志进 Loki/OpenSearch。

### Kubernetes 上的两种部署形态

- **Agent（DaemonSet）**：每个节点一份，采集节点与 Pod 级数据（hostmetrics、日志、kubelet 指标），以本地 OTLP 端口接收同节点应用的 span；
- **Gateway（Deployment）**：集群级聚合层，做 tail sampling、限流、扇出（同时写 Prometheus 与冷存储），agent 统一发到 gateway。

用 **OpenTelemetry Operator** 时可以声明式管理：`OpenTelemetryCollector`（定义 Collector 实例）、`Instrumentation`（给指定命名空间的 Pod 自动注入 SDK，典型注解 `instrumentation.opentelemetry.io/inject-python: "true"`）。

---

## AI 集群里怎么用

### 1. 指标：先把 GPU 与引擎指标接进来

- **GPU 指标**：由 DCGM Exporter 暴露（`DCGM_FI_DEV_GPU_UTIL`、`DCGM_FI_DEV_FB_USED`、`DCGM_FI_DEV_XID_ERRORS`、功耗/温度），把 DCGM exporter 作为 Prometheus 抓取目标或让 Collector 去 scrape（参考 [DCGM 监控实操](../../03_ai_cluster_ops/01_gpu_ops/05_dcgm_monitoring.md)）；
- **推理引擎指标**：vLLM/SGLang 自带 `/metrics`，关键指标包括 `vllm:num_requests_waiting`、`vllm:kv_cache_usage_perc`、`vllm:time_to_first_token_seconds`、`vllm:time_per_output_token_seconds`、`vllm:e2e_request_latency_seconds`；这些是指挥弹性扩缩（KEDA）与路由（EPP）的信号来源；
- **HAMi / 虚拟化指标**：GPU 共享场景下看 HAMi-WebUI 暴露的显存与算力配额指标（参考 [HAMi Prometheus 指标](../gpu_manager/hami/hami-prometheus-metrics.md)）；
- **节点与任务**：kube-state-metrics（Job/Pod 状态）、node-exporter、NCCL 训练侧的 step 时间与吞吐（通常是训练框架自己打点）。

### 2. 追踪：把推理请求串起来

- 在网关/入口注入 `traceparent`，推理引擎、KV 传输、下游嵌入/重排服务继续传播上下文；
- 用 Span 表示：`gateway` → `route/epp` → `engine.prefill` / `engine.decode` → `kv.transfer` / `storage`；
- 慢请求的典型形态：TTFT 长（排队或 prefill 慢）、TPOT 抖动（decode 受干扰）、KV 传输慢（跨节点带宽瓶颈）——有 trace 才能把它们区分开。

### 3. 日志：带 trace_id 的结构化输出

引擎日志（OOM、CUDA 错误、NCCL 超时）与 K8s 事件都带上 `trace_id` / `pod` / `node` 标签；日志量大时用 `filelog` receiver 在节点侧过滤，避免把全量日志打爆网络。

### 4. 三条落地原则

- **指标不要带高基数标签**：`request_id`、`user_id`、`prompt` 不能进 Prometheus label（每个唯一值都会多一条时间序列），它们属于 trace/log；必要时用 exemplar 把指标点关联到 trace；
- **采样策略先定后接**：全量 trace 在推理高 QPS 下成本不可接受，用 `tail_sampling` 保留错误与慢请求，正常请求按 1%–5% 采样；
- **资源隔离**：Collector 自己也要 `memory_limiter` 与 CPU/内存 requests，否则监控组件先挂，排障时两眼一抹黑。

---

## 与 Prometheus / Grafana 的分工

| 组件 | 角色 |
| --- | --- |
| OpenTelemetry SDK / Collector | 埋点、接收、处理、导出（规范与管道） |
| Prometheus | 指标时序数据库与告警规则（Agent 模式下也常由 OTel Collector 做 scrape） |
| Grafana Tempo / Jaeger | Trace 存储与查询 |
| Loki / OpenSearch | 日志存储与查询 |
| Grafana | 统一看板：指标、trace、日志与告警可视化 |

---

## 常见坑

- **只装 Collector 不改应用**：没有 SDK/自动注入，trace 永远是空的；
- **Prometheus 直接抓全量推理指标**：推理引擎按请求维度暴露的直方图桶数量多，先确认桶边界与 scrape 间隔，否则 Prometheus 内存会被打满；
- **tail_sampling 放在 Agent 层**：Agent 只看到局部 span，尾部采样必须放在能看到整条 trace 的 Gateway 层；
- **trace context 在异步队列断掉**：经过 Kafka/Ray 等异步通道时手动透传 `traceparent`，否则链路断成两截；
- **Collector 版本与 OTLP 接收端不匹配**：升级 OTel 时同步升级 Collector 与后端，尤其注意 `prometheusremotewrite` 的指标命名与 resource_to_telemetry 行为。

---

## 相关阅读

- [DCGM 监控实操](../../03_ai_cluster_ops/01_gpu_ops/05_dcgm_monitoring.md) — GPU 指标采集与 Prometheus 配置；
- [HAMi-WebUI 的 Prometheus 监控指标](../gpu_manager/hami/hami-prometheus-metrics.md) — GPU 共享场景的指标口径；
- [推理服务架构设计](../../09_inference_system/reference_design/06-推理服务架构设计.md) — 推理侧的指标与容量体系；
- [vLLM 推理系统](../../09_inference_system/vllm/README.md) — 引擎侧指标与性能分析。