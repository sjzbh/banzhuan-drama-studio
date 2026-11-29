"""P5 local cost ledger: count paid image/video/text calls, no prices."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from .config import Config
from .utils import now_iso


class CostService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.path = Path(config.vault_dir) / "costs" / "ledger.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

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
    ) -> dict[str, Any]:
        event = {
            "at": now_iso(),
            "kind": str(kind or "other"),
            "provider": str(provider or ""),
            "model": str(model or ""),
            "units": max(0, int(units or 0)),
            "episodeId": str(episode_id or ""),
            "sceneId": str(scene_id or ""),
            "label": str(label or "")[:120],
            "metadata": metadata or {},
        }
        with self.lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def summary(self, episode_id: str = "") -> dict[str, Any]:
        totals: dict[str, int] = {}
        by_provider: dict[str, int] = {}
        recent: list[dict[str, Any]] = []
        count = 0
        if self.path.exists():
            with self.path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if episode_id and str(event.get("episodeId") or "") != episode_id:
                        continue
                    count += 1
                    kind = str(event.get("kind") or "other")
                    units = int(event.get("units") or 0)
                    totals[kind] = totals.get(kind, 0) + units
                    provider = str(event.get("provider") or "unknown")
                    by_provider[provider] = by_provider.get(provider, 0) + units
                    recent.append(event)
        return {
            "episodeId": episode_id,
            "events": count,
            "totals": totals,
            "byProvider": by_provider,
            "recent": recent[-20:],
        }
