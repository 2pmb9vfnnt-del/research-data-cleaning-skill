#!/usr/bin/env python3
"""统一入口端到端回归：子进程覆盖三种状态与相对路径。

数据均为测试夹具，不是案例结果；只核对校验器返回码与状态联动环节。
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ENTRY = SCRIPTS / "check_package.py"


class PackageEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / "output"
        self.output.mkdir()
        self.case = self.root / "case.json"
        self.write(self.case, {
            "case_id": "c1",
            "output_contract": {"properties": {
                "slides": {"type": "array"}, "deck": {"type": "string"}}},
        })
        (self.output / "paper.pdf").write_bytes(b"%PDF-1.4\n")
        (self.output / "deck-v01.pptx").write_bytes(b"pptx")
        (self.output / "deck.pdf").write_bytes(b"%PDF-1.4\n")
        for number in (1, 2):
            (self.output / f"slide-{number}.png").write_bytes(b"png")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, data):
        Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_entry(self, cwd):
        command = [
            sys.executable, str(ENTRY),
            "--case", str(self.case), "--output", str(self.output),
        ]
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False, cwd=str(cwd),
        )
        return completed.returncode, completed.stderr

    def write_package(self, status):
        complete = status == "complete"
        pages = []
        for number in (1, 2):
            item = {"slide": number, "png": f"slide-{number}.png"}
            if complete:
                item.update({
                    "overflow": False, "clipping": False,
                    "font_substitution": "无", "template_deviation": "无",
                })
            pages.append(item)
        self.write(self.output / "render_manifest.json", {
            "version": "v01", "renderer": "test-renderer",
            "pdf": "deck.pdf" if complete else None,
            "page_count": 2 if complete else 0,
            "pages": pages if complete else [],
            "pdf_exported": complete, "page_check_done": complete,
            "notes_checked": complete,
        })
        self.write(self.output / "page_diff.json", {
            "from_version": "none", "to_version": "v01",
            "base_slide_count": 0, "target_slide_count": 2,
            "links": [
                {"before": None, "after": number, "change": "add",
                 "objects": [], "reason": "新生成页面", "evidence": [],
                 "render_checked": complete}
                for number in (1, 2)
            ],
        })
        self.write(self.output / "page_lineage.json", {
            "case_id": "c1", "original_version": None, "final_version": "v01",
            "original_slide_count": 0, "final_slide_count": 2,
            "links": [
                {"from": None, "to": number, "change": "add",
                 "reason": "新生成页面", "evidence": []}
                for number in (1, 2)
            ],
        })
        self.write(self.output / "versions.json", {
            "final": "v01",
            "versions": [{
                "id": "v01", "base": None, "deck": "deck-v01.pptx",
                "slide_count": 2, "page_diff": "page_diff.json",
                "render": "render_manifest.json" if complete else None,
                "status": "final",
            }],
        })
        self.write(self.output / "evidence_map.json", {
            "case_id": "c1",
            "task_constraints": {
                "slide_count": 2, "min_slides": None, "max_slides": None,
                "source": "task.md：固定 2 页",
            },
            "sources": [{
                "id": "S1", "file": "paper.pdf",
                "locator": "p. 1 Fig. 1", "supports": "测试依据",
                "extraction": "pdf-text", "uncertainty": "无",
            }],
            "slides": [
                {"slide": 1, "kind": "navigation", "role": "title",
                 "claim": "封面", "evidence": [], "assets": [],
                 "layout": "Title Slide", "notes": "开场"},
                {"slide": 2, "kind": "content", "role": "result",
                 "claim": "主张", "evidence": ["S1"], "assets": [],
                 "layout": "Title and Content", "notes": "讲解"},
            ],
        })
        self.write(self.output / "result.json", {
            "case_id": "c1", "status": status,
            "slides": [], "deck": "deck-v01.pptx",
        })
        if complete:
            efficiency = {
                "case_id": "c1", "pages_total": 2, "rework_pages": 0,
                "reorder_moves": 0, "export_rounds": 1,
                "render_check_rounds": 1, "rollbacks": 0,
                "manual_interventions": None,
                "notes": "manual_interventions=null：无法观测",
            }
            events = [{"stage": "delivery", "status": "done", "detail": "完成"}]
        else:
            efficiency = {
                "case_id": "c1", "pages_total": 2, "rework_pages": None,
                "reorder_moves": 0, "export_rounds": 0,
                "render_check_rounds": 0, "rollbacks": 0,
                "manual_interventions": None,
                "notes": (
                    "rework_pages=null：未完整导出；"
                    "manual_interventions=null：无法观测"
                ),
            }
            events = [
                {"stage": "draft", "status": "partial", "detail": "初稿待导出"}
            ]
        self.write(self.output / "efficiency_log.json", efficiency)
        self.write(self.output / "run_log.json", {
            "case_id": "c1", "mode": "generation", "status": status,
            "events": events,
        })

    def test_complete_package_from_other_cwd_passes(self):
        self.write_package("complete")
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 0, err)

    def test_partial_package_selects_partial_checks(self):
        self.write_package("partial")
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 0, err)

    def test_complete_claiming_overflow_fails(self):
        self.write_package("complete")
        path = self.output / "render_manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["pages"][0]["overflow"] = True
        self.write(path, data)
        code, _ = self.run_entry(self.root)
        self.assertEqual(code, 1)

    def test_failed_zero_artifact_package_passes(self):
        self.write(self.output / "result.json", {
            "case_id": "c1", "status": "failed", "slides": None, "deck": None,
        })
        self.write(self.output / "failure_record.json", {
            "case_id": "c1", "status": "failed", "artifact_level": "none",
            "stage": "source_read", "category": "missing_material",
            "reason": "论文缺失", "blockers": ["论文 PDF 不存在"],
            "missing_items": ["/input/paper.pdf"],
            "blocked_fields": {"slides": "无论文", "deck": "无来源"},
            "existing_artifacts": ["run_log.json"], "limits": "未生成演示稿",
        })
        self.write(self.output / "efficiency_log.json", {
            "case_id": "c1", "pages_total": None, "rework_pages": None,
            "reorder_moves": None, "export_rounds": 0,
            "render_check_rounds": 0, "rollbacks": 0,
            "manual_interventions": None,
            "notes": (
                "pages_total=null：无演示稿；rework_pages=null：未完整导出；"
                "reorder_moves=null：未形成页序；"
                "manual_interventions=null：无法观测"
            ),
        })
        self.write(self.output / "run_log.json", {
            "case_id": "c1", "mode": "generation", "status": "failed",
            "events": [
                {"stage": "source_read", "status": "failed", "detail": "论文缺失"}
            ],
        })
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 0, err)

    def test_failed_with_shell_map_fails(self):
        self.write(self.output / "result.json", {
            "case_id": "c1", "status": "failed", "slides": None, "deck": None,
        })
        self.write(self.output / "evidence_map.json", {})
        code, _ = self.run_entry(self.root)
        self.assertEqual(code, 1)

    def test_non_string_status_returns_one_without_traceback(self):
        self.write(self.output / "result.json", {
            "case_id": "c1", "status": ["complete"],
            "slides": [], "deck": "deck-v01.pptx",
        })
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 1)
        self.assertIn("result.status", err)
        self.assertNotIn("Traceback", err)

    def test_missing_result_returns_two(self):
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 2)
        self.assertIn("result.json", err)

    def test_invalid_result_json_returns_two(self):
        (self.output / "result.json").write_text("{", encoding="utf-8")
        code, err = self.run_entry(self.root)
        self.assertEqual(code, 2)
        self.assertIn("result.json", err)


if __name__ == "__main__":
    unittest.main()
