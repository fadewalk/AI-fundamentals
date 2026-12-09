#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地验收：检查 Hugo 产物里的站内链接、图片和几条硬约束。

用法：
    python3 tools/check_site.py            # 检查 hugo/public
退出码：0 通过，1 有问题。
"""

from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "hugo" / "public"
BASE = "/AI-fundamentals/"

# --minify 会省掉属性引号，三种写法都要认
ATTR = re.compile(r"""(?:href|src)=(?:"([^"]+)"|'([^']+)'|([^\s>"']+))""")
BAD_WORDS = re.compile(r"(staticrypt|WebCrypto|password-gate|请输入密码|解密查看)", re.I)


def target_file(url: str) -> Path | None:
    """把站内 URL 映射到产物文件；外部链接返回 None。"""
    path = urllib.parse.urlparse(url).path
    if url.startswith(("http://", "https://")) and "fadewalk.github.io" not in url:
        return None
    if url.startswith("//"):
        return None
    if path.startswith(BASE):
        path = path[len(BASE):]
    elif path.startswith("/"):
        path = path.lstrip("/")
    else:
        return None
    if not path or path.endswith("/"):
        path += "index.html"
    target = PUBLIC / urllib.parse.unquote(path)
    if target.is_dir():
        target = target / "index.html"
    return target


def main() -> int:
    if not (PUBLIC / "index.html").exists():
        print("没有找到 hugo/public，先跑 python3 tools/build_hugo.py && hugo")
        return 1

    pages = list(PUBLIC.rglob("*.html"))
    missing: dict[str, set[str]] = {}
    checked = 0
    bad = []

    for page in pages:
        text = page.read_text(encoding="utf-8", errors="ignore")
        if 'class="td-' not in text:
            continue  # 归档的第三方页面快照，不是本站渲染的页面
        rel = page.relative_to(PUBLIC).as_posix()
        for word in BAD_WORDS.findall(text):
            bad.append((rel, word))
        urls = {next(x for x in m if x) for m in ATTR.findall(text)}
        for url in urls:
            if url.startswith(("#", "mailto:", "javascript:", "data:")):
                continue
            target = target_file(url)
            if target is None:
                continue
            checked += 1
            if not target.exists():
                missing.setdefault(rel, set()).add(url)

    print(f"页面 {len(pages)} 个，检查站内链接 {checked} 条")
    if bad:
        print(f"发现加密/密码门相关字样 {len(bad)} 处：", bad[:5])
    if missing:
        total = sum(len(v) for v in missing.values())
        print(f"失效站内链接 {total} 条，涉及 {len(missing)} 个页面：")
        for page, urls in list(missing.items())[:10]:
            for url in list(urls)[:3]:
                print(f"  {page} -> {url}")
    else:
        print("站内链接全部可达")
    return 1 if (missing or bad) else 0


if __name__ == "__main__":
    sys.exit(main())
