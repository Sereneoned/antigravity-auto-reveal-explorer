"""Multi-folder grouping, prioritization, and smart common-root collapse."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Extensions users typically consider primary deliverables (reports, images, archives, media).
DELIVERABLE_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".pptx",
    ".ppt",
    ".csv",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".gif",
    ".bmp",
    ".mp4",
    ".webm",
    ".mov",
    ".mp3",
    ".wav",
    ".zip",
    ".7z",
    ".tar",
    ".gz",
    ".html",
    ".htm",
    ".exe",
    ".msi",
    ".apk",
    ".step",
    ".stp",
    ".stl",
    ".dxf",
    ".dwg",
}


@dataclass
class OutputRecord:
    path: str
    source: str = "tool_write"  # "tool_write" | "tool_edit" | "transcript_link" | "transcript_path"
    recorded_at: float = 0.0
    mtime: float = 0.0


@dataclass
class RevealTarget:
    folder: str
    items: list[str] = field(default_factory=list)
    priority: float = 0.0
    collapsed: bool = False


def _norm_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_meaningful_common_root(candidate: str, workspace_paths: list[str] | None = None) -> bool:
    """Return True if candidate is a specific project/data directory (not C:\\ or Home or scratch root)."""
    norm = os.path.normpath(os.path.abspath(candidate))
    p = Path(norm)

    # Never collapse to drive root like C:\ or D:\
    if p.parent == p:
        return False

    # If it matches or sits inside an active workspace root, it's meaningful
    for ws in workspace_paths or []:
        if not ws:
            continue
        ws_norm = os.path.normpath(os.path.abspath(ws))
        if _norm_key(norm) == _norm_key(ws_norm):
            return True

    home = Path.home()
    agy_root = home / ".gemini" / "antigravity"
    too_broad = {
        _norm_key(str(home)),
        _norm_key(str(home.parent)),  # C:\Users
        _norm_key(str(home / ".gemini")),
        _norm_key(str(agy_root)),
        _norm_key(str(agy_root / "scratch")),
        _norm_key(str(agy_root / "brain")),
    }
    if _norm_key(norm) in too_broad:
        return False

    # Require at least 2 path levels below drive root (e.g. C:\Projects\MyApp, not C:\Users)
    # Exception: user explicitly works in a 1-level folder like D:\MyProject -> parts ('D:\\', 'MyProject')
    # Reject generic OS top folders on C:\
    if len(p.parts) <= 2:
        generic_top = {"users", "windows", "program files", "program files (x86)", "programdata"}
        if len(p.parts) == 2 and p.parts[1].lower() in generic_top:
            return False

    return True


def _record_priority(rec: OutputRecord) -> float:
    ext = os.path.splitext(rec.path)[1].lower()
    score = 0.0
    if ext in DELIVERABLE_EXTENSIONS:
        score += 30.0
    if rec.source == "transcript_link":
        score += 20.0
    elif rec.source == "tool_write":
        score += 10.0
    elif rec.source == "tool_edit":
        score += 5.0
    # Add small tie-breaker from recency
    ts = max(rec.mtime, rec.recorded_at)
    score += (ts % 100000.0) / 100000.0
    return score


def plan_reveal_targets(
    records: list[OutputRecord],
    cfg: dict[str, Any],
    *,
    workspace_paths: list[str] | None = None,
    require_exists: bool = True,
) -> list[RevealTarget]:
    """Deduplicate, group by parent folder, and apply multi-folder collapse strategy."""
    mf = cfg.get("multi_folder") or {}
    max_folders = max(1, int(mf.get("max_folders_per_turn", 2)))
    strategy = str(mf.get("strategy", "smart_collapse"))
    collapse_same_project = bool(mf.get("collapse_same_project_subfolders", True))
    max_items = max(1, int(mf.get("max_selected_items_per_folder", 25)))

    # 1. Deduplicate files while preserving best source/mtime
    by_file: dict[str, OutputRecord] = {}
    for rec in records:
        norm = os.path.normpath(os.path.abspath(rec.path))
        if require_exists and not os.path.isfile(norm):
            continue
        mtime = rec.mtime
        if mtime <= 0 and os.path.isfile(norm):
            try:
                mtime = os.path.getmtime(norm)
            except OSError:
                mtime = 0.0
        key = _norm_key(norm)
        cand = OutputRecord(
            path=norm,
            source=rec.source,
            recorded_at=rec.recorded_at,
            mtime=mtime,
        )
        if key not in by_file:
            by_file[key] = cand
        else:
            prev = by_file[key]
            # Keep higher-priority source and latest timestamp
            if _record_priority(cand) >= _record_priority(prev):
                by_file[key] = OutputRecord(
                    path=norm,
                    source=cand.source,
                    recorded_at=max(prev.recorded_at, cand.recorded_at),
                    mtime=max(prev.mtime, cand.mtime),
                )

    if not by_file:
        return []

    # 2. Group by parent directory
    grouped: dict[str, list[OutputRecord]] = {}
    folder_canonical: dict[str, str] = {}
    for rec in by_file.values():
        parent = os.path.dirname(rec.path)
        pkey = _norm_key(parent)
        folder_canonical.setdefault(pkey, parent)
        grouped.setdefault(pkey, []).append(rec)

    targets: list[RevealTarget] = []
    for pkey, recs in grouped.items():
        recs_sorted = sorted(recs, key=_record_priority, reverse=True)
        items = [r.path for r in recs_sorted[:max_items]]
        top_prio = max(_record_priority(r) for r in recs_sorted)
        targets.append(
            RevealTarget(
                folder=folder_canonical[pkey],
                items=items,
                priority=top_prio,
                collapsed=False,
            )
        )

    targets.sort(key=lambda t: t.priority, reverse=True)

    if len(targets) == 1:
        return targets

    def _try_collapse_common_root(target_list: list[RevealTarget]) -> RevealTarget | None:
        all_folders = [t.folder for t in target_list]
        try:
            common_root = os.path.commonpath(all_folders)
        except ValueError:
            return None
        if not common_root or not _is_meaningful_common_root(
            common_root, workspace_paths=workspace_paths
        ):
            return None
        # Ensure collapse stays close to the touched folders (at most 2 directory levels up)
        # so sibling folders like task/src + task/scripts collapse to task/, while distant
        # sibling projects under a broad folder do not collapse unexpectedly.
        for f in all_folders:
            try:
                rel_parts = Path(os.path.relpath(f, common_root)).parts
            except ValueError:
                return None
            if len(rel_parts) > 3 and len(target_list) <= max_folders:
                return None

        child_map: dict[str, str] = {}
        child_prio: dict[str, float] = {}
        for rec in by_file.values():
            try:
                rel = os.path.relpath(rec.path, common_root)
            except ValueError:
                continue
            first_seg = Path(rel).parts[0] if Path(rel).parts else ""
            if not first_seg or first_seg in (".", ".."):
                continue
            direct_child = os.path.join(common_root, first_seg)
            if require_exists and not os.path.exists(direct_child):
                continue
            ckey = _norm_key(direct_child)
            child_map.setdefault(ckey, direct_child)
            child_prio[ckey] = max(child_prio.get(ckey, -1.0), _record_priority(rec))

        ordered_children = [
            child_map[k]
            for k in sorted(child_map.keys(), key=lambda x: child_prio[x], reverse=True)[:max_items]
        ]
        return RevealTarget(
            folder=common_root,
            items=ordered_children,
            priority=target_list[0].priority,
            collapsed=True,
        )

    # Even when len(targets) <= max_folders (e.g. 2 subfolders like proj/src + proj/scripts),
    # collapse sibling subfolders of the SAME project into 1 window when enabled.
    if strategy == "smart_collapse" and collapse_same_project:
        collapsed_one = _try_collapse_common_root(targets)
        if collapsed_one is not None:
            return [collapsed_one]

    if len(targets) <= max_folders:
        return targets

    if strategy == "open_all":
        # Safety cap to prevent spawning dozens of Explorer windows
        return targets[:10]

    if strategy == "latest_only":
        return targets[:1]

    # Default: "smart_collapse" fallback for > max_folders
    collapsed_root = _try_collapse_common_root(targets)
    if collapsed_root is not None:
        return [collapsed_root]

    # Unrelated roots (e.g., Desktop + D:\Exports): open top max_folders groups
    return targets[:max_folders]
