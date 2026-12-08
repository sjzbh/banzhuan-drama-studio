"""参考图种子：原文没写长相时，从现有立绘里挑同年龄带同性别的当 img2img 输入。

报童这种角色只有「男童」一个线索；以前会退回纯文字提示词，脸全靠模型编。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService, age_band_of, gender_of  # noqa: E402
from darkroom.store import Character, ImageAsset, Library  # noqa: E402


def make_character(**overrides) -> Character:
    base = dict(seq=1, id="c0001", name="报童", people=["男童"])
    base.update(overrides)
    return Character(**base)


def make_image(image_id: str, people: str, style: str, seq: int) -> ImageAsset:
    return ImageAsset(
        id=image_id,
        seq=seq,
        file=f"{seq:04d}-{image_id}.jpg",
        thumb=f"{seq:04d}-{image_id}.jpg",
        title=f"{people} 定妆",
        categories={"人群": [people]},
        tags=[people],
        source="seedream",
        style_key=style,
    )


class SeedReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-seed-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.config.images_dir.mkdir(parents=True, exist_ok=True)
        self.service = EpisodeService(self.config, Library(self.config))
        self.service.library.characters = {}
        self.service.library.images = {}

    def _add(self, image: ImageAsset) -> None:
        (self.config.images_dir / image.file).write_bytes(b"x")
        self.service.library.images[image.id] = image

    def test_band_and_gender_parsing(self):
        self.assertEqual(age_band_of("男童"), "child")
        self.assertEqual(age_band_of("中年男性"), "middle")
        self.assertEqual(age_band_of("少女"), "teen")
        self.assertEqual(gender_of("男童"), "male")
        self.assertEqual(gender_of("中年女性"), "female")
        self.assertEqual(gender_of("报童"), "")

    def test_picks_same_band_and_gender_best_style(self):
        self._add(make_image("i1", "少女", "gag3d", 1))
        self._add(make_image("i2", "男童", "semi", 2))
        self._add(make_image("i3", "男童", "gag3d", 3))
        seed = self.service._seed_reference_image(make_character(), "gag3d")
        self.assertEqual(seed, "i3", "同人群 + 同风格应该排第一")

    def test_never_seeds_wrong_gender(self):
        self._add(make_image("i1", "少女", "gag3d", 1))
        self._add(make_image("i2", "女童", "gag3d", 2))
        seed = self.service._seed_reference_image(make_character(), "gag3d")
        self.assertEqual(seed, "", "没有男童素材时宁可不给种子，也不能拿女生的脸")

    def test_middle_aged_merchant_gets_middle_aged_seed(self):
        self._add(make_image("i1", "男童", "gag3d", 1))
        self._add(make_image("i2", "男性中年", "gag3d", 2))
        character = make_character(name="面包贩", people=["中年男性"])
        self.assertEqual(self.service._seed_reference_image(character, "gag3d"), "i2")

    def test_seed_only_used_when_card_has_no_look(self):
        # 已有外形描写的卡不该被别人的脸带偏：_seed 只在 prepare 里 reference 为空时调用，
        # 这里直接验证「无线索就不给种子」的边界。
        character = make_character(people=[], tags=[])
        self._add(make_image("i1", "男童", "gag3d", 1))
        self.assertEqual(self.service._seed_reference_image(character, "gag3d"), "")


if __name__ == "__main__":
    unittest.main()

class CoverReferenceTests(unittest.TestCase):
    """卡片封面（base_image_id）优先于 image_ids 顺序。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-cover-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.config.images_dir.mkdir(parents=True, exist_ok=True)
        self.service = EpisodeService(self.config, Library(self.config))
        self.service.library.characters = {}
        self.service.library.images = {}

    def _add_image(self, image_id: str, style: str, seq: int) -> None:
        image = ImageAsset(
            id=image_id,
            seq=seq,
            file=f"{seq:04d}-{image_id}.jpg",
            thumb=f"{seq:04d}-{image_id}.jpg",
            title=image_id,
            categories={},
            tags=[],
            source="seedream",
            style_key=style,
        )
        (self.config.images_dir / image.file).write_bytes(b"x")
        self.service.library.images[image_id] = image

    def test_cover_wins_over_image_order(self):
        self._add_image("i-old", "gag3d", 1)
        self._add_image("i-new", "gag3d", 2)
        character = Character(
            seq=1,
            id="c0001",
            name="面包商贩",
            people=["男性中年"],
            image_ids=["i-old", "i-new"],
            base_image_id="i-new",
        )
        picked = self.service._reference_image(character, "gag3d")
        self.assertIsNotNone(picked)
        self.assertEqual(picked[0], "i-new", "人工设为封面的那张必须优先")

    def test_falls_back_when_cover_is_other_style(self):
        self._add_image("i-old", "gag3d", 1)
        self._add_image("i-semi", "semi", 2)
        character = Character(
            seq=1,
            id="c0002",
            name="面包商贩",
            people=["男性中年"],
            image_ids=["i-old", "i-semi"],
            base_image_id="i-semi",
        )
        picked = self.service._reference_image(character, "gag3d")
        self.assertEqual(picked[0], "i-old", "封面画风不匹配时要退回同画风那张")
