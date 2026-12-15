"""Short-video pipeline tests (no network, no paid generation)."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from PIL import Image

from darkroom.config import Config
from darkroom.shorts import ShortVideoService
from darkroom.store import Library


def make_video(duration: float = 1.0) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg not found")
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=0x303e3f:s=320x240:r=24:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest",
            "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
        ],
        capture_output=True,
        timeout=60,
    )
    if result.returncode != 0 or not result.stdout:
        raise unittest.SkipTest(f"ffmpeg failed: {result.stderr[:300]}")
    return result.stdout


class FakeImageService:
    def __init__(self, library: Library) -> None:
        self.library = library
        self.calls: list[dict] = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        buffer = io.BytesIO()
        Image.new("RGB", (360, 640), (48, 62, 63)).save(buffer, "PNG")
        asset = self.library.add_image_bytes(
            buffer.getvalue(),
            title=kwargs.get("title_override") or "测试首帧",
            tags=kwargs.get("extra_tags") or [],
            source="test",
            provider_meta={"test": True},
        )
        return {"images": [asset], "count": 1}


class FakeVideoService:
    def __init__(self, library: Library, video_bytes: bytes) -> None:
        self.library = library
        self.video_bytes = video_bytes
        self.created: list[dict] = []

    def create(self, **kwargs):
        self.created.append(kwargs)
        return {"id": "vt_test_1", "status": "queued"}

    def get_or_refresh(self, task_id: str):
        asset = self.library.add_video_bytes(
            self.video_bytes,
            title="测试片段",
            image_id=None,
            mode="first_frame",
            source="test",
            model="test-video",
            duration=5,
            resolution="720p",
            ratio="adaptive",
            has_audio=True,
            task_id=task_id,
        )
        return {"id": task_id, "status": "succeeded", "video": asset, "error": ""}


class FakeTextClient:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    def chat_json(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        return self.payload


class ShortVideoTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.video_bytes = make_video(1.0)

    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="shorts-test-"))
        self.config = Config(self.temp / "vault")
        self.library = Library(self.config)
        self.images = FakeImageService(self.library)
        self.videos = FakeVideoService(self.library, self.video_bytes)
        self.service = ShortVideoService(
            self.config, self.library, image_service=self.images, video_service=self.videos
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.temp, ignore_errors=True)

    def _project(self, shots: int = 2, **overrides) -> dict:
        project = self.service.create(
            {
                "topic": "一个社恐第一次在便利店开口说话",
                "kind": "story",
                "ratio": "9:16",
                "targetDuration": 20,
                "styleKey": "semi",
                "platforms": ["bilibili", "douyin"],
                **overrides,
            }
        )
        payload = [
            {
                "id": f"s{index:02d}",
                "duration": 5,
                "narration": f"旁白 {index}",
                "onScreenText": f"大字{index}",
                "imagePrompt": f"便利店里的第 {index} 个画面",
                "videoPrompt": "镜头缓慢推近",
            }
            for index in range(1, shots + 1)
        ]
        return self.service.update(project["id"], {"shots": payload})

    # ------------------------------------------------------------------
    def test_create_update_status_and_texts(self) -> None:
        project = self._project(2)
        self.assertEqual(project["status"], "scripted")
        self.assertEqual(project["stats"]["plannedSeconds"], 10)
        self.assertEqual(len(project["shots"]), 2)
        texts = self.service.publish_texts(project)
        self.assertTrue(texts["title"])
        self.assertTrue(texts["douyinText"])

    def test_script_normalization(self) -> None:
        project = self.service.create(
            {"topic": "便利店社恐", "kind": "story", "ratio": "9:16", "targetDuration": 30}
        )
        fake = FakeTextClient(
            {
                "title": "社恐的第一次开口",
                "hook": "他练习了 37 次「你好」。",
                "caption": "今晚他终于说出口。",
                "hashtags": ["#社恐", "AI短片", "社恐"],
                "shots": [
                    {
                        "narration": "他在门口站了十分钟。",
                        "onScreenText": "第 37 次练习",
                        "imagePrompt": "便利店门口的少年，攥着零钱",
                        "videoPrompt": "镜头从背后缓慢推近",
                        "duration": 6,
                    },
                    {
                        "narration": "店员说：没关系，慢慢来。",
                        "onScreenText": "原来不难",
                        "imagePrompt": "收银台后的店员抬头微笑",
                        "videoPrompt": "两人对视，镜头轻轻停住",
                        "duration": 5,
                    },
                ],
            }
        )
        self.service._text_client = lambda settings, model="": (fake, "fake-text", "test")  # type: ignore[method-assign]
        result = self.service.generate_script(project["id"])
        self.assertEqual(result["shots"][0]["duration"], 6)
        self.assertEqual(result["hashtags"], ["社恐", "AI短片"])
        self.assertEqual(result["status"], "scripted")
        self.assertEqual(len(result["shots"]), 2)
        self.assertEqual(result["title"], "社恐的第一次开口")

    def test_generate_compose_and_package(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        for shot in project["shots"]:
            project = self.service.generate_shot_image(project_id, shot["id"])
            project = self.service.start_shot_video(project_id, shot["id"])
            project = self.service.poll(project_id)
        self.assertEqual(project["stats"]["videos"], 2)
        self.assertTrue(all(shot["status"] == "succeeded" for shot in project["shots"]))
        self.assertGreaterEqual(len(self.images.calls), 2)
        self.assertEqual(len(self.videos.created), 2)

        project = self.service.compose(project_id, subtitles=True)
        media = self.config.shorts_dir / project_id
        self.assertTrue((media / "final.mp4").is_file())
        self.assertGreater((media / "final.mp4").stat().st_size, 1000)
        self.assertTrue((media / "cover.jpg").is_file())
        self.assertTrue((media / "cover_bili.jpg").is_file())
        self.assertTrue(project["finalUrl"].startswith("/shorts-media/"))
        self.assertGreater(project["finalDuration"], 0)

        prepared = self.service.prepare_publish(project_id)
        package = prepared["package"]
        self.assertTrue(Path(package["video"]).is_file())
        self.assertTrue(Path(package["metadata"]).is_file())
        metadata = json.loads(Path(package["metadata"]).read_text(encoding="utf-8"))
        self.assertEqual(metadata["projectId"], project_id)
        self.assertIn("shots", metadata)
        self.assertTrue(prepared["packageReady"])

    def test_cast_gacha_and_shot_reference(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        project = self.service.add_cast_member(
            project_id,
            {"name": "阿强", "role": "主角", "description": "二十多岁，格子衫，一脸倒霉"},
        )
        cast_id = project["cast"][0]["id"]
        project = self.service.generate_cast_candidates(project_id, cast_id, count=2)
        member = project["cast"][0]
        self.assertEqual(member["name"], "阿强")
        self.assertTrue(member["candidates"])
        self.assertEqual(member["selectedImageId"], member["candidates"][0])
        self.assertTrue(project["cast"][0]["candidateImages"])

        selected = member["selectedImageId"]
        shot = project["shots"][0]
        project = self.service.update(
            project_id,
            {
                "shots": [
                    {
                        "id": shot["id"],
                        "duration": shot["duration"],
                        "narration": shot["narration"],
                        "onScreenText": shot["onScreenText"],
                        "imagePrompt": shot["imagePrompt"],
                        "videoPrompt": shot["videoPrompt"],
                        "castIds": [cast_id],
                    }
                ]
            },
        )
        project = self.service.generate_shot_image(project_id, shot["id"])
        self.assertEqual(self.images.calls[-1]["reference_image_ids"], [selected])

    def test_add_cast_from_character_card(self) -> None:
        project = self._project(2)
        buffer = io.BytesIO()
        Image.new("RGB", (360, 640), (88, 66, 44)).save(buffer, "PNG")
        image = self.library.add_image_bytes(buffer.getvalue(), title="人物卡参考")
        project = self.service.add_cast_member(
            project["id"],
            {
                "name": "莉娜",
                "role": "女主",
                "description": "深棕色长发，白色女仆装",
                "characterId": "c0039",
                "imageIds": [image["id"], image["id"]],
            },
        )
        member = project["cast"][0]
        self.assertEqual(member["characterId"], "c0039")
        self.assertEqual(member["candidates"], [image["id"]])
        self.assertEqual(member["selectedImageId"], image["id"])
        self.assertTrue(member["candidateImages"])

    def test_cast_gacha_uses_asset_reference(self) -> None:
        project = self._project(2)
        buffer = io.BytesIO()
        Image.new("RGB", (360, 640), (44, 88, 66)).save(buffer, "PNG")
        image = self.library.add_image_bytes(buffer.getvalue(), title="资产库参考")
        project = self.service.add_cast_member(
            project["id"],
            {
                "name": "阿强",
                "description": "格子衫，一脸倒霉",
                "referenceImageIds": [image["id"]],
            },
        )
        cast_id = project["cast"][0]["id"]
        self.service.generate_cast_candidates(project["id"], cast_id, count=1)
        self.assertEqual(self.images.calls[-1]["reference_image_ids"], [image["id"]])
        self.assertIn("参考图只锁这个角色", self.images.calls[-1]["prompt"])

    def test_compose_requires_all_shots(self) -> None:
        project = self._project(2)
        with self.assertRaises(ValueError):
            self.service.compose(project["id"])

    # ------------------------------------------------------------------
    # 从漫剧流水线复刻的成熟环节
    # ------------------------------------------------------------------
    def test_script_budget_lifts_long_narration(self) -> None:
        project = self.service.create(
            {"topic": "便利店社恐", "kind": "story", "ratio": "9:16", "targetDuration": 30}
        )
        long_line = "他在门口站了十分钟，手里的零钱被汗浸湿，还是没有推开门，最后转身走了。"
        fake = FakeTextClient(
            {
                "title": "社恐的第一次开口",
                "hook": "他练习了 37 次「你好」。",
                "caption": "今晚他终于说出口。",
                "hashtags": ["社恐", "AI短片", "反转"],
                "shots": [
                    {
                        "narration": long_line,
                        "onScreenText": "第 37 次练习",
                        "imagePrompt": "便利店门口的少年，攥着零钱",
                        "videoPrompt": "镜头从背后缓慢推近",
                        "duration": 4,
                    },
                    {
                        "narration": "店员说：没关系，慢慢来。",
                        "onScreenText": "原来不难",
                        "imagePrompt": "收银台后的店员抬头微笑",
                        "videoPrompt": "两人对视，镜头轻轻停住",
                        "duration": 5,
                    },
                ],
            }
        )
        self.service._text_client = lambda settings, model="": (fake, "fake-text", "test")  # type: ignore[method-assign]
        result = self.service.generate_script(project["id"])
        first = result["shots"][0]
        self.assertGreaterEqual(first["duration"], first["floorSeconds"])
        self.assertGreater(first["duration"], 4)
        self.assertGreater(result["budget"]["speechSeconds"], 0)
        report = self.service.check(project["id"], "script")
        self.assertTrue(report["ok"], report["issues"])
        codes = {item["code"] for item in report["issues"]}
        self.assertNotIn("too_short_for_content", codes)

    def test_image_candidates_score_and_select(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        shot_id = project["shots"][0]["id"]
        project = self.service.generate_shot_image(project_id, shot_id, count=2)
        shot = project["shots"][0]
        self.assertEqual(len(shot["imageCandidates"]), 2)
        selected = [item for item in shot["imageCandidates"] if item["selected"]]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["imageId"], shot["imageId"])
        other = next(item for item in shot["imageCandidates"] if not item["selected"])
        project = self.service.select_shot_image(project_id, shot_id, other["imageId"])
        shot = project["shots"][0]
        self.assertEqual(shot["imageId"], other["imageId"])
        self.assertTrue(any(item["selected"] and item["imageId"] == other["imageId"] for item in shot["imageCandidates"]))
        with self.assertRaises(ValueError):
            self.service.select_shot_image(project_id, shot_id, "i9999")

    def test_video_takes_and_recycle_bin(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        shot_id = project["shots"][0]["id"]
        project = self.service.generate_shot_image(project_id, shot_id)
        project = self.service.start_shot_video(project_id, shot_id)
        project = self.service.poll(project_id)
        first_video = project["shots"][0]["videoId"]
        self.assertTrue(first_video)

        project = self.service.start_shot_video(project_id, shot_id)
        project = self.service.poll(project_id)
        shot = project["shots"][0]
        self.assertEqual(len(shot["takes"]), 1)
        self.assertEqual(shot["takes"][0]["videoId"], first_video)
        self.assertNotEqual(shot["videoId"], first_video)
        second_video = shot["videoId"]
        take_id = shot["takes"][0]["id"]

        project = self.service.set_primary_take(project_id, shot_id, take_id)
        shot = project["shots"][0]
        self.assertEqual(shot["videoId"], first_video)
        self.assertEqual(shot["takes"][0]["videoId"], second_video)

        project = self.service.trash_take(project_id, shot_id, take_id)
        self.assertTrue(project["shots"][0]["takes"][0]["trashed"])
        project = self.service.restore_take(project_id, shot_id, take_id)
        self.assertFalse(project["shots"][0]["takes"][0]["trashed"])

    def test_compose_with_music_and_split_subtitles(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        for shot in project["shots"]:
            project = self.service.generate_shot_image(project_id, shot["id"])
            project = self.service.start_shot_video(project_id, shot["id"])
            project = self.service.poll(project_id)
        music_dir = self.config.vault_dir / "music"
        music_dir.mkdir(parents=True, exist_ok=True)
        with wave.open(str(music_dir / "bed.wav"), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(22050)
            handle.writeframes(b"\x00\x00" * 44100)
        project = self.service.update(
            project_id,
            {"audio": {"musicFile": "music/bed.wav", "musicGainDb": -22, "musicDucking": True, "loudness": True}},
        )
        self.assertEqual(project["audio"]["musicFile"], "music/bed.wav")
        project = self.service.compose(project_id, subtitles=True)
        self.assertTrue(project["finalHasAudio"])
        self.assertTrue(project["musicApplied"])
        media = self.config.shorts_dir / project_id
        self.assertTrue((media / "subtitles.srt").is_file())
        report = self.service.check(project_id, "delivery")
        self.assertEqual(report["stage"], "delivery")
        codes = {item["code"] for item in report["issues"]}
        self.assertNotIn("no_final", codes)

    def test_cost_ledger_counts_calls(self) -> None:
        project = self._project(2)
        project_id = project["id"]
        for shot in project["shots"]:
            project = self.service.generate_shot_image(project_id, shot["id"])
            project = self.service.start_shot_video(project_id, shot["id"])
            project = self.service.poll(project_id)
        summary = self.service.cost_summary(project_id)
        self.assertGreaterEqual(summary["events"], 4)
        self.assertEqual(summary["totals"].get("image"), 2)
        self.assertEqual(summary["totals"].get("video"), 2)
        self.assertEqual(summary["videoSeconds"], 10.0)


if __name__ == "__main__":
    unittest.main()
