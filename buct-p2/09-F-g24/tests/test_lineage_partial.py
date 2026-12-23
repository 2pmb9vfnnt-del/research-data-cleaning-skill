#!/usr/bin/env python3
"""多对多页去向、部分包校验与枚举类型安全的回归测试。"""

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


class LineagePartialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        paper = self.root / "paper.pdf"
        paper.write_bytes(b"%PDF-1.4\n")
        self.map_path = self.root / "evidence_map.json"
        self.map_data = {
            "case_id": "c1",
            "sources": [{
                "id": "S1", "file": str(paper), "locator": "p. 2 Fig. 1",
                "supports": "趋势与比较条件", "extraction": "pdf-text",
                "uncertainty": "无",
            }],
            "slides": [
                {"slide": 1, "kind": "navigation", "role": "title",
                 "claim": "封面", "evidence": [], "assets": [],
                 "layout": "Title Slide", "notes": "开场"},
                {"slide": 2, "kind": "content", "role": "result",
                 "claim": "主张", "evidence": ["S1"], "assets": [],
                 "layout": "Title and Content", "notes": "讲解"},
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def write_map(self):
        self.map_path.write_text(
            json.dumps(self.map_data, ensure_ascii=False), encoding="utf-8"
        )

    def write_json(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def invoke(self, extra):
        argv = ["check_evidence_map.py", str(self.map_path), *extra]
        with mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return checker.main()

    def write_package(self, links=None, render_mut=None, diff_mut=None,
                      versions_mut=None):
        deck0 = self.root / "deck-v00.pptx"
        deck1 = self.root / "deck-v01.pptx"
        for path in (deck0, deck1):
            path.write_bytes(b"pptx")
        pdf = self.root / "deck.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        pngs = []
        for number in (1, 2):
            path = self.root / f"slide-{number}.png"
            path.write_bytes(b"png")
            pngs.append(path)
        render = {
            "version": "v01", "renderer": "test-renderer", "pdf": str(pdf),
            "page_count": 2,
            "pages": [
                {"slide": 1, "png": str(pngs[0])},
                {"slide": 2, "png": str(pngs[1])},
            ],
            "pdf_exported": True, "page_check_done": True, "notes_checked": True,
        }
        diff = {
            "from_version": "v00", "to_version": "v01",
            "base_slide_count": 2, "target_slide_count": 2,
            "links": [
                {"before": 1, "after": 1, "change": "keep", "objects": [],
                 "reason": "保留", "evidence": [], "render_checked": True},
                {"before": 2, "after": 2, "change": "rewrite",
                 "objects": ["title"], "reason": "改写",
                 "evidence": ["S1"], "render_checked": True},
            ],
        }
        render_path = self.root / "render_manifest.json"
        diff_path = self.root / "page_diff.json"
        versions = {
            "final": "v01",
            "versions": [
                {"id": "v00", "base": None, "deck": str(deck0), "slide_count": 2,
                 "page_diff": None, "render": None, "status": "baseline"},
                {"id": "v01", "base": "v00", "deck": str(deck1), "slide_count": 2,
                 "page_diff": str(diff_path), "render": str(render_path),
                 "status": "final"},
            ],
        }
        lineage = {
            "case_id": "c1", "original_version": "v00", "final_version": "v01",
            "original_slide_count": 2, "final_slide_count": 2,
            "links": links if links is not None else [
                {"from": 1, "to": 1, "change": "keep",
                 "reason": "保留", "evidence": []},
                {"from": 2, "to": 2, "change": "rewrite",
                 "reason": "改写", "evidence": ["S1"]},
            ],
        }
        for mut, obj in ((render_mut, render), (diff_mut, diff),
                         (versions_mut, versions)):
            if mut is not None:
                mut(obj)
        lineage_path = self.write_json("page_lineage.json", lineage)
        self.write_json("render_manifest.json", render)
        self.write_json("page_diff.json", diff)
        self.write_json("versions.json", versions)
        self.write_map()
        return [
            "--expected-slides", "2",
            "--page-lineage", str(lineage_path),
            "--page-diff", str(diff_path),
            "--render-manifest", str(render_path),
            "--versions", str(self.root / "versions.json"),
        ]

    def test_many_to_many_split_and_merge_passes(self):
        links = [
            {"from": 1, "to": 1, "change": "split",
             "reason": "拆出重组", "evidence": ["S1"]},
            {"from": 1, "to": 2, "change": "split",
             "reason": "拆出重组", "evidence": ["S1"]},
            {"from": 2, "to": 1, "change": "merge",
             "reason": "汇入重组", "evidence": ["S1"]},
            {"from": 2, "to": 2, "change": "merge",
             "reason": "汇入重组", "evidence": ["S1"]},
        ]
        self.assertEqual(self.invoke(self.write_package(links=links)), 0)

    def test_many_to_many_unlabeled_returns_one(self):
        links = [
            {"from": 1, "to": 1, "change": "rewrite",
             "reason": "改写", "evidence": ["S1"]},
            {"from": 1, "to": 2, "change": "split",
             "reason": "拆出", "evidence": ["S1"]},
            {"from": 2, "to": 2, "change": "keep",
             "reason": "保留", "evidence": []},
        ]
        self.assertEqual(self.invoke(self.write_package(links=links)), 1)

    def test_partial_package_requires_allow_partial(self):
        def render_mut(item):
            item.update({
                "pdf": None, "pdf_exported": False, "page_check_done": False,
                "notes_checked": False, "page_count": 0, "pages": [],
            })

        def diff_mut(item):
            for page in item["links"]:
                page["render_checked"] = False

        def versions_mut(item):
            item["versions"][1]["render"] = None

        args = self.write_package(
            render_mut=render_mut, diff_mut=diff_mut, versions_mut=versions_mut
        )
        self.assertEqual(self.invoke(args), 1)
        self.assertEqual(self.invoke(args + ["--allow-partial"]), 0)

    def test_partial_prefix_pages_pass_with_allow_partial(self):
        def render_mut(item):
            item.update({
                "page_check_done": False, "notes_checked": False,
                "page_count": 1, "pages": item["pages"][:1],
            })

        args = self.write_package(render_mut=render_mut)
        self.assertEqual(self.invoke(args), 1)
        self.assertEqual(self.invoke(args + ["--allow-partial"]), 0)

    def test_partial_keeps_page_coverage_rule(self):
        links = [{"from": 1, "to": 1, "change": "keep",
                  "reason": "保留", "evidence": []}]
        args = self.write_package(links=links)
        self.assertEqual(self.invoke(args + ["--allow-partial"]), 1)

    def test_asset_mode_unhashable_returns_one(self):
        self.map_data["slides"][1]["assets"] = [{
            "id": "A2-1", "mode": ["original"],
            "evidence": ["S1"], "locator": "S1 Fig. 1",
        }]
        self.write_map()
        self.assertEqual(self.invoke(["--expected-slides", "2"]), 1)

    def test_lineage_change_unhashable_returns_one(self):
        links = [
            {"from": 1, "to": 2, "change": "rewrite", "reason": "改写", "evidence": ["S1"]},
            {"from": 2, "to": 1, "change": {"kind": "keep"},
             "reason": "保留", "evidence": []},
        ]
        self.assertEqual(self.invoke(self.write_package(links=links)), 1)


if __name__ == "__main__":
    unittest.main()
