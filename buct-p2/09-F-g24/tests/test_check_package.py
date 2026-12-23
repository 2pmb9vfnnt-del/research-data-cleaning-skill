#!/usr/bin/env python3
"""统一入口日志规则的静态回归测试。"""

import copy
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_package as checker


class PackageLogTests(unittest.TestCase):
    def logs(self, status="complete"):
        if status == "complete":
            efficiency = {
                "case_id": "c1", "pages_total": 2, "rework_pages": 0,
                "reorder_moves": 0, "export_rounds": 1,
                "render_check_rounds": 1, "rollbacks": 0,
                "manual_interventions": None,
                "notes": "manual_interventions=null：无法观测人工修改",
            }
        else:
            efficiency = {
                "case_id": "c1", "pages_total": None, "rework_pages": None,
                "reorder_moves": None, "export_rounds": 0,
                "render_check_rounds": 0, "rollbacks": 0,
                "manual_interventions": None,
                "notes": (
                    "pages_total=null：无演示稿；rework_pages=null：未完整导出；"
                    "reorder_moves=null：未形成页序；"
                    "manual_interventions=null：无法观测"
                ),
            }
        run_log = {
            "case_id": "c1", "mode": "generation", "status": status,
            "events": [{"stage": "delivery",
                        "status": "done" if status == "complete" else "failed",
                        "detail": "测试事件"}],
        }
        return efficiency, run_log

    def check(self, status, efficiency=None, run_log=None, final_count=2):
        default_eff, default_run = self.logs(status)
        return checker.check_logs(
            efficiency or default_eff,
            run_log or default_run,
            status, "c1", final_count,
            {"pdf_exported": status == "complete",
             "page_check_done": status == "complete"},
        )

    def test_complete_logs_pass(self):
        self.assertEqual(self.check("complete"), [])

    def test_failed_logs_pass(self):
        self.assertEqual(self.check("failed", final_count=None), [])

    def test_partial_logs_pass(self):
        efficiency, run_log = self.logs("partial")
        efficiency["export_rounds"] = 1
        efficiency["notes"] += "；pages_total=null：无最终版本"
        self.assertEqual(
            self.check("partial", efficiency, run_log, final_count=None), []
        )

    def test_missing_field_fails(self):
        efficiency, _ = self.logs()
        del efficiency["notes"]
        self.assertTrue(self.check("complete", efficiency=efficiency))

    def test_page_count_mismatch_fails(self):
        self.assertTrue(self.check("complete", final_count=3))

    def test_null_without_reason_fails(self):
        efficiency, _ = self.logs()
        efficiency["manual_interventions"] = None
        efficiency["notes"] = "无"
        self.assertTrue(self.check("complete", efficiency=efficiency))

    def test_failed_with_page_count_fails(self):
        efficiency, _ = self.logs()
        efficiency["pages_total"] = 2
        self.assertTrue(
            self.check("failed", efficiency=efficiency, final_count=None)
        )

    def test_status_mismatch_fails(self):
        _, run_log = self.logs()
        run_log["status"] = "partial"
        self.assertTrue(self.check("complete", run_log=run_log))

    def test_zero_export_with_pdf_flag_fails(self):
        efficiency, _ = self.logs()
        efficiency["export_rounds"] = 0
        self.assertTrue(self.check("complete", efficiency=efficiency))


if __name__ == "__main__":
    unittest.main()
