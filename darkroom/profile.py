"""Physical profile marker.

The only reliable isolation is a separate vault directory.  `--profile` is a
convenience that selects `vault-private` / `vault-delivery` next to the default
vault; an explicit `--vault` always wins.  This module only records which
profile a vault belongs to, so the UI and delivery checks can show it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import Config
from .utils import atomic_write_json, now_iso, read_json

PROFILE_LABELS = {
    "private": "私用 / PRIVATE",
    "delivery": "交付 / DELIVERY",
    "local": "本地 / LOCAL",
}


class ProfileService:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.path = Path(config.vault_dir) / "profile.json"
        raw = read_json(self.path, None)
        requested = str(getattr(config, "profile", "") or "").strip().lower()
        if requested:
            current = requested
        elif isinstance(raw, dict) and raw.get("profile"):
            current = str(raw["profile"]).strip().lower()
        else:
            current = "local"
        if current not in PROFILE_LABELS:
            current = "local"
        self.current = current
        if requested:
            atomic_write_json(
                self.path,
                {"profile": current, "updated": now_iso(), "vault": str(config.vault_dir)},
            )

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.current,
            "label": PROFILE_LABELS.get(self.current, self.current),
            "vault": str(self.config.vault_dir),
            "path": str(self.path),
        }
