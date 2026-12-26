#!/usr/bin/env python3
"""Minimal illustrative writer: native text, source labels, notes only; no images/tables/start slides."""
import argparse, json, re, sys, zipfile
from pathlib import Path

SCHEMA_VERSION = "1.2"


def lkey(v):
    m = re.search(r"(\d+)(?:\.xml)?$", str(v or ""))
    return m.group(1) if m else str(v or "")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--template", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--report")
    ap.add_argument("--start-deck")
    args = ap.parse_args()
    try:
        from pptx import Presentation
        from pptx.enum.shapes import PP_PLACEHOLDER
        from pptx.util import Inches
        from pptx.oxml.ns import qn
    except Exception as exc:
        print(f"python-pptx unavailable: {exc}", file=sys.stderr)
        return 3
    try:
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        slides = plan["slides"]
        if not isinstance(slides, list) or not slides:
            raise ValueError("plan.slides must be a non-empty list")
        for s in slides:
            if s.get("visual_assets"):
                raise ValueError("minimal writer does not place visual assets")
            if s.get("start_origin"):
                raise ValueError("plan contains start_origin; preserve starting slides with an Office editor")
        if args.start_deck:
            sd = Path(args.start_deck)
            if not sd.is_file():
                raise ValueError(f"starting deck not found: {sd}")
            with zipfile.ZipFile(sd) as z:
                if any(n.startswith("ppt/slides/slide") and n.endswith(".xml") for n in z.namelist()):
                    raise ValueError("non-empty starting deck; build_deck.py must not clear or reconstruct it")
        prs = Presentation(args.template)
        for sldId in list(prs.slides._sldIdLst):
            rid = sldId.get(qn("r:id"))
            if rid:
                prs.part.drop_rel(rid)
            prs.slides._sldIdLst.remove(sldId)

        def layout_for(lid):
            key = lkey(lid)
            for lay in prs.slide_layouts:
                if lkey(lay.part.partname) == key:
                    return lay
            try:
                return prs.slide_layouts[int(key) - 1]
            except Exception:
                raise ValueError(f"layout not found: {lid}")

        for s in slides:
            slide = prs.slides.add_slide(layout_for(s.get("layout_id")))
            title = slide.shapes.title
            title_text = str(s.get("assertion_title", ""))
            title_el = None
            if title is not None:
                title.text = title_text
                title_el = title._element
            else:
                tb = slide.shapes.add_textbox(
                    Inches(0.5), Inches(0.3),
                    prs.slide_width - Inches(1.0), Inches(0.8)
                )
                tb.text_frame.text = title_text

            body = None
            for ph in slide.placeholders:
                if not getattr(ph, "has_text_frame", False):
                    continue
                if title_el is not None and ph._element is title_el:
                    continue
                if title is not None:
                    try:
                        if ph.placeholder_format.idx == title.placeholder_format.idx:
                            continue
                    except Exception:
                        pass
                try:
                    ptype = ph.placeholder_format.type
                except Exception:
                    ptype = None
                if ptype in (PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER):
                    continue
                if any(x in ph.name.lower() for x in ("footer", "date", "slide number")):
                    continue
                body = ph
                break

            lines = [str(x) for x in s.get("on_slide_text", [])]
            labels = []
            for item in s.get("source_labels", []):
                labels.append(str(item.get("text", "")) if isinstance(item, dict) else str(item))
            if body is None:
                body = slide.shapes.add_textbox(
                    Inches(0.6), Inches(1.4),
                    prs.slide_width - Inches(1.2), Inches(4.0)
                )
            tf = body.text_frame
            tf.clear()
            for i, line in enumerate(lines + labels):
                p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                p.text = line
                if i >= len(lines) and p.runs:
                    p.runs[0].font.italic = True
            slide.notes_slide.notes_text_frame.text = str(s.get("speaker_notes", ""))

        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        prs.save(out)
        if args.report:
            Path(args.report).write_text(json.dumps({
                "tool": "build_deck.py", "schema_version": SCHEMA_VERSION,
                "example_only": bool(plan.get("example_only")),
                "output": str(out), "slides": len(slides),
                "caveat": "Minimal text/notes writer; does not validate science or visual quality."
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0
    except Exception as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        if args.report:
            Path(args.report).write_text(json.dumps({
                "tool": "build_deck.py", "schema_version": SCHEMA_VERSION,
                "error": str(exc), "output": args.output
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 2


if __name__ == "__main__":
    sys.exit(main())
