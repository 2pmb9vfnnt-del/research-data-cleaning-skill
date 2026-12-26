#!/usr/bin/env python3
"""Verify and recompute paired run statistics from recorded logs.

Skill runs must retain native reports and deliverables (result.json,
audit_report.json, render_record.json, deck_plan.json, evidence_ledger.json,
talk.pptx, talk.pdf, and per-slide previews); metrics-only skill entries are
invalid.  `input_template_sha256` identifies the original input template or
starting deck for pairing, while `template_sha256` identifies the actual build
source used for render and audit checks.  In max slide-constraint mode paired
runs may differ in actual page count as long as both respect the cap.  No
scores or missing values are fabricated.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{64}$")
NATIVE = ("result.json", "audit_report.json", "render_record.json", "deck_plan.json", "evidence_ledger.json")
DELIVERABLES = ("talk.pptx", "talk.pdf")
LIMITS = "脚本只重算日志中已有字段；不生成科学质量评分，不补填缺失值，不替代平台白板。"
BAD_SW = {"", "unknown", "n/a", "none", "tbd"}


def _load(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _dict(v):
    return v if isinstance(v, dict) else None


def _int(v):
    return None if isinstance(v, bool) or not isinstance(v, int) else v


def _num(v):
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) else float(v)


def _sha(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if SHA_RE.match(value) else None


def _sw(v):
    obj = _dict(v)
    if obj is None:
        return None
    return {k: str(obj.get(k) or "").strip() for k in ("renderer", "version", "office_version")}


def _extract(entry):
    condition = str(entry.get("condition") or "")
    repetition = _int(entry.get("repetition"))
    directory = Path(str(entry.get("dir") or ""))
    rec = {
        "condition": condition, "repetition": repetition, "dir": str(directory),
        "native_logs": {name: False for name in NATIVE},
        "native_artifacts": {name: False for name in DELIVERABLES},
        "preview_count": 0, "problems": [],
        "case_id": None, "wall_time_sec": None, "manual_edit_count": None,
        "manual_edit_pages": None, "page_count": None, "slide_constraint": None,
        "template_sha256": None, "input_template_sha256": None,
        "pair_template_sha256": None, "software": None, "status": None,
        "hash_chain_ok": None, "audit_ok": None, "completion_blockers": None,
        "notes_gate_ok": None, "fact_checks_total": None, "fact_checks_verified": None,
    }
    probs = rec["problems"]
    if not directory.is_dir():
        probs.append("运行目录不存在")
        return rec
    native = {name: (directory / name).is_file() for name in NATIVE}
    artifacts = {name: (directory / name).is_file() for name in DELIVERABLES}
    preview_dir = directory / "previews"
    previews = sorted(preview_dir.glob("*.png")) if preview_dir.is_dir() else []
    rec["native_logs"] = native
    rec["native_artifacts"] = artifacts
    rec["preview_count"] = len(previews)
    if condition == "skill":
        for name, exists in native.items():
            if not exists:
                probs.append(f"skill 缺少原生日志 {name}")
        for name, exists in artifacts.items():
            if not exists:
                probs.append(f"skill 缺少原生交付件 {name}")
        if not previews:
            probs.append("skill 缺少逐页预览 previews/*.png")
    metrics = _dict(_load(directory / "metrics.json"))
    result = _dict(_load(directory / "result.json"))
    audit = _dict(_load(directory / "audit_report.json"))
    render = _dict(_load(directory / "render_record.json"))
    plan = _dict(_load(directory / "deck_plan.json"))
    if metrics is None:
        probs.append("缺少 metrics.json")
        return rec
    if str(metrics.get("condition") or "") != condition:
        probs.append("metrics.condition 与清单不一致")
    if _int(metrics.get("repetition")) != repetition:
        probs.append("metrics.repetition 与清单不一致")
    case_id = metrics.get("case_id") or (result or {}).get("case_id")
    rec["case_id"] = case_id
    if not case_id:
        probs.append("case_id 缺失")
    wall = _num(metrics.get("wall_time_sec"))
    edits = _int(metrics.get("manual_edit_count"))
    pages = metrics.get("manual_edit_pages")
    if wall is None or wall < 0:
        probs.append("wall_time_sec 缺失或为负")
    if edits is None or edits < 0:
        probs.append("manual_edit_count 缺失或为负")
    if not isinstance(pages, list) or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in pages):
        probs.append("manual_edit_pages 必须是正整数页码数组")
        pages = None
    elif edits is not None and len(pages) != edits:
        probs.append("manual_edit_count 与 manual_edit_pages 数量不一致")
    elif len(set(pages)) != len(pages):
        probs.append("manual_edit_pages 含重复页码")
    rec["wall_time_sec"], rec["manual_edit_count"], rec["manual_edit_pages"] = wall, edits, pages
    rconst = _dict((result or {}).get("constraints")) or {}
    page_count = _int(metrics.get("page_count"))
    if page_count is None:
        page_count = _int(rconst.get("page_count"))
    rec["page_count"] = page_count
    if page_count is None or page_count <= 0:
        probs.append("page_count 缺失或无效")
    if condition == "skill" and page_count and previews and len(previews) != page_count:
        probs.append("skill 逐页预览数量与 page_count 不一致")
    sc = metrics.get("slide_constraint")
    if not isinstance(sc, dict):
        sc = rconst.get("slide_constraint")
    rec["slide_constraint"] = sc if isinstance(sc, dict) else None
    if rec["slide_constraint"] is None:
        probs.append("slide_constraint 缺失")
    else:
        mode, count = str(sc.get("mode") or ""), _int(sc.get("count"))
        if mode not in {"exact", "max"} or count is None or count <= 0:
            probs.append("slide_constraint.mode/count 无效")
        elif page_count is not None:
            if mode == "exact" and page_count != count:
                probs.append("exact 模式下 page_count 必须等于 count")
            if mode == "max" and page_count > count:
                probs.append("max 模式下 page_count 超出上限")

    h = _dict((result or {}).get("hashes")) or {}
    build_raw = metrics.get("template_sha256")
    if build_raw is None:
        build_raw = h.get("template") or h.get("template_sha256")
    build_sha = _sha(build_raw)
    if not build_sha:
        probs.append("template_sha256 缺失或不是 64 位十六进制")
    rec["template_sha256"] = build_sha

    input_raw = metrics.get("input_template_sha256")
    if input_raw is None:
        input_raw = h.get("input_template") or h.get("input_template_sha256")
    input_sha = _sha(input_raw)
    if input_raw is not None and not input_sha:
        probs.append("input_template_sha256 不是 64 位十六进制")
    rec["input_template_sha256"] = input_sha
    pair_sha = input_sha or build_sha
    rec["pair_template_sha256"] = pair_sha
    if pair_sha is None:
        probs.append("用于配对的原始模板哈希缺失")
    if render is not None and build_sha is not None:
        rts = _sha(render.get("template_sha256"))
        if rts and rts != build_sha:
            probs.append("metrics.template_sha256 与 render_record 不一致")

    sw = _sw(metrics.get("software"))
    if sw is None or any(v.lower() in BAD_SW for v in sw.values()):
        probs.append("software 需含 renderer/version/office_version")
        sw = None
    rec["software"] = sw
    status = metrics.get("status") or (result or {}).get("status")
    rec["status"] = status
    if not status:
        probs.append("status 缺失")
    if result is not None:
        if metrics.get("status") and metrics.get("status") != result.get("status"):
            probs.append("metrics.status 与 result.status 不一致")
        if case_id and result.get("case_id") and result.get("case_id") != case_id:
            probs.append("case_id 与 result 不一致")
        if page_count is not None and rconst.get("page_count") is not None and rconst.get("page_count") != page_count:
            probs.append("page_count 与 result 不一致")
        if rec["slide_constraint"] and rconst.get("slide_constraint") and rconst.get("slide_constraint") != rec["slide_constraint"]:
            probs.append("slide_constraint 与 result 不一致")
    if render is not None and sw is not None:
        for key in ("renderer", "version", "office_version"):
            value = str(render.get(key) or "").strip()
            if value and value != sw[key]:
                probs.append(f"software.{key} 与 render_record 不一致")
    hashes = _dict((result or {}).get("hashes")) or {}
    if result is not None and audit is not None and render is not None:
        checks = {
            "pptx_audit": bool(hashes.get("pptx") and audit.get("pptx_sha256") == hashes.get("pptx")),
            "pptx_render": bool(hashes.get("pptx") and render.get("source_sha256") == hashes.get("pptx")),
            "pdf_render": bool(hashes.get("pdf") and render.get("pdf_sha256") == hashes.get("pdf")),
            "plan_audit": bool(hashes.get("plan") and audit.get("plan_sha256") == hashes.get("plan")),
            "ledger_audit": bool(hashes.get("ledger") and audit.get("ledger_sha256") == hashes.get("ledger")),
        }
        rec["hash_chain_ok"] = all(checks.values())
        if not rec["hash_chain_ok"]:
            probs.append("哈希链不匹配：" + ",".join(k for k, v in checks.items() if not v))
    else:
        rec["hash_chain_ok"] = None
    rec["audit_ok"] = audit.get("ok") if audit is not None and isinstance(audit.get("ok"), bool) else metrics.get("audit_ok")
    blockers = result.get("completion_blockers") if result is not None else metrics.get("completion_blockers")
    rec["completion_blockers"] = len(blockers) if isinstance(blockers, list) else blockers if isinstance(blockers, int) and not isinstance(blockers, bool) else None
    gate = _dict((result or {}).get("notes_gate"))
    rec["notes_gate_ok"] = gate.get("ok") if gate is not None and isinstance(gate.get("ok"), bool) else None
    ftotal = fverified = None
    if plan is not None and isinstance(plan.get("pages"), list):
        ftotal = fverified = 0
        for page in plan["pages"]:
            for check in (page.get("fact_checks") if isinstance(page, dict) and isinstance(page.get("fact_checks"), list) else []):
                if isinstance(check, dict):
                    ftotal += 1
                    if check.get("status") == "verified" and str(check.get("result") or "").strip():
                        fverified += 1
    if ftotal is None:
        ftotal, fverified = _int(metrics.get("fact_checks_total")), _int(metrics.get("fact_checks_verified"))
    rec["fact_checks_total"], rec["fact_checks_verified"] = ftotal, fverified
    return rec


def _compatible(a, b):
    for key in ("case_id", "slide_constraint", "pair_template_sha256", "software"):
        if a.get(key) is None or b.get(key) is None or a.get(key) != b.get(key):
            return False
    sc = a["slide_constraint"]
    mode, count = sc.get("mode"), sc.get("count")
    pa, pb = a.get("page_count"), b.get("page_count")
    if pa is None or pb is None:
        return False
    if mode == "exact":
        return pa == pb == count
    if mode == "max":
        return pa <= count and pb <= count
    return False


def _brief(rec):
    keys = ("condition", "repetition", "case_id", "status", "wall_time_sec", "manual_edit_count",
            "manual_edit_pages", "page_count", "slide_constraint", "input_template_sha256",
            "template_sha256", "pair_template_sha256", "software", "audit_ok", "notes_gate_ok",
            "hash_chain_ok", "fact_checks_total", "fact_checks_verified",
            "completion_blockers", "native_logs", "native_artifacts", "preview_count", "problems")
    return {k: rec.get(k) for k in keys}


def _stat(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return {"n": 0, "values": [], "mean": None, "median": None}
    return {"n": len(vals), "values": vals, "mean": round(statistics.fmean(vals), 3),
            "median": round(float(statistics.median(vals)), 3)}


def _native_complete(rec):
    return (all(rec.get("native_logs", {}).values())
            and all(rec.get("native_artifacts", {}).values())
            and (rec.get("preview_count") or 0) > 0)


def evaluate(manifest, repetitions=3, conditions=("baseline", "skill")):
    runs = manifest.get("runs") if isinstance(manifest, dict) else None
    if not isinstance(runs, list) or not runs:
        return {"ok": False, "invalid_reasons": ["manifest.runs 必须是非空数组"], "runs": [], "pairs": [], "stats": {}, "limits": LIMITS}
    invalid, records = [], []
    for idx, entry in enumerate(runs, 1):
        if not isinstance(entry, dict):
            invalid.append(f"第 {idx} 个运行条目不是对象")
            continue
        rec = _extract(entry)
        records.append(rec)
        for p in rec["problems"]:
            invalid.append(f"{rec['condition']}#{rec['repetition']}: {p}")
    groups, seen = defaultdict(list), set()
    for rec in records:
        c, r = rec["condition"], rec["repetition"]
        if c not in conditions or r is None or r < 1 or r > repetitions:
            invalid.append(f"无效条件/重复：{c}#{r}")
            continue
        if (c, r) in seen:
            invalid.append(f"{c}#{r}: 重复条目")
            continue
        seen.add((c, r)); groups[c].append(rec)
    by_key = {}
    for c in conditions:
        for r in range(1, repetitions + 1):
            m = [x for x in groups[c] if x["repetition"] == r]
            if len(m) != 1:
                invalid.append(f"{c}#{r}: 缺少唯一运行记录")
            else:
                by_key[(c, r)] = m[0]
    pairs, deltas = [], {"wall_time_sec": [], "manual_edit_count": []}
    for r in range(1, repetitions + 1):
        a, b = by_key.get((conditions[0], r)), by_key.get((conditions[1], r))
        pair = {"repetition": r}
        if a: pair[conditions[0]] = _brief(a)
        if b: pair[conditions[1]] = _brief(b)
        pair["comparable"] = bool(a and b and _compatible(a, b))
        if a and b and not pair["comparable"]:
            invalid.append(f"重复 {r}: 条件不一致或页数约束不兼容")
        if pair["comparable"]:
            for key in ("wall_time_sec", "manual_edit_count"):
                if a.get(key) is not None and b.get(key) is not None:
                    d = round(b[key] - a[key], 3) if key == "wall_time_sec" else b[key] - a[key]
                    pair["delta_" + key] = d; deltas[key].append(d)
        pairs.append(pair)
    stats = {}
    for c in conditions:
        rs = groups.get(c, [])
        stats[c] = {
            "n": len(rs), "statuses": [x["status"] for x in rs],
            "complete_runs": sum(x["status"] == "complete" for x in rs),
            "audit_ok_runs": sum(x["audit_ok"] is True for x in rs),
            "hash_chain_ok_runs": sum(x["hash_chain_ok"] is True for x in rs),
            "wall_time_sec": _stat([x["wall_time_sec"] for x in rs]),
            "manual_edit_count": _stat([x["manual_edit_count"] for x in rs]),
            "fact_checks_verified": sum(x["fact_checks_verified"] or 0 for x in rs),
            "fact_checks_total": sum(x["fact_checks_total"] or 0 for x in rs),
        }
    quality = {c: bool(groups.get(c)) and all(_native_complete(x) for x in groups[c]) for c in conditions}
    return {
        "schema": "paper-evidence-deck.paired_report.v2", "comparison_id": manifest.get("comparison_id") if isinstance(manifest, dict) else None,
        "ok": not invalid, "conditions": list(conditions), "repetitions": repetitions,
        "invalid_reasons": invalid, "pairs": pairs, "stats": stats,
        "mean_pair_deltas": {k: round(statistics.fmean(v), 3) if v else None for k, v in deltas.items()},
        "quality_recomputable": quality, "runs": [_brief(x) for x in records], "limits": LIMITS,
    }


def main():
    parser = argparse.ArgumentParser(description="paired comparison recomputation")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--condition", action="append", dest="condition")
    args = parser.parse_args()
    if args.repetitions < 1:
        raise SystemExit("ERROR: --repetitions 必须为正整数")
    conds = tuple(dict.fromkeys(args.condition or ("baseline", "skill")))
    if len(conds) != 2:
        raise SystemExit("ERROR: 需要恰好两个条件")
    manifest = _load(args.manifest)
    if not isinstance(manifest, dict):
        raise SystemExit(f"ERROR: manifest 读取失败：{args.manifest}")
    report = evaluate(manifest, args.repetitions, conds)
    if args.out:
        out = Path(args.out); out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": report["ok"], "out": str(out.resolve()), "invalid": len(report["invalid_reasons"]),
                          "quality_recomputable": report["quality_recomputable"]}, ensure_ascii=False))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
