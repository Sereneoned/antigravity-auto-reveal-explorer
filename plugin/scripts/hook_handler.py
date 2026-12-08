"""Core lifecycle hook router for Auto-Reveal Explorer."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable

try:
    from .config import get_plugin_data_dir, load_config
    from .explorer_win import get_current_desktop_name, spawn_detached_reveal
    from .grouping import OutputRecord, plan_reveal_targets
    from .path_filter import classify_path_exclusion, normalize_local_path
    from .state_store import StateStore
    from .transcript_scan import (
        EDIT_TOOL_NAMES,
        IMAGE_TOOL_NAMES,
        MUTATING_ACTIVITY_TOOLS,
        WRITE_TOOL_NAMES,
        extract_tool_call_path,
        scan_current_turn_transcript,
    )
except ImportError:
    from config import get_plugin_data_dir, load_config
    from explorer_win import get_current_desktop_name, spawn_detached_reveal
    from grouping import OutputRecord, plan_reveal_targets
    from path_filter import classify_path_exclusion, normalize_local_path
    from state_store import StateStore
    from transcript_scan import (
        EDIT_TOOL_NAMES,
        IMAGE_TOOL_NAMES,
        MUTATING_ACTIVITY_TOOLS,
        WRITE_TOOL_NAMES,
        extract_tool_call_path,
        scan_current_turn_transcript,
    )

RevealDispatcher = Callable[
    [list[dict[str, Any]], bool, bool, str, str, dict[str, Any], Path | None, Path | None], bool
]

_ELIGIBLE_STOP_REASONS = {"", "NO_TOOL_CALL", "TERMINAL_STEP_TYPE"}


def _default_dispatcher(
    groups: list[dict[str, Any]],
    select_files: bool,
    reuse_window: bool,
    window_mode: str,
    window_reuse_policy: str,
    window_size_cfg: dict[str, Any],
    data_dir: Path | None,
    debug_log_path: Path | None,
) -> bool:
    return spawn_detached_reveal(
        groups,
        select_files=select_files,
        reuse_window=reuse_window,
        window_mode=window_mode,
        window_reuse_policy=window_reuse_policy,
        window_size_cfg=window_size_cfg,
        data_dir=data_dir,
        debug_log_path=debug_log_path,
    )


def _is_subagent_payload(payload: dict[str, Any]) -> bool:
    """Best-effort detection of subagent turns (whose hooks shouldn't pop Explorer mid-task)."""
    if payload.get("isSubagent") or payload.get("parentConversationId"):
        return True
    tpath = str(payload.get("transcriptPath") or "").lower()
    if "subagent" in tpath or "browser_sandbox" in tpath:
        return True
    return False


def _ensure_turn_started(
    session: dict[str, Any],
    payload: dict[str, Any],
    now: float,
) -> None:
    """Initialize a fresh turn window if not currently active or if lastUserInput changed."""
    user_input = str(payload.get("lastUserInput") or "")
    input_hash = StateStore.hash_text(user_input) if user_input else ""

    turn_active = bool(session.get("turn_active", False))
    prev_hash = str(session.get("last_user_input_hash") or "")

    # New turn if previous turn ended, or if a distinct user prompt started without prior Stop
    if (not turn_active) or (input_hash and prev_hash and input_hash != prev_hash):
        session["turn_active"] = True
        session["turn_started_at"] = now
        session["had_mutating_activity"] = False
        session["pending_files"] = []
        session["immediate_opened_files"] = []
        if input_hash:
            session["last_user_input_hash"] = input_hash
    else:
        if not session.get("turn_started_at"):
            session["turn_started_at"] = now
        if input_hash and not prev_hash:
            session["last_user_input_hash"] = input_hash


def _record_pending_file(
    session: dict[str, Any],
    abs_path: str,
    source: str,
    now: float,
) -> None:
    pending = session.setdefault("pending_files", [])
    norm_cmp = os.path.normcase(abs_path)
    try:
        mtime = os.path.getmtime(abs_path) if os.path.isfile(abs_path) else now
    except OSError:
        mtime = now

    for item in pending:
        if os.path.normcase(str(item.get("path") or "")) == norm_cmp:
            item["recorded_at"] = now
            item["mtime"] = mtime
            if source == "tool_write":
                item["source"] = source
            return

    pending.append(
        {
            "path": abs_path,
            "source": source,
            "recorded_at": now,
            "mtime": mtime,
        }
    )


def handle_hook_event(
    payload: dict[str, Any],
    *,
    data_dir: Path | None = None,
    dispatcher: RevealDispatcher | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Process one Antigravity hook event and return the JSON stdout response."""
    now = (now_fn or time.time)()
    resolved_data_dir = data_dir or get_plugin_data_dir()
    cfg = load_config(data_dir=resolved_data_dir, ensure_exists=True)
    store = StateStore(data_dir=resolved_data_dir)
    debug = bool(cfg.get("debug_log", False))
    dispatch = dispatcher or _default_dispatcher

    event_name = str(payload.get("hookEventName") or "")
    conv_id = str(payload.get("conversationId") or "default")
    cwd = payload.get("cwd")
    workspace_paths = payload.get("workspacePaths") or []
    artifact_dir = payload.get("artifactDirectoryPath")
    scope = cfg.get("scope") or {}

    if debug:
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        store.log_debug(
            True,
            "hook_received",
            {
                "hookEventName": event_name,
                "conversationId": conv_id,
                "toolName": tc.get("name"),
                "toolArgKeys": list((tc.get("args") or {}).keys()) if isinstance(tc.get("args"), dict) else [],
                "terminationReason": payload.get("terminationReason"),
                "fullyIdle": payload.get("fullyIdle"),
                "transcriptPath": payload.get("transcriptPath"),
                "desktop": get_current_desktop_name(),
                "mode": cfg.get("mode"),
                "enabled": cfg.get("enabled"),
            },
        )

    if not scope.get("include_subagent_turns", False) and _is_subagent_payload(payload):
        store.log_debug(debug, "skip_subagent", {"conversationId": conv_id})
        return {}

    session = store.load_session(conv_id)

    if event_name == "PreInvocation":
        _ensure_turn_started(session, payload, now)
        store.save_session(conv_id, session)
        return {}

    if event_name == "PostToolUse":
        _ensure_turn_started(session, payload, now)
        if payload.get("error"):
            store.save_session(conv_id, session)
            store.log_debug(debug, "skip_tool_error", {"error": str(payload.get("error"))[:200]})
            return {}

        tc = payload.get("toolCall") or {}
        if not isinstance(tc, dict):
            store.save_session(conv_id, session)
            return {}

        tool_name = str(tc.get("name") or "").lower()
        tool_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}

        if tool_name in MUTATING_ACTIVITY_TOOLS:
            session["had_mutating_activity"] = True

        is_write = tool_name in WRITE_TOOL_NAMES or tool_name in IMAGE_TOOL_NAMES
        is_edit = tool_name in EDIT_TOOL_NAMES
        if not (is_write or (is_edit and scope.get("include_edit_file", True))):
            store.save_session(conv_id, session)
            return {}

        raw_path, is_artifact = extract_tool_call_path(tool_name, tool_args)
        if not raw_path:
            store.save_session(conv_id, session)
            return {}

        abs_path = normalize_local_path(raw_path, cwd=cwd, workspace_paths=workspace_paths)
        if not abs_path:
            store.save_session(conv_id, session)
            return {}

        allowed, reason = classify_path_exclusion(
            abs_path,
            cfg,
            artifact_dir=artifact_dir,
            is_artifact_write=is_artifact,
            plugin_data_dir=str(resolved_data_dir),
        )
        if not allowed:
            store.log_debug(debug, "path_excluded", {"path": abs_path, "reason": reason})
            store.save_session(conv_id, session)
            return {}

        src = "tool_write" if is_write else "tool_edit"
        _record_pending_file(session, abs_path, src, now)
        store.save_session(conv_id, session)

        # In immediate mode, reveal right away (with per-folder cooldown)
        if cfg.get("enabled", True) and cfg.get("mode") == "immediate" and os.path.isfile(abs_path):
            folder = os.path.dirname(abs_path)
            cooldown = float(cfg.get("debounce_seconds", 3.0))
            if store.should_allow_immediate_folder(folder, cooldown, now):
                groups = [{"folder": folder, "items": [abs_path]}]
                mf = cfg.get("multi_folder") or {}
                dispatched = dispatch(
                    groups,
                    bool(cfg.get("select_files", True)),
                    bool(mf.get("reuse_explorer_window", True)),
                    str(cfg.get("window_mode", "background_minimized")),
                    str(cfg.get("window_reuse_policy", "single_window")),
                    cfg.get("window_size") or {},
                    resolved_data_dir,
                    store.debug_log_path if debug else None,
                )
                opened_list = session.setdefault("immediate_opened_files", [])
                if os.path.normcase(abs_path) not in {os.path.normcase(x) for x in opened_list}:
                    opened_list.append(abs_path)
                store.save_session(conv_id, session)
                store.append_history(
                    {
                        "ts": now,
                        "conversation_id": conv_id,
                        "trigger": "immediate",
                        "dispatched": dispatched,
                        "targets": groups,
                    }
                )
                store.log_debug(debug, "dispatched_immediate", {"groups": groups})
            else:
                store.log_debug(debug, "debounced_immediate", {"folder": folder, "path": abs_path})

        return {}

    if event_name == "Stop":
        term_reason = str(payload.get("terminationReason") or "")
        turn_started_at = float(session.get("turn_started_at") or 0.0)
        had_mutating = bool(session.get("had_mutating_activity", False))

        # Collect records recorded by PostToolUse during this turn
        candidate_records: list[OutputRecord] = []
        for item in session.get("pending_files") or []:
            p = item.get("path")
            if p:
                candidate_records.append(
                    OutputRecord(
                        path=str(p),
                        source=str(item.get("source") or "tool_write"),
                        recorded_at=float(item.get("recorded_at") or now),
                        mtime=float(item.get("mtime") or 0.0),
                    )
                )

        # Also scan current turn in transcript.jsonl for:
        #   (a) run_command / subagent deliverables linked in the final response
        #   (b) failsafe capture of write_file / edit_file calls
        scanned, _ = scan_current_turn_transcript(
            payload.get("transcriptPath"),
            turn_started_at=turn_started_at,
            had_mutating_activity=had_mutating,
            include_edit_file=bool(scope.get("include_edit_file", True)),
            include_transcript_deliverables=bool(scope.get("include_transcript_deliverables", True)),
            cwd=cwd,
            workspace_paths=workspace_paths,
        )
        for rec, is_artifact in scanned:
            allowed, reason = classify_path_exclusion(
                rec.path,
                cfg,
                artifact_dir=artifact_dir,
                is_artifact_write=is_artifact,
                plugin_data_dir=str(resolved_data_dir),
            )
            if allowed:
                candidate_records.append(rec)
            else:
                store.log_debug(debug, "transcript_path_excluded", {"path": rec.path, "reason": reason})

        targets = plan_reveal_targets(
            candidate_records,
            cfg,
            workspace_paths=workspace_paths,
            require_exists=True,
        )
        target_dicts = [
            {"folder": t.folder, "items": t.items, "collapsed": t.collapsed} for t in targets
        ]

        # Reset turn buffer regardless of whether we open Explorer
        immediate_opened_set = {
            os.path.normcase(os.path.normpath(p))
            for p in (session.get("immediate_opened_files") or [])
        }
        session["turn_active"] = False
        session["pending_files"] = []
        session["immediate_opened_files"] = []
        session["had_mutating_activity"] = False

        if not target_dicts:
            store.save_session(conv_id, session)
            store.log_debug(debug, "stop_no_targets", {"terminationReason": term_reason})
            return {}

        # Always record output files in history even in manual mode (so `open-last` works!)
        mode = str(cfg.get("mode", "on_turn_end"))
        enabled = bool(cfg.get("enabled", True))
        eligible_reason = term_reason in _ELIGIBLE_STOP_REASONS

        targets_to_open = target_dicts
        if mode == "immediate":
            # In immediate mode, only plan and reveal deliverables from folders/files not
            # already revealed in PostToolUse (e.g., .docx/.pdf/.png generated by run_command).
            immediate_opened_folders = {
                os.path.normcase(os.path.dirname(p)) for p in immediate_opened_set
            }
            unopened_records = [
                r
                for r in candidate_records
                if os.path.normcase(os.path.normpath(r.path)) not in immediate_opened_set
                and os.path.normcase(os.path.dirname(os.path.normpath(r.path)))
                not in immediate_opened_folders
            ]
            unopened_planned = plan_reveal_targets(
                unopened_records,
                cfg,
                workspace_paths=workspace_paths,
                require_exists=True,
            )
            targets_to_open = [
                {"folder": t.folder, "items": t.items, "collapsed": t.collapsed}
                for t in unopened_planned
            ]

        signature = StateStore.build_reveal_signature(targets_to_open) if targets_to_open else ""
        duplicate_reveal = bool(signature) and (
            signature == session.get("last_revealed_signature")
            and (now - float(session.get("last_revealed_at") or 0.0)) < 15.0
        )

        should_open = (
            enabled
            and mode in ("on_turn_end", "immediate")
            and eligible_reason
            and bool(targets_to_open)
            and (not duplicate_reveal)
        )
        dispatched = False
        if should_open:
            mf = cfg.get("multi_folder") or {}
            dispatched = dispatch(
                targets_to_open,
                bool(cfg.get("select_files", True)),
                bool(mf.get("reuse_explorer_window", True)),
                str(cfg.get("window_mode", "background_minimized")),
                str(cfg.get("window_reuse_policy", "per_folder")),
                cfg.get("window_size") or {},
                resolved_data_dir,
                store.debug_log_path if debug else None,
            )
            session["last_revealed_signature"] = signature
            session["last_revealed_at"] = now

        store.append_history(
            {
                "ts": now,
                "conversation_id": conv_id,
                "trigger": (
                    ("on_turn_end" if mode == "on_turn_end" else "immediate_stop_deliverables")
                    if should_open
                    else f"recorded_only:{mode}"
                ),
                "termination_reason": term_reason,
                "dispatched": dispatched,
                "targets": targets_to_open if should_open else target_dicts,
            }
        )
        store.save_session(conv_id, session)
        store.log_debug(
            debug,
            "stop_processed",
            {
                "should_open": should_open,
                "dispatched": dispatched,
                "duplicate": duplicate_reveal,
                "targets": target_dicts,
            },
        )
        return {}

    return {}
