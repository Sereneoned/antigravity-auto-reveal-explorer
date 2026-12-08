"""User-facing CLI for configuring and controlling Auto-Reveal Explorer."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from config import (  # noqa: E402
    DEFAULT_CONFIG,
    VALID_MODES,
    VALID_REUSE_POLICIES,
    VALID_STRATEGIES,
    VALID_WINDOW_MODES,
    VALID_WINDOW_SIZE_MODES,
    get_config_path,
    get_plugin_data_dir,
    load_config,
    save_config,
    set_config_key,
)
from explorer_win import (  # noqa: E402
    get_current_desktop_name,
    normalize_open_explorer_windows,
    repair_explorer_default_size,
    reveal_batch,
    reveal_target,
)
from path_filter import normalize_local_path  # noqa: E402
from state_store import StateStore  # noqa: E402


def _parse_typed_value(raw: str) -> Any:
    s = raw.strip()
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null" or low == "none":
        return None
    try:
        return json.loads(s)
    except Exception:
        return s


def _fmt_ts(ts: float) -> str:
    if not ts:
        return "-"
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def cmd_status(args: argparse.Namespace) -> int:
    data_dir = get_plugin_data_dir()
    cfg = load_config(data_dir=data_dir, ensure_exists=True)
    cfg_path = get_config_path(data_dir)
    store = StateStore(data_dir)
    recent = store.read_history(limit=5)
    out = {
        "enabled": cfg.get("enabled"),
        "mode": cfg.get("mode"),
        "window_mode": cfg.get("window_mode"),
        "window_reuse_policy": cfg.get("window_reuse_policy"),
        "window_size": cfg.get("window_size"),
        "select_files": cfg.get("select_files"),
        "debounce_seconds": cfg.get("debounce_seconds"),
        "scope": cfg.get("scope"),
        "multi_folder": cfg.get("multi_folder"),
        "debug_log": cfg.get("debug_log"),
        "config_path": str(cfg_path),
        "data_dir": str(data_dir),
        "recent_count": len(recent),
        "latest_targets": recent[0].get("targets", []) if recent else [],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_enable(args: argparse.Namespace) -> int:
    cfg = set_config_key("enabled", True)
    print(f"Auto-Reveal Explorer enabled (mode={cfg['mode']}).")
    return 0


def cmd_disable(args: argparse.Namespace) -> int:
    set_config_key("enabled", False)
    print("Auto-Reveal Explorer paused (enabled=false). Output history will still be recorded.")
    return 0


def cmd_mode(args: argparse.Namespace) -> int:
    if args.value not in VALID_MODES:
        print(f"Invalid mode: {args.value}. Choose from: {', '.join(VALID_MODES)}", file=sys.stderr)
        return 2
    cfg = set_config_key("mode", args.value)
    if args.value != "manual" and not cfg.get("enabled"):
        cfg = set_config_key("enabled", True)
    print(f"Mode updated to '{cfg['mode']}' (enabled={cfg['enabled']}).")
    return 0


def cmd_window_mode(args: argparse.Namespace) -> int:
    if args.value not in VALID_WINDOW_MODES:
        print(
            f"Invalid window_mode: {args.value}. Choose from: {', '.join(VALID_WINDOW_MODES)}",
            file=sys.stderr,
        )
        return 2
    cfg = set_config_key("window_mode", args.value)
    print(f"Window mode updated to '{cfg['window_mode']}'.")
    return 0


def cmd_reuse_policy(args: argparse.Namespace) -> int:
    if args.value not in VALID_REUSE_POLICIES:
        print(
            f"Invalid window_reuse_policy: {args.value}. Choose from: {', '.join(VALID_REUSE_POLICIES)}",
            file=sys.stderr,
        )
        return 2
    cfg = set_config_key("window_reuse_policy", args.value)
    print(f"Window reuse policy updated to '{cfg['window_reuse_policy']}'.")
    return 0


def cmd_repair_explorer_size(args: argparse.Namespace) -> int:
    cfg = load_config(ensure_exists=True)
    res = repair_explorer_default_size(cfg.get("window_size") or {})
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_normalize_windows(args: argparse.Namespace) -> int:
    cfg = load_config(ensure_exists=True)
    res = normalize_open_explorer_windows(cfg.get("window_size") or {})
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_set(args: argparse.Namespace) -> int:
    val = _parse_typed_value(args.value)
    if args.key == "mode" and val not in VALID_MODES:
        print(f"Invalid mode: {val}. Choose from: {', '.join(VALID_MODES)}", file=sys.stderr)
        return 2
    if args.key == "window_mode" and val not in VALID_WINDOW_MODES:
        print(
            f"Invalid window_mode: {val}. Choose from: {', '.join(VALID_WINDOW_MODES)}",
            file=sys.stderr,
        )
        return 2
    if args.key == "window_reuse_policy" and val not in VALID_REUSE_POLICIES:
        print(
            f"Invalid window_reuse_policy: {val}. Choose from: {', '.join(VALID_REUSE_POLICIES)}",
            file=sys.stderr,
        )
        return 2
    if args.key == "window_size.mode" and val not in VALID_WINDOW_SIZE_MODES:
        print(
            f"Invalid window_size.mode: {val}. Choose from: {', '.join(VALID_WINDOW_SIZE_MODES)}",
            file=sys.stderr,
        )
        return 2
    if args.key == "multi_folder.strategy" and val not in VALID_STRATEGIES:
        print(
            f"Invalid strategy: {val}. Choose from: {', '.join(VALID_STRATEGIES)}", file=sys.stderr
        )
        return 2
    cfg = set_config_key(args.key, val)
    print(json.dumps({"updated": args.key, "value": val, "config": cfg}, ensure_ascii=False, indent=2))
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    path = save_config(DEFAULT_CONFIG)
    print(f"Configuration reset to defaults at: {path}")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    raw = args.path
    norm = normalize_local_path(raw)
    if not norm or not os.path.exists(norm):
        print(f"Path not found: {raw}", file=sys.stderr)
        return 1

    data_dir = get_plugin_data_dir()
    cfg = load_config(data_dir=data_dir, ensure_exists=True)
    reuse = bool((cfg.get("multi_folder") or {}).get("reuse_explorer_window", True))
    wmode = args.window_mode or str(cfg.get("window_mode", "background_minimized"))
    rpol = str(cfg.get("window_reuse_policy", "single_window"))
    wsize = cfg.get("window_size") or {}

    if os.path.isdir(norm):
        res = reveal_target(
            norm,
            [],
            select_files=False,
            reuse_window=reuse,
            window_mode=wmode,
            window_reuse_policy=rpol,
            window_size_cfg=wsize,
            data_dir=data_dir,
            dry_run=args.dry_run,
        )
    else:
        parent = os.path.dirname(norm)
        res = reveal_target(
            parent,
            [norm],
            select_files=not args.folder_only,
            reuse_window=reuse,
            window_mode=wmode,
            window_reuse_policy=rpol,
            window_size_cfg=wsize,
            data_dir=data_dir,
            dry_run=args.dry_run,
        )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_open_last(args: argparse.Namespace) -> int:
    data_dir = get_plugin_data_dir()
    cfg = load_config(data_dir=data_dir, ensure_exists=True)
    store = StateStore(data_dir)
    entries = store.read_history(limit=20)
    chosen = None
    for entry in entries:
        targets = entry.get("targets") or []
        valid_targets = [t for t in targets if t.get("folder") and os.path.isdir(t["folder"])]
        if valid_targets:
            chosen = valid_targets
            break
    if not chosen:
        print("No previously recorded output folders found.", file=sys.stderr)
        return 1

    reuse = bool((cfg.get("multi_folder") or {}).get("reuse_explorer_window", True))
    wmode = args.window_mode or str(cfg.get("window_mode", "background_minimized"))
    rpol = str(cfg.get("window_reuse_policy", "single_window"))
    wsize = cfg.get("window_size") or {}
    results = reveal_batch(
        chosen,
        select_files=bool(cfg.get("select_files", True)),
        reuse_window=reuse,
        window_mode=wmode,
        window_reuse_policy=rpol,
        window_size_cfg=wsize,
        data_dir=data_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r.get("ok") for r in results) else 1


def cmd_open_config(args: argparse.Namespace) -> int:
    data_dir = get_plugin_data_dir()
    load_config(data_dir=data_dir, ensure_exists=True)
    cfg_path = get_config_path(data_dir)
    res = reveal_target(str(cfg_path.parent), [str(cfg_path)], select_files=True, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_history(args: argparse.Namespace) -> int:
    store = StateStore(get_plugin_data_dir())
    entries = store.read_history(limit=args.limit)
    if args.json:
        print(json.dumps(entries, ensure_ascii=False, indent=2))
        return 0
    if not entries:
        print("No history entries yet.")
        return 0
    for idx, entry in enumerate(entries, 1):
        ts_s = _fmt_ts(float(entry.get("ts") or 0))
        trig = entry.get("trigger", "")
        disp = "opened" if entry.get("dispatched") else "recorded"
        print(f"[{idx}] {ts_s} ({trig}, {disp})")
        for t in entry.get("targets") or []:
            folder = t.get("folder", "")
            items = [os.path.basename(i) for i in (t.get("items") or [])]
            suffix = f"  -> select: {', '.join(items)}" if items else ""
            print(f"    {folder}{suffix}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    plugin_root = Path(__file__).resolve().parent.parent
    data_dir = get_plugin_data_dir()
    cfg_path = get_config_path(data_dir)
    cfg = load_config(data_dir=data_dir, ensure_exists=True)

    checks: dict[str, Any] = {
        "os_is_windows": os.name == "nt",
        "current_desktop": get_current_desktop_name(),
        "python_executable": sys.executable,
        "pythonw_exists": Path(sys.executable).with_name("pythonw.exe").is_file(),
        "plugin_root": str(plugin_root),
        "plugin_json_exists": (plugin_root / "plugin.json").is_file(),
        "hooks_json_exists": (plugin_root / "hooks.json").is_file(),
        "data_dir": str(data_dir),
        "config_path": str(cfg_path),
        "config_loaded": isinstance(cfg, dict),
        "enabled": cfg.get("enabled"),
        "mode": cfg.get("mode"),
        "window_mode": cfg.get("window_mode"),
        "window_reuse_policy": cfg.get("window_reuse_policy"),
        "window_size": cfg.get("window_size"),
    }

    # Validate hooks.json JSON syntax
    hooks_file = plugin_root / "hooks.json"
    if hooks_file.is_file():
        try:
            hooks_obj = json.loads(hooks_file.read_text(encoding="utf-8"))
            checks["hooks_json_valid"] = isinstance(hooks_obj, dict) and len(hooks_obj) > 0
        except Exception as exc:
            checks["hooks_json_valid"] = False
            checks["hooks_json_error"] = str(exc)

    # Check Shell32 API presence (no window opened)
    if os.name == "nt":
        import ctypes

        try:
            shell32 = ctypes.WinDLL("shell32")
            checks["shell32_api_ready"] = all(
                hasattr(shell32, fn)
                for fn in ("SHParseDisplayName", "ILFindLastID", "SHOpenFolderAndSelectItems", "ShellExecuteW")
            )
        except Exception as exc:
            checks["shell32_api_ready"] = False
            checks["shell32_error"] = str(exc)

    print(json.dumps(checks, ensure_ascii=False, indent=2))
    ok = (
        checks.get("os_is_windows")
        and checks.get("plugin_json_exists")
        and checks.get("hooks_json_valid")
        and checks.get("shell32_api_ready", False)
    )
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="auto-reveal-explorer",
        description="Control and configure Antigravity Auto-Reveal Explorer plugin.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show current configuration and latest revealed files")
    sub.add_parser("enable", help="Enable automatic Explorer reveal")
    sub.add_parser("disable", help="Pause automatic Explorer reveal (history still recorded)")

    p_mode = sub.add_parser("mode", help="Switch trigger mode")
    p_mode.add_argument("value", choices=VALID_MODES, help="on_turn_end | immediate | manual")

    p_wmode = sub.add_parser("window-mode", help="Switch Explorer window behavior")
    p_wmode.add_argument(
        "value",
        choices=VALID_WINDOW_MODES,
        help="background_minimized | background_behind | foreground",
    )

    p_rpol = sub.add_parser("reuse-policy", help="Switch multi-folder window reuse policy")
    p_rpol.add_argument(
        "value",
        choices=VALID_REUSE_POLICIES,
        help="per_folder | single_window",
    )

    sub.add_parser("repair-explorer-size", help="Repair Windows Explorer default ShellBag window size")
    sub.add_parser(
        "normalize-windows",
        help="Normalize rcNormalPosition of all currently minimized Explorer windows (Default desktop)",
    )

    p_set = sub.add_parser("set", help="Set any dotted config key (e.g. scope.include_artifacts true)")
    p_set.add_argument("key")
    p_set.add_argument("value")

    sub.add_parser("reset", help="Reset config.json to defaults")

    p_open = sub.add_parser("open", help="Open a file or folder in Windows File Explorer now")
    p_open.add_argument("path")
    p_open.add_argument("--folder-only", action="store_true", help="Open parent folder without selecting file")
    p_open.add_argument("--window-mode", choices=VALID_WINDOW_MODES, default=None)
    p_open.add_argument("--dry-run", action="store_true")

    p_last = sub.add_parser("open-last", help="Re-open the most recently outputted folder(s)")
    p_last.add_argument("--window-mode", choices=VALID_WINDOW_MODES, default=None)
    p_last.add_argument("--dry-run", action="store_true")

    p_cfg = sub.add_parser("open-config", help="Reveal config.json in File Explorer")
    p_cfg.add_argument("--dry-run", action="store_true")

    p_hist = sub.add_parser("history", help="Show recently recorded/revealed output folders")
    p_hist.add_argument("--limit", type=int, default=10)
    p_hist.add_argument("--json", action="store_true")

    sub.add_parser("doctor", help="Verify installation, hooks.json, config, and Shell32 API")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "status": cmd_status,
        "enable": cmd_enable,
        "disable": cmd_disable,
        "mode": cmd_mode,
        "window-mode": cmd_window_mode,
        "reuse-policy": cmd_reuse_policy,
        "repair-explorer-size": cmd_repair_explorer_size,
        "normalize-windows": cmd_normalize_windows,
        "set": cmd_set,
        "reset": cmd_reset,
        "open": cmd_open,
        "open-last": cmd_open_last,
        "open-config": cmd_open_config,
        "history": cmd_history,
        "doctor": cmd_doctor,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
