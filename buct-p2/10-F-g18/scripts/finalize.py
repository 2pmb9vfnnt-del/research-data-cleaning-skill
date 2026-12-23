#!/usr/bin/env python3
"""Finalize: bind plan, reviews and render, resolve coverage, publish /app/output."""
import argparse, copy, json, shutil, sys
from datetime import datetime, timezone
from pathlib import Path
from deck import sha_file, read_json, dump, pages_digest, now

ELEMENTS = ("paper_story", "page_structure", "figure_refs",
            "narrative_logic", "template_constraints", "export_rendering")
SLIDE_ELEMENTS = ("paper_story", "page_structure", "narrative_logic")
RESULT_REQUIRED = ("case_id", "status", "main_result", "sources", "uncertainty")
REVIEW_CHECKS = ("facts", "numbers", "figure_refs", "visual_text",
                 "visual_overlap", "fonts", "images")
BASIS_KEYS = ("facts", "numbers", "figure_refs")
MUTATIONS = {"replace_text", "place_image", "delete_shape", "delete_placeholder",
             "remove_empty_placeholder", "add_slide", "replace_picture_placeholder",
             "set_notes"}
PUBLISH = ("result.json", "plan.json", "presentation.pptx", "presentation.pdf", "pages",
           "page_map.json", "coverage.json", "contract.json", "validation.json",
           "changes.jsonl", "build_manifest.json", "render_manifest.json",
           "template_map.json", "page_reviews.json")


def append_change(directory, event, **kw):
    with open(Path(directory) / "changes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now(), "event": event, **kw}, ensure_ascii=False) + "\n")


def issue(issues, code, detail, blocking=True):
    issues.append({"code": code, "detail": detail, "blocking": blocking})


def read_events(path):
    events = []
    p = Path(path)
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                events.append(obj)
    return events


def summarize_changes(path):
    events = read_events(path)
    renders = [e for e in events if e.get("event") == "render_finished"]
    first = next((i for i, e in enumerate(events)
                  if e.get("event") == "render_finished"), None)
    rework = sorted({str(e["slide"]) for i, e in enumerate(events)
                     if first is not None and i > first and e.get("slide")
                     and e.get("event") in MUTATIONS})
    return {"events": len(events),
            "builds": sum(e.get("event") == "build_finished" for e in events),
            "render_attempts": sum(e.get("event") == "render_started" for e in events),
            "failed_renders": sum(e.get("status") == "fail" for e in renders),
            "rework_pages": len(rework), "rework_page_ids": rework}


def rebind_images(run, page_map, plan):
    """Bind placed geometry by per-slide image order, not by image path."""
    if not isinstance(page_map, dict) or not isinstance(plan, dict):
        return page_map
    slides = plan.get("slides") if isinstance(plan.get("slides"), list) else []
    by_id = {str(c.get("id")): c for c in slides if isinstance(c, dict)}
    events = read_events(Path(run) / "changes.jsonl")
    start = 0
    for i, e in enumerate(events):
        if e.get("event") == "start":
            start = i
    counters, placements = {}, {}
    for e in events[start:]:
        if e.get("event") != "place_image":
            continue
        sid = str(e.get("slide", ""))
        if not sid:
            continue
        index = counters.get(sid, 0) + 1
        counters[sid] = index
        placements[(sid, index)] = e
    for entry in page_map.get("slides") if isinstance(page_map.get("slides"), list) else []:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("slide"))
        cfg = by_id.get(sid, {})
        images = []
        for index, im in enumerate(cfg.get("images") or [], 1):
            if not isinstance(im, dict):
                continue
            item = {"index": index, "path": im.get("path"),
                    "source_ref": im.get("source_ref"), "alt": im.get("alt", ""),
                    "fit": im.get("fit", "contain")}
            if im.get("placeholder") is not None:
                item["placeholder"] = im.get("placeholder")
            if im.get("box_pt") is not None:
                item["box_pt"] = im.get("box_pt")
            placed = placements.get((sid, index))
            if isinstance(placed, dict):
                item["placed_bbox_pt"] = placed.get("bbox_pt")
                item["scale"] = placed.get("scale")
            images.append(item)
        entry["images"] = images
    dump(Path(run) / "page_map.json", page_map)
    return page_map


def verify_render(run, pptx_sha, expected):
    reasons = []
    rm = read_json(run / "render_manifest.json", None)
    digest = ""
    if not isinstance(rm, dict):
        return False, None, ["render_manifest.json missing or unreadable"], ""
    if rm.get("status") != "pass":
        reasons.append("render status is not pass")
    if not pptx_sha or rm.get("pptx_sha256") != pptx_sha:
        reasons.append("render pptx_sha256 does not match current presentation.pptx")
    if not (run / "presentation.pdf").is_file():
        reasons.append("presentation.pdf missing")
    if not (run / "pages").is_dir():
        reasons.append("pages directory missing")
    else:
        try:
            digest = pages_digest(run / "pages", expected)
        except Exception as exc:
            reasons.append(f"cannot hash rendered pages: {type(exc).__name__}: {exc}")
        if digest and rm.get("pages_sha256") != digest:
            reasons.append("render pages_sha256 does not match current page images")
    if rm.get("pptx_slides") != expected or rm.get("pdf_pages") != expected:
        reasons.append(f"rendered page counts differ from expected {expected}")
    pages = rm.get("pages")
    if not isinstance(pages, list) or len(pages) != expected:
        reasons.append("render manifest page list incomplete")
    else:
        for entry in pages:
            rel = entry.get("png") if isinstance(entry, dict) else None
            if not rel or not (run / rel).is_file():
                reasons.append(f"missing page image: {rel}")
                break
    return (not reasons), rm, reasons, digest


def verify_reviews(run, case_id, pptx_sha, pages_sha, render_ok, page_ids):
    reasons = []
    rv = read_json(run / "page_reviews.json", None)
    if not isinstance(rv, dict):
        return False, None, ["page_reviews.json missing or unreadable"]
    if not render_ok:
        reasons.append("render not verified against current pptx")
    if rv.get("schema_version") != 1:
        reasons.append("review schema_version must be 1")
    if str(rv.get("case_id", "")) != case_id:
        reasons.append("review case_id differs")
    if not str(rv.get("reviewer", "")).strip():
        reasons.append("review reviewer is required")
    if not str(rv.get("reviewed_at", "")).strip():
        reasons.append("review reviewed_at is required")
    if rv.get("pptx_sha256") != pptx_sha:
        reasons.append("review pptx_sha256 does not match current presentation.pptx")
    if not pages_sha or rv.get("pages_sha256") != pages_sha:
        reasons.append("review pages_sha256 does not match current rendered pages")
    slides = rv.get("slides")
    if not isinstance(slides, list):
        reasons.append("review slides must be a list")
        slides = []
    ids = [str(s.get("id")) for s in slides if isinstance(s, dict)]
    if ids != page_ids:
        reasons.append("review slide ids/order differ from plan")
    for s in slides:
        if not isinstance(s, dict):
            reasons.append("review slide entry is not an object")
            continue
        sid = s.get("id")
        checks = s.get("checks")
        if not isinstance(checks, dict):
            reasons.append(f"{sid}: checks object missing")
        else:
            bad = [k for k in REVIEW_CHECKS if checks.get(k) is not True]
            if bad:
                reasons.append(f"{sid}: checks not true: {', '.join(bad)}")
        devs = s.get("deviations")
        if not isinstance(devs, list):
            reasons.append(f"{sid}: deviations must be a list")
        elif any(not isinstance(x, str) for x in devs):
            reasons.append(f"{sid}: deviations entries must be strings")
        basis = s.get("review_basis")
        if not isinstance(basis, dict):
            reasons.append(f"{sid}: review_basis object missing")
        else:
            for key in BASIS_KEYS:
                if not str(basis.get(key, "")).strip():
                    reasons.append(f"{sid}: review_basis.{key} missing")
    return (not reasons), rv, reasons


def resolve_entry(entry, ctx):
    if not isinstance(entry, str) or not entry.strip():
        return {"entry": entry, "resolved": False,
                "reason": "evidence must be a non-empty string"}
    e = entry.strip()
    if e in ctx["page_ids"]:
        return {"entry": e, "kind": "slide", "resolved": True}
    p = Path(e)
    if not p.is_absolute():
        p = (ctx["run"] / e).resolve()
    if not p.is_file():
        return {"entry": e, "kind": "artifact", "resolved": False,
                "reason": "file missing at finalize time"}
    name = e.replace("\\", "/")
    if name.startswith("./"):
        name = name[2:]
    if name == "page_reviews.json":
        if not ctx["review_ok"]:
            return {"entry": e, "kind": "review", "resolved": False,
                    "reason": "page review not verified against current deck and render"}
        return {"entry": e, "kind": "review", "resolved": True, "sha256": sha_file(p)}
    if name in ("render_manifest.json", "presentation.pdf") or name.startswith("pages/"):
        if not ctx["render_ok"]:
            return {"entry": e, "kind": "render", "resolved": False,
                    "reason": "render not verified against current pptx"}
        return {"entry": e, "kind": "render", "resolved": True, "sha256": sha_file(p)}
    if name == "template_map.json":
        tm = read_json(p, {}) or {}
        if not ctx["base_sha"] or tm.get("sha256") != ctx["base_sha"]:
            return {"entry": e, "kind": "artifact", "resolved": False,
                    "reason": "template_map sha256 does not match build base pptx"}
        return {"entry": e, "kind": "artifact", "resolved": True, "sha256": sha_file(p)}
    if name == "coverage.json":
        return {"entry": e, "kind": "artifact", "resolved": False,
                "reason": "coverage cannot cite itself; cite validation.json or a concrete artifact"}
    if p.suffix.lower() == ".json":
        data = read_json(p, None)
        if isinstance(data, dict) and data.get("pptx_sha256") \
                and data["pptx_sha256"] != ctx["pptx_sha"]:
            return {"entry": e, "kind": "artifact", "resolved": False,
                    "reason": "artifact pptx_sha256 does not match current pptx"}
    return {"entry": e, "kind": "artifact", "resolved": True, "sha256": sha_file(p)}


def check_task_refs(plan, base, issues):
    tr = plan.get("task_refs")
    if not isinstance(tr, dict):
        issue(issues, "task_refs_missing", "plan.task_refs is required")
        return
    for key in ("audience", "duration_min", "expected_slides"):
        r = tr.get(key)
        if not isinstance(r, dict):
            issue(issues, "task_ref_missing", f"plan.task_refs.{key} is required")
            continue
        f = str(r.get("file", "")).strip()
        if not f:
            issue(issues, "task_ref_file_missing", f"plan.task_refs.{key}.file is required")
            continue
        p = Path(f)
        if not p.is_absolute():
            p = (base / p).resolve()
        if not p.is_file():
            issue(issues, "task_ref_file_unreadable",
                  f"plan.task_refs.{key}.file missing: {p}")
        if not str(r.get("locator", "")).strip():
            issue(issues, "task_ref_locator_missing",
                  f"plan.task_refs.{key}.locator is required")
        if r.get("page") is not None and (
                not isinstance(r["page"], int) or r["page"] < 1):
            issue(issues, "task_ref_page_invalid", f"plan.task_refs.{key}.page is invalid")


def validate_result(result, contract):
    probs = []
    for k in RESULT_REQUIRED:
        if result.get(k) in (None, "", [], {}):
            probs.append(f"result field missing or empty: {k}")
    if isinstance(contract, dict):
        for k in contract:
            if k not in result:
                probs.append(f"original output_contract field missing: {k}")
    if result.get("status") == "complete":
        if result.get("issues"):
            probs.append("status complete with non-empty issues")
        mr = result.get("main_result") or {}
        if not (isinstance(mr.get("pptx"), dict) and mr["pptx"].get("sha256")):
            probs.append("status complete without verified pptx in main_result")
        if "pdf" not in mr:
            probs.append("status complete without verified pdf in main_result")
        if not mr.get("plan"):
            probs.append("status complete without published plan.json")
        if not (result.get("page_reviews") or {}).get("path"):
            probs.append("status complete without verified page review")
        if not ((result.get("validation") or {}).get("finalize") or {}).get(
                "page_reviews_verified"):
            probs.append("status complete without page_reviews_verified gate")
    return probs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--case", required=True)
    ap.add_argument("--dest", default="/app/output")
    a = ap.parse_args()
    run, dest = Path(a.run_dir).resolve(), Path(a.dest).resolve()
    issues = []
    run_id = "finalize-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    case_path = Path(a.case).resolve()
    case = read_json(case_path, None)
    if not isinstance(case, dict):
        issue(issues, "case_unreadable", f"cannot read case.json: {a.case}")
        case = {}
    plan_arg = read_json(a.plan, None)
    if not isinstance(plan_arg, dict):
        issue(issues, "plan_unreadable", f"cannot read plan: {a.plan}")
    snap_path = run / "plan.json"
    snap = read_json(snap_path, None)
    if not isinstance(snap, dict):
        issue(issues, "plan_snapshot_missing",
              "build snapshot plan.json missing; cannot certify built plan")
        plan = plan_arg if isinstance(plan_arg, dict) else {}
    else:
        if isinstance(plan_arg, dict) and snap != plan_arg:
            issue(issues, "plan_snapshot_mismatch",
                  "--plan differs from the plan snapshot recorded at build time")
        plan = snap
    check_task_refs(plan, case_path.parent, issues)
    pptx = run / "presentation.pptx"
    page_map = read_json(run / "page_map.json", None)
    if not pptx.is_file():
        issue(issues, "pptx_missing", f"{pptx} is missing")
    if not isinstance(page_map, dict):
        issue(issues, "page_map_missing", "page_map.json missing or unreadable")
        page_map = {}
    else:
        page_map = rebind_images(run, page_map, plan)
    manifest = read_json(run / "build_manifest.json", None)
    if not isinstance(manifest, dict):
        issue(issues, "build_manifest_missing", "build_manifest.json missing or unreadable")
        manifest = {}
    if snap_path.is_file():
        snap_sha = sha_file(snap_path)
        recorded_snap = ((manifest.get("inputs") or {}).get("plan") or {}).get(
            "snapshot_sha256")
        if not recorded_snap:
            issue(issues, "plan_snapshot_unbound", "build_manifest lacks plan snapshot hash")
        elif recorded_snap != snap_sha:
            issue(issues, "plan_snapshot_stale",
                  "plan.json hash differs from build_manifest snapshot")
    val = read_json(run / "validation.json", {}) or {}
    pptx_sha = sha_file(pptx) if pptx.is_file() else ""
    if pptx_sha and manifest.get("pptx_sha256") != pptx_sha:
        issue(issues, "pptx_stale",
              "presentation.pptx hash differs from build_manifest; re-run render and finalize")
    if manifest.get("status") == "failed":
        issue(issues, "build_failed", "build_manifest status is failed")

    case_id = str(case.get("case_id") or plan.get("case_id") or "")
    if not case_id:
        issue(issues, "case_id_missing", "no case_id in case.json or plan")
    if plan.get("case_id") and case.get("case_id") \
            and str(plan["case_id"]) != str(case["case_id"]):
        issue(issues, "case_id_mismatch", "plan case_id differs from case.json")
    if manifest and str(manifest.get("case_id", "")) != case_id:
        issue(issues, "case_id_mismatch", "build_manifest case_id differs")
    if str(page_map.get("case_id", "")) != case_id:
        issue(issues, "case_id_mismatch", "page_map case_id differs")

    case_contract = case.get("output_contract")
    if case_contract is None:
        issue(issues, "contract_missing", "case.json has no output_contract")
    elif read_json(run / "contract.json", None) != case_contract:
        issue(issues, "contract_mismatch",
              "contract.json does not equal case.json output_contract")

    slides = plan.get("slides") if isinstance(plan.get("slides"), list) else []
    page_ids = [str(c.get("id")) for c in slides if isinstance(c, dict)]
    if not str(plan.get("audience", "")).strip():
        issue(issues, "audience_missing", "plan.audience is required")
    dur = plan.get("duration_min")
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur <= 0:
        issue(issues, "duration_missing", "plan.duration_min must be a positive number")
    if int(plan.get("expected_slides", -1) or -1) != len(slides):
        issue(issues, "slide_count_mismatch", "plan.expected_slides must equal slides length")
    if len(set(page_ids)) != len(page_ids):
        issue(issues, "duplicate_slide_id", "plan slide ids must be unique")
    for c in slides:
        if not isinstance(c, dict):
            issue(issues, "plan_entry_invalid", "plan slide entry is not an object")
            continue
        sid = str(c.get("id"))
        if "uncertainty" not in c:
            issue(issues, "page_uncertainty_missing",
                  f"{sid}: plan entry lacks uncertainty (use [] or '' when none known)")
        elif not isinstance(c["uncertainty"], (str, list)):
            issue(issues, "page_uncertainty_invalid",
                  f"{sid}: uncertainty must be a string or list")
        for field, code in (("page_type", "page_type_missing"),
                            ("claim", "claim_missing"), ("notes", "notes_missing")):
            if not str(c.get(field, "")).strip():
                issue(issues, code, f"{sid}: plan.{field} is required")

    pm_slides = page_map.get("slides") if isinstance(page_map.get("slides"), list) else []
    pm_ids = [str(s.get("slide")) for s in pm_slides if isinstance(s, dict)]
    if pm_ids != page_ids:
        issue(issues, "page_map_order_mismatch", "page_map slides do not match plan order/ids")
    for s in pm_slides:
        if isinstance(s, dict) and not s.get("structural") and not s.get("source_refs"):
            issue(issues, "source_refs_missing",
                  f"{s.get('slide')}: content slide lacks source_refs")

    expected = int(plan.get("expected_slides") or len(slides))
    render_ok, rm, render_reasons, pages_sha = verify_render(run, pptx_sha, expected)
    if not render_ok:
        issue(issues, "render_unverified", "; ".join(render_reasons) or "render not verified")
    review_ok, rv, review_reasons = verify_reviews(
        run, case_id, pptx_sha, pages_sha, render_ok, page_ids)
    if not review_ok:
        issue(issues, "page_reviews_unverified",
              "; ".join(review_reasons) or "page review not verified")

    cov_src = plan.get("coverage")
    if not isinstance(cov_src, dict):
        cov_src = (read_json(run / "coverage.json", {}) or {}).get("evidence", {})
    base_sha = ((manifest.get("inputs") or {}).get("base_pptx") or {}).get("sha256", "")
    ctx = {"run": run, "pptx_sha": pptx_sha, "base_sha": base_sha,
           "render_ok": render_ok, "review_ok": review_ok, "page_ids": set(page_ids)}
    evidence, missing_el, unresolved = {}, [], []
    for el in ELEMENTS:
        entries = cov_src.get(el) if isinstance(cov_src, dict) else None
        if not isinstance(entries, list) or not entries:
            evidence[el] = []
            missing_el.append(el)
            continue
        res = [resolve_entry(x, ctx) for x in entries]
        evidence[el] = res
        if not all(r["resolved"] for r in res):
            unresolved.append(el)
    missing_slide_ev = [el for el in SLIDE_ELEMENTS if el not in missing_el and not any(
        r.get("kind") == "slide" and r.get("resolved") for r in evidence.get(el, []))]
    constraints = plan.get("constraints") if isinstance(plan.get("constraints"), dict) else {}
    req = [str(x) for x in constraints.get("required_page_types", [])]
    found = sorted({c.get("page_type") for c in slides
                    if isinstance(c, dict) and c.get("page_type")})
    missing_types = sorted(set(req) - set(found))
    cov_status = "complete" if not missing_el and not unresolved and not missing_types \
        and not missing_slide_ev else "incomplete"
    coverage = {"case_id": case_id, "run_id": run_id, "pptx_sha256": pptx_sha,
                "pages_sha256": pages_sha,
                "required_page_types": req, "found_page_types": found,
                "missing_page_types": missing_types, "required_elements": list(ELEMENTS),
                "slide_evidence_required": list(SLIDE_ELEMENTS),
                "missing_slide_elements": missing_slide_ev,
                "missing_elements": missing_el, "unresolved_elements": unresolved,
                "evidence": evidence, "status": cov_status}
    if missing_el:
        issue(issues, "coverage_elements_missing",
              "missing evidence for: " + ", ".join(missing_el))
    if unresolved:
        issue(issues, "coverage_evidence_unresolved",
              "missing/stale/future evidence for: " + ", ".join(unresolved))
    if missing_slide_ev:
        issue(issues, "coverage_slide_evidence_missing",
              "elements need a verified planned slide: " + ", ".join(missing_slide_ev))
    if missing_types:
        issue(issues, "page_types_missing",
              "required page types not built: " + ", ".join(missing_types))

    blocking = [i for i in issues if i.get("blocking")]
    has_core = pptx.is_file() and bool(pm_slides)
    status = "complete" if not blocking else ("partial" if has_core else "failed")

    dump(run / "coverage.final.json", coverage)
    val["page_reviews"] = {"status": "pass" if review_ok else "fail",
                           "pptx_sha256": pptx_sha, "pages_sha256": pages_sha,
                           "reasons": review_reasons}
    val["finalize"] = {"run_id": run_id, "status": status, "checked_at": now(),
                       "coverage_status": cov_status, "issues": issues,
                       "pptx_sha256": pptx_sha, "render_verified": render_ok,
                       "page_reviews_verified": review_ok}
    dump(run / "validation.json", val)
    append_change(run, "finalize", run_id=run_id, status=status,
                  issues=[i["code"] for i in issues], render_verified=render_ok,
                  page_reviews_verified=review_ok)

    artifacts = {
        "plan.json": run / "plan.json",
        "presentation.pptx": run / "presentation.pptx",
        "page_map.json": run / "page_map.json",
        "coverage.json": run / "coverage.final.json",
        "contract.json": run / "contract.json",
        "validation.json": run / "validation.json",
        "changes.jsonl": run / "changes.jsonl",
        "build_manifest.json": run / "build_manifest.json",
        "render_manifest.json": run / "render_manifest.json",
        "template_map.json": run / "template_map.json"}
    if render_ok:
        artifacts["presentation.pdf"] = run / "presentation.pdf"
        artifacts["pages"] = run / "pages"
    if review_ok:
        artifacts["page_reviews.json"] = run / "page_reviews.json"

    same = dest == run
    if not same:
        dest.mkdir(parents=True, exist_ok=True)
        q = dest / "quarantine" / run_id
        q.mkdir(parents=True, exist_ok=True)
        for n in PUBLISH:
            p = dest / n
            if p.exists():
                shutil.move(str(p), str(q / n))
        for name, src in artifacts.items():
            src = Path(src)
            if not src.exists():
                continue
            tmp = dest / (name + ".tmp")
            if tmp.exists():
                if tmp.is_dir():
                    shutil.rmtree(tmp)
                else:
                    tmp.unlink()
            if src.is_dir():
                shutil.copytree(src, tmp)
            else:
                shutil.copy2(src, tmp)
            tmp.rename(dest / name)

    target_dir = run if same else dest
    main_result = {}
    if (target_dir / "presentation.pptx").is_file():
        main_result["pptx"] = {"path": "presentation.pptx",
                               "sha256": sha_file(target_dir / "presentation.pptx")}
    if render_ok and (target_dir / "presentation.pdf").is_file():
        main_result["pdf"] = {"path": "presentation.pdf",
                              "sha256": sha_file(target_dir / "presentation.pdf")}
        main_result["pages_dir"] = "pages"
        main_result["page_count"] = expected
    if review_ok and (target_dir / "page_reviews.json").is_file():
        main_result["page_reviews"] = "page_reviews.json"
    if (target_dir / "plan.json").is_file():
        main_result["plan"] = "plan.json"
    for name in ("page_map.json", "coverage.json"):
        if (target_dir / name).is_file():
            main_result[name.split(".")[0]] = name

    plan_by_id = {str(c.get("id")): c for c in slides if isinstance(c, dict)}
    sources = []
    for s in pm_slides:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("slide"))
        sources.append({"slide": sid, "page_type": s.get("page_type"),
                        "claim": s.get("claim"),
                        "source_refs": s.get("source_refs", []),
                        "images": s.get("images", []),
                        "uncertainty": plan_by_id.get(sid, {}).get("uncertainty")})
    page_unc = {str(c.get("id")): c.get("uncertainty") for c in slides
                if isinstance(c, dict) and c.get("uncertainty") not in (None, "", [])}
    uncertainty = {"plan": plan.get("uncertainty", plan.get("uncertainties", [])),
                   "pages": page_unc, "unverified": val.get("unverified", [])}
    devs = []
    if isinstance(rv, dict) and isinstance(rv.get("slides"), list):
        for s in rv["slides"]:
            if isinstance(s, dict) and isinstance(s.get("deviations"), list):
                for d in s["deviations"]:
                    devs.append({"slide": s.get("id"), "deviation": d})
    metrics = summarize_changes(run / "changes.jsonl")

    result = copy.deepcopy(case_contract) if isinstance(case_contract, dict) else {}
    result.update({
        "case_id": case_id, "status": status, "main_result": main_result,
        "sources": sources, "uncertainty": uncertainty, "issues": issues,
        "page_reviews": {"status": "pass" if review_ok else "fail",
                         "path": "page_reviews.json" if review_ok else None,
                         "reasons": review_reasons, "deviations": devs},
        "run": {"finalize_run_id": run_id, "build_run_id": manifest.get("run_id"),
                "render_run_id": rm.get("run_id") if isinstance(rm, dict) else None,
                "run_dir": str(run), "dest": str(dest), "finalized_at": now(),
                "metrics": metrics},
        "validation": {"build": val.get("build"), "render": val.get("render"),
                       "page_reviews": val["page_reviews"], "finalize": val["finalize"]}})

    def write_result(obj):
        dump(run / "result.json", obj)
        if not same:
            dest.mkdir(parents=True, exist_ok=True)
            dump(dest / "result.json", obj)

    write_result(result)
    problems = validate_result(result, case_contract)
    if problems:
        for p in problems:
            issue(issues, "result_selfcheck", p)
        result["status"] = "partial" if main_result else "failed"
        result["issues"] = issues
        result["validation"]["finalize"]["status"] = result["status"]
        result["validation"]["finalize"]["issues"] = issues
        dump(target_dir / "validation.json", val)
        write_result(result)
    print(f"finalize status={result['status']} coverage={cov_status} "
          f"render_verified={render_ok} reviews_verified={review_ok} dest={dest}")
    for i in issues:
        print(f"  [{i['code']}] {i['detail']}", file=sys.stderr)
    return 0 if result["status"] == "complete" else (1 if result["status"] == "partial" else 2)


if __name__ == "__main__":
    sys.exit(main())
