# Auto-Reveal Explorer (Antigravity Plugin v1.1.0)

Automatically opens the containing folder in Windows File Explorer **silently in the background** (minimized to the taskbar without stealing focus) and multi-selects newly outputted files after Antigravity writes code or generates deliverables (`.docx`, `.pdf`, `.xlsx`, `.png`, `.zip`, etc.).

- **Zero external dependencies** (pure Python 3 standard library + Win32 `Shell.Application` COM / `ShellExecuteW` / `SHOpenFolderAndSelectItems`)
- **Silent background default (`window_mode: "background_minimized"`)**: reuses existing Explorer windows with zero flicker, and keeps newly opened folders parked on the taskbar via a 10ms Win32 focus guard
- **Smart turn-end summary (`on_turn_end`)** by default — captures both direct `write_file`/`edit_file` writes and fresh script-generated deliverables; switchable anytime to `immediate` or `manual`
- **Config file**: `~/.gemini/antigravity/plugin_data/auto-reveal-explorer/config.json`
- **CLI**: `python scripts/auto_reveal_cli.py --help`
