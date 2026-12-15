"""Keep route declarations, ``routes/manifest.py`` and docs/API.md in sync.

Usage:
    python tools/check_api_docs.py          # check (CI)
    python tools/check_api_docs.py --write  # regenerate manifest + docs index

The extractor is intentionally conservative: it walks the route handler
functions, tracks constraints on ``route`` and ``method``, and records every
response-producing branch.  If a new routing construct cannot be understood it
will usually be skipped rather than invented; adding a route still requires
running --write, so the drift check fails until the manifest and docs are
updated.
"""

from __future__ import annotations

import ast
import itertools
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
ROUTE_FILES = sorted(
    path
    for path in (ROOT / "darkroom" / "routes").glob("*.py")
    if path.name not in {"__init__.py", "util.py", "manifest.py"}
)
ROUTE_FILES.append(ROOT / "darkroom" / "http_api.py")
MANIFEST = ROOT / "darkroom" / "routes" / "manifest.py"
DOCS = ROOT / "docs" / "API.md"
START = "<!-- ROUTES:START -->"
END = "<!-- ROUTES:END -->"


def _literal(node: ast.AST) -> Any:
    try:
        return ast.literal_eval(node)
    except Exception:  # noqa: BLE001
        return None


def _merge_ctx(base: dict[Any, Any], extra: dict[Any, Any]) -> dict[Any, Any] | None:
    merged = dict(base)
    for key, value in extra.items():
        if key == "fixed":
            if "fixed" in merged and merged["fixed"] != value:
                return None
            merged["fixed"] = value
        elif key in {"len", "prefix"}:
            if key in merged and merged[key] != value:
                return None
            merged[key] = value
        elif isinstance(key, tuple) and key[0] == "pos":
            idx = key[1]
            values = set(value)
            if ("pos", idx) in merged:
                values &= set(merged[("pos", idx)])
            if not values:
                return None
            merged[("pos", idx)] = tuple(sorted(values))
    return merged


def _parse_atom(node: ast.AST) -> list[tuple[dict[Any, Any], set[str] | None]] | None:
    if isinstance(node, ast.BoolOp):
        parts = [_parse_atom(value) for value in node.values]
        relevant = [part for part in parts if part is not None]
        if isinstance(node.op, ast.And):
            if not relevant:
                return None
            out: list[tuple[dict[Any, Any], set[str] | None]] = []
            for combo in itertools.product(*relevant):
                ctx: dict[Any, Any] = {}
                methods: set[str] | None = None
                valid = True
                for c, m in combo:
                    if m is not None:
                        methods = m if methods is None else (methods & m)
                    merged = _merge_ctx(ctx, c)
                    if merged is None:
                        valid = False
                        break
                    ctx = merged
                if valid and methods != set():
                    out.append((ctx, methods))
            return out
        if any(part is None for part in parts):
            return [({}, None)]
        out = []
        for part in parts:
            out.extend(part or [])
        return out
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return None
    left, op, right = node.left, node.ops[0], node.comparators[0]
    if isinstance(left, ast.Name) and left.id == "method":
        if isinstance(op, ast.Eq):
            value = _literal(right)
            if isinstance(value, str) and value.upper() in METHODS:
                return [({}, {value.upper()})]
        if isinstance(op, ast.In) and isinstance(right, (ast.Set, ast.Tuple, ast.List)):
            values = {
                str(value).upper()
                for value in (_literal(item) for item in right.elts)
                if isinstance(value, str) and str(value).upper() in METHODS
            }
            if values:
                return [({}, values)]
        return None
    if isinstance(left, ast.Name) and left.id == "route":
        if isinstance(op, ast.Eq):
            value = _literal(right)
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                return [({"fixed": tuple(value)}, None)]
        if isinstance(op, ast.In) and isinstance(right, (ast.Set, ast.Tuple, ast.List)):
            values = []
            for item in right.elts:
                value = _literal(item)
                if isinstance(value, list) and all(isinstance(part, str) for part in value):
                    values.append(tuple(value))
            if values:
                return [({"fixed": value}, None) for value in values]
    if isinstance(left, ast.Subscript) and isinstance(left.value, ast.Name) and left.value.id == "route":
        index = left.slice
        if isinstance(index, ast.Constant) and isinstance(index.value, int):
            if isinstance(op, ast.Eq):
                value = _literal(right)
                if isinstance(value, str):
                    return [({("pos", index.value): (value,)}, None)]
            if isinstance(op, ast.In) and isinstance(right, (ast.Set, ast.Tuple, ast.List)):
                values = [
                    str(value)
                    for value in (_literal(item) for item in right.elts)
                    if isinstance(value, str)
                ]
                if values:
                    return [({("pos", index.value): tuple(values)}, None)]
        if (
            isinstance(op, ast.Eq)
            and isinstance(index, ast.Slice)
            and index.lower is None
            and isinstance(index.upper, ast.Constant)
        ):
            value = _literal(right)
            if isinstance(value, list):
                return [({"prefix": tuple(value)}, None)]
            if isinstance(value, str):
                return [({"prefix": (value,)}, None)]
    if (
        isinstance(left, ast.Call)
        and isinstance(left.func, ast.Name)
        and left.func.id == "len"
        and left.args
        and isinstance(left.args[0], ast.Name)
        and left.args[0].id == "route"
        and isinstance(op, ast.Eq)
    ):
        value = _literal(right)
        if isinstance(value, int):
            return [({"len": value}, None)]
    return None


def _parse_test(node: ast.AST) -> list[tuple[dict[Any, Any], set[str] | None]] | None:
    if isinstance(node, ast.BoolOp):
        parts = [_parse_test(value) for value in node.values]
        if isinstance(node.op, ast.And):
            relevant = [part for part in parts if part is not None]
            if not relevant:
                return None
            out: list[tuple[dict[Any, Any], set[str] | None]] = []
            for combo in itertools.product(*relevant):
                ctx: dict[Any, Any] = {}
                methods: set[str] | None = None
                valid = True
                for c, m in combo:
                    if m is not None:
                        methods = m if methods is None else (methods & m)
                    merged = _merge_ctx(ctx, c)
                    if merged is None:
                        valid = False
                        break
                    ctx = merged
                if valid and methods != set():
                    out.append((ctx, methods))
            return out
        if any(part is None for part in parts):
            return [({}, None)]
        out = []
        for part in parts:
            out.extend(part or [])
        return out
    return _parse_atom(node)


def _param_name(raw: list[str], index: int) -> str:
    """Stable, human-friendly placeholder names for docs."""
    previous = raw[index - 1] if index > 0 else ""
    if previous == "frame-candidates":
        return "role"
    if index >= 2 and raw[index - 2] == "frame-candidates":
        return "imageId"
    if previous == "takes":
        return "action" if raw and raw[0] == "shorts" else "takeId"
    return {
        "episodes": "id",
        "characters": "id",
        "images": "id",
        "prompts": "id",
        "shorts": "id",
        "seasons": "id",
        "packs": "id",
        "assets": "id",
        "loras": "id",
        "jobs": "id",
        "voices": "id",
        "beats": "index",
        "scenes": "sceneId",
        "cast": "castId" if raw and raw[0] == "shorts" else "index",
        "shots": "shotId",
        "keyframes": "keyframeId",
        "chains": "chainId",
        "locations": "index",
        "local-engines": "engineId",
        "chapters": "chapterId",
    }.get(previous, "id")


def _render_path(fixed: tuple[str, ...] | None, prefix: tuple[str, ...] | None, pos: dict[int, tuple[str, ...]], length: int | None) -> list[str]:
    if fixed is not None:
        return ["/api/" + "/".join(fixed)]
    base = list(prefix or [])
    maximum = max(pos, default=-1)
    total = length if length is not None else maximum + 1
    if length is not None and len(base) > total:
        return []
    choices: list[list[str]] = []
    for index in range(len(base), max(0, total)):
        values = pos.get(index)
        if values:
            choices.append([value if not value.startswith("{") else "{" + _param_name([], index) + "}" for value in values])
        else:
            # We need the surrounding raw resource names for a nice placeholder.
            choices.append([None])  # type: ignore[list-item]
    out: list[str] = []
    for combo in itertools.product(*choices) if choices else [()]:
        segments = list(base)
        for offset, value in enumerate(combo):
            index = len(base) + offset
            if value is None:
                segments.append("{" + _param_name(segments, index) + "}")
            else:
                segments.append(value)
        out.append("/api/" + "/".join(segments))
    return out


def _visit(
    statements: list[ast.stmt],
    ctx: dict[Any, Any],
    methods: set[str] | None,
    found: set[tuple[tuple[str, ...], str]],
) -> None:
    for stmt in statements:
        if isinstance(stmt, ast.If):
            alternatives = _parse_test(stmt.test)
            if alternatives is None:
                _visit(stmt.body, ctx, methods, found)
                _visit(stmt.orelse, ctx, methods, found)
                continue
            for extra, extra_methods in alternatives:
                merged = _merge_ctx(ctx, extra)
                if merged is None:
                    continue
                next_methods = methods
                if extra_methods is not None:
                    next_methods = extra_methods if methods is None else (methods & extra_methods)
                if next_methods == set():
                    continue
                _visit(stmt.body, merged, next_methods, found)
            # Method branches often use if/elif/else.  Route-only else branches
            # are rare; recurse only for method negation, avoiding invented paths.
            if stmt.orelse:
                _visit(stmt.orelse, ctx, methods, found)
        elif isinstance(stmt, ast.Return):
            if not (
                ctx.get("fixed")
                or ctx.get("prefix")
                or any(isinstance(key, tuple) and key[0] == "pos" for key in ctx)
            ):
                continue
            raw = _render_path(
                ctx.get("fixed"),
                ctx.get("prefix"),
                {key[1]: value for key, value in ctx.items() if isinstance(key, tuple) and key[0] == "pos"},
                ctx.get("len"),
            )
            for path in raw:
                for method in (methods or set(METHODS)):
                    found.add((tuple(path.split("/")), method))
        elif isinstance(stmt, (ast.With, ast.Try, ast.For, ast.While)):
            for attribute in ("body", "orelse", "finalbody"):
                inner = getattr(stmt, attribute, None) or []
                _visit(inner, ctx, methods, found)
            for handler in getattr(stmt, "handlers", []) or []:
                _visit(handler.body, ctx, methods, found)


def extract_routes() -> set[tuple[str, str]]:
    found: set[tuple[tuple[str, ...], str]] = set()
    for file in ROUTE_FILES:
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
        functions: list[ast.FunctionDef] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in {"handle", "_handle_api"}:
                functions.append(node)
        for function in functions:
            _visit(function.body, {}, None, found)
    routes = {("/".join(parts), method) for parts, method in found}
    routes.add(("/api", "GET"))
    # Keep only API paths; media/static routes are served by another dispatcher.
    return {(method, path) for path, method in routes if path.startswith("/api")}


def grouped_routes() -> list[dict[str, Any]]:
    by_path: dict[str, set[str]] = {}
    for method, path in extract_routes():
        by_path.setdefault(path, set()).add(method)
    order = {name: index for index, name in enumerate(METHODS)}
    return [
        {"methods": tuple(sorted(methods, key=lambda item: order.get(item, 99))), "path": path}
        for path, methods in sorted(by_path.items())
    ]


def _manifest_text(routes: list[dict[str, Any]]) -> str:
    lines = [
        '"""Generated by tools/check_api_docs.py --write. Do not edit by hand."""',
        "",
        "ROUTES = (",
    ]
    for item in routes:
        methods = ", ".join(repr(method) for method in item["methods"])
        lines.append(f"    {{'methods': ({methods},), 'path': {item['path']!r}}},")
    lines.append(")")
    lines.append("")
    return "\n".join(lines)


def _table(routes: list[dict[str, Any]]) -> str:
    lines = [
        START,
        "| 方法 | 路径 |",
        "| --- | --- |",
    ]
    for item in routes:
        lines.append(f"| {'/'.join(item['methods'])} | `{item['path']}` |")
    lines.append(END)
    return "\n".join(lines)


def _manifest_routes() -> list[dict[str, Any]]:
    tree = ast.parse(MANIFEST.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "ROUTES" for target in node.targets):
            return list(ast.literal_eval(node.value))
    raise SystemExit("manifest.py is missing ROUTES")


def _write_docs(routes: list[dict[str, Any]]) -> None:
    text = DOCS.read_text(encoding="utf-8")
    if START in text and END in text:
        text = re.sub(
            re.escape(START) + r".*?" + re.escape(END),
            _table(routes),
            text,
            flags=re.S,
        )
    else:
        table = _table(routes)
        section = "## 索引\n\n> 此表由 `python tools/check_api_docs.py --write` 生成；CI 会检查与路由声明一致。\n\n" + table + "\n\n"
        pattern = re.compile(r"## 索引\n.*?(?=^## )", re.S | re.M)
        if not pattern.search(text):
            raise SystemExit("docs/API.md 缺少「## 索引」章节")
        text = pattern.sub(section, text, count=1)
    DOCS.write_text(text, encoding="utf-8")


def _docs_table_routes() -> set[tuple[str, str]]:
    text = DOCS.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise SystemExit("docs/API.md 缺少 ROUTES 标记")
    block = text.split(START, 1)[1].split(END, 1)[0]
    found: set[tuple[str, str]] = set()
    for line in block.splitlines():
        match = re.match(r"\|\s*([A-Z|/]+)\s*\|\s*`([^`]+)`\s*\|", line)
        if not match:
            continue
        for method in match.group(1).split("/"):
            found.add((method, match.group(2)))
    return found


def main() -> int:
    routes = grouped_routes()
    write = "--write" in __import__("sys").argv
    if write:
        MANIFEST.write_text(_manifest_text(routes), encoding="utf-8")
        _write_docs(routes)
        print(f"wrote {len(routes)} paths / {sum(len(item['methods']) for item in routes)} method-route pairs")
        return 0
    problems: list[str] = []
    current_pairs = {(method, item["path"]) for item in routes for method in item["methods"]}
    try:
        manifest = _manifest_routes()
    except SystemExit as exc:
        print(f"FAIL: {exc}")
        return 1
    manifest_pairs = {(method, item["path"]) for item in manifest for method in item["methods"]}
    for method, path in sorted(current_pairs - manifest_pairs):
        problems.append(f"路由新增但 manifest 未更新：{method} {path}")
    for method, path in sorted(manifest_pairs - current_pairs):
        problems.append(f"manifest 有过期路由：{method} {path}")
    docs_pairs = _docs_table_routes()
    for method, path in sorted(current_pairs - docs_pairs):
        problems.append(f"docs/API.md 缺路由：{method} {path}")
    for method, path in sorted(docs_pairs - current_pairs):
        problems.append(f"docs/API.md 多出路由：{method} {path}")
    if problems:
        print("\n".join(problems[:80]))
        print(f"\n共 {len(problems)} 处漂移；运行 python tools/check_api_docs.py --write 修复。")
        return 1
    print(f"OK: {len(routes)} paths / {len(current_pairs)} method-route pairs match manifest and docs/API.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
