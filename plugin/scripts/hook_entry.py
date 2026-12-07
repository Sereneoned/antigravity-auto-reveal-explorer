"""Zero-failure CLI entrypoint invoked by Antigravity hooks.json.

Reads UTF-8 JSON hook payload from stdin, dispatches handling, and ALWAYS emits
a valid JSON object (`{}`) on stdout with exit code 0 so the agent loop is never disrupted.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

# Ensure sibling scripts are importable when invoked directly via `python scripts/hook_entry.py`
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read()
        raw_text = raw_bytes.decode("utf-8", errors="replace").strip()
        payload = json.loads(raw_text) if raw_text else {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    response = {}
    try:
        from hook_handler import handle_hook_event

        res = handle_hook_event(payload)
        if isinstance(res, dict):
            response = res
    except Exception:
        # Never break the agent loop; best-effort debug log only
        try:
            from config import get_plugin_data_dir, load_config
            from state_store import StateStore

            data_dir = get_plugin_data_dir()
            cfg = load_config(data_dir=data_dir, ensure_exists=False)
            if cfg.get("debug_log"):
                StateStore(data_dir).log_debug(
                    True,
                    "hook_entry_exception",
                    {"traceback": traceback.format_exc()[-1500:]},
                )
        except Exception:
            pass
        response = {}

    out_bytes = (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(out_bytes)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
