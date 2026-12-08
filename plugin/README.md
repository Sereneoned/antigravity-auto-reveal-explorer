# Auto-Reveal Explorer (Antigravity Plugin v1.3.0)

Automatically opens the containing folder in Windows File Explorer **silently in the background** (minimized to the taskbar without stealing focus) and multi-selects newly outputted files after Antigravity writes code or generates deliverables (`.docx`, `.pdf`, `.xlsx`, `.png`, `.zip`, etc.).

- **Zero external dependencies** (pure Python 3 standard library + Win32 `Shell.Application` COM `Navigate2` / `SelectItem`, PerMonitorV2 `SetWindowPos`, `ShellExecuteW`, and `SHOpenFolderAndSelectItems`)
- **True 0ms zero-flash background default (`window_reuse_policy: "single_window"` + `window_mode: "background_minimized"`)**: reuses an already-open folder in-place or navigates a single dedicated minimized Explorer window via silent `Navigate2` (zero desktop popups, uniform window geometry, native `Alt+←` back history), and auto-repairs corrupted Win11 ShellBag default window sizes before initial creation
- **Smart turn-end summary (`on_turn_end`)** by default — captures both direct `write_file`/`edit_file` writes and fresh script-generated deliverables, folds same-project sibling subfolders, and switches anytime to `immediate` or `manual`
- **Config file**: `~/.gemini/antigravity/plugin_data/auto-reveal-explorer/config.json`
- **CLI**: `python scripts/auto_reveal_cli.py --help`
