#!/usr/bin/env python3
"""Strict on-slide display text check against the page plan; no scientific judgment."""
import argparse, hashlib, json, re, sys, unicodedata, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from audit_deck import collect_shapes, layout_for, layout_map, read_presentation

SCHEMA_VERSION = "1.2"


def add(rep, code, where, message):
    rep["errors"].append({"code": code, "where": where, "message": message})


def write(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def key(text):
    s = unicodedata.normalize("NFKC", str(text or ""))
    for a, b in (("−", "-"), ("–", "-"), ("—", "-"), ("‐", "-"), ("‑", "-"),
                 ("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        s = s.replace(a, b)
    return re.sub(r"\s+", "", s)


def phrases(slide):
    out = [("assertion_title", slide.get("assertion_title"))]
    for j, value in enumerate(slide.get("on_slide_text") or []):
        out.append((f"on_slide_text[{j}]", value))
    for j, item in enumerate(slide.get("source_labels") or []):
        out.append((f"source_labels[{j}]", item.get("text") if isinstance(item, dict) else item))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--deck", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--report", required=True)
    args = ap.parse_args()
    rep = {"tool": "check_exact_text.py", "schema_version": SCHEMA_VERSION,
           "caveat": "Checks plan text presence on slides; not science, style, or visual quality.",
           "errors": [], "warnings": [], "slides": [], "summary": {}}

    try:
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        slides = plan["slides"]
        if not isinstance(slides, list) or not slides:
            raise ValueError("plan.slides must be a non-empty list")
        rep["case_id"] = plan.get("case_id", "")
        rep["example_only"] = bool(plan.get("example_only"))
        rep["plan_sha256"] = hashlib.sha256(Path(args.plan).read_bytes()).hexdigest()
        rep["deck_sha256"] = hashlib.sha256(Path(args.deck).read_bytes()).hexdigest()
    except Exception as exc:
        add(rep, "read_failed", args.plan, str(exc))
        rep["summary"] = {"ok": False}
        write(args.report, rep)
        return 2

    try:
        with zipfile.ZipFile(args.deck) as z:
            names = set(z.namelist())
            order, _ = read_presentation(z, names)
            if len(order) != len(slides):
                add(rep, "slide_count_mismatch", args.deck,
                    f"plan has {len(slides)} slides, deck has {len(order)}")
            for i, slide in enumerate(slides):
                if not isinstance(slide, dict) or i >= len(order):
                    continue
                sid = str(slide.get("slide_id", f"index-{i}"))
                where = "slide " + sid
                spath = order[i]
                root = ET.fromstring(z.read(spath))
                lpart = layout_for(z, spath, names)
                lmap = layout_map(z, lpart) if lpart and lpart in names else {}
                recs = collect_shapes(root, lmap)
                actual = key(" ".join(r["text"] for r in recs if r["text"]))
                for field, value in phrases(slide):
                    expected = key(value)
                    if expected and expected not in actual:
                        add(rep, "text_not_found", where, f"{field} is not present exactly: {value!r}")
                rep["slides"].append({"slide_id": sid, "page": i + 1, "phrases": len(phrases(slide))})
    except Exception as exc:
        add(rep, "deck_read_failed", args.deck, str(exc))

    rep["summary"] = {"slides": len(rep["slides"]), "errors": len(rep["errors"]),
                      "ok": not rep["errors"]}
    write(args.report, rep)
    return 1 if rep["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
