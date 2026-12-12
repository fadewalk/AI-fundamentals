#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把仓库里的中文 Markdown 组装成 Hugo + OINK 站点的内容树。

用法：
    python3 tools/build_hugo.py            # 生成 hugo/content/docs 与 hugo/static/docs

规则：
- 上游 Markdown 零改动：只在构建目录里生成 front matter、改写站内链接。
- 每个目录都有 `_index.md`（章节首页）：有 README.md 就用它，没有就用目录名起个标题。
- 页面 URL 用 front matter `url` 固定，链接改写与之一一对应，不依赖 Hugo 的路径清洗。
- 图片、HTML、PDF、代码样例复制到 hugo/static/docs/，站点内用 /docs/<仓库路径> 引用。
- .pptx/.ppt/.mp4/.zip/.docx/.xlsx 不进站点，链接指回上游 GitHub。
- 只构建中文单语站点：仓库没有独立英文目录，站点也不生成 /en/ 与密码门。
"""

from __future__ import annotations

import posixpath
import re
import shutil
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "hugo" / "content" / "docs"
STATIC = ROOT / "hugo" / "static" / "docs"

UPSTREAM = "https://github.com/ForceInjection/AI-fundamentals"
SITE_PREFIX = "/docs"

SKIP_DIRS = {
    ".git", ".github", ".playwright-mcp", ".v2c", ".video_agent", ".venv",
    "node_modules", "__pycache__", "build", "tools", "site", "hugo", "work",
    ".trae", ".qoder", ".claude",
}
SKIP_FILES = {
    "CLAUDE.md", "AGENTS.md", "LICENSE", ".gitignore", ".pre-commit-config.yaml",
}
# 不进站点的二进制（体积大、浏览器体验差），链接回上游
LINKOUT_EXT = {".pptx", ".ppt", ".pptm", ".mp4", ".mov", ".zip", ".docx", ".xlsx"}
# 站内自托管的静态资源
HOST_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico",
    ".html", ".css", ".js", ".json", ".csv", ".txt", ".pdf", ".ipynb",
    ".py", ".c", ".h", ".cu", ".sh", ".yaml", ".yml", ".plist", ".jsonl",
    ".toml", ".patch", ".diff", ".go", ".rs", ".java", ".cpp", ".hpp",
    ".proto", ".sql", ".conf", ".ini", ".log", ".out", ".pem", ".crt", ".key",
}
HTML_INDEX_DIRS = {"10_ai_related_course/ai_coding"}

TITLE_CLEAN = [
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"[`*_~]"), ""),
]
SEG_BAD = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff.\-_]+")


def sanitize_seg(name: str) -> str:
    """目录/文件名 → URL 片段：空格转 -、去掉标点，保留中文。"""
    s = name.strip()
    s = re.sub(r"\s+", "-", s)
    s = SEG_BAD.sub("", s.lower() if not re.search(r"[\u4e00-\u9fff]", s) else s)
    s = re.sub(r"-{2,}", "-", s).strip("-.")
    return s or "page"


def quote(path: str) -> str:
    return urllib.parse.quote(path, safe="/-._~!$&'()*+,;=:@")


def read_front_matter(text: str):
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            fm = {}
            for line in text[4:end].splitlines():
                m = re.match(r"^([A-Za-z_][\w-]*):\s*(.+?)\s*$", line)
                if m:
                    fm[m.group(1)] = m.group(2).strip().strip("'\"")
            return fm, text[end + 5:]
    return {}, text


def strip_h1(body: str):
    lines = body.splitlines()
    for i, line in enumerate(lines[:15]):
        if re.match(r"^#\s+\S", line):
            title = line[2:].strip()
            for pat, rep in TITLE_CLEAN:
                title = pat.sub(rep, title)
            title = re.sub(r"\s+", " ", title).strip()
            rest = lines[:i] + lines[i + 1:]
            while rest and not rest[0].strip():
                rest.pop(0)
            return title, "\n".join(rest)
    return "", body


def first_paragraph(body: str) -> str:
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line[0] in "#|>-*+<!" or line.startswith("```") or line.startswith("~~~"):
            continue
        if re.match(r"^\d+\.\s", line):
            continue
        text = line
        for pat, rep in TITLE_CLEAN:
            text = pat.sub(rep, text)
        text = text.replace("\\", "")
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 12:
            continue
        return text[:110].rstrip("，,。；;：:") + ("…" if len(text) > 110 else "")
    return ""


def split_fences(text: str):
    parts = []
    buf = []
    fence = None
    for line in text.splitlines(keepends=True):
        m = re.match(r"^\s*(```+|~~~+)", line)
        if fence is None and m:
            if buf:
                parts.append((False, "".join(buf)))
                buf = []
            fence = m.group(1)[0] * 3
            buf.append(line)
        elif fence is not None and m and m.group(1).startswith(fence):
            buf.append(line)
            parts.append((True, "".join(buf)))
            buf = []
            fence = None
        else:
            buf.append(line)
    if buf:
        parts.append((fence is not None, "".join(buf)))
    return parts


INLINE_CODE = re.compile(r"(`+)(.+?)\1", re.S)


def protect_inline_code(text: str):
    store = []

    def repl(m):
        store.append(m.group(0))
        return f"\x00{len(store) - 1}\x00"

    return INLINE_CODE.sub(repl, text), store


def restore_inline_code(text: str, store):
    for i, code in enumerate(store):
        text = text.replace(f"\x00{i}\x00", code)
    return text


MD_LINK = re.compile(
    r"(?P<bang>!?)\[(?P<label>[^\]\n]*)\]\((?P<target><[^>]+>|[^)\s]+)(?P<title>\s+(?:\"[^\"]*\"|'[^']*'))?\)"
)
HTML_ATTR = re.compile(r'(?P<attr>\b(?:src|href))="(?P<url>[^"]+)"')
HTML_INDEX_SET = {d + "/index.html" for d in HTML_INDEX_DIRS}


class Builder:
    def __init__(self):
        self.pages: dict[str, str] = {}
        self.dirs: dict[str, str] = {}
        self.missing: list[tuple[str, str]] = []
        self.written = 0
        self.copied = 0

    def asset_url(self, rel: str) -> str:
        if rel in HTML_INDEX_SET:
            rel = rel.rsplit("/", 1)[0] + "/demo.html"
        return f"{SITE_PREFIX}/{quote(rel)}"

    def resolve(self, base_rel: str, target: str) -> str | None:
        target = target.strip().strip("`")
        if "\x00" in target:
            return None
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("//"):
            return None
        if target.startswith("#"):
            return None
        path = target.split("#", 1)[0].split("?", 1)[0]
        if not path:
            return None
        path = urllib.parse.unquote(path)
        if path.startswith("/"):
            norm = posixpath.normpath(path.lstrip("/"))
        else:
            norm = posixpath.normpath(posixpath.join(posixpath.dirname(base_rel), path))
        if norm.startswith(".."):
            return None
        # 上游偶有层级写错的相对链接：目标不存在但根目录有同名文件时按根目录解析
        if not (ROOT / norm).exists() and norm.lower().endswith(".md"):
            if (ROOT / posixpath.basename(norm)).is_file():
                norm = posixpath.basename(norm)
        if path.endswith("/") and not norm.endswith("/"):
            norm += "/"
        return norm

    def rewrite_target(self, base_rel: str, target: str):
        norm = self.resolve(base_rel, target)
        if norm is None:
            return None
        anchor = "#" + target.split("#", 1)[1] if "#" in target else ""
        if norm in ("", "."):
            return f"{SITE_PREFIX}/{anchor}"
        bare = norm.rstrip("/")
        if norm.endswith("/") or (ROOT / bare).is_dir():
            if bare in self.dirs:
                return self.dirs[bare] + anchor
            if (ROOT / bare).is_dir():
                return f"{UPSTREAM}/tree/main/{quote(bare)}"
            # 目录在仓库里不存在（例如只放本地 PDF、被 .gitignore 的 papers/），退成纯文本
            self.missing.append((base_rel, target))
            return ""
        if norm in self.pages:
            return self.pages[norm] + anchor
        suffix = Path(norm).suffix.lower()
        if suffix == ".md":
            return None
        if suffix in LINKOUT_EXT:
            return f"{UPSTREAM}/blob/main/{quote(norm)}"
        if (ROOT / norm).is_file():
            if suffix not in HOST_EXT:
                return f"{UPSTREAM}/blob/main/{quote(norm)}"
            return self.asset_url(norm) + anchor
        self.missing.append((base_rel, target))
        return ""

    def rewrite_links(self, base_rel: str, body: str) -> str:
        out = []
        for is_code, seg in split_fences(body):
            if is_code:
                out.append(seg)
                continue
            # 上游偶有把链接目标写成 `path` 的，先把反引号去掉再解析
            seg = re.sub(r"\]\(`([^`\n]+)`\)", r"](\1)", seg)
            seg, code_store = protect_inline_code(seg)

            # 形如 [general](92) 的数字目标不是链接，按原文口径改成括注
            seg = re.sub(r"\[([^\]\n]+)\]\((\d+)\)", r"\1（\2）", seg)

            def md_repl(m):
                new = self.rewrite_target(base_rel, m.group("target"))
                if new is None:
                    return m.group(0)
                if new == "":
                    # 目标文件在仓库里确实不存在（上游 .gitignore 掉的产物），退成纯文本
                    return m.group("label")
                return f"{m.group('bang')}[{m.group('label')}]({new}{m.group('title') or ''})"

            seg = MD_LINK.sub(md_repl, seg)

            def attr_repl(m):
                new = self.rewrite_target(base_rel, m.group("url"))
                if new is None or new == "":
                    return m.group(0)
                return f'{m.group("attr")}="{new}"'

            seg = HTML_ATTR.sub(attr_repl, seg)
            out.append(restore_inline_code(seg, code_store))
        return "".join(out)


BUILDER = Builder()


def collect_md() -> list[Path]:
    mds = []
    for path in sorted(ROOT.rglob("*.md")):
        rel = path.relative_to(ROOT)
        parts = rel.parts
        if any(p in SKIP_DIRS or p.startswith(".") for p in parts[:-1]):
            continue
        if path.name in SKIP_FILES or path.name.startswith("."):
            continue
        mds.append(path)
    return mds


def order_key(name: str) -> tuple[int, str]:
    m = re.match(r"^(\d+)", name)
    return (int(m.group(1)) if m else 999, name)


def dir_title(dir_rel: str) -> str:
    base = posixpath.basename(dir_rel)
    base = re.sub(r"^\d+[_-]?", "", base)
    base = base.replace("_", " ").strip()
    return base or posixpath.basename(dir_rel)


def register(md_files: list[Path]):
    dirs = {""}
    for path in md_files:
        d = posixpath.dirname(path.relative_to(ROOT).as_posix())
        while d and d not in dirs:
            dirs.add(d)
            d = posixpath.dirname(d)

    for d in sorted(dirs):
        if not d:
            BUILDER.dirs[""] = "/docs/"
            continue
        segs = [sanitize_seg(s) for s in d.split("/")]
        BUILDER.dirs[d] = f"{SITE_PREFIX}/{'/'.join(segs)}/"

    # 同级条目（子目录 + 页面）按仓库文件名顺序统一编号，侧栏顺序与目录一致
    entries: dict[str, list[tuple[str, str]]] = {}
    for d in dirs:
        if d:
            entries.setdefault(posixpath.dirname(d), []).append(("dir", d))
    pages_by_dir: dict[str, list[Path]] = {}
    for path in md_files:
        rel = path.relative_to(ROOT).as_posix()
        d = posixpath.dirname(rel)
        pages_by_dir.setdefault(d, []).append(path)
        if path.name != "README.md":
            entries.setdefault(d, []).append(("page", rel))

    weights: dict[str, int] = {}
    dir_weights: dict[str, int] = {}
    for parent, items in entries.items():
        items.sort(key=lambda it: order_key(posixpath.basename(it[1]).removesuffix(".md")))
        for i, (kind, rel) in enumerate(items):
            if kind == "dir":
                dir_weights[rel] = (i + 1) * 10
            else:
                weights[rel] = (i + 1) * 10
    BUILDER.dir_weights = dir_weights

    plan = []
    for d, files in pages_by_dir.items():
        for path in sorted(files, key=lambda p: order_key(p.name)):
            rel = path.relative_to(ROOT).as_posix()
            if rel == "README.md":
                plan.append((path, "map.md", "/docs/map/", 5))
                BUILDER.pages[rel] = "/docs/map/"
            elif path.name == "README.md":
                plan.append((path, posixpath.join(d, "_index.md"), BUILDER.dirs[d], dir_weights.get(d, 90000)))
                BUILDER.pages[rel] = BUILDER.dirs[d]
            else:
                url = f"{BUILDER.dirs[d]}{sanitize_seg(path.stem)}/" if d else f"{SITE_PREFIX}/{sanitize_seg(path.stem)}/"
                plan.append((path, posixpath.join(d, f"{path.stem}.md"), url, weights.get(rel, 90000)))
                BUILDER.pages[rel] = url
    return plan


def copy_asset(rel: str):
    src = ROOT / rel
    dst_rel = rel
    if rel in HTML_INDEX_SET:
        dst_rel = rel.rsplit("/", 1)[0] + "/demo.html"
    dst = STATIC / dst_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if rel in HTML_INDEX_SET:
        text = src.read_text(encoding="utf-8", errors="ignore")
        text = text.replace('href="index.html"', 'href="demo.html"')
        text = text.replace("url(index.html)", "url(demo.html)")
        dst.write_text(text, encoding="utf-8")
    else:
        shutil.copy2(src, dst)
    BUILDER.copied += 1


def copy_static_files(md_files: list[Path]):
    md_set = {p.relative_to(ROOT).as_posix() for p in md_files}
    for path in sorted(ROOT.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(ROOT).as_posix()
        parts = path.relative_to(ROOT).parts
        if any(p in SKIP_DIRS or p.startswith(".") for p in parts[:-1]):
            continue
        if rel in md_set or path.name.startswith("."):
            continue
        suffix = path.suffix.lower()
        if suffix in LINKOUT_EXT or suffix not in HOST_EXT:
            continue
        copy_asset(rel)


def yaml_scalar(value: str) -> str:
    if re.search(r"[:#\[\]{}&*!|>'\"%@`]", value) or value.strip() != value:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def write_page(rel: str, out_rel: str, url: str, weight: int):
    raw = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
    fm, body = read_front_matter(raw)
    title, body = strip_h1(body)
    title = fm.get("title") or title or dir_title(posixpath.dirname(rel) or rel)
    is_section = out_rel.endswith("_index.md") or out_rel == "map.md"
    if out_rel == "map.md":
        title = "全库知识地图"
    # 形如「视频生成模型（12_video_generation）」的目录名后缀不进标题
    title = re.sub(r"\s*[（(][A-Za-z0-9_\- ]+[）)]\s*$", "", title).strip() or title

    description = ""
    if is_section:
        description = fm.get("description") or first_paragraph(body)
        if description and not fm.get("description"):
            lines = body.splitlines()
            for i, line in enumerate(lines):
                stripped = line.strip()
                if not stripped or stripped[0] in "#|>-*+<!":
                    continue
                if re.match(r"^\d+\.\s", stripped):
                    continue
                del lines[i]
                break
            body = "\n".join(lines).lstrip("\n")

    body = BUILDER.rewrite_links(rel, body)

    front = [f"title: {yaml_scalar(title)}"]
    if is_section:
        short = "知识地图" if out_rel == "map.md" else re.split(r"[（(]", title, maxsplit=1)[0].strip()
        if short and short != title and len(short) >= 2:
            front.append(f"linkTitle: {yaml_scalar(short)}")
    if description:
        front.append(f"description: {yaml_scalar(description)}")
    front.append(f"url: {yaml_scalar(url)}")
    front.append(f"weight: {weight}")

    dst = CONTENT / out_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("---\n" + "\n".join(front) + "\n---\n\n" + body.rstrip() + "\n", encoding="utf-8")
    BUILDER.written += 1


def write_auto_sections(plan, md_files):
    """没有 README 的目录补一个章节首页，保证它的 URL 真实存在。"""
    have = {posixpath.dirname(p.relative_to(ROOT).as_posix()) for p, out, _, _ in plan if out.endswith("_index.md")}
    md_dirs = {posixpath.dirname(p.relative_to(ROOT).as_posix()) for p in md_files}
    for d, url in sorted(BUILDER.dirs.items()):
        if not d or d in have or d not in md_dirs:
            continue
        weight = getattr(BUILDER, "dir_weights", {}).get(d, 90000)
        front = [f"title: {yaml_scalar(dir_title(d))}", f"url: {yaml_scalar(url)}", f"weight: {weight}"]
        dst = CONTENT / d / "_index.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("---\n" + "\n".join(front) + "\n---\n", encoding="utf-8")
        BUILDER.written += 1


def write_docs_index():
    (CONTENT / "_index.md").write_text(
        """---
title: 文档总览
linkTitle: 文档总览
description: 从硬件架构、集群运维、云原生平台，到 LLM 理论、推理系统、Agent 与 RAG 的完整目录。
url: /docs/
weight: 1
cascade:
  type: docs
---

全库按 15 个主题分区组织，每个分区首页本身就是一份导读：先给这一块要回答的问题，再给出内部文章的阅读顺序。

如果不知道从哪进，先看 **[全库知识地图](/docs/map/)**——按学习路径把 800 多篇文档串成一条线；也可以直接按左侧目录逐章翻。
""",
        encoding="utf-8",
    )
    BUILDER.written += 1


def main():
    for d in (CONTENT, STATIC):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    md_files = collect_md()
    plan = register(md_files)
    copy_static_files(md_files)
    for path, out_rel, url, weight in plan:
        write_page(path.relative_to(ROOT).as_posix(), out_rel, url, weight)
    write_auto_sections(plan, md_files)
    write_docs_index()

    print(f"页面 {BUILDER.written} 篇，静态文件 {BUILDER.copied} 个")
    if BUILDER.missing:
        print(f"未能解析的站内链接 {len(BUILDER.missing)} 处（原样保留）：", file=sys.stderr)
        for rel, target in BUILDER.missing[:20]:
            print(f"  {rel} -> {target!r}", file=sys.stderr)


if __name__ == "__main__":
    main()
