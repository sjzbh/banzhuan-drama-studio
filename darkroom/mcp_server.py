"""Lightweight MCP (Model Context Protocol) stdio server.

Exposes the same Markdown + JSON vault to Claude Code / Codex / Cursor without
starting the HTTP UI::

    python -m darkroom.mcp_server --vault .\\vault

The implementation is deliberately dependency-free.  It speaks newline-delimited
JSON-RPC 2.0 over stdin/stdout and logs only to stderr, which is what the MCP
stdio transport expects.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from . import APP_NAME, __version__
from .config import Config
from .jobs import JobStore
from .pipeline import EpisodeService
from .quality import QualityGateService
from .registry import Registry
from .search import SearchService
from .store import Library
from .style_bible import StyleBibleService

LOGGER = logging.getLogger("darkroom.mcp")
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _schema(properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


class MCPVault:
    """Service facade shared by tools/resources."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.library = Library(config)
        self.search = SearchService(self.library)
        self.episodes = EpisodeService(config, self.library)
        self.registry = Registry(config)
        self.quality = QualityGateService(
            config, self.library, self.episodes, self.registry, StyleBibleService(config)
        )
        self.jobs = JobStore(config)

    def stats(self) -> dict[str, Any]:
        return {
            "app": APP_NAME,
            "version": __version__,
            "vault": str(self.config.vault_dir),
            "library": self.library.stats(),
            "episodes": len(self.episodes.list_episodes()),
            "jobs": self.jobs.summary(),
        }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_prompts",
        "description": "在素材库里检索提示词（名称/正文/标签/分类），返回匹配条目。",
        "inputSchema": _schema(
            {
                "query": {"type": "string", "description": "检索词，留空浏览"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            }
        ),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_prompt",
        "description": "按编号读取一条提示词（含图片和相邻推荐）。",
        "inputSchema": _schema({"id": {"type": "string"}}, ["id"]),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_characters",
        "description": "列出/检索人物卡（身份码、外观、参考图 ID）。",
        "inputSchema": _schema(
            {
                "query": {"type": "string", "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            }
        ),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_character",
        "description": "按编号读取一张人物卡的详情。",
        "inputSchema": _schema({"id": {"type": "string"}}, ["id"]),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_episodes",
        "description": "列出漫剧项目（章节/节拍/镜头数量与状态）。",
        "inputSchema": _schema(),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_episode",
        "description": "读取一个漫剧项目的完整分镜、资产与配音状态。",
        "inputSchema": _schema({"id": {"type": "string"}}, ["id"]),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "analyze_chapter",
        "description": "调用文本模型把一章小说拆成节拍并创建漫剧项目（会写入 vault，可能产生模型费用）。",
        "inputSchema": _schema(
            {
                "title": {"type": "string"},
                "chapter": {"type": "string", "description": "章节正文，80–30000 字符"},
                "novelTitle": {"type": "string", "default": ""},
                "targetSeconds": {"type": "integer", "minimum": 10, "maximum": 1800, "default": 120},
                "ratio": {"type": "string", "enum": ["16:9", "9:16"], "default": "16:9"},
                "styleKey": {"type": "string", "default": ""},
            },
            ["title", "chapter"],
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "update_episode",
        "description": "只更新传入字段（标题、画风、音频、场景等），不覆盖其它内容。",
        "inputSchema": _schema(
            {
                "id": {"type": "string"},
                "patch": {"type": "object", "description": "按 EpisodeService.update 接受的字段"},
            },
            ["id", "patch"],
        ),
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "run_quality_gate",
        "description": "对漫剧项目跑质量门禁（含镜头契约/连续性），返回问题清单与是否可交付。",
        "inputSchema": _schema(
            {
                "id": {"type": "string"},
                "mode": {"type": "string", "enum": ["preflight", "delivery"], "default": "preflight"},
            },
            ["id"],
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "list_jobs",
        "description": "查询持久化任务队列（视频/分镜收片）的状态。",
        "inputSchema": _schema(
            {
                "status": {"type": "string", "enum": ["queued", "running", "succeeded", "failed", "cancelled"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
            }
        ),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_vault_summary",
        "description": "返回数据目录、素材/人物/漫剧数量与持久任务摘要。",
        "inputSchema": _schema(),
        "annotations": {"readOnlyHint": True},
    },
]


RESOURCE_TEMPLATES = [
    {
        "uriTemplate": "banzhuan://episodes/{id}",
        "name": "漫剧项目",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "banzhuan://prompts/{id}",
        "name": "提示词",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "banzhuan://characters/{id}",
        "name": "人物卡",
        "mimeType": "application/json",
    },
]


RESOURCES = [
    {"uri": "banzhuan://vault/summary", "name": "数据目录摘要", "mimeType": "application/json"},
    {"uri": "banzhuan://episodes", "name": "漫剧项目列表", "mimeType": "application/json"},
    {"uri": "banzhuan://jobs", "name": "持久任务队列", "mimeType": "application/json"},
]


class MCPHandler:
    def __init__(self, vault: MCPVault) -> None:
        self.vault = vault

    # ------------------------------------------------------------------
    # protocol
    # ------------------------------------------------------------------
    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if "method" not in message:
            return self._error(message.get("id"), -32600, "Invalid Request")
        method = str(message["method"])
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        try:
            if method == "initialize":
                requested = str(params.get("protocolVersion") or "")
                version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                return self._ok(
                    request_id,
                    {
                        "protocolVersion": version,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {"name": "banzhuan-drama-studio", "version": __version__},
                        "instructions": (
                            "板砖漫剧工坊的本地文件型数据网关。优先用 list_* 读取，"
                            "再用 get_* 取详情；analyze_chapter/update_episode 会写入 vault。"
                        ),
                    },
                )
            if method in {"notifications/initialized", "notifications/cancelled"}:
                return None
            if method == "ping":
                return self._ok(request_id, {})
            if method == "tools/list":
                return self._ok(request_id, {"tools": TOOLS})
            if method == "tools/call":
                return self._call_tool(request_id, params)
            if method == "resources/list":
                return self._ok(request_id, {"resources": RESOURCES})
            if method == "resources/templates/list":
                return self._ok(request_id, {"resourceTemplates": RESOURCE_TEMPLATES})
            if method == "resources/read":
                return self._read_resource(request_id, str(params.get("uri") or ""))
            if method == "prompts/list":
                return self._ok(request_id, {"prompts": []})
            return self._error(request_id, -32601, f"Method not found: {method}")
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("MCP request failed: %s", method)
            return self._error(request_id, -32603, f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _ok(request_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    # ------------------------------------------------------------------
    # tools
    # ------------------------------------------------------------------
    def _call_tool(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            result = self._tool(name, arguments)
            text = json.dumps(result, ensure_ascii=False, indent=2)
            return self._ok(
                request_id,
                {"content": [{"type": "text", "text": text}], "isError": False},
            )
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("MCP tool failed: %s", name)
            return self._ok(
                request_id,
                {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                },
            )

    def _tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "list_prompts":
            limit = max(1, min(100, int(args.get("limit") or 20)))
            offset = max(0, int(args.get("offset") or 0))
            return self.vault.search.search_prompts(
                query=str(args.get("query") or ""),
                limit=limit,
                offset=offset,
            )
        if name == "get_prompt":
            prompt_id = str(args.get("id") or "")
            prompt = self.vault.library.get_prompt(prompt_id)
            if not prompt:
                raise KeyError(f"提示词不存在：{prompt_id}")
            return {
                "prompt": self.vault.library.prompt_detail(prompt),
                "related": self.vault.search.related_prompts(prompt_id, limit=5),
            }
        if name == "list_characters":
            return self.vault.library.search_characters(
                query=str(args.get("query") or ""),
                limit=max(1, min(200, int(args.get("limit") or 50))),
            )
        if name == "get_character":
            character_id = str(args.get("id") or "")
            character = self.vault.library.get_character(character_id)
            if not character:
                raise KeyError(f"人物卡不存在：{character_id}")
            return {"character": self.vault.library.character_detail(character)}
        if name == "list_episodes":
            return {"episodes": self.vault.episodes.list_episodes()}
        if name == "get_episode":
            episode_id = str(args.get("id") or "")
            return {"episode": self.vault.episodes.get(episode_id)}
        if name == "analyze_chapter":
            chapter = str(args.get("chapter") or "")
            return self.vault.episodes.analyze(
                title=str(args.get("title") or "未命名章节"),
                chapter=chapter,
                novel_title=str(args.get("novelTitle") or ""),
                target_seconds=int(args.get("targetSeconds") or 120),
                ratio=str(args.get("ratio") or "16:9"),
                style_key=str(args.get("styleKey") or ""),
            )
        if name == "update_episode":
            patch = args.get("patch")
            if not isinstance(patch, dict):
                raise ValueError("patch 必须是对象")
            return {"episode": self.vault.episodes.update(str(args.get("id") or ""), patch)}
        if name == "run_quality_gate":
            mode = str(args.get("mode") or "preflight")
            return {"report": self.vault.quality.audit(str(args.get("id") or ""), mode)}
        if name == "list_jobs":
            return {
                "jobs": self.vault.jobs.list(
                    status=str(args.get("status") or ""),
                    limit=max(1, min(200, int(args.get("limit") or 20))),
                ),
                "summary": self.vault.jobs.summary(),
            }
        if name == "get_vault_summary":
            return self.vault.stats()
        raise KeyError(f"未知工具：{name}")

    # ------------------------------------------------------------------
    # resources
    # ------------------------------------------------------------------
    def _read_resource(self, request_id: Any, uri: str) -> dict[str, Any]:
        try:
            if uri == "banzhuan://vault/summary":
                payload = self.vault.stats()
            elif uri == "banzhuan://episodes":
                payload = {"episodes": self.vault.episodes.list_episodes()}
            elif uri == "banzhuan://jobs":
                payload = {"summary": self.vault.jobs.summary(), "jobs": self.vault.jobs.list(limit=50)}
            elif uri.startswith("banzhuan://episodes/"):
                payload = {"episode": self.vault.episodes.get(uri.rsplit("/", 1)[-1])}
            elif uri.startswith("banzhuan://prompts/"):
                prompt_id = uri.rsplit("/", 1)[-1]
                prompt = self.vault.library.get_prompt(prompt_id)
                if not prompt:
                    raise KeyError(f"提示词不存在：{prompt_id}")
                payload = {"prompt": self.vault.library.prompt_detail(prompt)}
            elif uri.startswith("banzhuan://characters/"):
                character = self.vault.library.get_character(uri.rsplit("/", 1)[-1])
                if not character:
                    raise KeyError("人物卡不存在")
                payload = {"character": self.vault.library.character_detail(character)}
            else:
                return self._error(request_id, -32002, f"Resource not found: {uri}")
            return self._ok(
                request_id,
                {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2),
                        }
                    ]
                },
            )
        except (KeyError, ValueError) as exc:
            return self._error(request_id, -32002, str(exc))


def _write_response(stdout: Any, response: dict[str, Any] | None) -> None:
    if response is None:
        return
    stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
    stdout.flush()


def serve(vault: MCPVault, *, stdin: Any = None, stdout: Any = None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    handler = MCPHandler(vault)
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_response(stdout, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
            continue
        if isinstance(message, list):
            responses = [
                handler.handle(item)
                for item in message
                if isinstance(item, dict)
            ]
            responses = [item for item in responses if item is not None]
            if responses:
                stdout.write(json.dumps(responses, ensure_ascii=False, separators=(",", ":")) + "\n")
                stdout.flush()
            continue
        if not isinstance(message, dict):
            _write_response(stdout, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})
            continue
        _write_response(stdout, handler.handle(message))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description=f"{APP_NAME} MCP stdio server")
    parser.add_argument(
        "--vault",
        default=os.environ.get("BANZHUAN_VAULT") or os.environ.get("PROMPT_DARKROOM_VAULT") or "",
        help="vault 目录；留空用应用默认数据目录",
    )
    args = parser.parse_args(argv)
    config = Config(args.vault or None)
    vault = MCPVault(config)
    return serve(vault)


if __name__ == "__main__":
    raise SystemExit(main())
