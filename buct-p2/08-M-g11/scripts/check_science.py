#!/usr/bin/env python3
"""Check per-slide science records and locator consistency; does not certify truth."""
import argparse, hashlib, json, re, sys, unicodedata
from pathlib import Path

SCHEMA_VERSION = "1.2"
STRUCTURAL = {"title", "outline", "agenda", "closing", "acknowledgment", "references", "divider"}
ATTR_TYPES = {"own_result", "prior_work", "schematic", "background", "not_applicable"}
RESULTS = {"match", "rounded", "converted", "not_applicable"}
REF = re.compile(r"(?:fig(?:ure)?\.?|table|tab\.?|eq(?:uation)?\.?|图|表|式)\s*\d+(?:[.\-–]\d+)*", re.I)
NUM = re.compile(r"[-−]?\d+(?:\.\d+)?%?")
PAGE_REF = re.compile(r"(?:pp?\.?|pages?|第)\s*\d+(?:\s*(?:[-–—~/,，、至]|and)\s*\d+)*\s*页?", re.I)
QTY = re.compile(r"([+-]?)(\d+(?:\.\d+)?)(.*)")


def add(rep, code, where, message):
    rep["errors"].append({"code": code, "where": where, "message": message})


def norm(text):
    return re.sub(r"[\W_]+", "", str(text or ""), flags=re.UNICODE).lower()


def squash(text):
    s = unicodedata.normalize("NFKC", str(text or ""))
    for a, b in (("−", "-"), ("–", "-"), ("—", "-"), ("‐", "-"), ("‑", "-"),
                 ("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        s = s.replace(a, b)
    return re.sub(r"\s+", "", s)


def compact(text):
    return squash(text).lower()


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


def page_text(slide):
    parts = [str(slide.get("assertion_title", ""))]
    for item in slide.get("on_slide_text") or []:
        if isinstance(item, str):
            parts.append(item)
    return " ".join(parts)


def numeric_tokens(text):
    return set(NUM.findall(squash(REF.sub(" ", str(text or "")))))


def parse_quantity(text):
    s = squash(text)
    m = QTY.fullmatch(s)
    if not m:
        return None
    return (m.group(1), m.group(2), m.group(3))


def same_quantity(a, b):
    pa, pb = parse_quantity(a), parse_quantity(b)
    if pa is not None and pb is not None:
        return pa == pb
    if pa is None and pb is None:
        return squash(a) == squash(b)
    return False


def same_text(a, b):
    return compact(a) == compact(b)


def has_token(text, token):
    page, tok = compact(text), compact(token)
    if not tok:
        return False
    pat = (r"(?<![0-9a-z%])(?<![0-9]\.)" + re.escape(tok)
           + r"(?![0-9a-z%])(?!\.[0-9])")
    return re.search(pat, page) is not None


def label_pages(text):
    out = []
    for m in PAGE_REF.finditer(str(text or "")):
        out.extend(int(x) for x in NUM.findall(m.group(0)))
    return out


def label_key(text):
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = re.sub(r"fig(?:ure)?\.?", "fig", t)
    t = re.sub(r"tab(?:le)?\.?", "tab", t)
    t = re.sub(r"eq(?:uation)?\.?", "eq", t)
    return re.sub(r"[\W_]+", "", t, flags=re.UNICODE)


def check_location(item, ev):
    msgs = []
    loc = str(item.get("location", ""))
    pages = label_pages(loc)
    page_ok = False
    if pages:
        raw = ev.get("pdf_page")
        try:
            ep = int(raw)
        except Exception:
            msgs.append("location cites page numbers but evidence has no numeric pdf_page")
        else:
            if all(n == ep for n in pages):
                page_ok = True
            else:
                msgs.append(f"location pages {pages} differ from evidence pdf_page {ep}")
    refs = [m.group(0) for m in REF.finditer(loc)]
    ev_label = str(ev.get("label") or "")
    ref_ok = False
    if refs:
        if not ev_label:
            msgs.append("location cites a figure/table/equation but evidence has no label")
        else:
            ek = label_key(ev_label)
            if all(label_key(r) == ek for r in refs):
                ref_ok = True
            else:
                msgs.append(f"location labels {refs} differ from evidence label {ev_label!r}")
    section = str(ev.get("section") or "")
    locator = str(ev.get("locator") or "")
    sec_ok = bool(section and norm(section) and norm(section) in norm(loc))
    loc_ok = bool(locator and norm(locator) and norm(locator) in norm(loc))
    if not (page_ok or ref_ok or sec_ok or loc_ok):
        msgs.append("location does not match evidence page, label, section, or locator")
    return msgs


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--evidence")
    args = ap.parse_args()
    rep = {"tool": "check_science.py", "schema_version": SCHEMA_VERSION,
           "caveat": "Checks record and locator consistency only; human scientific review remains required.",
           "errors": [], "warnings": [], "pages": [], "summary": {}}
    try:
        plan = load(args.plan)
    except Exception as exc:
        add(rep, "read_failed", args.plan, str(exc))
        rep["summary"] = {"ok": False}
        write(args.report, rep)
        return 2
    evidence_rows = []
    evidence_by_id = {}
    if args.evidence:
        try:
            ev_doc = load(args.evidence)
            rep["evidence_sha256"] = hashlib.sha256(Path(args.evidence).read_bytes()).hexdigest()
            evidence_rows = ev_doc.get("evidence") or []
            for item in evidence_rows:
                if isinstance(item, dict) and item.get("evidence_id"):
                    evidence_by_id[str(item["evidence_id"])] = item
        except Exception as exc:
            add(rep, "evidence_read_failed", args.evidence, str(exc))
            rep["summary"] = {"ok": False}
            write(args.report, rep)
            return 2
    slides = plan.get("slides")
    if not isinstance(slides, list) or not slides:
        add(rep, "missing_slides", "plan", "slides must be a non-empty list")
        rep["summary"] = {"ok": False}
        write(args.report, rep)
        return 1
    rep["example_only"] = bool(plan.get("example_only"))
    rep["case_id"] = plan.get("case_id", "")
    rep["plan_sha256"] = hashlib.sha256(Path(args.plan).read_bytes()).hexdigest()
    checked = 0
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict):
            continue
        sid = str(slide.get("slide_id", f"index-{i}"))
        where = "slide " + sid
        origin = slide.get("start_origin")
        kept = isinstance(origin, dict) and origin.get("action", "keep") == "keep"
        structural = str(slide.get("purpose", "")).lower() in STRUCTURAL or kept
        if structural:
            rep["pages"].append({"slide_id": sid, "checked": False, "reason": "structural_or_kept"})
            continue
        sc = slide.get("science_check")
        if not isinstance(sc, dict):
            add(rep, "science_check_missing", where, "non-structural, non-kept slide needs science_check")
            rep["pages"].append({"slide_id": sid, "checked": False})
            continue
        checked += 1
        evidence = {str(x) for x in (slide.get("evidence_ids") or [])}
        text = page_text(slide)
        attr = sc.get("attribution")
        if not isinstance(attr, dict):
            add(rep, "attribution_missing", where, "attribution object is required")
        else:
            types = attr.get("types")
            if not isinstance(types, list) or not types:
                add(rep, "attribution_types_missing", where, "attribution.types must be a non-empty list")
            else:
                if args.evidence:
                    kinds = {evidence_by_id.get(e, {}).get("evidence_type") for e in evidence}
                    for kind, tag in (("prior_work", "prior_work"), ("schematic", "schematic"), ("main_result", "own_result")):
                        if kind in kinds and tag not in types:
                            add(rep, "attribution_mismatch", where, "required attribution: " + tag)
                    if "own_result" in types and kinds and kinds <= {"prior_work", "schematic", "background"}:
                        add(rep, "unsupported_own_result", where, "no original result evidence")
                for t in types:
                    if t not in ATTR_TYPES:
                        add(rep, "attribution_type_invalid", where, str(t))
            if not str(attr.get("note", "")).strip():
                add(rep, "attribution_note_missing", where, "attribution.note is required")
        covered_tokens = set()
        for field in ("numbers_units", "method_names"):
            items = sc.get(field)
            if not isinstance(items, list):
                add(rep, "science_list_missing", where, field + " must be a list")
                continue
            for j, item in enumerate(items):
                iw = f"{where}.{field}[{j}]"
                if not isinstance(item, dict):
                    add(rep, "science_item_type", iw, "item must be an object")
                    continue
                for key in ("on_slide", "source", "location", "result"):
                    if not str(item.get(key, "")).strip():
                        add(rep, "science_item_field_missing", iw, key + " is required")
                result = str(item.get("result", ""))
                if result not in RESULTS:
                    add(rep, "science_result_invalid", iw, result)
                on_slide, source = str(item.get("on_slide", "")), str(item.get("source", ""))
                if result == "match":
                    same = same_quantity(on_slide, source) if field == "numbers_units" else same_text(on_slide, source)
                    if not same:
                        add(rep, "science_value_mismatch", iw,
                            "displayed value differs from source under result=match")
                if result in ("rounded", "converted", "not_applicable") and not str(item.get("note", "")).strip():
                    add(rep, "science_note_missing", iw, "note is required for " + result)
                if result != "not_applicable":
                    if compact(on_slide) and not has_token(text, on_slide):
                        add(rep, "science_value_not_on_slide", iw, "on_slide text is not present on the page")
                    eid = str(item.get("evidence_id", ""))
                    if not eid or eid not in evidence:
                        add(rep, "science_evidence_missing", iw, "evidence_id must be on this slide")
                    elif args.evidence:
                        ev = evidence_by_id.get(eid)
                        if ev is None:
                            add(rep, "science_evidence_not_in_map", iw, "evidence_id not found in evidence map")
                        else:
                            for msg in check_location(item, ev):
                                add(rep, "science_location_mismatch", iw, msg)
                    covered_tokens.update(numeric_tokens(on_slide))
        for token in numeric_tokens(text):
            if token not in covered_tokens:
                add(rep, "unrecorded_number", where, "number not covered by science_check: " + token)
        rep["pages"].append({"slide_id": sid, "checked": True})
    rep["summary"] = {"slides": len(slides), "checked": checked, "errors": len(rep["errors"]),
                      "ok": not rep["errors"]}
    write(args.report, rep)
    return 1 if rep["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
