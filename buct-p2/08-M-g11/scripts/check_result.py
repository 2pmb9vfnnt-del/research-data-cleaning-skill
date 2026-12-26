#!/usr/bin/env python3
"""Check result.json against contract, delivery status, science/render/visual/exact-text records."""
import argparse, hashlib, json, re, sys
from pathlib import Path

SCHEMA_VERSION = "1.2"
SUFFIXES = {".pptx", ".pdf", ".png", ".json", ".md", ".txt"}
CHECK_VALUES = {"pass", "fail", "not_run", "not_applicable"}
BLOCKING_ACCEPT = {
    "overflow", "text_overflow", "overlap", "clipping", "clipped", "text_clipped",
    "missing_glyph", "glyph_missing", "font_missing", "font_substitution",
    "font_fallback", "off_slide", "out_of_bounds", "unreadable", "distorted",
}


def add(rep, bucket, code, where, message):
    rep[bucket].append({"code": code, "where": where, "message": message})


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        v = json.load(f)
    if not isinstance(v, dict):
        raise ValueError("top-level JSON must be an object")
    return v


def write(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def present(v):
    return v not in (None, "", [], {})


def get_path(obj, dotted):
    cur = obj
    for part in str(dotted).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None, False
    return cur, True


def strings_in(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from strings_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings_in(v)
    elif isinstance(obj, str):
        yield obj


def resolve_path(value, outdir):
    p = Path(str(value))
    return p if p.is_absolute() else Path(outdir) / p


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def primary_deck(result, outdir, contract):
    pf = contract.get("primary_deck_field")
    keys = [pf] if isinstance(pf, str) and pf else [
        "artifacts.deck", "artifacts.editable_deck", "artifacts.presentation", "deck"
    ]
    for key in keys:
        value, ok = get_path(result, key)
        if ok and isinstance(value, str) and value.strip():
            return resolve_path(value, outdir)
    return None


def locate(args, result, outdir, attr, result_key, filename):
    value = getattr(args, attr, None)
    if not value and isinstance(result.get(result_key), str) and result.get(result_key):
        value = result.get(result_key)
    if not value:
        value = Path(outdir) / filename
    return Path(str(value))


def check_science_report(rep, result, args, outdir):
    value = result.get("science_report")
    path = Path(value) if isinstance(value, str) and value else Path(args.science_report or Path(outdir) / "science_check.json")
    if not path.is_file():
        add(rep, "errors", "science_report_missing", "result", str(path))
        return
    try:
        report = load(path)
    except Exception as exc:
        add(rep, "errors", "science_report_unreadable", str(path), str(exc))
        return
    if report.get("summary", {}).get("ok") is not True:
        add(rep, "errors", "science_report_not_ok", str(path), "summary.ok is not true")
    if report.get("errors"):
        add(rep, "errors", "science_report_has_errors", str(path), "science report contains errors")
    if not isinstance(report.get("pages"), list) or not report["pages"]:
        add(rep, "errors", "science_report_pages_missing", str(path), "pages must be non-empty")
    cid = report.get("case_id")
    if cid and result.get("case_id") and cid != result.get("case_id"):
        add(rep, "errors", "science_report_case_mismatch", str(path), "case_id differs")
    reported_plan = str(report.get("plan_sha256", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", reported_plan):
        add(rep, "errors", "science_report_plan_hash_invalid", str(path), "plan_sha256 must be 64 hex")
    else:
        plan_path = locate(args, result, outdir, "plan", "page_plan", "page_plan.json")
        if not plan_path.is_file():
            add(rep, "errors", "science_plan_missing", str(path), f"current plan not found: {plan_path}")
        elif sha256_file(plan_path) != reported_plan:
            add(rep, "errors", "science_report_plan_stale", str(path),
                "plan_sha256 does not match current page_plan")
    reported_ev = str(report.get("evidence_sha256", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", reported_ev):
        add(rep, "errors", "science_report_evidence_hash_invalid", str(path),
            "evidence_sha256 must be 64 hex; run check_science.py --evidence")
    else:
        ev_path = locate(args, result, outdir, "evidence", "evidence_map", "evidence_map.json")
        if not ev_path.is_file():
            add(rep, "errors", "science_evidence_missing", str(path), f"current evidence map not found: {ev_path}")
        elif sha256_file(ev_path) != reported_ev:
            add(rep, "errors", "science_report_evidence_stale", str(path),
                "evidence_sha256 does not match current evidence_map")


def check_exact_text_report(rep, result, args, outdir, primary):
    value = result.get("exact_text_report")
    arg = getattr(args, "exact_report", None)
    path = Path(value) if isinstance(value, str) and value else Path(arg or Path(outdir) / "exact_text_check.json")
    if not path.is_file():
        add(rep, "errors", "exact_text_report_missing", "result", str(path))
        return
    try:
        report = load(path)
    except Exception as exc:
        add(rep, "errors", "exact_text_report_unreadable", str(path), str(exc))
        return
    if report.get("summary", {}).get("ok") is not True:
        add(rep, "errors", "exact_text_report_not_ok", str(path), "summary.ok is not true")
    if report.get("errors"):
        add(rep, "errors", "exact_text_report_has_errors", str(path), "exact text report contains errors")
    if not isinstance(report.get("slides"), list) or not report["slides"]:
        add(rep, "errors", "exact_text_report_slides_missing", str(path), "slides must be non-empty")
    cid = report.get("case_id")
    if cid and result.get("case_id") and cid != result.get("case_id"):
        add(rep, "errors", "exact_text_report_case_mismatch", str(path), "case_id differs")
    reported_plan = str(report.get("plan_sha256", ""))
    if not re.fullmatch(r"[0-9a-f]{64}", reported_plan):
        add(rep, "errors", "exact_text_plan_hash_invalid", str(path), "plan_sha256 must be 64 hex")
    else:
        plan_path = locate(args, result, outdir, "plan", "page_plan", "page_plan.json")
        if not plan_path.is_file():
            add(rep, "errors", "exact_text_plan_missing", str(path), f"current plan not found: {plan_path}")
        elif sha256_file(plan_path) != reported_plan:
            add(rep, "errors", "exact_text_report_plan_stale", str(path),
                "plan_sha256 does not match current page_plan")
    reported_deck = str(report.get("deck_sha256", "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", reported_deck):
        add(rep, "errors", "exact_text_deck_hash_invalid", str(path), "deck_sha256 must be 64 hex")
    elif primary is None or not primary.is_file():
        add(rep, "errors", "exact_text_deck_missing", str(path), "primary deck is unavailable for hash check")
    elif sha256_file(primary) != reported_deck:
        add(rep, "errors", "exact_text_report_deck_stale", str(path),
            "deck_sha256 does not match current primary deck")


def check_render_record(rep, result, args, outdir, contract):
    value = result.get("render_record")
    path = Path(value) if isinstance(value, str) and value else Path(args.render_record or Path(outdir) / "render_record.json")
    if not path.is_file():
        add(rep, "errors", "render_record_missing", "result", str(path))
        return None, None
    try:
        rr = load(path)
    except Exception as exc:
        add(rep, "errors", "render_record_unreadable", str(path), str(exc))
        return None, None
    if rr.get("status") != "pass":
        add(rep, "errors", "render_record_not_pass", str(path), "status must be pass")
    tool = rr.get("tool")
    if not isinstance(tool, dict) or not str(tool.get("name", "")).strip() or not str(tool.get("version", "")).strip():
        add(rep, "errors", "render_tool_missing", str(path), "tool.name and tool.version are required")
    deck = None
    deck_value = rr.get("deck")
    if not deck_value:
        add(rep, "errors", "render_deck_missing", str(path), "deck path is required")
    else:
        deck = resolve_path(deck_value, outdir)
        if not deck.is_file():
            add(rep, "errors", "render_deck_not_found", str(path), str(deck))
        else:
            expected = str(rr.get("deck_sha256", "")).lower()
            if not re.fullmatch(r"[0-9a-f]{64}", expected):
                add(rep, "errors", "render_deck_hash_invalid", str(path), "deck_sha256 must be 64 hex")
            elif sha256_file(deck) != expected:
                add(rep, "errors", "render_deck_hash_mismatch", str(path), "deck_sha256 does not match current deck")
    primary = primary_deck(result, outdir, contract)
    if primary is None:
        add(rep, "errors", "primary_deck_missing", "result", "no declared primary deck")
    elif not primary.is_file():
        add(rep, "errors", "primary_deck_not_found", "result", str(primary))
    elif deck is not None and primary.resolve() != deck.resolve():
        add(rep, "errors", "primary_deck_differs_from_render_deck", "result",
            f"{primary} != {deck}")
    pdf_value = rr.get("pdf")
    if not pdf_value:
        add(rep, "errors", "render_pdf_missing", str(path), "pdf path is required")
    else:
        pdf = resolve_path(pdf_value, outdir)
        if not pdf.is_file() or pdf.stat().st_size == 0:
            add(rep, "errors", "render_pdf_not_found", str(path), str(pdf))
    count = rr.get("page_count")
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        add(rep, "errors", "render_page_count_invalid", str(path), str(count))
        return rr, None
    pages = rr.get("pages")
    if not isinstance(pages, list):
        add(rep, "errors", "render_pages_missing", str(path), "pages must be a list")
        return rr, None
    if len(pages) != count:
        add(rep, "errors", "render_page_count_mismatch", str(path), f"page_count={count}, pages={len(pages)}")
    seen = set()
    for j, item in enumerate(pages):
        iw = f"{path}.pages[{j}]"
        if not isinstance(item, dict):
            add(rep, "errors", "render_page_type", iw, "page entry must be an object")
            continue
        num = item.get("page")
        if not isinstance(num, int) or isinstance(num, bool) or not (1 <= num <= count):
            add(rep, "errors", "render_page_number_invalid", iw, str(num))
        else:
            seen.add(num)
        png_value = item.get("png")
        if not png_value:
            add(rep, "errors", "render_png_missing", iw, "png path is required")
        else:
            png = resolve_path(png_value, outdir)
            if not png.is_file() or png.stat().st_size == 0:
                add(rep, "errors", "render_png_not_found", iw, str(png))
    if seen != set(range(1, count + 1)):
        add(rep, "errors", "render_pages_incomplete", str(path), "every page must have one non-empty PNG")
    return rr, count


def check_visual_review(rep, result, args, outdir, rr, page_count):
    value = result.get("visual_review")
    path = Path(value) if isinstance(value, str) and value else Path(getattr(args, "visual_review", None) or Path(outdir) / "visual_review.json")
    if not path.is_file():
        add(rep, "errors", "visual_review_missing", "result", str(path))
        return
    try:
        vr = load(path)
    except Exception as exc:
        add(rep, "errors", "visual_review_unreadable", str(path), str(exc))
        return
    if vr.get("status") != "pass":
        add(rep, "errors", "visual_review_not_pass", str(path), "status must be pass")
    expected_deck = str(rr.get("deck_sha256", "")).lower() if isinstance(rr, dict) else ""
    got_deck = str(vr.get("deck_sha256", "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", got_deck):
        add(rep, "errors", "visual_review_deck_hash_invalid", str(path), "deck_sha256 must be 64 hex")
    elif expected_deck and got_deck != expected_deck:
        add(rep, "errors", "visual_review_deck_hash_mismatch", str(path),
            "visual review deck_sha256 differs from render deck")
    pages = vr.get("pages")
    if not isinstance(pages, list):
        add(rep, "errors", "visual_review_pages_missing", str(path), "pages must be a list")
        return
    if page_count is None:
        add(rep, "errors", "visual_review_page_count_unverified", str(path), "render page_count unavailable")
    elif len(pages) != page_count:
        add(rep, "errors", "visual_review_page_count_mismatch", str(path),
            f"render page_count={page_count}, visual pages={len(pages)}")
    seen = set()
    for j, item in enumerate(pages):
        iw = f"{path}.pages[{j}]"
        if not isinstance(item, dict):
            add(rep, "errors", "visual_page_type", iw, "page entry must be an object")
            continue
        num = item.get("page")
        if not isinstance(num, int) or isinstance(num, bool) or num <= 0 or (page_count is not None and num > page_count):
            add(rep, "errors", "visual_page_number_invalid", iw, str(num))
        elif num in seen:
            add(rep, "errors", "visual_page_duplicate", iw, str(num))
        else:
            seen.add(num)
        if item.get("reviewed") is not True:
            add(rep, "errors", "visual_page_not_reviewed", iw, "reviewed must be true")
        png_value = item.get("png")
        if not png_value:
            add(rep, "errors", "visual_png_missing", iw, "png path is required")
        else:
            png = resolve_path(png_value, outdir)
            if not png.is_file() or png.stat().st_size == 0:
                add(rep, "errors", "visual_png_not_found", iw, str(png))
            else:
                ph = str(item.get("png_sha256", "")).lower()
                if not re.fullmatch(r"[0-9a-f]{64}", ph):
                    add(rep, "errors", "visual_png_hash_invalid", iw, "png_sha256 must be 64 hex")
                elif sha256_file(png) != ph:
                    add(rep, "errors", "visual_png_hash_mismatch", iw, "png_sha256 does not match file")
        issues = item.get("issues")
        if not isinstance(issues, list):
            add(rep, "errors", "visual_issues_missing", iw, "issues must be a list")
            continue
        for k, issue in enumerate(issues):
            qw = f"{iw}.issues[{k}]"
            if not isinstance(issue, dict):
                add(rep, "errors", "visual_issue_type", qw, "issue must be an object")
                continue
            typ = str(issue.get("type", "")).strip()
            disp = str(issue.get("disposition", "")).strip()
            note = str(issue.get("note", "")).strip()
            if not typ:
                add(rep, "errors", "visual_issue_type_missing", qw, "type is required")
            if disp not in {"resolved", "false_positive", "accepted"}:
                add(rep, "errors", "visual_issue_unresolved", qw, f"disposition {disp!r} is not closed")
            if not note:
                add(rep, "errors", "visual_issue_note_missing", qw, "note is required")
            key = re.sub(r"[\s\-]+", "_", typ.lower())
            if disp == "accepted" and key in BLOCKING_ACCEPT:
                add(rep, "errors", "visual_issue_not_resolved", qw,
                    f"anomaly {typ!r} cannot be closed as accepted")
    if page_count is not None and seen != set(range(1, page_count + 1)):
        add(rep, "errors", "visual_pages_incomplete", str(path), "every rendered page needs a visual review entry")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--result", required=True)
    ap.add_argument("--contract", required=True)
    ap.add_argument("--output-dir", default="/app/output")
    ap.add_argument("--report", required=True)
    ap.add_argument("--science-report")
    ap.add_argument("--exact-report")
    ap.add_argument("--render-record")
    ap.add_argument("--visual-review")
    ap.add_argument("--plan")
    ap.add_argument("--evidence")
    args = ap.parse_args()
    rep = {"tool": "check_result.py", "schema_version": SCHEMA_VERSION,
           "caveat": "Contract/status check only; does not certify scientific accuracy or rendered quality.",
           "errors": [], "warnings": [], "summary": {}}
    try:
        result = load(args.result)
        contract = load(args.contract)
    except Exception as exc:
        add(rep, "errors", "read_failed", args.result, str(exc))
        write(args.report, rep)
        return 2

    cid = contract.get("case_id")
    if cid and result.get("case_id") != cid:
        add(rep, "errors", "case_id_mismatch", "result", f"expected {cid!r}, got {result.get('case_id')!r}")
    status = result.get("status")
    allowed = contract.get("allowed_status") or ["complete", "partial", "failed"]
    if status not in allowed:
        add(rep, "errors", "status_invalid", "result", f"status {status!r} not in {allowed}")

    for field in contract.get("required_fields") or []:
        value, ok = get_path(result, field)
        if not ok or not present(value):
            add(rep, "errors", "missing_or_empty_contract_field", "result", str(field))
    for field in contract.get("required_present_fields") or []:
        value, ok = get_path(result, field)
        if not ok:
            add(rep, "errors", "missing_contract_field", "result", str(field))

    for field in contract.get("require_checks") or []:
        value, ok = get_path(result, field)
        if not ok:
            add(rep, "errors", "required_check_missing", "result", str(field))
            continue
        val = str(value).lower()
        if val not in CHECK_VALUES:
            add(rep, "errors", "check_value_invalid", "result", f"{field}={value!r}")
        elif status == "complete" and val != "pass":
            add(rep, "errors", "complete_with_unpassed_check", "result", f"{field}={value!r}")
        elif status == "partial" and val == "fail":
            add(rep, "errors", "partial_with_failed_check", "result", f"{field}={value!r}")

    outdir = str(args.output_dir).rstrip("/") or "/"
    prefix = outdir + "/"
    checked_paths = set()
    for text in strings_in(result):
        s = str(text).strip()
        if s.startswith(prefix) and Path(s).suffix.lower() in SUFFIXES:
            checked_paths.add(s)
            if not Path(s).is_file():
                add(rep, "errors", "artifact_path_missing", "result", s)

    for path in contract.get("required_artifact_paths") or []:
        p = str(path)
        if not Path(p).is_file():
            add(rep, "errors", "required_artifact_missing", "contract", p)
        if p.startswith(prefix) and p not in checked_paths:
            add(rep, "warnings", "required_path_not_in_result", "contract", p)

    if status == "complete":
        rv, rok = get_path(result, "validation.render")
        if not rok:
            add(rep, "errors", "complete_without_render_check", "result", "complete requires validation.render")
        elif str(rv).lower() != "pass":
            add(rep, "errors", "complete_render_not_passed", "result", f"validation.render={rv!r}")
        sv, sok = get_path(result, "validation.science")
        if not sok:
            add(rep, "errors", "complete_without_science_check", "result", "complete requires validation.science")
        elif str(sv).lower() != "pass":
            add(rep, "errors", "complete_science_not_passed", "result", f"validation.science={sv!r}")
        vv, vok = get_path(result, "validation.visual")
        if not vok:
            add(rep, "errors", "complete_without_visual_check", "result", "complete requires validation.visual")
        elif str(vv).lower() != "pass":
            add(rep, "errors", "complete_visual_not_passed", "result", f"validation.visual={vv!r}")
        render_paths = {".pdf": set(), ".png": set()}
        for text in strings_in(result):
            s = str(text).strip()
            if not s.startswith(prefix):
                continue
            suf = Path(s).suffix.lower()
            if suf in render_paths and Path(s).is_file() and Path(s).stat().st_size > 0:
                render_paths[suf].add(s)
        if not render_paths[".pdf"]:
            add(rep, "errors", "complete_without_pdf", "result", "complete requires a referenced, non-empty PDF")
        if not render_paths[".png"]:
            add(rep, "errors", "complete_without_png", "result", "complete requires at least one referenced PNG")
        check_science_report(rep, result, args, outdir)
        check_exact_text_report(rep, result, args, outdir, primary_deck(result, outdir, contract))
        rr, page_count = check_render_record(rep, result, args, outdir, contract)
        check_visual_review(rep, result, args, outdir, rr, page_count)
        if contract.get("require_change_record", True) and not present(result.get("change_record")):
            add(rep, "errors", "change_record_missing", "result", "complete requires a non-empty change_record")
        if present(result.get("open_issues")):
            add(rep, "errors", "open_issues_present", "result", "complete requires open_issues to be empty")

    rep["summary"] = {"status": status, "checked_paths": sorted(checked_paths),
                      "required_fields": len(contract.get("required_fields") or []),
                      "required_present_fields": len(contract.get("required_present_fields") or []),
                      "complete_requires_render": True, "complete_requires_science": True,
                      "complete_requires_visual": True, "complete_requires_science_binding": True,
                      "complete_requires_exact_text": True, "complete_requires_exact_binding": True,
                      "ok": not rep["errors"]}
    write(args.report, rep)
    return 1 if rep["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
