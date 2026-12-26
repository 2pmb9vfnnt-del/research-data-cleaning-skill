import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_case  # noqa: E402
import series  # noqa: E402


class ConnectorRoleGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.style_path = self.root / "style.json"
        self.style = {
            "fonts": ["A"],
            "tokens": {
                "background": "#FFFFFF",
                "conn": "#52606D",
                "text_roles": {"label": {"font": "A", "size": 12}},
                "connector_roles": {"main": {"stroke_width": 2, "stroke": "$conn"}},
            },
            "object_rules": {},
        }
        self.style_path.write_text(json.dumps(self.style), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def compose_scene(self, scene):
        scene_path = self.root / "scene.json"
        scene_path.write_text(json.dumps(scene), encoding="utf-8")
        out = self.root / "out.svg"
        series.compose(scene_path, self.style_path, out)
        return out

    def test_arrowless_connectors_without_role_rejected(self):
        items = (
            {"type": "line", "x1": 0, "y1": 0, "x2": 9, "y2": 9},
            {"type": "polyline", "points": [[0, 0], [9, 9]]},
            {"type": "path", "d": "M 0 0 L 9 9"},
        )
        for item in items:
            with self.subTest(item=item["type"]):
                with self.assertRaises(ValueError):
                    self.compose_scene({"width": 100, "height": 100, "items": [item]})

    def test_explicit_non_token_background_rejected(self):
        scene = {
            "width": 100,
            "height": 100,
            "background": "#000000",
            "items": [],
        }
        with self.assertRaises(ValueError):
            self.compose_scene(scene)

    def test_indirect_background_token_rejected(self):
        self.style["tokens"]["other"] = "#000000"
        self.style_path.write_text(json.dumps(self.style), encoding="utf-8")
        scene = {
            "width": 100,
            "height": 100,
            "background": "$other",
            "items": [],
        }
        with self.assertRaises(ValueError):
            self.compose_scene(scene)

    def test_background_token_and_omission_allowed(self):
        for scene in (
            {"width": 100, "height": 100, "items": []},
            {"width": 100, "height": 100, "background": "$background", "items": []},
        ):
            out = self.compose_scene(scene)
            self.assertIn('fill="#FFFFFF"', out.read_text(encoding="utf-8"))

    def test_check_case_reports_bare_arrowless_path(self):
        svg = self.root / "fig.svg"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><path d="M 0 0 L 9 9" /></svg>',
            encoding="utf-8",
        )
        errors = []
        check_case.audit_svg_checks(
            {"figures": [{"id": "fig", "svg": str(svg)}]},
            self.style,
            self.root,
            lambda code, detail: errors.append(code),
        )
        self.assertIn("connector_role", errors)


if __name__ == "__main__":
    unittest.main()
