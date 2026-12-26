#!/usr/bin/env python3
"""Evidence, page binding, numeric precision, history and local-edit reconciliation."""
import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER

import numericgate

TYPES = {"text", "number", "table", "figure", "template", "organization"}
SOURCE_TYPES = {"text", "number", "table", "figure"}
RESULTS = {"match", "mismatch", "unverified"}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def text(value):
    return str(value).strip() if value is not None else ""


def clean(value):
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def fhash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inside(base, path):
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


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
                        PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER,
                    ):
                        skip = True
                except Exception:
                    pass
            if not skip and getattr(shape, "has_text_frame", False):
                value = clean(shape.text_frame.text)
                if value:
                    texts.append(value)
            if not skip and getattr(shape, "has_table", False):
                rows = ["\t".join(clean(cell.text) for cell in row.cells)
                        for row in shape.table.rows]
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


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def target(item):
    if not isinstance(item, dict):
        return None
    field = item.get("field")
    if field == "text":
        if set(item) != {"slide", "shape_id", "field"}:
            return None
        slide, shape = text(item.get("slide")), text(item.get("shape_id"))
        if not slide or not shape:
            return None
        return {"slide": slide, "shape_id": shape, "field": "text"}
    if field == "notes":
        if set(item) != {"slide", "field"} or not text(item.get("slide")):
            return None
        return {"slide": text(item["slide"]), "field": "notes"}
    return None


def target_key(tg):
    return (tg["slide"], tg["field"], tg.get("shape_id", ""))


def plan_target(edit):
    if not isinstance(edit, dict):
        return None
    op = edit.get("op")
    if op == "set_text":
        return target({"slide": edit.get("slide"), "shape_id": edit.get("shape_id"), "field": "text"})
    if op == "set_notes":
        return target({"slide": edit.get("slide"), "field": "notes"})
    return None


def plan_scope_keys(scope):
    if not isinstance(scope, dict):
        return None
    targets = scope.get("targets")
    if not isinstance(targets, list):
        return None
    keys = set()
    for item in targets:
        tg = target(item)
        if tg is None:
            return None
        keys.add(target_key(tg))
    return keys


def report_sig(change, rnd):
    if not isinstance(change, dict):
        return None
    op = change.get("op")
    if op not in ("set_text", "set_notes"):
        return None
    slide = text(change.get("slide"))
    if not slide:
        return None
    tg = {"slide": slide, "field": "text" if op == "set_text" else "notes"}
    if op == "set_text":
        shape = text(change.get("shape_id"))
        if not shape:
            return None
        tg["shape_id"] = shape
    if "before" not in change or "after" not in change:
        return None
    return canonical([rnd, tg, op, change.get("reason"), change.get("source"),
                      change.get("before"), change.get("after")])


def check_requirements(path, map_case, errors):
    info = {"supplied": True, "case_id": None, "page_count": None,
            "notes_required": None, "mode": None, "audience": None, "duration": None}
    req = load(path)
    if not isinstance(req, dict):
        errors.append("requirements must be an object")
        return info, None, None, None
    info["case_id"] = req.get("case_id")
    if not text(req.get("case_id")):
        errors.append("requirements.case_id is missing")
    elif map_case and str(req.get("case_id")) != str(map_case):
        errors.append("requirements.case_id does not match page_map case_id")
    expected, required, mode = None, None, None
    page = req.get("page_count")
    if not isinstance(page, dict):
        errors.append("requirements.page_count must be an object")
    else:
        if not text(page.get("source")):
            errors.append("requirements.page_count.source is missing")
        value = page.get("value")
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                errors.append("requirements.page_count.value must be a positive integer or null")
            else:
                expected = value
    notes = req.get("notes")
    if not isinstance(notes, dict):
        errors.append("requirements.notes must be an object")
    else:
        if not text(notes.get("source")):
            errors.append("requirements.notes.source is missing")
        value = notes.get("required")
        if value is not None and not isinstance(value, bool):
            errors.append("requirements.notes.required must be true, false or null")
        else:
            required = value
    for key in ("audience", "duration"):
        block = req.get(key)
        if not isinstance(block, dict):
            errors.append("requirements.%s must be an object" % key)
        elif not text(block.get("source")):
            errors.append("requirements.%s.source is missing" % key)
        else:
            info[key] = block.get("value")
    mode_value = req.get("mode")
    if mode_value not in ("generate", "local_edit"):
        errors.append("requirements.mode must be generate or local_edit")
    else:
        mode = mode_value
    info.update({"page_count": expected, "notes_required": required, "mode": mode})
    return info, expected, required, mode


def read_render(rdir, label, errors):
    rdir = Path(rdir)
    report = rdir / "render_report.json"
    if not report.is_file():
        errors.append(label + ": missing render_report.json")
        return None
    try:
        data = load(report)
    except Exception as exc:
        errors.append(label + ": unreadable render report: " + str(exc))
        return None
    if not isinstance(data, dict) or data.get("status") != "rendered":
        errors.append(label + ": render status is not rendered")
        return None
    images = data.get("page_images")
    if not isinstance(images, list) or not images:
        errors.append(label + ": no page images recorded")
        return None
    if data.get("page_count") != len(images):
        errors.append(label + ": page_count does not match page images")
    for raw in images:
        image = Path(str(raw))
        if not image.is_absolute():
            image = (Path.cwd() / image).resolve()
        if not image.is_file() and not (rdir / image.name).is_file():
            errors.append(label + ": missing page image " + str(raw))
            return None
    return data


def spec_keys(path):
    data = load(path)
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list) or not pages:
        return None, "archived spec has no pages"
    keys = []
    for position, page in enumerate(pages, 1):
        key = text(page.get("page_key")) if isinstance(page, dict) else ""
        if not key:
            return None, "spec page %d lacks page_key" % position
        if key in keys:
            return None, "duplicate spec page_key: " + key
        keys.append(key)
    return keys, None


def check_history(history_dir, deck_path):
    errors, rounds = [], {}
    base = Path(history_dir).resolve()
    if base.is_dir():
        for child in base.iterdir():
            match = re.fullmatch(r"generate_r(\d+)", child.name)
            if match and child.is_dir():
                rounds[int(match.group(1))] = child
    if not rounds:
        return ["history: no generate_rN directory under " + str(base)], []
    nums = sorted(rounds)
    if nums != list(range(1, len(nums) + 1)):
        errors.append("history: generate_rN directories must be contiguous from 1")
    prev_hash, prev_keys = None, None
    for num in nums:
        folder = rounds[num]
        deck, spec = folder / "deck.pptx", folder / "deck_spec.json"
        report = folder / "build_report.json"
        for item in (deck, spec, report):
            if not item.is_file():
                errors.append("history: round %d missing %s" % (num, item.name))
        if num > 1:
            for name in ("previous_deck.pptx", "previous_build_report.json"):
                if not (folder / name).is_file():
                    errors.append("history: round %d missing %s" % (num, name))
        if not deck.is_file() or not report.is_file():
            prev_hash, prev_keys = None, None
            continue
        deck_hash = fhash(deck)
        try:
            build = load(report)
        except Exception as exc:
            errors.append("history: round %d unreadable build report: %s" % (num, exc))
            build = None
        slides = []
        if isinstance(build, dict):
            if build.get("ok") is not True:
                errors.append("history: round %d build report not ok" % num)
            if build.get("sha256") != deck_hash:
                errors.append("history: round %d build report sha256 mismatch" % num)
            if isinstance(build.get("slides"), list):
                slides = build["slides"]
        if not slides:
            errors.append("history: round %d build report slides missing" % num)
        keys = None
        if spec.is_file():
            try:
                keys, key_error = spec_keys(spec)
            except Exception as exc:
                key_error = "unreadable archived spec: " + str(exc)
            if key_error:
                errors.append("history: round %d %s" % (num, key_error))
        if keys is not None and len(keys) != len(slides):
            errors.append("history: round %d spec pages do not match build slides" % num)
            keys = None
        render = read_render(base / ("render_r%d" % num), "history round %d" % num, errors)
        if render is not None:
            images = render.get("page_images")
            if render.get("deck_sha256") != deck_hash:
                errors.append("history: round %d render deck hash mismatch" % num)
            if render.get("deck_slides") != len(slides):
                errors.append("history: round %d render deck_slides does not match build slides" % num)
            if not isinstance(images, list) or len(images) != len(slides):
                errors.append("history: round %d render page images do not match slides" % num)
            if keys is not None and render.get("page_keys") != keys:
                errors.append("history: round %d render page_keys do not match archived spec" % num)
            if num > 1:
                if render.get("baseline_deck_sha256") != prev_hash:
                    errors.append("history: round %d baseline is not the previous round" % num)
                if keys is not None and prev_keys is not None:
                    current, previous = set(keys), set(prev_keys)
                    added = [key for key in keys if key not in previous]
                    removed = [key for key in prev_keys if key not in current]
                    reordered = ([k for k in keys if k in previous]
                                 != [k for k in prev_keys if k in current])
                    if render.get("added") != added:
                        errors.append("history: round %d added page_keys mismatch" % num)
                    if render.get("removed") != removed:
                        errors.append("history: round %d removed page_keys mismatch" % num)
                    if render.get("reordered") is not reordered:
                        errors.append("history: round %d reordered flag mismatch" % num)
                    comp = render.get("comparison")
                    if not isinstance(comp, list) or len(comp) != len(keys):
                        errors.append("history: round %d comparison must cover every current page" % num)
                    else:
                        added_set, seen = set(added), set()
                        for entry in comp:
                            if not isinstance(entry, dict) or text(entry.get("key")) not in current:
                                errors.append("history: round %d comparison has unknown page_key" % num)
                                break
                            key = text(entry["key"])
                            if key in seen:
                                errors.append("history: round %d duplicate comparison page_key" % num)
                                break
                            seen.add(key)
                            if key in added_set:
                                if entry.get("status") != "added":
                                    errors.append("history: round %d added page lacks added status" % num)
                                    break
                            elif (entry.get("status") != "compared"
                                  or "changed_pixels" not in entry
                                  or entry.get("missing_baseline")
                                  or entry.get("size_mismatch")):
                                errors.append("history: round %d shared page comparison incomplete" % num)
                                break
                        if seen != current:
                            errors.append("history: round %d comparison keys incomplete" % num)
        prev_hash, prev_keys = deck_hash, keys
    last = rounds[nums[-1]] / "deck.pptx"
    if last.is_file() and fhash(last) != fhash(deck_path):
        errors.append("history: final deck is not the last history round")
    return errors, nums


def check_generate(changes_path, entries, history_dir, rounds):
    errors = []
    if not history_dir:
        return ["generate: --history-dir is required to verify change_log spec linkage"]
    base, hbase = Path(changes_path).resolve().parent, Path(history_dir).resolve()
    valid, seen = set(rounds), set()
    for position, entry in enumerate(entries, 1):
        here = "generate change %d" % position
        if not isinstance(entry, dict):
            errors.append(here + ": must be an object")
            continue
        rnd = entry.get("round")
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
            errors.append(here + ": round must be a positive integer")
            continue
        if rnd not in valid:
            errors.append(here + ": round %d is not archived in history" % rnd)
        for field in ("reason", "source", "spec"):
            if not text(entry.get(field)):
                errors.append(here + ": %s is missing" % field)
        raw = text(entry.get("spec"))
        if not raw:
            continue
        expected = hbase / ("generate_r%d" % rnd) / "deck_spec.json"
        if not expected.is_file():
            errors.append(here + ": archived spec missing for round %d" % rnd)
            continue
        path = Path(raw)
        path = path.resolve() if path.is_absolute() else (base / path).resolve()
        if not path.is_file():
            errors.append(here + ": spec not found: " + raw)
        elif fhash(path) != fhash(expected):
            errors.append(here + ": spec does not match generate_r%d/deck_spec.json" % rnd)
        else:
            seen.add(rnd)
    for rnd in sorted(valid):
        if rnd >= 2 and rnd not in seen:
            errors.append("generate round %d requires a change_log entry with round, reason, source and matching spec" % rnd)
    return errors


def check_plan(report, plan_path, base, label, errors):
    plan_path = Path(plan_path).resolve()
    if not inside(base, plan_path):
        errors.append(label + ": plan archive is outside result directory")
        return
    if not plan_path.is_file():
        errors.append(label + ": missing " + plan_path.name)
        return
    try:
        plan = load(plan_path)
    except Exception as exc:
        errors.append(label + ": unreadable JSON: " + str(exc))
        return
    if not isinstance(plan, dict):
        errors.append(label + ": plan must be an object")
        return
    if plan.get("mode") != "local_edit":
        errors.append(label + ": plan mode is not local_edit")
    plan_keys = plan_scope_keys(plan.get("scope"))
    report_keys = plan_scope_keys(report.get("scope"))
    if plan_keys is None:
        errors.append(label + ": invalid plan scope")
        plan_keys = set()
    if report_keys is None:
        errors.append(label + ": invalid edit report scope")
        report_keys = set()
    edits = plan.get("edits")
    changes = report.get("changes")
    if not isinstance(edits, list) or not isinstance(changes, list):
        errors.append(label + ": edits and changes must be lists")
        return
    if len(edits) != len(changes):
        errors.append(label + ": plan edits %d != report changes %d" % (len(edits), len(changes)))
    for index, edit in enumerate(edits, 1):
        here = "%s edit %d" % (label, index)
        change = changes[index - 1] if index <= len(changes) else None
        tg = plan_target(edit)
        if tg is None:
            errors.append(here + ": invalid target")
        elif target_key(tg) not in plan_keys or target_key(tg) not in report_keys:
            errors.append(here + ": target is not authorized by plan/report scope")
        if not isinstance(change, dict):
            errors.append(here + ": matching report change is missing")
            continue
        op = edit.get("op")
        if change.get("op") != op or text(change.get("slide")) != text(edit.get("slide")):
            errors.append(here + ": op or slide differs from edit report")
        if text(change.get("reason")) != text(edit.get("reason")):
            errors.append(here + ": reason differs from edit report")
        if text(change.get("source")) != text(edit.get("source")):
            errors.append(here + ": source differs from edit report")
        if op == "set_text":
            if text(change.get("shape_id")) != text(edit.get("shape_id")):
                errors.append(here + ": shape_id differs from edit report")
            if change.get("after") != edit.get("paragraphs"):
                errors.append(here + ": paragraphs differ from edit report")
        elif op == "set_notes":
            if clean(change.get("after")) != clean(edit.get("text")):
                errors.append(here + ": notes text differs from edit report")
        else:
            errors.append(here + ": unsupported op")


def check_local(history_dir, deck_path, reports):
    errors, deck_path = [], Path(deck_path).resolve()
    base, hbase = deck_path.parent, Path(history_dir).resolve()
    if not inside(base, hbase):
        errors.append("local_edit: history directory is outside result directory")
    if not reports:
        return ["local_edit: no edit reports for render chain"]
    baseline_path = hbase / "baseline_r0.json"
    if not baseline_path.is_file():
        return ["local_edit: missing baseline snapshot " + str(baseline_path)]
    try:
        baseline = load(baseline_path)
    except Exception as exc:
        return ["local_edit: unreadable baseline snapshot: " + str(exc)]
    if not isinstance(baseline, dict) or not text(baseline.get("sha256")):
        return ["local_edit: invalid baseline snapshot"]
    r0 = read_render(base / "render_r0", "local_edit render_r0", errors)
    if r0 is None:
        return errors
    if r0.get("deck_sha256") != baseline.get("sha256"):
        errors.append("local_edit: render_r0 hash does not match baseline_r0 snapshot")
    order = baseline.get("slide_order")
    if isinstance(order, list) and r0.get("deck_slides") != len(order):
        errors.append("local_edit: render_r0 slides do not match baseline snapshot")
    if len(r0.get("page_images") or []) != r0.get("deck_slides"):
        errors.append("local_edit: render_r0 page images do not match slides")
    prev_hash = r0.get("deck_sha256")
    nums = [rnd for rnd, _, _ in reports]
    if sorted(nums) != list(range(1, len(nums) + 1)):
        errors.append("local_edit: edit report rounds must be unique and contiguous from 1")
    for rnd, report, raw in sorted(reports, key=lambda item: item[0]):
        if report.get("before_sha256") != prev_hash:
            errors.append("local_edit round %d: before_sha256 does not match previous render hash" % rnd)
        render = read_render(base / ("render_r%d" % rnd), "local_edit render_r%d" % rnd, errors)
        if render is None:
            prev_hash = None
            continue
        after = report.get("after_sha256")
        if not text(after) or render.get("deck_sha256") != after:
            errors.append("local_edit round %d: render hash does not match apply after_sha256" % rnd)
        slides, images = render.get("deck_slides"), render.get("page_images")
        if not isinstance(images, list) or len(images) != slides:
            errors.append("local_edit round %d: page images do not match slides" % rnd)
        if render.get("added") or render.get("removed"):
            errors.append("local_edit round %d: pages were added or removed" % rnd)
        comp = render.get("comparison")
        if not isinstance(comp, list) or len(comp) != slides:
            errors.append("local_edit round %d: comparison must cover every slide" % rnd)
        else:
            for entry in comp:
                if (not isinstance(entry, dict) or entry.get("status") != "compared"
                        or "changed_pixels" not in entry or entry.get("missing_baseline")
                        or entry.get("size_mismatch")):
                    errors.append("local_edit round %d: incomplete per-page diff" % rnd)
                    break
        prev_hash = render.get("deck_sha256")
    if prev_hash is not None and fhash(deck_path) != prev_hash:
        errors.append("local_edit: final deck hash does not match last render")
    return errors


def check_run_log(path, base, errors):
    path = Path(path)
    path = path.resolve() if path.is_absolute() else (base / path).resolve()
    if not inside(base, path):
        errors.append("run_log must be inside result directory")
        return
    if not path.is_file():
        errors.append("run_log not found: " + str(path))
        return
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except Exception as exc:
        errors.append("run_log unreadable: " + str(exc))
        return
    if not lines:
        errors.append("run_log is empty")
        return
    valid = 0
    for position, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
        except Exception as exc:
            errors.append("run_log line %d is not JSON: %s" % (position, exc))
            continue
        if not isinstance(entry, dict) or not text(entry.get("step")):
            errors.append("run_log line %d lacks a non-empty step" % position)
            continue
        valid += 1
    if valid == 0:
        errors.append("run_log has no valid step entry")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--map", required=True)
    parser.add_argument("--pptx", required=True)
    parser.add_argument("--requirements", required=True)
    parser.add_argument("--recheck", required=True)
    parser.add_argument("--changes", required=True)
    parser.add_argument("--run-log", required=True)
    parser.add_argument("--edit-report", action="append", default=[])
    parser.add_argument("--history-dir")
    parser.add_argument("--out", required=True)
    parser.add_argument("--expect", type=int)
    parser.add_argument("--require-notes", action="store_true")
    args = parser.parse_args()

    errors = []
    binding_ok = numeric_ok = page_gate_ok = True
    pptx_path = Path(args.pptx).resolve()
    data = load(args.map)
    if not isinstance(data, dict):
        errors.append("page_map must be an object")
        data = {}
    pages = data.get("pages")
    case_id = data.get("case_id")
    if not case_id:
        errors.append("page_map.case_id is missing")
    if not isinstance(pages, list) or not pages:
        pages = []
        errors.append("page_map.pages must be a non-empty list")

    req_info, expected, notes_required, mode = check_requirements(args.requirements, case_id, errors)
    if args.expect is not None:
        if args.expect < 1:
            errors.append("--expect must be positive")
        elif expected is not None and args.expect != expected:
            errors.append("--expect disagrees with requirements.page_count")
        elif expected is None:
            expected = args.expect

    prs = Presentation(str(pptx_path))
    deck_slides = list(prs.slides)
    slide_id_set = {str(slide.slide_id) for slide in deck_slides}
    if len(pages) != len(deck_slides):
        errors.append("page_map count %d does not match deck slides %d" % (len(pages), len(deck_slides)))
        page_gate_ok = False
    if expected is not None:
        if len(pages) != expected:
            errors.append("page count %d does not match requirement %d" % (len(pages), expected))
            page_gate_ok = False
        if len(deck_slides) != expected:
            errors.append("deck slides %d does not match requirement %d" % (len(deck_slides), expected))
            page_gate_ok = False

    ids, required_ids = {}, []
    map_base = Path(args.map).resolve().parent
    for index, page in enumerate(pages, 1):
        label = "page %d" % index
        if not isinstance(page, dict):
            errors.append(label + ": page must be an object")
            continue
        if page.get("page") != index:
            errors.append(label + ": page number is not contiguous")
        facts = None
        if index <= len(deck_slides):
            actual_sid = str(deck_slides[index - 1].slide_id)
            stated_sid = text(page.get("slide_id"))
            if not stated_sid:
                errors.append(label + ": slide_id is required")
            elif stated_sid != actual_sid:
                errors.append(label + ": slide_id does not match deck slide " + actual_sid)
            facts = page_facts(deck_slides[index - 1])
            stated_texts = page.get("texts")
            if not isinstance(stated_texts, list) or not all(isinstance(v, str) for v in stated_texts):
                errors.append(label + ": texts must be a string list matching the deck")
                binding_ok = False
            elif stated_texts != facts["texts"]:
                errors.append(label + ": texts do not match deck text frames")
                binding_ok = False
            stated_notes = page.get("notes")
            if not isinstance(stated_notes, str):
                errors.append(label + ": notes must be a string matching the deck")
                binding_ok = False
            elif clean(stated_notes) != facts["notes"]:
                errors.append(label + ": notes do not match deck speaker notes")
                binding_ok = False
            stated_images = page.get("images")
            if not isinstance(stated_images, list) or not all(isinstance(v, str) for v in stated_images):
                errors.append(label + ": images must be a hash list matching the deck")
                binding_ok = False
            elif sorted(stated_images) != sorted(facts["images"]):
                errors.append(label + ": images do not match embedded pictures on the deck slide")
                binding_ok = False
        role = page.get("role")
        if not isinstance(role, str) or not role.strip():
            errors.append(label + ": role is missing")
        evidence = page.get("evidence") or []
        if not isinstance(evidence, list):
            errors.append(label + ": evidence must be a list")
            evidence = []
        has_source = False
        for position, item in enumerate(evidence, 1):
            here = "%s evidence %d" % (label, position)
            if not isinstance(item, dict):
                errors.append(here + ": evidence item must be an object")
                continue
            eid = item.get("id")
            valid_id = False
            if not isinstance(eid, str) or not eid.strip():
                errors.append(here + ": id is required")
            elif eid in ids:
                errors.append(here + ": duplicate evidence id " + eid)
            else:
                ids[eid] = index
                valid_id = True
            kind = item.get("type")
            if kind not in TYPES:
                errors.append(here + ": unknown type")
            if not text(item.get("source")) or not text(item.get("locator")):
                errors.append(here + ": source and locator are required")
            if kind == "text" and not text(item.get("quote")):
                errors.append(here + ": text evidence needs quote")
            if kind in ("number", "table"):
                if kind == "table" and not (item.get("quote") or item.get("cells")):
                    errors.append(here + ": table evidence needs quote or cells")
                    numeric_ok = False
                blocks = facts["texts"] + [facts["notes"]] if facts is not None else None
                for problem in numericgate.validate_numeric(item, blocks):
                    errors.append(here + ": " + problem)
                    numeric_ok = False
            if kind == "figure":
                if not text(item.get("asset")):
                    errors.append(here + ": figure evidence needs asset")
                if not text(item.get("figure_no")):
                    errors.append(here + ": figure evidence needs figure_no as printed")
                if not text(item.get("caption")):
                    errors.append(here + ": figure evidence needs caption")
                asset = item.get("asset")
                if text(asset):
                    asset_path = Path(asset)
                    if not asset_path.is_absolute():
                        asset_path = map_base / asset_path
                    if not asset_path.resolve().is_file():
                        errors.append(here + ": figure asset not found: " + str(asset_path))
                    elif facts is not None:
                        asset_hash = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:20]
                        if asset_hash not in facts["images"]:
                            errors.append(here + ": figure asset is not embedded as a picture on this page")
                if item.get("redrawn") and (not item.get("data_source") or not item.get("binding")):
                    errors.append(here + ": redrawn figure needs data_source and binding")
            if kind in SOURCE_TYPES:
                has_source = True
                if valid_id:
                    required_ids.append(eid)
        if role != "organization":
            if not text(page.get("claim")):
                errors.append(label + ": claim is missing")
            if not has_source:
                errors.append(label + ": claim lacks source evidence beyond template")

    recheck_errors = []
    rc = load(args.recheck)
    rc_map = rc if isinstance(rc, dict) else {}
    entries = rc_map.get("entries")
    if not isinstance(entries, list):
        recheck_errors.append("source_recheck.entries must be a list")
        entries = []
    if str(rc_map.get("case_id") or "") != str(case_id):
        recheck_errors.append("source_recheck.case_id does not match page_map")
    touched, verified = set(), set()
    for position, entry in enumerate(entries, 1):
        here = "recheck entry %d" % position
        if not isinstance(entry, dict):
            recheck_errors.append(here + ": must be an object")
            continue
        eid = entry.get("evidence_id")
        if not text(eid):
            recheck_errors.append(here + ": evidence_id is required")
            continue
        if eid not in ids:
            recheck_errors.append(here + ": evidence_id not in page_map: " + str(eid))
            continue
        if eid in touched:
            recheck_errors.append("duplicate recheck for " + str(eid))
            continue
        touched.add(eid)
        if not text(entry.get("checked_against")):
            recheck_errors.append(here + ": checked_against is missing")
        if not text(entry.get("note")):
            recheck_errors.append(here + ": note is missing")
        page_value = entry.get("page")
        if isinstance(page_value, bool) or not isinstance(page_value, int):
            recheck_errors.append(here + ": page is required and must be an integer")
        elif page_value != ids[eid]:
            recheck_errors.append(here + ": page does not match page_map page %d" % ids[eid])
        result = entry.get("result")
        if result not in RESULTS:
            recheck_errors.append(here + ": result must be match, mismatch or unverified")
            continue
        if result != "match":
            recheck_errors.append(here + " (%s): %s" % (eid, result))
            continue
        verified.add(eid)
    for eid in required_ids:
        if eid not in verified:
            recheck_errors.append("evidence %s: no verified source recheck entry" % eid)
    errors.extend(recheck_errors)

    history = {"required": mode == "generate", "ok": True, "rounds": 0, "round_numbers": []}
    if mode == "generate":
        if not args.history_dir:
            errors.append("generate mode requires --history-dir with per-round render_rN")
            history["ok"] = False
        else:
            history_errors, history_nums = check_history(args.history_dir, pptx_path)
            history["rounds"] = len(history_nums)
            history["round_numbers"] = history_nums
            if history_errors:
                errors.extend(history_errors)
                history["ok"] = False
    elif mode == "local_edit" and not args.history_dir:
        errors.append("local_edit mode requires --history-dir with baseline_r0.json and render chain")
        history["ok"] = False

    change_errors, local_chain_errors = [], []
    cl = load(args.changes)
    cl_map = cl if isinstance(cl, dict) else {}
    centries = cl_map.get("entries")
    if not isinstance(centries, list):
        change_errors.append("change_log.entries must be a list")
        centries = []
    if str(cl_map.get("case_id") or "") != str(case_id):
        change_errors.append("change_log.case_id is required and must match page_map")

    log_sigs, report_sigs = Counter(), Counter()
    parsed_reports = []
    report_paths = [str(Path(raw).resolve()) for raw in args.edit_report]

    if mode == "local_edit":
        for position, entry in enumerate(centries, 1):
            here = "change entry %d" % position
            if not isinstance(entry, dict):
                change_errors.append(here + ": must be an object")
                continue
            missing = False
            rnd = entry.get("round")
            if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
                change_errors.append(here + ": round must be a positive integer")
                missing = True
            for field in ("target", "op", "reason", "source"):
                if not text(entry.get(field)):
                    change_errors.append(here + ": %s is missing" % field)
                    missing = True
            for field in ("before", "after"):
                if field not in entry:
                    change_errors.append(here + ": %s is missing" % field)
                    missing = True
            tg = target(entry.get("target"))
            if tg is None:
                change_errors.append(here + ": invalid target")
                continue
            if tg["slide"] not in slide_id_set:
                change_errors.append(here + ": target.slide is not a slide_id in the deck")
            op = entry.get("op")
            if op not in ("set_text", "set_notes"):
                change_errors.append(here + ": unsupported op")
                continue
            if ((op == "set_text" and tg["field"] != "text")
                    or (op == "set_notes" and tg["field"] != "notes")):
                change_errors.append(here + ": op does not match target field")
                continue
            if missing:
                continue
            log_sigs[canonical([rnd, tg, op, entry.get("reason"), entry.get("source"),
                                entry.get("before"), entry.get("after")])] += 1
        if not centries:
            change_errors.append("local_edit mode requires at least one change entry")
        if not args.edit_report:
            change_errors.append("local_edit mode requires at least one --edit-report")
        for raw in args.edit_report:
            label = "edit report " + str(raw)
            match = re.fullmatch(r"edit_report_r(\d+)\.json", Path(raw).name)
            if not match:
                change_errors.append(label + ": must be named edit_report_r<N>.json")
                continue
            rnd = int(match.group(1))
            if rnd < 1:
                change_errors.append(label + ": round must be positive")
                continue
            try:
                report = load(raw)
            except Exception as exc:
                change_errors.append(label + ": unreadable JSON: " + str(exc))
                continue
            if not isinstance(report, dict):
                change_errors.append(label + ": must be an object")
                continue
            if "round" in report:
                rv = report.get("round")
                if isinstance(rv, bool) or not isinstance(rv, int) or rv != rnd:
                    change_errors.append(label + ": report round does not match file name round")
            parsed_reports.append((rnd, report, raw))
            if report.get("ok") is not True:
                change_errors.append(label + ": ok is not true")
            if report.get("mode") != "local_edit":
                change_errors.append(label + ": mode is not local_edit")
            deck = report.get("deck")
            if not text(deck):
                change_errors.append(label + ": deck is missing")
            elif Path(str(deck)).resolve() != pptx_path:
                change_errors.append(label + ": deck path does not match checked pptx")
            changes = report.get("changes")
            if not isinstance(changes, list) or not changes:
                change_errors.append(label + ": changes must be a non-empty list")
                continue
            for index, change in enumerate(changes, 1):
                sig = report_sig(change, rnd)
                if sig is None:
                    change_errors.append(label + " change %d: malformed change" % index)
                else:
                    if text(change.get("slide")) not in slide_id_set:
                        change_errors.append(label + " change %d: slide is not a slide_id in the deck" % index)
                    report_sigs[sig] += 1
        if args.edit_report and log_sigs != report_sigs:
            for count in (log_sigs - report_sigs).values():
                change_errors.append("change_log has %d entries absent from edit reports" % count)
            for count in (report_sigs - log_sigs).values():
                change_errors.append("edit reports contain %d changes absent from change_log" % count)
        if args.history_dir:
            local_chain_errors = check_local(args.history_dir, pptx_path, parsed_reports)
            base_plan = pptx_path.parent
            hbase = Path(args.history_dir).resolve()
            for rnd, report, raw in parsed_reports:
                if report.get("ok") is True:
                    check_plan(report, hbase / ("edit_plan_r%d.json" % rnd),
                               base_plan, "local_edit round %d plan" % rnd, local_chain_errors)
    elif mode == "generate":
        change_errors.extend(check_generate(args.changes, centries, args.history_dir, history["round_numbers"]))

    errors.extend(change_errors)
    errors.extend(local_chain_errors)

    need_notes = bool(notes_required) or args.require_notes
    notes_gate_ok = True
    if need_notes:
        for index, slide in enumerate(deck_slides, 1):
            frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
            if frame is None or not frame.text.strip():
                errors.append("page %d: speaker notes are empty" % index)
                notes_gate_ok = False

    run_log_errors = []
    check_run_log(args.run_log, pptx_path.parent, run_log_errors)
    errors.extend(run_log_errors)

    report = {
        "kind": "evidence",
        "ok": not errors,
        "case_id": case_id,
        "deck": str(pptx_path),
        "deck_sha256": fhash(pptx_path),
        "page_count": len(pages),
        "deck_slides": len(deck_slides),
        "slide_ids": [str(slide.slide_id) for slide in deck_slides],
        "requirements": req_info,
        "edit_reports": report_paths,
        "gates": {
            "page_count": {"expected": expected, "ok": page_gate_ok},
            "page_binding": {"ok": binding_ok},
            "notes": {"required": need_notes, "ok": notes_gate_ok},
            "numeric_fields": {"ok": numeric_ok},
            "source_recheck": {"ok": not recheck_errors},
            "changes": {"ok": not change_errors},
            "local_render_chain": {"required": mode == "local_edit", "ok": not local_chain_errors},
            "run_log": {"ok": not run_log_errors},
            "history": history,
        },
        "evidence_items": {
            "total": len(ids),
            "required": len(required_ids),
            "verified": sum(1 for eid in required_ids if eid in verified),
        },
        "errors": errors,
        "note": "Checks fields, page binding, exact printed token with matching decimal precision and bounded unit/quantity label, figure embedding, recheck coverage, history, plan archive reconciliation and non-empty run log; not source truth.",
    }
    dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
