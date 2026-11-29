"""Verify a built delivery package contains no private vault/data.

Usage:
  python tools/verify_package.py --root "dist/板砖漫剧工坊-0.1.0/板砖漫剧工坊-0.1.0-便携版/板砖漫剧工坊"
  python tools/verify_package.py --root "dist_pack/板砖漫剧工坊"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

FORBIDDEN_DIRS = {
    "vault", "images", "thumbs", "characters", "prompts", "episodes", "chapters",
    "videos", "tasks", "bibles", "style_bibles", "luts", "quality", "costs",
    "delivery", "exports", "registry", "logs",
}
FORBIDDEN_FILES = {
    ".secrets.json", "settings.json", "taxonomy.json", "style_bible.json",
    "profile.json", "onboarding.json", "registry.sqlite", "assets.json",
}


def verify(root: Path) -> list[str]:
    issues: list[str] = []
    if not root.is_dir():
        return [f"包目录不存在：{root}"]
    if not (root / "板砖漫剧工坊.exe").exists():
        issues.append("缺少 板砖漫剧工坊.exe")
    web_index = root / "_internal" / "web" / "index.html"
    if not web_index.exists():
        issues.append("缺少 _internal/web/index.html")
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        parts = {part.lower() for part in relative.parts}
        if path.is_dir() and parts & FORBIDDEN_DIRS:
            issues.append(f"发现私有目录：{relative}")
        if path.is_file() and path.name.lower() in FORBIDDEN_FILES:
            issues.append(f"发现私有数据文件：{relative}")
        if path.is_file() and path.suffix.lower() in {".md", ".jsonl"} and "vault" in str(relative).lower():
            issues.append(f"疑似私有资料：{relative}")
    # The bundle must not contain a user's source vault path or API keys.
    for path in root.rglob("*"):
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            continue
        if path.suffix.lower() not in {".json", ".txt", ".md", ".js", ".html", ".py", ".css"}:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "ark-4" in text or "sk-" in text and "sk-" not in "sk-xxxx":
            # Avoid false positives from code strings by only flagging long keys.
            import re
            if re.search(r"(?:sk|ark)-[A-Za-z0-9_-]{20,}", text):
                issues.append(f"疑似 API Key 泄漏：{path.relative_to(root)}")
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    args = parser.parse_args(argv)
    issues = verify(Path(args.root))
    if issues:
        print("FAIL")
        for issue in issues:
            print("-", issue)
        return 1
    print("PASS: package contains no vault/private data")
    return 0


if __name__ == "__main__":
    sys.exit(main())
