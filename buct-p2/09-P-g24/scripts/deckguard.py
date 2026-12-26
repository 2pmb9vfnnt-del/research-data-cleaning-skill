#!/usr/bin/env python3
"""Constrained PPTX snapshots, master/layout-addressed template fill and local edits."""
import argparse
import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

PROTECTED_PREFIXES = (
    "ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/",
    "ppt/notesMasters/", "ppt/media/", "ppt/charts/",
    "ppt/embeddings/", "ppt/diagrams/", "ppt/ink/",
    "ppt/comments/", "ppt/tags/", "ppt/slides/_rels/",
    "ppt/notesSlides/_rels/",
)
PROTECTED_FILES = ("ppt/presentation.xml", "ppt/_rels/presentation.xml.rels")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def c14n(element):
    return etree.tostring(element, method="c14n").decode()


def digest(value):
    if isinstance(value, str):
        value = value.encode()
    return hashlib.sha256(value).hexdigest()[:20]


def fhash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def slide_notes(slide):
    if not slide.has_notes_slide:
        return ""
    frame = slide.notes_slide.notes_text_frame
    return frame.text if frame is not None else ""


def blank_text_digest(element):
    copy_element = copy.deepcopy(element)
    for node in copy_element.iter(qn("a:t")):
        node.text = ""
        node.attrib.pop(XML_SPACE, None)
    return digest(c14n(copy_element))


def notes_structure(slide):
    if not slide.has_notes_slide:
        return None
    return blank_text_digest(slide.notes_slide._element)


def snapshot(path):
    path = Path(path)
    prs = Presentation(str(path))
    slides, order = {}, []
    for slide in prs.slides:
        sid = str(slide.slide_id)
        order.append(sid)
        shapes = {}
        for shape in slide.shapes:
            record = {
                "base": blank_text_digest(shape._element),
                "texts": [node.text or "" for node in shape._element.iter(qn("a:t"))],
            }
            try:
                is_picture = shape.shape_type == MSO_SHAPE_TYPE.PICTURE
            except Exception:
                is_picture = False
            if is_picture:
                try:
                    record["image"] = digest(shape.image.blob)
                except Exception:
                    pass
            shapes[str(shape.shape_id)] = record
        background = None
        common = slide._element.find(qn("p:cSld"))
        if common is not None:
            bg = common.find(qn("p:bg"))
            if bg is not None:
                background = digest(c14n(bg))
        slides[sid] = {
            "layout": str(slide.slide_layout.part.partname),
            "background": background,
            "structure": blank_text_digest(slide._element),
            "shapes": shapes,
            "notes": slide_notes(slide),
            "notes_structure": notes_structure(slide),
        }
    parts = {}
    with ZipFile(path) as package:
        for name in package.namelist():
            if name.startswith(PROTECTED_PREFIXES) or name in PROTECTED_FILES:
                data = package.read(name)
                if name.endswith((".xml", ".rels")):
                    try:
                        data = c14n(etree.fromstring(data)).encode()
                    except Exception:
                        pass
                parts[name] = digest(data)
    return {
        "file": str(path), "sha256": fhash(path), "slide_order": order,
        "slides": slides, "parts": parts,
    }


def normalize_targets(scope):
    if not isinstance(scope, dict):
        raise ValueError("scope must be an object")
    targets = scope.get("targets")
    if not isinstance(targets, list):
        raise ValueError("scope.targets must be a list")
    allowed = set()
    for item in targets:
        if not isinstance(item, dict):
            raise ValueError("scope target must be an object")
        sid = str(item.get("slide", "")).strip()
        field = item.get("field")
        if not sid or field not in ("text", "notes"):
            raise ValueError("target needs slide and field text|notes")
        if field == "text":
            shid = str(item.get("shape_id", "")).strip()
            if not shid:
                raise ValueError("text target needs shape_id")
            allowed.add((sid, shid, "text"))
        else:
            allowed.add((sid, None, "notes"))
    if not allowed:
        raise ValueError("scope.targets is empty")
    return allowed


def diff(before, after, allowed):
    bad = []
    for name in sorted(set(before["parts"]) | set(after["parts"])):
        if name not in after["parts"]:
            bad.append("protected part removed: " + name)
        elif name not in before["parts"]:
            bad.append("protected part added: " + name)
        elif before["parts"][name] != after["parts"][name]:
            bad.append("protected part changed: " + name)
    if before["slide_order"] != after["slide_order"]:
        bad.append("slide order changed")
    for sid in sorted(set(after["slides"]) - set(before["slides"])):
        bad.append("slide added: " + sid)
    for sid, old in before["slides"].items():
        new = after["slides"].get(sid)
        if new is None:
            bad.append("slide removed: " + sid)
            continue
        if new["layout"] != old["layout"] or new["background"] != old["background"]:
            bad.append("slide layout or background changed: " + sid)
        if new.get("structure") != old.get("structure"):
            bad.append("slide structure changed: " + sid)
        text_shapes = {sh for (s, sh, field) in allowed if s == sid and field == "text"}
        notes_allowed = (sid, None, "notes") in allowed
        if new.get("notes_structure") != old.get("notes_structure"):
            if notes_allowed:
                bad.append("notes structure changed under authorized notes edit: " + sid)
            else:
                bad.append("notes structure changed: " + sid)
        for shid in sorted(set(new["shapes"]) - set(old["shapes"])):
            bad.append("shape added: %s/%s" % (sid, shid))
        for shid, old_shape in old["shapes"].items():
            new_shape = new["shapes"].get(shid)
            if new_shape is None:
                bad.append("shape removed: %s/%s" % (sid, shid))
                continue
            if shid in text_shapes:
                if new_shape["base"] != old_shape["base"]:
                    bad.append("authorized text shape structure changed: %s/%s" % (sid, shid))
                if new_shape.get("image") != old_shape.get("image"):
                    bad.append("image changed: %s/%s" % (sid, shid))
            elif new_shape != old_shape:
                bad.append("protected shape changed: %s/%s" % (sid, shid))
        if not notes_allowed and new["notes"] != old["notes"]:
            bad.append("notes changed: " + sid)
    return bad


def get_slide(prs, sid):
    for slide in prs.slides:
        if str(slide.slide_id) == str(sid):
            return slide
    raise KeyError("slide_id not found: " + str(sid))


def get_shape(slide, shid):
    for shape in slide.shapes:
        if str(shape.shape_id) == str(shid):
            return shape
    raise KeyError("shape_id not found: " + str(shid))


def fill_existing(frame, texts):
    paragraphs = frame.paragraphs
    if len(paragraphs) != len(texts):
        raise ValueError("paragraph count mismatch: deck=%d plan=%d" % (len(paragraphs), len(texts)))
    for paragraph, value in zip(paragraphs, texts):
        if "\n" in value:
            raise ValueError("newline inside paragraph; split into separate paragraphs")
        runs = paragraph.runs
        if not runs:
            raise ValueError("target paragraph has no text run")
        runs[0].text = value
        for run in runs[1:]:
            run.text = ""


def fill_notes(slide, text):
    if not slide.has_notes_slide:
        raise ValueError("set_notes requires an existing notes slide")
    frame = slide.notes_slide.notes_text_frame
    if frame is None:
        raise ValueError("notes text frame unavailable")
    values = text.split("\n")
    paragraphs = frame.paragraphs
    if len(paragraphs) != len(values):
        raise ValueError("notes paragraph count mismatch: deck=%d text=%d" % (len(paragraphs), len(values)))
    for paragraph, value in zip(paragraphs, values):
        runs = paragraph.runs
        if not runs:
            raise ValueError("notes paragraph has no text run")
        runs[0].text = value
        for run in runs[1:]:
            run.text = ""


def apply_plan(args):
    deck, report = Path(args.pptx), Path(args.report)
    changes = []
    try:
        plan = load(args.plan)
        if not isinstance(plan, dict):
            raise ValueError("plan must be an object")
        scope = plan.get("scope") or {}
        edits = plan.get("edits") or []
        if plan.get("mode") != "local_edit" or not isinstance(edits, list) or not edits:
            raise ValueError("plan must be non-empty local_edit")
        if not isinstance(scope, dict) or set(scope) - {"targets"}:
            raise ValueError("unsupported scope keys")
        allowed = normalize_targets(scope)
        before = snapshot(deck)
        if args.rollback:
            rollback = Path(args.rollback)
        else:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            rollback = deck.with_name(deck.stem + ".rollback-" + stamp + ".pptx")
        if rollback.resolve() == deck.resolve():
            raise ValueError("rollback path must differ from deck")
        rollback.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(deck, rollback)
        prs = Presentation(str(deck))
        for edit in edits:
            if not isinstance(edit, dict):
                raise ValueError("each edit must be an object")
            sid = str(edit.get("slide", ""))
            if not str(edit.get("reason", "")).strip() or not edit.get("source"):
                raise ValueError("each edit needs reason and source")
            op = edit.get("op")
            slide = get_slide(prs, sid)
            if op == "set_text":
                shid = str(edit.get("shape_id", ""))
                if (sid, shid, "text") not in allowed:
                    raise ValueError("set_text target not authorized: %s/%s" % (sid, shid))
                shape = get_shape(slide, shid)
                if not shape.has_text_frame:
                    raise ValueError("target shape has no text frame")
                values = edit.get("paragraphs")
                if not isinstance(values, list) or not values or not all(isinstance(v, str) for v in values):
                    raise ValueError("paragraphs must be a non-empty string list")
                old = [p.text for p in shape.text_frame.paragraphs]
                fill_existing(shape.text_frame, values)
                changes.append({
                    "op": op, "slide": sid, "shape_id": shid,
                    "before": old, "after": [p.text for p in shape.text_frame.paragraphs],
                    "reason": edit["reason"], "source": edit["source"],
                })
            elif op == "set_notes":
                if (sid, None, "notes") not in allowed:
                    raise ValueError("set_notes not authorized for slide: " + sid)
                value = edit.get("text")
                if not isinstance(value, str):
                    raise ValueError("notes text must be a string")
                old = slide_notes(slide)
                fill_notes(slide, value)
                changes.append({
                    "op": op, "slide": sid,
                    "before": old, "after": slide_notes(slide),
                    "reason": edit["reason"], "source": edit["source"],
                })
            else:
                raise ValueError("unsupported op: " + str(op))
        with tempfile.NamedTemporaryFile(
            prefix=deck.stem + ".guard-", suffix=".pptx", dir=str(deck.parent), delete=False
        ) as handle:
            temporary = Path(handle.name)
        prs.save(str(temporary))
        after = snapshot(temporary)
        violations = diff(before, after, allowed)
        if violations:
            temporary.unlink(missing_ok=True)
            ok = False
        else:
            shutil.copymode(deck, temporary)
            temporary.replace(deck)
            ok = True
        final_hash = after["sha256"] if ok else before["sha256"]
        dump(report, {
            "ok": ok, "mode": "local_edit", "deck": str(deck.resolve()),
            "deck_sha256": final_hash,
            "scope": {"targets": sorted(
                [{"slide": s, "field": f, **({"shape_id": sh} if sh else {})}
                 for (s, sh, f) in allowed],
                key=lambda item: (item["slide"], item["field"], item.get("shape_id", "")),
            )},
            "before_sha256": before["sha256"], "after_sha256": final_hash,
            "attempted_sha256": after["sha256"],
            "rollback": str(rollback), "changes": changes, "violations": violations,
            "note": "Structural audit is not a visual or scientific review.",
        })
        return 0 if ok else 3
    except Exception as exc:
        dump(report, {"ok": False, "error": str(exc), "changes": changes})
        return 1


def get_placeholder(slide, idx):
    for placeholder in slide.placeholders:
        if placeholder.placeholder_format.idx == idx:
            return placeholder
    raise KeyError("placeholder idx not found: %d" % idx)


def layout_index(prs):
    table, names = {}, {}
    for master_index, master in enumerate(prs.slide_masters):
        for layout in master.slide_layouts:
            ref = "%d::%s" % (master_index, layout.name)
            table[ref] = layout
            names.setdefault(layout.name, []).append(ref)
    return table, names


def pick_layout(table, names, raw):
    raw = str(raw or "").strip()
    if not raw:
        raise ValueError("layout must be a usable_layouts[].ref or a unique layout name")
    if raw in table:
        return raw, table[raw]
    hits = names.get(raw, [])
    if len(hits) == 1:
        return hits[0], table[hits[0]]
    if not hits:
        raise KeyError("layout not in template: " + raw)
    raise ValueError(
        "layout name %r is shared across masters; pass one ref: %s" % (raw, ", ".join(hits))
    )


def build(args):
    template, spec_path = Path(args.template), Path(args.spec)
    out = Path(args.out)
    history = Path(args.history_dir) if args.history_dir else None
    round_no = args.round
    if history is not None and round_no is None:
        raise ValueError("--round is required with --history-dir")
    if round_no is not None and history is None:
        raise ValueError("--history-dir is required with --round")
    if round_no is not None and round_no < 1:
        raise ValueError("--round must be a positive integer")
    round_dir = None
    if history is not None:
        round_dir = history / ("generate_r%d" % round_no)
        if round_dir.exists():
            raise FileExistsError("history round already exists: " + str(round_dir))
        if round_no > 1:
            if not out.is_file():
                raise FileNotFoundError("round >1 requires existing output deck: " + str(out))
            if not Path(args.report).is_file():
                raise FileNotFoundError("round >1 requires existing build report: " + str(args.report))
            previous = history / ("generate_r%d" % (round_no - 1))
            if not previous.is_dir():
                raise FileNotFoundError("round >1 requires previous history directory: " + str(previous))
    spec = load(spec_path)
    spec_base = spec_path.resolve().parent
    prs = Presentation(str(template))
    existing = len(prs.slides)
    if existing and not args.clear:
        raise ValueError(
            "template has %d existing slides; build would retain unkeyed sample pages and break "
            "page_key alignment. Use --clear only if the task allows discarding them, or use "
            "local_edit for an existing deck." % existing
        )
    if args.clear:
        slide_ids = prs.slides._sldIdLst
        for sld in list(slide_ids):
            prs.part.drop_rel(sld.rId)
            slide_ids.remove(sld)
    table, names = layout_index(prs)
    pages = spec.get("pages") if isinstance(spec, dict) else None
    if not isinstance(pages, list) or not pages:
        raise ValueError("spec.pages must be a non-empty list")
    used, seen = [], set()
    for number, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            raise ValueError("page %d must be an object" % number)
        key = str(page.get("page_key") or "").strip()
        if not key:
            raise ValueError("page %d needs a non-empty page_key" % number)
        if key in seen:
            raise ValueError("duplicate page_key: " + key)
        seen.add(key)
        ref, layout = pick_layout(table, names, page.get("layout"))
        slide = prs.slides.add_slide(layout)
        texts = page.get("texts") or {}
        if not isinstance(texts, dict):
            raise ValueError("texts must be an object on page %d" % number)
        for raw_idx, paragraphs in texts.items():
            placeholder = get_placeholder(slide, int(raw_idx))
            if not placeholder.has_text_frame:
                raise ValueError("placeholder has no text frame on page %d" % number)
            if not isinstance(paragraphs, list) or not all(isinstance(v, str) for v in paragraphs):
                raise ValueError("texts values must be string lists on page %d" % number)
            placeholder.text_frame.text = "\n".join(paragraphs)
        pictures = page.get("pictures") or []
        if not isinstance(pictures, list):
            raise ValueError("pictures must be a list on page %d" % number)
        for item in pictures:
            if not isinstance(item, dict):
                raise ValueError("picture item must be an object on page %d" % number)
            placeholder = get_placeholder(slide, int(item["placeholder_idx"]))
            if not hasattr(placeholder, "insert_picture"):
                raise ValueError("placeholder cannot hold a picture on page %d" % number)
            source = (spec_base / item["path"]).resolve()
            if not source.is_file():
                raise FileNotFoundError("picture not found: " + str(source))
            placeholder.insert_picture(str(source))
        notes = page.get("notes")
        if notes is not None:
            if not isinstance(notes, str):
                raise ValueError("notes must be a string")
            slide.notes_slide.notes_text_frame.text = notes
        used.append({
            "page": number, "page_key": key, "layout": ref,
            "layout_part": str(layout.part.partname),
            "slide_id": str(slide.slide_id),
        })
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=out.stem + ".build-", suffix=".pptx", dir=str(out.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    staging = None
    try:
        prs.save(str(tmp))
        report = {
            "ok": True, "output": str(out.resolve()), "sha256": fhash(tmp),
            "slides": used, "template_slides": existing,
            "cleared_template_slides": bool(args.clear and existing),
            "note": "Template fill does not prove evidence or rendering; run checkmap and render.",
        }
        if round_dir is not None:
            history.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".staging_r%d_" % round_no, dir=str(history)))
            if out.exists():
                shutil.copy2(out, staging / "previous_deck.pptx")
            if Path(args.report).exists():
                shutil.copy2(args.report, staging / "previous_build_report.json")
            report["history"] = {"round": round_no, "dir": str(round_dir.resolve())}
            shutil.copy2(tmp, staging / "deck.pptx")
            shutil.copy2(spec_path, staging / "deck_spec.json")
            dump(staging / "build_report.json", report)
            staging.rename(round_dir)
            staging = None
        shutil.copy2(tmp, out)
        dump(args.report, report)
    except Exception:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    return 0


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    item = sub.add_parser("snapshot")
    item.add_argument("--pptx", required=True)
    item.add_argument("--out", required=True)
    item = sub.add_parser("apply")
    item.add_argument("--pptx", required=True)
    item.add_argument("--plan", required=True)
    item.add_argument("--report", required=True)
    item.add_argument("--rollback")
    item = sub.add_parser("build")
    item.add_argument("--template", required=True)
    item.add_argument("--spec", required=True)
    item.add_argument("--out", required=True)
    item.add_argument("--report", required=True)
    item.add_argument("--clear", action="store_true")
    item.add_argument("--history-dir")
    item.add_argument("--round", type=int)
    args = parser.parse_args()
    try:
        if args.cmd == "snapshot":
            dump(args.out, snapshot(args.pptx))
            return 0
        if args.cmd == "apply":
            return apply_plan(args)
        return build(args)
    except Exception as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
