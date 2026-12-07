"""Unit tests for current-turn transcript scanning."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "plugin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from transcript_scan import scan_current_turn_transcript  # noqa: E402


class TestTranscriptScan(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_jsonl(self, path: Path, rows: list[dict]) -> None:
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_detects_fresh_script_deliverable_and_skips_stale_read(self) -> None:
        old_doc = self.root / "old_notes.md"
        old_doc.write_text("old", encoding="utf-8")
        # Backdate old_notes.md by 1 hour
        old_ts = time.time() - 3600.0
        os.utime(old_doc, (old_ts, old_ts))

        turn_start = time.time()
        new_pdf = self.root / "final_report.pdf"
        new_pdf.write_bytes(b"%PDF-1.4 mock")

        transcript = self.root / "transcript.jsonl"
        old_uri = "file:///" + str(old_doc).replace("\\", "/")
        new_uri = "file:///" + str(new_pdf).replace("\\", "/")

        self._write_jsonl(
            transcript,
            [
                {"type": "USER_INPUT", "content": "old turn"},
                {"type": "PLANNER_RESPONSE", "content": f"old [notes]({old_uri})"},
                {"type": "USER_INPUT", "content": "generate report"},
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python gen.py"}}],
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "content": f"Based on [old_notes.md]({old_uri}), generated [final_report.pdf]({new_uri}).",
                },
            ],
        )

        records, observed_mutating = scan_current_turn_transcript(
            str(transcript),
            turn_started_at=turn_start,
            had_mutating_activity=False,
            include_edit_file=True,
            include_transcript_deliverables=True,
        )
        self.assertTrue(observed_mutating)
        paths = {os.path.normcase(r.path) for r, _ in records}
        self.assertIn(os.path.normcase(str(new_pdf)), paths)
        self.assertNotIn(os.path.normcase(str(old_doc)), paths)

    def test_read_only_turn_does_not_trigger_deliverables(self) -> None:
        fresh_file = self.root / "recently_downloaded.pdf"
        fresh_file.write_bytes(b"%PDF-1.4")
        turn_start = time.time() - 1.0
        uri = "file:///" + str(fresh_file).replace("\\", "/")

        transcript = self.root / "transcript.jsonl"
        self._write_jsonl(
            transcript,
            [
                {"type": "USER_INPUT", "content": "summarize this pdf"},
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": str(fresh_file)}}],
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "content": f"Summary of [recently_downloaded.pdf]({uri}).",
                },
            ],
        )

        records, observed_mutating = scan_current_turn_transcript(
            str(transcript),
            turn_started_at=turn_start,
            had_mutating_activity=False,
            include_edit_file=True,
            include_transcript_deliverables=True,
        )
        self.assertFalse(observed_mutating)
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
