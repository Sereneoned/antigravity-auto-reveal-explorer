# Antigravity Auto-Reveal Explorer

[简体中文](./README.zh-CN.md) | English

![Antigravity Auto-Reveal Explorer Cover](./docs/cover.jpg)

A minimal, **zero-dependency Windows background Hooks plugin for Google Antigravity**: once Antigravity finishes writing code or generating deliverables (`.docx`, `.pdf`, `.xlsx`, `.pptx`, `.png`, `.zip`, etc.), it automatically opens the containing folder in **Windows File Explorer silently in the background** (minimized to the taskbar without stealing focus) and **multi-selects all newly outputted files**.

![Auto-Reveal Explorer Architecture](./docs/architecture.jpg)

---

## Background & Pain Points Solved

Users familiar with OpenAI Codex love its convenient **"Open in Explorer"** experience — the moment the agent finishes outputting files, you can jump straight to the folder. Google Antigravity, however, does not ship an automatic File Explorer reveal mechanism, creating four real-world workflow frustrations:

1. **Hunting for generated files feels like a treasure hunt**: Antigravity writes deliverables across deep project folders, `~/.gemini/antigravity/scratch/<project>/`, Desktop, or nested subfolders — forcing you to copy long paths manually every turn.
2. **Naive auto-open explodes your desktop**: If an agent writes 10 files across 4 subdirectories during one turn, naively opening Explorer on every tool call floods your screen with windows.
   - **Solution**: Default **`on_turn_end`** mode hooks `PreInvocation` → `PostToolUse` → `Stop`, batches the entire turn, deduplicates files, and applies **`smart_collapse`** to fold multi-folder outputs into their shared project root (while refusing overly broad roots like `C:\`, `%USERPROFILE%`, or `scratch\`).
3. **Script-generated deliverables bypass `write_file`**: When Antigravity runs Python/PowerShell via `run_command` to generate `.docx` / `.pdf` / `.png` / `.zip` deliverables, file-write tool hooks never see them.
   - **Solution**: `transcript_scan.py` inspects the tail of the current turn's `transcript.jsonl` **only when mutating/command activity occurred**, extracts `file:///` and Windows paths referenced in the assistant's reply, and verifies `mtime >= turn_started_at` so stale read-only references never false-trigger.
4. **Foreground popups steal focus and Windows 11 ignores `SW_SHOWMINNOACTIVE`**: On Windows 11 (WinUI 3 File Explorer), spawning a brand-new `CabinetWClass` window via `ShellExecuteW` ALWAYS ignores `SW_SHOWMINNOACTIVE` and flashes onto the desktop first — and minimizing it mid-init corrupts window sizes.
   - **Solution (v1.3.0 default `window_reuse_policy: "single_window"` + `background_minimized`)**:
     - If the exact folder is already open in Explorer, updates the multi-selection silently in-place via built-in **`Shell.Application` COM** (`Document.SelectItem`) — **0ms flash, zero activation**.
     - Otherwise, navigates a **single dedicated minimized Explorer window** in-place via **`$win.Navigate2(folder, 0)`** + `Document.SelectItem` — **verified 0.000ms desktop flash (never un-minimizes, never shrinks, 100% identical window size forever, and preserves native Back/Forward folder history!)**.
     - Only creates the dedicated window once (pre-repairing corrupted tiny ShellBag `WinPos` entries and applying uniform PerMonitorV2 `SetWindowPos` before minimizing). Optional `per_folder` policy remains available via CLI.

---

## Core Features

- **Zero External Dependencies**: Pure Python standard library + Win32 `ctypes` + Windows built-in `Shell.Application` COM. Never blocks Antigravity (detached process + fail-safe hook wrapper).
- **3 Trigger Modes** (switch anytime via CLI or natural language):
  - `on_turn_end` *(default)*: Aggregate the whole turn and reveal once on `Stop`.
  - `immediate`: Reveal right after each write (with per-folder cooldown debounce), plus catch script deliverables on `Stop`.
  - `manual`: Pause automatic opening while still logging output history for one-click `open-last`.
- **3 Window Presentation Modes**:
  - `background_minimized` *(default)*: Silently open minimized to the taskbar; never steals focus.
  - `background_behind`: Open behind your active window without activating.
  - `foreground`: Classic foreground popup via native `SHOpenFolderAndSelectItems`.
- **Smart Scope Filtering**: Keeps user workspaces and `~/.gemini/antigravity/scratch/<project>/` while automatically skipping internal `brain/<id>/` artifacts, `brain/<id>/scratch`, `.system_generated` logs, OS temp folders, `.git`, `__pycache__`, `node_modules`, and Office `~$` lock files.
- **Natural-Language Control Skill**: Simply tell Antigravity *"open the folder for the files you just generated"*, *"pause auto-reveal"*, or *"switch to foreground mode"*.

---

## Quick Install (Windows)

```powershell
git clone https://github.com/Sereneoned/antigravity-auto-reveal-explorer.git
cd antigravity-auto-reveal-explorer
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

*(Gitee mirror: `git clone https://gitee.com/Sereneoned/antigravity-auto-reveal-explorer.git`)*

The installer automatically:
1. Syncs `plugin/` to `~/.gemini/config/plugins/auto-reveal-explorer`;
2. Pins your resolved `python.exe` path into the installed `hooks.json`;
3. Runs `doctor` to verify Win32 Shell APIs and config health.

> Uninstall: `powershell -ExecutionPolicy Bypass -File .\uninstall.ps1` (add `-PurgeData` to clear config & history).

---

## CLI Quick Reference

```powershell
$cli = "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py"

python $cli status                                # Show current status & config
python $cli mode on_turn_end                      # Batch reveal at end of turn (default)
python $cli mode immediate                        # Reveal immediately after each write
python $cli mode manual                           # Record history only, no auto-open
python $cli window-mode background_minimized      # Silent taskbar minimized (default)
python $cli window-mode background_behind         # Open behind current window
python $cli window-mode foreground                # Pop to foreground
python $cli reuse-policy single_window            # Reuse 1 dedicated minimized Explorer window via Navigate2 (default, 0ms flash)
python $cli reuse-policy per_folder               # Open separate window per folder
python $cli repair-explorer-size                  # Repair Explorer's saved ShellBag default window size
python $cli normalize-windows                     # Normalize open minimized Explorer windows to uniform size
python $cli disable / enable                      # Pause or resume auto-reveal
python $cli open "C:\path\to\file_or_folder"      # Reveal & select manually
python $cli open-last                             # Re-open last output folder
python $cli set scope.include_artifacts true      # Also reveal Antigravity artifacts
python $cli history                               # View recent output history
python $cli doctor                                # Run self-check
```

## Run Unit Tests

```powershell
python -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE).
