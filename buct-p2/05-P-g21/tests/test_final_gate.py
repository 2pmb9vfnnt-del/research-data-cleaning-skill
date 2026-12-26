import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import final_gate  # noqa: E402


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


class FinalGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.out = self.root / "output"
        self.inp = self.root / "input"
        self.out.mkdir()
        self.inp.mkdir()
        self.task = self.inp / "task.md"
        self.task.write_text("两个细胞节点，从左到右连接。", encoding="utf-8")
        self.svg = self.out / "fig.svg"
        self.svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
        self.paths = {
            "case": self.inp / "case.json",
            "plan": self.root / "plan.json",
            "style": self.out / "style.json",
            "map": self.out / "asset_map.json",
            "result": self.out / "result.json",
            "reconciliation": self.out / "case_reconciliation.json",
            "audit": self.out / "series_audit.json",
        }
        self.case = {
            "case_id": "c1",
            "output_root": str(self.out),
            "output_contract": {"required": ["figures"]},
        }
        self.plan = {
            "case_id": "c1",
            "output_root": str(self.out),
            "output_contract": {"required": ["figures"]},
            "input_inventory": {
                "scan_roots": [str(self.inp)],
                "files": [{"path": str(self.task), "kind": "task", "used": True}],
            },
            "figures": [{
                "id": "fig1",
                "svg": str(self.svg),
                "requirements": [],
                "preserve": {
                    "texts": [],
                    "numbers": [],
                    "baseline": {
                        "nodes": "两个细胞节点",
                        "connections": "一条连接",
                        "direction": "从左到右",
                        "regions": "无指定保留区域",
                    },
                    "visual_checks": [
                        "baseline.nodes", "baseline.connections",
                        "baseline.direction", "baseline.regions",
                    ],
                },
            }],
            "checks": [
                {
                    "requirement_id": f"fig1.baseline.{aspect}",
                    "figure_id": "fig1",
                    "method": "visual",
                    "expected": aspect,
                    "observed": aspect,
                    "source_location": str(self.task),
                    "output_location": str(self.svg),
                    "result": "pass",
                }
                for aspect in ("nodes", "connections", "direction", "regions")
            ],
        }
        self.style = {"case_id": "c1", "tokens": {}}
        self.map = {"case_id": "c1", "instances": []}
        self.result = {
            "case_id": "c1",
            "figures": [str(self.svg)],
            "status": "complete",
            "limitations": [],
        }
        self.reconciliation = {"ok": True, "case_id": "c1", "errors": []}
        self.audit = {"ok": True, "case_id": "c1", "errors": [], "unresolved": []}
        self.save()

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        write_json(self.paths["case"], self.case)
        write_json(self.paths["plan"], self.plan)
        write_json(self.paths["style"], self.style)
        write_json(self.paths["map"], self.map)
        write_json(self.paths["result"], self.result)
        write_json(self.paths["reconciliation"], self.reconciliation)
        write_json(self.paths["audit"], self.audit)
        files = [
            self.svg,
            self.task,
            self.paths["case"],
            self.paths["plan"],
            self.paths["style"],
            self.paths["map"],
            self.paths["result"],
        ]
        for path in files:
            os.utime(path, ns=(1000, 1000))
        os.utime(self.paths["reconciliation"], ns=(2000, 2000))
        os.utime(self.paths["audit"], ns=(3000, 3000))

    def evaluate(self):
        return final_gate.evaluate(SimpleNamespace(
            case=str(self.paths["case"]),
            plan=str(self.paths["plan"]),
            style=str(self.paths["style"]),
            map=str(self.paths["map"]),
            result=str(self.paths["result"]),
            reconciliation=str(self.paths["reconciliation"]),
            audit=str(self.paths["audit"]),
        ))

    def codes(self):
        report = self.evaluate()
        return report, [item["code"] for item in report["errors"]]

    def test_valid_case_passes(self):
        report, _ = self.codes()
        self.assertTrue(report["ok"], report["errors"])

    def test_output_path_escape_fails(self):
        self.plan["figures"][0]["svg"] = str(self.root / "outside.svg")
        self.save()
        _, codes = self.codes()
        self.assertIn("path_escape", codes)

    def test_style_outside_output_root_fails(self):
        self.paths["style"] = self.root / "style.json"
        self.save()
        _, codes = self.codes()
        self.assertIn("path_escape", codes)

    def test_missing_baseline_aspect_fails(self):
        del self.plan["figures"][0]["preserve"]["baseline"]["direction"]
        self.save()
        _, codes = self.codes()
        self.assertIn("baseline", codes)

    def test_missing_baseline_check_fails(self):
        self.plan["checks"] = self.plan["checks"][1:]
        self.save()
        _, codes = self.codes()
        self.assertIn("baseline_check", codes)

    def test_reconciliation_failure_blocks(self):
        self.reconciliation = {"ok": False, "case_id": "c1", "errors": [{"code": "x"}]}
        self.save()
        _, codes = self.codes()
        self.assertIn("reconciliation_failed", codes)

    def test_stale_reconciliation_fails(self):
        self.save()
        os.utime(self.paths["reconciliation"], ns=(500, 500))
        _, codes = self.codes()
        self.assertIn("stale_reconciliation", codes)

    def test_modified_input_invalidates_both_reports(self):
        os.utime(self.task, ns=(4000, 4000))
        _, codes = self.codes()
        self.assertIn("stale_reconciliation", codes)
        self.assertIn("stale_audit", codes)


if __name__ == "__main__":
    unittest.main()
