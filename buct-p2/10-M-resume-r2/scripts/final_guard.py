#!/usr/bin/env python3
"""Read-only completion guard for academic-slide-template-adapter.

Checks starting-deck provenance, per-slide render review coverage and
consistency between result.json status and mechanical checks. It never edits
PowerPoint files or opens embedded objects.
"""

import argparse
import hashlib
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_deck  # noqa: E402

REQUIRED_WHEN_COMPLETE = [
    "fixed_constraints",
    "template_inheritance",
    "layout_master_forward",
    "placeholder_geometry",
    "native_placeholders",
    "shape_bounds",
    "auto_shrink_disabled",
    "speaker_notes",
    "evidence_map",
    "plan_constraints",
    "hash_binding",
    "result_contract",
    "pdf_page_count",
    "pdf_page_size",
    "render_pages",
    "render_review",
]
REVIEW_SCHEMA = "academic-slide-template-adapter/render-review-v1"
REVIEW_ITEMS = (
    "overflow_clipping",
    "missing_glyphs_font_substitution",
    "images_legibility",
    "legends_axes_units",
)
OPTIONAL_REVIEW_ITEMS = {"images_legibility", "legends_axes_units"}
REVIEW_STATUSES = {"pass", "fail", "not_run", "not_applicable"}


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def deck_facts(path):
    with zipfile.ZipFile(path) as z:
        info = audit_deck.package_info(z)
        sids = info.get("slide_ids", [])
        out = []
        for i, part in enumerate(info.get("slides", [])):
            root = audit_deck.read_xml(z, part)
            ids = set()
            if root is not None:
                for node in root.findall(".//p:cNvPr", audit_deck.NS):
                    val = node.get("id")
                    if val is not None:
                        ids.add(str(val))
            notes, _ = audit_deck.notes_body(z, part)
            sid = str(sids[i].get("slide_id")) if i < len(sids) else None
            out.append({"slide_id": sid, "object_ids": sorted(ids), "notes": notes.strip()})
        return out


def provenance_issues(start_facts, final_facts, block, start_sha, actual_sha):
    issues = []
    if not isinstance(block, dict):
        return ["run-record.starting_deck must be an object"]
    if block.get("sha256") != start_sha or start_sha != actual_sha:
        issues.append("starting deck SHA-256 does not match the run record")
    items = block.get("slides")
    if not isinstance(items, list):
        return issues + ["run-record.starting_deck.slides must be a list"]
    if len(items) != len(final_facts):
        issues.append("starting_deck.slides length differs from final deck")
    by_start = {
        str(f["slide_id"]): f for f in start_facts if f.get("slide_id") is not None
    }
    if not by_start:
        issues.append("starting deck has no slide IDs")
    kept = 0
    for i, final in enumerate(final_facts, 1):
        if i > len(items):
            break
        item = items[i - 1]
        if not isinstance(item, dict):
            issues.append("starting_deck.slides[%d] is not an object" % (i - 1))
            continue
        try:
            if int(item.get("slide_index")) != i:
                issues.append("slide %d: slide_index is not consecutive" % i)
        except (TypeError, ValueError):
            issues.append("slide %d: invalid slide_index" % i)
        disp = item.get("disposition")
        raw_sid = item.get("starting_slide_id")
        sid = str(raw_sid) if raw_sid is not None else ""
        fid = str(final.get("slide_id"))
        if disp in ("retained", "edited"):
            if sid not in by_start:
                issues.append("slide %d: starting_slide_id is not in starting deck" % i)
                continue
            if fid != sid:
                issues.append("slide %d: final slide_id differs from starting_slide_id" % i)
                continue
            kept += 1
            if disp == "retained":
                before = by_start[sid]
                if set(final["object_ids"]) != set(before["object_ids"]):
                    issues.append("slide %d: retained page changed object IDs" % i)
                if final["notes"] != before["notes"]:
                    issues.append("slide %d: retained page changed notes body" % i)
        elif disp == "added":
            if sid:
                issues.append("slide %d: added page must not set starting_slide_id" % i)
            if fid in by_start:
                issues.append("slide %d: added page reuses a starting slide_id" % i)
        else:
            issues.append("slide %d: disposition must be retained, edited or added" % i)
    if kept == 0:
        issues.append("no retained or edited starting page; full rebuild is not an adaptation")
    return issues


def review_issues(review, slide_count, deck_sha, render_hashes):
    issues = []
    if not isinstance(review, dict):
        return ["render review must be an object"]
    if review.get("schema") != REVIEW_SCHEMA:
        issues.append("render review schema mismatch")
    if deck_sha is not None and review.get("deck_sha256") != deck_sha:
        issues.append("render review deck_sha256 does not match final deck")
    if not str(review.get("method", "")).strip():
        issues.append("render review method is missing")
    if not str(review.get("reviewer", "")).strip():
        issues.append("render review reviewer is missing")
    if not isinstance(review.get("limitations"), list):
        issues.append("render review limitations must be a list")
    items = review.get("slides")
    if not isinstance(items, list):
        return issues + ["render review slides must be a list"]
    by_slide = {}
    for pos, item in enumerate(items, 1):
        if not isinstance(item, dict):
            issues.append("render review entry %d is not an object" % pos)
            continue
        try:
            idx = int(item.get("slide_index"))
        except (TypeError, ValueError):
            issues.append("render review entry %d has invalid slide_index" % pos)
            continue
        if idx in by_slide:
            issues.append("render review duplicate slide_index %s" % idx)
        by_slide[idx] = item
    missing = sorted(set(range(1, slide_count + 1)) - set(by_slide))
    extra = sorted(set(by_slide) - set(range(1, slide_count + 1)))
    if missing:
        issues.append("render review misses slides: %s" % missing)
    if extra:
        issues.append("render review has extra slides: %s" % extra)
    for i in range(1, slide_count + 1):
        item = by_slide.get(i)
        if item is None:
            continue
        expected_file = "slide-%03d.png" % i
        if item.get("render_file") != expected_file:
            issues.append("slide %d: render_file must be %s" % (i, expected_file))
        rh = render_hashes.get(i) if isinstance(render_hashes, dict) else None
        if not rh:
            issues.append("slide %d: rendered PNG hash is unavailable" % i)
        elif item.get("render_sha256") != rh:
            issues.append("slide %d: render_sha256 does not match PNG" % i)
        checks = item.get("checks")
        if not isinstance(checks, dict):
            issues.append("slide %d: checks must be an object" % i)
            continue
        for name in REVIEW_ITEMS:
            entry = checks.get(name)
            if not isinstance(entry, dict):
                issues.append("slide %d: missing review item %s" % (i, name))
                continue
            status = entry.get("status")
            if status not in REVIEW_STATUSES:
                issues.append("slide %d: %s has invalid status" % (i, name))
                continue
            if not str(entry.get("note", "")).strip():
                issues.append("slide %d: %s needs an observation note" % (i, name))
            if status in ("fail", "not_run"):
                issues.append("slide %d: %s is %s" % (i, name, status))
            if status == "not_applicable" and name not in OPTIONAL_REVIEW_ITEMS:
                issues.append("slide %d: %s cannot be not_applicable" % (i, name))
    return issues


def check_completion(report, result, has_starting_deck):
    issues = []
    status = result.get("status") if isinstance(result, dict) else None
    if status not in ("complete", "partial", "failed"):
        return ["result.json status must be complete, partial or failed"]
    if status != "complete":
        return issues
    checks = {
        c.get("id"): c
        for c in report.get("checks", [])
        if isinstance(c, dict) and c.get("id")
    }
    required = list(REQUIRED_WHEN_COMPLETE)
    if has_starting_deck:
        required.append("starting_deck_provenance")
    for cid in required:
        item = checks.get(cid)
        if item is None:
            issues.append("missing required check: %s" % cid)
        elif item.get("status") in ("fail", "not_run"):
            issues.append("required check %s is %s" % (cid, item.get("status")))
    for cid, item in checks.items():
        if item.get("status") == "fail" and cid not in required:
            issues.append("check %s failed" % cid)
    return issues


def replace_check(report, cid, status, message, **extra):
    checks = [c for c in report.get("checks", []) if c.get("id") != cid]
    item = {"id": cid, "status": status, "message": message}
    item.update(extra)
    checks.append(item)
    report["checks"] = checks


def finalize(report, path):
    counts = {"pass": 0, "fail": 0, "warn": 0, "not_run": 0}
    for c in report.get("checks", []):
        if c.get("status") in counts:
            counts[c["status"]] += 1
    code = 1 if counts["fail"] else 0
    state = "fail" if counts["fail"] else ("pass_with_gaps" if counts["not_run"] else "pass")
    report["summary"] = {
        "status": state,
        "exit_code": code,
        "counts": counts,
        "scope": "mechanical checks only; visual and scientific review remain separate",
    }
    report["guard_generated_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(path, report)
    return code


def run_guard(args):
    report_path = Path(args.report)
    if not report_path.exists():
        print("validation report does not exist: %s" % report_path, file=sys.stderr)
        return 2
    deck_path = Path(args.deck)
    if not deck_path.exists():
        print("final deck does not exist: %s" % deck_path, file=sys.stderr)
        return 2
    try:
        report = load_json(report_path)
        run_record = load_json(args.run_record)
        result = load_json(args.result)
    except Exception as exc:
        print("guard input cannot be parsed: %s" % exc, file=sys.stderr)
        return 2

    has_starting = bool(args.starting_deck)
    if args.starting_deck:
        sp = Path(args.starting_deck)
        if not sp.exists():
            replace_check(report, "starting_deck_provenance", "fail",
                          "starting deck is missing", path=str(sp))
        else:
            try:
                start_facts = deck_facts(sp)
                final_facts = deck_facts(deck_path)
                actual = sha256_file(sp)
                block = run_record.get("starting_deck") if isinstance(run_record, dict) else None
                issues = provenance_issues(
                    start_facts, final_facts, block,
                    block.get("sha256") if isinstance(block, dict) else None, actual
                )
            except Exception as exc:
                issues = ["starting deck provenance check failed: %s" % exc]
            replace_check(
                report, "starting_deck_provenance", "fail" if issues else "pass",
                "starting deck must remain a real adaptation: at least one retained/edited page, matching IDs, and unchanged retained objects/notes",
                issues=issues[:30],
            )

    if args.render_review:
        rp = Path(args.render_review)
        if not rp.exists():
            replace_check(report, "render_review", "fail",
                          "render review file is missing", path=str(rp))
        else:
            try:
                review = load_json(rp)
                final_facts = deck_facts(deck_path)
                render_hashes, pre = {}, []
                if not args.render_dir:
                    pre.append("--render-dir is required with --render-review")
                else:
                    rd = Path(args.render_dir)
                    if not rd.is_dir():
                        pre.append("render directory is missing")
                    else:
                        for i in range(1, len(final_facts) + 1):
                            p = rd / ("slide-%03d.png" % i)
                            if p.is_file():
                                render_hashes[i] = sha256_file(p)
                            else:
                                pre.append("missing render for slide %d" % i)
                issues = pre + review_issues(
                    review, len(final_facts), sha256_file(deck_path), render_hashes
                )
            except Exception as exc:
                issues = ["render review check failed: %s" % exc]
            replace_check(
                report, "render_review", "fail" if issues else "pass",
                "per-slide review must cover overflow/cropping, glyph/font substitution, images and legends, and bind to final deck and PNG hashes",
                issues=issues[:40],
            )
    else:
        replace_check(
            report, "render_review", "not_run",
            "no per-slide render review supplied; complete requires render_review to pass",
        )

    issues = check_completion(report, result, has_starting)
    replace_check(
        report, "completion_consistency", "fail" if issues else "pass",
        "a complete result requires all required checks, including render_review, to be executed and free of fail or not_run",
        result_status=result.get("status") if isinstance(result, dict) else None,
        issues=issues[:30],
    )
    return finalize(report, report_path)


def selftest():
    checks = [{"id": cid, "status": "pass", "message": "fixture"} for cid in REQUIRED_WHEN_COMPLETE]
    report = {"checks": checks}
    assert check_completion(report, {"status": "complete"}, False) == []
    bad = {"checks": [dict(c) for c in checks]}
    for c in bad["checks"]:
        if c["id"] == "render_review":
            c["status"] = "not_run"
    assert check_completion(bad, {"status": "complete"}, False)
    assert check_completion(bad, {"status": "partial"}, False) == []

    start = [{"slide_id": "10", "object_ids": ["1", "2"], "notes": "note"}]
    same = [{"slide_id": "10", "object_ids": ["1", "2"], "notes": "note"}]
    block = {
        "sha256": "abc",
        "slides": [{"slide_index": 1, "disposition": "retained", "starting_slide_id": "10"}],
    }
    assert provenance_issues(start, same, block, "abc", "abc") == []
    changed = [{"slide_id": "10", "object_ids": ["1", "3"], "notes": "note"}]
    assert provenance_issues(start, changed, block, "abc", "abc")
    edited = {
        "sha256": "abc",
        "slides": [{"slide_index": 1, "disposition": "edited", "starting_slide_id": "10"}],
    }
    assert provenance_issues(start, changed, edited, "abc", "abc") == []
    added = [{"slide_id": "20", "object_ids": ["1"], "notes": ""}]
    added_block = {
        "sha256": "abc",
        "slides": [{"slide_index": 1, "disposition": "added", "starting_slide_id": None}],
    }
    assert provenance_issues(start, added, added_block, "abc", "abc")

    review = {
        "schema": REVIEW_SCHEMA,
        "deck_sha256": "deck",
        "method": "agent_visual_inspection_of_exported_png",
        "reviewer": "skill-agent",
        "limitations": ["single export chain"],
        "slides": [{
            "slide_index": 1,
            "render_file": "slide-001.png",
            "render_sha256": "h1",
            "checks": {
                "overflow_clipping": {"status": "pass", "note": "no overflow"},
                "missing_glyphs_font_substitution": {"status": "pass", "note": "text complete"},
                "images_legibility": {"status": "not_applicable", "note": "no image"},
                "legends_axes_units": {"status": "not_applicable", "note": "no figure"},
            },
        }],
    }
    assert review_issues(review, 1, "deck", {1: "h1"}) == []
    review["slides"][0]["checks"]["overflow_clipping"]["status"] = "not_run"
    assert review_issues(review, 1, "deck", {1: "h1"})
    print("selftest ok")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Read-only completion guard for academic slide decks")
    parser.add_argument("--starting-deck")
    parser.add_argument("--deck")
    parser.add_argument("--run-record")
    parser.add_argument("--result")
    parser.add_argument("--render-dir")
    parser.add_argument("--render-review")
    parser.add_argument("--report")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    missing = [k for k in ("deck", "run_record", "result", "report") if not getattr(args, k)]
    if missing:
        print("missing required arguments: %s" % ", ".join(missing), file=sys.stderr)
        return 2
    return run_guard(args)


if __name__ == "__main__":
    sys.exit(main())
