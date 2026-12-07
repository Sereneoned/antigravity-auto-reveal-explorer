"""Windows File Explorer revealer supporting silent background and foreground modes.

Default `window_mode="background_minimized"` opens folders silently in the background
(minimized to the taskbar without popping onto the desktop or stealing focus), reuses
existing Explorer windows via Shell.Application COM, and multi-selects outputted files.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

COINIT_APARTMENTTHREADED = 0x2
SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6
SW_SHOWMINNOACTIVE = 7

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008

# PowerShell STA snippet that uses built-in Windows Shell.Application COM (zero external deps)
# to find an Explorer window/tab matching `folder` and silently select 1..N items inside it.
_PS_SHELL_SELECT_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$raw = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($env:AUTO_REVEAL_COM_PAYLOAD))
$req = $raw | ConvertFrom-Json
$target = [System.IO.Path]::GetFullPath([string]$req.folder)
if ($target.Length -gt 3) { $target = $target.TrimEnd('\') }
$targetKey = $target.ToLowerInvariant()
$names = @($req.names)
$waitMs = [int]$req.wait_ms
$deadline = [DateTime]::UtcNow.AddMilliseconds($waitMs)
$shell = New-Object -ComObject Shell.Application

function Match-Window($sh, $key) {
    foreach ($w in $sh.Windows()) {
        try {
            $url = [string]$w.LocationURL
            if (-not $url -or -not $url.StartsWith('file://', [System.StringComparison]::OrdinalIgnoreCase)) {
                continue
            }
            $lp = ([System.Uri]::new($url)).LocalPath
            if ($lp.Length -gt 3) { $lp = $lp.TrimEnd('\') }
            if ($lp.ToLowerInvariant() -eq $key) {
                return $w
            }
        } catch {}
    }
    return $null
}

$win = $null
do {
    $win = Match-Window $shell $targetKey
    if ($null -ne $win) {
        try {
            if ($null -ne $win.Document -and $null -ne $win.Document.Folder) {
                break
            }
        } catch {}
        $win = $null
    }
    if ($waitMs -le 0 -or [DateTime]::UtcNow -ge $deadline) { break }
    Start-Sleep -Milliseconds 60
} while ($true)

if ($null -eq $win) {
    Write-Output '{"found":false,"hwnd":0,"selected":0}'
    exit 0
}

$selected = 0
if ($names.Count -gt 0) {
    $doc = $win.Document
    $folderObj = $doc.Folder
    $foundItems = New-Object System.Collections.ArrayList
    # Wait briefly if Explorer's folder view hasn't indexed a brand-new file yet
    $itemDeadline = [DateTime]::UtcNow.AddMilliseconds(450)
    do {
        $foundItems.Clear()
        foreach ($n in $names) {
            try {
                $fi = $folderObj.ParseName([string]$n)
                if ($null -ne $fi) { [void]$foundItems.Add($fi) }
            } catch {}
        }
        if ($foundItems.Count -ge $names.Count -or [DateTime]::UtcNow -ge $itemDeadline) { break }
        Start-Sleep -Milliseconds 75
    } while ($true)

    for ($i = 0; $i -lt $foundItems.Count; $i++) {
        try {
            # 13 = SVSI_SELECT (1) | SVSI_DESELECTOTHERS (4) | SVSI_ENSUREVISIBLE (8)
            # 1  = SVSI_SELECT (multi-select additional items without activating the window)
            $flags = if ($i -eq 0) { 13 } else { 1 }
            $doc.SelectItem($foundItems[$i], $flags)
            $selected++
        } catch {}
    }
}

$hwndVal = 0
try { $hwndVal = [int64]$win.HWND } catch {}
Write-Output ("{`"found`":true,`"hwnd`":$hwndVal,`"selected`":$selected}")
""".strip()


def _is_windows() -> bool:
    return os.name == "nt" and sys.platform == "win32"


def get_current_desktop_name() -> str:
    """Return the current Windows desktop name (e.g. 'Default' vs 'exebox-...')."""
    if not _is_windows():
        return ""
    try:
        user32 = ctypes.WinDLL("user32")
        kernel32 = ctypes.WinDLL("kernel32")
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = ctypes.c_void_p
        user32.GetUserObjectInformationW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not hdesk:
            return ""
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value
    except Exception:
        pass
    return ""


def _direct_child_names(folder: str, items: list[str]) -> list[str]:
    folder_norm = os.path.normpath(os.path.abspath(folder))
    folder_cmp = os.path.normcase(folder_norm)
    names: list[str] = []
    seen: set[str] = set()
    for item in items:
        item_norm = os.path.normpath(os.path.abspath(item))
        if not os.path.exists(item_norm):
            continue
        if os.path.normcase(os.path.dirname(item_norm)) != folder_cmp:
            continue
        name = os.path.basename(item_norm)
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def _setup_user32():
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindowAsync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindowAsync.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    return user32


def _get_window_class(user32, hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    n = user32.GetClassNameW(ctypes.c_void_p(hwnd), buf, 128)
    return buf.value if n > 0 else ""


def _is_explorer_hwnd(user32, hwnd: int) -> bool:
    return _get_window_class(user32, hwnd) == "CabinetWClass"


def _snapshot_explorer_windows(user32) -> dict[int, bool]:
    """Return {hwnd: is_iconic} for all top-level CabinetWClass Explorer windows."""
    result: dict[int, bool] = {}
    wnd_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _lparam):
        if hwnd:
            hval = int(hwnd)
            if _get_window_class(user32, hval) == "CabinetWClass":
                result[hval] = bool(user32.IsIconic(ctypes.c_void_p(hval)))
        return True

    user32.EnumWindows(wnd_proc_type(cb), 0)
    return result


class _SilentExplorerGuard:
    """Fast 10ms Win32 guard keeping newly opened/activated Explorer windows in the background."""

    def __init__(self, window_mode: str, max_seconds: float = 3.5) -> None:
        self.window_mode = window_mode
        self.max_seconds = max_seconds
        self.user32 = _setup_user32()
        self.prev_fg = int(self.user32.GetForegroundWindow() or 0)
        self.prev_fg_is_explorer = _is_explorer_hwnd(self.user32, self.prev_fg)
        self.before_explorer = _snapshot_explorer_windows(self.user32)
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def enforce_hwnd(self, hwnd: int) -> None:
        if not hwnd or not self.user32.IsWindow(ctypes.c_void_p(hwnd)):
            return
        cur_fg = int(self.user32.GetForegroundWindow() or 0)
        if self.window_mode == "background_minimized":
            if not self.user32.IsIconic(ctypes.c_void_p(hwnd)):
                cmd = SW_MINIMIZE if cur_fg == hwnd else SW_SHOWMINNOACTIVE
                self.user32.ShowWindowAsync(ctypes.c_void_p(hwnd), cmd)
        elif self.window_mode == "background_behind":
            if (
                self.prev_fg
                and self.prev_fg != hwnd
                and self.user32.IsWindow(ctypes.c_void_p(self.prev_fg))
            ):
                self.user32.SetWindowPos(
                    ctypes.c_void_p(hwnd),
                    ctypes.c_void_p(self.prev_fg),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )

        if (
            not self.prev_fg_is_explorer
            and self.prev_fg
            and self.prev_fg != hwnd
            and self.user32.IsWindow(ctypes.c_void_p(self.prev_fg))
            and int(self.user32.GetForegroundWindow() or 0) == hwnd
        ):
            self.user32.SetForegroundWindow(ctypes.c_void_p(self.prev_fg))

    def _run(self) -> None:
        deadline = time.monotonic() + self.max_seconds
        while not self.stop_event.is_set() and time.monotonic() < deadline:
            try:
                current = _snapshot_explorer_windows(self.user32)
                for hwnd, is_iconic in current.items():
                    is_new = hwnd not in self.before_explorer
                    was_minimized_now_shown = (
                        self.before_explorer.get(hwnd) is True and not is_iconic
                    )
                    if is_new or was_minimized_now_shown:
                        self.enforce_hwnd(hwnd)

                if not self.prev_fg_is_explorer:
                    cur_fg = int(self.user32.GetForegroundWindow() or 0)
                    if cur_fg and cur_fg != self.prev_fg and _is_explorer_hwnd(self.user32, cur_fg):
                        self.enforce_hwnd(cur_fg)
            except Exception:
                pass
            self.stop_event.wait(0.01)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self, target_hwnd: int = 0) -> None:
        if target_hwnd:
            try:
                self.enforce_hwnd(target_hwnd)
            except Exception:
                pass
        time.sleep(0.18)
        self.stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        if target_hwnd:
            try:
                self.enforce_hwnd(target_hwnd)
            except Exception:
                pass


def _shell_com_select(folder: str, items: list[str], wait_ms: int = 0) -> dict[str, Any]:
    """Query Shell.Application.Windows() for `folder` and silently select items inside it."""
    if not _is_windows():
        return {"found": False, "hwnd": 0, "selected": 0}

    names = _direct_child_names(folder, items) if items else []
    payload = {"folder": folder, "names": names, "wait_ms": max(0, int(wait_ms))}
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")

    env = os.environ.copy()
    env["AUTO_REVEAL_COM_PAYLOAD"] = b64
    encoded_cmd = base64.b64encode(_PS_SHELL_SELECT_SCRIPT.encode("utf-16-le")).decode("ascii")

    timeout_sec = max(4.0, (wait_ms / 1000.0) + 3.0)
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-STA",
                "-EncodedCommand",
                encoded_cmd,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout_sec,
            creationflags=CREATE_NO_WINDOW,
        )
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        if lines:
            parsed = json.loads(lines[-1])
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return {"found": False, "hwnd": 0, "selected": 0}


def _open_folder_shell_execute(folder: str, show_cmd: int = SW_SHOWNORMAL) -> tuple[bool, str]:
    """Open a folder in File Explorer using ShellExecuteW with the given nShowCmd."""
    if not _is_windows():
        return False, "not_windows"
    shell32 = ctypes.WinDLL("shell32")
    shell32.ShellExecuteW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    verb = "open" if show_cmd != SW_SHOWNORMAL else "explore"
    ret = shell32.ShellExecuteW(None, verb, folder, None, None, show_cmd)
    ret_val = int(ret or 0)
    if ret_val > 32:
        return True, f"ShellExecuteW:{verb}:{show_cmd}"
    return False, f"ShellExecuteW_failed:{ret_val}"


def _reveal_background(
    folder: str,
    items: list[str],
    *,
    select_files: bool,
    reuse_window: bool,
    window_mode: str,
) -> tuple[bool, str]:
    """Open or reuse an Explorer window silently in the background without popping up."""
    folder_norm = os.path.normpath(os.path.abspath(folder))
    if not os.path.isdir(folder_norm):
        return False, f"folder_not_found:{folder_norm}"

    target_items = items if select_files else []

    # 1. If folder is already open in Explorer, update selection in-place with zero popup/activation!
    if reuse_window:
        reused = _shell_com_select(folder_norm, target_items, wait_ms=0)
        if reused.get("found"):
            return True, f"Shell.Application:silent_reuse:{reused.get('selected', 0)}"

    # 2. Not open yet -> open minimized/behind with a 10ms Win32 guard preventing desktop popup!
    show_cmd = SW_SHOWMINNOACTIVE if window_mode == "background_minimized" else SW_SHOWNOACTIVATE
    guard = _SilentExplorerGuard(window_mode=window_mode, max_seconds=3.8)
    guard.start()
    target_hwnd = 0
    try:
        ok, open_method = _open_folder_shell_execute(folder_norm, show_cmd=show_cmd)
        if not ok:
            return False, open_method

        # Wait for Explorer window/tab to register and select outputted files silently
        com_res = _shell_com_select(folder_norm, target_items, wait_ms=2600)
        target_hwnd = int(com_res.get("hwnd") or 0)
        if com_res.get("found"):
            return True, f"{open_method}+silent_select:{com_res.get('selected', 0)}"
        return True, f"{open_method}+silent_open"
    finally:
        guard.stop(target_hwnd=target_hwnd)


def _sh_open_folder_and_select_items(folder: str, items: list[str]) -> tuple[bool, str]:
    """Open folder in foreground Explorer (reusing open window) and select 1..N items."""
    if not _is_windows():
        return False, "not_windows"

    folder_norm = os.path.normpath(os.path.abspath(folder))
    if not os.path.isdir(folder_norm):
        return False, f"folder_not_found:{folder_norm}"

    folder_cmp = os.path.normcase(folder_norm)
    direct_children: list[str] = []
    seen: set[str] = set()
    for item in items:
        item_norm = os.path.normpath(os.path.abspath(item))
        if not os.path.exists(item_norm):
            continue
        if os.path.normcase(os.path.dirname(item_norm)) != folder_cmp:
            continue
        key = os.path.normcase(item_norm)
        if key not in seen:
            seen.add(key)
            direct_children.append(item_norm)

    if not direct_children:
        return _open_folder_shell_execute(folder_norm, show_cmd=SW_SHOWNORMAL)

    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32")

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None

    shell32.SHParseDisplayName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    shell32.SHParseDisplayName.restype = ctypes.c_long
    shell32.ILFindLastID.argtypes = [ctypes.c_void_p]
    shell32.ILFindLastID.restype = ctypes.c_void_p
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
    ]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long

    com_hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    com_inited = com_hr in (0, 1)  # S_OK or S_FALSE

    folder_pidl = ctypes.c_void_p()
    full_item_pidls: list[ctypes.c_void_p] = []
    child_ptrs: list[int] = []

    try:
        hr_folder = shell32.SHParseDisplayName(
            folder_norm, None, ctypes.byref(folder_pidl), 0, None
        )
        if hr_folder < 0 or not folder_pidl.value:
            return False, f"SHParseDisplayName_folder_failed:{hr_folder:#x}"

        for child_path in direct_children:
            ipidl = ctypes.c_void_p()
            hr_item = shell32.SHParseDisplayName(child_path, None, ctypes.byref(ipidl), 0, None)
            if hr_item >= 0 and ipidl.value:
                full_item_pidls.append(ipidl)
                last_id = shell32.ILFindLastID(ipidl)
                if last_id:
                    child_ptrs.append(last_id)

        if not child_ptrs:
            return _open_folder_shell_execute(folder_norm, show_cmd=SW_SHOWNORMAL)

        arr_type = ctypes.c_void_p * len(child_ptrs)
        apidl = arr_type(*child_ptrs)
        hr_open = shell32.SHOpenFolderAndSelectItems(folder_pidl, len(child_ptrs), apidl, 0)
        if hr_open >= 0:
            return True, f"SHOpenFolderAndSelectItems:{len(child_ptrs)}"
        return False, f"SHOpenFolderAndSelectItems_failed:{hr_open & 0xffffffff:#x}"
    finally:
        for ipidl in full_item_pidls:
            if ipidl.value:
                ole32.CoTaskMemFree(ipidl)
        if folder_pidl.value:
            ole32.CoTaskMemFree(folder_pidl)
        if com_inited:
            ole32.CoUninitialize()


def _fallback_explorer_exe(folder: str, items: list[str], select_files: bool) -> tuple[bool, str]:
    """Fallback using explorer.exe CLI (foreground)."""
    if not _is_windows():
        return False, "not_windows"
    folder_norm = os.path.normpath(os.path.abspath(folder))
    creationflags = DETACHED_PROCESS
    try:
        if select_files and items:
            first = os.path.normpath(os.path.abspath(items[0]))
            if os.path.exists(first):
                subprocess.Popen(
                    f'explorer.exe /select,"{first}"',
                    creationflags=creationflags,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True, "explorer.exe:/select"
        if os.path.isdir(folder_norm):
            subprocess.Popen(
                ["explorer.exe", folder_norm],
                creationflags=creationflags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return True, "explorer.exe:folder"
        return False, "target_missing"
    except Exception as exc:
        return False, f"explorer_exe_error:{exc}"


def reveal_target(
    folder: str,
    items: list[str] | None = None,
    *,
    select_files: bool = True,
    reuse_window: bool = True,
    window_mode: str = "background_minimized",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Reveal a single folder (optionally highlighting items) synchronously."""
    folder_norm = os.path.normpath(os.path.abspath(folder))
    item_list = [os.path.normpath(os.path.abspath(p)) for p in (items or [])]
    if dry_run:
        return {
            "ok": True,
            "method": f"dry_run:{window_mode}",
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
        }

    if not _is_windows():
        return {
            "ok": False,
            "method": "unsupported_os",
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
        }

    desktop_name = get_current_desktop_name()
    if desktop_name and desktop_name.lower() != "default":
        return {
            "ok": False,
            "method": f"isolated_desktop:{desktop_name}",
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
            "hint": "Run from Windows Default desktop (Antigravity hooks run on Default desktop automatically).",
        }

    if window_mode in ("background_minimized", "background_behind"):
        ok, method = _reveal_background(
            folder_norm,
            item_list,
            select_files=select_files,
            reuse_window=reuse_window,
            window_mode=window_mode,
        )
        return {
            "ok": ok,
            "method": method,
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
        }

    # Foreground mode
    if not reuse_window:
        ok, method = _fallback_explorer_exe(folder_norm, item_list, select_files=select_files)
        return {
            "ok": ok,
            "method": method,
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
        }

    if select_files and item_list:
        ok, method = _sh_open_folder_and_select_items(folder_norm, item_list)
    else:
        ok, method = _open_folder_shell_execute(folder_norm, show_cmd=SW_SHOWNORMAL)

    if not ok:
        ok2, method2 = _fallback_explorer_exe(folder_norm, item_list, select_files=select_files)
        return {
            "ok": ok2,
            "method": f"{method} -> {method2}",
            "folder": folder_norm,
            "items": item_list,
            "window_mode": window_mode,
        }

    return {
        "ok": True,
        "method": method,
        "folder": folder_norm,
        "items": item_list,
        "window_mode": window_mode,
    }


def reveal_batch(
    groups: list[dict[str, Any]],
    *,
    select_files: bool = True,
    reuse_window: bool = True,
    window_mode: str = "background_minimized",
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Reveal multiple (folder, items) groups sequentially with a small COM pacing gap."""
    results: list[dict[str, Any]] = []
    for idx, grp in enumerate(groups):
        if idx > 0 and not dry_run:
            time.sleep(0.15)
        res = reveal_target(
            grp["folder"],
            grp.get("items") or [],
            select_files=select_files,
            reuse_window=reuse_window,
            window_mode=window_mode,
            dry_run=dry_run,
        )
        results.append(res)
    return results


def spawn_detached_reveal(
    groups: list[dict[str, Any]],
    *,
    select_files: bool = True,
    reuse_window: bool = True,
    window_mode: str = "background_minimized",
    debug_log_path: Path | None = None,
) -> bool:
    """Launch explorer_win.py in a detached no-window child process so hooks never block."""
    if not groups:
        return False

    payload = {
        "groups": groups,
        "select_files": bool(select_files),
        "reuse_window": bool(reuse_window),
        "window_mode": str(window_mode or "background_minimized"),
        "debug_log": str(debug_log_path) if debug_log_path else "",
    }
    b64 = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode(
        "ascii"
    )

    script_path = Path(__file__).resolve()
    py_exe = sys.executable
    if _is_windows():
        pyw = Path(py_exe).with_name("pythonw.exe")
        if pyw.is_file():
            py_exe = str(pyw)

    cmd = [py_exe, str(script_path), "--payload-b64", b64]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if _is_windows():
        kwargs["creationflags"] = CREATE_NO_WINDOW | DETACHED_PROCESS

    subprocess.Popen(cmd, **kwargs)
    return True


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Explorer reveal worker")
    parser.add_argument("--payload-b64", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.payload_b64:
        return 0
    raw = base64.urlsafe_b64decode(args.payload_b64.encode("ascii")).decode("utf-8")
    data = json.loads(raw)
    results = reveal_batch(
        data.get("groups") or [],
        select_files=bool(data.get("select_files", True)),
        reuse_window=bool(data.get("reuse_window", True)),
        window_mode=str(data.get("window_mode", "background_minimized")),
        dry_run=args.dry_run,
    )
    log_path = data.get("debug_log")
    if log_path:
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {"ts": time.time(), "worker_results": results},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
