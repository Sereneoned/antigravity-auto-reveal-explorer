"""End-to-end simulated hook lifecycle tests (PreInvocation -> PostToolUse -> Stop)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "plugin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from config import DEFAULT_CONFIG, save_config  # noqa: E402
from hook_handler import handle_hook_event  # noqa: E402
from state_store import StateStore  # noqa: E402


class TestHookHandler(unittest.TestCase):
    def setUp(self) -> None:
        # Place sandbox under ~/.gemini/antigravity/scratch/_test_auto_reveal_sandbox
        # so it is NOT filtered out by os_temp!
        self.sandbox = (
            Path.home()
            / ".gemini"
            / "antigravity"
            / "scratch"
            / f"_test_auto_reveal_sandbox_{os.getpid()}_{int(time.time() * 1000)}"
        )
        self.sandbox.mkdir(parents=True, exist_ok=True)
        self.data_dir = self.sandbox / "plugin_data"
        self.project_dir = self.sandbox / "demo_workspace"
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.dispatched: list[tuple[list[dict], bool, bool, str, str, dict]] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.sandbox, ignore_errors=True)

    def _dispatcher(
        self,
        groups,
        select_files,
        reuse_window,
        window_mode,
        window_reuse_policy,
        window_size_cfg,
        data_dir,
        debug_log_path,
    ) -> bool:
        self.dispatched.append(
            (groups, select_files, reuse_window, window_mode, window_reuse_policy, window_size_cfg)
        )
        return True

    def test_on_turn_end_batches_multiple_writes_into_single_reveal(self) -> None:
        f1 = self.project_dir / "app.py"
        f2 = self.project_dir / "report.pdf"
        f1.write_text("print('hi')\n", encoding="utf-8")
        f2.write_bytes(b"%PDF-1.4")

        conv = "conv-batch-1"
        t = 1_700_000_000.0

        handle_hook_event(
            {
                "hookEventName": "PreInvocation",
                "conversationId": conv,
                "lastUserInput": "create app and report",
                "workspacePaths": [str(self.project_dir)],
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t,
        )

        # Two writes during the turn should NOT dispatch yet in on_turn_end mode
        for idx, p in enumerate((f1, f2), start=1):
            handle_hook_event(
                {
                    "hookEventName": "PostToolUse",
                    "conversationId": conv,
                    "lastUserInput": "create app and report",
                    "toolCall": {"name": "write_file", "args": {"Path": str(p)}},
                },
                data_dir=self.data_dir,
                dispatcher=self._dispatcher,
                now_fn=lambda i=idx: t + i,
            )
        self.assertEqual(len(self.dispatched), 0)

        # Stop fires -> opens folder ONCE with BOTH files selected!
        handle_hook_event(
            {
                "hookEventName": "Stop",
                "conversationId": conv,
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "workspacePaths": [str(self.project_dir)],
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t + 10.0,
        )
        self.assertEqual(len(self.dispatched), 1)
        groups, select_files, reuse, window_mode, reuse_policy, window_size_cfg = self.dispatched[0]
        self.assertTrue(select_files)
        self.assertTrue(reuse)
        self.assertEqual(window_mode, "background_minimized")
        self.assertEqual(reuse_policy, "single_window")
        self.assertEqual(window_size_cfg.get("mode"), "uniform_auto")
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["items"]), 2)

        # Calling Stop again immediately without new writes does NOT double-open
        handle_hook_event(
            {
                "hookEventName": "Stop",
                "conversationId": conv,
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t + 11.0,
        )
        self.assertEqual(len(self.dispatched), 1)

    def test_immediate_mode_debounces_same_folder_and_catches_script_deliverable(self) -> None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        cfg["mode"] = "immediate"
        cfg["debounce_seconds"] = 5.0
        save_config(cfg, data_dir=self.data_dir)

        f1 = self.project_dir / "a.py"
        f2 = self.project_dir / "b.py"
        out_dir = self.sandbox / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / "summary.pdf"
        f1.write_text("1", encoding="utf-8")
        f2.write_text("2", encoding="utf-8")

        conv = "conv-imm-1"
        t0 = time.time() - 1.0
        pdf.write_bytes(b"%PDF")

        handle_hook_event(
            {"hookEventName": "PreInvocation", "conversationId": conv, "lastUserInput": "run"},
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t0,
        )
        # First write dispatches immediately
        handle_hook_event(
            {
                "hookEventName": "PostToolUse",
                "conversationId": conv,
                "toolCall": {"name": "write_file", "args": {"Path": str(f1)}},
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t0 + 0.5,
        )
        self.assertEqual(len(self.dispatched), 1)

        # Second write in same folder 1s later is debounced!
        handle_hook_event(
            {
                "hookEventName": "PostToolUse",
                "conversationId": conv,
                "toolCall": {"name": "write_file", "args": {"Path": str(f2)}},
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t0 + 1.5,
        )
        self.assertEqual(len(self.dispatched), 1)

        # run_command generates summary.pdf linked in transcript -> Stop reveals summary.pdf (and skips already-opened a.py!)
        transcript = self.sandbox / "transcript.jsonl"
        pdf_uri = "file:///" + str(pdf).replace("\\", "/")
        transcript.write_text(
            "\n".join(
                [
                    json.dumps({"type": "USER_INPUT", "content": "run"}),
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python a.py"}}],
                        }
                    ),
                    json.dumps({"type": "PLANNER_RESPONSE", "content": f"Done: [summary.pdf]({pdf_uri})"}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        handle_hook_event(
            {
                "hookEventName": "Stop",
                "conversationId": conv,
                "terminationReason": "NO_TOOL_CALL",
                "transcriptPath": str(transcript),
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
            now_fn=lambda: t0 + 2.0,
        )
        self.assertEqual(len(self.dispatched), 2)
        second_folders = [g["folder"] for g in self.dispatched[1][0]]
        self.assertIn(str(out_dir), second_folders)

    def test_manual_mode_records_history_without_opening(self) -> None:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        cfg["mode"] = "manual"
        save_config(cfg, data_dir=self.data_dir)

        f1 = self.project_dir / "manual.txt"
        f1.write_text("hi", encoding="utf-8")
        conv = "conv-manual-1"

        handle_hook_event(
            {
                "hookEventName": "PostToolUse",
                "conversationId": conv,
                "toolCall": {"name": "write_file", "args": {"Path": str(f1)}},
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
        )
        handle_hook_event(
            {
                "hookEventName": "Stop",
                "conversationId": conv,
                "terminationReason": "NO_TOOL_CALL",
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
        )
        self.assertEqual(len(self.dispatched), 0)
        hist = StateStore(self.data_dir).read_history(limit=5)
        self.assertEqual(len(hist), 1)
        self.assertFalse(hist[0]["dispatched"])
        self.assertEqual(hist[0]["targets"][0]["items"], [str(f1)])

    def test_user_canceled_does_not_open(self) -> None:
        f1 = self.project_dir / "partial.txt"
        f1.write_text("partial", encoding="utf-8")
        conv = "conv-cancel-1"

        handle_hook_event(
            {
                "hookEventName": "PostToolUse",
                "conversationId": conv,
                "toolCall": {"name": "write_file", "args": {"Path": str(f1)}},
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
        )
        handle_hook_event(
            {
                "hookEventName": "Stop",
                "conversationId": conv,
                "terminationReason": "USER_CANCELED",
            },
            data_dir=self.data_dir,
            dispatcher=self._dispatcher,
        )
        self.assertEqual(len(self.dispatched), 0)


if __name__ == "__main__":
    unittest.main()
