#!/usr/bin/env python3
"""Read-only PPTX audit; geometry/overlap findings require visual review."""
import argparse, hashlib, json, posixpath, re, struct, sys, zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

SCHEMA_VERSION = "1.2"
NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
RID, REMBED = "{" + NS["r"] + "}id", "{" + NS["r"] + "}embed"
SHAPES = {NS["p"] + x for x in ("sp", "pic", "graphicFrame", "grpSp", "cxnSp")}
TP = ("ppt/theme/", "ppt/slideMasters/", "ppt/slideLayouts/")
IN = 914400.0


def add(rep, b, code, where, msg, **kw):
    d = {"code": code, "where": where, "message": msg}
    d.update(kw)
    rep[b].append(d)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def write(p, o):
    q = Path(p)
    q.parent.mkdir(parents=True, exist_ok=True)
    q.write_text(json.dumps(o, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def norm(s):
    return re.sub(r"[\W_]+", "", str(s or ""), flags=re.UNICODE).lower()


def sq(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def lkey(v):
    m = re.search(r"(\d+)(?:\.xml)?$", str(v or ""))
    return m.group(1) if m else str(v or "")


def block_counter(blocks):
    return Counter(sq(b) for b in blocks if sq(b))


def canonical_xml(data):
    def walk(e):
        txt = e.text or ""
        if not txt.strip():
            txt = ""
        elif not e.tag.endswith("}t"):
            txt = txt.strip()
        return (e.tag, tuple(sorted(e.attrib.items())), txt, tuple(walk(c) for c in e))
    return walk(ET.fromstring(data))


def canon_hash(data):
    return sha(repr(canonical_xml(data)).encode("utf-8"))


def rels_for(z, part, names):
    d, b = posixpath.split(part)
    rp = posixpath.join(d, "_rels", b + ".rels")
    if rp not in names:
        return {}
    out = {}
    for r in ET.fromstring(z.read(rp)):
        out[r.get("Id")] = {"type": r.get("Type", ""), "target": r.get("Target", ""), "mode": r.get("TargetMode", "")}
    return out


def resolve(part, target):
    return target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(part), target))


def read_presentation(z, names):
    part = "ppt/presentation.xml"
    root = ET.fromstring(z.read(part))
    rels = rels_for(z, part, names)
    order = []
    for el in root.findall("./p:sldIdLst/p:sldId", NS):
        rid = el.get(RID)
        if rid not in rels:
            raise ValueError("slide relationship missing: " + str(rid))
        order.append(resolve(part, rels[rid]["target"]))
    sz = root.find("./p:sldSz", NS)
    if sz is None:
        raise ValueError("presentation.xml has no p:sldSz")
    return order, (int(sz.get("cx")), int(sz.get("cy")))


def layout_for(z, part, names):
    for rel in rels_for(z, part, names).values():
        if rel["type"].endswith("/slideLayout"):
            return resolve(part, rel["target"])
    return None


def notes_for(z, part, names):
    for rel in rels_for(z, part, names).values():
        if rel["type"].endswith("/notesSlide"):
            return resolve(part, rel["target"])
    return None


def notes_text(z, part):
    root = ET.fromstring(z.read(part))
    body = []
    for sp in root.findall(".//p:sp", NS):
        ph = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and ph.get("type") == "body":
            body.extend(t.text or "" for t in sp.findall(".//a:t", NS))
    if not body:
        body = [t.text or "" for t in root.findall(".//a:t", NS)]
    return " ".join(body).strip()


def bbox(xf):
    off, ext = xf.find("a:off", NS), xf.find("a:ext", NS)
    return None if off is None or ext is None else (int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy")))


def xfrm(el):
    tag = el.tag.split("}")[-1]
    if tag in ("sp", "pic", "cxnSp"):
        return el.find("./p:spPr/a:xfrm", NS)
    if tag == "graphicFrame":
        return el.find("./p:xfrm", NS)
    if tag == "grpSp":
        return el.find("./p:grpSpPr/a:xfrm", NS)
    return None


def ph_of(el):
    for p in ("./p:nvSpPr/p:nvPr/p:ph", "./p:nvPicPr/p:nvPr/p:ph", "./p:nvGraphicFramePr/p:nvPr/p:ph", "./p:nvCxnSpPr/p:nvPr/p:ph"):
        n = el.find(p, NS)
        if n is not None:
            return n
    return None


def layout_map(z, part):
    out = {}
    if not part:
        return out
    for sp in ET.fromstring(z.read(part)).findall(".//p:sp", NS):
        ph, xf = sp.find("./p:nvSpPr/p:nvPr/p:ph", NS), sp.find("./p:spPr/a:xfrm", NS)
        if ph is None or xf is None:
            continue
        bb = bbox(xf)
        if bb:
            idx, typ = ph.get("idx") or "0", ph.get("type") or ""
            out[(typ, idx)] = bb
            out.setdefault(("", idx), bb)
    return out


def collect_shapes(root, lmap):
    recs = []
    tree = root.find("./p:cSld/p:spTree", NS)
    if tree is None:
        return recs

    def walk(el, ox, oy, sx, sy, top):
        if el.tag not in SHAPES:
            return
        tag = el.tag.split("}")[-1]
        ph = ph_of(el)
        if tag == "grpSp":
            xf = xfrm(el)
            bb = bbox(xf) if xf is not None else None
            if not bb:
                for c in el:
                    if c.tag in SHAPES:
                        walk(c, ox, oy, sx, sy, False)
                return
            gx, gy, gw, gh = bb
            co, ce = xf.find("a:chOff", NS), xf.find("a:chExt", NS)
            if co is not None and ce is not None and int(ce.get("cx")) and int(ce.get("cy")):
                chx, chy = int(co.get("x")), int(co.get("y"))
                rx, ry = gw / int(ce.get("cx")), gh / int(ce.get("cy"))
                box = (ox + (gx - chx * rx) * sx, oy + (gy - chy * ry) * sy, gw * sx, gh * sy)
                for c in el:
                    if c.tag in SHAPES:
                        walk(c, box[0], box[1], sx * rx, sy * ry, False)
            else:
                for c in el:
                    if c.tag in SHAPES:
                        walk(c, ox, oy, sx, sy, False)
            return
        xf = xfrm(el)
        geom = None
        if xf is not None:
            bb = bbox(xf)
            if bb:
                geom = (ox + bb[0] * sx, oy + bb[1] * sy, bb[2] * sx, bb[3] * sy)
        elif ph is not None:
            idx, typ = ph.get("idx") or "0", ph.get("type") or ""
            geom = lmap.get((typ, idx)) or lmap.get(("", idx))
        text = "" if tag == "pic" else " ".join(t.text or "" for t in el.findall(".//a:t", NS)).strip()
        fs = None
        for n in el.findall(".//a:normAutofit", NS):
            v = n.get("fontScale")
            if v and v.isdigit():
                fs = int(v) if fs is None else min(fs, int(v))
        rid = None
        if tag == "pic":
            blip = el.find("./p:blipFill/a:blip", NS)
            if blip is not None:
                rid = blip.get(REMBED)
        nv = el.find(".//p:cNvPr", NS)
        if tag == "pic":
            kind = "picture"
        elif tag == "graphicFrame" and el.find(".//a:tbl", NS) is not None:
            kind = "table"
        elif tag == "graphicFrame":
            kind = "graphic"
        else:
            kind = "shape"
        recs.append({"kind": kind, "name": nv.get("name", "") if nv is not None else "",
                     "bbox": geom, "text": text, "font_scale": fs, "pic_rid": rid, "top": top})

    for c in tree:
        if c.tag in SHAPES:
            walk(c, 0, 0, 1, 1, True)
    return recs


def image_size(d):
    if d[:8] == b"\x89PNG\r\n\x1a\n" and len(d) >= 24:
        return struct.unpack(">II", d[16:24])
    if d[:2] == b"\xff\xd8":
        i = 2
        sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
        while i + 3 < len(d):
            if d[i] != 0xFF:
                i += 1
                continue
            m = d[i + 1]
            i += 2
            if m in (0xD8, 0xD9):
                continue
            if m in sof and i + 7 <= len(d):
                h, w = struct.unpack(">HH", d[i + 3:i + 7])
                return (w, h)
            if i + 2 > len(d):
                break
            ln = struct.unpack(">H", d[i:i + 2])[0]
            if ln < 2:
                break
            i += ln
    return None


def image_hashes(z, part, names, recs):
    srels = rels_for(z, part, names)
    out = Counter()
    for r in recs:
        if r["kind"] != "picture":
            continue
        rel = srels.get(r["pic_rid"])
        if not rel or rel["mode"] == "External":
            continue
        media = resolve(part, rel["target"])
        if media in names:
            out[sha(z.read(media))] += 1
    return out


def table_contents(root):
    out = []
    for tbl in root.findall(".//a:tbl", NS):
        rows = []
        for tr in tbl.findall("./a:tr", NS):
            cells = [" ".join(t.text or "" for t in tc.findall(".//a:t", NS)).strip()
                     for tc in tr.findall("./a:tc", NS)]
            rows.append("|".join(cells))
        out.append("\n".join(rows))
    return sorted(out)


def vector_shapes(root):
    out = []

    def has_text(el):
        return any((t.text or "").strip() for t in el.findall(".//a:t", NS))

    def walk(parent):
        for c in parent:
            if c.tag not in SHAPES or c.tag == NS["p"] + "pic":
                continue
            if c.tag == NS["p"] + "graphicFrame":
                if c.find(".//a:tbl", NS) is None:
                    out.append(canon_hash(ET.tostring(c)))
                continue
            if c.tag == NS["p"] + "grpSp":
                walk(c)
            elif not has_text(c):
                out.append(canon_hash(ET.tostring(c)))
    tree = root.find("./p:cSld/p:spTree", NS)
    if tree is not None:
        walk(tree)
    return sorted(out)


def external_targets(z, part, names):
    return sorted(rel["target"] for rel in rels_for(z, part, names).values() if rel["mode"] == "External")


def theme_fonts(z, names):
    out = []
    for n in sorted(names):
        if n.startswith("ppt/theme/") and n.endswith(".xml"):
            try:
                root = ET.fromstring(z.read(n))
            except ET.ParseError:
                continue
            for role in ("majorFont", "minorFont"):
                node = root.find(".//a:" + role + "/a:latin", NS)
                if node is not None:
                    out.append({"part": n, "role": role, "latin": node.get("typeface", "")})
    return out


def make_baseline(tpath, spath):
    with zipfile.ZipFile(tpath) as z:
        names = set(z.namelist())
        _, size = read_presentation(z, names)
        parts = {n: sha(z.read(n)) for n in sorted(names) if n.startswith(TP)}
        base = {"tool": "audit_deck.py", "schema_version": SCHEMA_VERSION,
                "created_from_sha256": sha(Path(tpath).read_bytes()),
                "slide_size": {"cx": size[0], "cy": size[1]}, "parts": parts,
                "part_canon": {n: canon_hash(z.read(n)) for n in parts},
                "allowed_changed_parts": [], "start_slides": []}
    if spath:
        with zipfile.ZipFile(spath) as zs:
            sn = set(zs.namelist())
            order, _ = read_presentation(zs, sn)
            rows = []
            for i, part in enumerate(order, 1):
                root = ET.fromstring(zs.read(part))
                recs = collect_shapes(root, {})
                rows.append({"start_slide_id": str(i), "position": i, "part": part,
                             "sha256": sha(zs.read(part)), "layout": layout_for(zs, part, sn),
                             "text_blocks": [r["text"] for r in recs if r["text"] and r["kind"] != "table"],
                             "images": dict(image_hashes(zs, part, sn, recs)),
                             "tables": sorted({r["name"] for r in recs if r["kind"] == "table"}),
                             "table_contents": table_contents(root),
                             "vector_shapes": vector_shapes(root),
                             "external_objects": external_targets(zs, part, sn)})
            base["start_slides"] = rows
    return base


def check_baseline(rep, z, names, base, size):
    bs = base.get("slide_size") or {}
    if size and (bs.get("cx") != size[0] or bs.get("cy") != size[1]):
        add(rep, "errors", "template_slide_size_changed", "baseline", f"slide size changed: {size}")
    allowed, old = set(base.get("allowed_changed_parts") or []), base.get("parts") or {}
    pc = base.get("part_canon") or {}
    for n, h in old.items():
        if n not in names:
            add(rep, "errors", "template_part_missing", n, "template part from baseline is missing")
            continue
        if sha(z.read(n)) == h:
            continue
        same = False
        try:
            same = pc.get(n) == canon_hash(z.read(n))
        except Exception:
            same = False
        if same:
            add(rep, "info", "template_serialization_only", n, "XML differs only by serialization")
        elif n in allowed:
            add(rep, "visual_review", "allowed_template_change", n, "listed as allowed")
        elif "/theme/" in n or "/slideMasters/" in n:
            add(rep, "errors", "template_theme_or_master_changed", n, "semantic change without recorded authorization")
        else:
            add(rep, "warnings", "template_layout_changed", n, "semantic layout change; review authorization")
    for n in names:
        if n.startswith(TP) and n not in old:
            add(rep, "warnings", "template_part_added", n, "new template part")


def labels_of(slide):
    out = []
    for item in slide.get("source_labels") or []:
        if isinstance(item, dict):
            out.append(str(item.get("text", "")))
        elif isinstance(item, str):
            out.append(item)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for a in ("--deck", "--template", "--start-deck", "--baseline", "--plan", "--constraints", "--report", "--write-baseline"):
        ap.add_argument(a)
    ap.add_argument("--min-dpi", type=float)
    args = ap.parse_args()
    if args.write_baseline:
        try:
            write(args.write_baseline, make_baseline(args.template or args.deck, args.start_deck))
            return 0
        except Exception as exc:
            write(args.report or args.write_baseline, {"errors": [{"code": "baseline_write_failed", "message": str(exc)}]})
            return 2
    if not args.deck or not args.report:
        ap.error("--deck and --report are required for audit")
    rep = {"tool": "audit_deck.py", "schema_version": SCHEMA_VERSION,
           "caveat": "Package/page audit only; edit/move inherited baseline images are exempt before new-asset matching; overlap and bounds need visual review, and passing does not prove scientific correctness.",
           "errors": [], "warnings": [], "info": [], "visual_review": [], "summary": {}}
    try:
        zf = zipfile.ZipFile(args.deck)
    except Exception as exc:
        add(rep, "errors", "open_failed", args.deck, str(exc))
        write(args.report, rep)
        return 2
    with zf as z:
        names = set(z.namelist())
        try:
            order, size = read_presentation(z, names)
        except Exception as exc:
            add(rep, "errors", "presentation_read_failed", args.deck, str(exc))
            write(args.report, rep)
            return 2
        base, plan_slides, cons = None, None, {}
        if args.baseline:
            try:
                base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
                check_baseline(rep, z, names, base, size)
            except Exception as exc:
                add(rep, "errors", "baseline_read_failed", args.baseline, str(exc))
        if args.plan:
            try:
                plan_slides = json.loads(Path(args.plan).read_text(encoding="utf-8")).get("slides")
                if not isinstance(plan_slides, list):
                    raise ValueError("plan.slides must be a list")
            except Exception as exc:
                add(rep, "errors", "plan_read_failed", args.plan, str(exc))
        if args.constraints:
            try:
                cons = json.loads(Path(args.constraints).read_text(encoding="utf-8"))
            except Exception as exc:
                add(rep, "errors", "constraints_read_failed", args.constraints, str(exc))
        dpi_limit = args.min_dpi
        if dpi_limit is None and cons.get("min_effective_dpi") is not None:
            try:
                dpi_limit = float(cons["min_effective_dpi"])
            except Exception:
                add(rep, "errors", "invalid_min_dpi", "constraints", str(cons.get("min_effective_dpi")))
        if dpi_limit is not None and dpi_limit <= 0:
            add(rep, "errors", "invalid_min_dpi", "args", str(dpi_limit))
        W, H = size
        slide_rows = []
        text_total = image_total = notes_total = 0
        base_start = {str(r.get("start_slide_id")): r for r in (base or {}).get("start_slides", []) if isinstance(r, dict)}
        for idx, spath in enumerate(order, 1):
            where = f"slide {idx}"
            try:
                root = ET.fromstring(z.read(spath))
            except Exception as exc:
                add(rep, "errors", "slide_parse_failed", where, str(exc))
                continue
            lpart = layout_for(z, spath, names)
            if not lpart or lpart not in names:
                add(rep, "errors", "layout_missing", where, str(lpart))
                lmap = {}
            else:
                lmap = layout_map(z, lpart)
            recs = collect_shapes(root, lmap)
            blocks = [r["text"] for r in recs if r["text"] and r["kind"] != "table"]
            text = " ".join(r["text"] for r in recs if r["text"])
            native_text = sum(1 for r in recs if r["text"])
            images = [r for r in recs if r["kind"] == "picture"]
            tables = {r["name"] for r in recs if r["kind"] == "table"}
            npart = notes_for(z, spath, names)
            ntext = notes_text(z, npart) if npart and npart in names else ""
            if not npart:
                add(rep, "errors", "notes_missing", where, "slide has no notes relationship")
            elif not ntext:
                add(rep, "errors", "notes_empty", where, "notes slide has no body text")
            if native_text == 0:
                add(rep, "warnings", "no_native_text", where, "no editable native text shape found")
            text_total += native_text
            notes_total += 1 if ntext else 0
            for r in recs:
                bb = r["bbox"]
                if bb and (bb[0] < -12700 or bb[1] < -12700 or bb[0] + bb[2] > W + 12700 or bb[1] + bb[3] > H + 12700):
                    add(rep, "visual_review", "shape_out_of_bounds", where, r["name"], bbox=list(bb))
                if r["font_scale"] is not None and r["font_scale"] < 100000:
                    add(rep, "warnings", "auto_shrink", where, f"{r['name']} fontScale={r['font_scale']}")
            top = [r for r in recs if r["top"] and r["bbox"] and r["kind"] != "graphic"]
            for i in range(len(top)):
                for j in range(i + 1, len(top)):
                    a, b = top[i]["bbox"], top[j]["bbox"]
                    aa, ab = a[2] * a[3], b[2] * b[3]
                    if aa <= 0 or ab <= 0 or aa > 0.5 * W * H or ab > 0.5 * W * H:
                        continue
                    iw = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
                    ih = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
                    if iw * ih and iw * ih / min(aa, ab) > 0.25:
                        add(rep, "visual_review", "overlap_candidate", where, f"{top[i]['name']} vs {top[j]['name']}",
                            overlap_ratio=round(iw * ih / min(aa, ab), 3))
            srels = rels_for(z, spath, names)
            media_counts = Counter()
            for r in images:
                image_total += 1
                rid = r["pic_rid"]
                if not rid or rid not in srels:
                    add(rep, "errors", "image_relationship_missing", where, r["name"])
                    continue
                rel = srels[rid]
                if rel["mode"] == "External":
                    add(rep, "warnings", "external_image", where, rel["target"])
                    continue
                media = resolve(spath, rel["target"])
                if media not in names:
                    add(rep, "errors", "image_media_missing", where, media)
                    continue
                data = z.read(media)
                media_counts[sha(data)] += 1
                px = image_size(data)
                bb = r["bbox"]
                if px and bb and bb[2] > 0 and bb[3] > 0:
                    dpi = min(px[0] / (bb[2] / IN), px[1] / (bb[3] / IN))
                    if dpi_limit and dpi < dpi_limit:
                        add(rep, "errors", "effective_dpi_low", where, f"{media}: {dpi:.1f} dpi < {dpi_limit}")
                elif not px:
                    add(rep, "warnings", "image_pixels_unavailable", where, media)

            exp = plan_slides[idx - 1] if plan_slides is not None and idx <= len(plan_slides) else None
            origin = exp.get("start_origin") if isinstance(exp, dict) else None
            origin_id = None
            if isinstance(origin, dict) and origin.get("start_slide_id") is not None:
                origin_id = str(origin["start_slide_id"])
            action = origin.get("action", "keep") if isinstance(origin, dict) else None
            origin_b = base_start.get(origin_id) if origin_id else None
            is_keep = action == "keep"
            keep_b = origin_b if is_keep else None
            if is_keep and not keep_b:
                add(rep, "errors", "kept_start_baseline_missing", where, str(origin_id))
            elif origin_id and not origin_b:
                add(rep, "errors", "start_baseline_missing", where, origin_id)
            if keep_b:
                pos = keep_b.get("position")
                if pos in (None, ""):
                    add(rep, "errors", "baseline_position_missing", where, "baseline lacks kept start-slide position")
                else:
                    try:
                        if int(pos) != idx:
                            add(rep, "errors", "kept_start_position_changed", where, f"deck position {idx}, baseline position {pos}")
                    except Exception:
                        add(rep, "errors", "baseline_position_invalid", where, str(pos))
                if lkey(keep_b.get("layout")) != lkey(posixpath.basename(lpart or "")):
                    add(rep, "errors", "kept_start_layout_changed", where, str(keep_b.get("layout")))
                bimg = Counter({str(k): int(v) for k, v in (keep_b.get("images") or {}).items()})
                if bimg != media_counts:
                    add(rep, "errors", "kept_start_images_changed", where, "picture media differs from start baseline")
                btables = set(keep_b.get("tables") or [])
                if btables != tables:
                    add(rep, "errors", "kept_start_tables_changed", where, "native tables differ from start baseline")
                if block_counter(keep_b.get("text_blocks", [])) != block_counter(blocks):
                    add(rep, "errors", "kept_start_text_changed", where, "text blocks differ from start baseline")
                for k in ("table_contents", "vector_shapes", "external_objects"):
                    if k not in keep_b:
                        add(rep, "errors", "kept_start_baseline_field_missing", where, k)
                if "table_contents" in keep_b and sorted(keep_b.get("table_contents") or []) != table_contents(root):
                    add(rep, "errors", "kept_start_table_content_changed", where, "native table cell text differs from start baseline")
                if "vector_shapes" in keep_b and sorted(keep_b.get("vector_shapes") or []) != vector_shapes(root):
                    add(rep, "errors", "kept_start_vector_changed", where, "textless vector shape set differs from start baseline")
                if "external_objects" in keep_b and sorted(keep_b.get("external_objects") or []) != external_targets(z, spath, names):
                    add(rep, "errors", "kept_start_external_changed", where, "external relationship target set differs from start baseline")
            if isinstance(exp, dict):
                if not keep_b:
                    if lkey(exp.get("layout_id")) != lkey(posixpath.basename(lpart or "")):
                        add(rep, "errors", "layout_mismatch", where, f"expected layout {exp.get('layout_id')}, actual {lpart}")
                    title = str(exp.get("assertion_title", ""))
                    if norm(title) and norm(title) not in norm(text):
                        add(rep, "errors", "title_missing", where, "assertion_title not found in slide text")
                    for phrase in exp.get("on_slide_text") or []:
                        if norm(phrase) and norm(phrase) not in norm(text):
                            add(rep, "errors", "slide_text_missing", where, str(phrase))
                    for phrase in labels_of(exp):
                        if norm(phrase) and norm(phrase) not in norm(text):
                            add(rep, "errors", "source_label_missing", where, phrase)

                    inherited_imgs, inherited_tables = Counter(), set()
                    if origin_b and action in ("edit", "move"):
                        inherited_imgs = Counter({str(k): int(v) for k, v in (origin_b.get("images") or {}).items()})
                        inherited_tables = set(origin_b.get("tables") or [])
                    residual_imgs = Counter({
                        h: max(c - inherited_imgs.get(h, 0), 0)
                        for h, c in media_counts.items()
                    })

                    declared_imgs, declared_tables = Counter(), set()
                    for asset in exp.get("visual_assets") or []:
                        if not isinstance(asset, dict):
                            continue
                        aid = str(asset.get("asset_id"))
                        otype = asset.get("object_type")
                        if otype == "native_table":
                            name = str(asset.get("shape_name", ""))
                            if not name or name not in tables:
                                add(rep, "errors", "native_table_missing", where, f"{aid}: shape {name!r} not found")
                            else:
                                declared_tables.add(name)
                            if asset.get("asset_sha256"):
                                add(rep, "errors", "native_asset_hash_unexpected", where, f"{aid}: native_table must not have media hash")
                        elif otype == "image":
                            h = asset.get("asset_sha256")
                            if not h:
                                add(rep, "errors", "asset_hash_missing", where, aid)
                            else:
                                declared_imgs[str(h).lower()] += 1
                        else:
                            add(rep, "errors", "asset_object_type_invalid", where, f"{aid}: {otype!r}")
                    for h, c in declared_imgs.items():
                        if residual_imgs[h] < c:
                            add(rep, "errors", "asset_identity_mismatch", where,
                                f"{h}: declared {c}, available new/undeclared {residual_imgs[h]}")
                    for h, c in residual_imgs.items():
                        if c > declared_imgs[h]:
                            add(rep, "errors", "unregistered_image", where,
                                f"{h}: {c - declared_imgs[h]} image(s) not declared in plan")
                    for name in sorted(tables - inherited_tables - declared_tables):
                        add(rep, "errors", "unregistered_native_table", where, f"table {name!r} not declared in plan")
                exp_notes = re.sub(r"\s+", "", str(exp.get("speaker_notes", "")))
                if exp_notes and exp_notes not in re.sub(r"\s+", "", ntext):
                    add(rep, "warnings", "notes_differ_from_plan", where, "embedded notes do not contain planned text")
            slide_rows.append({"slide": idx, "part": spath, "layout": lpart, "records": len(recs),
                               "native_text_shapes": native_text, "images": len(images), "tables": len(tables),
                               "notes_chars": len(ntext)})
        if plan_slides is not None and len(plan_slides) != len(order):
            add(rep, "errors", "slide_count_mismatch", "deck", f"plan has {len(plan_slides)} slides, deck has {len(order)}")
        if plan_slides is not None:
            origins = {str(s.get("start_origin").get("start_slide_id")) for s in plan_slides
                       if isinstance(s, dict) and isinstance(s.get("start_origin"), dict)
                       and s["start_origin"].get("start_slide_id") is not None}
            for r in cons.get("required_start_slides") or []:
                rid = str(r.get("start_slide_id") if isinstance(r, dict) else r)
                if rid not in origins:
                    add(rep, "errors", "required_start_missing", "plan", rid)
        rep["summary"] = {"slide_count": len(order), "slide_size": {"cx": W, "cy": H},
                          "native_text_shapes": text_total, "images": image_total, "slides_with_notes": notes_total,
                          "min_effective_dpi": dpi_limit, "theme_fonts": theme_fonts(z, names),
                          "slides": slide_rows, "ok": not rep["errors"]}
        write(args.report, rep)
        return 1 if rep["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
