#!/usr/bin/env python3
"""多对多 page_diff、逐页渲染记录与部分包的回归测试。"""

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
import check_evidence_map as checker


class PageDiffLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paper = self.root / "paper.pdf"
        self.paper.write_bytes(b"%PDF-1.4\n")

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def build(self, base, target, lineage_links, diff_links, page_checks=True,
              complete=True, render_checked=True):
        decks = {}
        for name, count in (("v00", base), ("v01", target)):
            path = self.root / f"deck-{name}.pptx"
            path.write_bytes(b"pptx")
            decks[name] = (count, path)
        pdf = self.root / "deck.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        pages = []
        for number in range(1, target + 1):
            png = self.root / f"slide-{number}.png"
            png.write_bytes(b"png")
            item = {"slide": number, "png": str(png)}
            if page_checks:
                item.update({
                    "overflow": False, "clipping": False,
                    "font_substitution": "无", "template_deviation": "无",
                })
            pages.append(item)
        render = {
            "version": "v01", "renderer": "test-renderer", "pdf": str(pdf),
            "page_count": target, "pages": pages,
            "pdf_exported": complete, "page_check_done": complete,
            "notes_checked": complete,
        }
        diff_pages = []
        for before, after, change in diff_links:
            linked = before is not None and after is not None
            diff_pages.append({
                "before": before, "after": after, "change": change,
                "objects": [], "reason": "测试变更",
                "evidence": ["S1"] if linked else [],
                "render_checked": render_checked,
            })
        diff_path = self.write_json("page_diff.json", {
            "from_version": "v00", "to_version": "v01",
            "base_slide_count": base, "target_slide_count": target,
            "links": diff_pages,
        })
        render_path = self.write_json("render_manifest.json", render)
        lineage_path = self.write_json("page_lineage.json", {
            "case_id": "c1", "original_version": "v00",
            "final_version": "v01", "original_slide_count": base,
            "final_slide_count": target,
            "links": [
                {"from": a, "to": b, "change": c, "reason": "测试去向",
                 "evidence": ["S1"] if a is not None and b is not None else []}
                for a, b, c in lineage_links
            ],
        })
        versions_path = self.write_json("versions.json", {
            "final": "v01",
            "versions": [
                {"id": "v00", "base": None, "deck": str(decks["v00"][1]),
                 "slide_count": base, "page_diff": None, "render": None,
                 "status": "baseline"},
                {"id": "v01", "base": "v00", "deck": str(decks["v01"][1]),
                 "slide_count": target, "page_diff": str(diff_path),
                 "render": str(render_path), "status": "final"},
            ],
        })
        slides = [{
            "slide": number, "kind": "content", "role": "result",
            "claim": "测试主张", "evidence": ["S1"], "assets": [],
            "layout": "Title and Content", "notes": "测试讲解",
        } for number in range(1, target + 1)]
        map_path = self.write_json("evidence_map.json", {
            "case_id": "c1",
            "sources": [{
                "id": "S1", "file": str(self.paper), "locator": "p. 1 Fig. 1",
                "supports": "测试依据", "extraction": "pdf-text",
                "uncertainty": "无",
            }],
            "slides": slides,
        })
        return [
            str(map_path), "--expected-slides", str(target),
            "--page-lineage", str(lineage_path),
            "--page-diff", str(diff_path),
            "--render-manifest", str(render_path),
            "--versions", str(versions_path),
        ]

    def invoke(self, extra):
        argv = ["check_evidence_map.py", *extra]
        with mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return checker.main()

    def test_split_one_to_two_passes(self):
        links = [(1, 1, "split"), (1, 2, "split")]
        args = self.build(1, 2, links, links)
        self.assertEqual(self.invoke(args + ["--require-page-checks"]), 0)

    def test_merge_two_to_one_passes(self):
        links = [(1, 1, "merge"), (2, 1, "merge")]
        args = self.build(2, 1, links, links)
        self.assertEqual(self.invoke(args + ["--require-page-checks"]), 0)

    def test_many_to_many_passes(self):
        links = [(1, 1, "split"), (1, 2, "split"),
                 (2, 1, "merge"), (2, 2, "merge")]
        args = self.build(2, 2, links, links)
        self.assertEqual(self.invoke(args + ["--require-page-checks"]), 0)

    def test_missing_base_page_fails(self):
        links = [(1, 1, "keep"), (1, 2, "split")]
        self.assertEqual(self.invoke(self.build(2, 2, links, links)), 1)

    def test_duplicate_pair_fails(self):
        links = [(1, 1, "rewrite"), (1, 1, "rewrite")]
        self.assertEqual(self.invoke(self.build(1, 1, links, links)), 1)

    def test_wrong_label_for_single_link_fails(self):
        links = [(1, 1, "split"), (2, 2, "keep")]
        self.assertEqual(self.invoke(self.build(2, 2, links, links)), 1)

    def test_keep_with_different_page_fails(self):
        links = [(1, 2, "keep"), (2, 1, "keep")]
        self.assertEqual(self.invoke(self.build(2, 2, links, links)), 1)

    def test_page_checks_required_when_flag_set(self):
        links = [(1, 1, "keep"), (2, 2, "rewrite")]
        args = self.build(2, 2, links, links, page_checks=False)
        self.assertEqual(self.invoke(args), 0)
        self.assertEqual(self.invoke(args + ["--require-page-checks"]), 1)

    def test_partial_package_with_page_checks(self):
        links = [(1, 1, "keep"), (2, 2, "rewrite")]
        args = self.build(
            2, 2, links, links,
            page_checks=False, complete=False, render_checked=False,
        )
        self.assertEqual(self.invoke(args + ["--require-page-checks"]), 1)
        self.assertEqual(
            self.invoke(args + ["--require-page-checks", "--allow-partial"]), 0
        )


if __name__ == "__main__":
    unittest.main()
