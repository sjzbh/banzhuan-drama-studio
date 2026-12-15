"""MCP stdio protocol smoke tests (no external agents, no real APIs)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.mcp_server import MCPHandler, MCPVault, serve  # noqa: E402


def call(handler: MCPHandler, method: str, params: dict | None = None, request_id: int = 1):
    return handler.handle(
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
    )


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-mcp-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.vault = MCPVault(self.config)
        self.handler = MCPHandler(self.vault)
        self.vault.library.create_prompt(
            {"title": "雨夜站台", "prompt": "雨夜，末班车进站，冷色霓虹。", "tags": ["雨夜"]}
        )

    def test_initialize_and_lists(self):
        init = call(
            self.handler,
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        )
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(init["result"]["serverInfo"]["name"], "banzhuan-drama-studio")
        self.assertIn("tools", init["result"]["capabilities"])
        tools = call(self.handler, "tools/list")["result"]["tools"]
        names = {item["name"] for item in tools}
        for expected in {
            "list_prompts",
            "get_prompt",
            "list_characters",
            "list_episodes",
            "get_episode",
            "analyze_chapter",
            "update_episode",
            "run_quality_gate",
            "list_jobs",
        }:
            self.assertIn(expected, names)
        resources = call(self.handler, "resources/list")["result"]["resources"]
        self.assertTrue(any(item["uri"] == "banzhuan://episodes" for item in resources))
        self.assertEqual(call(self.handler, "prompts/list")["result"]["prompts"], [])

    def test_tool_list_prompts_and_resource_read(self):
        response = call(
            self.handler,
            "tools/call",
            {"name": "list_prompts", "arguments": {"query": "雨夜", "limit": 5}},
        )
        result = response["result"]
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertGreaterEqual(payload["total"], 1)
        prompt_id = payload["items"][0]["id"]

        detail = call(
            self.handler,
            "tools/call",
            {"name": "get_prompt", "arguments": {"id": prompt_id}},
        )
        self.assertFalse(detail["result"]["isError"])
        detail_payload = json.loads(detail["result"]["content"][0]["text"])
        self.assertIn("雨夜", detail_payload["prompt"]["prompt"])

        resource = call(self.handler, "resources/read", {"uri": f"banzhuan://prompts/{prompt_id}"})
        self.assertIn("contents", resource["result"])
        self.assertIn("雨夜", resource["result"]["contents"][0]["text"])

    def test_unknown_tool_is_tool_error_and_unknown_method_is_rpc_error(self):
        tool = call(
            self.handler,
            "tools/call",
            {"name": "does_not_exist", "arguments": {}},
        )
        self.assertTrue(tool["result"]["isError"])
        rpc = call(self.handler, "does/not/exist")
        self.assertEqual(rpc["error"]["code"], -32601)

    def test_stdio_framing(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        stdin = io.StringIO("\n".join(json.dumps(item) for item in requests) + "\n")
        stdout = io.StringIO()
        self.assertEqual(serve(self.vault, stdin=stdin, stdout=stdout), 0)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["id"], 1)
        self.assertEqual(lines[1]["id"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
