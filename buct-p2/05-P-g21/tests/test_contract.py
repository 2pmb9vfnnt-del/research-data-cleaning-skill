import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_case  # noqa: E402
import series  # noqa: E402


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "ok.txt").write_text("x", encoding="utf-8")
        (self.root / "empty.txt").write_text("", encoding="utf-8")
        (self.root / "dir").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_schema(self, value, spec):
        errors, unresolved = [], []
        series.validate_schema(
            value, spec, "result", self.root,
            lambda code, detail: errors.append(code),
            lambda code, detail: unresolved.append(code),
        )
        return errors, unresolved

    def file_schema(self):
        return {
            "type": "object",
            "required": ["f"],
            "properties": {"f": {"type": "string", "format": "file"}},
        }

    def test_file_accepts_nonempty_regular_file(self):
        errors, _ = self.run_schema({"f": "ok.txt"}, self.file_schema())
        self.assertEqual(errors, [])

    def test_file_rejects_directory(self):
        errors, _ = self.run_schema({"f": "dir"}, self.file_schema())
        self.assertIn("contract_file", errors)

    def test_file_rejects_empty_file(self):
        errors, _ = self.run_schema({"f": "empty.txt"}, self.file_schema())
        self.assertIn("contract_file", errors)

    def test_file_rejects_missing_file(self):
        errors, _ = self.run_schema({"f": "missing.txt"}, self.file_schema())
        self.assertIn("contract_file", errors)

    def test_nested_required_field(self):
        schema = {
            "type": "object",
            "required": ["outer"],
            "properties": {
                "outer": {
                    "type": "object",
                    "required": ["inner"],
                    "properties": {"inner": {"type": "string"}},
                }
            },
        }
        errors, _ = self.run_schema({"outer": {}}, schema)
        self.assertIn("contract_required", errors)


class RoleConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.svgs = []
        for index, color in enumerate(("#111111", "#222222"), start=1):
            path = self.root / f"fig{index}.svg"
            path.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                f'<text data-text-role="label" font-family="A" font-size="12" fill="{color}">x</text>'
                "</svg>",
                encoding="utf-8",
            )
            self.svgs.append(path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_role_color_drift_fails(self):
        style = {
            "fonts": ["A"],
            "tokens": {
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2}},
            },
        }
        plan = {"figures": [
            {"id": "f1", "svg": str(self.svgs[0])},
            {"id": "f2", "svg": str(self.svgs[1])},
        ]}
        errors = []
        check_case.audit_svg_checks(
            plan, style, self.root, lambda code, detail: errors.append(code)
        )
        self.assertIn("cross_figure_role", errors)


class SeriesAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ("figures", "assets", "src"):
            (self.root / name).mkdir()
        self.src = self.root / "src" / "a.png"
        self.src.write_bytes(b"asset")
        self.asset = self.root / "assets" / "a.png"
        self.asset.write_bytes(b"asset")
        self.svg = self.root / "figures" / "fig1.svg"
        self.svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            '<defs><marker id="arrow-52606dff" viewBox="0 0 10 10">'
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="#52606D"/></marker></defs>'
            '<g data-object-key="cell" data-instance-id="fig1.cell.1" data-asset-id="cell_asset" '
            'data-style=\'{"fill":"#D9E8F5","stroke":"#1F2933"}\' fill="#D9E8F5" stroke="#1F2933">'
            '<image x="0" y="0" width="10" height="10" href="../assets/a.png"/></g>'
            '<line x1="0" y1="0" x2="10" y2="10" stroke="#52606D" stroke-width="2" '
            'data-connector-role="main" marker-end="url(#arrow-52606dff)"/>'
            "</svg>",
            encoding="utf-8",
        )
        self.style = {
            "case_id": "case-T",
            "fonts": ["A"],
            "tokens": {
                "ink": "#1F2933",
                "light": "#D9E8F5",
                "conn": "#52606D",
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2, "stroke": "$conn"}},
            },
            "object_rules": {"cell": {"fill": "$light", "stroke": "$ink"}},
        }
        self.plan = {
            "case_id": "case-T",
            "output_contract": {"required": ["figures"], "properties": {"figures": {"type": "array"}}},
            "figures": [{
                "id": "fig1",
                "svg": "figures/fig1.svg",
                "requirements": [
                    {"object_key": "cell", "asset_id": "cell_asset", "count": 1, "usage": "required"}
                ],
                "preserve": {"texts": [], "numbers": [], "visual_checks": ["objects"]},
            }],
            "checks": [
                {
                    "requirement_id": "fig1.objects",
                    "figure_id": "fig1",
                    "method": "visual",
                    "expected": "对象保留",
                    "observed": "已核对",
                    "source_location": str(self.src),
                    "output_location": str(self.svg),
                    "result": "pass",
                },
                {
                    "requirement_id": "series.style",
                    "figure_id": "series",
                    "method": "visual",
                    "expected": "跨图一致",
                    "observed": "已核对",
                    "source_location": str(self.src),
                    "output_location": str(self.svg),
                    "result": "pass",
                },
            ],
        }
        self.amap = {
            "case_id": "case-T",
            "instances": [{
                "instance_id": "fig1.cell.1",
                "figure_id": "fig1",
                "object_key": "cell",
                "asset_id": "cell_asset",
                "asset_path": "assets/a.png",
                "source": "provided",
                "source_location": "src/a.png",
                "output_location": "figures/fig1.svg#data-instance-id=fig1.cell.1",
                "style": {"fill": "#D9E8F5", "stroke": "#1F2933"},
            }],
        }
        self.result = {"case_id": "case-T", "figures": ["figures/fig1.svg"], "status": "complete"}
        self.paths = {}
        for name, obj in (
            ("plan", self.plan), ("style", self.style),
            ("map", self.amap), ("result", self.result),
        ):
            path = self.root / f"{name}.json"
            path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            self.paths[name] = path

    def tearDown(self):
        self.tmp.cleanup()

    def run_audit(self):
        report = self.root / "audit.json"
        code = series.audit(SimpleNamespace(
            plan=str(self.paths["plan"]),
            style=str(self.paths["style"]),
            map=str(self.paths["map"]),
            result=str(self.paths["result"]),
            report=str(report),
        ))
        data = json.loads(report.read_text(encoding="utf-8"))
        return code, [item["code"] for item in data["errors"]]

    def test_base_case_passes(self):
        code, errors = self.run_audit()
        self.assertEqual(code, 0, errors)

    def test_provided_asset_tamper_fails(self):
        self.asset.write_bytes(b"tampered")
        code, errors = self.run_audit()
        self.assertNotEqual(code, 0)
        self.assertIn("provided_digest", errors)

    def test_image_outside_object_group_fails(self):
        svg = self.svg.read_text(encoding="utf-8").replace(
            "</svg>", '<image x="0" y="0" width="5" height="5" href="../assets/a.png"/></svg>'
        )
        self.svg.write_text(svg, encoding="utf-8")
        code, errors = self.run_audit()
        self.assertNotEqual(code, 0)
        self.assertIn("unmapped_image", errors)

    def test_arrow_marker_color_mismatch_fails(self):
        svg = self.svg.read_text(encoding="utf-8").replace('fill="#52606D"', 'fill="#1F2933"')
        self.svg.write_text(svg, encoding="utf-8")
        code, errors = self.run_audit()
        self.assertNotEqual(code, 0)
        self.assertIn("arrow_marker", errors)


if __name__ == "__main__":
    unittest.main()
