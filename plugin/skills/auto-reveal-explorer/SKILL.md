---
name: auto-reveal-explorer
description: >-
  Control, configure, or trigger Windows File Explorer folder reveal for files
  outputted by Antigravity. Use when the user asks to open a file or folder in
  File Explorer (like Codex's Open in Explorer), open the last output folder,
  pause/resume auto-reveal, switch between on_turn_end/immediate/manual modes,
  or customize Auto-Reveal Explorer scope and filters.
---

# Auto-Reveal Explorer Control Skill

This plugin automatically opens the containing folder in Windows File Explorer
(reusing existing Explorer windows and highlighting outputted files via Win32
`SHOpenFolderAndSelectItems`) after Antigravity writes or generates files.

## CLI Location

Run the bundled CLI script at:
`~/.gemini/config/plugins/auto-reveal-explorer/scripts/auto_reveal_cli.py`

## Common Operations

| User Request | Command |
| :--- | :--- |
| Check status & config | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" status` |
| Open a specific file/folder in Explorer | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" open "<PATH>"` |
| Open the most recently outputted folder | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" open-last` |
| Pause automatic opening | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" disable` |
| Resume automatic opening | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" enable` |
| Switch trigger mode (`on_turn_end` / `immediate` / `manual`) | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" mode <MODE>` |
| Switch window mode (`background_minimized` / `background_behind` / `foreground`) | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" window-mode <WINDOW_MODE>` |
| Switch reuse policy (`per_folder` / `single_window`) | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" reuse-policy <POLICY>` |
| Repair Explorer default saved window size | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" repair-explorer-size` |
| Include/exclude Antigravity artifacts | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" set scope.include_artifacts true` |
| Include/exclude `edit_file` changes | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" set scope.include_edit_file false` |
| Change max folders per turn / strategy | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" set multi_folder.max_folders_per_turn 1` |
| Open `config.json` in Explorer | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" open-config` |
| View recent output history | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" history` |
| Health check | `python "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py" doctor` |

## Notes

- Persistent config lives at `~/.gemini/antigravity/plugin_data/auto-reveal-explorer/config.json`.
- Default mode is `on_turn_end` (collects all real output files written or generated during a turn, skips internal `brain/` artifacts/scratch/logs, and opens File Explorer once per turn with all files in the same folder highlighted together).
- To toggle the entire plugin on or off in Antigravity settings, direct the user to `[auto-reveal-explorer](customization://auto-reveal-explorer)`.
