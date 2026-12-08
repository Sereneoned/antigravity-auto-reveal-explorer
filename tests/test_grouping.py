"""Unit tests for multi-folder grouping, prioritization, and smart root collapse."""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "plugin" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from config import DEFAULT_CONFIG  # noqa: E402
from grouping import OutputRecord, plan_reveal_targets  # noqa: E402


class TestGrouping(unittest.TestCase):
    def setUp(self) -> None:
        # Use a directory outside %TEMP% semantics only for path shape; plan_reveal_targets doesn't apply temp filter
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _touch(self, rel: str) -> str:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ok", encoding="utf-8")
        return str(p)

    def test_single_folder_multi_select_dedup(self) -> None:
        f1 = self._touch("out/report.docx")
        f2 = self._touch("out/chart.png")
        f3 = self._touch("out/notes.py")
        records = [
            OutputRecord(path=f3, source="tool_write", recorded_at=100.0, mtime=100.0),
            OutputRecord(path=f1, source="transcript_link", recorded_at=101.0, mtime=101.0),
            OutputRecord(path=f1, source="tool_write", recorded_at=102.0, mtime=102.0),
            OutputRecord(path=f2, source="transcript_link", recorded_at=103.0, mtime=103.0),
        ]
        targets = plan_reveal_targets(records, copy.deepcopy(DEFAULT_CONFIG))
        self.assertEqual(len(targets), 1)
        self.assertEqual(os.path.normcase(targets[0].folder), os.path.normcase(str(self.root / "out")))
        self.assertEqual(len(targets[0].items), 3)
        # Deliverables (.docx / .png) should be prioritized ahead of .py
        self.assertEqual(os.path.basename(targets[0].items[-1]), "notes.py")

    def test_smart_collapse_when_exceeding_max_folders(self) -> None:
        f1 = self._touch("my_proj/src/app.py")
        f2 = self._touch("my_proj/tests/test_app.py")
        f3 = self._touch("my_proj/docs/guide.md")
        f4 = self._touch("my_proj/README.md")
        records = [OutputRecord(path=p, source="tool_write", recorded_at=100.0, mtime=100.0) for p in (f1, f2, f3, f4)]

        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["multi_folder"]["max_folders_per_turn"] = 2
        cfg["multi_folder"]["strategy"] = "smart_collapse"

        targets = plan_reveal_targets(records, cfg, workspace_paths=[str(self.root / "my_proj")])
        self.assertEqual(len(targets), 1)
        self.assertTrue(targets[0].collapsed)
        self.assertEqual(
            os.path.normcase(targets[0].folder),
            os.path.normcase(str(self.root / "my_proj")),
        )
        selected_names = {os.path.basename(p) for p in targets[0].items}
        self.assertEqual(selected_names, {"src", "tests", "docs", "README.md"})

    def test_sibling_subfolders_same_project_collapse_even_when_two(self) -> None:
        f1 = self._touch("task_x/src/model.py")
        f2 = self._touch("task_x/scripts/run.py")
        records = [
            OutputRecord(path=f1, source="tool_write", recorded_at=100.0, mtime=100.0),
            OutputRecord(path=f2, source="tool_write", recorded_at=101.0, mtime=101.0),
        ]
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["multi_folder"]["max_folders_per_turn"] = 2
        cfg["multi_folder"]["collapse_same_project_subfolders"] = True

        targets = plan_reveal_targets(records, cfg, workspace_paths=[str(self.root / "task_x")])
        self.assertEqual(len(targets), 1)
        self.assertTrue(targets[0].collapsed)
        self.assertEqual(
            os.path.normcase(targets[0].folder),
            os.path.normcase(str(self.root / "task_x")),
        )
        self.assertEqual({os.path.basename(p) for p in targets[0].items}, {"src", "scripts"})

    def test_latest_only_strategy(self) -> None:
        f1 = self._touch("dir_a/a.py")
        f2 = self._touch("dir_b/b.py")
        f3 = self._touch("dir_c/final.pdf")
        records = [
            OutputRecord(path=f1, source="tool_write", recorded_at=10.0, mtime=10.0),
            OutputRecord(path=f2, source="tool_write", recorded_at=20.0, mtime=20.0),
            OutputRecord(path=f3, source="transcript_link", recorded_at=30.0, mtime=30.0),
        ]
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["multi_folder"]["max_folders_per_turn"] = 1
        cfg["multi_folder"]["strategy"] = "latest_only"

        targets = plan_reveal_targets(records, cfg)
        self.assertEqual(len(targets), 1)
        self.assertEqual(os.path.basename(targets[0].items[0]), "final.pdf")


if __name__ == "__main__":
    unittest.main()
