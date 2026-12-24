"""Local cost ledger and episode cost report.

The ledger (``vault/costs/ledger.jsonl``) is append-only JSONL.  Each event
keeps the original counting fields (``kind / provider / model / units /
episodeId / sceneId / label``) and now also records the price it was billed at
(``metadata.unitPrice / amountYuan`` and, for video, ``billableSeconds``).
Old events without those fields stay readable: prices are filled from
``settings.costPrices`` (or built-in defaults) at report time and counted in
``estimatedEvents``.

Price units (yuan, configurable through ``settings.costPrices``):
- ``image``: per generated image
- ``video``: per generated second (default 1.5, matches ``VIDEO_PRICE_PER_SECOND_YUAN``)
- ``audio``: per call
- ``text``: per call (default 0; text calls are not priced here)

``CostService.episode_report()`` adds the unit economics used by the audit:
generated seconds, usable seconds (``useWindow`` / segment frame distance /
final film), yuan per usable second, yuan per finished minute, reroll count
and rework rate.
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any, Iterator

from .config import Config
from .utils import now_iso

DEFAULT_PRICES: dict[str, float] = {
    "image": 0.25,
    "video": 1.5,
    "audio": 0.09,
    "text": 0.0,
}
PRICED_KINDS = tuple(DEFAULT_PRICES)


def _number(value: Any, default: float = 0.0, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    if minimum is not None and number < minimum:
        return default
    return number


def bill_event(
    event: dict[str, Any],
    prices: dict[str, float],
    default_video_seconds: float = 5.0,
) -> dict[str, Any]:
    """把一条账本事件折算成 ``units / seconds / yuan``；旧事件按当前价格估算。"""
    kind = str(event.get("kind") or "other")
    units = max(0, int(_number(event.get("units"), 0)))
    provider = str(event.get("provider") or "unknown")
    metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
    seconds = 0.0
    yuan: float | None = None
    estimated = False
    if "amountYuan" in metadata:
        raw_amount = _number(metadata.get("amountYuan"), -1.0, minimum=0.0)
        if raw_amount >= 0:
            yuan = raw_amount
            seconds = _number(metadata.get("billableSeconds"), -1.0, minimum=0.0)
            if seconds < 0:
                seconds = _number(metadata.get("seconds"), 0.0, minimum=0.0)
    if yuan is None:
        estimated = True
        price = _number(metadata.get("unitPrice"), -1.0, minimum=0.0)
        if price < 0:
            price = float(prices.get(kind, 0.0))
        if kind == "video":
            seconds = _number(metadata.get("billableSeconds"), -1.0, minimum=0.0)
            if seconds < 0:
                seconds = _number(metadata.get("seconds"), -1.0, minimum=0.0)
            if seconds <= 0:
                seconds = units * default_video_seconds
            yuan = seconds * price
        else:
            seconds = _number(metadata.get("seconds"), 0.0, minimum=0.0)
            yuan = units * price
    return {
        "kind": kind,
        "provider": provider,
        "units": units,
        "seconds": round(max(0.0, seconds), 3),
        "yuan": round(max(0.0, yuan), 4),
        "estimated": estimated,
    }


def clip_stats(episode: dict[str, Any]) -> tuple[int, int]:
    """可剪辑片段数：``(应有片段数, 已有视频文件的片段数)``。"""
    planned = 0
    usable = 0
    for scene in episode.get("scenes") or []:
        if not isinstance(scene, dict) or not scene.get("selected", True) or scene.get("trashed"):
            continue
        segments = [item for item in (scene.get("segments") or []) if isinstance(item, dict)]
        if segments:
            planned += len(segments)
            usable += sum(1 for item in segments if str(item.get("videoFile") or "").strip())
            continue
        planned += 1
        if str(scene.get("videoFile") or "").strip():
            usable += 1
    return planned, usable


def format_report(report: dict[str, Any]) -> str:
    """把单集成本报告排成终端可读文本。"""
    totals = report.get("totals") or {}
    spend = report.get("spend") or {}
    video = report.get("video") or {}
    counts = " / ".join(f"{kind} {value}" for kind, value in totals.items()) or "无"
    by_kind = spend.get("byKind") or {}
    detail = " / ".join(f"{kind} ¥{float(amount):.2f}" for kind, amount in by_kind.items())
    generated = float(report.get("generatedSeconds") or 0)
    usable = float(report.get("usableSeconds") or 0)
    ratio = report.get("usableRatio")
    lines = [
        f"{report.get('episodeId') or '-'} 成本报告"
        + (f" · {report.get('title')}" if report.get("title") else ""),
        f"  调用 {report.get('events', 0)} 次：{counts}",
        f"  估算花费 ¥{float(spend.get('totalYuan') or 0):.2f}"
        + (f"（{detail}）" if detail else ""),
        f"  生成 {generated:.2f}s → 可用 {usable:.2f}s"
        + (f" ｜ 剪辑利用率 {float(ratio) * 100:.1f}%" if ratio is not None else ""),
    ]
    per_second = report.get("yuanPerUsableSecond")
    per_minute = report.get("yuanPerMinute")
    lines.append(
        "  元/可用秒 "
        + (f"¥{float(per_second):.2f}" if per_second is not None else "—")
        + " ｜ 每分钟成片 "
        + (f"¥{float(per_minute):.2f}" if per_minute is not None else "—")
    )
    lines.append(
        f"  视频尝试 {video.get('attempts', 0)} 次，重抽 {video.get('rerolls', 0)} 次，"
        f"返工率 {float(video.get('reworkRate') or 0) * 100:.1f}%，"
        f"可用片段 {video.get('usableClips', 0)}/{video.get('plannedClips', 0)}"
    )
    if report.get("estimatedEvents"):
        lines.append(
            f"  注：{report['estimatedEvents']} 条旧记录没有单价/秒数，按当前配置估算；"
            "可在设置 costPrices 填真实单价。"
        )
    return "\n".join(lines)


class CostService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.path = Path(config.vault_dir) / "costs" / "ledger.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def _settings(self) -> dict[str, Any]:
        try:
            settings = self.config.load_settings()
        except Exception:
            return {}
        return settings if isinstance(settings, dict) else {}

    def prices(self) -> dict[str, float]:
        """生效单价：内置默认价 + ``settings.costPrices`` 覆盖。"""
        prices = dict(DEFAULT_PRICES)
        raw = self._settings().get("costPrices")
        if isinstance(raw, dict):
            for kind in PRICED_KINDS:
                if kind not in raw:
                    continue
                value = _number(raw.get(kind), -1.0, minimum=0.0)
                if value >= 0:
                    prices[kind] = round(value, 4)
        return prices

    def price_for(self, kind: str, provider: str = "", model: str = "") -> float:
        return float(self.prices().get(str(kind or ""), 0.0))

    def default_video_seconds(self) -> float:
        value = _number(self._settings().get("default_video_duration"), 5.0, minimum=0.0)
        return value if value > 0 else 5.0

    def record(
        self,
        kind: str,
        *,
        provider: str = "",
        model: str = "",
        units: int = 1,
        episode_id: str = "",
        scene_id: str = "",
        label: str = "",
        metadata: dict[str, Any] | None = None,
        seconds: float | None = None,
        price: float | None = None,
    ) -> dict[str, Any]:
        kind_name = str(kind or "other")
        extra = dict(metadata or {})
        unit_count = max(0, int(units or 0))
        billable: float | None = None
        if seconds is not None:
            billable = _number(seconds, -1.0, minimum=0.0)
        elif extra.get("seconds") is not None:
            billable = _number(extra.get("seconds"), -1.0, minimum=0.0)
        if billable is not None and billable <= 0:
            billable = None
        if price is None:
            unit_price = self.price_for(kind_name, provider=provider, model=model)
        else:
            unit_price = _number(price, -1.0, minimum=0.0)
            if unit_price < 0:
                unit_price = self.price_for(kind_name, provider=provider, model=model)
        amount: float | None = None
        if kind_name == "video":
            if billable is not None:
                extra["seconds"] = round(billable, 3)
                extra["billableSeconds"] = round(billable, 3)
                amount = billable * unit_price
            elif unit_count:
                fallback = unit_count * self.default_video_seconds()
                extra["billableSeconds"] = round(fallback, 3)
                extra["estimated"] = True
                amount = fallback * unit_price
        else:
            if billable is not None:
                extra["seconds"] = round(billable, 3)
            if unit_count:
                amount = unit_count * unit_price
        if amount is not None:
            extra["unitPrice"] = round(unit_price, 4)
            extra["amountYuan"] = round(amount, 4)
        event = {
            "at": now_iso(),
            "kind": kind_name,
            "provider": str(provider or ""),
            "model": str(model or ""),
            "units": unit_count,
            "episodeId": str(episode_id or ""),
            "sceneId": str(scene_id or ""),
            "label": str(label or "")[:120],
            "metadata": extra,
        }
        with self.lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def _iter_events(self, episode_id: str = "") -> Iterator[dict[str, Any]]:
        if not self.path.exists():
            return
        target = str(episode_id or "")
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if target and str(event.get("episodeId") or "") != target:
                        continue
                    yield event
        except OSError:
            return

    def _collect(self, episode_id: str = "") -> dict[str, Any]:
        prices = self.prices()
        default_video_seconds = self.default_video_seconds()
        totals: dict[str, int] = {}
        by_provider: dict[str, int] = {}
        spend_by_kind: dict[str, float] = {}
        spend_by_provider: dict[str, float] = {}
        seconds_by_kind: dict[str, float] = {}
        attempts_by_target: dict[str, int] = {}
        recent: list[dict[str, Any]] = []
        count = 0
        estimated_events = 0
        video_attempts = 0
        for event in self._iter_events(episode_id):
            bill = bill_event(event, prices, default_video_seconds)
            count += 1
            kind = bill["kind"]
            units = bill["units"]
            provider = bill["provider"] or "unknown"
            totals[kind] = totals.get(kind, 0) + units
            by_provider[provider] = by_provider.get(provider, 0) + units
            spend_by_kind[kind] = spend_by_kind.get(kind, 0.0) + bill["yuan"]
            spend_by_provider[provider] = spend_by_provider.get(provider, 0.0) + bill["yuan"]
            if bill["seconds"] > 0:
                seconds_by_kind[kind] = seconds_by_kind.get(kind, 0.0) + bill["seconds"]
            if bill["estimated"]:
                estimated_events += 1
            if kind == "video":
                attempts = max(1, units)
                video_attempts += attempts
                target = str(event.get("sceneId") or "").strip()
                if target:
                    attempts_by_target[target] = attempts_by_target.get(target, 0) + attempts
            recent.append(event)
        spend_by_kind = {kind: round(value, 4) for kind, value in spend_by_kind.items()}
        spend_by_provider = {key: round(value, 4) for key, value in spend_by_provider.items()}
        total_yuan = round(sum(spend_by_kind.values()), 4)
        rerolls = sum(max(0, value - 1) for value in attempts_by_target.values())
        return {
            "episodeId": str(episode_id or ""),
            "events": count,
            "totals": totals,
            "byProvider": by_provider,
            "pricing": prices,
            "spend": {
                "currency": "CNY",
                "totalYuan": total_yuan,
                "byKind": spend_by_kind,
                "byProvider": spend_by_provider,
            },
            "billable": {
                "videoSeconds": round(seconds_by_kind.get("video", 0.0), 3),
                "byKind": {kind: round(value, 3) for kind, value in seconds_by_kind.items()},
            },
            "estimatedEvents": estimated_events,
            "recent": recent[-20:],
            "videoAttempts": video_attempts,
            "videoRerolls": rerolls,
        }

    def summary(self, episode_id: str = "") -> dict[str, Any]:
        data = self._collect(episode_id)
        return {
            "episodeId": data["episodeId"],
            "events": data["events"],
            "totals": data["totals"],
            "byProvider": data["byProvider"],
            "pricing": data["pricing"],
            "spend": data["spend"],
            "billable": data["billable"],
            "estimatedEvents": data["estimatedEvents"],
            "recent": data["recent"],
        }

    def _usable_seconds(self, episode: dict[str, Any]) -> float:
        """剪辑后可用秒数：优先按实际素材/useWindow/帧距算，没有素材时回退计划时长。"""
        try:
            from . import voice as voice_layer

            playable = voice_layer.scene_play_seconds(episode, self.config)
            total = sum(_number(value, 0.0, minimum=0.0) for value in playable.values())
            if total > 0:
                return round(total, 3)
        except Exception:
            pass
        fallback = 0.0
        for scene in episode.get("scenes") or []:
            if not isinstance(scene, dict) or not scene.get("selected", True) or scene.get("trashed"):
                continue
            fallback += max(0.5, _number(scene.get("duration"), 5.0, minimum=0.0))
        return round(fallback, 3)

    def episode_report(
        self,
        episode: dict[str, Any],
        *,
        usable_seconds: float | None = None,
    ) -> dict[str, Any]:
        """单集成本报告：生成秒数、可用秒数、元/可用秒、每分钟成片、重抽与返工率。"""
        episode_id = str(episode.get("id") or "")
        data = self._collect(episode_id)
        final_seconds = _number(episode.get("finalDuration"), 0.0, minimum=0.0)
        if usable_seconds is not None:
            usable = max(0.0, _number(usable_seconds, 0.0))
        elif final_seconds > 0:
            usable = final_seconds
        else:
            usable = self._usable_seconds(episode)
        usable = round(usable, 3)
        final = round(final_seconds if final_seconds > 0 else usable, 3)
        planned_clips, usable_clips = clip_stats(episode)
        total_yuan = data["spend"]["totalYuan"]
        generated = data["billable"]["videoSeconds"]
        attempts = data["videoAttempts"]
        rerolls = data["videoRerolls"]
        return {
            "episodeId": episode_id,
            "title": str(episode.get("title") or ""),
            "events": data["events"],
            "totals": data["totals"],
            "byProvider": data["byProvider"],
            "pricing": data["pricing"],
            "spend": data["spend"],
            "billable": data["billable"],
            "estimatedEvents": data["estimatedEvents"],
            "generatedSeconds": generated,
            "usableSeconds": usable,
            "finalSeconds": final,
            "yuanPerUsableSecond": round(total_yuan / usable, 4) if usable > 0 else None,
            "yuanPerMinute": round(total_yuan / usable * 60, 2) if usable > 0 else None,
            "usableRatio": round(usable / generated, 4) if generated > 0 else None,
            "video": {
                "attempts": attempts,
                "rerolls": rerolls,
                "reworkRate": round(rerolls / attempts, 4) if attempts > 0 else 0.0,
                "plannedClips": planned_clips,
                "usableClips": usable_clips,
            },
            "recent": data["recent"],
            "generatedAt": now_iso(),
        }
