#!/usr/bin/env python3
"""Synthetic smoke test: label parsing, template build, local edit, optional render, rollback.
Creates placeholder text only; this is not a formal case result.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from pptx import Presentation

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from numericgate import NUM, parse_printed  # noqa: E402


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-800:]
        raise RuntimeError(
            "command failed (%d): %s\n%s" % (proc.returncode, " ".join(map(str, cmd)), tail)
        )
    return proc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--soffice")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="slide-smoke-"))
    result = {
        "kind": "synthetic_smoke",
        "synthetic": True,
        "not_a_case_result": True,
        "work": str(work),
        "checks": {},
        "errors": [],
        "note": "Synthetic placeholder only; do not cite as a formal case result.",
    }
    soffice = args.soffice or os.environ.get("SLIDEKIT_SOFFICE", "soffice")
    can_render = bool(shutil.which(soffice)) and bool(shutil.which("pdftoppm"))
    status = "failed"

    try:
        if parse_printed("0.921") != Decimal("0.921"):
            raise RuntimeError("printed decimal parse failed")
        if len(NUM.findall("F1 0.921")) != 2:
            raise RuntimeError("numeric-label token check failed")
        result["checks"]["parse"] = True

        template = work / "template.pptx"
        prs = Presentation()
        prs.save(str(template))

        spec = {
            "pages": [
                {
                    "page_key": "smoke-title",
                    "layout": "Title Slide",
                    "texts": {
                        "0": ["合成冒烟标题"],
                        "1": ["合成占位副标题，非案例结果"],
                    },
                    "notes": "合成冒烟备注",
                },
                {
                    "page_key": "smoke-content",
                    "layout": "Title and Content",
                    "texts": {
                        "0": ["合成冒烟内容页"],
                        "1": ["F1 = 0.921", "仅用于接口冒烟"],
                    },
                    "notes": "合成冒烟讲稿",
                },
            ]
        }
        spec_path = work / "deck_spec.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

        deck = work / "deck.pptx"
        history = work / "history"
        build_report = work / "build_report.json"
        run([
            sys.executable, str(HERE / "deckguard.py"), "build",
            "--template", str(template), "--spec", str(spec_path),
            "--out", str(deck), "--report", str(build_report),
            "--history-dir", str(history), "--round", "1",
        ])
        result["checks"]["build"] = True

        baseline = history / "baseline_r0.json"
        run([
            sys.executable, str(HERE / "deckguard.py"), "snapshot",
            "--pptx", str(deck), "--out", str(baseline),
        ])

        prs2 = Presentation(str(deck))
        target_slide = str(prs2.slides[1].slide_id)
        target_shape = None
        for slide in prs2.slides:
            if str(slide.slide_id) != target_slide:
                continue
            for shape in slide.shapes:
                if getattr(shape, "is_placeholder", False):
                    try:
                        if shape.placeholder_format.idx == 1:
                            target_shape = shape
                            break
                    except Exception:
                        pass
        if target_shape is None:
            raise RuntimeError("synthetic body placeholder not found")

        def render(outdir, baseline_dir=None):
            cmd = [
                sys.executable, str(HERE / "render.py"),
                "--deck", str(deck), "--outdir", str(outdir),
            ]
            if baseline_dir is not None:
                cmd += ["--baseline-dir", str(baseline_dir)]
            if args.soffice:
                cmd += ["--soffice", args.soffice]
            run(cmd)

        if can_render:
            render(work / "render_r0")
        else:
            result["checks"]["render"] = "not_run"

        plan = {
            "mode": "local_edit",
            "scope": {
                "targets": [
                    {"slide": target_slide, "shape_id": str(target_shape.shape_id), "field": "text"},
                    {"slide": target_slide, "field": "notes"},
                ]
            },
            "edits": [
                {
                    "op": "set_text",
                    "slide": target_slide,
                    "shape_id": str(target_shape.shape_id),
                    "paragraphs": ["F1 = 0.921（编辑后）", "仅用于接口冒烟"],
                    "reason": "合成冒烟：验证授权文字改写",
                    "source": "synthetic smoke",
                },
                {
                    "op": "set_notes",
                    "slide": target_slide,
                    "text": "合成冒烟讲稿（编辑后）",
                    "reason": "合成冒烟：验证授权备注改写",
                    "source": "synthetic smoke",
                },
            ],
        }
        plan_path = work / "edit_plan_r1.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        rollback = history / "deck.rollback_r1.pptx"
        run([
            sys.executable, str(HERE / "deckguard.py"), "apply",
            "--pptx", str(deck), "--plan", str(plan_path),
            "--report", str(work / "edit_report_r1.json"),
            "--rollback", str(rollback),
        ])
        result["checks"]["apply"] = True

        if can_render:
            render(work / "render_r1", work / "render_r0")
            result["checks"]["render"] = True

        snap = json.loads(baseline.read_text(encoding="utf-8"))
        rollback_ok = rollback.is_file() and sha256(rollback) == snap.get("sha256")
        result["checks"]["rollback"] = rollback_ok
        if not rollback_ok:
            raise RuntimeError("rollback hash does not match baseline snapshot")

        status = "complete" if can_render else "partial"
    except Exception as exc:
        result["errors"].append(str(exc))
        status = "failed"

    result["status"] = status
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
