"""关键帧链：共享中间帧、帧距定时与一镜多段。

Run:  python -m unittest tests.test_keyframe_chain -v
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom import keyframe_chain, pipeline as pipeline_module, voice  # noqa: E402
from darkroom.config import Config  # noqa: E402
from darkroom.pipeline import EpisodeService  # noqa: E402
from darkroom.store import Library  # noqa: E402


def make_scene() -> dict:
    return {
        "id": "s1",
        "index": 1,
        "title": "破门而入",
        "selected": True,
        "status": "draft",
        "duration": 5,
        "characters": [],
        "setting": "卧室",
        "prompt": "星瑕坐在书桌前看报名表，房门被一脚踹开。",
        "shotSize": "中景",
        "camera": "固定机位",
        "keyframes": [
            {"keyframeId": "kf-s1-0", "imageId": "i001", "role": "first", "order": 0},
            {"keyframeId": "kf-s1-1", "imageId": "i002", "role": "event", "order": 1, "frameSeconds": 1.5},
            {"keyframeId": "kf-s1-2", "imageId": "i003", "role": "last", "order": 2},
        ],
        "segments": [
            {
                "segmentId": "seg1",
                "fromKeyframeId": "kf-s1-0",
                "toKeyframeId": "kf-s1-1",
                "prompt": "房门被踹开，靴底压在门板上",
                "duration": 5,
            },
            {
                "segmentId": "seg2",
                "fromKeyframeId": "kf-s1-1",
                "toKeyframeId": "kf-s1-2",
                "prompt": "老师跨进屋内",
                "duration": 5,
                "frameSeconds": 1.0,
            },
        ],
    }


def make_episode(scene: dict | None = None) -> dict:
    return {
        "id": "ep0001",
        "title": "关键帧链",
        "ratio": "16:9",
        "audio": False,
        "status": "planned",
        "cast": [],
        "beats": [],
        "scenes": [scene or make_scene()],
        "takes": [],
        "settings": {"audioMode": "native", "ratio": "16:9"},
    }


class ChainSchemaTests(unittest.TestCase):
    def test_aliases_and_clamps(self):
        keyframes = keyframe_chain.keyframe_map(make_scene())
        segment = keyframe_chain.normalize_segment(
            {
                "id": "seg-a",
                "from": "kf-s1-0",
                "to": "kf-s1-1",
                "生成时长": "20s",
                "帧距": "3.5",
                "动作": "踢门",
            },
            keyframes=keyframes,
        )
        self.assertEqual(segment["segmentId"], "seg-a")
        self.assertEqual(segment["duration"], 15)
        self.assertEqual(segment["frameSeconds"], 2.5)

    def test_frame_distance_inherits_from_target_keyframe(self):
        keyframes = keyframe_chain.keyframe_map(make_scene())
        segment = keyframe_chain.normalize_segment(
            {"segmentId": "seg1", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-1"},
            keyframes=keyframes,
        )
        self.assertEqual(segment["frameSeconds"], 1.5)

    def test_rejects_unknown_or_identical_refs(self):
        keyframes = keyframe_chain.keyframe_map(make_scene())
        with self.assertRaises(ValueError):
            keyframe_chain.normalize_segment(
                {"segmentId": "x", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "nope"},
                keyframes=keyframes,
            )
        with self.assertRaises(ValueError):
            keyframe_chain.normalize_segment(
                {"segmentId": "x", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-0"},
                keyframes=keyframes,
            )
        with self.assertRaises(ValueError):
            keyframe_chain.normalize_segments(
                [
                    {"segmentId": "dup", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-1"},
                    {"segmentId": "dup", "fromKeyframeId": "kf-s1-1", "toKeyframeId": "kf-s1-2"},
                ],
                keyframes=keyframes,
            )

    def test_window_defaults_to_tail_frame_distance(self):
        scene = make_scene()
        keyframes = keyframe_chain.keyframe_map(scene)
        segment = scene["segments"][0]
        window = keyframe_chain.segment_window(segment, keyframes=keyframes)
        self.assertEqual(window, {"start": 3.5, "end": 5.0})
        # 显式窗口优先；并按素材真实长度夹紧
        manual = dict(segment, useWindow={"start": 1.0, "end": 2.2})
        self.assertEqual(
            keyframe_chain.segment_window(manual, 5.0, keyframes=keyframes),
            {"start": 1.0, "end": 2.2},
        )
        self.assertEqual(
            keyframe_chain.segment_window(manual, 1.5, keyframes=keyframes),
            {"start": 1.0, "end": 1.5},
        )
        # 素材比帧距还短：整段保留
        self.assertEqual(
            keyframe_chain.segment_window(segment, 0.8, keyframes=keyframes),
            {"start": 0.0, "end": 0.8},
        )

    def test_shared_middle_frame_and_validation(self):
        scene = make_scene()
        shared = keyframe_chain.shared_keyframe_ids(scene["segments"])
        self.assertEqual(shared, ["kf-s1-1"])
        validation = keyframe_chain.validate_chain(scene["keyframes"], scene["segments"])
        self.assertEqual(validation["errors"], [])
        self.assertEqual(validation["warnings"], [])
        self.assertEqual(validation["sharedKeyframes"], ["kf-s1-1"])

        broken = [scene["segments"][0], dict(scene["segments"][1], fromKeyframeId="kf-s1-0")]
        report = keyframe_chain.validate_chain(scene["keyframes"], broken)
        self.assertTrue(report["brokenLinks"])
        self.assertTrue(any("没有共享关键帧" in item for item in report["warnings"]))

        no_image_frames = [
            dict(item, imageId="") if item["keyframeId"] == "kf-s1-1" else item
            for item in scene["keyframes"]
        ]
        missing = keyframe_chain.validate_chain(no_image_frames, scene["segments"])
        self.assertTrue(any("还没有图片" in item for item in missing["warnings"]))
        errors = keyframe_chain.generation_blockers(
            {"keyframes": no_image_frames, "segments": scene["segments"]}
        )
        self.assertTrue(any("还没有图片" in item for item in errors))

    def test_segment_plan_exposes_shared_frame(self):
        plan = keyframe_chain.segment_plan(make_scene())
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[0]["fromImageId"], "i001")
        self.assertEqual(plan[0]["toImageId"], "i002")
        self.assertEqual(plan[1]["fromImageId"], "i002")
        self.assertEqual(plan[1]["toImageId"], "i003")
        self.assertTrue(plan[0]["sharedTo"])
        self.assertTrue(plan[1]["sharedFrom"])
        self.assertEqual(plan[0]["cutSeconds"], 1.5)
        self.assertEqual(plan[1]["cutSeconds"], 1.0)

    def test_total_seconds_and_ready_helpers(self):
        scene = make_scene()
        self.assertFalse(keyframe_chain.segments_ready(scene))
        self.assertFalse(keyframe_chain.scene_has_clip({"videoFile": "", "segments": scene["segments"]}))
        for index, segment in enumerate(scene["segments"]):
            segment["videoFile"] = f"seg{index}.mp4"
        self.assertTrue(keyframe_chain.segments_ready(scene))
        self.assertTrue(keyframe_chain.scene_has_clip(scene))
        self.assertAlmostEqual(
            keyframe_chain.segments_total_seconds(scene, {"seg1": 5.0, "seg2": 4.0}), 2.5
        )
        self.assertTrue(keyframe_chain.scene_has_clip({"videoFile": "x.mp4"}))


class ChainServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-chain-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service.library.get_image = lambda image_id: SimpleNamespace(
            id=image_id, file=f"{image_id}.png"
        )
        self.service._save(make_episode())

    def test_set_list_upsert_and_delete(self):
        result = self.service.set_segments(
            "ep0001",
            "s1",
            [
                {"segmentId": "seg1", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-1", "frameSeconds": 0.5},
                {"segmentId": "seg2", "fromKeyframeId": "kf-s1-1", "toKeyframeId": "kf-s1-2", "frameSeconds": 1.5},
            ],
        )
        self.assertEqual(len(result["scenes"][0]["segments"]), 2)
        listing = self.service.list_segments("ep0001", "s1")
        self.assertEqual([item["segmentId"] for item in listing["segments"]], ["seg1", "seg2"])
        self.assertEqual(listing["validation"]["errors"], [])
        self.assertEqual(listing["validation"]["sharedKeyframes"], ["kf-s1-1"])
        keyframe_roles = {item["keyframeId"]: item for item in listing["keyframes"]}
        self.assertTrue(keyframe_roles["kf-s1-1"]["shared"])
        self.assertEqual(keyframe_roles["kf-s1-1"]["frameSeconds"], 1.5)

        updated = self.service.upsert_segment(
            "ep0001", "s1", {"segmentId": "seg2", "frameSeconds": 2.0, "prompt": "跨进屋内"}
        )
        self.assertEqual(updated["scenes"][0]["segments"][1]["frameSeconds"], 2.0)
        self.assertEqual(updated["scenes"][0]["segments"][1]["prompt"], "跨进屋内")

        deleted = self.service.delete_segment("ep0001", "s1", "seg1")
        self.assertEqual([item["segmentId"] for item in deleted["scenes"][0]["segments"]], ["seg2"])
        with self.assertRaises(KeyError):
            self.service.delete_segment("ep0001", "s1", "seg1")
        cleared = self.service.set_segments("ep0001", "s1", [])
        self.assertNotIn("segments", self.service._load("ep0001")["scenes"][0])
        self.assertEqual(cleared["scenes"][0].get("segments", []), [])

    def test_rejects_bad_refs_on_write(self):
        with self.assertRaises(ValueError):
            self.service.set_segments(
                "ep0001",
                "s1",
                [{"segmentId": "x", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "missing"}],
            )

    def test_edit_keeps_runtime_fields_when_endpoints_unchanged(self):
        self.service.set_segments("ep0001", "s1", make_scene()["segments"])
        stored = self.service._load("ep0001")
        seg = stored["scenes"][0]["segments"][0]
        seg["status"] = "succeeded"
        seg["videoFile"] = "seg1.mp4"
        seg["providerTaskId"] = "T1"
        self.service._save(stored)

        kept = self.service.set_segments(
            "ep0001",
            "s1",
            [
                {"segmentId": "seg1", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-1", "prompt": "换个说法"},
                {"segmentId": "seg2", "fromKeyframeId": "kf-s1-1", "toKeyframeId": "kf-s1-2"},
            ],
        )
        first = kept["scenes"][0]["segments"][0]
        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(first["videoFile"], "seg1.mp4")
        self.assertEqual(first["prompt"], "换个说法")

        changed = self.service.set_segments(
            "ep0001",
            "s1",
            [{"segmentId": "seg1", "fromKeyframeId": "kf-s1-0", "toKeyframeId": "kf-s1-2"}],
        )
        reset = changed["scenes"][0]["segments"][0]
        self.assertEqual(reset["status"], "draft")
        self.assertNotIn("videoFile", reset)

    def test_keyframe_frame_seconds_crud(self):
        added = self.service.add_keyframe(
            "ep0001", "s1", image_id="i002", role="key", event="中间帧", frame_seconds=1.5
        )
        keyframe = added["keyframe"]
        self.assertEqual(keyframe["role"], "event")
        self.assertEqual(keyframe["frameSeconds"], 1.5)
        updated = self.service.update_keyframe(
            "ep0001", keyframe["keyframeId"], {"frameSeconds": 0.8}
        )
        self.assertEqual(updated["keyframe"]["frameSeconds"], 0.8)
        cleared = self.service.update_keyframe(
            "ep0001", keyframe["keyframeId"], {"frameSeconds": None}
        )
        self.assertNotIn("frameSeconds", cleared["keyframe"])
        with self.assertRaises(ValueError):
            self.service.update_keyframe("ep0001", keyframe["keyframeId"], {"frameSeconds": "abc"})


class FakeVideoClient:
    created: list[dict] = []
    downloads: list[bytes] = []

    def __init__(self, *args, **kwargs):
        pass

    def create_video_task(self, prompt, **kwargs):
        FakeVideoClient.created.append({"prompt": prompt, **kwargs})
        index = len(FakeVideoClient.created)
        return {"id": f"task-{index}", "status": "queued", "_channel": "ark"}

    def get_video_task(self, task_id, channel="ark"):
        return {"id": task_id, "status": "succeeded", "content": {"video_url": f"https://x/{task_id}.mp4"}}

    def download_video(self, url):
        return b"fake-mp4-bytes"


class ChainGenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-chain-gen-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))
        self.service.library.get_image = lambda image_id: SimpleNamespace(
            id=image_id, file=f"{image_id}.png"
        )
        self._real_client = pipeline_module.ArkClient
        pipeline_module.ArkClient = FakeVideoClient
        FakeVideoClient.created = []
        FakeVideoClient.downloads = []
        self.service._save(make_episode())

    def tearDown(self):
        pipeline_module.ArkClient = self._real_client

    def test_generates_shared_chain_segments_with_own_durations(self):
        result = self.service.generate_scene_segments("ep0001", "s1")
        calls = FakeVideoClient.created
        self.assertEqual(len(calls), 2)
        # 共享中间帧：seg1 尾帧与 seg2 首帧是同一张图
        self.assertTrue(str(calls[0]["image_path"]).endswith("i001.png"))
        self.assertTrue(str(calls[0]["last_frame_path"]).endswith("i002.png"))
        self.assertTrue(str(calls[1]["image_path"]).endswith("i002.png"))
        self.assertTrue(str(calls[1]["last_frame_path"]).endswith("i003.png"))
        self.assertNotEqual(calls[0]["image_path"], calls[1]["image_path"])
        self.assertEqual(calls[0]["last_frame_path"], calls[1]["image_path"])
        self.assertEqual(calls[0]["duration"], 5)
        self.assertEqual(calls[1]["duration"], 5)
        self.assertIn("房门被踹开", calls[0]["prompt"])
        self.assertIn("帧距定时：本段成片只剪约 1.5 秒", calls[0]["prompt"])
        self.assertIn("帧距定时：本段成片只剪约 1.0 秒", calls[1]["prompt"])

        scene = result["scenes"][0]
        self.assertEqual(scene["status"], "queued")
        segments = scene["segments"]
        self.assertEqual([item["status"] for item in segments], ["queued", "queued"])
        self.assertEqual([item["providerTaskId"] for item in segments], ["task-1", "task-2"])

        # 轮询完成：每段各自落一个视频文件，整镜状态变 succeeded
        polled = self.service.poll_scenes("ep0001")
        scene = polled["scenes"][0]
        self.assertEqual(scene["status"], "succeeded")
        self.assertEqual([item["status"] for item in scene["segments"]], ["succeeded", "succeeded"])
        self.assertTrue(scene["segments"][0]["videoFile"].startswith("segment-01-seg1-"))
        self.assertTrue(scene["segments"][1]["videoFile"].startswith("segment-01-seg2-"))
        media = self.service._media_dir("ep0001")
        self.assertTrue((media / scene["segments"][0]["videoFile"]).exists())
        self.assertTrue((media / scene["segments"][1]["videoFile"]).exists())
        self.assertFalse(scene.get("videoFile"))
        self.assertTrue(keyframe_chain.scene_has_clip(scene))

        # 配音/字幕按帧距时长推进：1.5 + 1.0
        with mock.patch.object(voice, "media_duration", return_value=5.0):
            play = voice.scene_play_seconds(self.service._load("ep0001"), self.config)
        self.assertAlmostEqual(play["s1"], 2.5, places=3)

        # 每段按自己的生成时长记账：5s + 5s，默认 ¥1.5/s。
        costs = self.service.costs.summary("ep0001")
        self.assertAlmostEqual(costs["billable"]["videoSeconds"], 10.0, places=3)
        self.assertAlmostEqual(costs["spend"]["byKind"]["video"], 15.0, places=4)

    def test_generate_requires_keyframe_images(self):
        stored = self.service._load("ep0001")
        stored["scenes"][0]["keyframes"][1]["imageId"] = ""
        self.service._save(stored)
        with self.assertRaises(ValueError) as ctx:
            self.service.generate_scene_segments("ep0001", "s1")
        self.assertIn("还没有图片", str(ctx.exception))

    def test_single_scene_generation_skips_segment_scenes(self):
        self.service.validate_scenes = lambda episode, ids=None: {"issues": []}
        result = self.service.generate_scenes("ep0001")
        self.assertEqual(FakeVideoClient.created, [])
        self.assertEqual(result["scenes"][0]["status"], "draft")


class SegmentComposeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-chain-compose-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.service = EpisodeService(self.config, Library(self.config))

    def test_compose_concats_segments_by_frame_distance(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not installed")
        media = self.service._media_dir("ep0001")
        media.mkdir(parents=True, exist_ok=True)
        for name in ("seg1.mp4", "seg2.mp4"):
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=0x303e3f:s=160x120:r=24:d=6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(media / name),
                ],
                check=True,
                timeout=60,
            )
        scene = make_scene()
        scene["status"] = "succeeded"
        scene["segments"] = [
            dict(scene["segments"][0], videoFile="seg1.mp4", status="succeeded"),
            dict(scene["segments"][1], videoFile="seg2.mp4", status="succeeded"),
        ]
        episode = make_episode(scene)
        episode["subtitles"] = False
        self.service._save(episode)
        result = self.service.compose("ep0001", subtitles=False)
        self.assertEqual(result["status"], "composed")
        # seg1 帧距 1.5s（继承关键帧）+ seg2 帧距 1.0s
        self.assertAlmostEqual(float(result["finalDuration"]), 2.5, delta=0.4)
        self.assertAlmostEqual(voice.media_duration(media / "final.mp4"), 2.5, delta=0.4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
