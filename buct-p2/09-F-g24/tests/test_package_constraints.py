#!/usr/bin/env python3
"""统一入口页数约束、case_id 与子进程工作目录的静态回归测试。"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_package as checker


class PackageConstraintTests(unittest.TestCase):
    def sample(self, slide_count=2):
        return {
            "case_id": "c1",
            "slides": [{"slide": number} for number in range(1, slide_count + 1)],
            "task_constraints": {
                "slide_count": 2,
                "min_slides": None,
                "max_slides": None,
                "source": "task.md：固定 2 页",
            },
        }

    def test_valid_metadata_passes(self):
        self.assertEqual(
            checker.check_map_metadata(self.sample(), "c1", 2), []
        )

    def test_task_page_mismatch_fails(self):
        data = self.sample()
        data["task_constraints"]["slide_count"] = 3
        self.assertTrue(checker.check_map_metadata(data, "c1", None))

    def test_expected_slides_mismatch_fails(self):
        self.assertTrue(
            checker.check_map_metadata(self.sample(), "c1", 3)
        )

    def test_case_id_mismatch_fails(self):
        self.assertTrue(
            checker.check_map_metadata(self.sample(), "c2", 2)
        )

    def test_missing_source_fails(self):
        data = self.sample()
        data["task_constraints"]["source"] = ""
        self.assertTrue(checker.check_map_metadata(data, "c1", 2))

    def test_min_max_violation_fails(self):
        data = self.sample()
        data["task_constraints"]["min_slides"] = 3
        self.assertTrue(checker.check_map_metadata(data, "c1", None))

    def test_run_checker_uses_output_as_cwd(self):
        completed = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(checker.subprocess, "run") as run:
            run.return_value = completed
            code = checker.run_checker("x.py", [], Path("/tmp/out"))
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.kwargs["cwd"], "/tmp/out")


if __name__ == "__main__":
    unittest.main()
