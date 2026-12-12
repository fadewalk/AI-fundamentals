# AGENTS.md

AI Fundamentals 是中文 AI 基础设施知识库：硬件架构 → 集群运维 → 云原生 → 底层编程 → LLM 理论 → 推理系统 → Agent/RAG，以 Markdown 为主，每个目录有自己的 README 门户。

项目约定、技能体系、写作与提交规范统一维护在 **[CLAUDE.md](CLAUDE.md)**，请直接读它。本文件只是给自动读取 AGENTS.md 的工具（Copilot / Trae / Qoder 等）的稳定入口——保持小，勿在此堆内容。

## 站点

线上站点 `https://fadewalk.github.io/AI-fundamentals/` 用 **Hugo + OINK**（`github.com/pgsty/oink`，Go module 引入）构建，配置在 `hugo/hugo.yaml`，模板覆盖只有 `hugo/layouts/_partials/shell/sidebar-tree-node.html`（800 多页时把侧栏裁到 2 层，其余与主题一致）。

```sh
python3 tools/build_hugo.py      # 仓库根目录 Markdown → hugo/content/docs 与 hugo/static/docs
cd hugo && hugo --environment production \
  --baseURL https://fadewalk.github.io/AI-fundamentals/ --minify --printPathWarnings
python3 tools/check_site.py      # 站内链接、图片可达性与“无密码门”检查
```

- `hugo/content/docs/`、`hugo/static/docs/`、`hugo/public/` 都是生成物，已在 `.gitignore`，不要提交。
- 上游 Markdown 不改：标题、front matter、链接改写都在 `tools/build_hugo.py` 里做。加新目录/新文章后重跑脚本即可，排序按文件名（数字前缀优先）。
- 正文以上游为准：`ForceInjection/AI-fundamentals` 是唯一内容源，本站不自行改写、增删文章；排版、导航、首页、样式、链接改写才是本站该做的事。合并冲突时取上游版本，唯一的例外是站点自身的文件（`hugo/`、`tools/`、`.github/`、`AGENTS.md`、`.gitignore`）。
- 站点公开可读：**不设密码门、不做前端解密**；只构建中文单语，不生成 `/en/`，也不加英文翻译目录。
- `.pptx/.ppt/.mp4/.zip/.docx/.xlsx` 不进站点，链接指回上游 GitHub；PDF、图片、HTML 演示页随站点托管。
- 同步上游就在本仓库做，不需要另存一份镜像：`git fetch upstream && git merge upstream/main`，合并后重跑上面三条命令再推送。冲突通常只出在手改过的正文。
