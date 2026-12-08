"""DeepSeek 流式文本调用回归测试（全程不发网络请求）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import providers  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.providers import DeepSeekClient, ProviderError  # noqa: E402


class _FakeResponse:
    """够 sse 消费用的最小响应对象：可迭代出字节行 + 带 headers + 上下文管理。"""

    def __init__(self, lines, content_type="text/event-stream; charset=utf-8"):
        self._lines = [line if isinstance(line, bytes) else line.encode("utf-8") for line in lines]
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._lines)

    def read(self):
        return b"".join(self._lines)


def _frame(content=None, reasoning=None, finish=None, usage=None):
    payload = {}
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if delta or finish:
        payload["choices"] = [{"delta": delta, "finish_reason": finish}]
    else:
        payload["choices"] = []
    if usage is not None:
        payload["usage"] = usage
    return "data: " + json.dumps(payload, ensure_ascii=False)


class DeepSeekStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-stream-")
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"})
        env.start()
        self.addCleanup(env.stop)
        self.client = DeepSeekClient(Config(self.tmp.name))
        self.requests = []

    def _patch_urlopen(self, lines, content_type="text/event-stream; charset=utf-8"):
        def fake_urlopen(request, timeout, settings=None):
            self.requests.append((request, timeout))
            return _FakeResponse(lines, content_type)

        patcher = mock.patch.object(providers, "_urlopen", fake_urlopen)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------
    def test_stream_assembles_deltas_and_sends_stream_flags(self):
        self._patch_urlopen(
            [
                _frame(reasoning="先想一下"),
                _frame(content='{"purpose":'),
                _frame(content=' "action", "coverage": []}'),
                _frame(finish="stop"),
                "data: [DONE]",
            ]
        )
        out = self.client.chat_json([{"role": "user", "content": "x"}], model="deepseek-flash")
        self.assertEqual(out, {"purpose": "action", "coverage": []})

        request, timeout = self.requests[0]
        body = json.loads(request.data.decode("utf-8"))
        self.assertTrue(body["stream"])
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertIn("text/event-stream", request.get_header("Accept") or "")
        # 默认 request_timeout=300，被压到空闲上限 180
        self.assertEqual(timeout, 180)

    def test_reasoning_content_is_not_mixed_into_json(self):
        self._patch_urlopen(
            [
                _frame(reasoning='假 JSON：{"broken": tru'),
                _frame(content='{"ok": true}'),
                _frame(finish="stop"),
            ]
        )
        self.assertEqual(self.client.chat_json([{"role": "user", "content": "x"}], model="m"), {"ok": True})

    def test_finish_reason_length_raises_truncation(self):
        self._patch_urlopen(
            [
                _frame(content='{"purpose": "action", "co'),
                _frame(finish="length"),
            ]
        )
        with self.assertRaises(ProviderError) as ctx:
            self.client.chat_json([{"role": "user", "content": "x"}], model="m")
        self.assertIn("被截断", str(ctx.exception))

    def test_usage_frame_without_choices_is_ignored(self):
        self._patch_urlopen(
            [
                _frame(content='{"ok": true}'),
                _frame(finish="stop"),
                _frame(usage={"completion_tokens": 12, "reasoning_tokens": 3}),
                "data: [DONE]",
            ]
        )
        self.assertEqual(self.client.chat_json([{"role": "user", "content": "x"}], model="m"), {"ok": True})

    def test_non_sse_response_falls_back_to_whole_body(self):
        body = json.dumps(
            {
                "choices": [
                    {"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}
                ]
            }
        )
        self._patch_urlopen([body], content_type="application/json")
        self.assertEqual(self.client.chat_json([{"role": "user", "content": "x"}], model="m"), {"ok": True})

    def test_broken_json_is_retried_once(self):
        self._patch_urlopen(
            [
                _frame(content="这不是 JSON"),
                _frame(finish="stop"),
            ]
        )
        with self.assertRaises(ProviderError) as ctx:
            self.client.chat_json([{"role": "user", "content": "x"}], model="m")
        self.assertIn("没有返回有效 JSON", str(ctx.exception))
        self.assertEqual(len(self.requests), 2)  # 首次 + 自动重试一次

    def test_empty_content_raises(self):
        self._patch_urlopen([_frame(finish="stop")])
        with self.assertRaises(ProviderError) as ctx:
            self.client.chat_json([{"role": "user", "content": "x"}], model="m")
        self.assertIn("空内容", str(ctx.exception))
        self.assertEqual(len(self.requests), 2)  # 空内容也在重试名单里


if __name__ == "__main__":
    unittest.main()
