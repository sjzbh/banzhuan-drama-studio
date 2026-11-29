"""Atomic writes must fail fast, never spin on temp-name retries."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.utils import atomic_write_json, atomic_write_text  # noqa: E402


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-atomic-")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_and_replaces_without_temp_leftovers(self):
        target = self.root / "chapters" / "ep0001.md"
        atomic_write_text(target, "第一版")
        atomic_write_text(target, "第二版")
        self.assertEqual(target.read_text(encoding="utf-8"), "第二版")
        leftovers = [path.name for path in target.parent.iterdir() if path.suffix == ".tmp"]
        self.assertEqual(leftovers, [])

    def test_json_round_trip(self):
        target = self.root / "episode.json"
        atomic_write_json(target, {"id": "ep0001", "title": "测试"})
        self.assertIn('"ep0001"', target.read_text(encoding="utf-8"))

    def test_error_is_short_and_actionable(self):
        # A directory as the target is not a writable file.  This used to be a
        # place where a sandboxed permission error could make mkstemp loop.
        target = self.root / "not-a-file"
        target.mkdir()
        with self.assertRaises(OSError) as caught:
            atomic_write_text(target, "x")
        self.assertIn("无法写入", str(caught.exception))
        self.assertLess(len(str(caught.exception)), 500)

    def test_direct_fallback_still_writes_target(self):
        target = self.root / "fallback.md"
        atomic_write_text(target, "直接写入")
        self.assertEqual(target.read_text(encoding="utf-8"), "直接写入")


if __name__ == "__main__":
    unittest.main(verbosity=2)
