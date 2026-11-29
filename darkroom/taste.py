"""口味记忆：把「人点过什么 / 改过什么 / 删过什么」变成下一次能用的偏好。

设计前提（2026-11-28 与用户确认）：不要人工审核，要人工参与。
也就是说流水线必须能自己跑完——生成、打分、选片、不达标重来；人只在
看结果时点一下、改一句，这些动作要被记住，让下一轮更接近他的口味。

为什么不用训练模型：
- 一个项目几十个镜头、几百条记录，样本量根本不够训练排序器；
- 但「连续三次删掉『高饱和』」「每次都把眼睛那句加回来」这种规律，
  几条记录就看得出来，而且**可解释、可手改、可清空**。

存储：``<vault>/taste.json``。三类信号：

- ``terms``   用户反复追加的描述 → 加进正向提示词
- ``bans``    用户反复删掉 / 明确否掉的词 → 加进反向约束
- ``styles``  用户实际落地的画风 → 新项目默认画风
- ``picks``   自动选中 vs 人工改选，用来量「AI 离人还有多远」

所有写入都是 best effort：口味文件坏了不该拖住出图。
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .utils import now_iso

# 一条偏好要在多少次记录里出现过，才允许影响提示词。
# 1 次是「手滑」，2 次开始算倾向；阈值调高会让 AI 更保守。
MIN_COUNT = 2
MAX_TERMS = 40
MAX_BANS = 40
# 超过这么久没再出现的偏好，权重按天衰减，避免三个月前的口味一直压在头上。
DECAY_DAYS = 30.0

_SPLIT_RE = re.compile(r"[。；;，,\n]+")
# 这些词太泛，注进提示词只会增加噪音，不适合当「口味词」。
_STOPWORDS = {
    "画面", "镜头", "角色", "人物", "背景", "风格", "画风", "效果", "感觉",
    "不要", "必须", "需要", "可以", "参考", "注意", "保持", "统一",
}
_NEGATIVE_PREFIXES = ("不要", "别", "禁止", "勿", "避免", "去掉", "移除")


def _clean_clause(value: str) -> str:
    text = str(value or "").strip(" \t。；;，,、：:")
    text = re.sub(r"\s+", " ", text)
    return text


def classify_clause(clause: str) -> tuple[str, str]:
    """把一句用户写的话分成 (kind, text)。

    kind: ``term``（要的正向特征）/ ``ban``（点名不要的）/ ``""``（扔掉）。
    只收 2–18 个字的短句：长句多半是整段镜头描述，不是口味。
    """
    text = _clean_clause(clause)
    if not text or len(text) < 2 or len(text) > 18:
        return "", ""
    if re.search(r"\d", text):
        return "", ""
    for prefix in _NEGATIVE_PREFIXES:
        if text.startswith(prefix):
            rest = _clean_clause(text[len(prefix):])
            if 2 <= len(rest) <= 18 and rest not in _STOPWORDS:
                return "ban", rest
            return "", ""
    if text in _STOPWORDS or any(word in text for word in ("参考图", "首帧", "分镜", "提示词")):
        return "", ""
    return "term", text


def extract_clauses(text: Any) -> list[tuple[str, str]]:
    """从一段提示词里切出所有可当口味的短句。"""
    found: list[tuple[str, str]] = []
    for raw in _SPLIT_RE.split(str(text or "")):
        kind, value = classify_clause(raw)
        if kind and value and (kind, value) not in found:
            found.append((kind, value))
    return found


def diff_clauses(before: Any, after: Any) -> tuple[list[str], list[str]]:
    """用户改提示词时，返回 (新增的正向词, 删掉的正向词)。"""
    old = {value for kind, value in extract_clauses(before) if kind == "term"}
    new = {value for kind, value in extract_clauses(after) if kind == "term"}
    return sorted(new - old), sorted(old - new)


class TasteStore:
    """口味档案：一人一库、按项目（季/书）分档。

    存储 ``<vault>/taste.json``（schemaVersion 2）::

        {"schemaVersion": 2,
         "scopes": {"": {...全局...}, "se0001": {...这本书...}}}

    读取是「全局 + 当前作用域」的合并视图：全局学到的是人的底子，
    当前书里学到的是这本书的调子，两者相加。写入只写进当前作用域，
    所以换一本书不会把上一本的口味带过去。
    """

    def __init__(self, config: Any, scope: str = "") -> None:
        self.config = config
        self.path = Path(config.vault_dir) / "taste.json"
        self.lock = threading.RLock()
        self.scope = _scope_key(scope)

    def scoped(self, scope: Any) -> "TasteStore":
        """同一份文件、换一个作用域（同一本书/同一季共用一份）。"""
        return TasteStore(self.config, _scope_key(scope))

    # ------------------------------------------------------------------
    # storage
    # ------------------------------------------------------------------
    @staticmethod
    def _empty_bucket() -> dict[str, Any]:
        return {
            "terms": {},
            "bans": {},
            "styles": {},
            "feedback": {"like": 0, "dislike": 0},
            "picks": {"auto": 0, "human": 0, "override": 0},
            "events": 0,
            "updated": "",
        }

    def _raw(self) -> dict[str, Any]:
        raw: Any = None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("scopes"), dict):
            data = raw
        elif isinstance(raw, dict) and any(key in raw for key in ("terms", "bans", "styles")):
            # v1 平铺 → 迁移成「全局档」，老数据不丢
            data = {"schemaVersion": 2, "scopes": {"": raw}}
        else:
            data = {"schemaVersion": 2, "scopes": {}}
        data.setdefault("scopes", {})
        if not isinstance(data["scopes"].get(""), dict):
            data["scopes"][""] = self._empty_bucket()
        return data

    def _save_raw(self, raw: dict[str, Any]) -> None:
        raw["schemaVersion"] = 2
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    def _scope_bucket(self, raw: dict[str, Any], scope: Any = None, create: bool = True) -> dict[str, Any]:
        """scope=None 表示「当前作用域」；显式传 "" 表示全局档。"""
        scopes = raw.setdefault("scopes", {})
        key = self.scope if scope is None else _scope_key(scope)
        if create:
            bucket = scopes.get(key)
            if not isinstance(bucket, dict):
                bucket = self._empty_bucket()
                scopes[key] = bucket
            return bucket
        bucket = scopes.get(key)
        return bucket if isinstance(bucket, dict) else {}

    def load(self) -> dict[str, Any]:
        """全局 + 当前作用域的合并视图（只读用途）。"""
        raw = self._raw()
        merged = self._empty_bucket()
        for key in dict.fromkeys(("", self.scope)):
            bucket = raw["scopes"].get(key)
            if not isinstance(bucket, dict):
                continue
            for name in ("terms", "bans", "styles"):
                for term, row in (bucket.get(name) or {}).items():
                    if not isinstance(row, dict):
                        continue
                    prev = merged[name].get(term) or {"count": 0, "last": ""}
                    merged[name][term] = {
                        "count": int(prev.get("count") or 0) + int(row.get("count") or 0),
                        "last": max(str(prev.get("last") or ""), str(row.get("last") or "")),
                    }
            for name in ("feedback", "picks"):
                for item, value in (bucket.get(name) or {}).items():
                    merged[name][item] = int(merged[name].get(item) or 0) + int(value or 0)
            merged["events"] += int(bucket.get("events") or 0)
            merged["updated"] = max(merged["updated"], str(bucket.get("updated") or ""))
        return merged

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        """把整份视图写回当前作用域（兼容旧调用；日常写入走 record_*）。"""
        with self.lock:
            raw = self._raw()
            bucket = self._scope_bucket(raw)
            for key in ("terms", "bans", "styles", "feedback", "picks"):
                if key in data:
                    bucket[key] = data[key]
            bucket["events"] = int(data.get("events") or 0)
            bucket["updated"] = now_iso()
            self._save_raw(raw)
            return data

    def _mutate(self, apply: Any) -> None:
        with self.lock:
            raw = self._raw()
            bucket = self._scope_bucket(raw)
            apply(bucket)
            bucket["updated"] = now_iso()
            self._save_raw(raw)

    # ------------------------------------------------------------------
    # recording
    # ------------------------------------------------------------------
    def _bump(self, bucket: dict[str, Any], key: str, delta: int = 1) -> None:
        value = str(key or "").strip()
        if not value:
            return
        row = bucket.get(value)
        if not isinstance(row, dict):
            row = {"count": 0, "last": now_iso()}
        row["count"] = int(row.get("count") or 0) + int(delta)
        row["last"] = now_iso()
        if row["count"] <= 0:
            bucket.pop(value, None)
        else:
            bucket[value] = row

    def record_terms(self, added: Iterable[str] = (), removed: Iterable[str] = ()) -> None:
        """记一次提示词改动：加进来的算正向，删掉的算负向。"""
        def apply(bucket: dict[str, Any]) -> None:
            for term in added:
                for kind, value in extract_clauses(term):
                    self._bump(bucket["terms"] if kind == "term" else bucket["bans"], value)
            for term in removed:
                for kind, value in extract_clauses(term):
                    target = bucket["terms"] if kind == "term" else bucket["bans"]
                    self._bump(target, value, delta=-1)
            bucket["events"] = int(bucket.get("events") or 0) + 1

        self._mutate(apply)

    def record_style(self, style_key: str) -> None:
        def apply(bucket: dict[str, Any]) -> None:
            self._bump(bucket["styles"], style_key)

        self._mutate(apply)

    def record_feedback(
        self,
        verdict: str,
        *,
        reasons: Iterable[str] = (),
        style_key: str = "",
        note: str = "",
    ) -> None:
        """一次「👍/👎」的微反馈。

        - 👍：这个画风更对味（记 style 权重）；
        - 👎：把点到的原因变成反向词（同一个原因点两次才生效，抗手滑）；
        - ``note`` 只进日志，不直接当词用，避免把一句话当咒语反复念。
        """
        verdict = str(verdict or "").strip().lower()

        def apply(bucket: dict[str, Any]) -> None:
            feedback = bucket.get("feedback") if isinstance(bucket.get("feedback"), dict) else {}
            if verdict in {"like", "good", "up"}:
                feedback["like"] = int(feedback.get("like") or 0) + 1
                if style_key:
                    self._bump(bucket["styles"], style_key)
            elif verdict in {"dislike", "bad", "down"}:
                feedback["dislike"] = int(feedback.get("dislike") or 0) + 1
                for reason in reasons:
                    _kind, value = classify_clause(f"不要{reason}")
                    if value:
                        self._bump(bucket["bans"], value)
            else:
                return
            bucket["feedback"] = feedback
            bucket["events"] = int(bucket.get("events") or 0) + 1

        self._mutate(apply)

    def record_pick(self, *, source: str, override: bool = False) -> None:
        """记一次选帧：source=auto/human，override=True 表示人工推翻了自动选择。"""
        def apply(bucket: dict[str, Any]) -> None:
            picks = bucket.get("picks") if isinstance(bucket.get("picks"), dict) else {}
            key = "auto" if str(source) == "auto" else "human"
            picks[key] = int(picks.get(key) or 0) + 1
            if override:
                picks["override"] = int(picks.get("override") or 0) + 1
            bucket["picks"] = picks

        self._mutate(apply)

    # ------------------------------------------------------------------
    # reading
    # ------------------------------------------------------------------
    @staticmethod
    def _weight(row: dict[str, Any]) -> float:
        count = float(row.get("count") or 0)
        if count <= 0:
            return 0.0
        last = str(row.get("last") or "")
        try:
            days = (datetime.now().astimezone() - datetime.fromisoformat(last)).days
        except ValueError:
            days = 0
        return count * (0.5 ** (max(0, days) / DECAY_DAYS))

    def ranked(self, bucket: str, limit: int = 6, minimum: float = MIN_COUNT) -> list[tuple[str, float]]:
        data = self.load()
        rows = data.get(bucket) if isinstance(data.get(bucket), dict) else {}
        scored = [
            (name, self._weight(row))
            for name, row in rows.items()
            if isinstance(row, dict) and self._weight(row) >= minimum
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:limit]

    def prompt_hint(self, limit: int = 3) -> str:
        """正向偏好：拼成一句可直接塞进提示词的短串（没有偏好就返回空串）。"""
        terms = [name for name, _ in self.ranked("terms", limit=limit)]
        return "、".join(terms)

    def negative_hint(self, limit: int = 6) -> str:
        """负向偏好：用户点名不要的东西。"""
        terms = [name for name, _ in self.ranked("bans", limit=limit)]
        return "、".join(terms)

    def style_bias(self) -> str:
        styles = self.ranked("styles", limit=1, minimum=1)
        return styles[0][0] if styles else ""

    def clear(self) -> dict[str, Any]:
        """清空当前作用域；作用域为空时清空全局档（不动别的书）。"""
        with self.lock:
            raw = self._raw()
            raw["scopes"].pop(self.scope, None)
            self._save_raw(raw)
            return self.load()

    def summary(self) -> dict[str, Any]:
        """给 UI / API 的口味概览。"""
        data = self.load()
        picks = data.get("picks") if isinstance(data.get("picks"), dict) else {}
        human = int(picks.get("human") or 0)
        override = int(picks.get("override") or 0)
        return {
            "scope": self.scope,
            "updated": str(data.get("updated") or ""),
            "events": int(data.get("events") or 0),
            "terms": [{"term": name, "weight": round(weight, 2)} for name, weight in self.ranked("terms", limit=20, minimum=1)],
            "bans": [{"term": name, "weight": round(weight, 2)} for name, weight in self.ranked("bans", limit=20, minimum=1)],
            "styles": [{"styleKey": name, "weight": round(weight, 2)} for name, weight in self.ranked("styles", limit=10, minimum=1)],
            "styleBias": self.style_bias(),
            "picks": picks,
            "feedback": dict(data.get("feedback") or {}),
            # 自动选片与人工选择的吻合率：越高说明流水线越像这个人。
            "agreementRate": round((human - override) / human, 3) if human else None,
            "promptHint": self.prompt_hint(),
            "negativeHint": self.negative_hint(),
        }


def _scope_key(value: Any) -> str:
    """作用域只保留字母数字：季 id（se0001）或显式 tasteScope 都吃。"""
    text = re.sub(r"[^A-Za-z0-9_-]", "", str(value or "").strip())
    return text[:60]
