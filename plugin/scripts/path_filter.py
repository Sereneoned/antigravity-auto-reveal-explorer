"""Path normalization, URI decoding, and output scope filtering."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

# Common Antigravity internal directories that should never trigger auto-reveal.
_INTERNAL_AGY_SUBDIRS = (
    "conversations",
    "log",
    "logs",
    "cache",
    "crashes",
    "daemon",
    "annotations",
    "chapter_titles",
    "persistent_terminals",
    "presence",
    "plugin_data",
    "sidecar_data",
    "mcp",
)

_WINDOWS_DRIVE_RE = re.compile(r"^/[A-Za-z]:")


def unwrap_arg_string(value: Any) -> str | None:
    """Extract a clean string path from a hook/transcript tool argument value."""
    if value is None:
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        # Transcripts sometimes store JSON-encoded strings like '"C:\\foo\\bar.py"'
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                decoded = json.loads(s)
                if isinstance(decoded, str):
                    s = decoded.strip()
            except Exception:
                s = s.strip('"').strip()
        return s or None
    return None


def file_uri_to_path(uri: str) -> str | None:
    """Convert a file:/// URI (with optional #L10-L20 fragment) into a local path."""
    raw = uri.strip().strip("<>\"'")
    if not raw.lower().startswith("file://"):
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "file":
        return None

    # Handle UNC paths like file://server/share/file.txt
    if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
        path_part = unquote(parsed.path).replace("/", "\\")
        return f"\\\\{parsed.netloc}{path_part}"

    path_part = unquote(parsed.path)
    if _WINDOWS_DRIVE_RE.match(path_part):
        path_part = path_part[1:]
    if os.name == "nt":
        path_part = path_part.replace("/", "\\")
    return path_part or None


def normalize_local_path(
    raw_path: str,
    cwd: str | None = None,
    workspace_paths: list[str] | None = None,
) -> str | None:
    """Normalize a raw path or file:// URI into a clean absolute local path."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    s = raw_path.strip().strip("\"'`")
    if not s:
        return None

    if s.lower().startswith("file://"):
        converted = file_uri_to_path(s)
        if not converted:
            return None
        s = converted

    # Strip trailing :line or #Lline markers if present (avoid stripping Windows drive C:\)
    if "#" in s:
        base, frag = s.rsplit("#", 1)
        if re.fullmatch(r"L\d+(?:-L?\d+)?", frag, re.IGNORECASE):
            s = base

    s = os.path.expandvars(os.path.expanduser(s))

    if not os.path.isabs(s):
        base_dir = cwd or (workspace_paths[0] if workspace_paths else None)
        if base_dir:
            s = os.path.join(base_dir, s)
        else:
            s = os.path.abspath(s)

    try:
        norm = os.path.normpath(os.path.abspath(s))
    except Exception:
        return None
    return norm


def _norm_cmp(path_str: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path_str)))


def is_subpath(child: str, parent: str) -> bool:
    """Return True if child is equal to or strictly inside parent."""
    try:
        c = _norm_cmp(child)
        p = _norm_cmp(parent)
        return os.path.commonpath([c, p]) == p
    except ValueError:
        # Different drives on Windows
        return False


def get_antigravity_root() -> str:
    return os.path.normpath(str(Path.home() / ".gemini" / "antigravity"))


def classify_path_exclusion(
    abs_path: str,
    cfg: dict[str, Any],
    *,
    artifact_dir: str | None = None,
    is_artifact_write: bool = False,
    plugin_data_dir: str | None = None,
) -> tuple[bool, str]:
    """Return (allowed, reason) according to scope filters.

    Note: `~/.gemini/antigravity/scratch/<project>/...` is treated as a normal
    user workspace directory (ALLOWED), whereas `~/.gemini/antigravity/brain/<id>/...`
    contains internal artifacts, `.system_generated` logs, and throwaway brain scratch
    (EXCLUDED by default unless explicitly enabled in config).
    """
    scope = cfg.get("scope") or {}
    norm = os.path.normpath(os.path.abspath(abs_path))
    norm_cmp = os.path.normcase(norm)

    # 1. Always exclude our own plugin data directory
    if plugin_data_dir and is_subpath(norm, plugin_data_dir):
        return False, "plugin_data_self"

    agy_root = get_antigravity_root()
    brain_root = os.path.join(agy_root, "brain")

    # 2. Always exclude .system_generated logs & internal Antigravity dirs
    parts_lower = [p.lower() for p in Path(norm).parts]
    if ".system_generated" in parts_lower:
        return False, "system_generated"

    for sub in _INTERNAL_AGY_SUBDIRS:
        if is_subpath(norm, os.path.join(agy_root, sub)):
            return False, f"antigravity_internal:{sub}"

    # 3. Handle brain/<conv-id>/ artifacts and brain/<conv-id>/scratch/
    in_brain = is_subpath(norm, brain_root) or (
        bool(artifact_dir) and is_subpath(norm, artifact_dir)
    )
    if in_brain or is_artifact_write:
        # Check if inside brain/<conv-id>/scratch/
        rel_brain_parts: list[str] = []
        if artifact_dir and is_subpath(norm, artifact_dir):
            try:
                rel_brain_parts = [p.lower() for p in Path(os.path.relpath(norm, artifact_dir)).parts]
            except ValueError:
                rel_brain_parts = []
        elif is_subpath(norm, brain_root):
            try:
                rel_parts = [p.lower() for p in Path(os.path.relpath(norm, brain_root)).parts]
                # brain/<conv_id>/scratch/...
                rel_brain_parts = rel_parts[1:] if len(rel_parts) > 1 else []
            except ValueError:
                rel_brain_parts = []

        if rel_brain_parts and rel_brain_parts[0] == "scratch":
            if not scope.get("include_brain_scratch", False):
                return False, "brain_scratch"
        else:
            if not scope.get("include_artifacts", False):
                return False, "brain_artifact"

    # 4. Exclude OS temp directory
    temp_dirs = {tempfile.gettempdir()}
    for env_k in ("TEMP", "TMP"):
        v = os.environ.get(env_k)
        if v:
            temp_dirs.add(v)
    for td in temp_dirs:
        if td and is_subpath(norm, td):
            return False, "os_temp"

    # 5. Exclude configured directory names
    exclude_dirs = {str(d).lower() for d in (scope.get("exclude_dir_names") or [])}
    # Check parent directory segments only (not drive or filename)
    parent_parts_lower = [p.lower() for p in Path(norm).parent.parts]
    for seg in parent_parts_lower:
        if seg in exclude_dirs:
            return False, f"exclude_dir:{seg}"

    # 6. Exclude configured file extensions & temp filename prefixes
    fname = os.path.basename(norm)
    fname_lower = fname.lower()
    if fname_lower.startswith("~$") or fname_lower.startswith(".~"):
        return False, "temp_lock_prefix"
    ext = os.path.splitext(fname_lower)[1]
    exclude_exts = {str(e).lower() for e in (scope.get("exclude_extensions") or [])}
    if ext and ext in exclude_exts:
        return False, f"exclude_ext:{ext}"

    # 7. Exclude user glob patterns
    slash_path = norm.replace("\\", "/")
    for pat in scope.get("exclude_path_patterns") or []:
        pat_s = str(pat).replace("\\", "/")
        if fnmatch.fnmatch(slash_path.lower(), pat_s.lower()) or fnmatch.fnmatch(
            fname_lower, pat_s.lower()
        ):
            return False, f"exclude_pattern:{pat}"

    # 8. Optional workspace allowlist
    allow_roots = [str(r) for r in (scope.get("include_only_workspaces") or []) if str(r).strip()]
    if allow_roots:
        if not any(is_subpath(norm, os.path.expandvars(os.path.expanduser(r))) for r in allow_roots):
            return False, "outside_allowed_workspaces"

    _ = norm_cmp  # clarity
    return True, "ok"
