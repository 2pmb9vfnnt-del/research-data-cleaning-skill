import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def write_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def run_script(name, *args):
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *[str(arg) for arg in args]],
        capture_output=True,
        text=True,
    )
    try:
        data = json.loads(proc.stdout)
    except Exception:
        data = {"stdout": proc.stdout, "stderr": proc.stderr}
    return proc.returncode, data


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inp = self.root / "input"
        self.out = self.root / "output"
        self.work = self.root / "work"
        for path in (self.inp / "figures", self.out / "assets", self.out / "figures", self.work):
            path.mkdir(parents=True, exist_ok=True)

        self.case_id = "case-E2E"
        self.case = self.inp / "case.json"
        self.task = self.inp / "task.md"
        self.fig = self.inp / "figures" / "fig1.png"
        self.task.write_text("一个细胞对象，标签为细胞与 2。", encoding="utf-8")
        self.fig.write_bytes(b"source")

        self.gen = self.out / "assets" / "gen.png"
        self.gen.write_bytes(b"generated")
        digest = hashlib.sha256(self.gen.read_bytes()).hexdigest()

        self.style_path = self.out / "style.json"
        self.map_path = self.out / "asset_map.json"
        self.result_path = self.out / "result.json"
        self.svg = self.out / "figures" / "fig1.svg"
        self.scene = self.work / "scene.json"
        self.plan = self.work / "series_plan.json"
        self.reconciliation = self.out / "case_reconciliation.json"
        self.raw_audit = self.out / "series_audit_raw.json"
        self.audit = self.out / "series_audit.json"
        self.gate_report = self.out / "final_gate.json"

        contract = {
            "required": ["case_id", "figures", "style_config", "asset_map", "status", "limitations"],
            "properties": {
                "figures": {"type": "array", "items": {"type": "string", "format": "file"}},
                "style_config": {"type": "string", "format": "file"},
                "asset_map": {"type": "string", "format": "file"},
                "status": {"type": "string"},
                "limitations": {"type": "array", "items": {"type": "string"}},
            },
        }
        write_json(self.case, {
            "case_id": self.case_id,
            "output_root": str(self.out),
            "output_contract": contract,
        })
        write_json(self.style_path, {
            "version": 1,
            "case_id": self.case_id,
            "sources": [{"path": str(self.task), "scope": "example"}],
            "fonts": ["Arial"],
            "tokens": {
                "background": "#FFFFFF",
                "ink": "#1F2933",
                "light": "#D9E8F5",
                "connector": "#52606D",
                "text_roles": {"label": {"font": "Arial", "size": 12, "fill": "$ink"}},
                "connector_roles": {"main": {"stroke_width": 2, "stroke": "$connector"}},
            },
            "object_rules": {"cell": {"fill": "$light", "stroke": "$ink"}},
        })
        write_json(self.scene, {
            "width": 240,
            "height": 120,
            "background": "$background",
            "items": [
                {
                    "type": "g",
                    "object_key": "cell",
                    "instance_id": "fig1.cell.1",
                    "asset_id": "cell_gen",
                    "transform": "translate(10 10)",
                    "items": [{"type": "image", "x": 0, "y": 0, "width": 80, "height": 80, "href": "../assets/gen.png"}],
                },
                {"type": "text", "x": 120, "y": 40, "value": "细胞", "text_role": "label"},
                {"type": "text", "x": 120, "y": 70, "value": "2", "text_role": "label"},
                {"type": "text", "x": 150, "y": 70, "value": "2", "text_role": "label"},
            ],
        })
        checks = []
        for aspect in ("nodes", "connections", "direction", "regions"):
            checks.append({
                "requirement_id": f"fig1.baseline.{aspect}",
                "figure_id": "fig1",
                "method": "visual",
                "expected": aspect,
                "observed": aspect,
                "source_location": str(self.fig),
                "output_location": str(self.svg),
                "result": "pass",
            })
        checks.append({
            "requirement_id": "series.style",
            "figure_id": "series",
            "method": "visual",
            "expected": "跨图角色一致",
            "observed": "示例",
            "source_location": str(self.fig),
            "output_location": str(self.svg),
            "result": "pass",
        })
        write_json(self.plan, {
            "case_id": self.case_id,
            "output_contract": contract,
            "output_root": str(self.out),
            "input_inventory": {
                "scan_roots": [str(self.inp)],
                "files": [
                    {"path": str(self.case), "kind": "case", "used": True},
                    {"path": str(self.task), "kind": "task", "used": True},
                    {"path": str(self.fig), "kind": "figure", "used": True},
                ],
                "figures": [{"figure_id": "fig1", "source_location": str(self.fig), "operation": "unify"}],
                "objects": [{
                    "figure_id": "fig1",
                    "object_key": "cell",
                    "asset_id": "cell_gen",
                    "count": 1,
                    "usage": "required",
                    "source_location": str(self.task),
                    "evidence": "一个细胞对象",
                }],
                "assets": [],
                "generated_assets": [{
                    "asset_id": "cell_gen",
                    "used": True,
                    "generation": {
                        "tool": "test-image-tool",
                        "prompt": "生成细胞图标",
                        "sha256": digest,
                    },
                }],
            },
            "figures": [{
                "id": "fig1",
                "operation": "unify",
                "source_location": str(self.fig),
                "svg": str(self.svg),
                "preserve": {
                    "texts": ["细胞"],
                    "numbers": ["2", "2"],
                    "baseline": {
                        "nodes": "一个细胞对象",
                        "connections": "无连接",
                        "direction": "无方向性",
                        "regions": "无指定保留区域",
                    },
                    "visual_checks": [
                        "baseline.nodes",
                        "baseline.connections",
                        "baseline.direction",
                        "baseline.regions",
                    ],
                },
                "requirements": [{
                    "object_key": "cell",
                    "asset_id": "cell_gen",
                    "count": 1,
                    "usage": "required",
                }],
            }],
            "checks": checks,
        })
        write_json(self.map_path, {
            "version": 1,
            "case_id": self.case_id,
            "instances": [{
                "instance_id": "fig1.cell.1",
                "figure_id": "fig1",
                "object_key": "cell",
                "asset_id": "cell_gen",
                "asset_path": "assets/gen.png",
                "source": "generated",
                "source_location": "generated:cell_gen",
                "output_location": "figures/fig1.svg#data-instance-id=fig1.cell.1",
                "style": {"fill": "#D9E8F5", "stroke": "#1F2933"},
            }],
            "differences": [],
        })
        write_json(self.result_path, {
            "case_id": self.case_id,
            "figures": [str(self.svg)],
            "style_config": str(self.style_path),
            "asset_map": str(self.map_path),
            "status": "complete",
            "limitations": [],
        })

    def tearDown(self):
        self.tmp.cleanup()

    def run_gate(self):
        return run_script(
            "final_gate.py",
            "--plan", self.plan,
            "--case", self.case,
            "--style", self.style_path,
            "--map", self.map_path,
            "--result", self.result_path,
            "--reconciliation", self.reconciliation,
            "--audit", self.audit,
            "--report", self.gate_report,
        )

    def run_chain(self):
        code, _ = run_script("series.py", "compose", "--scene", self.scene, "--style", self.style_path, "--out", self.svg)
        self.assertEqual(code, 0)
        code, rec = run_script(
            "check_case.py",
            "--plan", self.plan,
            "--case", self.case,
            "--style", self.style_path,
            "--map", self.map_path,
            "--result", self.result_path,
            "--report", self.reconciliation,
        )
        self.assertEqual(code, 0, rec)
        code, raw = run_script(
            "series.py", "audit",
            "--plan", self.plan,
            "--style", self.style_path,
            "--map", self.map_path,
            "--result", self.result_path,
            "--report", self.raw_audit,
        )
        self.assertEqual(code, 0, raw)
        code, aud = run_script(
            "verify_extra.py",
            "--plan", self.plan,
            "--map", self.map_path,
            "--audit", self.raw_audit,
            "--report", self.audit,
        )
        self.assertEqual(code, 0, aud)
        code, gate = self.run_gate()
        self.assertEqual(code, 0, gate)
        return rec, aud, gate

    def test_full_chain_passes(self):
        rec, aud, gate = self.run_chain()
        self.assertTrue(rec["ok"])
        self.assertTrue(aud["ok"])
        self.assertTrue(gate["ok"])

    def test_stale_reconciliation_blocked(self):
        self.run_chain()
        os.utime(self.reconciliation, ns=(1, 1))
        code, gate = self.run_gate()
        self.assertNotEqual(code, 0)
        self.assertIn("stale_reconciliation", [item["code"] for item in gate["errors"]])

    def test_missing_contract_field_blocked(self):
        self.run_chain()
        result = json.loads(self.result_path.read_text(encoding="utf-8"))
        del result["style_config"]
        write_json(self.result_path, result)
        code, report = run_script(
            "series.py", "audit",
            "--plan", self.plan,
            "--style", self.style_path,
            "--map", self.map_path,
            "--result", self.result_path,
            "--report", self.raw_audit,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("contract_required", [item["code"] for item in report["errors"]])

    def test_output_path_escape_blocked(self):
        self.run_chain()
        plan = json.loads(self.plan.read_text(encoding="utf-8"))
        plan["figures"][0]["svg"] = str(self.fig)
        write_json(self.plan, plan)
        code, gate = self.run_gate()
        self.assertNotEqual(code, 0)
        self.assertIn("path_escape", [item["code"] for item in gate["errors"]])

    def test_number_counts_are_multiset(self):
        self.run_chain()
        text = self.svg.read_text(encoding="utf-8")
        self.svg.write_text(text.replace(">2<", "><", 1), encoding="utf-8")
        code, report = run_script(
            "verify_extra.py",
            "--plan", self.plan,
            "--map", self.map_path,
            "--audit", self.raw_audit,
            "--report", self.audit,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("preserve_number_count", [item["code"] for item in report["errors"]])

    def test_generated_record_and_digest_are_bound(self):
        self.run_chain()
        plan = json.loads(self.plan.read_text(encoding="utf-8"))
        generation = plan["input_inventory"]["generated_assets"][0]["generation"]
        del plan["input_inventory"]["generated_assets"][0]["generation"]
        write_json(self.plan, plan)
        code, report = run_script(
            "verify_extra.py",
            "--plan", self.plan,
            "--map", self.map_path,
            "--audit", self.raw_audit,
            "--report", self.audit,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("generated_record", [item["code"] for item in report["errors"]])
        plan["input_inventory"]["generated_assets"][0]["generation"] = {
            "tool": generation["tool"],
            "prompt": generation["prompt"],
            "sha256": "0" * 64,
        }
        write_json(self.plan, plan)
        code, report = run_script(
            "verify_extra.py",
            "--plan", self.plan,
            "--map", self.map_path,
            "--audit", self.raw_audit,
            "--report", self.audit,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("generated_digest", [item["code"] for item in report["errors"]])


if __name__ == "__main__":
    unittest.main()
