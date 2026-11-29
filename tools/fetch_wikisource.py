"""Fetch a public-domain Chinese novel from Wikisource as one .txt per chapter.

Wikisource (zh.wikisource.org) hosts public-domain texts with each chapter as
its own subpage, which is exactly what the narrative scanner wants: no splitting
a 600k-character blob by regex afterwards.

Usage:
  python tools/fetch_wikisource.py --page 綠野仙蹤 --dry-run
  python tools/fetch_wikisource.py --page 綠野仙蹤 --out G:\\harness\\novels-src\\绿野仙踪
  python tools/fetch_wikisource.py --page 封神演義 --out ... --limit 5

The script only reads text via the MediaWiki API (action=query, prop=extracts)
and writes plain .txt files.  It never edits Wikisource.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests

API = "https://zh.wikisource.org/w/api.php"
USER_AGENT = "NarrativeScanPilot/0.1 (local research; contact: local user)"
SUBPAGE_SUFFIX = re.compile(r"(\d+)\s*$")
LINK_RE = re.compile(r"\[\[([^\]\|#]+)(?:#[^\]\|]*)?(?:\|([^\]]+))?\]\]")
TEMPLATE_RE = re.compile(r"\{\{[^{}]*\}\}")
TAG_RE = re.compile(r"<[^>]+>")

LICENSE_NOTES = {
    "封神演義": "明代作品，作者逝世逾 100 年，全球公有领域。",
    "西遊記": "明代作品，作者逝世逾 100 年，全球公有领域。",
    "綠野仙蹤": "清代作品，作者逝世逾 100 年，全球公有领域。",
    "蜀山劍俠傳": (
        "作者还珠楼主 1961 年逝世：在中国大陆、港澳台、马来西亚、朝鲜、韩国、越南属公有领域；"
        "但 1948 年发表，在美国要到 2044 年才进入公有领域。私人试验可用，别在美国分发。"
    ),
}


def api(params: dict[str, Any]) -> dict[str, Any]:
    params = dict(params, format="json", formatversion="2")
    last = ""
    for attempt in range(5):
        try:
            response = requests.get(
                API,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=40,
            )
        except requests.RequestException as exc:
            last = str(exc)
            time.sleep(3 + attempt * 3)
            continue
        if response.status_code == 429:
            retry_after = (response.headers.get("Retry-After") or "").strip()
            wait = int(retry_after) if retry_after.isdigit() else 8 + attempt * 7
            last = "HTTP 429（请求太密，等待后重试）"
            print(f"    … 429，等 {wait}s")
            time.sleep(wait)
            continue
        if response.status_code in {500, 502, 503, 504}:
            last = f"HTTP {response.status_code}"
            time.sleep(3 + attempt * 3)
            continue
        response.raise_for_status()
        return response.json()
    raise SystemExit(f"Wikisource API 连续失败：{last}")


def resolve_root(page: str) -> str:
    data = api(
        {
            "action": "query",
            "titles": page,
            "redirects": "1",
            "prop": "info",
        }
    )
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        raise SystemExit(f"找不到页面：{page}")
    canonical = pages[0]["title"]
    print(f"作品页：{canonical}")
    return canonical


def list_subpages(root: str) -> list[str]:
    titles: list[str] = []
    params: dict[str, Any] = {
        "action": "query",
        "list": "allpages",
        "apprefix": f"{root}/",
        "aplimit": "max",
    }
    while True:
        data = api(params)
        batch = data.get("query", {}).get("allpages", [])
        titles.extend(item["title"] for item in batch if item.get("title"))
        if "continue" not in data:
            break
        params.update(data["continue"])
    def number(title: str) -> int:
        match = SUBPAGE_SUFFIX.search(title.rsplit("/", 1)[-1])
        return int(match.group(1)) if match else 0
    # Some works have both 卷001 and 卷21 pages for the same chapter; keep one
    # per chapter number, preferring the zero-padded (canonical-looking) title.
    by_number: dict[int, str] = {}
    for title in titles:
        key = number(title)
        if not key:
            continue
        current = by_number.get(key)
        if current is None or len(title) > len(current):
            by_number[key] = title
    return [by_number[key] for key in sorted(by_number)]


def parse_index(root: str) -> dict[str, str]:
    """Map subpage title -> display title from the work's index page."""
    data = api({"action": "parse", "page": root, "prop": "wikitext"})
    wikitext = data.get("parse", {}).get("wikitext", "") or ""
    mapping: dict[str, str] = {}
    for line in wikitext.splitlines():
        for match in LINK_RE.finditer(line):
            target = match.group(1).strip()
            display = (match.group(2) or "").strip()
            if target.startswith("/"):
                target = root + target
            if not target.startswith(f"{root}/"):
                continue
            display = TAG_RE.sub("", TEMPLATE_RE.sub("", display)).strip()
            tail = line[match.end():]
            tail = TAG_RE.sub("", TEMPLATE_RE.sub("", tail)).strip()
            if tail and len(tail) <= 40 and not tail.startswith("|"):
                display = f"{display} {tail}".strip()
            mapping[target] = display or target.rsplit("/", 1)[-1]
    return mapping


def fetch_chapter(title: str) -> tuple[str, int]:
    data = api(
        {
            "action": "query",
            "prop": "extracts|revisions",
            "explaintext": "1",
            "rvprop": "ids",
            "titles": title,
            "redirects": "1",
        }
    )
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing"):
        raise SystemExit(f"章页不存在：{title}")
    page = pages[0]
    text = page.get("extract") or ""
    revision = (page.get("revisions") or [{}])[0].get("revid")
    text = "\n".join(
        line.replace("\u3000", " ").strip() for line in text.splitlines()
    )
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, int(revision or 0)


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="从维基文库抓取公版小说，按回保存为 txt")
    parser.add_argument("--page", required=True, help="作品页名，如 綠野仙蹤 / 封神演義")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--limit", type=int, default=0, help="只抓前 N 回（试跑）")
    parser.add_argument("--delay", type=float, default=0.6, help="每次请求间隔秒")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的回目")
    parser.add_argument("--dry-run", action="store_true", help="只列回目，不写文件")
    args = parser.parse_args()

    root = resolve_root(args.page)
    subpages = list_subpages(root)
    if not subpages:
        raise SystemExit(f"{root} 没有子页面")
    if args.limit:
        subpages = subpages[: args.limit]
    titles = parse_index(root)
    out = Path(args.out)
    print(f"共 {len(subpages)} 回；索引标题 {len(titles)} 条；输出 {out}")
    if args.dry_run:
        for title in subpages[:20]:
            print("  ", title, "->", titles.get(title, ""))
        if len(subpages) > 20:
            print(f"  …… 其余 {len(subpages) - 20} 回")
        return

    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    for index, title in enumerate(subpages, start=1):
        suffix = title.rsplit("/", 1)[-1]
        match = SUBPAGE_SUFFIX.search(suffix)
        number = int(match.group(1)) if match else index
        display = titles.get(title, suffix)
        if not re.match(r"^第\s*[0-9零〇一二三四五六七八九十百千两]+\s*回", display):
            display = f"第{number}回 {display}".strip()
        target = out / f"第{number:03d}回.txt"
        if target.exists() and not args.force:
            manifest.append({"file": target.name, "title": title, "chars": target.stat().st_size})
            print(f"  = {target.name} 已存在")
            continue
        text, revision = fetch_chapter(title)
        if not text:
            print(f"  ! {title} 无正文，跳过")
            continue
        target.write_text(f"{display}\n\n{text}\n", encoding="utf-8")
        manifest.append(
            {
                "file": target.name,
                "title": title,
                "display": display,
                "chars": len(text),
                "revision": revision,
                "url": f"https://zh.wikisource.org/wiki/{title.replace(' ', '_')}",
            }
        )
        print(f"  + {target.name} {len(text)} 字")
        time.sleep(max(0.0, args.delay))

    (out / "manifest.json").write_text(
        json.dumps(
            {
                "source": f"https://zh.wikisource.org/wiki/{root.replace(' ', '_')}",
                "license": LICENSE_NOTES.get(root, "维基文库公有领域作品；具体以作品页版权声明为准。"),
                "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
                "chapters": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    total = sum(item.get("chars") or 0 for item in manifest)
    print(f"\n完成：{len(manifest)} 回，约 {total:,} 字。清单：{out / 'manifest.json'}")


if __name__ == "__main__":
    main()
