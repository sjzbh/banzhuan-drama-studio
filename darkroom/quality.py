"""P5 quality gates and delivery bundles.

Gates are deliberately conservative: an error blocks generation/delivery, a
warning is visible but does not.  The service only reads episode data; it never
mutates scenes or spends money.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

from . import animatic as animatic_layer
from . import shot_contract as shot_contract_layer
from .config import Config
from .gag import GAG_MOVES, check_expression, gag_enabled, moves_in
from .registry import Registry
from .store import Library
from .style_bible import StyleBibleService
from .styles import DEFAULT_STYLE_KEY, normalize_style_key, style_revision
from .utils import atomic_write_json, now_iso, read_json
from .vision import VisualAuditor

GATE_LABELS = {
    "project": "项目 / PROFILE",
    "cast_identity": "角色身份 / IDENTITY",
    "scene_assets": "资产 / ASSETS",
    "style": "风格 / STYLE",
    "shot_contract": "镜头契约 / SHOT CONTRACT",
    "license": "许可 / LICENSE",
    "continuity": "连续性 / CONTINUITY",
    "duration": "时长 / DURATION",
    "animatic": "预演 / ANIMATIC",
    "expression": "表情 / EXPRESSION",
    "delivery": "交付 / DELIVERY",
}

# 表情复核要调视觉模型（每张 3–10 秒），一次体检最多看这么多镜，避免拖死接口。
MAX_EXPRESSION_CHECKS = 4

PRIVATE_TAGS = {"private", "私用", "个人", "不交付", "internal"}
SAFE_LICENSES = {"own", "cc0", "cc-by", "cc-by-sa", "authorized", "commissioned"}


def _private_tag(tags: list[str] | tuple[str, ...] | None) -> bool:
    for tag in tags or []:
        value = str(tag).strip().lower()
        if value in PRIVATE_TAGS or value.startswith("私用:") or value.startswith("private:"):
            return True
    return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class QualityGateService:
    def __init__(
        self,
        config: Config,
        library: Library,
        episodes: Any,
        registry: Registry | None = None,
        style_bible: StyleBibleService | None = None,
        auditor: Any | None = None,
    ) -> None:
        self.config = config
        self.library = library
        self.episodes = episodes
        self.registry = registry
        self.style_bible = style_bible or StyleBibleService(config)
        self.dir = Path(config.vault_dir) / "quality"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        # 测试可以注入假 auditor；生产里第一次要用时才构造（避免没配 Key 时启动就报错）。
        self._auditor = auditor
        self._expression_cache: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    def _gates(self) -> dict[str, dict[str, Any]]:
        return {
            key: {"id": key, "label": label, "status": "pass", "errors": 0, "warnings": 0, "issues": []}
            for key, label in GATE_LABELS.items()
        }

    @staticmethod
    def _add(
        gates: dict[str, dict[str, Any]],
        gate: str,
        level: str,
        code: str,
        message: str,
        scene_id: str = "",
    ) -> None:
        item = gates[gate]
        item["issues"].append({"level": level, "code": code, "message": message, "sceneId": scene_id})
        if level == "error":
            item["errors"] += 1
            item["status"] = "fail"
        elif level == "warning" and item["status"] != "fail":
            item["warnings"] += 1
            item["status"] = "warn"

    def _license_for(self, image_id: str) -> tuple[str, str]:
        if not self.registry or not image_id:
            return "unknown", ""
        try:
            asset = self.registry.find_external("image", image_id)
        except Exception:
            asset = None
        if not asset:
            return "unknown", ""
        return str(asset.get("license") or "unknown"), str(asset.get("id") or "")

    def _expression_auditor(self) -> Any | None:
        """有 Key、且设置里开了视觉审核时，返回一个可用的 auditor。"""
        if self._auditor is not None:
            available = getattr(self._auditor, "available", None)
            return self._auditor if (available is None or available()) else None
        settings = self.config.load_settings()
        if not bool(settings.get("vision_audit", True)):
            return None
        try:
            auditor = VisualAuditor(self.config)
        except Exception:
            return None
        self._auditor = auditor
        return auditor if auditor.available() else None

    def _check_expressions(
        self,
        episode: dict[str, Any],
        scenes: list[dict[str, Any]],
        gates: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """喜剧画风的软检查：这一镜写了梗，图里到底出没出。

        只报 warning，不影响 ready；最多看 MAX_EXPRESSION_CHECKS 镜；
        同一张图按 (imageId, mtime) 缓存，重复体检不重复花钱。
        """
        result: dict[str, Any] = {"checked": 0, "items": [], "cap": MAX_EXPRESSION_CHECKS}
        if not gag_enabled(episode):
            result["skipped"] = "没有开启喜剧变形能力（gagEnabled）"
            return result
        candidates = []
        for scene in scenes:
            # 标题只用来显示，不作为「这一镜要出梗」的依据（「全员无语」这种标题常误报）。
            moves = moves_in(scene, include_title=False)
            if not moves:
                continue
            image_id = str(scene.get("keyframeImageId") or scene.get("firstFrameImageId") or "")
            if not image_id:
                continue
            image = self.library.get_image(image_id)
            if not image:
                continue
            candidates.append((scene, moves, image_id, image))
        if not candidates:
            return result
        auditor = self._expression_auditor()
        if auditor is None:
            result["skipped"] = "没有可用的视觉模型（DeepSeek Key / vision_audit）"
            return result
        result["partial"] = len(candidates) > MAX_EXPRESSION_CHECKS
        for scene, moves, image_id, image in candidates[:MAX_EXPRESSION_CHECKS]:
            scene_id = str(scene.get("id") or "")
            path = Path(self.config.images_dir) / image.file
            try:
                stamp = path.stat().st_mtime_ns if path.exists() else 0
            except OSError:
                stamp = 0
            cache_key = f"{image_id}:{stamp}"
            reply = self._expression_cache.get(cache_key)
            cached = reply is not None
            if reply is None:
                try:
                    reply = auditor.expression(path)
                except Exception as exc:  # noqa: BLE001 - 软检查，失败只记录
                    reply = {"error": f"{type(exc).__name__}: {exc}"}
                self._expression_cache[cache_key] = reply
            labels = "、".join(GAG_MOVES[key]["label"] for key in moves if key in GAG_MOVES)
            if "error" in reply:
                self._add(
                    gates, "expression", "warning", "expression_check_failed",
                    f"「{labels}」这镜的表情复核失败：{str(reply['error'])[:120]}", scene_id,
                )
                result["items"].append({
                    "sceneId": scene_id, "imageId": image_id, "moves": moves,
                    "ok": False, "error": reply["error"], "cached": cached,
                })
                continue
            verdict = check_expression(moves, reply)
            item = {
                "sceneId": scene_id,
                "imageId": image_id,
                "moves": moves,
                "label": labels,
                "ok": verdict["ok"],
                "emotion": verdict["emotion"],
                "devices": verdict["devices"],
                "expectedDevices": verdict["expectedDevices"],
                "expectedEmotions": verdict["expectedEmotions"],
                "confidence": verdict["confidence"],
                "evidence": verdict["evidence"],
                "problems": verdict["problems"],
                "cached": cached,
            }
            result["items"].append(item)
            if not verdict["ok"]:
                self._add(
                    gates, "expression", "warning", "gag_mismatch",
                    f"「{labels}」：{'；'.join(verdict['problems'])}", scene_id,
                )
        result["checked"] = len(result["items"])
        return result

    def audit(self, episode_id: str, mode: str = "preflight") -> dict[str, Any]:
        mode = "delivery" if str(mode).lower() == "delivery" else "preflight"
        with self.lock:
            episode = self.episodes.get(episode_id)
            gates = self._gates()
            scenes = [
                scene for scene in (episode.get("scenes") or [])
                if isinstance(scene, dict) and not scene.get("trashed")
            ]
            current_style = normalize_style_key(
                str((episode.get("settings") or {}).get("styleKey") or episode.get("visualStyle") or DEFAULT_STYLE_KEY)
            )
            current_rev = style_revision(current_style)

            # project / profile
            profile = str(episode.get("profile") or "delivery").strip().lower()
            if profile in {"private", "internal", "私用"}:
                self._add(
                    gates, "project", "error", "private_project",
                    "这是私用项目；交付门禁不允许打包。请另建交付项目或改 profile。",
                )
            elif profile not in {"delivery", "public", ""}:
                self._add(gates, "project", "warning", "unknown_profile", f"未知项目 profile：{profile}")

            # cast identity and license
            for member in episode.get("cast") or []:
                if not isinstance(member, dict):
                    continue
                name = str(member.get("name") or "未命名")
                character_id = str(member.get("characterId") or "")
                character = self.library.get_character(character_id) if character_id else None
                if not character:
                    self._add(gates, "cast_identity", "error", "missing_character", f"角色「{name}」没有绑定人物卡")
                elif _private_tag(character.tags):
                    self._add(
                        gates, "project", "error", "private_character",
                        f"角色「{name}」带有私用标签，不能进入交付项目。",
                    )
                reference_id = str(member.get("referenceImageId") or "")
                if not reference_id:
                    self._add(gates, "cast_identity", "error", "missing_reference", f"角色「{name}」还没有参考图")
                else:
                    image = self.library.get_image(reference_id)
                    if not image:
                        self._add(gates, "cast_identity", "error", "broken_reference", f"角色「{name}」的参考图不存在")
                    elif current_rev and image.style_revision and image.style_revision < current_rev:
                        self._add(
                            gates, "cast_identity", "warning", "stale_reference",
                            f"角色「{name}」的参考图是旧画风版本；建议重新生成。",
                        )
                    license_name, asset_id = self._license_for(reference_id)
                    member["_license"] = license_name
                    member["_licenseAssetId"] = asset_id
                    if license_name not in SAFE_LICENSES:
                        level = "error" if mode == "delivery" else "warning"
                        self._add(
                            gates, "license", level, "unknown_license",
                            f"角色「{name}」参考图 {reference_id} 的许可为 {license_name}；交付前必须确认或替换。",
                        )
                for image_id in member.get("referenceImageIds") or []:
                    license_name, _ = self._license_for(str(image_id))
                    if license_name not in SAFE_LICENSES:
                        level = "error" if mode == "delivery" else "warning"
                        self._add(
                            gates, "license", level, "unknown_bible_license",
                            f"角色「{name}」参考组 {image_id} 的许可为 {license_name}。",
                        )

            if not scenes:
                self._add(gates, "scene_assets", "error", "no_scenes", "还没有分镜")

            # style / LUT
            style_data = self.style_bible.summary(episode_id)
            if not style_data.get("palette"):
                self._add(gates, "style", "warning", "empty_palette", "风格圣经没有色板")
            if style_data.get("lutEnabled") and style_data.get("lutPath") and not style_data.get("lutReady"):
                self._add(gates, "style", "error", "missing_lut", "风格圣经启用了 LUT，但 LUT 文件不存在")

            location_ids = {
                str(item.get("id")) for item in (episode.get("locations") or []) if isinstance(item, dict)
            }
            prop_ids = {
                str(item.get("id")) for item in (episode.get("props") or []) if isinstance(item, dict)
            }
            total_duration = 0.0
            for scene in scenes:
                scene_id = str(scene.get("id") or "")
                duration = float(scene.get("duration") or 0)
                total_duration += max(0.0, duration)
                if duration <= 0:
                    self._add(gates, "duration", "error", "invalid_duration", "分镜时长必须大于 0", scene_id)
                scene_asset_id = str(scene.get("sceneAssetId") or "")
                if scene_asset_id and scene_asset_id not in location_ids:
                    self._add(gates, "scene_assets", "error", "unknown_scene", f"场景资产 {scene_asset_id} 不存在", scene_id)
                for prop_id in scene.get("propAssetIds") or []:
                    if str(prop_id) not in prop_ids:
                        self._add(gates, "scene_assets", "error", "unknown_prop", f"道具资产 {prop_id} 不存在", scene_id)
                for ref in scene.get("castRefs") or []:
                    if not isinstance(ref, dict):
                        continue
                    character_id = str(ref.get("characterId") or "")
                    if not character_id:
                        self._add(gates, "cast_identity", "warning", "cast_not_prepared", f"角色「{ref.get('name')}」尚未绑定人物卡", scene_id)
                    elif not self.library.get_character(character_id):
                        self._add(gates, "cast_identity", "error", "unknown_character", f"角色资产 {character_id} 不存在", scene_id)
                style_id = str(scene.get("styleId") or "")
                if style_id and normalize_style_key(style_id) != current_style:
                    self._add(
                        gates, "style", "error", "style_mismatch",
                        f"分镜快照画风 {style_id} 与当前 {current_style} 不一致", scene_id,
                    )
                first_frame = str(scene.get("firstFrameImageId") or "")
                if first_frame and not self.library.get_image(first_frame):
                    self._add(gates, "continuity", "error", "missing_first_frame", "首帧图不存在", scene_id)
                keyframe = str(scene.get("keyframeImageId") or "")
                if keyframe and not self.library.get_image(keyframe):
                    self._add(gates, "continuity", "error", "missing_keyframe", "关键帧不存在", scene_id)
                if mode == "delivery":
                    if scene.get("status") != "succeeded" or not scene.get("videoFile"):
                        self._add(gates, "delivery", "error", "scene_not_rendered", "分镜还没有生成完成的视频", scene_id)
                    else:
                        media = Path(self.config.episodes_dir) / episode_id / "media" / str(scene.get("videoFile"))
                        if not media.exists():
                            self._add(gates, "delivery", "error", "video_missing", "分镜视频文件不存在", scene_id)

            target = float(episode.get("targetSeconds") or 0)
            if target and total_duration:
                drift = abs(total_duration - target) / target
                if drift > 0.2:
                    self._add(
                        gates, "duration", "warning", "duration_drift",
                        f"分镜总时长 {total_duration:.0f}s 与目标 {target:.0f}s 偏差 {drift * 100:.0f}%",
                    )

            # 镜头契约 + 连续性账本：结构/几何/服装/道具/轴线/时段/首尾帧漂移。
            # 只读计算，不把账本写回 episode；需要落盘用 EpisodeService.refresh_continuity_ledger。
            postflight_results = {
                str(scene.get("id") or ""): shot_contract_layer.postflight_scene(
                    scene, episode, config=self.config, library=self.library
                )
                for scene in scenes
            }
            contract_audit = shot_contract_layer.audit_episode(
                episode, include_staging=True, postflight=postflight_results
            )
            for item in contract_audit["issues"]:
                gate = "continuity" if item.get("kind") == "continuity" else "shot_contract"
                self._add(
                    gates,
                    gate,
                    str(item.get("level") or "warning"),
                    str(item.get("code") or "contract"),
                    str(item.get("message") or ""),
                    str(item.get("sceneId") or ""),
                )

            # Animatic 闸门：开启 requireAnimaticConfirm 时要求预演与当前分镜一致且已确认；
            # 未开启时只对“已生成但过期/未确认”的预演给可见警告，不阻断。
            animatic_state = animatic_layer.state(
                self.config, episode, library=self.library
            )
            animatic_status = str(animatic_state.get("status") or "none")
            if animatic_state.get("required"):
                if animatic_status == "none":
                    self._add(
                        gates, "animatic", "error", "animatic_missing",
                        "已开启「生成前要求确认预演」，但还没有生成 Animatic 预演。",
                    )
                elif animatic_status == "stale":
                    self._add(
                        gates, "animatic", "error", "animatic_stale",
                        "分镜已改动，Animatic 预演已过期；请重新生成并确认预演。",
                    )
                elif animatic_status == "ready":
                    self._add(
                        gates, "animatic", "error", "animatic_unconfirmed",
                        "Animatic 预演还没有人工确认。",
                    )
            elif animatic_status == "stale":
                self._add(
                    gates, "animatic", "warning", "animatic_stale",
                    "分镜已改动，Animatic 预演已过期；建议重新生成预演后再生成。",
                )
            elif animatic_status == "ready":
                self._add(
                    gates, "animatic", "warning", "animatic_unconfirmed",
                    "已生成 Animatic 预演但尚未确认；建议先确认节奏/景别/时长。",
                )

            # 表情复核只在体检（preflight）跑：交付模式复用上一份报告即可，别重复花钱。
            expression_checks = (
                self._check_expressions(episode, scenes, gates)
                if mode == "preflight"
                else {"checked": 0, "items": [], "skipped": "delivery 模式不跑表情复核"}
            )

            if mode == "delivery":
                final_name = str(episode.get("finalVideoFile") or "")
                final_path = Path(self.config.episodes_dir) / episode_id / "media" / final_name if final_name else None
                if not final_path or not final_path.exists():
                    self._add(gates, "delivery", "error", "missing_final", "还没有合成成片 final.mp4")
                elif final_path.stat().st_size < 1024:
                    self._add(gates, "delivery", "error", "empty_final", "成片文件异常小")
                if profile in {"private", "internal", "私用"}:
                    self._add(gates, "delivery", "error", "private_blocked", "私用项目不能生成交付包")

            contract_summary = contract_audit.get("summary") or {}
            contract_items = []
            for entry in contract_audit.get("scenes") or []:
                contract = entry.get("contract") or {}
                contract_items.append(
                    {
                        "sceneId": entry.get("sceneId"),
                        "title": entry.get("title"),
                        "source": entry.get("source"),
                        "shotSize": contract.get("shotSize"),
                        "cameraAngle": contract.get("cameraAngle"),
                        "focalLengthMm": contract.get("focalLengthMm"),
                        "cameraMove": contract.get("cameraMove"),
                        "timeOfDay": (contract.get("lighting") or {}).get("timeOfDay"),
                        "castCount": len(contract.get("cast") or []),
                        "propCount": len(contract.get("props") or []),
                        "issues": entry.get("issues") or [],
                    }
                )
            shot_contract_checks = {
                "checked": int(contract_summary.get("sceneCount") or 0),
                "declared": int(contract_summary.get("declaredContracts") or 0),
                "explicit": int(contract_summary.get("explicitContracts") or 0),
                "generated": int(contract_summary.get("generatedContracts") or 0),
                "inferred": int(contract_summary.get("inferredContracts") or 0),
                "errors": int(contract_summary.get("contractErrors") or 0),
                "warnings": int(contract_summary.get("contractWarnings") or 0),
                "items": contract_items,
                "issues": contract_audit.get("contractIssues") or [],
            }
            continuity_checks = {
                "entries": len(contract_audit.get("ledger") or []),
                "errors": int(contract_summary.get("continuityErrors") or 0),
                "warnings": int(contract_summary.get("continuityWarnings") or 0),
                "timeJumps": int(contract_summary.get("timeJumps") or 0),
                "wardrobeChanges": int(contract_summary.get("wardrobeChanges") or 0),
                "propChanges": int(contract_summary.get("propChanges") or 0),
                "axisFlips": int(contract_summary.get("axisFlips") or 0),
                "locationJumps": int(contract_summary.get("locationJumps") or 0),
                "anchorDrifts": int(contract_summary.get("anchorDrifts") or 0),
                "frameDrifts": int(contract_summary.get("frameDrifts") or 0),
                "ledger": contract_audit.get("ledger") or [],
                "issues": contract_audit.get("continuityIssues") or [],
            }

            gate_list = list(gates.values())
            errors = sum(item["errors"] for item in gate_list)
            warnings = sum(item["warnings"] for item in gate_list)
            report = {
                "episodeId": episode_id,
                "mode": mode,
                "ready": errors == 0,
                "checkedAt": now_iso(),
                "profile": profile,
                "styleKey": current_style,
                "targetSeconds": target,
                "totalSeconds": round(total_duration, 2),
                "errors": errors,
                "warnings": warnings,
                "gates": gate_list,
                "issues": [issue | {"gate": gate["id"]} for gate in gate_list for issue in gate["issues"]],
                "expressionChecks": expression_checks,
                "shotContractChecks": shot_contract_checks,
                "continuityChecks": continuity_checks,
            }
            atomic_write_json(self.dir / f"{re.sub(r'[^A-Za-z0-9_-]', '', episode_id)}.json", report)
            return report

    def last(self, episode_id: str) -> dict[str, Any] | None:
        raw = read_json(self.dir / f"{re.sub(r'[^A-Za-z0-9_-]', '', episode_id)}.json", None)
        return raw if isinstance(raw, dict) else None


class DeliveryService:
    """Export a gated delivery bundle; private/unknown assets never enter it."""

    def __init__(
        self,
        config: Config,
        quality: QualityGateService,
        episodes: Any,
    ) -> None:
        self.config = config
        self.quality = quality
        self.episodes = episodes
        self.dir = Path(config.vault_dir) / "delivery"
        self.dir.mkdir(parents=True, exist_ok=True)

    def build(self, episode_id: str) -> dict[str, Any]:
        episode = self.episodes.get(episode_id)
        report = self.quality.audit(episode_id, mode="delivery")
        if not report["ready"]:
            messages = [issue["message"] for issue in report["issues"] if issue["level"] == "error"]
            raise ValueError("交付门禁未通过：" + "；".join(dict.fromkeys(messages))[:600])
        target = self.dir / re.sub(r"[^A-Za-z0-9_-]", "", episode_id)
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        media = Path(self.config.episodes_dir) / episode_id / "media"
        final_name = str(episode.get("finalVideoFile") or "")
        final_path = media / final_name
        if not final_path.exists():
            raise ValueError("成片文件不存在")
        shutil.copy2(final_path, target / "final.mp4")
        subtitles = media / "subtitles.srt"
        if subtitles.exists():
            shutil.copy2(subtitles, target / "subtitles.srt")
        manifest = {
            "schemaVersion": 1,
            "episodeId": episode_id,
            "title": episode.get("title"),
            "profile": episode.get("profile") or "delivery",
            "exported": now_iso(),
            "quality": report,
            "files": [
                {"name": "final.mp4", "sha256": _sha256(target / "final.mp4"), "license": "own"},
            ],
        }
        if (target / "subtitles.srt").exists():
            manifest["files"].append(
                {"name": "subtitles.srt", "sha256": _sha256(target / "subtitles.srt"), "license": "own"}
            )
        atomic_write_json(target / "manifest.json", manifest)
        zip_path = self.dir / f"{target.name}.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(target.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(target))
        return {
            "episodeId": episode_id,
            "folder": str(target),
            "zip": str(zip_path),
            "files": len(manifest["files"]),
            "quality": report,
        }

