#!/usr/bin/env python3
"""check_evidence_map.py 的静态回归测试。"""

import contextlib
import copy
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


class EvidenceMapCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paper = self.root / "paper.pdf"
        self.paper.write_bytes(b"%PDF-1.4\n")
        self.map_path = self.root / "evidence_map.json"
        self.base = {
            "case_id": "c1",
            "sources": [{
                "id": "S1", "file": str(self.paper), "locator": "p. 2 Fig. 1",
                "supports": "趋势与比较条件", "extraction": "pdf-text",
                "uncertainty": "无",
            }],
            "slides": [
                {
                    "slide": 1, "kind": "navigation", "role": "title",
                    "claim": "汇报标题", "evidence": [], "assets": [],
                    "layout": "Title Slide", "notes": "开场与主题",
                },
                {
                    "slide": 2, "kind": "content", "role": "result",
                    "claim": "主主张", "evidence": ["S1"],
                    "assets": [{
                        "id": "A2-1", "mode": "original",
                        "evidence": ["S1"], "locator": "S1 Fig. 1",
                    }],
                    "layout": "Title and Content", "notes": "先讲条件再讲趋势",
                },
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def write_map(self, data):
        self.map_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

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

    def write_cross(self, render_mut=None, diff_mut=None, lineage_mut=None,
                    versions_mut=None):
        pdf = self.root / "deck.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        pngs = []
        for number in (1, 2):
            path = self.root / f"slide-{number}.png"
            path.write_bytes(b"png")
            pngs.append(path)
        self.deck0 = self.root / "deck-v00.pptx"
        self.deck1 = self.root / "deck-v01.pptx"
        self.deck2 = self.root / "deck-v02.pptx"
        for path in (self.deck0, self.deck1, self.deck2):
            path.write_bytes(b"pptx")
        diff_path = self.root / "page_diff.json"
        render_path = self.root / "render_manifest.json"
        lineage_path = self.root / "page_lineage.json"
        versions_path = self.root / "versions.json"

        render = {
            "version": "v01", "renderer": "test-renderer", "pdf": str(pdf),
            "page_count": 2,
            "pages": [
                {"slide": 1, "png": str(pngs[0])},
                {"slide": 2, "png": str(pngs[1])},
            ],
            "pdf_exported": True, "page_check_done": True, "notes_checked": True,
        }
        lineage = {
            "case_id": "c1", "original_version": "v00", "final_version": "v01",
            "original_slide_count": 2, "final_slide_count": 2,
            "links": [
                {"from": 1, "to": 1, "change": "keep",
                 "reason": "保留封面", "evidence": []},
                {"from": 2, "to": 2, "change": "rewrite",
                 "reason": "修订主张", "evidence": ["S1"]},
            ],
        }
        diff = {
            "from_version": "v00", "to_version": "v01",
            "base_slide_count": 2, "target_slide_count": 2,
            "links": [
                {"before": 1, "after": 1, "change": "keep", "objects": [],
                 "reason": "保留封面", "evidence": [], "render_checked": True},
                {"before": 2, "after": 2, "change": "rewrite",
                 "objects": ["title"], "reason": "修订主张",
                 "evidence": ["S1"], "render_checked": True},
            ],
        }
        versions = {
            "final": "v01",
            "versions": [
                {"id": "v00", "base": None, "deck": str(self.deck0),
                 "slide_count": 2, "page_diff": None, "render": None,
                 "status": "baseline"},
                {"id": "v01", "base": "v00", "deck": str(self.deck1),
                 "slide_count": 2, "page_diff": str(diff_path),
                 "render": str(render_path), "status": "final"},
            ],
        }
        for mut, obj in (
            (render_mut, render), (lineage_mut, lineage),
            (diff_mut, diff), (versions_mut, versions),
        ):
            if mut is not None:
                mut(obj)
        self.write_json("render_manifest.json", render)
        self.write_json("page_lineage.json", lineage)
        self.write_json("page_diff.json", diff)
        self.write_json("versions.json", versions)
        return {
            "render": render_path, "lineage": lineage_path,
            "diff": diff_path, "versions": versions_path,
        }

    def cross_args(self, paths):
        return [
            "--expected-slides", "2",
            "--page-lineage", str(paths["lineage"]),
            "--page-diff", str(paths["diff"]),
            "--render-manifest", str(paths["render"]),
            "--versions", str(paths["versions"]),
        ]

    def check_cross(self, **mutators):
        paths = self.write_cross(**mutators)
        return self.invoke(self.cross_args(paths))

    def test_valid_map_returns_zero(self):
        self.write_map(self.base)
        self.assertEqual(self.invoke(["--expected-slides", "2"]), 0)

    def test_missing_notes_returns_one(self):
        data = copy.deepcopy(self.base)
        data["slides"][1]["notes"] = " "
        self.write_map(data)
        self.assertEqual(self.invoke(["--expected-slides", "2"]), 1)

    def test_unknown_asset_evidence_returns_one(self):
        data = copy.deepcopy(self.base)
        data["slides"][1]["assets"][0]["evidence"] = ["S9"]
        self.write_map(data)
        self.assertEqual(self.invoke(["--expected-slides", "2"]), 1)

    def test_invalid_json_returns_two(self):
        self.map_path.write_text("{", encoding="utf-8")
        self.assertEqual(self.invoke(["--expected-slides", "2"]), 2)

    def test_noncontiguous_map_returns_one_without_expected(self):
        data = copy.deepcopy(self.base)
        data["slides"][1]["slide"] = 3
        self.write_map(data)
        self.assertEqual(self.invoke([]), 1)

    def test_valid_cross_returns_zero(self):
        self.write_map(self.base)
        self.assertEqual(self.check_cross(), 0)

    def test_render_page_count_mismatch_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(render_mut=lambda item: item.__setitem__("page_count", 3)),
            1,
        )

    def test_cross_files_must_be_together(self):
        self.write_map(self.base)
        paths = self.write_cross()
        self.assertEqual(
            self.invoke(["--expected-slides", "2", "--render-manifest", str(paths["render"])]),
            1,
        )

    def test_unreadable_cross_file_returns_two(self):
        self.write_map(self.base)
        paths = self.write_cross()
        paths["render"].unlink()
        self.assertEqual(self.invoke(self.cross_args(paths)), 2)

    def test_generation_without_original_uses_version_diff(self):
        self.write_map(self.base)

        def lineage_mut(item):
            item["original_version"] = None
            item["original_slide_count"] = 0
            for link in item["links"]:
                link.update({"from": None, "change": "add", "evidence": []})

        self.assertEqual(self.check_cross(lineage_mut=lineage_mut), 0)

    def test_generation_final_without_base_passes(self):
        self.write_map(self.base)

        def lineage_mut(item):
            item["original_version"] = None
            item["original_slide_count"] = 0
            for link in item["links"]:
                link.update({"from": None, "change": "add", "evidence": []})

        def diff_mut(item):
            item["from_version"] = "none"
            item["base_slide_count"] = 0
            for page in item["links"]:
                page.update({"before": None, "change": "add", "evidence": []})

        def versions_mut(item):
            item["versions"] = [item["versions"][1]]
            item["versions"][0]["base"] = None

        self.assertEqual(
            self.check_cross(
                lineage_mut=lineage_mut, diff_mut=diff_mut,
                versions_mut=versions_mut,
            ),
            0,
        )

    def test_generation_none_base_with_nonzero_base_count_returns_one(self):
        self.write_map(self.base)

        def lineage_mut(item):
            item["original_version"] = None
            item["original_slide_count"] = 0
            for link in item["links"]:
                link.update({"from": None, "change": "add", "evidence": []})

        def diff_mut(item):
            item["from_version"] = "none"
            for page in item["links"]:
                page.update({"before": None, "change": "add", "evidence": []})

        def versions_mut(item):
            item["versions"] = [item["versions"][1]]
            item["versions"][0]["base"] = None

        self.assertEqual(
            self.check_cross(
                lineage_mut=lineage_mut, diff_mut=diff_mut,
                versions_mut=versions_mut,
            ),
            1,
        )

    def test_original_three_versions_passes(self):
        self.write_map(self.base)

        def lineage_mut(item):
            item["final_version"] = "v02"
            item["original_slide_count"] = 3
            item["links"] = [
                {"from": 1, "to": 1, "change": "keep",
                 "reason": "保留", "evidence": []},
                {"from": 2, "to": 2, "change": "merge",
                 "reason": "合并", "evidence": ["S1"]},
                {"from": 3, "to": 2, "change": "merge",
                 "reason": "合并", "evidence": ["S1"]},
            ]

        def diff_mut(item):
            item["from_version"] = "v01"
            item["to_version"] = "v02"

        def versions_mut(item):
            v00 = item["versions"][0]
            v00["slide_count"] = 3
            inter = {
                "id": "v01", "base": "v00", "deck": str(self.deck1),
                "slide_count": 2, "page_diff": None, "render": None,
                "status": "intermediate",
            }
            final = copy.deepcopy(item["versions"][1])
            final.update({"id": "v02", "base": "v01", "deck": str(self.deck2)})
            item["versions"] = [v00, inter, final]
            item["final"] = "v02"

        self.assertEqual(
            self.check_cross(
                lineage_mut=lineage_mut, diff_mut=diff_mut,
                versions_mut=versions_mut,
                render_mut=lambda item: item.__setitem__("version", "v02"),
            ),
            0,
        )

    def test_lineage_missing_original_page_returns_one(self):
        self.write_map(self.base)

        def lineage_mut(item):
            item["original_slide_count"] = 3

        def versions_mut(item):
            item["versions"][0]["slide_count"] = 3

        self.assertEqual(
            self.check_cross(lineage_mut=lineage_mut, versions_mut=versions_mut),
            1,
        )

    def test_diff_all_add_with_base_returns_one(self):
        self.write_map(self.base)

        def diff_mut(item):
            for page in item["links"]:
                page.update({"before": None, "change": "add", "evidence": []})

        self.assertEqual(self.check_cross(diff_mut=diff_mut), 1)

    def test_diff_base_count_mismatch_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                diff_mut=lambda item: item.__setitem__("base_slide_count", 3)
            ),
            1,
        )

    def test_diff_from_version_mismatch_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                diff_mut=lambda item: item.__setitem__("from_version", "v99")
            ),
            1,
        )

    def test_final_pointer_mismatch_returns_one(self):
        self.write_map(self.base)
        other = self.root / "other.json"
        other.write_text("{}", encoding="utf-8")

        def versions_mut(item):
            item["versions"][1]["page_diff"] = str(other)

        self.assertEqual(self.check_cross(versions_mut=versions_mut), 1)

    def test_non_string_final_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                versions_mut=lambda item: item.__setitem__("final", ["v01"])
            ),
            1,
        )

    def test_versions_missing_slide_count_returns_one(self):
        self.write_map(self.base)

        def versions_mut(item):
            del item["versions"][1]["slide_count"]

        self.assertEqual(self.check_cross(versions_mut=versions_mut), 1)

    def test_versions_unknown_base_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                versions_mut=lambda item: item["versions"][1].__setitem__("base", "v99")
            ),
            1,
        )

    def test_base_pointing_to_later_version_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                versions_mut=lambda item: item["versions"][0].__setitem__("base", "v01")
            ),
            1,
        )

    def test_self_base_returns_one(self):
        self.write_map(self.base)
        self.assertEqual(
            self.check_cross(
                versions_mut=lambda item: item["versions"][0].__setitem__("base", "v00")
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
