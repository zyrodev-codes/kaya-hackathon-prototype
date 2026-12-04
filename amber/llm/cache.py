"""Response cache (AMBER_LLM_CACHE=off|read|readwrite) so demos, tests and evals are repeatable and free-tier quota lasts."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_CACHE_DIR = "data/llm_cache"


def prompt_hash(provider: str, model: str, system: str, user: str, schema_text: str = "", temperature: float = 0.0) -> str:
    blob = json.dumps(
        {"provider": provider, "model": model, "system": system, "user": user, "schema": schema_text, "temperature": temperature},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ResponseCache:
    def __init__(self, mode: str = "off", directory: Optional[str] = None):
        self.mode = mode if mode in ("off", "read", "readwrite") else "off"
        self.directory = Path(directory or os.getenv("AMBER_LLM_CACHE_DIR", DEFAULT_CACHE_DIR))

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if self.mode not in ("read", "readwrite"):
            return None
        path = self._path(key)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, entry: Dict[str, Any]) -> None:
        if self.mode != "readwrite":
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self._path(key).with_suffix(".tmp")
        tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._path(key))
