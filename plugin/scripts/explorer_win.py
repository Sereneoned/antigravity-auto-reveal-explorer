"""Windows File Explorer revealer with zero-flash background open and uniform window sizing.

Key design guarantees on Windows 11 (WinUI 3 File Explorer):
1. PerMonitorV2 DPI awareness so window placement coordinates match Explorer's native pixels.
2. Zero-flash creation in `background_minimized` / `background_behind` modes:
   - Installs a kernel-driven Win32 `SetWinEventHook` (`EVENT_OBJECT_CREATE` + `EVENT_OBJECT_SHOW`
     + `EVENT_SYSTEM_FOREGROUND`) BEFORE calling `ShellExecuteW`.
   - At `EVENT_OBJECT_CREATE` (while the new `CabinetWClass` window is still invisible), sets
     `DWMWA_TRANSITIONS_FORCEDISABLED=1` and `WS_EX_LAYERED (alpha=0) | WS_EX_NOACTIVATE` and
     pushes it behind all windows, so zero pixels ever flash on the desktop!
   - Waits until Explorer's `Document.Folder` finishes initializing (avoiding mid-init WinUI 3
     layout corruption), then applies a consistent uniform `WINDOWPLACEMENT.rcNormalPosition`
     via `SetWindowPlacement(..., showCmd=SW_SHOWMINNOACTIVE)` and restores opacity ONLY AFTER
     `IsIconic(hwnd)` is confirmed!
3. Supports both `per_folder` and `single_window` (in-place silent `Navigate2` on a dedicated
   minimized Explorer window) policies.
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
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
HWND_BOTTOM = 1

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002

DWMWA_TRANSITIONS_FORCEDISABLED = 3
SPI_GETWORKAREA = 0x0030
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_CREATE = 0x8000
EVENT_OBJECT_SHOW = 0x8002
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002

PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF
WM_QUIT = 0x0012

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", POINT),
        ("ptMaxPosition", POINT),
        ("rcNormalPosition", RECT),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", wintypes.UINT),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


# PowerShell STA snippet using Windows built-in Shell.Application COM (zero external deps).
# Supports actions:
#   - "select": find Explorer window matching `folder` (optionally polling up to `wait_ms`)
#               and silently select 1..N items inside it.
#   - "navigate": find an existing Explorer window by `managed_hwnd` (or optional fallback),
#                 silently Navigate2 to `folder`, wait for navigation, and select items.
_PS_SHELL_COM_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$raw = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($env:AUTO_REVEAL_COM_PAYLOAD))
$req = $raw | ConvertFrom-Json
$action = [string]$req.action
$target = [System.IO.Path]::GetFullPath([string]$req.folder)
if ($target.Length -gt 3) { $target = $target.TrimEnd('\') }
$targetKey = $target.ToLowerInvariant()
$names = @($req.names)
$waitMs = [int]$req.wait_ms
$managedHwnd = [int64]$req.managed_hwnd
$shell = New-Object -ComObject Shell.Application

function Normalize-UrlPath($url) {
    if (-not $url -or -not $url.StartsWith('file://', [System.StringComparison]::OrdinalIgnoreCase)) {
        return ''
    }
    try {
        $lp = ([System.Uri]::new($url)).LocalPath
        if ($lp.Length -gt 3) { $lp = $lp.TrimEnd('\') }
        return $lp.ToLowerInvariant()
    } catch {
        return ''
    }
}

function Find-WindowByPath($sh, $key) {
    foreach ($w in $sh.Windows()) {
        try {
            if ((Normalize-UrlPath ([string]$w.LocationURL)) -eq $key) {
                return $w
            }
        } catch {}
    }
    return $null
}

function Find-WindowByHwnd($sh, $hwnd) {
    if ($hwnd -le 0) { return $null }
    foreach ($w in $sh.Windows()) {
        try {
            if ([int64]$w.HWND -eq $hwnd) { return $w }
        } catch {}
    }
    return $null
}

function Select-Items($win, $itemNames) {
    $selected = 0
    if ($itemNames.Count -le 0) { return 0 }
    $doc = $win.Document
    if ($null -eq $doc -or $null -eq $doc.Folder) { return 0 }
    $folderObj = $doc.Folder
    $foundItems = New-Object System.Collections.ArrayList
    $itemDeadline = [DateTime]::UtcNow.AddMilliseconds(500)
    do {
        $foundItems.Clear()
        foreach ($n in $itemNames) {
            try {
                $fi = $folderObj.ParseName([string]$n)
                if ($null -ne $fi) { [void]$foundItems.Add($fi) }
            } catch {}
        }
        if ($foundItems.Count -ge $itemNames.Count -or [DateTime]::UtcNow -ge $itemDeadline) { break }
        Start-Sleep -Milliseconds 70
    } while ($true)

    for ($i = 0; $i -lt $foundItems.Count; $i++) {
        try {
            # 13 = SVSI_SELECT (1) | SVSI_DESELECTOTHERS (4) | SVSI_ENSUREVISIBLE (8)
            # 1  = SVSI_SELECT (multi-select additional items without activating window)
            $flags = if ($i -eq 0) { 13 } else { 1 }
            $doc.SelectItem($foundItems[$i], $flags)
            $selected++
        } catch {}
    }
    return $selected
}

if ($action -eq 'navigate') {
    $win = Find-WindowByHwnd $shell $managedHwnd
    if ($null -eq $win) {
        Write-Output '{"found":false,"hwnd":0,"selected":0}'
        exit 0
    }
    try {
        $win.Navigate2($target, 0)
    } catch {
        Write-Output '{"found":false,"hwnd":0,"selected":0}'
        exit 0
    }
    $deadline = [DateTime]::UtcNow.AddMilliseconds([Math]::Max(1500, $waitMs))
    $ready = $false
    do {
        try {
            if ((Normalize-UrlPath ([string]$win.LocationURL)) -eq $targetKey -and $null -ne $win.Document -and $null -ne $win.Document.Folder) {
                $ready = $true
                break
            }
        } catch {}
        if ([DateTime]::UtcNow -ge $deadline) { break }
        Start-Sleep -Milliseconds 60
    } while ($true)
    $sel = if ($ready) { Select-Items $win $names } else { 0 }
    $hv = 0
    try { $hv = [int64]$win.HWND } catch {}
    Write-Output ("{`"found`":true,`"hwnd`":$hv,`"selected`":$sel,`"ready`":$($ready.ToString().ToLowerInvariant())}")
    exit 0
}

$deadline = [DateTime]::UtcNow.AddMilliseconds($waitMs)
$win = $null
do {
    $win = Find-WindowByPath $shell $targetKey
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

$selected = Select-Items $win $names
$hwndVal = 0
try { $hwndVal = [int64]$win.HWND } catch {}
Write-Output ("{`"found`":true,`"hwnd`":$hwndVal,`"selected`":$selected}")
""".strip()


def _is_windows() -> bool:
    return os.name == "nt" and sys.platform == "win32"


def _enable_per_monitor_v2_dpi() -> None:
    if not _is_windows():
        return
    try:
        user32 = ctypes.WinDLL("user32")
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
    except Exception:
        pass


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


def _setup_win32():
    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    dwmapi = ctypes.WinDLL("dwmapi")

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
    user32.GetWindowPlacement.argtypes = [ctypes.c_void_p, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.GetWindowPlacement.restype = wintypes.BOOL
    user32.SetWindowPlacement.argtypes = [ctypes.c_void_p, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.SetWindowPlacement.restype = wintypes.BOOL
    user32.SetLayeredWindowAttributes.argtypes = [
        ctypes.c_void_p,
        wintypes.COLORREF,
        ctypes.c_ubyte,
        wintypes.DWORD,
    ]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(MSG),
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.MsgWaitForMultipleObjects.argtypes = [
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    user32.MsgWaitForMultipleObjects.restype = wintypes.DWORD
    user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.UnhookWinEvent.argtypes = [ctypes.c_void_p]
    user32.UnhookWinEvent.restype = wintypes.BOOL

    if hasattr(user32, "GetWindowLongPtrW"):
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    else:
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    dwmapi.DwmSetWindowAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
    return user32, kernel32, dwmapi


def _get_exstyle(user32, hwnd: int) -> int:
    fn = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    return int(fn(ctypes.c_void_p(hwnd), GWL_EXSTYLE))


def _set_exstyle(user32, hwnd: int, val: int) -> int:
    fn = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    return int(fn(ctypes.c_void_p(hwnd), GWL_EXSTYLE, val))


def _set_dwm_transitions_disabled(dwmapi, hwnd: int, disabled: bool) -> None:
    val = wintypes.BOOL(1 if disabled else 0)
    try:
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            DWMWA_TRANSITIONS_FORCEDISABLED,
            ctypes.byref(val),
            ctypes.sizeof(val),
        )
    except Exception:
        pass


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


def compute_uniform_window_rect(window_size_cfg: dict[str, Any] | None = None) -> RECT | None:
    """Compute a consistent centered normal window RECT in native PerMonitorV2 work-area pixels."""
    if not _is_windows():
        return None
    ws = window_size_cfg or {}
    mode = str(ws.get("mode", "uniform_auto"))
    if mode == "system":
        return None

    _enable_per_monitor_v2_dpi()
    user32 = ctypes.WinDLL("user32")
    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    wa = RECT()
    if not user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0):
        wa = RECT(0, 0, 1920, 1040)

    wa_w = max(800, int(wa.right - wa.left))
    wa_h = max(600, int(wa.bottom - wa.top))

    if mode == "fixed":
        w = int(ws.get("width", 1680))
        h = int(ws.get("height", 1040))
    else:
        w_ratio = float(ws.get("width_ratio", 0.66))
        h_ratio = float(ws.get("height_ratio", 0.68))
        w = int(round(wa_w * max(0.35, min(0.95, w_ratio))))
        h = int(round(wa_h * max(0.35, min(0.95, h_ratio))))

    w = max(720, min(wa_w - 40, w))
    h = max(520, min(wa_h - 40, h))
    left = int(wa.left + (wa_w - w) // 2)
    top = int(wa.top + (wa_h - h) // 2)
    return RECT(left, top, left + w, top + h)


def apply_uniform_placement(
    user32,
    hwnd: int,
    *,
    show_cmd: int,
    normal_rect: RECT | None,
) -> bool:
    """Apply consistent WINDOWPLACEMENT (normal size + minimized/background showCmd)."""
    if not hwnd or not user32.IsWindow(ctypes.c_void_p(hwnd)):
        return False
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(ctypes.c_void_p(hwnd), ctypes.byref(wp)):
        return False
    wp.flags = 0
    wp.showCmd = show_cmd
    if normal_rect is not None:
        wp.rcNormalPosition = normal_rect
    return bool(user32.SetWindowPlacement(ctypes.c_void_p(hwnd), ctypes.byref(wp)))


def repair_explorer_default_size(window_size_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Repair corrupted tiny Explorer default WinPos entries in HKCU Shell Bags."""
    if not _is_windows():
        return {"ok": False, "reason": "not_windows"}
    import winreg

    rect = compute_uniform_window_rect(window_size_cfg)
    if rect is None:
        return {"ok": False, "reason": "window_size_mode_is_system"}

    key_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\Bags\AllFolders\Shell"
    updated_prefixes: list[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            prefixes: set[str] = set()
            idx = 0
            while True:
                try:
                    name, _, _ = winreg.EnumValue(key, idx)
                except OSError:
                    break
                idx += 1
                if name.startswith("WinPos") and name.endswith(".left"):
                    prefixes.add(name[:-5])

            for pref in sorted(prefixes):
                winreg.SetValueEx(key, f"{pref}.left", 0, winreg.REG_DWORD, max(0, int(rect.left)))
                winreg.SetValueEx(key, f"{pref}.top", 0, winreg.REG_DWORD, max(0, int(rect.top)))
                winreg.SetValueEx(key, f"{pref}.right", 0, winreg.REG_DWORD, max(0, int(rect.right)))
                winreg.SetValueEx(key, f"{pref}.bottom", 0, winreg.REG_DWORD, max(0, int(rect.bottom)))
                updated_prefixes.append(pref)
    except OSError as exc:
        return {"ok": False, "reason": f"registry_error:{exc}"}

    return {
        "ok": True,
        "updated_prefixes": updated_prefixes,
        "rect": {
            "left": int(rect.left),
            "top": int(rect.top),
            "right": int(rect.right),
            "bottom": int(rect.bottom),
            "width": int(rect.right - rect.left),
            "height": int(rect.bottom - rect.top),
        },
    }


def normalize_open_explorer_windows(window_size_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize rcNormalPosition of all currently minimized Explorer windows on Default desktop."""
    if not _is_windows():
        return {"ok": False, "reason": "not_windows"}
    desktop = get_current_desktop_name()
    if desktop and desktop.lower() != "default":
        return {"ok": False, "reason": f"isolated_desktop:{desktop}"}

    _enable_per_monitor_v2_dpi()
    rect = compute_uniform_window_rect(window_size_cfg)
    if rect is None:
        return {"ok": False, "reason": "window_size_mode_is_system"}
    user32, _, _ = _setup_win32()
    wins = _snapshot_explorer_windows(user32)
    normalized: list[int] = []
    for hwnd, is_iconic in wins.items():
        if is_iconic:
            if apply_uniform_placement(user32, hwnd, show_cmd=SW_SHOWMINNOACTIVE, normal_rect=rect):
                normalized.append(hwnd)
    return {
        "ok": True,
        "normalized_hwnds": normalized,
        "size": f"{rect.right - rect.left}x{rect.bottom - rect.top}",
    }


class _ZeroFlashExplorerGuard:
    """Event-driven Win32 WinEventHook guard that keeps newly created Explorer windows invisible
    (alpha=0 + disabled DWM transitions) from EVENT_OBJECT_CREATE until WinUI 3 finishes layout
    and uniform minimized WINDOWPLACEMENT is locked in."""

    def __init__(
        self,
        window_mode: str,
        normal_rect: RECT | None,
        max_seconds: float = 4.2,
    ) -> None:
        self.window_mode = window_mode
        self.normal_rect = normal_rect
        self.max_seconds = max_seconds
        self.user32, self.kernel32, self.dwmapi = _setup_win32()
        self.prev_fg = int(self.user32.GetForegroundWindow() or 0)
        self.prev_fg_is_explorer = _is_explorer_hwnd(self.user32, self.prev_fg)
        self.before_explorer = _snapshot_explorer_windows(self.user32)

        self._lock = threading.Lock()
        # hwnd -> original GWL_EXSTYLE before cloaking with WS_EX_LAYERED (alpha=0)
        self._cloaked: dict[int, int] = {}
        self.captured_hwnds: list[int] = []

        self._ready = threading.Event()
        self._stop_flag = threading.Event()
        self._thread_id: int = 0
        self._thread: threading.Thread | None = None
        self._callback_ref = None

    def _cloak_hwnd(self, hwnd: int) -> None:
        if not hwnd or not self.user32.IsWindow(ctypes.c_void_p(hwnd)):
            return
        with self._lock:
            if hwnd in self._cloaked:
                return
            orig_ex = _get_exstyle(self.user32, hwnd)
            self._cloaked[hwnd] = orig_ex
            if hwnd not in self.captured_hwnds:
                self.captured_hwnds.append(hwnd)

        _set_dwm_transitions_disabled(self.dwmapi, hwnd, True)
        new_ex = orig_ex | WS_EX_LAYERED | WS_EX_NOACTIVATE
        _set_exstyle(self.user32, hwnd, new_ex)
        self.user32.SetLayeredWindowAttributes(ctypes.c_void_p(hwnd), 0, 0, LWA_ALPHA)
        self.user32.SetWindowPos(
            ctypes.c_void_p(hwnd),
            ctypes.c_void_p(HWND_BOTTOM),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def _restore_focus_if_stolen(self) -> None:
        if self.prev_fg_is_explorer or not self.prev_fg:
            return
        if not self.user32.IsWindow(ctypes.c_void_p(self.prev_fg)):
            return
        cur_fg = int(self.user32.GetForegroundWindow() or 0)
        if cur_fg and cur_fg != self.prev_fg and _is_explorer_hwnd(self.user32, cur_fg):
            self.user32.SetForegroundWindow(ctypes.c_void_p(self.prev_fg))

    def _on_win_event(
        self,
        _hook,
        event: int,
        hwnd_ptr,
        id_object: int,
        id_child: int,
        _thread_id: int,
        _event_time: int,
    ) -> None:
        if id_object != 0 or id_child != 0 or not hwnd_ptr:
            return
        hwnd = int(hwnd_ptr)
        try:
            if event in (EVENT_OBJECT_CREATE, EVENT_OBJECT_SHOW):
                if _is_explorer_hwnd(self.user32, hwnd):
                    is_new = hwnd not in self.before_explorer
                    was_min = self.before_explorer.get(hwnd) is True
                    if is_new or was_min:
                        self._cloak_hwnd(hwnd)
                        self._restore_focus_if_stolen()
            elif event == EVENT_SYSTEM_FOREGROUND:
                if _is_explorer_hwnd(self.user32, hwnd):
                    is_new = hwnd not in self.before_explorer
                    was_min = self.before_explorer.get(hwnd) is True
                    if is_new or was_min or not self.prev_fg_is_explorer:
                        if is_new or was_min:
                            self._cloak_hwnd(hwnd)
                        self._restore_focus_if_stolen()
        except Exception:
            pass

    def _run_message_loop(self) -> None:
        self._thread_id = int(self.kernel32.GetCurrentThreadId())

        win_event_proc = ctypes.WINFUNCTYPE(
            None,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )
        self.user32.SetWinEventHook.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            win_event_proc,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        self.user32.SetWinEventHook.restype = ctypes.c_void_p

        self._callback_ref = win_event_proc(self._on_win_event)
        flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS

        hooks: list[int] = []
        h1 = self.user32.SetWinEventHook(
            EVENT_OBJECT_CREATE, EVENT_OBJECT_SHOW, None, self._callback_ref, 0, 0, flags
        )
        if h1:
            hooks.append(int(h1))
        h2 = self.user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._callback_ref, 0, 0, flags
        )
        if h2:
            hooks.append(int(h2))

        self._ready.set()
        msg = MSG()
        deadline = time.monotonic() + self.max_seconds
        try:
            while not self._stop_flag.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wait_ms = max(10, min(50, int(remaining * 1000)))
                self.user32.MsgWaitForMultipleObjects(0, None, False, wait_ms, QS_ALLINPUT)
                while self.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_QUIT:
                        self._stop_flag.set()
                        break
                    self.user32.TranslateMessage(ctypes.byref(msg))
                    self.user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for h in hooks:
                try:
                    self.user32.UnhookWinEvent(ctypes.c_void_p(h))
                except Exception:
                    pass

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_message_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=0.5)

    def _finalize_hwnd(self, hwnd: int, is_new: bool) -> None:
        if not hwnd or not self.user32.IsWindow(ctypes.c_void_p(hwnd)):
            return

        if self.window_mode == "background_minimized":
            # Lock in uniform clean normal rect AND minimize silently while still invisible!
            rect_to_use = self.normal_rect if is_new else None
            apply_uniform_placement(
                self.user32,
                hwnd,
                show_cmd=SW_SHOWMINNOACTIVE,
                normal_rect=rect_to_use,
            )
            # Wait briefly until Windows marks the window iconic before restoring opacity
            end_t = time.monotonic() + 0.35
            while time.monotonic() < end_t:
                if self.user32.IsIconic(ctypes.c_void_p(hwnd)):
                    break
                self.user32.ShowWindowAsync(ctypes.c_void_p(hwnd), SW_SHOWMINNOACTIVE)
                time.sleep(0.02)
            # Re-lock normal rect after iconic state settled so Explorer doesn't overwrite it
            if rect_to_use is not None:
                apply_uniform_placement(
                    self.user32,
                    hwnd,
                    show_cmd=SW_SHOWMINNOACTIVE,
                    normal_rect=rect_to_use,
                )
        elif self.window_mode == "background_behind":
            if is_new and self.normal_rect is not None:
                apply_uniform_placement(
                    self.user32,
                    hwnd,
                    show_cmd=SW_SHOWNOACTIVATE,
                    normal_rect=self.normal_rect,
                )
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

    def _uncloak_all(self) -> None:
        with self._lock:
            items = list(self._cloaked.items())
            self._cloaked.clear()
        for hwnd, orig_ex in items:
            if not self.user32.IsWindow(ctypes.c_void_p(hwnd)):
                continue
            try:
                # Always restore full opacity before clearing WS_EX_LAYERED
                self.user32.SetLayeredWindowAttributes(ctypes.c_void_p(hwnd), 0, 255, LWA_ALPHA)
                _set_exstyle(self.user32, hwnd, orig_ex)
                self.user32.SetWindowPos(
                    ctypes.c_void_p(hwnd),
                    None,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
            except Exception:
                pass
            _set_dwm_transitions_disabled(self.dwmapi, hwnd, False)

    def finalize_and_stop(self, target_hwnd: int = 0) -> int:
        """Finalize placement on target/captured HWNDs, uncloak safely, and stop hooks."""
        # Allow WinUI 3 a short beat while cloaked so its layout finishes before minimizing
        time.sleep(0.14)

        all_hwnds: list[int] = []
        with self._lock:
            all_hwnds.extend(self.captured_hwnds)
        if target_hwnd and target_hwnd not in all_hwnds:
            all_hwnds.append(target_hwnd)

        # Also catch any new CabinetWClass missed before hook attached
        for hwnd in _snapshot_explorer_windows(self.user32):
            if hwnd not in self.before_explorer and hwnd not in all_hwnds:
                all_hwnds.append(hwnd)

        chosen_hwnd = target_hwnd
        try:
            for hwnd in all_hwnds:
                is_new = hwnd not in self.before_explorer
                if not chosen_hwnd:
                    chosen_hwnd = hwnd
                self._finalize_hwnd(hwnd, is_new=is_new)
            self._restore_focus_if_stolen()
        finally:
            self._uncloak_all()
            self._stop_flag.set()
            if self._thread_id:
                try:
                    self.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                except Exception:
                    pass
            if self._thread is not None:
                self._thread.join(timeout=0.6)
            self._restore_focus_if_stolen()

        return chosen_hwnd


def _run_shell_com(
    action: str,
    folder: str,
    items: list[str],
    *,
    wait_ms: int = 0,
    managed_hwnd: int = 0,
) -> dict[str, Any]:
    """Run hidden PowerShell STA helper for Shell.Application COM select/navigate."""
    if not _is_windows():
        return {"found": False, "hwnd": 0, "selected": 0}

    names = _direct_child_names(folder, items) if items else []
    payload = {
        "action": action,
        "folder": folder,
        "names": names,
        "wait_ms": max(0, int(wait_ms)),
        "managed_hwnd": int(managed_hwnd or 0),
    }
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    encoded_cmd = base64.b64encode(_PS_SHELL_COM_SCRIPT.encode("utf-16-le")).decode("ascii")

    env = os.environ.copy()
    env["AUTO_REVEAL_COM_PAYLOAD"] = b64

    timeout_sec = max(4.5, (wait_ms / 1000.0) + 3.5)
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


def _shell_com_select(folder: str, items: list[str], wait_ms: int = 0) -> dict[str, Any]:
    return _run_shell_com("select", folder, items, wait_ms=wait_ms)


def _load_managed_hwnd(data_dir: Path | None) -> int:
    if not data_dir:
        return 0
    p = data_dir / "managed_window.json"
    if not p.is_file():
        return 0
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return int(obj.get("hwnd") or 0)
    except Exception:
        return 0


def _save_managed_hwnd(data_dir: Path | None, hwnd: int) -> None:
    if not data_dir or not hwnd:
        return
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "managed_window.json").write_text(
            json.dumps({"hwnd": int(hwnd), "updated_at": time.time()}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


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
    window_reuse_policy: str = "per_folder",
    window_size_cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> tuple[bool, str]:
    """Open or reuse an Explorer window silently in the background with zero flash & uniform size."""
    folder_norm = os.path.normpath(os.path.abspath(folder))
    if not os.path.isdir(folder_norm):
        return False, f"folder_not_found:{folder_norm}"

    _enable_per_monitor_v2_dpi()
    target_items = items if select_files else []
    normal_rect = compute_uniform_window_rect(window_size_cfg)

    # 1. If exact folder is already open in Explorer -> update selection silently (0ms flash!)
    if reuse_window:
        reused = _shell_com_select(folder_norm, target_items, wait_ms=0)
        if reused.get("found"):
            hwnd = int(reused.get("hwnd") or 0)
            if hwnd and normal_rect is not None and window_mode == "background_minimized":
                user32, _, _ = _setup_win32()
                if user32.IsIconic(ctypes.c_void_p(hwnd)):
                    apply_uniform_placement(
                        user32, hwnd, show_cmd=SW_SHOWMINNOACTIVE, normal_rect=normal_rect
                    )
            return True, f"Shell.Application:silent_reuse:{reused.get('selected', 0)}"

    # 2. In `single_window` policy, silently navigate our dedicated minimized Explorer window!
    if window_reuse_policy == "single_window":
        managed_hwnd = _load_managed_hwnd(data_dir)
        if managed_hwnd:
            user32, _, _ = _setup_win32()
            if user32.IsWindow(ctypes.c_void_p(managed_hwnd)) and _is_explorer_hwnd(
                user32, managed_hwnd
            ):
                nav = _run_shell_com(
                    "navigate",
                    folder_norm,
                    target_items,
                    wait_ms=2200,
                    managed_hwnd=managed_hwnd,
                )
                if nav.get("found"):
                    if normal_rect is not None and window_mode == "background_minimized":
                        if user32.IsIconic(ctypes.c_void_p(managed_hwnd)):
                            apply_uniform_placement(
                                user32,
                                managed_hwnd,
                                show_cmd=SW_SHOWMINNOACTIVE,
                                normal_rect=normal_rect,
                            )
                    return True, f"Shell.Application:single_window_nav:{nav.get('selected', 0)}"

    # 3. Folder not open yet -> zero-flash WinEventHook cloaking + uniform SetWindowPlacement!
    show_cmd = SW_SHOWMINNOACTIVE if window_mode == "background_minimized" else SW_SHOWNOACTIVATE
    guard = _ZeroFlashExplorerGuard(
        window_mode=window_mode,
        normal_rect=normal_rect,
        max_seconds=4.2,
    )
    guard.start()
    target_hwnd = 0
    try:
        ok, open_method = _open_folder_shell_execute(folder_norm, show_cmd=show_cmd)
        if not ok:
            return False, open_method

        com_res = _shell_com_select(folder_norm, target_items, wait_ms=2600)
        target_hwnd = int(com_res.get("hwnd") or 0)
        status_tag = (
            f"{open_method}+zero_flash_select:{com_res.get('selected', 0)}"
            if com_res.get("found")
            else f"{open_method}+zero_flash_open"
        )
    finally:
        final_hwnd = guard.finalize_and_stop(target_hwnd=target_hwnd)

    if final_hwnd and window_reuse_policy == "single_window":
        _save_managed_hwnd(data_dir, final_hwnd)

    return True, status_tag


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
    window_reuse_policy: str = "per_folder",
    window_size_cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Reveal a single folder (optionally highlighting items) synchronously."""
    folder_norm = os.path.normpath(os.path.abspath(folder))
    item_list = [os.path.normpath(os.path.abspath(p)) for p in (items or [])]
    if dry_run:
        return {
            "ok": True,
            "method": f"dry_run:{window_mode}:{window_reuse_policy}",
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
            window_reuse_policy=window_reuse_policy,
            window_size_cfg=window_size_cfg,
            data_dir=data_dir,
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
    window_reuse_policy: str = "per_folder",
    window_size_cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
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
            window_reuse_policy=window_reuse_policy,
            window_size_cfg=window_size_cfg,
            data_dir=data_dir,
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
    window_reuse_policy: str = "per_folder",
    window_size_cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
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
        "window_reuse_policy": str(window_reuse_policy or "per_folder"),
        "window_size": window_size_cfg or {},
        "data_dir": str(data_dir) if data_dir else "",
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
    ddir = Path(data["data_dir"]) if data.get("data_dir") else None
    results = reveal_batch(
        data.get("groups") or [],
        select_files=bool(data.get("select_files", True)),
        reuse_window=bool(data.get("reuse_window", True)),
        window_mode=str(data.get("window_mode", "background_minimized")),
        window_reuse_policy=str(data.get("window_reuse_policy", "per_folder")),
        window_size_cfg=data.get("window_size") or {},
        data_dir=ddir,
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
