#!/usr/bin/env python3
"""Inspect slide masters, master/layout refs, placeholders and existing slide facts."""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def clean(value):
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def page_facts(slide):
    texts, images = [], []

    def walk(shapes):
        for shape in shapes:
            try:
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    walk(shape.shapes)
                    continue
            except Exception:
                pass
            skip = False
            if getattr(shape, "is_placeholder", False):
                try:
                    if shape.placeholder_format.type in (
                        PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER
                    ):
                        skip = True
                except Exception:
                    pass
            if not skip and getattr(shape, "has_text_frame", False):
                value = clean(shape.text_frame.text)
                if value:
                    texts.append(value)
            if not skip and getattr(shape, "has_table", False):
                rows = []
                for row in shape.table.rows:
                    rows.append("\t".join(clean(cell.text) for cell in row.cells))
                value = clean("\n".join(rows))
                if value:
                    texts.append(value)
            try:
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    images.append(hashlib.sha256(shape.image.blob).hexdigest()[:20])
            except Exception:
                pass

    walk(slide.shapes)
    notes = ""
    try:
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = clean(slide.notes_slide.notes_text_frame.text)
    except Exception:
        notes = ""
    return {"texts": texts, "notes": notes, "images": images}


def shape_record(shape):
    record = {
        "shape_id": str(getattr(shape, "shape_id", "")),
        "name": str(getattr(shape, "name", "")),
        "has_text_frame": bool(getattr(shape, "has_text_frame", False)),
    }
    try:
        record["shape_type"] = str(shape.shape_type)
    except Exception:
        record["shape_type"] = None
    if getattr(shape, "is_placeholder", False):
        fmt = shape.placeholder_format
        record["placeholder_idx"] = fmt.idx
        record["placeholder_type"] = str(fmt.type)
        record["likely_picture_slot"] = "PICTURE" in str(fmt.type)
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pptx", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    path = Path(args.pptx).resolve()
    try:
        prs = Presentation(str(path))
        with ZipFile(path) as package:
            has_notes_master = any(
                name.startswith("ppt/notesMasters/") for name in package.namelist()
            )
        owners, masters, layouts, by_name = {}, [], [], {}
        for master_index, master in enumerate(prs.slide_masters):
            masters.append({"index": master_index, "part": str(master.part.partname)})
            for layout in master.slide_layouts:
                owners[str(layout.part.partname)] = (master_index, layout.name)
                ref = "%d::%s" % (master_index, layout.name)
                by_name.setdefault(layout.name, []).append(ref)
                placeholders = [
                    shape_record(shape) for shape in layout.shapes
                    if getattr(shape, "is_placeholder", False)
                ]
                layouts.append({
                    "ref": ref,
                    "master": master_index,
                    "name": layout.name,
                    "master_part": str(master.part.partname),
                    "layout_part": str(layout.part.partname),
                    "placeholders": placeholders,
                })

        slides = []
        for index, slide in enumerate(prs.slides, 1):
            facts = page_facts(slide)
            layout = slide.slide_layout
            part = str(layout.part.partname)
            owner = owners.get(part)
            slides.append({
                "index": index,
                "slide_id": str(slide.slide_id),
                "layout": layout.name,
                "layout_ref": ("%d::%s" % owner) if owner else None,
                "layout_part": part,
                "has_notes_slide": bool(slide.has_notes_slide),
                "notes_present": bool(facts["notes"]),
                "texts": facts["texts"],
                "notes": facts["notes"],
                "images": facts["images"],
                "shapes": [shape_record(shape) for shape in slide.shapes],
            })

        report = {
            "ok": True,
            "file": str(path),
            "master_count": len(masters),
            "masters": masters,
            "has_notes_master": has_notes_master,
            "usable_layouts": layouts,
            "slides": slides,
            "note": "deck_spec.layout takes usable_layouts[].ref; a bare name is accepted only when unique across masters. Copy texts/notes/images into page_map, then run snapshot for the protected-part baseline.",
        }
        shared = {name: refs for name, refs in by_name.items() if len(refs) > 1}
        if shared:
            report["warning"] = (
                "layout names shared across masters; pass the full ref: "
                + json.dumps(shared, ensure_ascii=False)
            )
    except Exception as exc:
        report = {"ok": False, "file": str(path), "error": str(exc)}

    dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
