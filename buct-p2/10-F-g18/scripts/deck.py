#!/usr/bin/env python3
"""Inspect, build and render an academic deck with lineage and isolated runs."""
import argparse, hashlib, json, platform, shutil, subprocess, sys, tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path
from lxml import etree
from PIL import Image, ImageStat
from pptx import Presentation
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

ELEMENTS = ("paper_story", "page_structure", "figure_refs",
            "narrative_logic", "template_constraints", "export_rendering")
SLIDE_ELEMENTS = ("paper_story", "page_structure", "narrative_logic")
BUILD_NAMES = ("presentation.pptx", "presentation.pdf", "pages", "page_map.json",
               "coverage.json", "contract.json", "validation.json", "changes.jsonl",
               "build_manifest.json", "render_manifest.json", "page_reviews.json",
               "presentation.tmp.pptx")
RENDER_NAMES = ("presentation.pdf", "pages", "render_manifest.json",
                "page_reviews.json", ".presentation.pdf.new", ".pages.new")


def now():
    return datetime.now(timezone.utc).isoformat()


def new_run():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]


def sha_text(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pages_digest(pages_dir, count):
    h = hashlib.sha256()
    for i in range(1, count + 1):
        p = Path(pages_dir) / f"page-{i:02d}.png"
        h.update(f"{i}:{sha_file(p)}\n".encode("utf-8"))
    return h.hexdigest()


def dump(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_json(path, default=None):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def resolve(rel, root):
    p = Path(rel)
    return (p if p.is_absolute() else Path(root) / p).resolve()


def versions():
    out = {"python": platform.python_version(), "platform": platform.platform()}
    for name, mod in (("python-pptx", "pptx"), ("PyMuPDF", "fitz"),
                      ("Pillow", "PIL"), ("lxml", "lxml")):
        try:
            m = __import__(mod)
            out[name] = getattr(m, "__version__", None) or getattr(m, "version", None)
        except Exception:
            out[name] = None
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    out["soffice_path"], out["soffice_version"] = exe, None
    if exe:
        try:
            proc = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
            out["soffice_version"] = (proc.stdout or proc.stderr).strip()[:300]
        except Exception as exc:
            out["soffice_version"] = f"error: {type(exc).__name__}: {exc}"
    return out


def begin(out):
    out.mkdir(parents=True, exist_ok=True)
    run = new_run()
    rd, qd = out / "runs" / run, out / "quarantine" / run
    rd.mkdir(parents=True)
    qd.mkdir(parents=True)
    return run, rd, qd


def isolate(out, names, qd):
    moved = []
    for n in names:
        p = out / n
        if p.exists():
            target = qd / n
            shutil.move(str(p), str(target))
            moved.append({"name": n, "quarantine": str(target)})
    return moved


def append_change(out, event, **kw):
    with open(Path(out) / "changes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now(), "event": event, **kw}, ensure_ascii=False) + "\n")


def find_ph(slide, key):
    hits = [sh for sh in slide.placeholders
            if str(sh.placeholder_format.idx) == str(key) or sh.name == str(key)]
    if len(hits) != 1:
        raise ValueError(f"placeholder {key!r} matched {len(hits)} objects")
    return hits[0]


def geom(sh, layout=None, master=None):
    vals = [sh.left, sh.top, sh.width, sh.height]
    if any(v is None for v in vals) and sh.is_placeholder:
        idx = sh.placeholder_format.idx
        for owner in (layout, master):
            if owner is None:
                continue
            for cand in owner.shapes:
                if cand.is_placeholder and cand.placeholder_format.idx == idx:
                    vals = [cand.left, cand.top, cand.width, cand.height]
                    break
            if all(v is not None for v in vals):
                break
    return [int(v) if v is not None else None for v in vals]


def bbox_pt(vals):
    return [round(v / 12700.0, 2) if v is not None else None for v in vals]


def remove_shape(sh):
    el = sh._element
    el.getparent().remove(el)


def drop_slide(prs, slide):
    lst = prs.slides._sldIdLst
    for el in list(lst):
        if int(el.get("id")) == int(slide.slide_id):
            rid = el.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            lst.remove(el)
            prs.part.drop_rel(rid)
            return
    raise RuntimeError("slide id not found")


def find_layout(prs, name, master_no=None):
    masters = list(prs.slide_masters)
    if master_no is not None:
        masters = [masters[int(master_no) - 1]]
    hits = [lay for m in masters for lay in m.slide_layouts if lay.name == name]
    if len(hits) != 1:
        raise ValueError(f"layout {name!r} matched {len(hits)}; use master or inspect template")
    return hits[0]


def chrome(ph):
    return any(x in str(ph.placeholder_format.type).upper()
               for x in ("DATE", "FOOTER", "SLIDE NUMBER", "SLIDE_NUMBER"))


def title_shape(sh):
    t = str(sh.placeholder_format.type).upper() if sh.is_placeholder else ""
    return "TITLE" in t or sh.name.lower().startswith("title")


def check_ref(r, root):
    if not isinstance(r, dict) or not str(r.get("file", "")).strip():
        raise ValueError("source_ref requires file")
    p = resolve(r["file"], root)
    if not p.is_file():
        raise FileNotFoundError(f"source reference file missing: {p}")
    if r.get("page") is not None and (not isinstance(r["page"], int) or r["page"] < 1):
        raise ValueError(f"invalid page in source_ref: {r}")
    if not str(r.get("locator", "")).strip():
        raise ValueError(f"source_ref requires locator: {r}")


def theme_info(master):
    try:
        root = etree.fromstring(master.part.part_related_by(RT.THEME).blob)
    except Exception:
        return {}
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    out = {}
    fs = root.find(".//a:fontScheme", ns)
    if fs is not None:
        for tag in ("majorFont", "minorFont"):
            n = fs.find("a:" + tag, ns)
            if n is not None:
                out[tag] = {}
                for kind in ("latin", "ea", "cs"):
                    c = n.find("a:" + kind, ns)
                    out[tag][kind] = c.get("typeface") if c is not None else None
    cs = root.find(".//a:clrScheme", ns)
    if cs is not None:
        colors = {}
        for c in cs:
            child = c[0] if len(c) else None
            if child is not None:
                colors[etree.QName(c).localname] = child.get("val") or child.get("lastClr")
        out["colors"] = colors
    return out


def walk_shapes(shapes, prefix="", pid=None):
    for sh in shapes:
        path = f"{prefix}/{sh.name}" if prefix else sh.name
        yield sh, path, pid
        if sh.__class__.__name__ == "GroupShape":
            yield from walk_shapes(sh.shapes, path, sh.shape_id)


def shape_kind(sh):
    cls = sh.__class__.__name__
    if cls == "GroupShape":
        return "group"
    if cls == "GraphicFrame":
        try:
            if sh.has_table:
                return "table"
            if sh.has_chart:
                return "chart"
        except Exception:
            pass
    if cls == "Picture":
        return "picture"
    if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip():
        return "text"
    return cls


def inventory(slide):
    layout, master = slide.slide_layout, slide.slide_layout.slide_master
    rows = []
    for sh, path, pid in walk_shapes(slide.shapes):
        if sh.is_placeholder:
            continue
        txt = sh.text_frame.text[:120] if getattr(sh, "has_text_frame", False) else ""
        rows.append({"shape_id": sh.shape_id, "name": sh.name, "path": path,
                     "parent_id": pid, "kind": shape_kind(sh), "text": txt,
                     "bbox_pt": bbox_pt(geom(sh, layout, master))})
    return rows


def find_id(shapes, sid):
    for sh, _, _ in walk_shapes(shapes):
        if str(sh.shape_id) == str(sid):
            return sh
    return None


def dispose_shapes(slide, cfg, sid, rec):
    inv = inventory(slide)
    by = {str(r["shape_id"]): r for r in inv}
    keep = {str(x) for x in cfg.get("keep_shape_ids", [])}
    dele = {str(x) for x in cfg.get("delete_shape_ids", [])}
    if keep & dele:
        raise ValueError(f"{sid}: shape ids in both keep and delete")
    unknown = (keep | dele) - set(by)
    if unknown:
        raise ValueError(f"{sid}: unknown shape ids {sorted(unknown)}")
    kids = {}
    for r in inv:
        key = str(r["parent_id"]) if r["parent_id"] is not None else "root"
        kids.setdefault(key, []).append(str(r["shape_id"]))

    def mark_deleted(n):
        for ch in kids.get(n, []):
            if ch in keep or ch in dele:
                raise ValueError(f"{sid}: explicit disposition under deleted shape {n}")
            mark_deleted(ch)

    removed, kept = [], []

    def visit(n):
        if n in keep:
            kept.append(n)
            for ch in kids.get(n, []):
                visit(ch)
        elif n in dele:
            removed.append(n)
            mark_deleted(n)
        else:
            raise ValueError(f"{sid}: non-placeholder shape {n} lacks keep/delete disposition")

    for top in kids.get("root", []):
        visit(top)
    for n in removed:
        sh = find_id(slide.shapes, n)
        if sh is None:
            raise RuntimeError(f"{sid}: shape {n} vanished before deletion")
        remove_shape(sh)
        rec("delete_shape", slide=sid, shape_id=n, path=by[n]["path"], kind=by[n]["kind"])
    now_ids = {str(r["shape_id"]) for r in inventory(slide)}
    if now_ids != set(kept):
        raise RuntimeError(f"{sid}: retained shape inventory mismatch")
    for n in kept:
        rec("keep_shape", slide=sid, shape_id=n, path=by[n]["path"], kind=by[n]["kind"])
    return [by[n] for n in kept]


def inspect(args):
    base = Path(args.base).resolve()
    prs = Presentation(str(base))
    data = {"base": str(base), "sha256": sha_file(base), "versions": versions(),
            "slide_size_emu": [prs.slide_width, prs.slide_height],
            "slide_size_pt": bbox_pt([prs.slide_width, prs.slide_height]),
            "masters": [], "existing_slides": []}
    for mi, master in enumerate(prs.slide_masters, 1):
        md = {"index": mi, "part": str(master.part.partname),
              "theme": theme_info(master), "layouts": []}
        for lay in master.slide_layouts:
            md["layouts"].append({
                "name": lay.name, "part": str(lay.part.partname),
                "placeholders": [
                    {"idx": sh.placeholder_format.idx, "type": str(sh.placeholder_format.type),
                     "name": sh.name, "bbox_pt": bbox_pt(geom(sh, lay, master))}
                    for sh in lay.shapes if sh.is_placeholder]})
        data["masters"].append(md)
    for si, slide in enumerate(prs.slides, 1):
        data["existing_slides"].append({
            "index": si, "layout": slide.slide_layout.name,
            "master": list(prs.slide_masters).index(slide.slide_layout.slide_master) + 1,
            "placeholders": [{"idx": sh.placeholder_format.idx, "name": sh.name,
                              "text": sh.text_frame.text if sh.has_text_frame else ""}
                             for sh in slide.placeholders],
            "objects": inventory(slide)})
    dump(args.out, data)
    print(f"wrote {args.out}")


def apply_text(sh, paragraphs, min_font, max_title_chars):
    if not sh.has_text_frame:
        raise ValueError(f"{sh.name}: not a text shape")
    tf = sh.text_frame
    old = tf.text
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    joined = []
    for i, raw in enumerate(paragraphs):
        item = {"text": raw} if isinstance(raw, str) else dict(raw)
        txt = str(item.get("text", ""))
        if not txt.strip():
            raise ValueError(f"{sh.name}: empty paragraph")
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = txt
        p.level = int(item.get("level", 0))
        if p.level < 0 or p.level > 8:
            raise ValueError(f"{sh.name}: invalid level {p.level}")
        if item.get("size_pt") is not None:
            size = float(item["size_pt"])
            if size < min_font:
                raise ValueError(f"{sh.name}: explicit size {size} below min {min_font}")
            for run in p.runs:
                run.font.size = Pt(size)
        joined.append(txt)
    full = "\n".join(joined)
    if max_title_chars and title_shape(sh) and len(full) > int(max_title_chars):
        raise ValueError(f"{sh.name}: title {len(full)} chars exceeds {max_title_chars}")
    return {"before_chars": len(old), "before_sha": sha_text(old)[:16],
            "after_chars": len(full), "after_sha": sha_text(full)[:16],
            "auto_size_after": "NONE"}


def box_emu(cfg):
    b = cfg.get("box_pt")
    if not isinstance(b, list) or len(b) != 4:
        raise ValueError("box_pt must be [left, top, width, height]")
    vals = [float(x) for x in b]
    if vals[2] <= 0 or vals[3] <= 0:
        raise ValueError("box_pt width/height must be positive")
    return [int(round(x * 12700)) for x in vals]


def check_bounds(sh, prs, label, layout, master):
    x, y, w, h = geom(sh, layout, master)
    if w is None or h is None:
        raise ValueError(f"{label}: unresolved geometry")
    tol = 12700
    if x < -tol or y < -tol or x + w > prs.slide_width + tol or y + h > prs.slide_height + tol:
        raise ValueError(f"{label}: object outside slide: {bbox_pt([x, y, w, h])}")


def page_entry(prs, c, slide, retained):
    layout, master = slide.slide_layout, slide.slide_layout.slide_master
    objects = []
    for sh in slide.shapes:
        own = sh._element.find(qn("p:spPr"))
        src = "layout_or_master" if sh.is_placeholder and (
            own is None or own.find(qn("a:xfrm")) is None) else "shape"
        objects.append({"name": sh.name, "type": str(sh.shape_type),
                        "placeholder_idx": sh.placeholder_format.idx if sh.is_placeholder else None,
                        "geometry_pt": bbox_pt(geom(sh, layout, master)),
                        "geometry_source": src,
                        "text": sh.text_frame.text if sh.has_text_frame else ""})
    return {"slide": c["id"], "page_type": c.get("page_type"), "claim": c.get("claim", ""),
            "structural": bool(c.get("structural", False)),
            "source_refs": c.get("source_refs", []), "notes": c.get("notes", ""),
            "master_index": list(prs.slide_masters).index(master) + 1,
            "master_part": str(master.part.partname), "layout": layout.name,
            "layout_part": str(layout.part.partname), "objects": objects,
            "retained_objects": retained}


def build(args):
    out = Path(args.out_dir).resolve()
    run, rd, qd = begin(out)
    moved = isolate(out, BUILD_NAMES, qd)
    changes, completed, current, partial = [], [], None, None
    val = {"run_id": run, "build": {"status": "running", "started_at": now()},
           "render": None, "page_reviews": None,
           "unverified": ["scientific correctness", "visual text overflow and overlap"]}
    man = {"run_id": run, "status": "running", "started_at": now(),
           "quarantine": moved, "completed_slides": []}
    dump(out / "validation.json", val)
    dump(rd / "manifest.json", man)

    def rec(event, **kw):
        changes.append({"ts": now(), "event": event, **kw})

    try:
        plan_path = Path(args.plan).resolve()
        plan = read_json(plan_path)
        if not isinstance(plan, dict) or plan.get("schema_version") != 1:
            raise ValueError("plan unreadable or schema_version is not 1")
        plan_snapshot = rd / "plan.json"
        shutil.copy2(plan_path, plan_snapshot)
        src = Path(args.sources).resolve()
        base = resolve(plan["base_pptx"], src)
        case_path = Path(args.case).resolve()
        case = read_json(case_path)
        if not isinstance(case, dict):
            raise ValueError("case.json must be an object")
        cid = str(case.get("case_id") or plan["case_id"])
        if str(plan["case_id"]) != cid:
            raise ValueError("plan case_id does not match case.json")
        val["case_id"] = man["case_id"] = cid
        rec("start", run_id=run, case_id=cid, quarantine=moved)
        task_refs = plan.get("task_refs")
        if not isinstance(task_refs, dict):
            raise ValueError("plan.task_refs is required")
        for key in ("audience", "duration_min", "expected_slides"):
            if not isinstance(task_refs.get(key), dict):
                raise ValueError(f"plan.task_refs.{key} is required")
            check_ref(task_refs[key], src)
        slides_cfg = plan.get("slides") or []
        if not slides_cfg or len(slides_cfg) != int(plan["expected_slides"]):
            raise ValueError("expected_slides must equal nonempty slides length")
        constraints = plan.get("constraints", {})
        min_font = float(constraints.get("min_font_pt", 12))
        max_title = constraints.get("title_max_chars")
        mode = plan.get("mode")
        if mode not in ("template", "adapt"):
            raise ValueError("mode must be template or adapt")
        contract_ok = "output_contract" in case
        contract = case.get("output_contract")
        if contract_ok:
            dump(out / "contract.json", contract)
        inputs = {"plan": {"path": str(plan_path), "sha256": sha_file(plan_path),
                           "snapshot": "plan.json",
                           "snapshot_sha256": sha_file(plan_snapshot)},
                  "case": {"path": str(case_path), "sha256": sha_file(case_path)},
                  "base_pptx": {"path": str(base), "sha256": sha_file(base)}}
        refs = {}
        for c in slides_cfg:
            for r in c.get("source_refs", []):
                check_ref(r, src)
                p = resolve(r["file"], src)
                refs[str(p)] = sha_file(p)
            for im in c.get("images", []):
                if im.get("source_ref"):
                    check_ref(im["source_ref"], src)
                    p = resolve(im["source_ref"]["file"], src)
                    refs[str(p)] = sha_file(p)
                p = resolve(im["path"], src)
                refs[str(p)] = sha_file(p)
        inputs["sources"] = [{"path": k, "sha256": v} for k, v in sorted(refs.items())]
        tv = versions()
        val["inputs"] = inputs
        val["versions"] = tv
        man["inputs"] = inputs
        man["versions"] = tv
        if contract_ok:
            man["contract_sha256"] = sha_text(
                json.dumps(contract, ensure_ascii=False, sort_keys=True))
        rec("inputs_hashed", files=len(refs) + 3)

        prs = Presentation(str(base))
        out.mkdir(parents=True, exist_ok=True)
        start_slides = list(prs.slides)
        existing = {}
        if mode == "template":
            for s in start_slides:
                drop_slide(prs, s)
            rec("drop_template_slides", count=len(start_slides))
        else:
            used_idx = []
            for c in slides_cfg:
                if c.get("existing_slide") is not None:
                    idx = int(c["existing_slide"])
                    if idx < 1 or idx > len(start_slides) or idx in used_idx:
                        raise ValueError(f"invalid or duplicate existing_slide {idx}")
                    used_idx.append(idx)
                    existing[idx] = start_slides[idx - 1]
            for i, s in enumerate(start_slides, 1):
                if i not in used_idx:
                    drop_slide(prs, s)
                    rec("drop_unreferenced_start_slide", source_index=i)

        ordered, p_map = [], []
        for c in slides_cfg:
            sid = str(c["id"])
            current = sid
            if not str(c.get("page_type", "")).strip():
                raise ValueError(f"{sid}: page_type is required")
            if not str(c.get("claim", "")).strip():
                raise ValueError(f"{sid}: claim is required")
            if not str(c.get("notes", "")).strip():
                raise ValueError(f"{sid}: notes are required")
            retained = []
            if mode == "adapt" and c.get("existing_slide") is not None:
                if c.get("keep_shapes") or c.get("delete_shapes"):
                    raise ValueError(f"{sid}: use keep_shape_ids/delete_shape_ids")
                slide = existing[int(c["existing_slide"])]
                if c.get("layout") and slide.slide_layout.name != c["layout"]:
                    raise ValueError(f"{sid}: adapt cannot change layout; create a new slide")
                if "keep_shape_ids" not in c or "delete_shape_ids" not in c:
                    raise ValueError(f"{sid}: adapt slide requires keep_shape_ids and delete_shape_ids")
                retained = dispose_shapes(slide, c, sid, rec)
            else:
                if not c.get("layout"):
                    raise ValueError(f"{sid}: new slide requires layout")
                lay = find_layout(prs, c["layout"], c.get("master"))
                slide = prs.slides.add_slide(lay)
                rec("add_slide", slide=sid, layout=lay.name)
            ordered.append(slide)
            layout, master = slide.slide_layout, slide.slide_layout.slide_master
            orig_ph = {ph.placeholder_format.idx: ph for ph in slide.placeholders}
            orig_text = {idx: ph.text_frame.text for idx, ph in orig_ph.items()
                         if ph.has_text_frame and ph.text_frame.text.strip()}
            handled = set()
            for key in c.get("delete_placeholders", []):
                ph = find_ph(slide, key)
                idx = ph.placeholder_format.idx
                if idx in handled:
                    raise ValueError(f"{sid}: placeholder used twice: {key}")
                handled.add(idx)
                remove_shape(ph)
                rec("delete_placeholder", slide=sid, placeholder=str(key))
            for t in c.get("texts", []):
                if t.get("placeholder") is not None:
                    sh = find_ph(slide, t["placeholder"])
                    idx = sh.placeholder_format.idx
                    if idx in handled:
                        raise ValueError(f"{sid}: placeholder used twice: {t['placeholder']}")
                    handled.add(idx)
                    kind = "placeholder"
                else:
                    sh = slide.shapes.add_textbox(*box_emu(t))
                    sh.name = f"Fallback text: {sid}"
                    kind = "added_textbox"
                info = apply_text(sh, t["paragraphs"], min_font, max_title)
                rec("replace_text", slide=sid, shape=sh.name, kind=kind, **info)
            for im in c.get("images", []):
                if im.get("fit", "contain") != "contain":
                    raise ValueError(f"{sid}: only fit=contain is supported")
                ipath = resolve(im["path"], src)
                if not ipath.is_file() or ipath.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                    raise ValueError(f"{sid}: image must be existing PNG/JPEG: {ipath}")
                ref = im.get("source_ref")
                check_ref(ref, src)
                with Image.open(ipath) as pil:
                    iw, ih = pil.size
                if im.get("placeholder") is not None:
                    ph = find_ph(slide, im["placeholder"])
                    idx = ph.placeholder_format.idx
                    if idx in handled:
                        raise ValueError(f"{sid}: placeholder used twice: {im['placeholder']}")
                    handled.add(idx)
                    x, y, w, h = geom(ph, layout, master)
                    ph_to_remove = ph
                else:
                    x, y, w, h = box_emu(im)
                    ph_to_remove = None
                if w is None or h is None:
                    raise ValueError(f"{sid}: image container unresolved")
                s = min(w / iw, h / ih)
                nw, nh = int(round(iw * s)), int(round(ih * s))
                nx, ny = int(round(x + (w - nw) / 2)), int(round(y + (h - nh) / 2))
                pic = slide.shapes.add_picture(str(ipath), Emu(nx), Emu(ny), Emu(nw), Emu(nh))
                pic.name = f"Figure: {ref.get('locator', ipath.stem)}"
                pic._element.nvPicPr.cNvPr.set("descr", str(im.get("alt", "")))
                check_bounds(pic, prs, f"{sid}/{pic.name}", layout, master)
                rec("place_image", slide=sid, path=im["path"], fit="contain", source_ref=ref,
                    bbox_pt=bbox_pt([nx, ny, nw, nh]), scale=round(s, 6),
                    placeholder=str(im.get("placeholder")))
                if ph_to_remove is not None:
                    remove_shape(ph_to_remove)
                    rec("replace_picture_placeholder", slide=sid,
                        placeholder=str(im["placeholder"]))
            for idx in orig_text:
                if idx not in handled:
                    raise ValueError(
                        f"{sid}: existing nonempty placeholder {idx} not replaced or deleted")
            for ph in list(slide.placeholders):
                idx = ph.placeholder_format.idx
                if idx in handled or chrome(ph):
                    continue
                if ph.has_text_frame and ph.text_frame.text.strip():
                    raise ValueError(f"{sid}: stale text remains in placeholder {idx}")
                remove_shape(ph)
                rec("remove_empty_placeholder", slide=sid, placeholder=str(idx))
            for sh in slide.shapes:
                if not sh.is_placeholder:
                    check_bounds(sh, prs, f"{sid}/{sh.name}", layout, master)
            if c.get("notes"):
                slide.notes_slide.notes_text_frame.text = str(c["notes"])
                rec("set_notes", slide=sid, chars=len(str(c["notes"])))
            if not c.get("structural") and not c.get("source_refs"):
                raise ValueError(f"{sid}: content slide requires source_refs")
            for r in c.get("source_refs", []):
                check_ref(r, src)
            p_map.append(page_entry(prs, c, slide, retained))
            prs.save(str(rd / "checkpoint.pptx"))
            completed.append(sid)
            dump(rd / "page_map.partial.json", {"status": "partial", "slides": p_map})
            man["completed_slides"] = completed
            dump(rd / "manifest.json", man)
            current = None

        lst = prs.slides._sldIdLst
        by_id = {int(el.get("id")): el for el in lst}
        want = [int(s.slide_id) for s in ordered]
        if set(want) != set(by_id):
            raise RuntimeError("slide set diverged from plan")
        for el in list(lst):
            lst.remove(el)
        for sid in want:
            lst.append(by_id[sid])
        prs.core_properties.title = plan.get("title") or cid
        prs.core_properties.subject = cid
        target, tmp = out / "presentation.pptx", out / "presentation.tmp.pptx"
        prs.save(str(tmp))
        tmp.replace(target)
        if len(Presentation(str(target)).slides) != len(slides_cfg):
            raise RuntimeError("saved slide count mismatch")
        rec("save_pptx", path=str(target), sha256=sha_file(target))

        req_types = list(constraints.get("required_page_types", []))
        found_types = sorted({c.get("page_type") for c in slides_cfg if c.get("page_type")})
        missing_types = sorted(set(req_types) - set(found_types))
        cov = plan.get("coverage") if isinstance(plan.get("coverage"), dict) else {}
        missing_el = [e for e in ELEMENTS if not cov.get(e)]
        slide_ids = {str(c.get("id")) for c in slides_cfg}
        missing_slide_el = [e for e in SLIDE_ELEMENTS if not any(
            str(x) in slide_ids for x in (cov.get(e) if isinstance(cov.get(e), list) else []))]
        coverage = {"required_page_types": req_types, "found_page_types": found_types,
                    "missing_page_types": missing_types,
                    "required_elements": list(ELEMENTS), "missing_elements": missing_el,
                    "slide_evidence_required": list(SLIDE_ELEMENTS),
                    "missing_slide_elements": missing_slide_el,
                    "evidence": {e: cov.get(e) for e in ELEMENTS},
                    "status": "complete" if not missing_types and not missing_el
                    and not missing_slide_el else "incomplete"}
        dump(out / "coverage.json", coverage)
        version_ok = all(tv.get(k) for k in ("python-pptx", "PyMuPDF", "Pillow", "lxml"))
        status = "pass" if not missing_types and not missing_el and not missing_slide_el \
            and contract_ok and version_ok else "incomplete"
        val["build"] = {"status": status, "checked_at": now(), "pptx_reopen": True,
                        "slide_count": len(slides_cfg),
                        "expected_slides": len(slides_cfg),
                        "contract_preserved": contract_ok,
                        "versions_recorded": version_ok,
                        "coverage": coverage["status"]}
        dump(out / "page_map.json", {"case_id": cid, "run_id": run,
                                     "task_refs": task_refs, "slides": p_map})
        man.update({"status": status, "finished_at": now(), "completed_slides": completed,
                    "pptx_sha256": sha_file(target)})
        rec("build_finished", status=status)
        print(f"built {target} status={status}")
        return 0 if status == "pass" else 1
    except Exception as exc:
        val["build"] = {"status": "failed", "checked_at": now(),
                        "error": f"{type(exc).__name__}: {exc}",
                        "completed_slides": completed, "failed_slide": current}
        ck = rd / "checkpoint.pptx"
        if ck.is_file():
            try:
                partial = {"path": str(ck), "slides": len(Presentation(str(ck)).slides)}
            except Exception as pe:
                partial = {"path": str(ck), "error": f"{type(pe).__name__}: {pe}"}
        val["build"]["partial"] = partial
        man.update({"status": "failed", "finished_at": now(), "error": val["build"]["error"],
                    "completed_slides": completed, "failed_slide": current, "partial": partial})
        for n in ("presentation.pptx", "presentation.tmp.pptx", "page_map.json", "coverage.json"):
            p = out / n
            if p.exists():
                p.unlink()
        rec("build_failed", error=val["build"]["error"], failed_slide=current)
        print(val["build"]["error"], file=sys.stderr)
        return 2
    finally:
        dump(rd / "build_manifest.json", man)
        dump(out / "build_manifest.json", man)
        dump(out / "validation.json", val)
        (out / "changes.jsonl").write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in changes),
            encoding="utf-8")


def cleanup_render(out):
    for n in ("presentation.pdf", ".presentation.pdf.new"):
        p = out / n
        if p.is_file():
            p.unlink()
    for n in ("pages", ".pages.new"):
        p = out / n
        if p.is_dir():
            shutil.rmtree(p)


def render(args):
    out = Path(args.out_dir).resolve()
    run, rd, qd = begin(out)
    val = read_json(out / "validation.json", {}) or {}
    moved = isolate(out, RENDER_NAMES, qd)
    result = {"run_id": run, "status": "running", "started_at": now(),
              "quarantine": moved, "versions": versions()}
    val["render"] = {"status": "running", "run_id": run, "started_at": now()}
    dump(out / "validation.json", val)
    dump(rd / "render_manifest.json", result)
    dump(out / "render_manifest.json", result)
    append_change(out, "render_started", run_id=run, quarantine=moved)
    try:
        import fitz
        pptx = Path(args.pptx).resolve()
        if not pptx.is_file():
            raise FileNotFoundError(f"pptx missing: {pptx}")
        result["pptx"], result["pptx_sha256"] = str(pptx), sha_file(pptx)
        if args.page_map:
            result["page_map"] = str(Path(args.page_map).resolve())
        expected = len(Presentation(str(pptx)).slides)
        exe = shutil.which("soffice") or shutil.which("libreoffice")
        if not exe:
            raise RuntimeError("LibreOffice soffice/libreoffice not found")
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            profile = (td / "profile").resolve()
            cmd = [exe, "--headless", "--nologo", "--nodefault", "--nolockcheck",
                   f"-env:UserInstallation={profile.as_uri()}", "--convert-to", "pdf",
                   "--outdir", str(td), str(pptx)]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
            result.update({"command": cmd, "returncode": proc.returncode,
                           "stdout": proc.stdout[-2000:], "stderr": proc.stderr[-2000:]})
            pdf_tmp = td / (pptx.stem + ".pdf")
            if proc.returncode != 0 or not pdf_tmp.is_file():
                raise RuntimeError("LibreOffice did not produce a PDF")
            pdf = rd / "presentation.pdf"
            shutil.copy2(pdf_tmp, pdf)
        doc = fitz.open(str(pdf))
        pages_dir = rd / "pages"
        pages_dir.mkdir(exist_ok=True)
        pinfo, fonts, boundary, blank = [], set(), [], []
        for i, page in enumerate(doc, 1):
            pix = page.get_pixmap(dpi=110, colorspace=fitz.csRGB, alpha=False)
            png = pages_dir / f"page-{i:02d}.png"
            pix.save(str(png))
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            variance = max(ImageStat.Stat(img).var)
            if variance < 0.5:
                blank.append(i)
            page_fonts = sorted({f[3] for f in page.get_fonts(full=True)})
            fonts.update(page_fonts)
            bad = []
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        x0, y0, x1, y1 = span.get("bbox", (0, 0, 0, 0))
                        if (x0 < -0.5 or y0 < -0.5 or x1 > page.rect.width + 0.5
                                or y1 > page.rect.height + 0.5):
                            bad.append({"text": span.get("text", "")[:80],
                                        "bbox": [x0, y0, x1, y1]})
            if bad:
                boundary.append({"page": i, "count": len(bad), "examples": bad[:5]})
            pinfo.append({"page": i, "png": f"pages/page-{i:02d}.png",
                          "text_chars": len(page.get_text("text").strip()),
                          "fonts": page_fonts, "images": len(page.get_images(full=True)),
                          "drawings": len(page.get_drawings()), "blank_pixels": variance < 0.5})
        ok = expected == len(doc) and not blank and not boundary
        result.update({"pptx_slides": expected, "pdf_pages": len(doc),
                       "page_count_match": expected == len(doc), "pages": pinfo,
                       "fonts": sorted(fonts), "blank_pages": blank,
                       "page_boundary_text": boundary, "status": "pass" if ok else "fail"})
        if ok:
            result["pages_sha256"] = pages_digest(pages_dir, len(doc))
            new_pdf, new_pages = out / ".presentation.pdf.new", out / ".pages.new"
            shutil.copy2(pdf, new_pdf)
            shutil.copytree(pages_dir, new_pages)
            new_pdf.replace(out / "presentation.pdf")
            new_pages.rename(out / "pages")
            result["pdf"], result["pages_dir"] = "presentation.pdf", "pages"
        else:
            result["error"] = "render checks failed; artifacts not published"
        result["finished_at"] = now()
        print(f"rendered status={result['status']} run={run}")
        return 0 if ok else 1
    except Exception as exc:
        cleanup_render(out)
        result.update({"status": "fail", "finished_at": now(),
                       "error": f"{type(exc).__name__}: {exc}"})
        print(result["error"], file=sys.stderr)
        return 1
    finally:
        if result.get("status") != "pass" or not (out / "presentation.pdf").is_file():
            if result.get("status") == "pass":
                result["status"] = "fail"
                result["error"] = "published PDF missing at finalization"
            cleanup_render(out)
            result.pop("pages_sha256", None)
        dump(rd / "render_manifest.json", result)
        dump(out / "render_manifest.json", result)
        val = read_json(out / "validation.json", {}) or {}
        val["render"] = {k: result.get(k) for k in (
            "status", "run_id", "started_at", "finished_at", "error", "pdf", "pages_dir",
            "pptx_slides", "pdf_pages", "page_count_match", "fonts", "blank_pages",
            "page_boundary_text", "pages_sha256")}
        val["render_manifest"] = str(out / "render_manifest.json")
        val["unverified"] = sorted(set(val.get("unverified", [])) | {
            "visual text overflow and overlap", "speaker notes in exported PDF",
            "actual font substitution against theme", "scientific correctness"})
        dump(out / "validation.json", val)
        append_change(out, "render_finished", run_id=run, status=result.get("status"),
                      error=result.get("error"))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("inspect")
    p.add_argument("--base", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("build")
    p.add_argument("--plan", required=True)
    p.add_argument("--sources", required=True)
    p.add_argument("--case", required=True)
    p.add_argument("--out-dir", required=True)
    p = sub.add_parser("render")
    p.add_argument("--pptx", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--page-map")
    a = ap.parse_args()
    try:
        if a.cmd == "inspect":
            inspect(a)
            return 0
        if a.cmd == "build":
            return build(a)
        return render(a)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
