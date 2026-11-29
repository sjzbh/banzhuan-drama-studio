"""Chapter source folder: data-relative, independent of install location."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402


class ChapterSourceDirTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-source-")
        self.vault = Path(self.tmp.name) / "vault"
        self.config = Config(self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_is_vault_chapters(self):
        self.assertEqual(
            self.config.chapter_source_dir().resolve(),
            self.config.chapters_dir.resolve(),
        )

    def test_absolute_source_dir_persists_in_vault_settings(self):
        source = Path(self.tmp.name) / "小说原文"
        source.mkdir()
        self.config.save_settings({"chapter_source_dir": str(source)})
        self.assertEqual(self.config.chapter_source_dir().resolve(), source.resolve())
        # A fresh Config on the same vault (a reinstall / different app folder)
        # must see the same repository path.
        reopened = Config(self.vault)
        self.assertEqual(reopened.chapter_source_dir().resolve(), source.resolve())

    def test_relative_source_dir_is_relative_to_vault(self):
        (self.vault / "sources").mkdir(parents=True, exist_ok=True)
        self.config.save_settings({"chapter_source_dir": "sources"})
        self.assertEqual(
            self.config.chapter_source_dir().resolve(),
            (self.vault / "sources").resolve(),
        )

    def test_empty_source_dir_restores_default(self):
        self.config.save_settings({"chapter_source_dir": "sources"})
        self.config.save_settings({"chapter_source_dir": ""})
        self.assertEqual(
            self.config.chapter_source_dir().resolve(),
            self.config.chapters_dir.resolve(),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

