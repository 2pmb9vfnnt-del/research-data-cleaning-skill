#!/usr/bin/env python3
"""Synthetic static regression checks for delivery gates.

These fixtures are not official cases and do not run Office or real rendering.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import gatekeeper as gate
import pairing

SHA = "a" * 64
SW = {"renderer": "office", "version": "1", "office_version": "16"}


def _save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _render(template, **over):
    rec = {
        "status": "ok", "renderer": "office", "version": "1", "office_version": "16",
        "font_substitutions": [], "generated_at": "2026-01-01T00:00:00+00:00",
        "template_sha256": gate._sha(template), "source_sha256": "p", "pdf_sha256": "q",
    }
    rec.update(over)
    return rec


def _run_dir(root, cond, rep, pages, mode="max", count=3, native=True, build_sha=SHA, input_sha=None):
    d = root / f"{cond}-{rep}"
    d.mkdir(parents=True, exist_ok=True)
    sc = {"mode": mode, "count": count}
    metrics = {
        "condition": cond, "repetition": rep, "case_id": "fixture-not-eval",
        "wall_time_sec": 10.0 + rep, "manual_edit_count": 0, "manual_edit_pages": [],
        "page_count": pages, "slide_constraint": sc, "template_sha256": build_sha,
        "software": SW, "status": "complete",
    }
    if input_sha is not None:
        metrics["input_template_sha256"] = input_sha
    _save(d / "metrics.json", metrics)
    if cond == "skill":
        (d / "talk.pptx").write_bytes(b"fixture-pptx")
        (d / "talk.pdf").write_bytes(b"fixture-pdf")
        pdir = d / "previews"
        pdir.mkdir(parents=True, exist_ok=True)
        for page in range(1, pages + 1):
            (pdir / f"slide-{page:02d}.png").write_bytes(b"fixture-png")
        if native:
            _save(d / "result.json", {
                "case_id": "fixture-not-eval", "status": "complete",
                "constraints": {"page_count": pages, "slide_constraint": sc},
                "hashes": {"pptx": "p", "pdf": "q", "plan": "r", "ledger": "s"},
                "notes_gate": {"ok": True}, "completion_blockers": [],
            })
            _save(d / "audit_report.json", {"ok": True, "pptx_sha256": "p", "plan_sha256": "r", "ledger_sha256": "s"})
            _save(d / "render_record.json", {
                "renderer": "office", "version": "1", "office_version": "16",
                "template_sha256": build_sha, "source_sha256": "p", "pdf_sha256": "q",
            })
            _save(d / "deck_plan.json", {"pages": []})
            _save(d / "evidence_ledger.json", {"evidence": []})
    return {"condition": cond, "repetition": rep, "dir": str(d)}


def _guard_failure(td):
    out = td / "guardfail"
    out.mkdir(parents=True, exist_ok=True)
    _save(out / "result.json", {"case_id": "fixture-not-eval", "status": "complete",
                               "completion_blockers": []})
    case = td / "guard_case.json"
    _save(case, {"case_id": "fixture-not-eval", "output_contract": {"required": ["status"]}})
    fake = td / "fake_extras.py"
    fake.write_text("import sys\nsys.exit(7)\n", encoding="utf-8")
    old_extras = gate.EXTRAS
    gate.EXTRAS = fake
    try:
        rc = gate.cmd_guard(["--case", str(case), "--out-dir", str(out)])
    finally:
        gate.EXTRAS = old_extras
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    if rc == 0 or res.get("status") == "complete":
        raise SystemExit("finalize 失败后仍保留 complete")
    stale = res.get("quarantined_previous_result")
    if not stale or not Path(stale).is_file():
        raise SystemExit("finalize 失败后旧 result.json 未被隔离")


def main():
    with tempfile.TemporaryDirectory(prefix="ped-r6-") as tmp:
        td = Path(tmp)
        template = td / "template.pptx"
        template.write_bytes(b"synthetic-template")
        good = _render(template)
        build = {"template": str(template)}
        if gate.render_meta_errors(good, build, {"template_sha256": gate._sha(template)}):
            raise SystemExit("完整渲染元数据未通过")
        if not gate.render_meta_errors(_render(template, office_version="unknown"), build):
            raise SystemExit("缺少 Office 版本未被拒绝")
        if not gate.render_meta_errors(_render(template, font_substitutions=None), build):
            raise SystemExit("缺少字体记录未被拒绝")
        if not gate.render_meta_errors(_render(template, generated_at="bad"), build):
            raise SystemExit("坏时间未被拒绝")
        if not gate.render_meta_errors(_render(template, template_sha256="b" * 64), build):
            raise SystemExit("模板哈希错配未被拒绝")

        plan = {"pages": [{"page": 1, "role": "method", "claim": "方法是示例", "body": ["方法名称示例"],
                           "fact_checks": [{"text": "方法名称示例", "covers": ["claim"], "evidence": ["E1"]}]}]}
        if not gate.fact_cover_errors(plan):
            raise SystemExit("未覆盖正文要点未被拒绝")
        plan["pages"][0]["fact_checks"][0]["covers"] = ["claim", 1]
        if gate.fact_cover_errors(plan):
            raise SystemExit("完整覆盖未通过")

        base = _run_dir(td, "baseline", 1, 2)
        skill = _run_dir(td, "skill", 1, 3)
        report = pairing.evaluate({"comparison_id": "fixture", "runs": [base, skill]}, 1)
        if not report["ok"]:
            raise SystemExit("max 模式不同实际页数被误判")
        (Path(skill["dir"]) / "result.json").unlink()
        report = pairing.evaluate({"comparison_id": "fixture", "runs": [base, skill]}, 1)
        if report["ok"]:
            raise SystemExit("skill 缺失原生日志未被拒绝")

        same_base = _run_dir(td / "same", "baseline", 1, 2, build_sha=SHA)
        same_skill = _run_dir(td / "same", "skill", 1, 3, build_sha="b" * 64, input_sha=SHA)
        report = pairing.evaluate({"comparison_id": "same-input", "runs": [same_base, same_skill]}, 1)
        if not report["ok"]:
            raise SystemExit("同原始模板不同清理副本被误判：" + "; ".join(report["invalid_reasons"]))

        diff_base = _run_dir(td / "diff", "baseline", 1, 2, build_sha=SHA)
        diff_skill = _run_dir(td / "diff", "skill", 1, 3, build_sha="b" * 64, input_sha="c" * 64)
        report = pairing.evaluate({"comparison_id": "diff-input", "runs": [diff_base, diff_skill]}, 1)
        if report["ok"]:
            raise SystemExit("不同原始模板未被拒绝")

        for name in ("evidence_ledger.json", "talk.pptx", "talk.pdf", "previews"):
            root = td / ("missing-" + name.replace(".", "_"))
            miss_base = _run_dir(root, "baseline", 1, 2)
            miss_skill = _run_dir(root, "skill", 1, 3)
            target = Path(miss_skill["dir"]) / name
            if name == "previews":
                shutil.rmtree(target)
            else:
                target.unlink()
            report = pairing.evaluate({"comparison_id": "missing-" + name, "runs": [miss_base, miss_skill]}, 1)
            if report["ok"]:
                raise SystemExit(f"skill 缺少 {name} 未被拒绝")

        miss_base = _run_dir(td / "miss", "baseline", 1, 2, build_sha=SHA)
        miss_skill = {"condition": "skill", "repetition": 1, "dir": str(td / "miss" / "absent")}
        report = pairing.evaluate({"comparison_id": "missing-dir", "runs": [miss_base, miss_skill]}, 1)
        if report["ok"] or not any("运行目录不存在" in r for r in report["invalid_reasons"]):
            raise SystemExit("缺少运行目录未被拒绝")
        if any(report["runs"][1].get("native_logs", {}).values()):
            raise SystemExit("缺少目录时 native_logs 未初始化为 false")

        _guard_failure(td)

        print(json.dumps({
            "ok": True, "fixture": "synthetic static regression; not an official case",
            "render_meta_gate": True, "fact_cover_gate": True,
            "skill_native_logs_required": True, "skill_deliverables_required": True,
            "max_page_count_flexible": True, "same_input_different_clean_passed": True,
            "different_input_rejected": True, "missing_dir_invalid": True,
            "guard_failure_isolates_stale_result": True,
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
