"""局面账本（提示词包 S0/S4）：每场记一行，决定这一场的动作幅度。

一行账本：

    场次 / 地点 / 在场 / 谁占上风 / 已完成 / 还悬着 / 性质 / 上一场衔接

「性质」决定动作幅度：争夺=80%，收尾=30%，戏弄=20%（提示词包原表）；
交代=40%、转折=60% 是本项目补的默认值。

存储位置：``episode["situationLedger"] = {"entries": [...], "updated": ...}``。
一行账本从 ``beatIndex`` 起生效，直到下一行账本开始——也就是「一场」可以覆盖
多个连续的事件 beat。导演 / 拆镜 / 剧本化（S4）/ 审镜（S6）的提示词会自动带上
当前 beat 生效的那一行；没有账本时提示词与原来一致。
"""

from __future__ import annotations

from typing import Any

from .utils import now_iso, split_list

NATURES = ("争夺", "收尾", "戏弄", "交代", "转折")
NATURE_AMPLITUDE = {
    "争夺": 80,
    "收尾": 30,
    "戏弄": 20,
    "交代": 40,
    "转折": 60,
}

_TEXT_LIMIT = 240


def _text(value: Any, limit: int = _TEXT_LIMIT) -> str:
    if isinstance(value, (list, tuple, set)):
        value = "、".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()[:limit]


def _first(raw: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = raw.get(key)
        if value not in (None, ""):
            return value
    return None


def normalize_entry(raw: Any) -> dict[str, Any]:
    """校验并规范化一行局面账本；缺必填项或性质非法时抛 ValueError。"""
    if not isinstance(raw, dict):
        raise ValueError("局面账本条目必须是对象")
    raw_beat = _first(raw, "beatIndex", "beat", "beat_start", "节拍")
    if isinstance(raw_beat, (list, tuple)):
        raw_beat = raw_beat[0] if raw_beat else None
    try:
        beat_index = int(raw_beat)
    except (TypeError, ValueError) as exc:
        raise ValueError("局面账本缺少有效的 beatIndex（这一行从第几拍开始生效）") from exc
    if beat_index < 1:
        raise ValueError("beatIndex 必须 ≥ 1")

    location = _text(_first(raw, "location", "地点"))
    present = split_list(_first(raw, "present", "cast", "在场"))
    ahead = _text(_first(raw, "ahead", "advantage", "谁占上风"))
    done = _text(_first(raw, "done", "已完成"))
    pending = _text(_first(raw, "pending", "还悬着"))
    nature = _text(_first(raw, "nature", "性质"), 20)
    label = _text(_first(raw, "sceneNo", "scene", "场次"), 40) or f"#{beat_index}"
    link_prev = _text(_first(raw, "linkPrev", "link", "上一场衔接"))

    missing = [
        name
        for name, value in (
            ("location", location),
            ("present", present),
            ("ahead", ahead),
            ("done", done),
            ("pending", pending),
            ("nature", nature),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"局面账本缺少必填字段：{', '.join(missing)}")
    if nature not in NATURES:
        raise ValueError(f"性质必须是 {' / '.join(NATURES)} 之一")

    return {
        "beatIndex": beat_index,
        "sceneNo": label,
        "location": location,
        "present": present,
        "ahead": ahead,
        "done": done,
        "pending": pending,
        "nature": nature,
        "linkPrev": link_prev,
    }


def normalize_ledger(raw: Any) -> list[dict[str, Any]]:
    """接受条目列表或 {"entries": [...]}；按 beatIndex 排序，重复 beatIndex 报错。"""
    if isinstance(raw, dict):
        raw = raw.get("entries")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError("局面账本必须是条目列表")
    entries: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in raw:
        entry = normalize_entry(item)
        if entry["beatIndex"] in seen:
            raise ValueError(f"局面账本节拍 #{entry['beatIndex']} 重复")
        seen.add(entry["beatIndex"])
        entries.append(entry)
    entries.sort(key=lambda item: item["beatIndex"])
    return entries


def entries_of(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """从 episode 里宽松读出账本；手工改坏的条目跳过，不影响提示词生成。"""
    ledger = episode.get("situationLedger") if isinstance(episode, dict) else None
    raw = ledger.get("entries") if isinstance(ledger, dict) else ledger
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in raw:
        try:
            entry = normalize_entry(item)
        except ValueError:
            continue
        if entry["beatIndex"] in seen:
            continue
        seen.add(entry["beatIndex"])
        entries.append(entry)
    entries.sort(key=lambda item: item["beatIndex"])
    return entries


def entry_for_beat(entries: list[dict[str, Any]], beat_index: int) -> dict[str, Any] | None:
    """当前 beat 生效的账本行：beatIndex <= 当前拍的最后一行。"""
    try:
        index = int(beat_index)
    except (TypeError, ValueError):
        return None
    current = None
    for entry in entries:
        if int(entry.get("beatIndex") or 0) <= index:
            current = entry
        else:
            break
    return current


def amplitude_for(entry: dict[str, Any] | None) -> int | None:
    if not entry:
        return None
    return NATURE_AMPLITUDE.get(str(entry.get("nature") or ""))


def prompt_block(entry: dict[str, Any] | None) -> str:
    """账本行 → 提示词块；没有账本返回空串。"""
    if not entry:
        return ""
    amplitude = amplitude_for(entry)
    table = " / ".join(f"{name} {NATURE_AMPLITUDE[name]}%" for name in NATURES)
    lines = [
        "本场局面账本（必须遵守，动作幅度按性质定）：",
        f"场次：{entry.get('sceneNo')}｜地点：{entry.get('location')}｜在场：{'、'.join(entry.get('present') or [])}",
        f"谁占上风：{entry.get('ahead')}｜已完成：{entry.get('done')}｜还悬着：{entry.get('pending')}",
        f"性质：{entry.get('nature')} → 动作幅度默认 {amplitude}%（{table}）",
    ]
    if entry.get("linkPrev"):
        lines.append(f"上一场衔接：{entry.get('linkPrev')}")
    return "\n".join(lines)


def prompt_for_beat(episode: dict[str, Any], beat_index: int) -> str:
    entry = entry_for_beat(entries_of(episode), beat_index)
    return prompt_block(entry)


class SituationMixin:
    """局面账本的读写服务（EpisodeService 混入）。"""

    def situation_ledger(self, episode_id: str, beat: Any = None) -> dict[str, Any]:
        with self.lock:
            episode = self._load(episode_id)
            entries = entries_of(episode)
        data: dict[str, Any] = {"entries": entries}
        if beat not in (None, ""):
            try:
                index = int(beat)
            except (TypeError, ValueError) as exc:
                raise ValueError("节拍编号无效") from exc
            entry = entry_for_beat(entries, index)
            data["beat"] = index
            data["entry"] = entry
            data["prompt"] = prompt_block(entry)
        return data

    def set_situation_ledger(self, episode_id: str, raw: Any) -> dict[str, Any]:
        entries = normalize_ledger(raw)
        with self.lock:
            episode = self._load(episode_id)
            self._store_situation_ledger(episode, entries)
            self._save(episode)
            return self._public(episode)

    def upsert_situation_entry(self, episode_id: str, data: Any) -> dict[str, Any]:
        entry = normalize_entry(data)
        with self.lock:
            episode = self._load(episode_id)
            entries = [
                item for item in entries_of(episode) if item["beatIndex"] != entry["beatIndex"]
            ]
            entries.append(entry)
            entries.sort(key=lambda item: item["beatIndex"])
            self._store_situation_ledger(episode, entries)
            self._save(episode)
            return self._public(episode)

    def delete_situation_entry(self, episode_id: str, beat_index: Any) -> dict[str, Any]:
        try:
            index = int(beat_index)
        except (TypeError, ValueError) as exc:
            raise ValueError("节拍编号无效") from exc
        with self.lock:
            episode = self._load(episode_id)
            entries = entries_of(episode)
            kept = [item for item in entries if item["beatIndex"] != index]
            if len(kept) == len(entries):
                raise ValueError("该节拍没有局面账本记录")
            self._store_situation_ledger(episode, kept)
            self._save(episode)
            return self._public(episode)

    @staticmethod
    def _store_situation_ledger(episode: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        if entries:
            episode["situationLedger"] = {"entries": entries, "updated": now_iso()}
        else:
            episode.pop("situationLedger", None)
