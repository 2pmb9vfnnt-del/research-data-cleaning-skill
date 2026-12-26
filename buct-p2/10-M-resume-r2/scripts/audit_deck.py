#!/usr/bin/env python3
"""Read-only offline auditor for template-based academic PPTX decks.

No embedded object is opened or executed. PPTX parsing uses the standard
library; PDF inspection optionally uses PyMuPDF or pypdf. Missing optional
dependencies are reported as not_run, never as pass.
"""

import argparse
import hashlib
import json
import posixpath
import re
import struct
import sys
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
R_ID = "{%s}id" % NS["r"]
R_EMBED = "{%s}embed" % NS["r"]
SCHEMA = "academic-slide-template-adapter/validation-v6"


def lname(el):
    return el.tag.rsplit("}", 1)[-1]


def read_xml(z, part):
    try:
        return ET.fromstring(z.read(part))
    except Exception:
        return None


def part_sha(z, part):
    try:
        return hashlib.sha256(z.read(part)).hexdigest()
    except KeyError:
        return None


def rels_for(z, part):
    d, f = posixpath.split(part)
    rp = posixpath.join(d, "_rels", f + ".rels") if d else "_rels/" + f + ".rels"
    root = read_xml(z, rp)
    out = {}
    if root is None:
        return out
    for rel in list(root):
        if lname(rel) != "Relationship":
            continue
        target = rel.get("Target", "")
        external = rel.get("TargetMode") == "External"
        if external:
            resolved = target
        elif target.startswith("/"):
            resolved = target.lstrip("/")
        else:
            resolved = posixpath.normpath(posixpath.join(d, target))
        out[rel.get("Id")] = {
            "target": resolved,
            "external": external,
            "type": rel.get("Type", ""),
        }
    return out


def first_rel(z, part, suffix):
    for rel in rels_for(z, part).values():
        if not rel["external"] and rel["type"].endswith(suffix):
            return rel["target"]
    return None


def deck_core(z):
    pres = read_xml(z, "ppt/presentation.xml")
    if pres is None:
        raise ValueError("missing ppt/presentation.xml")
    pres_rels = rels_for(z, "ppt/presentation.xml")
    parts, sids = [], []
    lst = pres.find("p:sldIdLst", NS)
    if lst is not None:
        for sid in lst.findall("p:sldId", NS):
            rid = sid.get(R_ID)
            rel = pres_rels.get(rid)
            if rel and not rel["external"]:
                parts.append(rel["target"])
                sids.append({"slide_id": sid.get("id"), "r_id": rid, "part": rel["target"]})
    sz = pres.find("p:sldSz", NS)
    if sz is None:
        cx, cy, defaulted = 9144000, 6858000, True
    else:
        cx, cy, defaulted = int(sz.get("cx")), int(sz.get("cy")), False
    return pres, parts, sids, (cx, cy), defaulted


def shape_name(el):
    for path in (
        "p:nvSpPr/p:cNvPr",
        "p:nvPicPr/p:cNvPr",
        "p:nvGraphicFramePr/p:cNvPr",
        "p:nvGrpSpPr/p:cNvPr",
    ):
        node = el.find(path, NS)
        if node is not None:
            return node.get("name", "")
    return ""


def shape_rect(el):
    for path in ("p:spPr/a:xfrm", "p:xfrm", "p:grpSpPr/a:xfrm"):
        xf = el.find(path, NS)
        if xf is None:
            continue
        off, ext = xf.find("a:off", NS), xf.find("a:ext", NS)
        if off is None or ext is None:
            continue
        try:
            return {
                "x": int(off.get("x")),
                "y": int(off.get("y")),
                "cx": int(ext.get("cx")),
                "cy": int(ext.get("cy")),
            }
        except (TypeError, ValueError):
            return None
    return None


def ph_of(el):
    for path in (
        "p:nvSpPr/p:nvPr",
        "p:nvPicPr/p:nvPr",
        "p:nvGraphicFramePr/p:nvPr",
    ):
        nv = el.find(path, NS)
        if nv is None:
            continue
        ph = nv.find("p:ph", NS)
        if ph is None:
            continue
        raw = ph.get("idx")
        try:
            idx = int(raw) if raw is not None else None
        except ValueError:
            idx = None
        return {"type": ph.get("type", "obj"), "idx": idx}
    return None


def text_of(el):
    return "".join(t.text or "" for t in el.findall(".//a:t", NS))


def src_rect_of(el):
    sr = el.find(".//a:srcRect", NS)
    if sr is None:
        return None
    out = {}
    for key in ("l", "t", "r", "b"):
        try:
            out[key] = int(sr.get(key, "0") or 0)
        except ValueError:
            out[key] = 0
    return out


def auto_shrink(el):
    for body in el.findall(".//a:bodyPr", NS):
        norm = body.find("a:normAutofit", NS)
        if norm is None:
            continue
        raw = norm.get("fontScale")
        if raw is None:
            return 0
        try:
            val = int(raw)
        except ValueError:
            return 0
        if val < 100000:
            return val
    return None


def shape_elements(root):
    if root is None:
        return []
    tree = root.find("p:cSld/p:spTree", NS)
    if tree is None:
        return []
    kinds = ("sp", "pic", "graphicFrame", "cxnSp", "grpSp")
    return [el for el in list(tree) if lname(el) in kinds]


def parse_shapes(root):
    out = []
    for el in shape_elements(root):
        blip = el.find(".//a:blip", NS)
        out.append(
            {
                "kind": lname(el),
                "name": shape_name(el),
                "rect": shape_rect(el),
                "ph": ph_of(el),
                "text": text_of(el),
                "embed": blip.get(R_EMBED) if blip is not None else None,
                "src_rect": src_rect_of(el),
                "auto_shrink": auto_shrink(el),
                "_el": el,
            }
        )
    return out


def collect_ph(root):
    out = []
    for el in shape_elements(root):
        p = ph_of(el)
        if p is not None:
            out.append(
                {
                    "type": p["type"],
                    "idx": p["idx"],
                    "name": shape_name(el),
                    "rect": shape_rect(el),
                }
            )
    return out


def ptype(t):
    return "title" if t in ("title", "ctrTitle") else t


def match_ph(phs, ph):
    """Strict placeholder matching.

    When the slide placeholder carries idx, only a placeholder with the same
    idx is inherited. A same-type placeholder with another idx is a different
    object and must not supply inheritance geometry.
    """
    if ph is None:
        return None
    if ph.get("idx") is not None:
        for p in phs:
            if p.get("idx") == ph["idx"]:
                return p
        return None
    cands = [p for p in phs if ptype(p["type"]) == ptype(ph["type"])]
    for p in cands:
        if p.get("idx") is None:
            return p
    return cands[0] if cands else None


def find_ph_node(root, ph):
    if root is None or ph is None:
        return None
    for el in shape_elements(root):
        p = ph_of(el)
        if p is None:
            continue
        if ph.get("idx") is not None:
            if p.get("idx") == ph["idx"]:
                return el
        elif ptype(p["type"]) == ptype(ph["type"]):
            return el
    return None


def effective_rect(ph, layout_phs, master_phs):
    lp = match_ph(layout_phs, ph)
    if lp is None:
        return None, "fallback"
    if lp.get("rect"):
        return lp["rect"], "layout"
    mp = match_ph(master_phs, lp)
    if mp is not None and mp.get("rect"):
        return mp["rect"], "master"
    return None, "fallback"


def theme_info(z, part):
    root = read_xml(z, part)
    fonts, colors = {}, {}
    if root is not None:
        cs = root.find(".//a:clrScheme", NS)
        if cs is not None:
            for ch in list(cs):
                val = None
                srgb = ch.find("a:srgbClr", NS)
                sysc = ch.find("a:sysClr", NS)
                if srgb is not None:
                    val = srgb.get("val")
                elif sysc is not None:
                    val = sysc.get("lastClr")
                if val and re.fullmatch(r"[0-9A-Fa-f]{6}", val):
                    colors[lname(ch)] = "#" + val.upper()
        fs = root.find(".//a:fontScheme", NS)
        if fs is not None:
            for key in ("majorFont", "minorFont"):
                node = fs.find("a:" + key, NS)
                if node is None:
                    continue
                item = {}
                for tag in ("latin", "ea", "cs"):
                    e = node.find("a:" + tag, NS)
                    if e is not None and e.get("typeface"):
                        item[tag] = e.get("typeface")
                fonts[key] = item
    return {"sha256": part_sha(z, part), "fonts": fonts, "colors": colors}


def package_info(z):
    _, parts, sids, size, defaulted = deck_core(z)
    info = {
        "slide_size_emu": {"cx": size[0], "cy": size[1]},
        "slide_size_defaulted": defaulted,
        "slides": parts,
        "slide_ids": sids,
        "masters": {},
        "layouts": {},
        "themes": {},
    }
    for rel in rels_for(z, "ppt/presentation.xml").values():
        if rel["external"] or not rel["type"].endswith("/slideMaster"):
            continue
        mpart = rel["target"]
        mroot = read_xml(z, mpart)
        if mroot is None:
            continue
        theme = first_rel(z, mpart, "/theme")
        info["masters"][mpart] = {
            "part": mpart,
            "sha256": part_sha(z, mpart),
            "theme": theme,
            "placeholders": collect_ph(mroot),
        }
        if theme:
            info["themes"][theme] = theme_info(z, theme)
        for lr in rels_for(z, mpart).values():
            if lr["external"] or not lr["type"].endswith("/slideLayout"):
                continue
            lpart = lr["target"]
            lroot = read_xml(z, lpart)
            if lroot is None:
                continue
            c = lroot.find("p:cSld", NS)
            name = lroot.get("matchingName") or (c.get("name") if c is not None else None)
            master_rel = first_rel(z, lpart, "/slideMaster")
            info["layouts"][lpart] = {
                "part": lpart,
                "name": name or posixpath.basename(lpart),
                "master": mpart,
                "master_rel": master_rel,
                "forward_ok": master_rel == mpart,
                "sha256": part_sha(z, lpart),
                "placeholders": collect_ph(lroot),
            }
    return info


def allowed_triples(info):
    out = set()
    for lay in info["layouts"].values():
        if not lay.get("forward_ok"):
            continue
        master = info["masters"].get(lay["master"])
        if not master:
            continue
        theme = info["themes"].get(master["theme"])
        if lay["sha256"] and master["sha256"] and theme and theme.get("sha256"):
            out.add((lay["sha256"], master["sha256"], theme["sha256"]))
    return out


def slide_chain(z, slide_part, info):
    lp = first_rel(z, slide_part, "/slideLayout")
    lmeta = info["layouts"].get(lp) if lp else None
    mp = lmeta["master"] if lmeta else None
    mmeta = info["masters"].get(mp) if mp else None
    tp = mmeta["theme"] if mmeta else None
    forward = first_rel(z, lp, "/slideMaster") if lp else None
    theme_meta = info["themes"].get(tp) if tp else None
    return {
        "layout_part": lp,
        "master_part": mp,
        "theme_part": tp,
        "layout_sha256": lmeta["sha256"] if lmeta else None,
        "master_sha256": mmeta["sha256"] if mmeta else None,
        "theme_sha256": theme_meta.get("sha256") if theme_meta else None,
        "layout_master_rel": forward,
        "layout_master_forward": bool(
            lmeta and lmeta.get("forward_ok") and forward == mp
        ),
    }


def notes_body(z, slide_part):
    for rel in rels_for(z, slide_part).values():
        if rel["external"] or not rel["type"].endswith("/notesSlide"):
            continue
        root = read_xml(z, rel["target"])
        if root is None:
            return "", rel["target"]
        for el in shape_elements(root):
            p = ph_of(el)
            if p is not None and ptype(p["type"]) == "body":
                return text_of(el), rel["target"]
        return "", rel["target"]
    return "", None


def image_dims(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return w, h, "png"
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            while i < len(data) and data[i] == 0xFF:
                i += 1
            if i >= len(data):
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > len(data):
                break
            length = int.from_bytes(data[i : i + 2], "big")
            if length < 2 or i + length > len(data):
                break
            if marker in (
                0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
            ) and length >= 7:
                h = int.from_bytes(data[i + 3 : i + 5], "big")
                w = int.from_bytes(data[i + 5 : i + 7], "big")
                return w, h, "jpeg"
            i += length
    return None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_meta(path):
    p = Path(path)
    if not p.exists():
        return {"path": str(p), "exists": False}
    return {
        "path": str(p),
        "exists": True,
        "bytes": p.stat().st_size,
        "sha256": sha256_file(p),
    }


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def as_num(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def pkg_version(name):
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return None


def inspect_pdf(path):
    try:
        import fitz  # type: ignore
    except Exception:
        fitz = None
    if fitz is not None:
        try:
            doc = fitz.open(str(path))
            pages, fonts = [], set()
            for i, page in enumerate(doc):
                pf = set()
                for item in page.get_fonts(full=True):
                    if len(item) > 3 and item[3]:
                        pf.add(str(item[3]))
                fonts.update(pf)
                r = page.rect
                pages.append(
                    {
                        "page": i + 1,
                        "width_pt": round(float(r.width), 3),
                        "height_pt": round(float(r.height), 3),
                        "fonts": sorted(pf),
                    }
                )
            doc.close()
            return {
                "engine": "PyMuPDF",
                "version": pkg_version("PyMuPDF"),
                "pages": pages,
                "fonts": sorted(fonts),
                "error": None,
            }
        except Exception as exc:
            return {
                "engine": "PyMuPDF",
                "version": pkg_version("PyMuPDF"),
                "pages": [],
                "fonts": [],
                "error": str(exc),
            }
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        return {
            "engine": None,
            "version": None,
            "pages": [],
            "fonts": [],
            "error": "neither PyMuPDF nor pypdf is available",
        }
    try:
        reader = PdfReader(str(path))
        pages = []
        for i, page in enumerate(reader.pages):
            box = page.mediabox
            pages.append(
                {
                    "page": i + 1,
                    "width_pt": round(float(box.width), 3),
                    "height_pt": round(float(box.height), 3),
                    "fonts": [],
                }
            )
        return {
            "engine": "pypdf",
            "version": pkg_version("pypdf"),
            "pages": pages,
            "fonts": [],
            "error": None,
        }
    except Exception as exc:
        return {
            "engine": "pypdf",
            "version": pkg_version("pypdf"),
            "pages": [],
            "fonts": [],
            "error": str(exc),
        }


def size_pt(node):
    if node is None:
        return None
    raw = node.get("sz")
    if raw is None:
        return None
    try:
        return int(raw) / 100.0
    except ValueError:
        return None


def list_style_size(el, lvl):
    if el is None:
        return None
    node = el.find("p:txBody/a:lstStyle/a:lvl%dpPr/a:defRPr" % (lvl + 1), NS)
    return size_pt(node)


def txstyle_size(mroot, ph_type, lvl):
    if mroot is None:
        return None
    t = ptype(ph_type)
    if t == "title":
        key = "titleStyle"
    elif t in ("body", "subTitle", "obj", "chart", "tbl", "clipArt", "dgm", "media"):
        key = "bodyStyle"
    else:
        key = "otherStyle"
    node = mroot.find(
        "p:txStyles/p:%s/a:lvl%dpPr/a:defRPr" % (key, lvl + 1), NS
    )
    return size_pt(node)


def default_size(pres_root, lvl):
    if pres_root is None:
        return None
    node = pres_root.find(
        "p:defaultTextStyle/a:lvl%dpPr/a:defRPr" % (lvl + 1), NS
    )
    return size_pt(node)


def effective_runs(el, ph, lroot, mroot, pres_root):
    lnode = find_ph_node(lroot, ph) if ph else None
    mnode = find_ph_node(mroot, ph) if ph else None
    out = []
    for para in el.findall(".//a:p", NS):
        ppr = para.find("a:pPr", NS)
        lvl = 0
        if ppr is not None:
            try:
                lvl = int(ppr.get("lvl", "0") or 0)
            except ValueError:
                lvl = 0
        pdef = size_pt(ppr.find("a:defRPr", NS)) if ppr is not None else None
        for r in para.findall("a:r", NS) + para.findall("a:fld", NS):
            text = "".join(t.text or "" for t in r.findall("a:t", NS))
            if not text.strip():
                continue
            sz = size_pt(r.find("a:rPr", NS))
            src = "run" if sz is not None else None
            if sz is None and pdef is not None:
                sz, src = pdef, "paragraph"
            if sz is None:
                sz = list_style_size(el, lvl)
                if sz is not None:
                    src = "shape_listStyle"
            if sz is None and ph:
                sz = list_style_size(lnode, lvl)
                if sz is not None:
                    src = "layout_placeholder_lstStyle"
            if sz is None and ph:
                sz = list_style_size(mnode, lvl)
                if sz is not None:
                    src = "master_placeholder_lstStyle"
            if sz is None and ph:
                sz = txstyle_size(mroot, ph["type"], lvl)
                if sz is not None:
                    src = "master_txStyles"
            if sz is None:
                sz = default_size(pres_root, lvl)
                if sz is not None:
                    src = "presentation_defaultTextStyle"
            out.append(
                {
                    "size_pt": round(sz, 2) if sz is not None else None,
                    "source": src or "unresolved",
                    "text": text[:80],
                }
            )
    return out


SLIDE_KEYS = {
    "target_slide_count",
    "required_slide_count",
    "slide_count",
    "page_count",
    "target_page_count",
}
DURATION_MIN_KEYS = {
    "duration_min",
    "duration_minutes",
    "target_duration_min",
    "talk_minutes",
    "time_limit_min",
    "presentation_minutes",
}
DURATION_SEC_KEYS = {"duration_sec", "duration_seconds", "time_limit_sec"}


def extract_targets(case):
    slides, durations = [], []

    def walk(x, path):
        if isinstance(x, dict):
            for k, v in x.items():
                p = path + "." + str(k)
                n = as_num(v)
                if k in SLIDE_KEYS and n is not None:
                    slides.append((n, p))
                if k in DURATION_MIN_KEYS and n is not None:
                    durations.append((n, p))
                if k in DURATION_SEC_KEYS and n is not None:
                    durations.append((n / 60.0, p))
                walk(v, p)
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, "%s[%d]" % (path, i))

    walk(case, "$")

    def uniq(vals):
        out = []
        for v, p in vals:
            if not any(abs(v - u) < 1e-6 for u, _ in out):
                out.append((v, p))
        return out

    return uniq(slides), uniq(durations)


def contract_fields(oc):
    if isinstance(oc, dict):
        for key in ("fields", "required_fields", "required", "schema"):
            v = oc.get(key)
            if isinstance(v, dict):
                return list(v)
            if isinstance(v, list):
                out = []
                for x in v:
                    if isinstance(x, str):
                        out.append(x)
                    elif isinstance(x, dict) and isinstance(x.get("name"), str):
                        out.append(x["name"])
                return out
        return [
            k for k in oc if k not in ("description", "notes", "version", "schema")
        ]
    if isinstance(oc, list):
        out = []
        for x in oc:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, dict) and isinstance(x.get("name"), str):
                out.append(x["name"])
        return out
    return []


def finish(report, report_path, exit_code):
    counts = {"pass": 0, "fail": 0, "warn": 0, "not_run": 0}
    for item in report.get("checks", []):
        if item.get("status") in counts:
            counts[item["status"]] += 1
    if counts["fail"]:
        status = "fail"
    elif counts["not_run"]:
        status = "pass_with_gaps"
    else:
        status = "pass"
    report["summary"] = {
        "status": status,
        "exit_code": exit_code,
        "counts": counts,
        "scope": "mechanical checks only; visual and scientific review remain separate",
    }
    write_json(report_path, report)
    return exit_code


def inv_payload(z, path):
    info = package_info(z)
    slides = []
    for i, part in enumerate(info["slides"], 1):
        root = read_xml(z, part)
        object_ids = []
        if root is not None:
            for c in root.findall(".//p:cNvPr", NS):
                object_ids.append({"id": c.get("id"), "name": c.get("name")})
        ntext, npart = notes_body(z, part)
        sid = (
            info["slide_ids"][i - 1]["slide_id"]
            if i - 1 < len(info["slide_ids"])
            else None
        )
        slides.append(
            {
                "slide_index": i,
                "slide_id": sid,
                "part": part,
                "object_ids": object_ids,
                "notes_part": npart,
                "has_notes_body": bool(ntext.strip()),
                "chain": slide_chain(z, part, info),
            }
        )
    return {
        "schema": SCHEMA,
        "kind": "inventory",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "input": file_meta(path),
        "slide_size_emu": info["slide_size_emu"],
        "slide_size_defaulted": info["slide_size_defaulted"],
        "slide_count": len(info["slides"]),
        "slides": slides,
        "masters": [info["masters"][k] for k in sorted(info["masters"])],
        "layouts": [info["layouts"][k] for k in sorted(info["layouts"])],
        "themes": info["themes"],
    }


def run_inventory(args):
    target = Path(args.template)
    if not target.exists():
        print("inventory input does not exist: %s" % target, file=sys.stderr)
        return 2
    try:
        with zipfile.ZipFile(target) as z:
            out = inv_payload(z, target)
        if args.starting_deck:
            sp = Path(args.starting_deck)
            if not sp.exists():
                print("starting deck does not exist: %s" % sp, file=sys.stderr)
                return 2
            with zipfile.ZipFile(sp) as z:
                out["starting_deck"] = inv_payload(z, sp)
        write_json(args.output, out)
        return 0
    except Exception as exc:
        print("inventory failed: %s" % exc, file=sys.stderr)
        return 2


def run_audit(args):
    checks, slides, pictures = [], [], []
    report = {
        "schema": SCHEMA,
        "kind": "audit",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "inputs": {},
        "fixed_constraints": {},
        "deck_sha256": None,
        "bindings": {},
        "checks": checks,
        "slides": slides,
        "pictures": pictures,
        "limits": [
            "Mechanical checks do not certify scientific correctness or visual quality.",
            "Rendered-page review is required for overflow, hierarchy, and legibility.",
            "Inheritance requires matching layout/models? See checks: layout, master and theme hashes must match a reference chain and the layout must point back to that master.",
            "Placeholders with idx are matched only by the same idx; same-type copies with another idx are not inheritance.",
            "Inherited font sizes are resolved through OOXML style layers; unresolved runs are not treated as passing.",
            "Speaker notes are read only from notes-slide body placeholders.",
        ],
    }

    def add(cid, status, message, **extra):
        item = {"id": cid, "status": status, "message": message}
        item.update(extra)
        checks.append(item)

    for label, value in (
        ("template", args.template),
        ("starting_deck", args.starting_deck),
        ("deck", args.deck),
        ("plan", args.plan),
        ("evidence", args.evidence),
        ("run_record", args.run_record),
        ("result", args.result),
        ("case", args.case),
        ("pdf", args.pdf),
    ):
        if value:
            report["inputs"][label] = file_meta(value)

    loaded = {}
    for label, path, cid in (
        ("plan", args.plan, "plan_file"),
        ("evidence", args.evidence, "evidence_file"),
        ("run_record", args.run_record, "run_record_file"),
    ):
        p = Path(path)
        if not p.exists():
            add(cid, "fail", "%s file is missing" % label, path=str(p))
            continue
        try:
            loaded[label] = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            add(cid + "_parse", "fail", "%s JSON cannot be parsed: %s" % (label, exc))
    plan = loaded.get("plan")
    evidence = loaded.get("evidence")
    rr = loaded.get("run_record")

    case_obj = None
    if args.case:
        cp = Path(args.case)
        if cp.exists():
            try:
                case_obj = json.loads(cp.read_text(encoding="utf-8"))
            except Exception as exc:
                add("case_parse", "fail", "case JSON cannot be parsed: %s" % exc)
        else:
            add("case_file", "fail", "case file is missing", path=str(cp))

    fixed = {
        "slide_count": None,
        "duration_min": None,
        "slide_count_source": [],
        "duration_min_source": [],
        "issues": [],
    }
    sl_vals, du_vals = extract_targets(case_obj) if case_obj is not None else ([], [])
    if len(sl_vals) > 1:
        fixed["issues"].append("conflicting slide counts in case: %s" % sl_vals)
    elif len(sl_vals) == 1:
        v, p = sl_vals[0]
        n = int(round(v))
        if abs(v - n) > 1e-6:
            fixed["issues"].append("slide count is not an integer")
        else:
            fixed["slide_count"] = n
            fixed["slide_count_source"].append(p)
    if len(du_vals) > 1:
        fixed["issues"].append("conflicting durations in case: %s" % du_vals)
    elif len(du_vals) == 1:
        fixed["duration_min"] = du_vals[0][0]
        fixed["duration_min_source"].append(du_vals[0][1])

    if args.target_slides is not None:
        v = float(args.target_slides)
        n = int(round(v))
        if abs(v - n) > 1e-9:
            fixed["issues"].append("--target-slides must be an integer")
        elif fixed["slide_count"] is None:
            fixed["slide_count"] = n
            fixed["slide_count_source"].append("cli")
        elif fixed["slide_count"] != n:
            fixed["issues"].append("--target-slides conflicts with case")
    if args.duration_min is not None:
        v = float(args.duration_min)
        if fixed["duration_min"] is None:
            fixed["duration_min"] = v
            fixed["duration_min_source"].append("cli")
        elif abs(fixed["duration_min"] - v) > 1e-6:
            fixed["issues"].append("--duration-min conflicts with case")

    missing_targets = []
    if fixed["slide_count"] is None:
        missing_targets.append("slide_count")
    if fixed["duration_min"] is None:
        missing_targets.append("duration_min")
    if fixed["issues"]:
        add(
            "fixed_constraints",
            "fail",
            "frozen target page/time constraints are conflicting or invalid",
            details=fixed,
        )
    elif missing_targets:
        add(
            "fixed_constraints",
            "not_run",
            "frozen target page/time constraints were not found; missing targets cannot pass",
            missing=missing_targets,
            details=fixed,
        )
    else:
        add(
            "fixed_constraints",
            "pass",
            "frozen page count and duration were resolved",
            slide_count=fixed["slide_count"],
            duration_min=fixed["duration_min"],
            sources={
                "slides": fixed["slide_count_source"],
                "duration": fixed["duration_min_source"],
            },
        )
    report["fixed_constraints"] = fixed

    template, deck = Path(args.template), Path(args.deck)
    if not template.exists() or not deck.exists():
        add("inputs", "fail", "template or deck file is missing")
        return finish(report, args.report, 2)

    deck_sha = sha256_file(deck)
    report["deck_sha256"] = deck_sha
    allowed = set()
    try:
        with zipfile.ZipFile(template) as tz:
            tinfo = package_info(tz)
            allowed |= allowed_triples(tinfo)
            report["references"] = {
                "template": {
                    "masters": len(tinfo["masters"]),
                    "layouts": len(tinfo["layouts"]),
                    "themes": len(tinfo["themes"]),
                }
            }
    except Exception as exc:
        add("template_parse", "fail", "template cannot be read: %s" % exc)
        return finish(report, args.report, 2)

    start_info = None
    if args.starting_deck:
        sp = Path(args.starting_deck)
        if not sp.exists():
            add("starting_deck_file", "fail", "starting deck is missing")
        else:
            try:
                with zipfile.ZipFile(sp) as sz:
                    start_info = package_info(sz)
                    allowed |= allowed_triples(start_info)
            except Exception as exc:
                add("starting_deck_parse", "fail", "starting deck cannot be read: %s" % exc)

    constraints = plan.get("constraints", {}) if isinstance(plan, dict) else {}
    if not isinstance(constraints, dict):
        constraints = {}
    min_font = as_num(constraints.get("min_font_pt"))
    if min_font is None and isinstance(plan, dict):
        min_font = as_num(plan.get("min_font_pt"))
    min_dpi = as_num(constraints.get("min_effective_dpi"))
    if min_dpi is None and isinstance(plan, dict):
        min_dpi = as_num(plan.get("min_effective_dpi"))
    dpi_heuristic = min_dpi is None
    if min_dpi is None:
        min_dpi = 150.0
    aspect_tol, bound_tol = 0.01, 12700
    pdf_sha, render_hashes = None, {}

    try:
        with zipfile.ZipFile(deck) as z:
            dinfo = package_info(z)
            pres_root = read_xml(z, "ppt/presentation.xml")
            parts = dinfo["slides"]
            n_slides = len(parts)
            size = (dinfo["slide_size_emu"]["cx"], dinfo["slide_size_emu"]["cy"])
            if dinfo["slide_size_defaulted"]:
                add("slide_size", "warn", "sldSz missing; OOXML fallback size used")
            if n_slides == 0:
                add("slide_count", "fail", "deck contains no slides")

            bad_chain, forward_bad, missing_ph, outside, zero_size = [], [], [], [], []
            shrink, small_fonts, missing_notes, missing_media = [], [], [], []
            distorted, low_dpi, unknown_dims, groups = [], [], [], []
            inherited_ph_total, ph_total = 0, 0
            requested_fonts, used_layouts = set(), set()
            geo_totals = {"slide": 0, "layout": 0, "master": 0, "fallback": 0}
            inherited_runs, unresolved_runs = 0, 0

            for page_no, slide_part in enumerate(parts, 1):
                sroot = read_xml(z, slide_part)
                if sroot is None:
                    add("slide_parse", "fail", "slide XML missing", pages=[page_no])
                    continue
                for node in sroot.findall(".//a:latin", NS) + sroot.findall(".//a:ea", NS):
                    tf = node.get("typeface")
                    if tf:
                        requested_fonts.add(tf)

                slide_rel = rels_for(z, slide_part)
                chain = slide_chain(z, slide_part, dinfo)
                triple = (chain["layout_sha256"], chain["master_sha256"], chain["theme_sha256"])
                chain_ok = (
                    all(x is not None for x in triple)
                    and triple in allowed
                    and chain["layout_master_forward"]
                )
                if not chain_ok:
                    bad_chain.append({"page": page_no, **chain})
                if not chain["layout_master_forward"]:
                    forward_bad.append(
                        {
                            "page": page_no,
                            "layout": chain["layout_part"],
                            "expected_master": chain["master_part"],
                            "actual_master_rel": chain["layout_master_rel"],
                        }
                    )
                lmeta = dinfo["layouts"].get(chain["layout_part"]) if chain["layout_part"] else None
                mmeta = dinfo["masters"].get(chain["master_part"]) if chain["master_part"] else None
                used_layouts.add(chain["layout_part"])
                layout_phs = lmeta["placeholders"] if lmeta else []
                master_phs = mmeta["placeholders"] if mmeta else []
                lroot = read_xml(z, chain["layout_part"]) if chain["layout_part"] else None
                mroot = read_xml(z, chain["master_part"]) if chain["master_part"] else None
                shapes = parse_shapes(sroot)

                ph_count, inh_count = 0, 0
                slide_geo = {"slide": 0, "layout": 0, "master": 0, "fallback": 0}
                slide_inherited_runs, slide_unresolved = 0, 0
                for sh in shapes:
                    rect = sh["rect"]
                    src = "slide" if rect is not None else None
                    if sh["ph"] is not None:
                        ph_count += 1
                        ph_total += 1
                        if match_ph(layout_phs, sh["ph"]) is not None:
                            inh_count += 1
                            inherited_ph_total += 1
                        if rect is None:
                            rect, src = effective_rect(sh["ph"], layout_phs, master_phs)
                        if src is None:
                            src = "fallback"
                        slide_geo[src] = slide_geo.get(src, 0) + 1
                        geo_totals[src] = geo_totals.get(src, 0) + 1
                        if rect is None:
                            missing_ph.append(
                                {"page": page_no, "shape": sh["name"], "type": sh["ph"]["type"]}
                            )
                    if rect is not None:
                        x, y, cx, cy = rect["x"], rect["y"], rect["cx"], rect["cy"]
                        if cx <= 0 or cy <= 0:
                            zero_size.append({"page": page_no, "shape": sh["name"]})
                        if (
                            x < -bound_tol
                            or y < -bound_tol
                            or x + cx > size[0] + bound_tol
                            or y + cy > size[1] + bound_tol
                        ):
                            outside.append(
                                {"page": page_no, "shape": sh["name"], "rect": rect}
                            )
                    if sh["auto_shrink"] is not None:
                        shrink.append(
                            {
                                "page": page_no,
                                "shape": sh["name"],
                                "font_scale": sh["auto_shrink"],
                            }
                        )
                    if sh["text"].strip():
                        runs = effective_runs(
                            sh["_el"], sh["ph"], lroot, mroot, pres_root
                        )
                        flagged = False
                        for run in runs:
                            if run["source"] == "unresolved":
                                unresolved_runs += 1
                                slide_unresolved += 1
                            elif not run["source"].startswith(("run", "paragraph")):
                                inherited_runs += 1
                                slide_inherited_runs += 1
                            if (
                                min_font is not None
                                and run["size_pt"] is not None
                                and run["size_pt"] < min_font - 0.01
                                and not flagged
                            ):
                                small_fonts.append(
                                    {
                                        "page": page_no,
                                        "shape": sh["name"],
                                        "pt": run["size_pt"],
                                        "source": run["source"],
                                    }
                                )
                                flagged = True
                    if sh["kind"] == "grpSp":
                        groups.append({"page": page_no, "shape": sh["name"]})
                    if sh["kind"] == "pic":
                        embed = sh["embed"]
                        if not embed or embed not in slide_rel:
                            missing_media.append(
                                {
                                    "page": page_no,
                                    "shape": sh["name"],
                                    "reason": "missing relationship",
                                }
                            )
                            continue
                        media_part = slide_rel[embed]["target"]
                        try:
                            data = z.read(media_part)
                        except KeyError:
                            missing_media.append(
                                {
                                    "page": page_no,
                                    "shape": sh["name"],
                                    "media": media_part,
                                    "reason": "media part absent",
                                }
                            )
                            continue
                        dims = image_dims(data)
                        if dims is None:
                            unknown_dims.append({"page": page_no, "media": media_part})
                            continue
                        wp, hp, fmt = dims
                        rec = {
                            "page": page_no,
                            "shape": sh["name"],
                            "media": media_part,
                            "format": fmt,
                            "pixels": [wp, hp],
                        }
                        if rect is None or rect["cx"] <= 0 or rect["cy"] <= 0:
                            rec["reason"] = "no frame geometry"
                            pictures.append(rec)
                            continue
                        crop = sh["src_rect"] or {"l": 0, "t": 0, "r": 0, "b": 0}
                        vis_w = 1.0 - (crop["l"] + crop["r"]) / 100000.0
                        vis_h = 1.0 - (crop["t"] + crop["b"]) / 100000.0
                        if vis_w <= 0 or vis_h <= 0 or wp <= 0 or hp <= 0:
                            distorted.append(
                                {
                                    "page": page_no,
                                    "shape": sh["name"],
                                    "reason": "invalid crop or pixels",
                                }
                            )
                            continue
                        media_ratio = (wp * vis_w) / (hp * vis_h)
                        frame_ratio = rect["cx"] / rect["cy"]
                        ratio_diff = abs(media_ratio / frame_ratio - 1.0)
                        dpi_x = (wp * vis_w) / (rect["cx"] / 914400.0)
                        dpi_y = (hp * vis_h) / (rect["cy"] / 914400.0)
                        rec.update(
                            {
                                "visible_pixels": [
                                    round(wp * vis_w, 2),
                                    round(hp * vis_h, 2),
                                ],
                                "frame_emu": rect,
                                "aspect_ratio_diff": round(ratio_diff, 5),
                                "effective_dpi": [round(dpi_x, 1), round(dpi_y, 1)],
                            }
                        )
                        pictures.append(rec)
                        if ratio_diff > aspect_tol:
                            distorted.append(
                                {
                                    "page": page_no,
                                    "shape": sh["name"],
                                    "ratio_diff": round(ratio_diff, 4),
                                }
                            )
                        if min(dpi_x, dpi_y) < min_dpi:
                            low_dpi.append(
                                {
                                    "page": page_no,
                                    "shape": sh["name"],
                                    "dpi": [round(dpi_x, 1), round(dpi_y, 1)],
                                }
                            )

                ntext, npart = notes_body(z, slide_part)
                if not ntext.strip():
                    missing_notes.append(page_no)
                slides.append(
                    {
                        "slide_index": page_no,
                        "part": slide_part,
                        "layout": chain["layout_part"],
                        "layout_name": lmeta["name"] if lmeta else None,
                        "chain": chain,
                        "layout_inherited": chain_ok,
                        "placeholder_count": ph_count,
                        "inherited_placeholder_count": inh_count,
                        "geometry_sources": slide_geo,
                        "notes_part": npart,
                        "notes_present": bool(ntext.strip()),
                        "inherited_font_run_count": slide_inherited_runs,
                        "unresolved_font_run_count": slide_unresolved,
                    }
                )

            add(
                "template_inheritance",
                "fail" if bad_chain else "pass",
                "each slide chain slide->layout->master->theme must resolve and match a reference chain by part hash",
                pages=[x["page"] for x in bad_chain],
                issues=bad_chain[:30],
            )
            add(
                "layout_master_forward",
                "fail" if forward_bad else "pass",
                "each slide layout must resolve /slideMaster to the master of its reference chain",
                issues=forward_bad[:30],
            )
            add(
                "placeholder_geometry",
                "fail" if missing_ph else "pass",
                "placeholder geometry uses slide explicit rect first, then same-idx layout, then same-idx master",
                issues=missing_ph[:30],
                source_counts=geo_totals,
            )
            if inherited_ph_total == 0:
                add(
                    "native_placeholders",
                    "warn",
                    "no slide placeholder matches a layout placeholder by idx/type rules",
                    placeholder_total=ph_total,
                )
            else:
                add(
                    "native_placeholders",
                    "pass",
                    "native placeholders inherited from the deck's actual layouts",
                    count=inherited_ph_total,
                    placeholder_total=ph_total,
                )
            add(
                "shape_bounds",
                "fail" if outside else "pass",
                "shapes must remain inside the slide area using effective geometry",
                issues=outside[:30],
            )
            add(
                "zero_size_shapes",
                "warn" if zero_size else "pass",
                "zero-size shapes cannot carry readable content",
                issues=zero_size[:30],
            )
            add(
                "auto_shrink_disabled",
                "fail" if shrink else "pass",
                "automatic text shrink must not be used to hide overflow",
                issues=shrink[:30],
            )
            if min_font is None:
                add(
                    "font_size_floor",
                    "warn",
                    "no min_font_pt supplied; explicit and inherited sizes were recorded only",
                )
            else:
                add(
                    "font_size_floor",
                    "fail" if small_fonts else "pass",
                    "explicit and inherited text sizes must meet the stated minimum",
                    threshold_pt=min_font,
                    issues=small_fonts[:30],
                )
            if unresolved_runs:
                add(
                    "font_size_inheritance",
                    "warn",
                    "some text runs could not resolve an effective font size",
                    unresolved_runs=unresolved_runs,
                    inherited_runs=inherited_runs,
                )
            else:
                add(
                    "font_size_inheritance",
                    "pass",
                    "all text runs resolved through run, paragraph, list style, placeholder, master or default style",
                    inherited_runs=inherited_runs,
                )
            add(
                "speaker_notes",
                "fail" if missing_notes else "pass",
                "every slide must have non-empty notes body placeholder text",
                pages=missing_notes,
            )
            add(
                "image_integrity",
                "fail" if missing_media else "pass",
                "embedded image relationships and media parts must exist",
                issues=missing_media[:30],
            )
            add(
                "image_aspect_ratio",
                "fail" if distorted else "pass",
                "image frame aspect must match media (including crop)",
                issues=distorted[:30],
            )
            add(
                "image_effective_dpi",
                "warn" if low_dpi else "pass",
                "low effective DPI is a legibility warning, not a visual pass",
                threshold="heuristic 150" if dpi_heuristic else min_dpi,
                issues=low_dpi[:30],
            )
            add(
                "image_dimensions",
                "warn" if unknown_dims else "pass",
                "unrecognized image formats cannot be aspect-checked",
                issues=unknown_dims[:30],
            )
            if groups:
                add(
                    "grouped_shapes",
                    "warn",
                    "grouped child shapes were not individually bounds-checked",
                    issues=groups[:30],
                )
            else:
                add("grouped_shapes", "pass", "no grouped shapes detected")
            add(
                "text_overflow_visual",
                "not_run",
                "overflow, line breaks, and legibility require rendered-page review",
            )
            add(
                "font_resolution",
                "not_run",
                "compare requested theme/run fonts with the actual font environment",
            )
            add(
                "whole_deck_consistency",
                "warn",
                "script checks layout and bounds; footer, page numbers, hierarchy, and spacing require manual review",
            )
            add(
                "visual_parity",
                "not_run",
                "compare independent PPTX and PDF renders when two paths exist",
            )
            report["requested_fonts"] = sorted(requested_fonts)
            report["slide_count"] = n_slides

            if isinstance(plan, dict) and isinstance(plan.get("slides"), list):
                pslides = plan["slides"]
                pidx, missing_duration, bad_duration = [], [], []
                total, structure_issues = 0.0, []
                for pos, item in enumerate(pslides, 1):
                    if not isinstance(item, dict):
                        structure_issues.append("slide plan item %d is not an object" % pos)
                        continue
                    try:
                        pidx.append(int(item.get("slide_index")))
                    except (TypeError, ValueError):
                        pass
                    dur = as_num(item.get("duration_sec"))
                    if dur is None:
                        dur = as_num(item.get("seconds"))
                    if dur is None:
                        missing_duration.append(item.get("slide_index"))
                    elif dur <= 0:
                        bad_duration.append(item.get("slide_index"))
                    else:
                        total += dur
                issues = list(structure_issues)
                if pidx != list(range(1, len(pslides) + 1)):
                    issues.append("slide_index sequence must match the plan entries")
                if missing_duration:
                    issues.append("missing duration_sec/seconds")
                if bad_duration:
                    issues.append("non-positive duration")
                if fixed["slide_count"] is not None:
                    if len(pslides) != fixed["slide_count"]:
                        issues.append(
                            "plan slide count %d != target %d"
                            % (len(pslides), fixed["slide_count"])
                        )
                    if n_slides != fixed["slide_count"]:
                        issues.append(
                            "deck slide count %d != target %d"
                            % (n_slides, fixed["slide_count"])
                        )
                if (
                    fixed["duration_min"] is not None
                    and total > fixed["duration_min"] * 60.0 + 0.5
                ):
                    issues.append(
                        "planned duration %.2fs exceeds target %.2f min"
                        % (total, fixed["duration_min"])
                    )
                if issues:
                    add(
                        "plan_constraints",
                        "fail",
                        "plan page count and every slide duration must satisfy frozen constraints",
                        issues=issues,
                        planned_seconds=round(total, 2),
                        target_slides=fixed["slide_count"],
                        target_duration_min=fixed["duration_min"],
                        missing_duration=missing_duration[:20],
                        bad_duration=bad_duration[:20],
                    )
                elif fixed["slide_count"] is None or fixed["duration_min"] is None:
                    add(
                        "plan_constraints",
                        "not_run",
                        "target page count or duration is missing; constraints cannot pass",
                        planned_seconds=round(total, 2),
                        target_slides=fixed["slide_count"],
                        target_duration_min=fixed["duration_min"],
                    )
                else:
                    add(
                        "plan_constraints",
                        "pass",
                        "plan and deck satisfy frozen page count and duration",
                        planned_seconds=round(total, 2),
                        target_slides=fixed["slide_count"],
                        target_duration_min=fixed["duration_min"],
                    )
            elif plan is None:
                add("plan_constraints", "not_run", "plan unavailable")
            else:
                add("plan_constraints", "fail", "plan.slides must be a list")

            if evidence is not None:
                entries = evidence.get("slides") if isinstance(evidence, dict) else evidence
                issues, by_slide = [], {}
                if not isinstance(entries, list):
                    issues.append("evidence must provide a slides list")
                else:
                    for item in entries:
                        if not isinstance(item, dict):
                            issues.append("non-object evidence entry")
                            continue
                        try:
                            idx = int(item.get("slide_index"))
                        except (TypeError, ValueError):
                            issues.append("invalid slide_index")
                            continue
                        if idx in by_slide:
                            issues.append("duplicate slide_index %s" % idx)
                        by_slide[idx] = item
                    for i in range(1, n_slides + 1):
                        item = by_slide.get(i)
                        if item is None:
                            issues.append("missing evidence for slide %s" % i)
                            continue
                        if not str(item.get("claim", "")).strip():
                            issues.append("slide %s: empty claim" % i)
                        ev = item.get("evidence")
                        if not isinstance(ev, list) or not ev:
                            issues.append("slide %s: evidence must be non-empty" % i)
                        else:
                            for e in ev:
                                if not isinstance(e, dict):
                                    issues.append("slide %s: evidence item is not object" % i)
                                    continue
                                for key in ("evidence_id", "source", "locator"):
                                    if not str(e.get(key, "")).strip():
                                        issues.append(
                                            "slide %s: missing evidence.%s" % (i, key)
                                        )
                        for key in ("assets", "figure_refs", "unresolved"):
                            if not isinstance(item.get(key), list):
                                issues.append("slide %s: %s must be a list" % (i, key))
                        if not str(item.get("notes_source", "")).strip():
                            issues.append("slide %s: missing notes_source" % i)
                    extra = sorted(set(by_slide) - set(range(1, n_slides + 1)))
                    if extra:
                        issues.append("extra slide_index values: %s" % extra)
                add(
                    "evidence_map",
                    "fail" if issues else "pass",
                    "each slide must have a claim, located evidence, assets, figure refs, notes source and unresolved list",
                    issues=issues[:40],
                )
            else:
                add("evidence_map", "not_run", "evidence map unavailable")

            if args.result:
                rp = Path(args.result)
                if not rp.exists():
                    add("result_contract", "fail", "result.json is missing", path=str(rp))
                else:
                    try:
                        res = json.loads(rp.read_text(encoding="utf-8"))
                    except Exception as exc:
                        add("result_contract", "fail", "result.json cannot be parsed: %s" % exc)
                        res = None
                    if res is not None:
                        issues, notes = [], []
                        if not isinstance(res, dict):
                            issues.append("result.json must be an object")
                        else:
                            cid = case_obj.get("case_id") if isinstance(case_obj, dict) else None
                            if not str(res.get("case_id", "")).strip():
                                issues.append("result.json missing case_id")
                            elif cid and res.get("case_id") != cid:
                                issues.append("result.json case_id does not match case.json")
                            elif not cid:
                                notes.append("case_id could not be verified from case.json")
                            keys = contract_fields(
                                case_obj.get("output_contract")
                                if isinstance(case_obj, dict)
                                else None
                            )
                            missing = [k for k in keys if k not in res]
                            if missing:
                                issues.append(
                                    "result.json misses output_contract fields: %s" % missing
                                )
                            if not keys:
                                notes.append("output_contract fields are not enumerable")
                        status = "fail" if issues else ("warn" if notes else "pass")
                        add(
                            "result_contract",
                            status,
                            "result.json must retain case_id and enumerable output_contract fields",
                            issues=issues,
                            notes=notes,
                        )
            else:
                add("result_contract", "not_run", "no result.json supplied for audit")

            if args.pdf:
                pdf_path = Path(args.pdf)
                if not pdf_path.exists():
                    add("pdf_file", "fail", "PDF file is missing", path=str(pdf_path))
                else:
                    pdf_sha = sha256_file(pdf_path)
                    pinfo = inspect_pdf(pdf_path)
                    report["pdf"] = pinfo
                    if pinfo.get("engine"):
                        add(
                            "pdf_engine",
                            "pass",
                            "PDF parser available",
                            engine=pinfo["engine"],
                            version=pinfo.get("version"),
                        )
                    else:
                        add("pdf_engine", "not_run", "PDF parser unavailable")
                    if pinfo.get("error"):
                        add(
                            "pdf_parse",
                            "not_run",
                            "PDF parser unavailable or failed: %s" % pinfo["error"],
                        )
                    elif not pinfo.get("pages"):
                        add("pdf_pages", "not_run", "PDF has no readable pages")
                    else:
                        if len(pinfo["pages"]) == n_slides:
                            add(
                                "pdf_page_count",
                                "pass",
                                "PDF page count matches PPTX",
                                count=n_slides,
                            )
                        else:
                            add(
                                "pdf_page_count",
                                "fail",
                                "PDF page count differs from PPTX",
                                pdf=len(pinfo["pages"]),
                                pptx=n_slides,
                            )
                        pt_w, pt_h = size[0] / 12700.0, size[1] / 12700.0
                        bad_sizes = [
                            pg["page"]
                            for pg in pinfo["pages"]
                            if abs(pg["width_pt"] - pt_w) > 1.0
                            or abs(pg["height_pt"] - pt_h) > 1.0
                        ]
                        add(
                            "pdf_page_size",
                            "fail" if bad_sizes else "pass",
                            "PDF page size must match PPTX within 1 pt implementation tolerance",
                            pages=bad_sizes,
                            pptx_pt=[round(pt_w, 2), round(pt_h, 2)],
                        )
                        add(
                            "pdf_font_parity",
                            "not_run",
                            "font names were listed, but substitution versus the PPTX was not independently compared",
                        )
            else:
                add("pdf", "not_run", "no PDF file supplied for audit")

            if args.render_dir:
                rd = Path(args.render_dir)
                if not rd.is_dir():
                    add("render_directory", "fail", "render directory is missing", path=str(rd))
                else:
                    found, extras = {}, []
                    for p in sorted(rd.iterdir()):
                        if not p.is_file():
                            continue
                        m = re.fullmatch(r"slide-(\d+)\.png", p.name)
                        if m:
                            found[int(m.group(1))] = p
                        elif p.suffix.lower() == ".png":
                            extras.append(p.name)
                    missing = [i for i in range(1, n_slides + 1) if i not in found]
                    bad, dims = [], {}
                    for i in range(1, n_slides + 1):
                        p = found.get(i)
                        if p is None:
                            continue
                        data = p.read_bytes()
                        render_hashes[i] = hashlib.sha256(data).hexdigest()
                        if len(data) < 100:
                            bad.append([i, "too_small"])
                        else:
                            d = image_dims(data)
                            if d is None:
                                bad.append([i, "unreadable_png"])
                            else:
                                dims[i] = d
                    add(
                        "render_pages",
                        "fail" if missing or bad else "pass",
                        "each slide must have a non-empty slide-NNN.png render",
                        missing=missing,
                        issues=bad,
                        render_count=len(found),
                        extra=extras,
                    )
                    bad_ratio = [
                        i
                        for i, d in dims.items()
                        if d[1] > 0
                        and abs((d[0] / d[1]) / (size[0] / size[1]) - 1.0) > 0.02
                    ]
                    if bad_ratio:
                        add(
                            "render_aspect_ratio",
                            "warn",
                            "render aspect ratio differs from slide size",
                            pages=bad_ratio,
                        )
                    else:
                        add(
                            "render_aspect_ratio",
                            "pass",
                            "rendered PNG aspects match slide size",
                        )
            else:
                add("render_pages", "not_run", "no render directory supplied for audit")

            if start_info is not None:
                shared = sorted(set(used_layouts) & set(start_info["layouts"]))
                report["starting_deck"] = {
                    "slide_count": len(start_info["slides"]),
                    "slide_ids": start_info["slide_ids"],
                    "shared_layouts": shared,
                }
                add(
                    "starting_deck_provenance",
                    "warn",
                    "starting deck recorded; shared layout names/parts do not prove edit provenance",
                    starting_slides=len(start_info["slides"]),
                    starting_slide_ids=start_info["slide_ids"],
                    shared_layout_count=len(shared),
                )
            else:
                add(
                    "starting_deck_provenance",
                    "not_run",
                    "no starting deck supplied",
                )

            binding_issues = []
            ev_sha = evidence.get("deck_sha256") if isinstance(evidence, dict) else None
            if ev_sha != deck_sha:
                binding_issues.append("evidence-map.json deck_sha256 missing or stale")
            if not isinstance(rr, dict):
                binding_issues.append("run-record.json is missing or not an object")
            else:
                if rr.get("deck_sha256") != deck_sha:
                    binding_issues.append("run-record.json deck_sha256 missing or stale")
                exports = rr.get("exports") if isinstance(rr.get("exports"), dict) else {}
                if args.pdf:
                    pdfb = exports.get("pdf") if isinstance(exports.get("pdf"), dict) else {}
                    if not pdf_sha or pdfb.get("sha256") != pdf_sha:
                        binding_issues.append(
                            "PDF export hash is not bound to the final deck run"
                        )
                if args.render_dir:
                    rlist = exports.get("renders")
                    if not isinstance(rlist, list):
                        binding_issues.append("run-record exports.renders must be a list")
                    else:
                        rmap = {}
                        for item in rlist:
                            if not isinstance(item, dict):
                                continue
                            try:
                                page = int(item.get("page"))
                            except (TypeError, ValueError):
                                continue
                            rmap[page] = item.get("sha256")
                        for i in range(1, n_slides + 1):
                            if rmap.get(i) != render_hashes.get(i):
                                binding_issues.append(
                                    "render hash missing or stale for slide %s" % i
                                )
                                break
            add(
                "hash_binding",
                "fail" if binding_issues else "pass",
                "evidence map, run record, PDF and renders must bind to the same final PPTX SHA-256",
                issues=binding_issues,
            )
            report["bindings"] = {
                "deck_sha256": deck_sha,
                "evidence_deck_sha256": ev_sha,
                "run_record_deck_sha256": rr.get("deck_sha256") if isinstance(rr, dict) else None,
                "pdf_sha256": pdf_sha,
                "render_sha256": {str(k): v for k, v in sorted(render_hashes.items())},
            }

            return finish(
                report,
                args.report,
                1 if any(c["status"] == "fail" for c in checks) else 0,
            )
    except zipfile.BadZipFile as exc:
        add("deck_parse", "fail", "deck is not a valid OOXML package: %s" % exc)
        return finish(report, args.report, 2)
    except Exception as exc:
        add("audit_failure", "fail", "audit failed unexpectedly: %s" % exc)
        return finish(report, args.report, 2)


def main():
    parser = argparse.ArgumentParser(
        description="Read-only offline auditor for template-based academic PPTX decks"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("inventory", help="inventory template/deck structure")
    inv.add_argument("--template", required=True)
    inv.add_argument("--starting-deck")
    inv.add_argument("--output", required=True)

    aud = sub.add_parser("audit", help="audit final deck and optional exports")
    aud.add_argument("--case", default="/input/case.json")
    aud.add_argument("--target-slides", type=float)
    aud.add_argument("--duration-min", type=float)
    aud.add_argument("--template", required=True)
    aud.add_argument("--starting-deck")
    aud.add_argument("--deck", required=True)
    aud.add_argument("--plan", required=True)
    aud.add_argument("--evidence", required=True)
    aud.add_argument("--run-record", required=True)
    aud.add_argument("--result")
    aud.add_argument("--pdf")
    aud.add_argument("--render-dir")
    aud.add_argument("--report", required=True)

    args = parser.parse_args()
    if args.command == "inventory":
        return run_inventory(args)
    return run_audit(args)


if __name__ == "__main__":
    sys.exit(main())
