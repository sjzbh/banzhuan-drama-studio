"""角色定妆提示词的年龄/性别护栏。

回归背景：报童卡片只有「人群：男童」、外形全空，护栏词表里没有「男童」，
于是发给图模型的提示词里一个身份词都没有，被画成了中年女性。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Character, Library  # noqa: E402


def make_character(**overrides) -> Character:
    base = dict(seq=1, id="c0001", name="报童")
    base.update(overrides)
    return Character(**base)


class CharacterGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-guard-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def test_boy_child_gets_male_and_child_guard(self):
        character = make_character(people=["男童"])
        self.assertIn("儿童", self.service._age_guard(character))
        self.assertIn("男性", self.service._gender_guard(character))

    def test_girl_child_gets_female_and_child_guard(self):
        character = make_character(name="小女孩", people=["女童"])
        self.assertIn("儿童", self.service._age_guard(character))
        self.assertIn("女性", self.service._gender_guard(character))

    def test_teen_girl_still_reads_as_teen(self):
        character = make_character(name="莉娜", people=["少女"])
        self.assertIn("青少年", self.service._age_guard(character))
        self.assertIn("女性", self.service._gender_guard(character))

    def test_identity_free_card_still_names_the_role(self):
        character = make_character(
            people=["男童"],
            one_liner="街头跑动的卖报声。",
        )
        prompt = self.service._character_image_prompt(character, "gag3d")
        self.assertIn("报童", prompt, "外形全空时至少要把名字发出去")
        self.assertIn("男童", prompt)
        self.assertIn("儿童", prompt)
        self.assertIn("男性", prompt)


if __name__ == "__main__":
    unittest.main()
