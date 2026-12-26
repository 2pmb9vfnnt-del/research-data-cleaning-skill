import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_case  # noqa: E402
import series  # noqa: E402


class ComposeArrowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.style = self.root / "style.json"
        self.style.write_text(json.dumps({
            "fonts": ["A"],
            "tokens": {
                "background": "#FFFFFF",
                "conn": "#52606D",
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2, "stroke": "$conn"}},
            },
            "object_rules": {},
        }), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def compose_item(self, item):
        scene = self.root / "scene.json"
        item = dict({"connector_role": "main", "arrow": True}, **item)
        scene.write_text(json.dumps({"width": 100, "height": 100, "items": [item]}), encoding="utf-8")
        out = self.root / "out.svg"
        series.compose(scene, self.style, out)
        return out.read_text(encoding="utf-8")

    def test_arrow_on_line_polyline_path(self):
        for item in (
            {"type": "line", "x1": 0, "y1": 0, "x2": 9, "y2": 9},
            {"type": "polyline", "points": [[0, 0], [9, 9]]},
            {"type": "path", "d": "M 0 0 L 9 9"},
        ):
            svg = self.compose_item(item)
            self.assertIn('marker-end="url(#arrow-52606dff)"', svg)
            self.assertIn('fill="#52606D"', svg)

    def test_arrow_rejected_on_non_connector(self):
        with self.assertRaises(ValueError):
            self.compose_item({"type": "rect", "x": 0, "y": 0, "width": 5, "height": 5})

    def test_arrow_requires_connector_stroke(self):
        self.style.write_text(json.dumps({
            "fonts": ["A"],
            "tokens": {
                "background": "#FFFFFF",
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2}},
            },
            "object_rules": {},
        }), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.compose_item({"type": "path", "d": "M 0 0 L 9 9"})

    def test_missing_background_token_rejected(self):
        self.style.write_text(json.dumps({
            "fonts": ["A"],
            "tokens": {
                "conn": "#52606D",
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2, "stroke": "$conn"}},
            },
            "object_rules": {},
        }), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.compose_item({"type": "line", "x1": 0, "y1": 0, "x2": 9, "y2": 9})


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        inp = self.root / "input"
        inp.mkdir()
        (inp / "case.json").write_text("{}", encoding="utf-8")
        (inp / "task.md").write_text("两个细胞节点，使用 cell.png。", encoding="utf-8")
        (inp / "fig.png").write_bytes(b"fig")
        (inp / "cell.png").write_bytes(b"cell")
        out = self.root / "out"
        out.mkdir()
        (out / "fig1.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<g data-object-key="cell" data-instance-id="fig1.cell.1" '
            'data-asset-id="cell_icon"><image href="../input/cell.png"/></g>'
            "</svg>",
            encoding="utf-8",
        )
        self.plan = {
            "figures": [{
                "id": "fig1", "source_location": "input/fig.png", "operation": "unify",
                "svg": "out/fig1.svg",
                "requirements": [{
                    "object_key": "cell", "asset_id": "cell_icon",
                    "count": 2, "usage": "required",
                }],
            }],
            "input_inventory": {
                "scan_roots": ["input"],
                "files": [
                    {"path": "input/case.json", "kind": "case", "used": True},
                    {"path": "input/task.md", "kind": "task", "used": True},
                    {"path": "input/fig.png", "kind": "figure", "used": True},
                    {"path": "input/cell.png", "kind": "asset", "used": True},
                ],
                "figures": [{"figure_id": "fig1", "source_location": "input/fig.png", "operation": "unify"}],
                "objects": [{
                    "figure_id": "fig1", "object_key": "cell", "asset_id": "cell_icon",
                    "count": 2, "usage": "required",
                    "source_location": "input/task.md", "evidence": "两个细胞节点",
                }],
                "assets": [{"asset_id": "cell_icon", "source_location": "input/cell.png", "used": True}],
            },
        }
        self.amap = {"instances": [{
            "figure_id": "fig1", "instance_id": "fig1.cell.1",
            "object_key": "cell", "asset_id": "cell_icon", "source": "provided",
        }]}

    def tearDown(self):
        self.tmp.cleanup()

    def audit(self, amap=None):
        errors = []
        check_case.audit_inventory(
            self.plan, self.root, lambda code, detail: errors.append(code),
            self.amap if amap is None else amap,
        )
        return errors

    def make_generated(self):
        (self.root / "input" / "cell.png").unlink()
        self.plan["input_inventory"]["files"] = [
            f for f in self.plan["input_inventory"]["files"] if not f["path"].endswith("cell.png")
        ]
        self.plan["input_inventory"]["assets"] = []
        self.plan["input_inventory"]["generated_assets"] = [
            {"asset_id": "cell_icon", "used": True}
        ]
        self.amap["instances"][0]["source"] = "generated"

    def add_allowed(self, used, reason=None):
        task = self.root / "input" / "task.md"
        task.write_text(task.read_text(encoding="utf-8") + " 可选图标。", encoding="utf-8")
        (self.root / "input" / "optional.png").write_bytes(b"optional")
        file_rec = {"path": "input/optional.png", "kind": "asset", "used": used}
        if not used:
            file_rec["reason"] = reason
        self.plan["input_inventory"]["files"].append(file_rec)
        asset_rec = {
            "asset_id": "optional_icon",
            "source_location": "input/optional.png",
            "used": used,
        }
        if not used:
            asset_rec["reason"] = reason
        self.plan["input_inventory"]["assets"].append(asset_rec)
        self.plan["input_inventory"]["objects"].append({
            "figure_id": "fig1", "object_key": "optional", "asset_id": "optional_icon",
            "count": 1, "usage": "allowed",
            "source_location": "input/task.md", "evidence": "可选图标",
        })
        self.plan["figures"][0]["requirements"].append({
            "object_key": "optional", "asset_id": "optional_icon",
            "count": 1, "usage": "allowed",
        })

    def test_inventory_matches_plan(self):
        self.assertEqual(self.audit(), [])

    def test_missing_plan_object_is_reported(self):
        self.plan["figures"][0]["requirements"] = []
        self.assertIn("inventory_coverage", self.audit())

    def test_missing_input_file_is_reported(self):
        self.plan["input_inventory"]["files"] = [
            f for f in self.plan["input_inventory"]["files"] if not f["path"].endswith("case.json")
        ]
        self.assertIn("inventory_file", self.audit())

    def test_evidence_must_exist_in_text_source(self):
        self.plan["input_inventory"]["objects"][0]["evidence"] = "不存在的描述"
        self.assertIn("inventory_evidence", self.audit())

    def test_generated_asset_needs_no_input_file(self):
        self.make_generated()
        self.assertEqual(self.audit(), [])

    def test_generated_asset_map_source_mismatch(self):
        self.make_generated()
        amap = {"instances": [dict(self.amap["instances"][0], source="provided")]}
        self.assertIn("inventory_asset", self.audit(amap))

    def test_unused_generated_asset_is_reported(self):
        self.plan["input_inventory"]["generated_assets"] = [
            {"asset_id": "cell_icon", "used": True},
            {"asset_id": "extra_generated", "used": True},
        ]
        self.assertIn("inventory_asset", self.audit())

    def test_allowed_zero_instances_marked_used_fails(self):
        self.add_allowed(False, "本案例未使用")
        for rec in self.plan["input_inventory"]["assets"]:
            if rec["asset_id"] == "optional_icon":
                rec["used"] = True
        self.assertIn("inventory_asset", self.audit())

    def test_allowed_zero_instances_unused_passes(self):
        self.add_allowed(False, "本案例未使用")
        self.assertEqual(self.audit(), [])


if __name__ == "__main__":
    unittest.main()
