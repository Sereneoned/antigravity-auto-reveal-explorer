# Auto-Reveal Explorer (Antigravity Plugin v1.2.0)

Automatically opens the containing folder in Windows File Explorer **silently in the background** (minimized to the taskbar without stealing focus) and multi-selects newly outputted files after Antigravity writes code or generates deliverables (`.docx`, `.pdf`, `.xlsx`, `.png`, `.zip`, etc.).

- **Zero external dependencies** (pure Python 3 standard library + Win32 `SetWinEventHook` / `SetWindowPlacement` / `Shell.Application` COM / `ShellExecuteW` / `SHOpenFolderAndSelectItems`)
- **Zero-flash silent background default (`window_mode: "background_minimized"`)**: reuses existing Explorer windows with zero flicker, cloaks newly created Windows 11 Explorer windows before painting via `SetWinEventHook` (`WS_EX_LAYERED alpha=0` + `DWMWA_TRANSITIONS_FORCEDISABLED`), locks uniform PerMonitorV2 `SetWindowPlacement` geometry, and optionally reuses a single dedicated window (`window_reuse_policy: "single_window"`)
- **Smart turn-end summary (`on_turn_end`)** by default — captures both direct `write_file`/`edit_file` writes and fresh script-generated deliverables, folds same-project sibling subfolders, and switches anytime to `immediate` or `manual`
- **Config file**: `~/.gemini/antigravity/plugin_data/auto-reveal-explorer/config.json`
- **CLI**: `python scripts/auto_reveal_cli.py --help`
