#!/usr/bin/env python3
"""Recursive group, figure-provenance and font-closure guard.

Read-only for the deck. It appends checks to validation.json so final_guard.py
and delivery_guard.py block a complete status when group-contained objects or
source/font closures are unverified.
"""

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_deck  # noqa: E402
import final_guard  # noqa: E402
import delivery_guard as dg  # noqa: E402

KINDS = ("sp", "pic", "graphicFrame", "cxnSp", "grpSp")
CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def lname(el):
    return el.tag.rsplit("}", 1)[-1]


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def as_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def plan_value(plan, key, default=None):
    if isinstance(plan, dict):
        c = plan.get("constraints")
        if isinstance(c, dict):
            v = as_num(c.get(key))
            if v is not None:
                return v
        v = as_num(plan.get(key))
        if v is not None:
            return v
    return default


def group_transform(el, parent):
    xfrm = el.find("p:grpSpPr/a:xfrm", audit_deck.NS)
    if xfrm is None:
        return parent, True
    try:
        if int(xfrm.get("rot", "0") or 0) != 0:
            return parent, False
        if str(xfrm.get("flipH", "0")).lower() in ("1", "true"):
            return parent, False
        if str(xfrm.get("flipV", "0")).lower() in ("1", "true"):
            return parent, False
        off = xfrm.find("a:off", audit_deck.NS)
        ext = xfrm.find("a:ext", audit_deck.NS)
        choff = xfrm.find("a:chOff", audit_deck.NS)
        chext = xfrm.find("a:chExt", audit_deck.NS)
        if off is None or ext is None or choff is None or chext is None:
            return parent, False
        x, y = int(off.get("x")), int(off.get("y"))
        cx, cy = int(ext.get("cx")), int(ext.get("cy"))
        chx, chy = int(choff.get("x")), int(choff.get("y"))
        chcx, chcy = int(chext.get("cx")), int(chext.get("cy"))
        if cx <= 0 or cy <= 0 or chcx <= 0 or chcy <= 0:
            return parent, False
    except (TypeError, ValueError):
        return parent, False
    rx, ry = cx / float(chcx), cy / float(chcy)
    psx, ptx, psy, pty = parent
    return (
        psx * rx,
        ptx + psx * (x - chx * rx),
        psy * ry,
        pty + psy * (y - chy * ry),
    ), True


def apply_rect(rect, tr):
    sx, tx, sy, ty = tr
    return {
        "x": int(round(tx + sx * rect["x"])),
        "y": int(round(ty + sy * rect["y"])),
        "cx": int(round(sx * rect["cx"])),
        "cy": int(round(sy * rect["cy"])),
    }


def iter_shapes(root):
    out, errors, groups = [], [], 0
    if root is None:
        return out, groups, errors
    tree = root.find("p:cSld/p:spTree", audit_deck.NS)
    if tree is None:
        return out, groups, errors
    identity = (1.0, 0.0, 1.0, 0.0)

    def walk(container, tr, depth):
        nonlocal groups
        for el in list(container):
            k = lname(el)
            if k not in KINDS:
                continue
            if k == "grpSp":
                children = [c for c in list(el) if lname(c) in KINDS]
                if not children:
                    continue
                groups += 1
                ctr, ok = group_transform(el, tr)
                if not ok:
                    errors.append({"name": audit_deck.shape_name(el), "depth": depth})
                walk(children, ctr, depth + 1)
                continue
            rect = audit_deck.shape_rect(el)
            if rect is not None and tr != identity:
                rect = apply_rect(rect, tr)
            blip = el.find(".//a:blip", audit_deck.NS)
            out.append({
                "kind": k,
                "name": audit_deck.shape_name(el),
                "rect": rect,
                "ph": audit_deck.ph_of(el),
                "text": audit_deck.text_of(el),
                "embed": blip.get(audit_deck.R_EMBED) if blip is not None else None,
                "src_rect": audit_deck.src_rect_of(el),
                "depth": depth,
                "_el": el,
            })

    walk(list(tree), identity, 0)
    return out, groups, errors


def scan_geometry(deck_path, min_dpi):
    issues, pictures, total_groups = [], [], 0
    with zipfile.ZipFile(deck_path) as z:
        _, parts, _, size, _ = audit_deck.deck_core(z)
        for page, part in enumerate(parts, 1):
            root = audit_deck.read_xml(z, part)
            shapes, groups, errors = iter_shapes(root)
            total_groups += groups
            for e in errors:
                issues.append({"page": page, "shape": e["name"], "reason": "group transform cannot be resolved"})
            rels = audit_deck.rels_for(z, part)
            for sh in shapes:
                rect = sh["rect"]
                if rect is None:
                    if sh["depth"] > 0:
                        issues.append({"page": page, "shape": sh["name"], "reason": "grouped shape has no effective geometry"})
                    elif sh["kind"] == "pic":
                        issues.append({"page": page, "shape": sh["name"], "reason": "picture has no frame geometry"})
                    continue
                x, y, cx, cy = rect["x"], rect["y"], rect["cx"], rect["cy"]
                if cx <= 0 or cy <= 0:
                    issues.append({"page": page, "shape": sh["name"], "reason": "zero-size effective geometry"})
                if x < -12700 or y < -12700 or x + cx > size[0] + 12700 or y + cy > size[1] + 12700:
                    issues.append({"page": page, "shape": sh["name"], "reason": "effective geometry leaves slide bounds"})
                if sh["kind"] != "pic":
                    continue
                embed = sh["embed"]
                media, sha = None, None
                if not embed or embed not in rels or rels[embed].get("external"):
                    issues.append({"page": page, "shape": sh["name"], "reason": "picture relationship missing"})
                else:
                    media = rels[embed]["target"]
                    try:
                        data = z.read(media)
                        sha = hashlib.sha256(data).hexdigest()
                    except KeyError:
                        issues.append({"page": page, "shape": sh["name"], "reason": "media part missing"})
                        data = None
                    if data is not None:
                        dims = audit_deck.image_dims(data)
                        if dims is None:
                            issues.append({"page": page, "shape": sh["name"], "reason": "unmeasured or vector image dimensions; aspect/DPI not automatically verified"})
                        elif cx > 0 and cy > 0:
                            wp, hp, _fmt = dims
                            crop = sh["src_rect"] or {"l": 0, "t": 0, "r": 0, "b": 0}
                            vis_w = 1.0 - (crop["l"] + crop["r"]) / 100000.0
                            vis_h = 1.0 - (crop["t"] + crop["b"]) / 100000.0
                            if vis_w <= 0 or vis_h <= 0 or wp <= 0 or hp <= 0:
                                issues.append({"page": page, "shape": sh["name"], "reason": "invalid crop or pixel dimensions"})
                            else:
                                ratio_diff = abs(((wp * vis_w) / (hp * vis_h)) / (cx / float(cy)) - 1.0)
                                dpi = ((wp * vis_w) / (cx / 914400.0), (hp * vis_h) / (cy / 914400.0))
                                if ratio_diff > 0.01:
                                    issues.append({"page": page, "shape": sh["name"], "reason": "image aspect ratio differs from effective frame", "ratio_diff": round(ratio_diff, 4)})
                                if min(dpi) < min_dpi:
                                    issues.append({"page": page, "shape": sh["name"], "reason": "effective DPI below threshold", "dpi": [round(dpi[0], 1), round(dpi[1], 1)]})
                pictures.append({"page": page, "shape": sh["name"], "media": media, "sha256": sha, "depth": sh["depth"]})
    return issues, total_groups, pictures


def node_face(node, script):
    if node is None:
        return None
    e = node.find("a:" + script, audit_deck.NS)
    if e is None:
        return None
    tf = e.get("typeface")
    return tf if tf else None


def shape_def(el, lvl):
    if el is None:
        return None
    return el.find("p:txBody/a:lstStyle/a:lvl%dpPr/a:defRPr" % (lvl + 1), audit_deck.NS)


def tx_def(mroot, ph, lvl):
    if mroot is None or ph is None:
        return None
    t = audit_deck.ptype(ph["type"])
    if t == "title":
        key = "titleStyle"
    elif t in ("body", "subTitle", "obj", "chart", "tbl", "clipArt", "dgm", "media"):
        key = "bodyStyle"
    else:
        key = "otherStyle"
    return mroot.find("p:txStyles/p:%s/a:lvl%dpPr/a:defRPr" % (key, lvl + 1), audit_deck.NS)


def theme_face(theme, role, script):
    fonts = theme.get("fonts") if isinstance(theme, dict) else None
    if not isinstance(fonts, dict):
        return None
    key = "majorFont" if role == "title" else "minorFont"
    item = fonts.get(key) or {}
    return item.get(script) if isinstance(item, dict) else None


def text_fonts(sh, lroot, mroot, pres_root, theme):
    el, ph = sh["_el"], sh["ph"]
    lnode = audit_deck.find_ph_node(lroot, ph) if ph else None
    mnode = audit_deck.find_ph_node(mroot, ph) if ph else None
    role = "title" if ph and audit_deck.ptype(ph["type"]) == "title" else "body"
    out = set()
    for para in el.findall(".//a:p", audit_deck.NS):
        ppr = para.find("a:pPr", audit_deck.NS)
        try:
            lvl = int(ppr.get("lvl", "0") or 0) if ppr is not None else 0
        except ValueError:
            lvl = 0
        pdef = ppr.find("a:defRPr", audit_deck.NS) if ppr is not None else None
        shape_layer = shape_def(el, lvl)
        layout_layer = shape_def(lnode, lvl) if lnode is not None else None
        master_layer = shape_def(mnode, lvl) if mnode is not None else None
        tx_layer = tx_def(mroot, ph, lvl)
        def_node = None
        if pres_root is not None:
            def_node = pres_root.find("p:defaultTextStyle/a:lvl%dpPr/a:defRPr" % (lvl + 1), audit_deck.NS)
        for r in para.findall("a:r", audit_deck.NS) + para.findall("a:fld", audit_deck.NS):
            text = "".join(t.text or "" for t in r.findall("a:t", audit_deck.NS))
            if not text.strip():
                continue
            rpr = r.find("a:rPr", audit_deck.NS)
            layers = [rpr, pdef, shape_layer, layout_layer, master_layer, tx_layer, def_node]
            scripts = []
            if CJK_RE.search(text):
                scripts.append("ea")
            if re.search(r"[A-Za-z0-9]", text) or not scripts:
                scripts.append("latin")
            for script in scripts:
                face = None
                for layer in layers:
                    face = node_face(layer, script)
                    if face:
                        break
                if not face:
                    face = theme_face(theme, role, script)
                if face:
                    out.add(face)
    return out


def scan_fonts(deck_path, min_font):
    issues, used = [], set()
    with zipfile.ZipFile(deck_path) as z:
        info = audit_deck.package_info(z)
        parts = info["slides"]
        pres_root = audit_deck.read_xml(z, "ppt/presentation.xml")
        for page, part in enumerate(parts, 1):
            root = audit_deck.read_xml(z, part)
            chain = audit_deck.slide_chain(z, part, info)
            lroot = audit_deck.read_xml(z, chain["layout_part"]) if chain["layout_part"] else None
            mroot = audit_deck.read_xml(z, chain["master_part"]) if chain["master_part"] else None
            theme = info["themes"].get(chain["theme_part"]) if chain["theme_part"] else None
            shapes, _, _ = iter_shapes(root)
            for sh in shapes:
                if not sh["text"].strip():
                    continue
                runs = audit_deck.effective_runs(sh["_el"], sh["ph"], lroot, mroot, pres_root)
                if min_font is not None:
                    for run in runs:
                        if run["source"] == "unresolved" or run["size_pt"] is None:
                            issues.append({"page": page, "shape": sh["name"], "reason": "font size unresolved", "text": run["text"]})
                        elif run["size_pt"] < min_font - 0.01:
                            issues.append({"page": page, "shape": sh["name"], "reason": "font size below floor", "pt": run["size_pt"], "text": run["text"]})
                used |= text_fonts(sh, lroot, mroot, pres_root, theme)
    return used, issues


def figure_provenance(pictures, semantic_path, evidence_path):
    issues = []
    try:
        sem = load_json(semantic_path)
    except Exception as exc:
        return ["semantic review unreadable: %s" % exc]
    try:
        ev = load_json(evidence_path)
    except Exception as exc:
        return ["evidence map unreadable: %s" % exc]
    sem_by = {}
    for item in sem.get("slides", []) if isinstance(sem, dict) else []:
        if isinstance(item, dict):
            try:
                sem_by[int(item.get("slide_index"))] = item
            except (TypeError, ValueError):
                pass
    ev_by = {}
    ev_slides = ev.get("slides") if isinstance(ev, dict) else []
    for item in ev_slides or []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("slide_index"))
        except (TypeError, ValueError):
            continue
        ev_by[idx] = item.get("figure_refs") if isinstance(item.get("figure_refs"), list) else []
    pics_by = {}
    for pic in pictures:
        pics_by.setdefault(pic["page"], []).append(pic)
    for page, pics in sorted(pics_by.items()):
        entry = sem_by.get(page)
        if entry is None:
            issues.append("slide %d: semantic review entry missing" % page)
            continue
        fas = entry.get("figure_assets") if isinstance(entry.get("figure_assets"), list) else []
        refs = ev_by.get(page, [])
        pic_shas = {str(p.get("sha256")).lower() for p in pics if p.get("sha256")}
        fa_shas = set()
        for fa in fas:
            if not isinstance(fa, dict):
                issues.append("slide %d: figure_assets item is not an object" % page)
                continue
            sha = str(fa.get("media_sha256", "")).lower()
            if sha:
                fa_shas.add(sha)
            if fa.get("inventory_complete") is not True:
                issues.append("slide %d: figure_assets inventory_complete must be true" % page)
            fid = str(fa.get("figure_id", "")).strip()
            sf = str(fa.get("source_file", "")).strip()
            sl = str(fa.get("source_locator", "")).strip()
            if not fid or not sf or not sl:
                issues.append("slide %d: figure_assets needs figure_id, source_file and source_locator" % page)
                continue
            matched = False
            for ref in refs:
                if not isinstance(ref, dict):
                    continue
                ref_sl = str(ref.get("source_locator", ref.get("locator", ""))).strip()
                if (
                    str(ref.get("figure_id", "")).strip() == fid
                    and str(ref.get("source_file", "")).strip() == sf
                    and ref_sl == sl
                ):
                    matched = True
                    break
            if not matched:
                issues.append("slide %d: figure_assets %s is not cross-bound in evidence-map figure_refs" % (page, fid))
        for pic in pics:
            sha = str(pic.get("sha256") or "").lower()
            if not sha:
                issues.append("slide %d: embedded picture %s has no media hash" % (page, pic.get("shape")))
            elif sha not in fa_shas:
                issues.append("slide %d: embedded picture %s lacks figure_assets inventory" % (page, pic.get("shape")))
        for fa_sha in fa_shas:
            if pic_shas and fa_sha not in pic_shas:
                issues.append("slide %d: figure_assets media_sha256 does not match an embedded picture" % page)
    return issues


def font_closure(used, report, run_record):
    res_issues, pdf_issues = [], []
    fonts = run_record.get("fonts") if isinstance(run_record, dict) else None
    if not isinstance(fonts, dict):
        return ["run-record.fonts missing"], ["run-record.fonts missing"]
    env = fonts.get("environment")
    if not isinstance(env, list) or not env:
        res_issues.append("fonts.environment must be a non-empty list")
    rmap, smap = dg.resolved_map(fonts), dg.subs_map(fonts)
    for req in sorted(used):
        ent = rmap.get(dg.norm_font(req)) or smap.get(dg.norm_font(req))
        if ent is None:
            res_issues.append("page-used font %s has no resolved entry" % req)
        elif not str(ent.get("resolved", "")).strip():
            res_issues.append("page-used font %s has empty resolved name" % req)
    pfonts, _engine = dg.pdf_font_list(report)
    if used and not pfonts:
        pdf_issues.append("PDF font list unavailable; fallback closure cannot be verified")
        return res_issues, pdf_issues
    for req in sorted(used):
        if any(dg.font_match(req, p) for p in pfonts):
            continue
        sub = smap.get(dg.norm_font(req))
        if sub is None:
            pdf_issues.append("font %s absent from PDF and no substitution record" % req)
        elif sub.get("reviewed") is not True:
            pdf_issues.append("font %s substitution not reviewed" % req)
        else:
            resolved = str(sub.get("resolved", "")).strip()
            if not resolved:
                pdf_issues.append("font %s substitution missing resolved fallback" % req)
            elif not any(dg.font_match(resolved, p) for p in pfonts):
                pdf_issues.append("fallback font %s for %s is not present in PDF" % (resolved, req))
    return res_issues, pdf_issues


def main():
    ap = argparse.ArgumentParser(description="Recursive group and source/font closure guard")
    ap.add_argument("--deck", required=True)
    ap.add_argument("--plan", default="/app/work/deck-plan.json")
    ap.add_argument("--evidence", default="/app/output/evidence-map.json")
    ap.add_argument("--semantic-review", default="/app/output/semantic-review.json")
    ap.add_argument("--run-record", default="/app/output/run-record.json")
    ap.add_argument("--pdf", default="/app/output/presentation.pdf")
    ap.add_argument("--report", required=True)
    args = ap.parse_args()

    try:
        report = load_json(args.report)
        run_record = load_json(args.run_record)
    except Exception as exc:
        print("guard input cannot be parsed: %s" % exc, file=sys.stderr)
        return 2
    if not isinstance(report, dict):
        print("validation report must be an object", file=sys.stderr)
        return 2
    plan = {}
    if Path(args.plan).exists():
        try:
            plan = load_json(args.plan)
        except Exception:
            plan = {}
    min_dpi = plan_value(plan, "min_effective_dpi", 150.0)
    min_font = plan_value(plan, "min_font_pt", None)
    if min_font is None:
        for c in report.get("checks", []):
            if isinstance(c, dict) and c.get("id") == "font_size_floor":
                min_font = as_num(c.get("threshold_pt"))
                break

    geo_issues, group_count, pictures = scan_geometry(args.deck, min_dpi)
    final_guard.replace_check(
        report, "group_geometry", "fail" if geo_issues else "pass",
        "all group children and group-contained pictures must be recursively traversed with effective geometry, aspect, DPI and media checks",
        group_count=group_count,
        picture_count=len(pictures),
        issues=geo_issues[:50],
    )

    prov_issues = figure_provenance(pictures, args.semantic_review, args.evidence)
    final_guard.replace_check(
        report, "figure_provenance", "fail" if prov_issues else "pass",
        "every embedded picture, including those inside groups, needs figure_id/source_file/source_locator cross-bound to evidence-map figure_refs",
        issues=prov_issues[:50],
    )

    used, size_issues = scan_fonts(args.deck, min_font)
    res_issues, pdf_issues = font_closure(used, report, run_record)
    final_guard.replace_check(
        report, "font_theme_resolution", "fail" if res_issues else "pass",
        "theme and inherited fonts actually used by page text must have resolved entries",
        used_fonts=sorted(used),
        issues=res_issues[:30],
    )
    final_guard.replace_check(
        report, "font_fallback_pdf", "fail" if pdf_issues else "pass",
        "every missing requested font must have a reviewed substitution whose resolved fallback actually appears in the PDF",
        issues=pdf_issues[:30],
    )
    if min_font is None:
        final_guard.replace_check(
            report, "font_size_resolution", "not_run",
            "no font-size floor configured; unresolved-size blocking is inactive",
        )
    else:
        final_guard.replace_check(
            report, "font_size_resolution", "fail" if size_issues else "pass",
            "with a font-size floor enabled, every text run including grouped text must resolve an effective size at or above the floor",
            threshold_pt=min_font,
            issues=size_issues[:40],
        )
    return final_guard.finalize(report, args.report)


if __name__ == "__main__":
    sys.exit(main())
