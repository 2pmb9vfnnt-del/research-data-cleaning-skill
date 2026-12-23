#!/usr/bin/env python3
"""统一入口失败包空壳与部分页字段规则的静态回归测试。"""

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_package as checker


class FailedShellTests(unittest.TestCase):
    def test_failed_without_shells_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                checker.check_failed_shells(Path(tmp), "failed"), []
            )

    def test_failed_with_map_or_versions_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "evidence_map.json").write_text("{}", encoding="utf-8")
            self.assertEqual(len(checker.check_failed_shells(root, "failed")), 1)
            (root / "versions.json").write_text("{}", encoding="utf-8")
            self.assertEqual(len(checker.check_failed_shells(root, "failed")), 2)

    def test_partial_and_complete_ignore_shell_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "page_lineage.json").write_text("{}", encoding="utf-8")
            self.assertEqual(checker.check_failed_shells(root, "partial"), [])
            self.assertEqual(checker.check_failed_shells(root, "complete"), [])


class PartialPageFieldTests(unittest.TestCase):
    def render(self, pages, done=False):
        return {"pages": pages, "page_check_done": done}

    def test_partial_unchecked_page_can_omit_all_fields(self):
        data = self.render([{"slide": 1, "png": "slide-1.png"}])
        self.assertEqual(checker.check_render_fields(data, "partial"), [])

    def test_partial_rejects_null_field(self):
        data = self.render([{
            "slide": 1, "png": "slide-1.png", "overflow": None,
            "clipping": False, "font_substitution": "无",
            "template_deviation": "无",
        }])
        self.assertTrue(checker.check_render_fields(data, "partial"))

    def test_partial_rejects_partial_field_set(self):
        data = self.render([{
            "slide": 1, "png": "slide-1.png",
            "overflow": False, "clipping": False,
        }])
        self.assertTrue(checker.check_render_fields(data, "partial"))

    def test_page_check_done_requires_fields_even_if_partial(self):
        data = self.render(
            [{"slide": 1, "png": "slide-1.png"}], done=True
        )
        self.assertTrue(checker.check_render_fields(data, "partial"))

    def test_complete_requires_fields(self):
        data = self.render([{"slide": 1, "png": "slide-1.png"}])
        self.assertTrue(checker.check_render_fields(data, "complete"))

    def test_complete_with_full_fields_passes(self):
        data = self.render([{
            "slide": 1, "png": "slide-1.png", "overflow": False,
            "clipping": False, "font_substitution": "无",
            "template_deviation": "无",
        }])
        self.assertEqual(checker.check_render_fields(data, "complete"), [])


if __name__ == "__main__":
    unittest.main()
