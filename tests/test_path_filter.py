"""Unit tests for path normalization, URI decoding, and scope filtering."""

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
from path_filter import (  # noqa: E402
    classify_path_exclusion,
    file_uri_to_path,
    normalize_local_path,
    unwrap_arg_string,
)


class TestPathFilter(unittest.TestCase):
    def test_unwrap_arg_string(self) -> None:
        self.assertEqual(unwrap_arg_string(r'"C:\\Users\\Alice\\report.pdf"'), r"C:\Users\Alice\report.pdf")
        self.assertEqual(unwrap_arg_string(r"C:\Users\Alice\report.pdf"), r"C:\Users\Alice\report.pdf")
        self.assertIsNone(unwrap_arg_string("   "))
        self.assertIsNone(unwrap_arg_string(None))

    def test_file_uri_to_path_unicode_and_anchor(self) -> None:
        uri = "file:///C:/Users/Alice/Desktop/%E6%B5%8B%E8%AF%95%E6%96%87%E6%A1%A3/report.docx#L10-L20"
        norm = normalize_local_path(uri)
        self.assertEqual(norm, r"C:\Users\Alice\Desktop\测试文档\report.docx")

    def test_file_uri_unc_path(self) -> None:
        p = file_uri_to_path("file://fileserver/share/out.pdf")
        self.assertEqual(p, r"\\fileserver\share\out.pdf")

    def test_brain_vs_workspace_scratch_distinction(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        home = Path.home()
        agy = home / ".gemini" / "antigravity"

        # 1. User project under antigravity/scratch/<proj>/ MUST be allowed!
        user_proj_file = str(agy / "scratch" / "my_cool_app" / "main.py")
        ok, reason = classify_path_exclusion(user_proj_file, cfg)
        self.assertTrue(ok, f"Expected workspace scratch file allowed, got {reason}")

        # 2. Internal brain/<conv>/scratch/ MUST be excluded by default
        brain_scratch = str(agy / "brain" / "conv-123" / "scratch" / "helper.py")
        ok, reason = classify_path_exclusion(
            brain_scratch, cfg, artifact_dir=str(agy / "brain" / "conv-123")
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "brain_scratch")

        # 3. Internal brain/<conv>/implementation_plan.md artifact excluded by default
        brain_artifact = str(agy / "brain" / "conv-123" / "implementation_plan.md")
        ok, reason = classify_path_exclusion(
            brain_artifact, cfg, artifact_dir=str(agy / "brain" / "conv-123"), is_artifact_write=True
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "brain_artifact")

        # 4. .system_generated ALWAYS excluded even if include_artifacts=True
        cfg_art = copy.deepcopy(DEFAULT_CONFIG)
        cfg_art["scope"]["include_artifacts"] = True
        cfg_art["scope"]["include_brain_scratch"] = True
        sysgen = str(agy / "brain" / "conv-123" / ".system_generated" / "logs" / "transcript.jsonl")
        ok, reason = classify_path_exclusion(sysgen, cfg_art)
        self.assertFalse(ok)
        self.assertEqual(reason, "system_generated")

        # 5. With include_artifacts=True, brain artifact IS allowed
        ok, reason = classify_path_exclusion(
            brain_artifact,
            cfg_art,
            artifact_dir=str(agy / "brain" / "conv-123"),
            is_artifact_write=True,
        )
        self.assertTrue(ok, f"Expected artifact allowed when configured, got {reason}")

    def test_noise_dirs_and_extensions_excluded(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        base = os.path.join(str(Path.home()), "Documents", "demo_project")

        ok, reason = classify_path_exclusion(os.path.join(base, "__pycache__", "mod.pyc"), cfg)
        self.assertFalse(ok)
        self.assertIn("exclude_dir", reason)

        ok, reason = classify_path_exclusion(os.path.join(base, "~$report.docx"), cfg)
        self.assertFalse(ok)
        self.assertEqual(reason, "temp_lock_prefix")

        ok, reason = classify_path_exclusion(os.path.join(base, "download.part"), cfg)
        self.assertFalse(ok)
        self.assertIn("exclude_ext", reason)

        ok, reason = classify_path_exclusion(os.path.join(base, "report.docx"), cfg)
        self.assertTrue(ok)

    def test_os_temp_excluded(self) -> None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        tmp_file = os.path.join(tempfile.gettempdir(), "something.txt")
        ok, reason = classify_path_exclusion(tmp_file, cfg)
        self.assertFalse(ok)
        self.assertEqual(reason, "os_temp")


if __name__ == "__main__":
    unittest.main()
