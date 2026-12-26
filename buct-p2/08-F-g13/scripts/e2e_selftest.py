#!/usr/bin/env python3
"""Synthetic end-to-end selftest through gatekeeper guard.

Builds a one-slide synthetic deck, creates a synthetic image-backed PDF and
preview, and checks that guard can complete and that a later finalize failure
isolates the previous complete result.  This is not an official case and does
not test real Office rendering or paper science.
"""
from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

try:
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER
    from PIL import Image
except ImportError as exc:
    raise SystemExit(f"e2e-selftest 需要 python-pptx 与 Pillow：{exc}")

HERE = Path(__file__).resolve().parent


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _call(args, expect=0):
    p = subprocess.run([sys.executable] + [str(x) for x in args], capture_output=True, text=True)
    if expect is not None and p.returncode != expect:
        raise SystemExit(
            f"命令返回 {p.returncode}，预期 {expect}：{args}\n{p.stdout}\n{p.stderr}"
        )
    return p


def main():
    with tempfile.TemporaryDirectory(prefix="ped-e2e-") as tmp:
        td = Path(tmp)
        out = td / "out"
        out.mkdir()
        base = td / "base.pptx"
        prs = Presentation()
        title_only = None
        for lay in prs.slide_layouts:
            phs = [ph for ph in lay.placeholders if ph.placeholder_format.type not in (PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER)]
            if phs and all(ph.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE) for ph in phs):
                title_only = lay
                break
        if title_only is None:
            raise SystemExit("默认模板缺少仅标题版式")
        slide = prs.slides.add_slide(title_only)
        slide.shapes.title.text = "Synthetic title"
        prs.save(str(base))

        ledger = {
            "case_id": "e2e-selftest-not-eval",
            "evidence": [{
                "id": "E0", "source_file": base.name, "locator": "p.1 title",
                "quote": "Synthetic title", "kind": "metadata",
                "ownership": "this_work", "confidence": "high",
            }],
        }
        plan = {
            "case_id": "e2e-selftest-not-eval", "audience": "synthetic-fixture",
            "duration_sec": 10, "slide_constraint": {"mode": "exact", "count": 1},
            "required_roles": ["title"],
            "pages": [{
                "page": 1, "role": "title", "title": "Synthetic title",
                "claim": "Synthetic claim", "body": [], "evidence": ["E0"],
                "planned_sec": 10, "layout": title_only.name, "existing_slide": 1,
                "notes": "合成端到端自检备注，只检查交付链路，不是正式案例讲稿。",
            }],
        }
        case = {"case_id": "e2e-selftest-not-eval", "output_contract": {"required": ["status"]}}
        ledger_p, plan_p, case_p = td / "ledger.json", td / "plan.json", td / "case.json"
        _dump(ledger_p, ledger)
        _dump(plan_p, plan)
        _dump(case_p, case)

        talk = out / "talk.pptx"
        build_report = out / "build_report.json"
        _call([HERE / "run.py", "build", "--base-deck", base, "--plan", plan_p,
               "--ledger", ledger_p, "--out", talk, "--report", build_report])
        audit_p = out / "audit_report.json"
        _call([HERE / "run.py", "audit", "--pptx", talk, "--plan", out / "deck_plan.json",
               "--base-deck", base, "--ledger", out / "evidence_ledger.json", "--out", audit_p])

        pdir = out / "previews"
        pdir.mkdir()
        preview = pdir / "slide-01.png"
        Image.new("RGB", (320, 180), (255, 255, 255)).save(preview)
        pdf = out / "talk.pdf"
        Image.new("RGB", (320, 180), (255, 255, 255)).save(pdf, "PDF", resolution=72.0)
        render = {
            "status": "ok", "renderer": "selftest-image-pdf", "version": "1",
            "office_version": "synthetic-fixture", "os": platform.platform(),
            "source_sha256": _sha(talk), "pdf_sha256": _sha(pdf),
            "pdf_page_count": 1, "checked_slides": 1,
            "previews": [{"page": 1, "file": "previews/slide-01.png", "sha256": _sha(preview)}],
            "font_substitutions": [], "issues": [],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "template_sha256": _sha(base),
        }
        render_p = out / "render_record.json"
        _dump(render_p, render)
        metrics = {
            "condition": "skill", "repetition": 1, "case_id": "e2e-selftest-not-eval",
            "wall_time_sec": 1.0, "manual_edit_count": 0, "manual_edit_pages": [],
            "page_count": 1, "slide_constraint": {"mode": "exact", "count": 1},
            "input_template_sha256": _sha(base), "template_sha256": _sha(base),
            "software": {"renderer": "selftest-image-pdf", "version": "1",
                         "office_version": "synthetic-fixture"},
            "status": "complete", "notes": "synthetic fixture; not a measured run",
        }
        metrics_p = out / "metrics.json"
        _dump(metrics_p, metrics)

        args = [
            HERE / "gatekeeper.py", "guard", "--case", case_p, "--out-dir", out,
            "--plan", out / "deck_plan.json", "--ledger", out / "evidence_ledger.json",
            "--pptx", talk, "--build-report", build_report, "--audit-report", audit_p,
            "--pdf", pdf, "--preview-dir", pdir, "--render-record", render_p,
            "--metrics", metrics_p,
        ]
        guard = _call(args)
        res = json.loads((out / "result.json").read_text(encoding="utf-8"))
        if res.get("status") != "complete":
            raise SystemExit(f"合成端到端未得到 complete：{res.get('completion_blockers')}\n{guard.stdout}")

        bad_plan = td / "bad_plan.json"
        bad_plan.write_text("{", encoding="utf-8")
        fail_args = list(args)
        fail_args[fail_args.index("--plan") + 1] = bad_plan
        failed = _call(fail_args, expect=None)
        failure = json.loads((out / "result.json").read_text(encoding="utf-8"))
        stale = failure.get("quarantined_previous_result")
        if failed.returncode == 0 or failure.get("status") == "complete" or not stale or not Path(stale).is_file():
            raise SystemExit("guard 在 finalize 失败后未隔离旧 complete")

        print(json.dumps({
            "ok": True, "fixture": "synthetic end-to-end through gatekeeper guard; not an official case",
            "complete_status": res.get("status"), "failed_status": failure.get("status"),
            "stale_result_isolated": bool(stale),
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
