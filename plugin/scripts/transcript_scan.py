"""Fast current-turn transcript scanner for tool writes and fresh script deliverables."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

try:
    from .grouping import OutputRecord
    from .path_filter import normalize_local_path, unwrap_arg_string
except ImportError:
    from grouping import OutputRecord
    from path_filter import normalize_local_path, unwrap_arg_string

WRITE_TOOL_NAMES = {
    "write_file",
    "write_to_file",
    "create_file",
}

EDIT_TOOL_NAMES = {
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "patch_file",
}

IMAGE_TOOL_NAMES = {
    "generate_image",
}

MUTATING_ACTIVITY_TOOLS = (
    WRITE_TOOL_NAMES
    | EDIT_TOOL_NAMES
    | IMAGE_TOOL_NAMES
    | {
        "run_command",
        "invoke_subagent",
        "call_mcp_tool",
        "run_workflow",
    }
)

PATH_ARG_KEYS = (
    "Path",
    "path",
    "TargetFile",
    "target_file",
    "FilePath",
    "file_path",
    "OutputPath",
    "output_path",
    "DestinationPath",
    "destination_path",
)

# Matches markdown/bare file:///... URIs (stops at whitespace, ), ], >, ", ')
_FILE_URI_RE = re.compile(r"file:///[^\s\)\]\>\"'`]+", re.IGNORECASE)

# Matches explicit Windows absolute paths like C:\Users\...\report.docx or D:/out/fig.png
_WIN_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/\\])([A-Za-z]:[\\/][^\r\n\t\"'`<>|*?\[\]\(\)]+\.[A-Za-z0-9]{1,8})(?=$|[\s\"'`<>|,\)\]\};:，。；、！？])"
)


def extract_tool_call_path(tool_name: str, args: dict[str, Any] | None) -> tuple[str | None, bool]:
    """Extract (raw_path, is_artifact_write) from a file-writing tool's arguments."""
    if not isinstance(args, dict):
        return None, False
    is_artifact = bool(args.get("ArtifactMetadata") or args.get("artifactMetadata"))
    for key in PATH_ARG_KEYS:
        if key in args:
            val = unwrap_arg_string(args.get(key))
            if val:
                return val, is_artifact
    return None, is_artifact


def _choose_transcript_file(transcript_path: str) -> Path | None:
    """Prefer sibling transcript_full.jsonl when available and at least as fresh."""
    p = Path(transcript_path)
    full_p = p.with_name("transcript_full.jsonl")
    if full_p.is_file():
        if not p.is_file():
            return full_p
        try:
            if full_p.stat().st_mtime >= p.stat().st_mtime - 1.0:
                return full_p
        except OSError:
            return full_p
    if p.is_file():
        return p
    return None


def _read_tail_entries(path: Path, max_bytes: int = 2 * 1024 * 1024) -> list[dict[str, Any]]:
    """Read JSONL entries from the tail of the transcript (up to max_bytes)."""
    try:
        size = path.stat().st_size
    except OSError:
        return []

    try:
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                # Discard partial first line
                f.readline()
            raw_bytes = f.read()
    except OSError:
        return []

    entries: list[dict[str, Any]] = []
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                entries.append(obj)
        except Exception:
            continue
    return entries


def _slice_current_turn(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return entries strictly after the last USER_INPUT step."""
    last_user_idx = -1
    for idx, entry in enumerate(entries):
        etype = str(entry.get("type") or "").upper()
        src = str(entry.get("source") or "").upper()
        if etype == "USER_INPUT" or src == "USER":
            last_user_idx = idx
    if last_user_idx >= 0:
        return entries[last_user_idx + 1 :]
    return entries


def extract_paths_from_text(
    text: str,
    *,
    cwd: str | None = None,
    workspace_paths: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Extract candidate (normalized_path, source_kind) pairs from assistant markdown text."""
    results: list[tuple[str, str]] = []
    seen: set[str] = set()

    for m in _FILE_URI_RE.finditer(text):
        raw = m.group(0).rstrip(".,;:!?")
        norm = normalize_local_path(raw, cwd=cwd, workspace_paths=workspace_paths)
        if norm:
            key = os.path.normcase(norm)
            if key not in seen:
                seen.add(key)
                results.append((norm, "transcript_link"))

    for m in _WIN_PATH_RE.finditer(text):
        raw = m.group(1).rstrip(".,;:!?")
        norm = normalize_local_path(raw, cwd=cwd, workspace_paths=workspace_paths)
        if norm:
            key = os.path.normcase(norm)
            if key not in seen:
                seen.add(key)
                results.append((norm, "transcript_path"))

    return results


def scan_current_turn_transcript(
    transcript_path: str | None,
    *,
    turn_started_at: float,
    had_mutating_activity: bool,
    include_edit_file: bool,
    include_transcript_deliverables: bool,
    cwd: str | None = None,
    workspace_paths: list[str] | None = None,
) -> tuple[list[tuple[OutputRecord, bool]], bool]:
    """Scan the current turn in transcript.jsonl.

    Returns:
        (records_with_artifact_flag, observed_mutating_activity)
    """
    if not transcript_path:
        return [], had_mutating_activity

    tfile = _choose_transcript_file(transcript_path)
    if not tfile:
        return [], had_mutating_activity

    entries = _read_tail_entries(tfile)
    if not entries:
        return [], had_mutating_activity

    turn_entries = _slice_current_turn(entries)
    observed_mutating = bool(had_mutating_activity)
    results: list[tuple[OutputRecord, bool]] = []
    text_blobs: list[str] = []

    for entry in turn_entries:
        etype = str(entry.get("type") or "").upper()
        if etype != "PLANNER_RESPONSE":
            continue

        tool_calls = entry.get("tool_calls") or []
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                tname = str(tc.get("name") or "").lower()
                if tname in MUTATING_ACTIVITY_TOOLS:
                    observed_mutating = True

                is_write = tname in WRITE_TOOL_NAMES or tname in IMAGE_TOOL_NAMES
                is_edit = tname in EDIT_TOOL_NAMES
                if is_write or (is_edit and include_edit_file):
                    raw_path, is_artifact = extract_tool_call_path(tname, tc.get("args"))
                    if raw_path:
                        norm = normalize_local_path(raw_path, cwd=cwd, workspace_paths=workspace_paths)
                        if norm and os.path.isfile(norm):
                            try:
                                mtime = os.path.getmtime(norm)
                            except OSError:
                                mtime = 0.0
                            results.append(
                                (
                                    OutputRecord(
                                        path=norm,
                                        source="tool_write" if is_write else "tool_edit",
                                        recorded_at=mtime,
                                        mtime=mtime,
                                    ),
                                    is_artifact,
                                )
                            )

        content = entry.get("content")
        if isinstance(content, str) and content.strip():
            text_blobs.append(content)

    # Extract freshly created/modified deliverables mentioned in assistant response
    # ONLY if mutating/command activity occurred in this turn and file mtime is fresh!
    if include_transcript_deliverables and observed_mutating and text_blobs:
        fresh_threshold = (turn_started_at - 0.5) if turn_started_at > 0 else 0.0
        combined_text = "\n".join(text_blobs[-3:])
        for norm, src_kind in extract_paths_from_text(
            combined_text, cwd=cwd, workspace_paths=workspace_paths
        ):
            if not os.path.isfile(norm):
                continue
            try:
                mtime = os.path.getmtime(norm)
            except OSError:
                continue
            if fresh_threshold <= 0.0 or mtime >= fresh_threshold:
                results.append(
                    (
                        OutputRecord(
                            path=norm,
                            source=src_kind,
                            recorded_at=mtime,
                            mtime=mtime,
                        ),
                        False,
                    )
                )

    return results, observed_mutating
