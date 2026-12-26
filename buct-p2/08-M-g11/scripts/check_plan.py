#!/usr/bin/env python3
"""Structural checks for the academic-slides skill; no scientific judgment."""
import argparse, json, re, sys
from collections import Counter
from pathlib import Path

SCHEMA_VERSION = "1.2"
PURPOSES = {"title", "outline", "agenda", "question", "gap", "method", "result", "discussion",
            "limitation", "conclusion", "closing", "acknowledgment", "references", "divider", "appendix"}
STRUCTURAL = {"title", "outline", "agenda", "closing", "acknowledgment", "references", "divider"}
EVIDENCE_TYPES = {"main_result", "method", "limitation", "prior_work", "schematic", "background", "data"}
ASSET_KINDS = {"figure_result", "table_result", "schematic", "formula", "photo", "other"}
OBJECT_TYPES = {"image", "native_table"}
STATUSES = {"planned", "drafted", "rendered", "verified", "blocked"}
PRIORITIES = {"core", "support", "optional"}
ACTIONS = {"keep", "edit", "move"}
LOC = ("pdf_page", "printed_page", "section", "label")
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME)\b|待补|待定|\[\[")
PAGE_REF = re.compile(r"(?:pp?\.?|pages?|第)\s*\d+(?:\s*(?:[-–—~/,，、至]|and)\s*\d+)*\s*页?", re.I)
NUM_RE = re.compile(r"\d+")


def add(rep, bucket, code, where, message):
    rep[bucket].append({"code": code, "where": where, "message": message})


def norm(text):
    return re.sub(r"[\W_]+", "", str(text or ""), flags=re.UNICODE).lower()


def sq(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def label_pages(text):
    out = []
    for m in PAGE_REF.finditer(str(text or "")):
        out.extend(int(x) for x in NUM_RE.findall(m.group(0)))
    return out


def plan_text(slide):
    parts = [str(slide.get("assertion_title", ""))]
    for field in ("on_slide_text",):
        value = slide.get(field)
        if isinstance(value, list):
            parts.extend(str(x) for x in value if isinstance(x, str))
    for lab in slide.get("source_labels") or []:
        if isinstance(lab, dict):
            parts.append(str(lab.get("text", "")))
    return " ".join(p for p in parts if p)


def text_signature(text):
    return Counter(re.sub(r"\s+", "", str(text or "")))


def ngrams(text, n=4):
    s = norm(text)
    return {s} if len(s) < n else {s[i:i + n] for i in range(len(s) - n + 1)}


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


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


def lkey(v):
    m = re.search(r"(\d+)(?:\.xml)?$", str(v or ""))
    return m.group(1) if m else str(v or "")


def anchor_valid(a):
    return isinstance(a, dict) and bool(a.get("source_id")) and any(a.get(k) not in (None, "", []) for k in LOC)


def anchor_match(a, e):
    if not isinstance(a, dict) or not isinstance(e, dict) or a.get("source_id") != e.get("source_id"):
        return False
    for k in LOC:
        v = a.get(k)
        if v in (None, "", []):
            continue
        if k == "pdf_page":
            try:
                if int(v) != int(e.get(k)):
                    return False
            except Exception:
                return False
        elif norm(v) != norm(e.get(k)):
            return False
    return True


def check_label_text(rep, where, text, anchor):
    if anchor.get("label") and norm(anchor["label"]) not in norm(text):
        add(rep, "errors", "label_anchor_mismatch", where, f"label text does not contain {anchor['label']!r}")
    nums = label_pages(text)
    if not nums:
        return
    if anchor.get("pdf_page") in (None, ""):
        add(rep, "errors", "label_page_without_anchor_page", where, "label cites page numbers but anchor has no pdf_page")
        return
    try:
        pg = int(anchor["pdf_page"])
    except Exception:
        add(rep, "errors", "invalid_anchor_page", where, str(anchor.get("pdf_page")))
        return
    for n in nums:
        if n != pg:
            add(rep, "errors", "page_anchor_mismatch", where, f"label pages {nums} differ from PDF page {pg}")
            break


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--constraints", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--baseline")
    args = ap.parse_args()
    rep = {"tool": "check_plan.py", "schema_version": SCHEMA_VERSION,
           "caveat": "Structural checks only; does not verify scientific accuracy, visual quality, or accessibility.",
           "errors": [], "warnings": [], "summary": {}}
    docs = {}
    for name, path in (("plan", args.plan), ("evidence", args.evidence), ("constraints", args.constraints)):
        try:
            docs[name] = load(path)
        except Exception as exc:
            add(rep, "errors", "read_failed", path, str(exc))
    baseline = None
    if args.baseline:
        try:
            baseline = load(args.baseline)
        except Exception as exc:
            add(rep, "errors", "baseline_read_failed", args.baseline, str(exc))
    if rep["errors"]:
        rep["summary"] = {"ok": False}
        write(args.report, rep)
        return 2

    plan, evidence, cons = docs["plan"], docs["evidence"], docs["constraints"]
    cid = plan.get("case_id")
    if not cid:
        add(rep, "errors", "missing_case_id", "plan", "plan.case_id is required")
    for name, doc in (("evidence", evidence), ("constraints", cons)):
        if doc.get("case_id") and cid and doc.get("case_id") != cid:
            add(rep, "errors", "case_id_mismatch", name, "case_id differs from plan")

    sources = {}
    for i, src in enumerate(evidence.get("sources", [])):
        w = f"sources[{i}]"
        if not isinstance(src, dict):
            add(rep, "errors", "source_type", w, "source must be an object")
            continue
        sid = src.get("source_id")
        if not sid:
            add(rep, "errors", "missing_source_id", w, "source_id is required")
            continue
        if sid in sources:
            add(rep, "errors", "duplicate_source_id", w, sid)
        sources[sid] = src
        rs = src.get("read_status")
        if rs not in ("read", "partial"):
            add(rep, "errors", "source_not_read", w, f"source {sid} is not readable")
        elif rs == "partial":
            add(rep, "warnings", "source_partial", w, f"source {sid} was only partially read")

    ev_by_id = {}
    for i, item in enumerate(evidence.get("evidence", [])):
        w = f"evidence[{i}]"
        if not isinstance(item, dict):
            add(rep, "errors", "evidence_entry_type", w, "evidence must be an object")
            continue
        eid = item.get("evidence_id")
        if not eid:
            add(rep, "errors", "missing_evidence_id", w, "evidence_id is required")
            continue
        if eid in ev_by_id:
            add(rep, "errors", "duplicate_evidence_id", w, str(eid))
        ev_by_id[eid] = item
        if item.get("source_id") not in sources:
            add(rep, "errors", "unknown_source", w, str(item.get("source_id")))
        if not any(item.get(k) not in (None, "", []) for k in ("pdf_page", "printed_page", "section", "label", "locator")):
            add(rep, "errors", "missing_locator", w, "no page, section, label, or locator")
        if not item.get("supports_claim"):
            add(rep, "errors", "missing_supports_claim", w, "supports_claim is required")
        if not item.get("excerpt"):
            add(rep, "errors", "missing_excerpt", w, "excerpt or caption anchor is required")
        if item.get("evidence_type") not in EVIDENCE_TYPES:
            add(rep, "errors", "unknown_evidence_type", w, str(item.get("evidence_type")))
        if item.get("confidence") == "low":
            add(rep, "warnings", "low_confidence", w, f"evidence {eid} has low confidence")

    req = []
    for i, r in enumerate(cons.get("required_start_slides") or []):
        if isinstance(r, str):
            r = {"start_slide_id": r, "allowed_actions": ["keep"]}
        if not isinstance(r, dict) or not r.get("start_slide_id"):
            add(rep, "errors", "invalid_required_start", f"required_start_slides[{i}]", "start_slide_id is required")
            continue
        actions = r.get("allowed_actions") or ["keep"]
        if not isinstance(actions, list) or not actions or any(a not in ACTIONS for a in actions):
            add(rep, "errors", "invalid_required_actions", f"required_start_slides[{i}]", str(actions))
            continue
        req.append({"id": str(r["start_slide_id"]), "allowed": set(actions)})
    if req and baseline is None:
        add(rep, "errors", "missing_baseline_for_start_slides", "baseline", "required_start_slides needs --baseline")

    slides = plan.get("slides")
    if not isinstance(slides, list) or not slides:
        add(rep, "errors", "missing_slides", "plan", "slides must be a non-empty list")
        slides = []

    required_text = ("slide_id", "purpose", "assertion_title", "claim", "layout_id",
                     "speaker_notes", "transition", "time_rationale", "priority", "status")
    required_list = ("evidence_ids", "source_anchors", "source_labels", "on_slide_text", "visual_assets", "qa_backup")
    slide_ids, asset_ids, origin_rows = set(), set(), []
    sum_t, slide_total, weights = 0.0, 0, []
    for i, s in enumerate(slides):
        w = f"slides[{i}]"
        if not isinstance(s, dict):
            add(rep, "errors", "slide_type", w, "slide must be an object")
            continue
        sid = s.get("slide_id")
        if sid:
            w = f"slide {sid}"
            if sid in slide_ids:
                add(rep, "errors", "duplicate_slide_id", w, str(sid))
            slide_ids.add(sid)
        for k in required_text:
            if not str(s.get(k, "")).strip():
                add(rep, "errors", "missing_field", w, k)
        for k in required_list:
            if not isinstance(s.get(k), list):
                add(rep, "errors", "field_type", w, f"{k} must be a list")
        for k in ("target_seconds", "weight"):
            if k not in s:
                add(rep, "errors", "missing_field", w, k)

        origin = s.get("start_origin")
        kept = isinstance(origin, dict) and origin.get("action", "keep") == "keep"
        purpose = str(s.get("purpose", "")).lower()
        if purpose not in PURPOSES:
            add(rep, "errors", "unknown_purpose", w, f"purpose must be one of {sorted(PURPOSES)}")
        structural = purpose in STRUCTURAL or kept
        ids = s.get("evidence_ids") if isinstance(s.get("evidence_ids"), list) else []
        idset = {str(x) for x in ids}
        if not structural and not ids:
            add(rep, "errors", "claim_without_evidence", w, "non-structural slide has no evidence_ids")
        for eid in ids:
            if eid not in ev_by_id:
                add(rep, "errors", "unknown_evidence_id", w, str(eid))
        slide_ev = [ev_by_id[e] for e in idset if e in ev_by_id]
        anchors = s.get("source_anchors") if isinstance(s.get("source_anchors"), list) else []
        labels = s.get("source_labels") if isinstance(s.get("source_labels"), list) else []
        if not structural and not anchors:
            add(rep, "errors", "missing_source_anchor", w, "non-structural slide has no source_anchors")
        if not structural and not labels:
            add(rep, "errors", "missing_source_label", w, "non-structural slide has no source_labels")
        for j, a in enumerate(anchors):
            aw = f"{w}.source_anchors[{j}]"
            if not anchor_valid(a):
                add(rep, "errors", "invalid_source_anchor", aw, "needs source_id and a locator")
                continue
            if slide_ev and not any(anchor_match(a, ev) for ev in slide_ev):
                add(rep, "errors", "anchor_not_in_evidence", aw, "anchor locator does not match any evidence on this slide")
        used_anchor = set()
        for j, lab in enumerate(labels):
            lw = f"{w}.source_labels[{j}]"
            if not isinstance(lab, dict):
                add(rep, "errors", "source_label_type", lw, "source label must be an object with text and anchor")
                continue
            text = str(lab.get("text", "")).strip()
            idx = lab.get("anchor")
            if not text:
                add(rep, "errors", "missing_source_label_text", lw, "text is required")
            if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0 or idx >= len(anchors):
                add(rep, "errors", "bad_label_anchor", lw, "anchor must index source_anchors")
                continue
            if placeholder_hit(text):
                add(rep, "errors", "unresolved_placeholder", lw, "source label contains a placeholder")
            used_anchor.add(idx)
            if anchor_valid(anchors[idx]):
                check_label_text(rep, lw, text, anchors[idx])
        for j, a in enumerate(anchors):
            if anchor_valid(a) and j not in used_anchor:
                add(rep, "errors", "anchor_without_label", f"{w}.source_anchors[{j}]", "no source label cites this anchor")
        if not structural and not (s.get("on_slide_text") or []):
            add(rep, "warnings", "empty_slide_text", w, "non-structural slide has no on_slide_text")

        for field in ("assertion_title", "claim", "speaker_notes", "transition"):
            if PLACEHOLDER.search(str(s.get(field, ""))):
                add(rep, "errors", "unresolved_placeholder", w, f"{field} contains a placeholder")
        for field in ("on_slide_text", "qa_backup"):
            for text in s.get(field, []) if isinstance(s.get(field), list) else []:
                if PLACEHOLDER.search(str(text)):
                    add(rep, "errors", "unresolved_placeholder", w, f"{field} contains a placeholder")

        on_text = " ".join(str(x) for x in s.get("on_slide_text", []) if isinstance(x, str))
        notes = str(s.get("speaker_notes", ""))
        nn, no = norm(notes), norm(on_text)
        if nn and len(nn) < 30:
            add(rep, "warnings", "short_notes", w, "speaker notes are very short")
        if nn and (nn == no or (len(nn) > 40 and jaccard(ngrams(notes), ngrams(on_text)) > 0.72)):
            add(rep, "warnings", "notes_repeat_slide", w, "speaker notes largely repeat on_slide_text")

        if s.get("status") not in STATUSES:
            add(rep, "errors", "unknown_status", w, str(s.get("status")))
        elif s.get("status") == "blocked":
            add(rep, "errors", "blocked_slide", w, "slide is blocked")
        if s.get("priority") not in PRIORITIES:
            add(rep, "errors", "unknown_priority", w, str(s.get("priority")))

        for j, asset in enumerate(s.get("visual_assets", []) if isinstance(s.get("visual_assets"), list) else []):
            aw = f"{w}.visual_assets[{j}]"
            if not isinstance(asset, dict):
                add(rep, "errors", "asset_type", aw, "asset must be an object")
                continue
            aid = asset.get("asset_id")
            if not aid:
                add(rep, "errors", "missing_asset_id", aw, "asset_id is required")
            elif aid in asset_ids:
                add(rep, "errors", "duplicate_asset_id", aw, str(aid))
            else:
                asset_ids.add(aid)
            kind = asset.get("kind")
            if kind not in ASSET_KINDS:
                add(rep, "errors", "unknown_asset_kind", aw, str(kind))
            otype = asset.get("object_type")
            if otype not in OBJECT_TYPES:
                add(rep, "errors", "unknown_object_type", aw, "object_type must be image or native_table")
            eid = asset.get("evidence_id")
            ev = ev_by_id.get(eid)
            if not eid:
                add(rep, "errors", "missing_asset_evidence", aw, "evidence_id is required")
            elif ev is None:
                add(rep, "errors", "unknown_evidence_id", aw, str(eid))
            elif eid not in idset:
                add(rep, "errors", "asset_evidence_not_in_slide", aw, str(eid))
            else:
                if ev.get("evidence_type") == "schematic" and kind != "schematic":
                    add(rep, "errors", "schematic_presented_as_result", aw, "schematic evidence must use kind=schematic")
                if ev.get("evidence_type") == "prior_work" and kind in ("figure_result", "table_result"):
                    if asset.get("attribution") != "prior_work" or not str(asset.get("credit", "")).strip():
                        add(rep, "errors", "prior_work_result_label", aw, "prior-work results require explicit attribution and credit")
                sa = asset.get("source_anchor")
                if not anchor_valid(sa):
                    add(rep, "errors", "missing_asset_anchor", aw, "source_anchor must be a structured locator")
                elif not anchor_match(sa, ev):
                    add(rep, "errors", "asset_anchor_mismatch", aw, "source_anchor does not match asset evidence")
                elif not any(anchor_match(sa, a) for a in anchors if isinstance(a, dict)):
                    add(rep, "errors", "asset_anchor_not_on_slide", aw, "asset source anchor is not covered by slide source_anchors")
            if otype == "native_table":
                if not str(asset.get("shape_name", "")).strip():
                    add(rep, "errors", "missing_shape_name", aw, "native_table needs the actual shape_name")
                if asset.get("asset_sha256"):
                    add(rep, "errors", "native_asset_hash_unexpected", aw, "native_table must not use a media hash")
            elif otype == "image":
                h = asset.get("asset_sha256")
                if s.get("status") in ("rendered", "verified"):
                    if not h:
                        add(rep, "errors", "asset_hash_missing", aw, "rendered/verified image needs asset_sha256")
                    elif not re.fullmatch(r"[0-9a-f]{64}", str(h).lower()):
                        add(rep, "errors", "asset_hash_format", aw, "asset_sha256 must be 64 hex characters")

        for key in ("counts_toward_time", "counts_toward_slide_total"):
            if key in s and not isinstance(s.get(key), bool):
                add(rep, "errors", "field_type", w, f"{key} must be boolean")
        ct = s.get("counts_toward_time", True)
        cs = s.get("counts_toward_slide_total", True)
        ts, wt = s.get("target_seconds"), s.get("weight")
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        if not num(ts):
            add(rep, "errors", "invalid_target_seconds", w, "target_seconds must be numeric")
        if not num(wt):
            add(rep, "errors", "invalid_weight", w, "weight must be numeric")
        if ct and num(ts) and num(wt):
            if ts <= 0:
                add(rep, "errors", "nonpositive_seconds", w, "timed slide must have target_seconds > 0")
            if wt <= 0:
                add(rep, "errors", "nonpositive_weight", w, "timed slide must have weight > 0")
            sum_t += float(ts)
            weights.append(float(wt))
        elif not ct and num(ts) and ts > 0:
            add(rep, "warnings", "unused_seconds", w, "non-timed slide has target_seconds > 0")
        if not ct and num(wt) and wt > 0:
            add(rep, "warnings", "unused_weight", w, "non-timed slide has weight > 0")
        if cs:
            slide_total += 1

        if origin is not None:
            if not isinstance(origin, dict) or not origin.get("start_slide_id"):
                add(rep, "errors", "invalid_start_origin", w, "start_origin needs start_slide_id")
            else:
                oid = str(origin["start_slide_id"])
                act = origin.get("action", "keep")
                if act not in ACTIONS:
                    add(rep, "errors", "invalid_start_action", w, act)
                origin_rows.append((oid, act, s, i + 1))

    lim, mode = cons.get("slide_count"), cons.get("slide_count_mode", "exact")
    if isinstance(lim, int) and not isinstance(lim, bool):
        if mode not in ("exact", "max"):
            add(rep, "warnings", "unknown_slide_mode", "constraints", str(mode))
        elif mode == "exact" and slide_total != lim:
            add(rep, "errors", "slide_count", "constraints", f"expected {lim} counted slides, got {slide_total}")
        elif mode == "max" and slide_total > lim:
            add(rep, "errors", "slide_count", "constraints", f"max {lim} counted slides, got {slide_total}")

    T, dmode = cons.get("duration_seconds"), cons.get("duration_mode", "exact")
    if isinstance(T, (int, float)) and not isinstance(T, bool):
        if dmode not in ("exact", "max"):
            add(rep, "warnings", "unknown_duration_mode", "constraints", str(dmode))
        elif dmode == "exact" and abs(sum_t - T) > 0.01:
            add(rep, "errors", "duration_sum", "constraints", f"timed slides sum to {sum_t}, expected {T}")
        elif dmode == "max" and sum_t > T + 0.01:
            add(rep, "errors", "duration_sum", "constraints", f"timed slides sum to {sum_t}, exceeds {T}")
        if not weights:
            add(rep, "warnings", "no_timed_slides", "constraints", "no slide counts toward total duration")
        elif sum(weights) <= 0:
            add(rep, "errors", "weight_sum", "constraints", "sum of weights must be positive")

    total = plan.get("total_seconds")
    if isinstance(total, (int, float)) and not isinstance(total, bool) and abs(float(total) - sum_t) > 0.01:
        add(rep, "errors", "plan_total_seconds", "plan", f"total_seconds={total}, timed sum={sum_t}")

    base_start = {}
    if baseline:
        for row in baseline.get("start_slides", []):
            if isinstance(row, dict) and row.get("start_slide_id") is not None:
                base_start[str(row["start_slide_id"])] = row
    by_origin = {}
    for oid, act, s, pos in origin_rows:
        w = f"slide {s.get('slide_id')}"
        if oid in by_origin:
            add(rep, "errors", "duplicate_start_origin", w, f"start slide {oid} mapped twice")
        by_origin[oid] = act
        if baseline and oid not in base_start:
            add(rep, "errors", "unknown_start_slide", w, oid)
        if act == "keep" and baseline and oid in base_start:
            row = base_start[oid]
            if lkey(s.get("layout_id")) != lkey(row.get("layout")):
                add(rep, "errors", "kept_start_layout_changed", w, f"expected layout {row.get('layout')}, got {s.get('layout_id')}")
            expected = " ".join(str(b) for b in row.get("text_blocks", []) if str(b).strip())
            if text_signature(plan_text(s)) != text_signature(expected):
                add(rep, "errors", "kept_start_text_changed", w, "plan text differs from baseline start-slide text blocks")
            bp = row.get("position")
            if bp in (None, ""):
                add(rep, "errors", "baseline_position_missing", w, "baseline lacks start-slide position")
            else:
                try:
                    if int(bp) != pos:
                        add(rep, "errors", "kept_start_position_changed", w, f"planned position {pos}, baseline position {bp}")
                except Exception:
                    add(rep, "errors", "baseline_position_invalid", w, str(bp))
    for r in req:
        if r["id"] not in by_origin:
            add(rep, "errors", "required_start_missing", "constraints", f"start slide {r['id']} not mapped")
        elif by_origin[r["id"]] not in r["allowed"]:
            add(rep, "errors", "required_start_action", "constraints", f"action {by_origin[r['id']]} not allowed for {r['id']}")
    if any(act == "keep" for act in by_origin.values()) and baseline is None:
        add(rep, "errors", "missing_baseline_for_keep", "baseline", "keep pages require --baseline")

    if slides and not all(s.get("status") == "verified" for s in slides if isinstance(s, dict)):
        add(rep, "warnings", "not_all_verified", "plan", "some slides are not marked verified")
    rep["summary"] = {"slides": len(slides), "counted_slides": slide_total, "timed_seconds": round(sum_t, 3),
                      "evidence_count": len(ev_by_id), "source_count": len(sources),
                      "required_start_slides": len(req), "ok": not rep["errors"]}
    write(args.report, rep)
    return 1 if rep["errors"] else 0


def placeholder_hit(text):
    return bool(PLACEHOLDER.search(str(text)))


if __name__ == "__main__":
    sys.exit(main())
