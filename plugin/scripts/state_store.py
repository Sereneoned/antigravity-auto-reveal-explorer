"""Per-conversation state store, folder cooldowns, history log, and debug tracing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

try:
    from .config import atomic_write_json, get_plugin_data_dir
except ImportError:
    from config import atomic_write_json, get_plugin_data_dir

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_conv_id(conversation_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", (conversation_id or "default").strip())
    return cleaned[:96] or "default"


class StateStore:
    """Manages per-conversation turn tracking and global reveal history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or get_plugin_data_dir()
        self.sessions_dir = self.data_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.cooldown_path = self.data_dir / "folder_cooldowns.json"
        self.history_path = self.data_dir / "history.jsonl"
        self.debug_log_path = self.data_dir / "debug.log"

    def _session_path(self, conversation_id: str) -> Path:
        return self.sessions_dir / f"{_safe_conv_id(conversation_id)}.json"

    def load_session(self, conversation_id: str) -> dict[str, Any]:
        p = self._session_path(conversation_id)
        if not p.exists():
            return self._blank_session(conversation_id)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return self._blank_session(conversation_id)

    def _blank_session(self, conversation_id: str) -> dict[str, Any]:
        return {
            "conversation_id": conversation_id,
            "turn_active": False,
            "turn_started_at": 0.0,
            "last_user_input_hash": "",
            "had_mutating_activity": False,
            "pending_files": [],
            "last_revealed_signature": "",
            "last_revealed_at": 0.0,
            "updated_at": time.time(),
        }

    def save_session(self, conversation_id: str, session: dict[str, Any]) -> None:
        session["updated_at"] = time.time()
        try:
            atomic_write_json(self._session_path(conversation_id), session)
        except OSError:
            pass

    @staticmethod
    def hash_text(text: str) -> str:
        return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()[:16]

    @staticmethod
    def build_reveal_signature(targets: list[dict[str, Any]]) -> str:
        """Compute stable signature over target folders, items, and file mtimes."""
        parts: list[str] = []
        for t in targets:
            folder = os.path.normcase(os.path.normpath(t["folder"]))
            items = sorted(os.path.normcase(os.path.normpath(i)) for i in (t.get("items") or []))
            item_stamps: list[str] = []
            for it in items:
                try:
                    mt = int(os.path.getmtime(it) * 10)
                except OSError:
                    mt = 0
                item_stamps.append(f"{it}@{mt}")
            parts.append(f"{folder}=[{','.join(item_stamps)}]")
        raw = "|".join(sorted(parts))
        return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:24]

    def should_allow_immediate_folder(self, folder: str, cooldown_seconds: float, now: float) -> bool:
        """Check and update per-folder cooldown timestamp for immediate mode."""
        if cooldown_seconds <= 0:
            return True
        key = os.path.normcase(os.path.normpath(os.path.abspath(folder)))
        data: dict[str, float] = {}
        if self.cooldown_path.exists():
            try:
                raw = json.loads(self.cooldown_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = {str(k): float(v) for k, v in raw.items()}
            except Exception:
                data = {}

        # Prune stale entries older than 1 hour
        cutoff = now - 3600.0
        data = {k: v for k, v in data.items() if v >= cutoff}

        last_ts = data.get(key, 0.0)
        if now - last_ts < cooldown_seconds:
            return False

        data[key] = now
        try:
            atomic_write_json(self.cooldown_path, data)
        except OSError:
            pass
        return True

    def append_history(self, record: dict[str, Any]) -> None:
        """Append a reveal event to history.jsonl and trim if overly large."""
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with open(self.history_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            # Keep history bounded (~500 lines)
            if self.history_path.stat().st_size > 512 * 1024:
                lines = self.history_path.read_text(encoding="utf-8", errors="replace").splitlines()
                trimmed = "\n".join(lines[-300:]) + "\n"
                self.history_path.write_text(trimmed, encoding="utf-8", newline="\n")
        except OSError:
            pass

    def read_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """Read the latest reveal history records (newest first)."""
        if not self.history_path.exists():
            return []
        try:
            lines = self.history_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        entries: list[dict[str, Any]] = []
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    entries.append(obj)
                    if len(entries) >= limit:
                        break
            except Exception:
                continue
        return entries

    def log_debug(self, enabled: bool, event: str, details: dict[str, Any]) -> None:
        if not enabled:
            return
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            row = {"ts": round(time.time(), 3), "event": event, **details}
            with open(self.debug_log_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass
