"""Route handler: assets.
Generated from the original monolithic dispatch; add new routes here, never in http_api.py.
"""




import base64
import binascii
import json
import logging
import math
import os
import re
import subprocess
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from .. import APP_NAME, __version__
from ..documents import DocumentError, SUPPORTED_EXTENSIONS, extract_document
from ..lab import PARAMETER_GROUPS, DEFAULTS, PRESETS, compose_fields, default_name, normalize_params, prompt_suffix
from ..automation import AutomationService
from ..bible import CharacterBibleService, EXPRESSION_SLOTS, OUTFIT_SLOTS, VIEW_SLOTS
from ..lora import LoraService
from ..comfy import ComfyClient
from ..poses import PoseService
from ..director import RULES, action_plan_for_beat, rules_for
from ..narrative import STRATEGIES, NarrativeService
from ..onboarding import OnboardingService
from ..profile import ProfileService
from ..quality import DeliveryService, QualityGateService
from ..style_bible import StyleBibleService
from ..taste import TasteStore
from ..pipeline import EpisodeService
from ..shorts import KINDS, RATIOS, ShortVideoService
from ..publish import BilibiliPublisher, DouyinPublisher
from ..assets import AssetService
from ..packs import PackService
from ..looks import face_hair_body_text, look_text
from ..wardrobe import design_look, scene_catalog
from ..registry import Registry
from ..season import SeasonService
from .. import tone as tone_layer
from .. import voice as voice_layer
from .. import director_styles as director_style_layer
from ..styles import (
    DEFAULT_STYLE_KEY,
    PROPORTION_FULL,
    img2img_style_options,
    load_user_styles,
    normalize_style_key,
    resolve_style,
    strip_composition,
    strip_style_words,
    style_options,
    style_revision,
    style_visual_line,
    style_words_in,
)
from ..providers import ImageGenerationService, ProviderError, VideoTaskService
from ..jobs import JobStore, JobWorker
from ..search import SearchService
from ..store import Character, Library
from ..utils import clip_text, now_iso, parse_bool, read_json, split_list
from .util import open_local_path, open_url

LOGGER = logging.getLogger("darkroom.routes.assets")


def handle(self, method: str, route: list[str], query: dict[str, list[str]]) -> bool:
    """Handle this domain's routes. Return True when a response was written."""
    if route == ["prompts"]:
        if method == "GET":
            self._list_prompts(query)
            return True
        if method == "POST":
            data = self._read_json()
            prompt = self.app.library.create_prompt(data)
            self._json({"prompt": prompt}, status=201)
            return True

    if len(route) >= 2 and route[0] == "prompts":
        prompt_id = route[1]
        if len(route) == 3 and route[2] == "related" and method == "GET":
            limit = self._int_query(query, "limit", 5, 1, 12)
            self._json(self.app.search.related_prompts(prompt_id, limit=limit))
            return True
        if len(route) == 2:
            if method == "GET":
                prompt = self.app.library.get_prompt(prompt_id)
                if not prompt:
                    raise KeyError("提示词不存在")
                self._json({"prompt": self.app.library.prompt_detail(prompt)})
                return True
            if method == "PUT":
                data = self._read_json()
                before = self.app.library.get_prompt(prompt_id)
                old_text = str(before.prompt) if before else ""
                prompt = self.app.library.update_prompt(prompt_id, data)
                # 人改的每一个词都是口味信号：加进去的算喜欢，删掉的算不喜欢。
                if "prompt" in data:
                    try:
                        from .taste import diff_clauses

                        added, removed = diff_clauses(old_text, str(data.get("prompt") or ""))
                        if added or removed:
                            self.app.taste.record_terms(added=added, removed=removed)
                    except Exception:
                        pass
                self._json({"prompt": prompt})
                return True
            if method == "DELETE":
                self.app.library.delete_prompt(prompt_id)
                self._json({"ok": True})
                return True

    if route == ["sources"] and method == "GET":
        self._list_sources(query)
        return True

    if route == ["sources", "import"] and method == "POST":
        self._import_sources()
        return True

    if route == ["documents", "extract"] and method == "POST":
        data = self._read_json()
        filename = str(data.get("filename") or "").strip()
        raw = data.get("data")
        if not isinstance(raw, str) or not raw.strip():
            raise DocumentError("缺少文件数据")
        if raw.lstrip().startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        encoded = re.sub(r"\s+", "", raw)
        try:
            payload = base64.b64decode(encoded, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise DocumentError("文件 base64 数据无法解码") from exc
        self._json(extract_document(filename, payload))
        return True

    if route == ["library-search"] and method == "GET":
        text = self._query(query, "q").strip()
        groups: list[dict[str, Any]] = []
        if text:
            characters = self.app.library.search_characters(query=text, limit=6).get("items", [])
            if characters:
                groups.append(
                    {
                        "key": "cast",
                        "label": "人物卡",
                        "items": [
                            {
                                "id": item.get("id"),
                                "title": item.get("name"),
                                "subtitle": item.get("identityCode"),
                                "thumb": (item.get("coverImage") or {}).get("thumbUrl"),
                            }
                            for item in characters
                        ],
                    }
                )
            assets = self.app.assets.list(query=text)[:6]
            if assets:
                groups.append(
                    {
                        "key": "assets",
                        "label": "资产卡",
                        "items": [
                            {
                                "id": item.get("id"),
                                "title": item.get("name"),
                                "subtitle": f"{item.get('id')} · {item.get('category')}",
                                "thumb": (self._asset_public(item).get("coverUrl")),
                            }
                            for item in assets
                        ],
                    }
                )
            images = self.app.search.search_images(query=text, limit=6).get("items", [])
            if images:
                groups.append(
                    {
                        "key": "archive",
                        "label": "图片库",
                        "items": [
                            {
                                "id": item.get("id"),
                                "title": item.get("title"),
                                "subtitle": item.get("seq"),
                                "thumb": item.get("thumbUrl"),
                            }
                            for item in images
                        ],
                    }
                )
            prompts = self.app.search.search_prompts(query=text, limit=6).get("items", [])
            if prompts:
                groups.append(
                    {
                        "key": "desk",
                        "label": "提示词",
                        "items": [
                            {
                                "id": item.get("id"),
                                "title": item.get("title"),
                                "subtitle": item.get("excerpt"),
                                "thumb": (item.get("primaryImage") or {}).get("thumbUrl"),
                            }
                            for item in prompts
                        ],
                    }
                )
            seasons = [
                item for item in self.app.seasons.list()
                if text.casefold() in str(item.get("title") or "").casefold()
            ][:4]
            if seasons:
                groups.append(
                    {
                        "key": "source",
                        "label": "原著文字库",
                        "items": [
                            {
                                "id": item.get("id"),
                                "title": item.get("title"),
                                "subtitle": f"{item.get('chapterCount')} 章 · {item.get('status')}",
                                "thumb": None,
                            }
                            for item in seasons
                        ],
                    }
                )
            videos = [
                video for video in self.app.library.image_snapshot()[2].values()
                if text.casefold() in str(video.title or "").casefold()
            ][:4]
            if videos:
                groups.append(
                    {
                        "key": "videos",
                        "label": "影像库",
                        "items": [
                            {
                                "id": item.id,
                                "title": item.title,
                                "subtitle": f"{item.duration}s · {item.mode}",
                                "thumb": None,
                            }
                            for item in videos
                        ],
                    }
                )
        self._json({"q": text, "groups": groups})
        return True

    if route == ["assets"] and method == "GET":
        self._json(
            {
                "assets": [
                    self._asset_public(item)
                    for item in self.app.assets.list(
                        category=str(query.get("category", [""])[0] or ""),
                        query=str(query.get("q", [""])[0] or ""),
                    )
                ],
                "summary": self.app.assets.summary(),
            }
        )
        return True

    if route == ["assets"] and method == "POST":
        data = self._read_json()
        item = self.app.assets.create(data)
        self._json({"asset": self._asset_public(item)}, status=201)
        return True

    if len(route) == 3 and route[0] == "assets" and route[2] == "generate" and method == "POST":
        data = self._read_json()
        asset_id = route[1]
        item = self.app.assets.get(asset_id)
        if not item:
            raise KeyError("资产不存在")
        settings = self.app.config.load_settings()
        style_key = normalize_style_key(str(data.get("styleKey") or item.get("styleKey") or ""))
        preset = resolve_style(style_key)
        base_prompt = str(item.get("prompt") or "").strip()
        extra = str(data.get("prompt") or "").strip()
        prompt = f"{extra}。{base_prompt}" if extra else base_prompt
        prompt = self.app.episodes._scene_asset_prompt(
            body=prompt,
            style_key=style_key,
            preset=preset,
        )
        refs = [
            str(value)
            for value in (data.get("referenceImageIds") or [])
            if str(value).strip()
        ][:4]
        result = ImageGenerationService(self.app.library, self.app.config).generate(
            prompt=prompt,
            prompt_id=None,
            model=str(data.get("model") or settings["image_model"]),
            size=str(data.get("size") or settings.get("defaultImageSize") or "2048x1152"),
            watermark=False,
            character_id=None,
            reference_image_ids=refs,
            title_suffix=f"{str(item.get('code') or 'SCENE')} 场景图",
            extra_tags=["场景卡", str(item.get("code") or ""), f"画风:{preset['label']}"],
            style_key=style_key,
        )
        images = result.get("images") or []
        if not images:
            raise ValueError("场景图生成失败")
        image_ids = list(item.get("imageIds") or [])
        for image in images:
            value = str(image.get("id") or "")
            if value and value not in image_ids:
                image_ids.append(value)
        updated = self.app.assets.update(
            asset_id,
            {
                "imageIds": image_ids[-6:],
                "prompt": base_prompt,
            },
        )
        self._record_image_cost(len(images), model=str(data.get("model") or ""), label="scene-image")
        self._json({"asset": self._asset_public(updated), "images": images}, status=201)
        return True

    if len(route) == 2 and route[0] == "assets":
        asset_id = route[1]
        if method == "GET":
            item = self.app.assets.get(asset_id)
            if not item:
                raise KeyError("资产不存在")
            self._json({"asset": self._asset_public(item)})
            return True
        if method == "PUT":
            item = self.app.assets.update(asset_id, self._read_json())
            self._json({"asset": self._asset_public(item)})
            return True
        if method == "DELETE":
            self.app.assets.delete(asset_id)
            self._json({"ok": True})
            return True

    if route == ["seasons"] and method == "GET":
        self._json({"seasons": self.app.seasons.list()})
        return True

    if route == ["seasons"] and method == "POST":
        data = self._read_json()
        chapters = data.get("chapters")
        if not isinstance(chapters, list) or not chapters:
            raise ValueError("请上传至少一章正文（chapters）")
        season = self.app.seasons.create(
            title=str(data.get("title") or ""),
            chapters=chapters,
            model=str(data.get("model") or ""),
            arc_size=int(data.get("arcSize") or 8),
            style_key=str(data.get("styleKey") or ""),
            gag_enabled=parse_bool(data.get("gagEnabled")),
            tone_key=str(data.get("toneKey") or ""),
            tone=data.get("tone") if isinstance(data.get("tone"), dict) else None,
        )
        self._json({"season": season}, status=201)
        return True

    if len(route) >= 2 and route[0] == "seasons":
        season_id = route[1]
        if len(route) == 2 and method == "GET":
            self._json(
                {"season": self.app.seasons.get(season_id, include_cards=False)}
            )
            return True
        if len(route) == 2 and method == "DELETE":
            self.app.seasons.delete(season_id)
            self._json({"ok": True})
            return True
        if len(route) == 2 and method in {"PUT", "PATCH"}:
            data = self._read_json()
            season = self.app.seasons.update(
                season_id,
                gag_enabled=parse_bool(data.get("gagEnabled")) if "gagEnabled" in data else None,
                tone_key=str(data.get("toneKey") or "") if "toneKey" in data else None,
                tone=data.get("tone") if isinstance(data.get("tone"), dict) else None,
            )
            self._json({"season": season})
            return True
        if len(route) == 3 and route[2] == "cancel" and method == "POST":
            self._read_json()
            self._json({"season": self.app.seasons.cancel(season_id)})
            return True
        if len(route) == 4 and route[2] == "chapters" and method == "GET":
            self._json({"chapter": self.app.seasons.chapter(season_id, route[3])})
            return True
        if len(route) == 3 and route[2] == "build" and method == "POST":
            data = self._read_json()
            numbers = data.get("episodes")
            self._json(
                {
                    "season": self.app.seasons.build(
                        season_id,
                        numbers=numbers if isinstance(numbers, list) else None,
                    )
                }
            )
            return True

    if route == ["loras"] and method == "GET":
        self._json(self.app.loras.list())
        return True

    if route == ["loras", "scan"] and method == "POST":
        self._json(self.app.loras.scan())
        return True

    if route == ["loras", "import"] and method == "POST":
        data = self._read_json()
        record = self.app.loras.import_file(
            str(data.get("path") or ""),
            name=str(data.get("name") or ""),
            character_id=str(data.get("characterId") or ""),
            trigger=str(data.get("trigger") or ""),
        )
        self._json({"lora": record}, status=201)
        return True

    if route == ["loras", "settings"]:
        if method == "GET":
            self._json(self.app.loras.trainers())
            return True
        if method in {"PUT", "POST"}:
            self._json(self.app.loras.save_trainer_settings(self._read_json()))
            return True

    if route == ["loras", "jobs"] and method == "GET":
        self._json({"jobs": self.app.loras.jobs()})
        return True

    if route == ["workbench"] and method == "GET":
        self._workbench()
        return True

    if len(route) == 4 and route[0] == "characters" and route[2] == "lora" and method == "POST":
        data = self._read_json()
        if route[3] == "dataset":
            self._json({"dataset": self.app.loras.dataset(route[1], data)}, status=201)
            return True
        if route[3] == "train":
            self._json({"job": self.app.loras.train(route[1], data)}, status=201)
            return True

    if len(route) == 3 and route[0] == "characters" and route[2] == "lora":
        if method in {"POST", "PUT"}:
            data = self._read_json()
            self._json(
                self.app.loras.bind(
                    route[1],
                    str(data.get("loraId") or data.get("id") or ""),
                    data.get("strength"),
                )
            )
            return True
        if method == "DELETE":
            self._json(self.app.loras.unbind(route[1]))
            return True

    if len(route) == 2 and route[0] == "loras":
        lora_id = route[1]
        if method == "GET":
            record = self.app.loras.get(lora_id)
            if not record:
                raise KeyError("LoRA 不存在")
            self._json({"lora": record})
            return True
        if method in {"PUT", "PATCH"}:
            self._json({"lora": self.app.loras.update(lora_id, self._read_json())})
            return True
        if method == "DELETE":
            remove_file = parse_bool(
                (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("file") or ["0"])[0]
            )
            self.app.loras.delete(lora_id, remove_file=remove_file)
            self._json({"ok": True})
            return True

    if route == ["poses"]:
        if method == "GET":
            self._json(
                self.app.poses.list(
                    query=self._query(query, "q"),
                    limit=self._int_query(query, "limit", 600, 1, 2000),
                )
            )
            return True
        if method == "POST":
            data = self._read_json()
            pose = data.get("pose")
            if not isinstance(pose, dict):
                raise ValueError("缺少 pose（关节坐标）")
            self._json(
                {
                    "pose": self.app.poses.save(
                        name=str(data.get("name") or "手动姿势"),
                        pose={str(k): v for k, v in pose.items() if isinstance(v, list)},
                        tags=data.get("tags") if isinstance(data.get("tags"), list) else [],
                        source={"platform": "manual"},
                    )
                },
                status=201,
            )
            return True

    if route == ["poses", "status"] and method == "GET":
        self._json({"comfy": self.app.poses.comfy_status()})
        return True

    if route == ["comfy", "health"] and method == "GET":
        self._json({"comfy": ComfyClient(self.app.config).health()})
        return True

    if route == ["comfy", "launch"] and method == "POST":
        # 探活；没跑就拉起并等就绪。body {"launch": false} 只探活不拉。
        data = self._read_json()
        client = ComfyClient(self.app.config)
        health = client.ensure_running(launch=bool(data.get("launch", True)))
        self._json({"comfy": health}, status=200 if health.get("available") else 503)
        return True

    if route == ["poses", "generate"] and method == "POST":
        data = self._read_json()
        settings = self.app.config.load_settings()
        model = str(settings.get("comfy_ckpt") or "")
        result = self.app.poses.generate(
            pose_id=str(data.get("poseId") or ""),
            prompt=str(data.get("prompt") or ""),
            negative=str(data.get("negative") or ""),
            seed=int(data.get("seed") or 0),
            steps=int(data.get("steps") or 28),
            cfg=float(data.get("cfg") or 6.5),
            strength=float(data.get("strength") or 1.0),
            title=str(data.get("title") or "姿势出图"),
            ckpt=str(data.get("ckpt") or ""),
        )
        self._record_image_cost(len(result.get("images") or []), model=model, label="pose-image")
        self._json(result, status=201)
        return True

    if (
        len(route) == 2
        and route[0] == "poses"
        and route[1] not in {"status", "models", "generate", "generate2stage", "score"}
    ):
        pose_id = route[1]
        if method == "GET":
            record = self.app.poses.get(pose_id)
            if not record:
                raise KeyError("姿势不存在")
            self._json({"pose": record})
            return True
        if method == "DELETE":
            self.app.poses.delete(pose_id)
            self._json({"ok": True})
            return True

    if route == ["poses", "models"] and method == "GET":
        self._json(self.app.poses.models())
        return True

    if route == ["poses", "generate2stage"] and method == "POST":
        self._json(self._pose_two_stage(self._read_json()), status=201)
        return True

    if route == ["poses", "score"] and method == "POST":
        data = self._read_json()
        image_ids = [str(item) for item in (data.get("imageIds") or []) if str(item).strip()]
        pose_id = str(data.get("poseId") or "")
        if not image_ids:
            raise ValueError("缺少 imageIds")
        self._json({"ranking": self.app.poses.rank(image_ids, pose_id)})
        return True

    if route == ["characters"]:
        if method == "GET":
            self._list_characters(query)
            return True
        if method == "POST":
            data = self._read_json()
            character = self.app.library.create_character(data)
            lora = self.app.loras.public_record(
                str(character.get("loraId") or ""), float(character.get("loraStrength") or 0.8)
            )
            character["lora"] = lora
            self._json({"character": character}, status=201)
            return True

    if (
        len(route) == 3
        and route[0] == "images"
        and route[2] == "vary"
        and method == "POST"
    ):
        # 「照这张再来」：拿这一张当参考图，再出一组同风格变体。
        data = self._read_json()
        image = self.app.library.get_image(route[1])
        if not image:
            raise KeyError("影像不存在")
        settings = self.app.config.load_settings()
        prompt = str(data.get("prompt") or "").strip() or self._vary_prompt(image)
        if not prompt:
            raise ValueError("找不到这张图对应的提示词，请手动补一句再生成")
        count = max(1, min(4, int(data.get("count") or 1)))
        model = str(data.get("model") or settings["image_model"]).strip()
        size = str(data.get("size") or "").strip()
        if not size and image.width and image.height:
            size = f"{image.width}x{image.height}"
        if not size:
            size = str(settings.get("default_image_size") or "2048x1152")
        images: list[dict[str, Any]] = []
        for _ in range(count):
            result = ImageGenerationService(self.app.library, self.app.config).generate(
                prompt=prompt,
                prompt_id=None,
                model=model,
                size=size,
                watermark=False,
                character_id=None,
                reference_image_ids=[image.id],
                title_suffix=f"变体·{str(image.title or image.id)[:16]}",
                extra_tags=["变体", "照这张再来"],
                style_key=str(getattr(image, "style_key", "") or ""),
            )
            images.extend(result.get("images") or [])
        self._record_image_cost(len(images), model=model, label="image-vary")
        try:
            # 「再来一张」本身就是一次正向信号：这类画面以后多出。
            scope = str(data.get("scope") or "").strip()
            self.app.taste.scoped(scope).record_feedback(
                "like", style_key=str(getattr(image, "style_key", "") or "")
            )
        except Exception:
            pass
        self._json({"images": images, "prompt": prompt, "count": len(images)})
        return True

    if (
        len(route) == 3
        and route[0] == "images"
        and route[2] == "regenerate"
        and method == "POST"
    ):
        # 「同种子重画」：只改提示词，采样参数沿用原图。本地通道才做得动。
        data = self._read_json()
        image = self.app.library.get_image(route[1])
        if not image:
            raise KeyError("影像不存在")
        prompt = str(data.get("prompt") or "").strip() or self._vary_prompt(image)
        if not prompt:
            raise ValueError("重画需要一句新的提示词")
        overrides = {
            key: data[key]
            for key in ("seed", "steps", "cfg", "control_strength",
                        "lora_name", "lora_weight", "negative")
            if data.get(key) not in (None, "")
        }
        service = ImageGenerationService(self.app.library, self.app.config)
        if not service.controls_from_image(image) and not overrides:
            raise ValueError(
                "这张图是云端出的，没有记种子，没法按原样重画。"
                "用「照这张再来」走参考图路线，或者先把出图通道切到本地 ComfyUI。"
            )
        result = service.regenerate_from(
            image.id,
            prompt=prompt,
            controls=overrides,
            model=str(data.get("model") or ""),
            size=str(data.get("size") or ""),
        )
        if result.get("provider") != "comfyui":
            self._record_image_cost(
                int(result.get("count") or 0),
                model=str(data.get("model") or ""),
                label="image-regenerate",
            )
        self._json(result, status=201)
        return True

    if route == ["images", "best"] and method == "POST":
        # 本地免费抽卡：渲 N 条 → 打分 → 取最好。云端默认只渲 1 条（省钱闸）。
        data = self._read_json()
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("提示词不能为空")
        settings = self.app.config.load_settings()
        pose_id = str(data.get("poseId") or "").strip()
        pose_record = self.app.poses.get(pose_id) if pose_id else None
        if pose_id and not pose_record:
            raise KeyError("姿势不存在")

        controls: dict[str, Any] = {}
        if pose_record:
            controls["control_pose"] = pose_record["pose"]
            controls["control_strength"] = float(data.get("strength") or 1.0)
        if data.get("steps"):
            controls["steps"] = int(data["steps"])
        if data.get("cfg"):
            controls["cfg"] = float(data["cfg"])
        if data.get("loraName"):
            controls["lora_name"] = str(data["loraName"])
            controls["lora_weight"] = float(data.get("loraWeight") or 1.0)

        score_fn = None
        if pose_record:

            def score_fn(image_id: str, _pose: str = pose_id) -> float:
                payload = self.app.poses.score(image_id, _pose) or {}
                return float(payload.get("score") or 0.0)

        character_id = data.get("characterId")
        refs = [
            str(value) for value in (data.get("referenceImageIds") or []) if str(value).strip()
        ][:4]
        result = ImageGenerationService(self.app.library, self.app.config).generate_best(
            rounds=int(data.get("rounds") or 8),
            threshold=float(data.get("threshold") or 0.85),
            seed=int(data["seed"]) if data.get("seed") else None,
            score_fn=score_fn,
            max_seconds=float(data["maxSeconds"]) if data.get("maxSeconds") else None,
            controls=controls,
            allow_paid_rounds=bool(data.get("allowPaidRounds")),
            prompt=prompt,
            prompt_id=None,
            model=str(data.get("model") or settings["image_model"]),
            size=str(data.get("size") or "768x1344"),
            watermark=False,
            character_id=str(character_id).strip() if character_id else None,
            reference_image_ids=refs,
            title_suffix="抽卡",
            extra_tags=["抽卡"],
            style_key=str(data.get("styleKey") or ""),
        )
        if result.get("provider") != "comfyui":
            self._record_image_cost(
                int(result.get("rounds") or 0) or 1,
                model=str(data.get("model") or ""),
                label="image-best",
            )
        self._json(result, status=201)
        return True

    if route == ["director-styles"] and method == "GET":
        library = director_style_layer.library_for(self.app.config)
        self._json({"styles": library.options(), "errors": library.errors})
        return True

    if route == ["style-bible"] and method == "GET":
        self._json({"bible": self._style_bible_summary(self._query(query, "projectId"))})
        return True

    if route == ["style-bible"] and method == "PUT":
        data = self._read_json()
        project_id = str(data.get("projectId") or "").strip()
        payload = {key: value for key, value in data.items() if key not in {"projectId"}}
        saved = self.app.style_bible.save(payload, project_id)
        self._json({"bible": self._style_bible_summary(project_id), "saved": saved})
        return True

    if route == ["style-bible", "upload-lut"] and method == "POST":
        data = self._read_json()
        project_id = str(data.get("projectId") or "").strip()
        result = self.app.style_bible.upload_lut(
            str(data.get("filename") or "style.cube"),
            data=str(data.get("dataUrl") or data.get("data") or ""),
            raw=str(data.get("raw") or ""),
            project_id=project_id,
        )
        result["bible"] = self._style_bible_summary(project_id)
        self._json(result, status=201)
        return True

    if route == ["packs"] and method == "GET":
        self._json(self.app.packs.summary())
        return True

    if len(route) == 2 and route[0] == "packs" and method == "GET":
        detail = self.app.packs.detail(route[1])
        if not detail:
            raise KeyError("人物素材包不存在")
        self._json({"pack": detail})
        return True

    if len(route) == 3 and route[0] == "packs" and route[2] == "items" and method == "GET":
        data = self.app.packs.items(
            route[1],
            group=self._query(query, "group"),
            cat=self._query(query, "cat"),
            q=self._query(query, "q"),
            offset=int(self._query(query, "offset") or 0),
            limit=int(self._query(query, "limit") or 60),
        )
        if data is None:
            raise KeyError("人物素材包不存在")
        self._json(data)
        return True

    if route == ["registry", "stats"] and method == "GET":
        self._json(self.app.registry.stats())
        return True

    if route == ["registry", "assets"] and method == "GET":
        self._json(
            self.app.registry.list_assets(
                type=self._query(query, "type"),
                q=self._query(query, "q"),
                license=self._query(query, "license"),
                status=self._query(query, "status"),
                limit=int(self._query(query, "limit") or 50),
                offset=int(self._query(query, "offset") or 0),
            )
        )
        return True

    if len(route) == 3 and route[:2] == ["registry", "assets"] and method == "GET":
        asset = self.app.registry.detail(route[2])
        if not asset:
            raise KeyError("资产不存在")
        self._json({"asset": asset})
        return True

    if route == ["registry", "import"] and method == "POST":
        self._json(self.app.registry.import_vault(), status=201)
        return True

    if route == ["registry", "export"] and method == "GET":
        manifest = self.app.registry.export_manifest()
        self._json({"path": manifest.get("path"), "stats": manifest.get("stats")})
        return True

    if route == ["lab", "parameters"] and method == "GET":
        self._json(
            {
                "groups": PARAMETER_GROUPS,
                "defaults": DEFAULTS,
                "presets": PRESETS,
                "img2imgStyles": img2img_style_options(),
            }
        )
        return True

    if route == ["lab", "preview"] and method == "POST":
        self._lab_preview()
        return True

    if route == ["lab", "generate"] and method == "POST":
        self._lab_generate()
        return True

    if len(route) == 3 and route[0] == "characters" and route[2] == "bible" and method == "GET":
        character = self.app.library.get_character(route[1])
        if not character:
            raise KeyError("人物卡不存在")
        self._json({"bible": self.app.bibles.summary(character)})
        return True

    if (
        len(route) == 4
        and route[0] == "characters"
        and route[2] == "bible"
        and route[3] == "generate"
        and method == "POST"
    ):
        self._bible_generate(route[1])
        return True

    if (
        len(route) == 4
        and route[0] == "characters"
        and route[2] == "bible"
        and route[3] == "canonical"
        and method == "POST"
    ):
        self._bible_canonical(route[1])
        return True

    if (
        len(route) == 4
        and route[0] == "characters"
        and route[2] == "bible"
        and route[3] == "export"
        and method == "POST"
    ):
        self._bible_export(route[1])
        return True

    if (
        len(route) == 4
        and route[0] == "characters"
        and route[2] == "looks"
        and route[3] == "design"
        and method == "POST"
    ):
        self._character_look_design(route[1])
        return True

    if len(route) == 3 and route[0] == "characters" and route[2] == "looks" and method == "POST":
        self._generate_character_look(route[1])
        return True

    if (
        len(route) == 3
        and route[0] == "characters"
        and route[2] == "clean-style-words"
        and method == "POST"
    ):
        self._clean_character_style_words(route[1])
        return True

    if len(route) == 2 and route[0] == "characters":
        character_id = route[1]
        if method == "GET":
            character = self.app.library.get_character(character_id)
            if not character:
                raise KeyError("人物卡不存在")
            detail = self.app.library.character_detail(character)
            detail["lora"] = self.app.loras.resolve(character)
            self._json({"character": detail})
            return True
        if method == "PUT":
            data = self._read_json()
            character = self.app.library.update_character(character_id, data)
            character["lora"] = self.app.loras.public_record(
                str(character.get("loraId") or ""), float(character.get("loraStrength") or 0.8)
            )
            self._json({"character": character})
            return True
        if method == "DELETE":
            self.app.library.delete_character(character_id)
            self._json({"ok": True})
            return True

    if (
        len(route) == 3
        and route[0] == "images"
        and route[2] == "describe-look"
        and method == "POST"
    ):
        image = self.app.library.get_image(route[1])
        if not image:
            raise KeyError("影像不存在")
        path = self.app.config.images_dir / image.file
        from .vision import VisualAuditor

        auditor = VisualAuditor(self.app.config)
        if not auditor.available():
            raise ValueError("没有配置 DeepSeek Key，无法解析参考图；先到设置里填 Key。")
        try:
            look = auditor.describe_look(path)
        except Exception as exc:  # noqa: BLE001 - 交给 HTTP 层转成可读错误
            raise ValueError(str(exc)) from exc
        self._json({"imageId": image.id, "look": look})
        return True

    if route == ["images"]:
        if method == "GET":
            self._list_images(query)
            return True

    if method == "POST" and route == ["images", "upload"]:
        self._upload_image()
        return True

    if len(route) == 2 and route[0] == "images":
        image_id = route[1]
        if method == "GET":
            image = self.app.library.get_image(image_id)
            if not image:
                raise KeyError("影像不存在")
            self._json({"image": self.app.library.image_detail(image)})
            return True
        if method in {"PUT", "PATCH"}:
            data = self._read_json()
            image = self.app.library.update_image(image_id, data)
            self._json({"image": image})
            return True
        if method == "DELETE":
            self.app.library.delete_image(image_id)
            self._json({"ok": True})
            return True

    if route == ["videos"] and method == "GET":
        images, prompts, videos = self.app.library.image_snapshot()
        items = [video.to_summary() for video in sorted(videos.values(), key=lambda v: v.seq)]
        for episode in self.app.episodes.list_episodes():
            if not episode.get("finalVideoUrl"):
                continue
            items.append(
                {
                    "id": f"episode-{episode.get('id')}",
                    "seq": 0,
                    "title": f"{episode.get('title') or episode.get('id')} · 成片",
                    "duration": int(episode.get("finalDuration") or 0),
                    "resolution": "720p",
                    "mode": "episode",
                    "created": episode.get("updated") or "",
                    "videoUrl": episode["finalVideoUrl"],
                }
            )
        self._json({"videos": items})
        return True

    if route == ["tasks"] and method == "GET":
        self._json({"tasks": [self.app.video_tasks.public(task) for task in self.app.library.list_tasks(20)]})
        return True

    if len(route) == 3 and route[:2] == ["video", "tasks"] and method == "GET":
        self._json({"task": self.app.video_tasks.refresh(route[2])})
        return True

    if method == "POST" and route == ["generate", "image"]:
        self._generate_image()
        return True

    if method == "POST" and route == ["generate", "video"]:
        self._generate_video()
        return True

    if method == "POST" and route == ["generate", "character-video"]:
        self._generate_character_video()
        return True

    if method == "GET" and route == ["rag"]:
        q = self._query(query, "q").strip()
        limit = self._int_query(query, "limit", 5, 1, 12)
        if not q:
            raise ValueError("缺少检索词 q")
        self._json(self.app.search.rag_context(q, limit=limit))
        return True

    if method == "POST" and route == ["taxonomy", "dimensions"]:
        data = self._read_json()
        taxonomy = self.app.library.add_dimension(str(data.get("name") or ""), str(data.get("hint") or ""))
        self._json({"taxonomy": taxonomy})
        return True

    if method == "POST" and route == ["taxonomy", "values"]:
        data = self._read_json()
        taxonomy = self.app.library.add_taxonomy_value(
            str(data.get("dimension") or ""),
            str(data.get("name") or ""),
            data.get("aliases") or [],
        )
        self._json({"taxonomy": taxonomy})
        return True

    return False
