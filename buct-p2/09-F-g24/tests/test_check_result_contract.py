#!/usr/bin/env python3
"""check_result_contract.py 的静态回归测试。"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_result_contract as checker


class ContractCheckTests(unittest.TestCase):
    def invoke(self, contract, result, record=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case_path = root / "case.json"
            result_path = root / "result.json"
            record_path = root / "failure_record.json"
            case_path.write_text(
                json.dumps({"case_id": "c1", "output_contract": contract}),
                encoding="utf-8",
            )
            result_path.write_text(json.dumps(result), encoding="utf-8")
            argv = ["check_result_contract.py", "--case", str(case_path),
                    "--result", str(result_path)]
            if record is not None:
                record_path.write_text(json.dumps(record), encoding="utf-8")
                argv += ["--failure-record", str(record_path)]
            with mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                return checker.main()

    def test_schema_fields_named_title_and_type(self):
        contract = {"type": "object", "properties": {
            "title": {"type": "string"}, "type": {"type": "string"}}}
        self.assertEqual(
            self.invoke(contract, {"case_id": "c1", "title": "x", "type": "y"}), 0
        )

    def test_alias_mapping_missing_same_name_field_returns_one(self):
        contract = {"fields": {"title": "string", "type": "string", "slides": "array"}}
        self.assertEqual(
            self.invoke(contract, {"case_id": "c1", "type": "y", "slides": []}), 1
        )
        self.assertEqual(
            self.invoke(contract, {"case_id": "c1", "title": "x", "type": "y", "slides": []}),
            0,
        )

    def test_ambiguous_shape_returns_two(self):
        self.assertEqual(self.invoke({"fields": 12}, {"case_id": "c1", "result": "x"}), 2)
        self.assertEqual(self.invoke({"properties": "not-object"}, {"case_id": "c1"}), 2)
        self.assertEqual(
            self.invoke({"title": "x", "description": "y", "type": "object"},
                        {"case_id": "c1"}), 2
        )

    def failure_case(self):
        contract = {"properties": {
            "slides": {"type": "array"}, "deck": {"type": "string"}}}
        result = {"case_id": "c1", "slides": None, "deck": None}
        record = {
            "case_id": "c1", "status": "failed", "artifact_level": "none",
            "stage": "source_read", "category": "missing_material",
            "reason": "论文缺失", "blockers": ["论文 PDF 不存在"],
            "missing_items": ["/input/paper.pdf"],
            "blocked_fields": {"slides": "无论文", "deck": "无来源"},
            "existing_artifacts": [], "limits": "未生成演示稿",
        }
        return contract, result, record

    def test_valid_failure_record(self):
        contract, result, record = self.failure_case()
        self.assertEqual(self.invoke(contract, result, record), 0)

    def test_blocked_field_must_be_null(self):
        contract, result, record = self.failure_case()
        result["slides"] = []
        self.assertEqual(self.invoke(contract, result, record), 1)

    def test_missing_material_requires_items(self):
        contract, result, record = self.failure_case()
        record["missing_items"] = []
        self.assertEqual(self.invoke(contract, result, record), 1)

    def test_unknown_category_and_field_fail(self):
        contract, result, record = self.failure_case()
        record["category"] = "other"
        self.assertEqual(self.invoke(contract, result, record), 1)
        contract, result, record = self.failure_case()
        record["blocked_fields"]["unknown"] = "原因"
        self.assertEqual(self.invoke(contract, result, record), 1)


if __name__ == "__main__":
    unittest.main()
