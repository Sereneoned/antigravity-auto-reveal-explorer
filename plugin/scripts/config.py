"""Configuration management for Auto-Reveal Explorer."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

PLUGIN_NAME = "auto-reveal-explorer"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    # "on_turn_end" | "immediate" | "manual"
    "mode": "on_turn_end",
    # "background_minimized" | "background_behind" | "foreground"
    "window_mode": "background_minimized",
    # "single_window" | "per_folder"
    "window_reuse_policy": "single_window",
    "window_size": {
        # "uniform_auto" | "fixed" | "system"
        "mode": "uniform_auto",
        "width": 1680,
        "height": 1040,
        "width_ratio": 0.66,
        "height_ratio": 0.68,
    },
    "select_files": True,
    "debounce_seconds": 3.0,
    "scope": {
        "include_artifacts": False,
        "include_brain_scratch": False,
        "include_transcript_deliverables": True,
        "include_edit_file": True,
        "include_subagent_turns": False,
        "exclude_dir_names": [
            ".git",
            ".hg",
            ".svn",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            "node_modules",
            ".venv",
            "venv",
            ".tox",
            ".idea",
        ],
        "exclude_extensions": [
            ".tmp",
            ".temp",
            ".part",
            ".crdownload",
            ".lock",
            ".pyc",
            ".pyo",
            ".swp",
            ".swo",
            ".bak",
            ".log",
        ],
        "exclude_path_patterns": [],
        "include_only_workspaces": [],
    },
    "multi_folder": {
        "max_folders_per_turn": 2,
        # "smart_collapse" | "latest_only" | "open_all"
        "strategy": "smart_collapse",
        "collapse_same_project_subfolders": True,
        "max_selected_items_per_folder": 25,
        "reuse_explorer_window": True,
    },
    "debug_log": False,
}

VALID_MODES = ("on_turn_end", "immediate", "manual")
VALID_WINDOW_MODES = ("background_minimized", "background_behind", "foreground")
VALID_REUSE_POLICIES = ("per_folder", "single_window")
VALID_WINDOW_SIZE_MODES = ("uniform_auto", "fixed", "system")
VALID_STRATEGIES = ("smart_collapse", "latest_only", "open_all")


def get_plugin_data_dir() -> Path:
    """Resolve persistent data directory for the plugin."""
    env_dir = os.environ.get("AUTO_REVEAL_DATA_DIR") or os.environ.get("PLUGIN_DATA")
    if env_dir:
        path = Path(env_dir)
    else:
        path = Path.home() / ".gemini" / "antigravity" / "plugin_data" / PLUGIN_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_config_path(data_dir: Path | None = None) -> Path:
    """Return path to config.json inside PLUGIN_DATA."""
    base = data_dir or get_plugin_data_dir()
    return base / "config.json"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON atomically using a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_config(data_dir: Path | None = None, ensure_exists: bool = True) -> dict[str, Any]:
    """Load config.json merged with defaults; auto-create if missing."""
    cfg_path = get_config_path(data_dir)
    if not cfg_path.exists():
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        if ensure_exists:
            try:
                atomic_write_json(cfg_path, cfg)
            except OSError:
                pass
        return cfg

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raw = {}
    except Exception:
        raw = {}

    merged = _deep_merge(DEFAULT_CONFIG, raw)
    if merged.get("mode") not in VALID_MODES:
        merged["mode"] = DEFAULT_CONFIG["mode"]
    if merged.get("window_mode") not in VALID_WINDOW_MODES:
        merged["window_mode"] = DEFAULT_CONFIG["window_mode"]
    if merged.get("window_reuse_policy") not in VALID_REUSE_POLICIES:
        merged["window_reuse_policy"] = DEFAULT_CONFIG["window_reuse_policy"]
    ws = merged.get("window_size") or {}
    if ws.get("mode") not in VALID_WINDOW_SIZE_MODES:
        ws["mode"] = DEFAULT_CONFIG["window_size"]["mode"]
    mf = merged.get("multi_folder") or {}
    if mf.get("strategy") not in VALID_STRATEGIES:
        mf["strategy"] = DEFAULT_CONFIG["multi_folder"]["strategy"]
    return merged


def save_config(cfg: dict[str, Any], data_dir: Path | None = None) -> Path:
    """Persist config dictionary to config.json."""
    cfg_path = get_config_path(data_dir)
    merged = _deep_merge(DEFAULT_CONFIG, cfg)
    atomic_write_json(cfg_path, merged)
    return cfg_path


def set_config_key(dotted_key: str, value: Any, data_dir: Path | None = None) -> dict[str, Any]:
    """Update a top-level or dotted nested key (e.g. 'scope.include_artifacts')."""
    cfg = load_config(data_dir=data_dir, ensure_exists=True)
    parts = [p for p in dotted_key.split(".") if p]
    if not parts:
        raise ValueError("Empty config key")
    target = cfg
    for part in parts[:-1]:
        if part not in target or not isinstance(target[part], dict):
            target[part] = {}
        target = target[part]
    target[parts[-1]] = value
    save_config(cfg, data_dir=data_dir)
    return cfg
