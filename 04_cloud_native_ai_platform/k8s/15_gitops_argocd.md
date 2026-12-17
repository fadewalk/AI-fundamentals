# GitOps 与 Argo CD：声明式交付、漂移修正与渐进发布

前面几篇讲的是「集群怎么把 GPU 用起来」「训练/推理作业怎么编排」。当集群、GPU Operator、Kueue、vLLM 服务都跑起来以后，下一个问题一定会出现：

- 谁改了生产集群的配置？昨天还好好的，今天 `kubectl diff` 多出来一堆东西；
- 新集群怎么在 10 分钟内装齐 GPU Operator、监控、队列与推理服务，而不是照着文档手敲？
- 推理服务换模型、调副本、切流量的发布过程，怎么做才能回滚、可审计？

这就是 **GitOps** 要解决的问题。它不是某一个工具，而是一套交付方式；**Argo CD** 与 **Flux CD** 是这套方式最主流的两个实现，**Argo Rollouts** 则负责把「发布」做得更细。

---

## GitOps 是什么：四句话 {#gitops}

OpenGitOps 给 GitOps 下了四条原则，记住这四句就能回答 80% 的概念题：

1. **声明式（Declarative）**：系统期望状态用声明式 YAML/配置描述（K8s 原生适合），而不是写一堆「先执行 A 再执行 B」的脚本；
2. **版本化且不可变（Versioned & Immutable）**：期望状态存在 Git 里，提交历史即审计日志，回滚就是 revert；
3. **自动拉取（Pulled Automatically）**：集群内的 Agent 主动从 Git 拉期望状态，不是 CI 拿着集群凭证往里推；
4. **持续调谐（Continuously Reconciled）**：Agent 不断比较期望状态与实时状态，发现漂移就修正（self-heal）。

### Pull 模式 vs Push 模式

| 维度 | Push（传统 CI/CD） | Pull（GitOps） |
| --- | --- | --- |
| 谁执行部署 | CI Runner（Jenkins / GitLab CI / GitHub Actions） | 集群内控制器（Argo CD / Flux） |
| 集群凭证在哪 | CI 系统持有 kubeconfig，权限面大 | 凭证只在集群内部，CI 不接触生产集群 |
| 集群网络 | CI 必须能直连每个集群 | 集群只需能出网访问 Git 或仓库镜像 |
| 漂移修正 | 不持续对账；有人手动 `kubectl edit` 后无人知晓 | 持续对比，自动 apply 修正并产生事件/告警 |
| 适合 | 构建、测试、推送镜像等 CI 步骤 | 生产环境交付、多集群配置、审计与回滚 |

两者不是二选一：**CI 负责构建镜像与测试，CD 阶段交给 GitOps 控制器**。CI 的输出通常是「更新 Git 里的镜像 tag/digest」，然后 Argo CD 拉取并部署。

```mermaid
flowchart TB
  A["开发者<br/>PR / 配置变更"] --> B["CI 构建镜像<br/>+ 测试"]
  B --> C["Git 清单仓库<br/>唯一事实源"]
  C -->|集群内 Agent 拉取 + 渲染| D["Argo CD / Flux<br/>diff · sync · 自愈"]
  D -->|Sync / Apply| E["Kubernetes 集群<br/>GPU / 推理 / 训练负载"]
  E -->|状态 / Health 回传| D
```

读图：**CI 只把变更写进 Git，真正的部署动作发生在集群内**——所以 CI 不需要持有生产集群的 kubeconfig。集群里被人手动改出漂移时，Self-Heal 会把它拉回 Git 期望状态。

### GitOps 的边界

GitOps 管的是「怎么把配置从 Git 变成集群状态」，它**不**解决：

- 镜像怎么构建、怎么打标签（CI 的事）；
- 模型权重怎么存储分发（对象存储 / OCI Registry / Hugging Face 等，见模型仓库与特征存储）；
- 指标怎么采（由 Prometheus、DCGM Exporter 负责）；
- 跨集群副本怎么按配额调度（Karmada、Kueue 等是另外一层）。

---

## Argo CD：拉取式持续交付控制面 {#argocd}

> 一句话：Argo CD 是运行在 Kubernetes 里的 GitOps 控制器——它把 Git 仓库里的清单渲染成期望状态，持续与集群实时状态做 diff，自动或手动同步，并在界面上给出 Sync 与 Health 状态。

### 架构：五个组件

| 组件 | 职责 |
| --- | --- |
| `argocd-server` | API / Web UI / CLI 入口，负责认证与展示；默认不直接操作集群资源 |
| `repo-server` | 从 Git 拉仓并渲染清单（Helm template、Kustomize build、Jsonnet、plain YAML） |
| `application-controller` | 监听 `Application`，对比期望与实时状态，执行 sync、健康检查与漂移修正 |
| `applicationset-controller` | 根据 generator 批量生成/管理 `Application`（多集群、多租户常用） |
| `redis` | 缓存渲染结果与集群状态，降低 API 压力 |

外接组件：`dex`（可选 SSO，也支持 OIDC 直连）、`argocd-notifications`（事件通知）、`argocd-image-updater`（可选的镜像更新工具）。

### 核心对象

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: vllm-prod
  namespace: argocd
spec:
  project: ai-platform
  source:
    repoURL: https://github.com/acme/ai-platform-gitops.git
    targetRevision: main
    path: apps/vllm/overlays/prod
  destination:
    server: https://kubernetes.default.svc
    namespace: inference
  syncPolicy:
    automated:
      prune: true       # Git 删掉的资源，集群里也删掉
      selfHeal: true    # 有人手动改集群，自动改回 Git 状态
    syncOptions:
      - CreateNamespace=true
      - ServerSideApply=true
    retry:
      limit: 5
      backoff: { duration: 10s, factor: 2, maxDuration: 3m }
```

- **Application**：一个部署单元，由 `source`（Git 路径 / Chart）和 `destination`（集群 / 命名空间）组成；一个 App 可以是一个微服务、一个 Operator，或整个平台组件；
- **AppProject**：逻辑项目/租户边界，用来限制该组 App 能访问哪些 Git 仓库、哪些集群、哪些命名空间与资源类型（配合 RBAC 做多租户隔离）；
- **ApplicationSet**：用生成器（`list`、`cluster`、`git`、`matrix`、`merge`、`pullRequest`、`scmProvider`）从一个模板生成成批 `Application`，典型用途是「每个集群/每个团队各一份配置」；
- **多 source（`spec.sources`）**：一个 App 可以组合多个仓库（例如 Helm Chart 在一个仓，values 在另一个仓），也可以拉取 OCI Helm Chart；
- **Sync 状态**：`Synced`（与 Git 一致）/ `OutOfSync`（存在差异）；**Health 状态**：`Healthy` / `Progressing` / `Degraded` / `Suspended` / `Missing`。两者互相独立：可以 `Synced` 但 `Degraded`（例如清单对了但 Pod CrashLoop）。

### 一次 Sync 的流程

```mermaid
flowchart TD
  A["Git 提交 / PR merge"] --> B["repo-server<br/>拉取 + Helm / Kustomize 渲染"]
  B --> C["期望状态 Desired"]
  C --> D["application-controller<br/>对比期望 vs 实际"]
  E["集群实时状态 Live"] --> D
  D --> F{"存在差异？"}
  F -->|否| G["Synced / Healthy"]
  F -->|是 · OutOfSync| H{"Auto-Sync 开启？"}
  H -->|是| I["按 Sync Wave 顺序 apply<br/>执行 Sync Hooks"]
  H -->|否| J["等待人工 Sync"]
  J --> I
  I --> K["Health 检查 · 状态回写"]
  E -. Self-Heal 修正漂移 .-> I
  K --> D
```

1. 用户把清单改动提交到 Git；
2. `repo-server` 拉取仓库并按 `path` 渲染出最终 YAML；
3. `application-controller` 比较期望状态与实时状态（默认周期性对账，可配 webhook 提速）；
4. 若开启 `automated`，自动执行 sync；否则等待人工在 UI/CLI 点击 Sync；
5. 应用后更新 Status 与资源 Health，失败原因写进 `status.conditions` 与 `operationState`。

### 同步顺序：Sync Waves 与 Hooks

Kubernetes 清单之间常有先后依赖：**CRD 必须先于 CR**，**Operator 必须先于它的自定义资源**，**命名空间/配额必须先于负载**。Argo CD 用两种机制表达顺序：

- **Sync Wave**：给资源打注解 `argocd.argoproj.io/sync-wave: "-5"`（字符串），按数字从小到大依次 apply，默认 `0`。例如：
  - `-10`：CRD、Namespace、ResourceQuota；
  - `-5`：GPU Operator、Kueue、Prometheus 等 Operator 与控制面；
  - `0`：业务应用与推理服务；
  - `+5`：依赖服务就绪后的 Job（如模型预热、数据迁移）。
- **Hooks**：注解 `argocd.argoproj.io/hook: PreSync|Sync|PostSync|SyncFail` 的 Job/Pod，例如 PreSync 跑数据库迁移、PostSync 跑冒烟测试；`hook-delete-policy` 决定跑完后删除还是保留。

### 漂移（Drift）与自愈

- **漂移**：集群中资源的实际状态与 Git 期望状态不一致——可能是人工 `kubectl edit`、HPA 改了副本数、某个 webhook 改了默认值、或别人用 Helm 直接升级；
- **检测**：`application-controller` 周期对比 + Git webhook 触发，UI 显示 `OutOfSync`；
- **修正**：`selfHeal: true` 时自动 apply 回 Git 状态；关掉则只告警、不允许悄悄覆盖（变更审批场景更常用）；
- **误报来源**：控制器默认值、HPA 动态副本数、Mutating Webhook 注入 sidecar。用 `ignoreDifferences` 或 `argocd.argoproj.io/compare-options: IgnoreExtraneous` 精确排除，而不是把 self-heal 关掉一了百了。

### 多集群怎么管

两种常见模式：

- **Hub-Spoke**：一个管理集群里的 Argo CD 管多个业务集群（在 Argo CD 里注册集群凭证）；一个控制面看所有集群，适合平台团队集中运营；
- **每集群一套 Argo CD**：把 Argo CD 自身也放进 Git，通过集群引导（bootstrap）安装，各集群自治；适合多租户隔离或跨团队边界清晰的场景。

Argo CD 的 `ApplicationSet` 可把「集群列表 + 同一模板」展开到所有集群；但注意它**不负责集群容量调度**——「把服务发到哪些集群」由 GitOps 决定，「GPU 作业在哪个集群跑得下」仍需 Kueue/Karmada 等调度层。

---

## Flux CD：GitOps Toolkit 的另一条路线 {#flux}

> 一句话：Flux 把 GitOps 拆成一组可组合的控制器（GitOps Toolkit）——`source-controller`、`kustomize-controller`、`helm-controller`、`notification-controller`、`image-reflector-controller`、`image-automation-controller`，每个控制器管一类资源。

- **安装与引导**：`flux bootstrap git|github|gitlab` 把 Flux 自身安装进集群并把配置写入 Git，之后集群自己拉取自己；
- **核心对象**：
  - `GitRepository` / `OCIRepository` / `HelmRepository`：声明期望状态来源与版本；
  - `Kustomization`：Flux 的 Kustomize 控制器对象，指定从哪个 source 拉哪个路径、apply 到哪、依赖哪些其他 Kustomization；
  - `HelmRelease`：声明 Helm Chart 版本与 values，支持升级/回滚策略；
  - `ImageRepository` + `ImagePolicy` + `ImageUpdateAutomation`：镜像仓库扫描、版本策略与自动回写 Git；
- **特点**：无内置 UI（靠 CLI、Grafana 或第三方面板）、组件职责单一、依赖关系用 `dependsOn` 表达、对多租户（`--watch=namespace`）和 Helm 支持都很直接，适合已有平台工程能力的团队。

### Argo CD vs Flux CD

| 维度 | Argo CD | Flux CD |
| --- | --- | --- |
| 项目形态 | 单体应用形态的 CD 控制面 | GitOps Toolkit 一组控制器 |
| 抽象中心 | `Application` CRD + Web UI | `Kustomization` / `HelmRelease` + source 对象 |
| 内置 UI | 强（资源树、diff、Health、回滚、日志） | 无内置 UI |
| 多集群 | 一个控制面管多集群（Hub-Spoke）成熟 | 通过每集群 bootstrap + source/tenant 组织，更分散 |
| 学习门槛 | 低（UI 直观，适合入门与平台展示） | 中（要理解各控制器与依赖编排） |
| 渐进发布 | 与 Argo Rollouts 搭配 | 与 Flagger 搭配 |
| 共同点 | 都是 CNCF 毕业项目；都遵循 GitOps 四原则；都支持 Helm、Kustomize、OCI、多云/多集群 |

选型不用纠结：**团队要可视化、要一个地方看多集群 → Argo CD**；**偏平台工程、喜欢控制器组合、无 UI 也行 → Flux**。两者也可以共存（但同一份资源别让两套系统同时管，避免互相打架）。

---

## Argo Rollouts：把「发布」做成可控实验 {#rollouts}

Argo CD 负责「把清单同步下去」，但如果想做到**金丝雀（Canary）**、**蓝绿（BlueGreen）**、根据指标自动晋级或回滚，就用 **Argo Rollouts**。它用 `Rollout` CRD 替代 Deployment，控制器管理 ReplicaSet 与流量权重：

- `strategy.canary`：按步骤放量（例如 5% → 25% → 50% → 100%），可以插入 `pause` 暂停等待人工确认或自动分析；
- `strategy.blueGreen`：新旧两套 ReplicaSet 切换，支持 `autoPromotionEnabled` 与 pre/post-promotion 分析；
- `AnalysisTemplate` / `AnalysisRun`：在放量期间查询 Prometheus、Datadog、New Relic 等指标（错误率、P99、成功率），满足阈值才继续，否则自动回滚；
- 流量切换依赖入口控制器/服务网格（Istio、NGINX Ingress、Gateway API、SMI 等），没有流量拆分能力时只能做副本比例。

流程：Git 里镜像 digest 变更 → Argo CD sync `Rollout` → Rollouts 控制器按步骤放量 → `AnalysisRun` 查指标 → 通过则晋级，否则中止并回滚。Argo CD 看 `Rollout` 的 Health，两个控制器配合完成渐进发布。

```mermaid
flowchart TB
  A["Git 更新<br/>镜像 digest"] --> B["Argo CD Sync<br/>Rollout"]
  B --> C["Rollouts 控制器<br/>10% → 50% → 100%<br/>每步 pause"]
  C --> D["AnalysisRun<br/>查 Prometheus 指标<br/>成功率 / P99"]
  D -->|达标| E["晋级 100%"]
  D -->|不达标| F["中止并自动回滚"]
```

### 相关概念别混淆

- **Argo Workflows**：容器化的批处理 / DAG 工作流（每个步骤一个 Pod），常用于 CI、数据处理、ML 流水线；它和 Argo CD 是同一个 Argo 项目下的不同组件，**不是** GitOps 控制器；
- **Argo Events**：事件驱动触发器（Webhook、S3、Kafka 等）；
- **Argo CD**：持续交付/GitOps 控制器；**Argo Rollouts**：渐进发布控制器；**Flux**：另一套 GitOps 工具集。

---

## 敏感信息：不能明文进 Git

GitOps 要求期望状态在 Git 里，但密码、API Key、kubeconfig 显然不能明文提交。常见做法：

| 方案 | 原理 | 注意点 |
| --- | --- | --- |
| SOPS + age/KMS | 只加密 value，结构保留可 diff、可 review；解密密钥放集群运行时 | 支持 Helm/Kustomize 加密；需管理解密密钥 |
| Sealed Secrets | 控制器生成密钥，`kubeseal` 加密成 `SealedSecret` 可放心进 Git | 绑定 namespace/名称；密钥备份重要 |
| External Secrets Operator | Git 里只存引用，ESO 从 Vault/AWS Secrets Manager 等同到 K8s Secret | 需要外部密钥系统与工作负载身份 |
| Argo CD Vault Plugin | 渲染阶段注入密钥 | 注意插件与 RBAC 权限 |

原则：**Git 里只有加密后的密文或引用，明文密钥不进 Git 历史**；一旦误提交，立刻轮换而不是只删 commit。

---

## 在 AI Infra 里怎么落地

GitOps 在 AI 平台上最典型的用法是管理**平台组件 + 推理服务编排**，而不是把模型权重塞进 Git。

### 推荐目录结构

```
ai-platform-gitops/
├── bootstrap/                     # Argo CD / Flux 自身的安装与引导
├── clusters/
│   ├── prod-gpu-a/                # 集群级配置（App-of-Apps 或 ApplicationSet）
│   └── prod-gpu-b/
├── platform/                      # 控制面组件（带 sync-wave）
│   ├── 00-crds/
│   ├── 10-nvidia-gpu-operator/    # 驱动、Device Plugin、DCGM、MIG 管理器
│   ├── 20-kueue/                  # 队列与配额
│   ├── 30-storage/                # CSI、JuiceFS/Fluid 等
│   └── 40-observability/          # kube-prometheus、DCGM Exporter
├── apps/
│   └── vllm-deepseek/
│       ├── base/
│       └── overlays/prod/         # 镜像 digest、副本、GPU 资源、模型版本引用
└── tenants/                       # 多租户 AppProject / ApplicationSet
```

- 控制面组件按 **sync wave** 排好：CRD → Operator → 队列/配额 → 观测 → 业务负载；
- 推理服务的 `overlays/prod` 里固定**镜像 digest** 与**模型制品版本**（如对象存储路径 / OCI 模型仓库 tag + digest），保证每次部署可复现；
- 训练/推理作业如果是短生命周期的（Job、TrainJob、RayJob），可以用 GitOps 管理模板与运行时配置，但执行实例由队列与调度器创建，别把每次运行的临时 Job 都写回 Git。

### 与 GPU 相关组件的配合

| 场景 | GitOps 管什么 | 不归 GitOps 管什么 |
| --- | --- | --- |
| GPU 节点初始化 | GPU Operator、NFD、DCGM Exporter 的版本与配置、节点标签策略 | 驱动装到哪台卡、硬件健康状态 |
| 队列与配额 | Kueue 的 ClusterQueue/LocalQueue、配额策略 | 此刻队列里排了多少作业（运行时状态） |
| 模型推理 | vLLM/KServe/llm-d 的 Deployment、Service、HPA、路由、镜像 digest | 权重分片、KV Cache 数据、请求路由的实时决策 |
| 存储 | StorageClass、CSI 驱动、JuiceFS/Fluid 配置 | 训练数据集本身、checkpoint 文件 |
| 观测 | PrometheusRule、Grafana Dashboard、告警规则 | 指标样本、日志内容 |
| 大模型权重 | 模型版本/存储地址引用、校验和 | 几十 GB 的权重文件（放对象存储或模型仓库） |

### 要注意的坑

- **HPA 与 Git 里固定 replicas 冲突**：GitOps 声明 `replicas: 2`，HPA 扩到 8，Argo CD 判定 `OutOfSync` 又把副本改回去。解决办法：在 `ignoreDifferences` 里忽略 `/spec/replicas`，或由 HPA 管理副本、Git 只声明最小副本；
- **CRD 与 CR 同时装**：首次部署时 CRD 的 Established 条件可能还没就绪就 apply CR，用 sync wave 把 CRD 排在前面；
- **prune 误删**：`prune: true` 时删除 Git 里的清单会连带删除集群资源，PVC、StatefulSet 相关要慎用，可给关键资源打 `argocd.argoproj.io/sync-options: Prune=false` 并用 AppProject 限制可操作资源类型；
- **紧急 hotfix 与漂移**：生产救火时手动改集群，事后要立刻回写到 Git，否则 self-heal 会把改动还原（救命配置被回滚可能更糟）；应急可以用 Argo CD 的 disable auto-sync 或 `ignoreDifferences`，但要有到期回写流程；
- **大型 Helm Chart / values 渲染失败**：`repo-server` 渲染是 OOM 高发区，给它足够内存；失败看 `argocd app get` 的 `ComparisonError` 与 repo-server 日志；
- **权限边界**：Argo CD 的 AppProject + RBAC 要按团队限制仓库、集群与资源类型；别让所有 App 都有 cluster-admin；
- **密钥管理**：Secret 一律用 SOPS / Sealed Secrets / ESO 处理，禁止明文进 Git；一旦泄漏先轮换。

---

## 故障排查速查

| 现象 | 先查什么 | 常见原因与处理 |
| --- | --- | --- |
| `OutOfSync` 但实际没有差异 | `argocd app diff`、看差异字段 | HPA 副本数、Webhook 注入、CRD 默认值 → `ignoreDifferences` |
| `ComparisonError` | `argocd app get` 条件、repo-server 日志 | Git 凭证/网络、Helm/Kustomize 渲染错误、路径写错 |
| Sync 卡在 `Progressing` | `status.operationState`、相关 Pod/Job 事件 | 健康检查不认 CRD（需 Lua health check）、镜像拉取失败、PVC Pending、hook Job 未完成 |
| `SharedResourceWarning` | 两个 App 是否都包含同一资源 | 重复管理：把公共 CRD/Namespace 收到一个 App 里 |
| 删了 Git 文件但集群里资源还在 | 是否开了 `prune`、资源是否带 `Prune=false`、finalizer | 策略未开或 finalizer 卡住 |
| 自动同步把人工热修改回去了 | 是否开了 selfHeal、是否有 webhook/告警 | 建立热修回写 Git 流程；必要时临时暂停 auto-sync 并登记到期时间 |
| Secret 泄漏 | Git 历史与镜像层 | 先轮换密钥，再清理历史并补 SOPS/ESO/Sealed Secrets |

---

## 常问要点

1. **GitOps 和 CI/CD 什么关系？** CI 负责构建与测试，CD 阶段由 GitOps 控制器拉取 Git 并持续调谐；CI 通常把「更新镜像 digest」提交回 Git；
2. **为什么用 Pull 而不是 Push？** 集群凭证不离开集群、持续对账防漂移、Git 历史天然审计与回滚；
3. **Argo CD 的 Sync 和 Health 有什么区别？** Sync 对比清单是否与 Git 一致；Health 看资源本身是否健康，二者可以独立异常；
4. **Sync waves 和 hooks 区别？** Wave 排常规资源 apply 顺序；Hook 是在 Sync 前后执行的 Job；
5. **Argo CD 怎么知道 CRD 健不健康？** 内置常见资源健康检查，自定义资源需写 Lua health check 或 `argocd-cm` 配置；
6. **模型权重也放 GitOps 仓库吗？** 不放：Git 只存模型版本/地址引用与推理配置，权重放对象存储或 OCI 模型仓库，用 digest 锁定版本；
7. **GitOps 能替代 Karmada/Kueue 吗？** 不能：GitOps 决定「期望状态是什么、同步到哪」，Kueue 管配额与排队，Karmada 管多集群分发与容灾。

---

## 相关阅读

- [训练流水线：Kubeflow、Katib、KFP、Argo Workflows 与 Flyte](10_training_pipelines.md) — 对比 Argo Workflows（批处理 DAG）与 Argo CD（GitOps 交付）的差异；
- [推理服务平台：KServe、Knative、Ray Serve、Triton 与 AIBrix](11_serving_platforms.md) — 被 GitOps 管理的推理服务控制面；
- [多集群与平台化交付：Karmada 与 KAITO](14_multi_cluster_karmada_kaito.md) — 多集群调度与 GitOps 多集群分发的分工；
- [可观测与追踪：OpenTelemetry 在 AI 集群里怎么落地](13_observability_otel.md) — Argo Rollouts 的 AnalysisRun 指标与发布观测；
- [模型仓库与特征存储：Model Registry、Hugging Face Hub、MLflow 与 Feast](../../05_model_training_and_fine_tuning/model_registry_and_features.md) — 权重与模型版本怎么不放进 Git 也能可复现。