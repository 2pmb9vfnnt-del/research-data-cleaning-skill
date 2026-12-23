#!/usr/bin/env python3
"""Formal gate wrapper: audit binding, failure precedence, partial source retention."""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate
from pagemap_digest import geometry_digest

gate.SKILL_VERSION = "1.9.0"
if "layout_audit.json" not in gate.PUBLISHED:
    gate.PUBLISHED = tuple(gate.PUBLISHED) + ("layout_audit.json",)


def classify_result(result):
    status = str(result.get("status", ""))
    codes = {str(i.get("code")) for i in result.get("issues", [])
             if isinstance(i, dict)}
    if status == "complete":
        return "complete"
    if status == "partial":
        if codes & {"dependency_missing", "checkpoint_recovery", "build_failed"}:
            return "runtime_failure"
        if codes & {"renderer_missing"}:
            return "unverifiable"
        if codes & gate.UNCERTAIN_CODES:
            return "unverifiable"
        return "partial"
    prior = result.get("classification")
    if prior in ("missing_material", "unverifiable", "runtime_failure"):
        return prior
    if codes & gate.MISSING_CODES:
        return "missing_material"
    if codes & {"renderer_missing"}:
        return "unverifiable"
    if codes & gate.UNCERTAIN_CODES:
        return "unverifiable"
    return "runtime_failure"


gate.classify_result = classify_result


def audit_binding_problems(run):
    run = Path(run)
    pm = gate.safe_json(run / "page_map.json", {}) or {}
    rm = gate.safe_json(run / "render_manifest.json", None)
    la = gate.safe_json(run / "layout_audit.json", None)
    pdf = run / "presentation.pdf"
    probs = []
    if not isinstance(rm, dict):
        return ["render_manifest.json missing or unreadable"]
    if rm.get("status") != "pass":
        probs.append("render status is not pass")
    if rm.get("layout_audit") != "pass":
        probs.append("render_manifest lacks layout_audit=pass")
    if not isinstance(la, dict):
        probs.append("layout_audit.json missing or unreadable")
        return probs
    if la.get("status") != "pass":
        probs.append("layout_audit status is not pass")
    pdf_sha = gate.sha_file(pdf) if pdf.is_file() else ""
    if not pdf_sha or la.get("pdf_sha256") != pdf_sha:
        probs.append("layout audit is not bound to current presentation.pdf")
    if rm.get("layout_audit_pdf_sha256") != la.get("pdf_sha256"):
        probs.append("render_manifest audit pdf hash differs from layout_audit")
    pm_sha = geometry_digest(pm)
    if la.get("page_map_audit_sha256") != pm_sha:
        probs.append("layout audit is not bound to current page_map geometry")
    if rm.get("layout_audit_page_map_sha256") != la.get("page_map_audit_sha256"):
        probs.append("render_manifest audit page_map hash differs from layout_audit")
    return probs


_orig_run_finalize = gate.run_finalize


def run_finalize_checked(run, dest, plan, case_path):
    rc, res, cid = _orig_run_finalize(run, dest, plan, case_path)
    if not isinstance(res, dict):
        return rc, res, cid
    probs = audit_binding_problems(run)
    if not probs:
        dest_p, run_p = Path(dest).resolve(), Path(run).resolve()
        if dest_p != run_p and (run_p / "layout_audit.json").is_file():
            shutil.copy2(run_p / "layout_audit.json", dest_p / "layout_audit.json")
        return rc, res, cid
    if res.get("status") != "complete":
        return rc, res, cid
    gate.add_issue(run, dest, {
        "code": "layout_audit_unbound",
        "blocking": True,
        "detail": "complete requires a current layout audit: " + "; ".join(probs),
    })
    target = Path(dest) / "result.json"
    res = gate.safe_json(target, None) or res
    return 1, res, cid


gate.run_finalize = run_finalize_checked

_orig_manual_publish = gate.manual_publish


def manual_publish_enriched(out, dest, case_path, code, detail, category, stage="render"):
    res = _orig_manual_publish(out, dest, case_path, code, detail, category, stage=stage)
    if not isinstance(res, dict):
        return res
    out_p, dest_p = Path(out).resolve(), Path(dest).resolve()
    plan = gate.safe_json(out_p / "plan.json", {}) or {}
    pm = gate.safe_json(out_p / "page_map.json", {}) or {}
    plan_slides = plan.get("slides") if isinstance(plan.get("slides"), list) else []
    by_id = {str(c.get("id")): c for c in plan_slides if isinstance(c, dict)}
    pm_slides = pm.get("slides") if isinstance(pm.get("slides"), list) else []
    sources = []
    for s in pm_slides:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("slide"))
        cfg = by_id.get(sid, {})
        sources.append({
            "slide": sid,
            "page_type": s.get("page_type"),
            "claim": s.get("claim"),
            "source_refs": s.get("source_refs", []),
            "images": s.get("images") or cfg.get("images") or [],
            "uncertainty": cfg.get("uncertainty"),
        })
    page_unc = {str(c.get("id")): c.get("uncertainty") for c in plan_slides
                if isinstance(c, dict) and c.get("uncertainty") not in (None, "", [])}
    prior = res.get("uncertainty") if isinstance(res.get("uncertainty"), dict) else {}
    res["sources"] = sources
    res["uncertainty"] = {
        "plan": plan.get("uncertainty", plan.get("uncertainties", [])),
        "pages": page_unc,
        "unverified": list(prior.get("unverified") or []),
    }
    for target in {out_p, dest_p}:
        gate.dump(target / "result.json", res)
    return res


gate.manual_publish = manual_publish_enriched

if __name__ == "__main__":
    sys.exit(gate.main())
