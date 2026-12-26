#!/usr/bin/env python3
"""Canonical CLI for paper-evidence-deck.

All Skill commands go through this entrypoint.  It patches the residual audit
of the bundled library so a removed shape ID may be reused by a newly created
shape without being mistaken for a residual object, and installs the shared
contract required-path parser for finalize.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import contract_rules
import deck_tool as core

VERSION = "2.5.0"
core.VERSION = VERSION
core._contract_fields = contract_rules.required_fields


def _residual_audit(base_path, pptx_path, plan, ledger, plan_path, ledger_path):
    """Residual audit using ID plus original object signature.

    A removed object is still residual when its ID remains with the same
    signature.  If the ID is now occupied by a different object, the ID was
    legally reused after deletion and is recorded as id_reused.
    """
    core._init_types()
    errors, reused = [], []
    base = core.Presentation(str(base_path))
    final = core.Presentation(str(pptx_path))
    ledger_ids = {
        str(ev.get("id")) for ev in ledger.get("evidence", [])
        if isinstance(ev, dict) and ev.get("id")
    }
    pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
    checked = 0
    for pos, page in enumerate(pages, 1):
        if not isinstance(page, dict) or page.get("existing_slide") is None:
            continue
        label = f"第 {pos} 页"
        idx = core._int(page.get("existing_slide"), 0)
        if idx <= 0 or idx > len(base.slides):
            errors.append(f"{label} existing_slide 超出起始演示文件页数")
            continue
        orig = base.slides[idx - 1]
        info = core._check_reuse(page, orig, ledger_ids, errors, label)
        if pos > len(final.slides):
            errors.append(f"{label} 成品缺少复用页")
            continue
        fin = final.slides[pos - 1]
        orig_map, fin_map = core._shape_map(orig), core._shape_map(fin)
        checked += 1

        for sid in info["removed"]:
            if sid not in fin_map:
                continue
            if core._signature(orig_map[sid]) == core._signature(fin_map[sid]):
                errors.append(
                    f"{label} 应删除对象仍残留：shape_id={sid} "
                    f"name={fin_map[sid].name}"
                )
            else:
                reused.append({
                    "page": pos,
                    "shape_id": sid,
                    "name": fin_map[sid].name,
                    "reason": "原对象已删除，ID 被新对象复用且签名不同",
                })

        for sid in info["kept"]:
            if sid not in fin_map:
                errors.append(f"{label} 应保留对象在成品中缺失：shape_id={sid}")
            elif core._signature(orig_map[sid]) != core._signature(fin_map[sid]):
                errors.append(
                    f"{label} 保留对象被改写：shape_id={sid} "
                    f"name={fin_map[sid].name}"
                )

        kept = set(info["kept"])
        for ph in fin.placeholders:
            sid = int(ph.shape_id)
            if core._is_title(ph):
                if not (ph.has_text_frame and ph.text_frame.text.strip()):
                    errors.append(f"{label} 标题占位符为空：shape_id={sid}")
                continue
            text = ph.text_frame.text if getattr(ph, "has_text_frame", False) else ""
            if not text.strip() and not core._image_sha(ph) and sid not in kept:
                errors.append(
                    f"{label} 存在未处置的空占位符：shape_id={sid} name={ph.name}"
                )
        for sh in fin.shapes:
            text = sh.text_frame.text if getattr(sh, "has_text_frame", False) else ""
            if text and core.PROMPT_RE.search(text):
                errors.append(f"{label} 存在模板占位提示文本：shape_id={sh.shape_id}")

    return {
        "ok": not errors,
        "errors": errors,
        "base_deck_sha256": core._sha(base_path),
        "pptx_sha256": core._sha(pptx_path),
        "plan_sha256": core._sha(plan_path) if plan_path else None,
        "ledger_sha256": core._sha(ledger_path) if ledger_path else None,
        "checked_reused_slides": checked,
        "id_reused": reused,
    }


core._residual_audit = _residual_audit


def _cli(args):
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve())] + args,
        capture_output=True, text=True,
    )


def _reuse_selftest():
    """Synthetic regression test: deleted highest ID reused by a new picture."""
    core._require_pptx()
    core._init_types()
    try:
        from PIL import Image
    except ImportError:
        core._die("reuse-selftest 需要 Pillow")
    import deck_tool  # noqa: F401
    from pptx import Presentation
    from pptx.util import Inches

    with tempfile.TemporaryDirectory(prefix="ped-reuse-") as tmp:
        td = Path(tmp)
        base = td / "starting.pptx"
        img = td / "new.png"
        Image.new("RGB", (96, 64), (40, 100, 160)).save(img)

        prs = Presentation()
        layout = None
        for cand in prs.slide_layouts:
            if core._has_title(cand) and not any(ph.placeholder_format.type in core.CONTENT_TYPES for ph in cand.placeholders):
                layout = cand
                break
        if layout is None:
            core._die("默认模板缺少仅标题版式，无法运行 reuse-selftest")
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "Fixture title"
        old = slide.shapes.add_textbox(Inches(1), Inches(4), Inches(3), Inches(0.4))
        old.text_frame.text = "OLD OBJECT AT HIGHEST ID"
        old_id = int(old.shape_id)
        prs.save(str(base))

        ledger = {
            "case_id": "reuse-selftest-not-eval",
            "evidence": [{
                "id": "E0", "source_file": "fixture.pptx",
                "locator": "p.1 title", "quote": "Fixture title",
                "kind": "metadata", "ownership": "this_work", "confidence": "high",
            }],
        }
        plan = {
            "case_id": "reuse-selftest-not-eval",
            "audience": "fixture", "duration_sec": 10,
            "slide_constraint": {"mode": "exact", "count": 1},
            "required_roles": ["title"],
            "pages": [{
                "page": 1, "role": "title", "title": "Fixture title",
                "claim": "Fixture claim", "body": [],
                "evidence": ["E0"], "planned_sec": 10,
                "layout": layout.name,
                "notes": "仅用于接口自检，不是正式案例讲稿。",
                "image": {"path": str(img), "caption": "Fixture Fig. 1 caption"},
                "existing_slide": 1,
                "residual_objects": [{"shape_id": old_id, "action": "remove"}],
            }],
        }
        plan_p, ledger_p = td / "plan.json", td / "ledger.json"
        core._dump(plan_p, plan)
        core._dump(ledger_p, ledger)

        clean = td / "clean.pptx"
        prepare = _cli([
            "prepare", "--base-deck", str(base), "--plan", str(plan_p),
            "--ledger", str(ledger_p), "--out-deck", str(clean),
            "--report", str(td / "prepare.json"),
        ])
        if prepare.returncode != 0:
            core._die("reuse-selftest prepare 失败：" + prepare.stdout + prepare.stderr)

        good = td / "good.pptx"
        build = _cli([
            "build", "--base-deck", str(clean), "--plan", str(plan_p),
            "--ledger", str(ledger_p), "--out", str(good),
            "--report", str(td / "build_clean.json"),
        ])
        if build.returncode != 0:
            core._die("reuse-selftest clean build 失败：" + build.stdout + build.stderr)

        good_audit = td / "good_audit.json"
        audit = _cli([
            "audit", "--pptx", str(good), "--plan", str(plan_p),
            "--base-deck", str(base), "--ledger", str(ledger_p),
            "--out", str(good_audit),
        ])
        if audit.returncode != 0:
            core._die("reuse-selftest 合法 ID 复用被误判：" + audit.stdout + audit.stderr)
        report = json.loads(good_audit.read_text(encoding="utf-8"))
        if not report.get("residual", {}).get("id_reused"):
            core._die("reuse-selftest 未触发最高 ID 被新对象复用的场景")

        dirty = td / "dirty.pptx"
        _cli([
            "build", "--base-deck", str(base), "--plan", str(plan_p),
            "--ledger", str(ledger_p), "--out", str(dirty),
            "--report", str(td / "build_dirty.json"),
        ])
        dirty_audit = td / "dirty_audit.json"
        bad = _cli([
            "audit", "--pptx", str(dirty), "--plan", str(plan_p),
            "--base-deck", str(base), "--ledger", str(ledger_p),
            "--out", str(dirty_audit),
        ])
        if bad.returncode == 0:
            core._die("reuse-selftest 未删除的旧对象未被拦截")

        print(json.dumps({
            "ok": True, "fixture": "synthetic reuse regression; not an official case",
            "reused_shape_id": old_id,
            "valid_reuse_accepted": True, "true_residual_rejected": True,
            "version": VERSION,
        }, ensure_ascii=False))
    return 0


def main():
    core.__file__ = str(Path(__file__).resolve())
    if len(sys.argv) > 1 and sys.argv[1] == "reuse-selftest":
        return _reuse_selftest()
    a = sys.argv[1:]
    if a and a[0] == "selftest":
        return core.main()
    return core.main()


if __name__ == "__main__":
    sys.exit(main())
