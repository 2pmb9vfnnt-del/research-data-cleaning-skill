#!/usr/bin/env python3
"""check_delivery_rules.py 的静态回归测试。"""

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
import check_delivery_rules as checker


class DeliveryRuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.result = self.root / "result.json"
        self.lineage = self.root / "page_lineage.json"
        self.versions = self.root / "versions.json"
        self.render = self.root / "render_manifest.json"
        self.failure = self.root / "failure_record.json"
        self.deck0 = self.root / "deck-v00.pptx"
        self.deck1 = self.root / "deck-v01.pptx"
        for path in (self.deck0, self.deck1):
            path.write_bytes(b"pptx")

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def invoke(self, extra):
        argv = ["check_delivery_rules.py", *extra]
        with mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return checker.main()

    def package(self, status="complete", render_mut=None, result_mut=None,
                versions_mut=None, lineage_mut=None):
        pdf = self.root / "deck.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        pngs = []
        for number in (1, 2):
            path = self.root / f"slide-{number}.png"
            path.write_bytes(b"png")
            pngs.append(path)
        render = {
            "version": "v01",
            "renderer": "test-renderer",
            "pdf": str(pdf),
            "page_count": 2,
            "pages": [
                {
                    "slide": number,
                    "png": str(pngs[number - 1]),
                    "overflow": False,
                    "clipping": False,
                    "font_substitution": "无",
                    "template_deviation": "无",
                }
                for number in (1, 2)
            ],
            "pdf_exported": True,
            "page_check_done": True,
            "notes_checked": True,
        }
        diff = self.root / "page_diff.json"
        self.write_json(diff, {"links": []})
        versions = {
            "final": "v01",
            "versions": [
                {
                    "id": "v00", "base": None, "deck": str(self.deck0),
                    "slide_count": 2, "page_diff": None, "render": None,
                    "status": "baseline",
                },
                {
                    "id": "v01", "base": "v00", "deck": str(self.deck1),
                    "slide_count": 2, "page_diff": str(diff),
                    "render": str(self.render), "status": "final",
                },
            ],
        }
        lineage = {
            "case_id": "c1",
            "original_version": "v00",
            "final_version": "v01",
            "original_slide_count": 2,
            "final_slide_count": 2,
            "links": [
                {"from": 1, "to": 1, "change": "keep",
                 "reason": "保留", "evidence": []},
                {"from": 2, "to": 2, "change": "keep",
                 "reason": "保留", "evidence": []},
            ],
        }
        result = {"case_id": "c1", "status": status}
        for mut, obj in (
            (render_mut, render), (versions_mut, versions),
            (lineage_mut, lineage), (result_mut, result),
        ):
            if mut is not None:
                mut(obj)
        self.write_json(self.result, result)
        self.write_json(self.lineage, lineage)
        self.write_json(self.versions, versions)
        self.write_json(self.render, render)
        return [
            "--result", str(self.result),
            "--page-lineage", str(self.lineage),
            "--versions", str(self.versions),
            "--render-manifest", str(self.render),
        ]

    def test_valid_complete_passes(self):
        self.assertEqual(self.invoke(self.package()), 0)

    def test_complete_without_versions_fails(self):
        self.package()
        self.assertEqual(
            self.invoke([
                "--result", str(self.result),
                "--page-lineage", str(self.lineage),
            ]),
            1,
        )

    def test_complete_requires_render_flags(self):
        args = self.package(
            render_mut=lambda item: item.__setitem__("page_check_done", False)
        )
        self.assertEqual(self.invoke(args), 1)

    def test_complete_rejects_overflow(self):
        def mut(item):
            item["pages"][0]["overflow"] = True

        self.assertEqual(self.invoke(self.package(render_mut=mut)), 1)

    def test_partial_allows_incomplete(self):
        def mut(item):
            item.update({
                "pdf": None, "pdf_exported": False,
                "page_check_done": False, "notes_checked": False,
                "page_count": 0, "pages": [],
            })

        self.assertEqual(
            self.invoke(self.package(status="partial", render_mut=mut)), 0
        )

    def test_pdf_exported_true_requires_pdf_even_partial(self):
        def mut(item):
            item.update({
                "pdf": None, "pdf_exported": True,
                "page_check_done": False, "notes_checked": False,
                "page_count": 0, "pages": [],
            })

        self.assertEqual(
            self.invoke(self.package(status="partial", render_mut=mut)), 1
        )

    def test_page_check_done_requires_all_checks(self):
        def mut(item):
            item["page_check_done"] = True
            for page in item["pages"]:
                for key in ("overflow", "clipping",
                            "font_substitution", "template_deviation"):
                    page.pop(key, None)

        self.assertEqual(
            self.invoke(self.package(status="partial", render_mut=mut)), 1
        )

    def test_complete_missing_pdf_file_fails(self):
        def mut(item):
            item["pdf"] = str(self.root / "missing.pdf")

        self.assertEqual(self.invoke(self.package(render_mut=mut)), 1)

    def test_keep_with_different_pages_fails(self):
        def mut(item):
            item["links"][0] = {
                "from": 1, "to": 2, "change": "keep",
                "reason": "保留", "evidence": [],
            }

        self.assertEqual(self.invoke(self.package(lineage_mut=mut)), 1)

    def test_failed_without_failure_record_fails(self):
        self.write_json(self.result, {"case_id": "c1", "status": "failed"})
        self.assertEqual(self.invoke(["--result", str(self.result)]), 1)

    def test_failure_record_with_partial_status_fails(self):
        self.write_json(self.result, {"case_id": "c1", "status": "partial"})
        self.write_json(self.failure, {
            "status": "failed", "artifact_level": "none",
        })
        self.assertEqual(
            self.invoke([
                "--result", str(self.result),
                "--failure-record", str(self.failure),
            ]),
            1,
        )

    def test_failure_record_with_failed_status_passes(self):
        self.write_json(self.result, {"case_id": "c1", "status": "failed"})
        self.write_json(self.failure, {
            "status": "failed", "artifact_level": "none",
        })
        self.assertEqual(
            self.invoke([
                "--result", str(self.result),
                "--failure-record", str(self.failure),
            ]),
            0,
        )

    def test_versions_and_render_must_be_together(self):
        args = self.package()
        args = [item for item in args if item != "--render-manifest"]
        # 去掉 --render-manifest 及其值，单独提供 versions 必须报错。
        args = [
            "--result", str(self.result),
            "--page-lineage", str(self.lineage),
            "--versions", str(self.versions),
        ]
        self.assertEqual(self.invoke(args), 1)

    def test_invalid_json_returns_two(self):
        self.result.write_text("{", encoding="utf-8")
        self.assertEqual(
            self.invoke(["--result", str(self.result)]), 2
        )


if __name__ == "__main__":
    unittest.main()
