#!/usr/bin/env python3
"""Page-order gate: storyline coverage, ordering rationale, orphan pages and label syntax."""
import argparse
import hashlib
import json
from pathlib import Path

from pptx import Presentation

SOURCE_TYPES = {"text", "number", "table", "figure"}
USTATUS = {"unit", "dimensionless", "count", "probability"}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def text(value):
    return str(value).strip() if value is not None else ""


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--map", required=True)
    parser.add_argument("--pptx", required=True)
    parser.add_argument("--requirements", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    errors = []
    data = load(args.map)
    req = load(args.requirements)
    deck = Path(args.pptx).resolve()
    prs = Presentation(str(deck))
    slides = list(prs.slides)

    if not isinstance(data, dict):
        errors.append("page_map must be an object")
        data = {}
    if not isinstance(req, dict):
        errors.append("requirements must be an object")
        req = {}

    case_id = text(data.get("case_id"))
    if not case_id:
        errors.append("page_map.case_id is missing")
    if text(req.get("case_id")) != case_id:
        errors.append("requirements.case_id does not match page_map")

    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        errors.append("page_map.pages must be a non-empty list")
        pages = []
    if len(pages) != len(slides):
        errors.append("page_map count %d does not match deck slides %d" % (len(pages), len(slides)))

    page_req = req.get("page_count")
    expected = page_req.get("value") if isinstance(page_req, dict) else None
    if expected is not None:
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 1:
            errors.append("requirements.page_count.value must be a positive integer or null")
        elif len(pages) != expected:
            errors.append("page count %d does not match requirement %d" % (len(pages), expected))

    storyline = data.get("storyline")
    if not isinstance(storyline, dict):
        errors.append("page_map.storyline must be an object")
        storyline = {}
    for field in ("mainline", "audience_fit", "duration_fit"):
        if not text(storyline.get(field)):
            errors.append("page_map.storyline.%s is missing" % field)

    arc = storyline.get("arc")
    arc_pages = []
    if not isinstance(arc, list) or len(arc) != len(pages):
        errors.append("storyline.arc must cover every page exactly once")
    else:
        for position, item in enumerate(arc, 1):
            if not isinstance(item, dict):
                errors.append("storyline.arc %d must be an object" % position)
                continue
            page_no = item.get("page")
            if isinstance(page_no, bool) or not isinstance(page_no, int) or page_no != position:
                errors.append("storyline.arc %d must point to page %d" % (position, position))
            else:
                arc_pages.append(page_no)
            if not text(item.get("function")):
                errors.append("storyline.arc page %d needs a narrative function" % position)
    if arc_pages and sorted(arc_pages) != list(range(1, len(pages) + 1)):
        errors.append("storyline.arc page numbers must be contiguous from 1")

    ids = set()
    for position, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            errors.append("page %d must be an object" % position)
            continue
        if page.get("page") != position:
            errors.append("page %d: page number is not contiguous" % position)
        role = text(page.get("role"))
        if not role:
            errors.append("page %d: role is missing" % position)
        if not text(page.get("order_rationale")):
            errors.append("page %d: order_rationale is missing" % position)
        evidence = page.get("evidence")
        if evidence is None:
            evidence = []
        if not isinstance(evidence, list):
            errors.append("page %d: evidence must be a list" % position)
            evidence = []
        source_found = False
        for index, item in enumerate(evidence, 1):
            here = "page %d evidence %d" % (position, index)
            if not isinstance(item, dict):
                errors.append(here + ": must be an object")
                continue
            eid = text(item.get("id"))
            if not eid:
                errors.append(here + ": id is missing")
            elif eid in ids:
                errors.append(here + ": duplicate evidence id " + eid)
            else:
                ids.add(eid)
            kind = item.get("type")
            if kind in SOURCE_TYPES:
                source_found = True
            if kind in ("number", "table"):
                status = item.get("unit_status")
                if status not in USTATUS:
                    errors.append(here + ": unit_status is missing or invalid")
                    continue
                if status == "unit":
                    if not text(item.get("unit")):
                        errors.append(here + ": unit_status=unit needs unit")
                else:
                    if text(item.get("unit")):
                        errors.append(here + ": unit must be empty when unit_status=%s" % status)
                    quantity = text(item.get("quantity"))
                    if not quantity:
                        errors.append(here + ": unit_status=%s needs quantity" % status)
                    elif any(ch.isdigit() for ch in quantity) and quantity in text(item.get("as_printed")):
                        errors.append(
                            here + ": as_printed must contain only the numeric token; "
                            "move label %r to quantity" % quantity
                        )
        if role != "organization":
            if not text(page.get("claim")):
                errors.append("page %d: claim is missing" % position)
            if not source_found:
                errors.append("page %d: content page has no source evidence (orphan page)" % position)

    report = {
        "kind": "storyline",
        "ok": not errors,
        "case_id": case_id,
        "deck": str(deck),
        "deck_sha256": sha256(deck),
        "page_count": len(pages),
        "arc_pages": arc_pages,
        "errors": errors,
        "note": "Checks storyline coverage, page order rationale, orphan pages, page count and numeric label syntax; not narrative quality or source truth.",
    }
    dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
