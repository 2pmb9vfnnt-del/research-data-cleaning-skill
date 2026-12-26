#!/usr/bin/env python3
"""Reconcile a figure-series plan with case input, inventory, visual evidence and role tokens."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
import xml.etree.ElementTree as ET

from series import (
    attr_value, first_font, load_json, local_name, norm_dash, norm_hex,
    norm_length, norm_text, posint, resolve_path, resolve_value, save_json,
)


def locate(value, base):
    if not isinstance(value, str):
        return None
    text = value.split("#", 1)[0].strip()
    if not text:
        return None
    try:
        return resolve_path(text, base).resolve()
    except OSError:
        return None


def _rv(raw, tokens, fail, where):
    try:
        return resolve_value(raw, tokens)
    except Exception as exc:
        fail("style_token", f"{where}: {exc}")
        return None


def load_roles(style, fail):
    tokens = style.get("tokens") if isinstance(style.get("tokens"), dict) else {}
    fonts = {str(f).casefold() for f in style.get("fonts", []) if isinstance(f, str) and f.strip()}
    raw_bg = tokens.get("background")
    if not isinstance(raw_bg, str) or not re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", raw_bg.strip()):
        fail("style_token", "style.tokens.background must be a valid hex color")
    text_roles, conn_roles = {}, {}
    raw_text = tokens.get("text_roles")
    if not isinstance(raw_text, dict) or not raw_text:
        fail("style_token", "style.tokens.text_roles must be a non-empty object")
    else:
        for role, spec in raw_text.items():
            if not isinstance(spec, dict):
                fail("style_token", f"text_roles.{role} must be an object")
                continue
            font = _rv(spec.get("font", spec.get("font_family")), tokens, fail, f"text_roles.{role}")
            size = _rv(spec.get("size", spec.get("font_size")), tokens, fail, f"text_roles.{role}")
            if not isinstance(font, str) or not font.strip():
                fail("style_token", f"text_roles.{role} needs font")
                continue
            if not isinstance(size, (str, int, float)) or isinstance(size, bool) or not str(size).strip():
                fail("style_token", f"text_roles.{role} needs size")
                continue
            if font.casefold() not in fonts:
                fail("style_font", f"text_roles.{role} font {font!r} is not in style.fonts")
            entry = {"font": font.strip(), "size": norm_length(size)}
            raw_fill = spec.get("fill", spec.get("color"))
            if raw_fill is not None:
                fill = _rv(raw_fill, tokens, fail, f"text_roles.{role}.fill")
                if not isinstance(fill, str) or not fill.strip():
                    fail("style_token", f"text_roles.{role} fill is not a valid value")
                else:
                    entry["fill"] = norm_hex(fill)
            text_roles[role] = entry
    if not fonts:
        fail("style_token", "style.fonts must list all role fonts")
    raw_conn = tokens.get("connector_roles")
    if not isinstance(raw_conn, dict) or not raw_conn:
        fail("style_token", "style.tokens.connector_roles must be a non-empty object")
    else:
        for role, spec in raw_conn.items():
            if not isinstance(spec, dict):
                fail("style_token", f"connector_roles.{role} must be an object")
                continue
            width = _rv(spec.get("stroke_width", spec.get("width")), tokens, fail, f"connector_roles.{role}")
            if not isinstance(width, (str, int, float)) or isinstance(width, bool) or not str(width).strip():
                fail("style_token", f"connector_roles.{role} needs stroke_width")
                continue
            entry = {"stroke_width": norm_length(width)}
            raw_stroke = spec.get("stroke", spec.get("color"))
            if raw_stroke is not None:
                stroke = _rv(raw_stroke, tokens, fail, f"connector_roles.{role}.stroke")
                if not isinstance(stroke, str) or not stroke.strip():
                    fail("style_token", f"connector_roles.{role} stroke is not a valid value")
                else:
                    entry["stroke"] = norm_hex(stroke)
            raw_dash = spec.get("stroke_dasharray", spec.get("dasharray"))
            if raw_dash is not None:
                dash = _rv(raw_dash, tokens, fail, f"connector_roles.{role}.stroke_dasharray")
                if not isinstance(dash, str) or not dash.strip():
                    fail("style_token", f"connector_roles.{role} stroke_dasharray is not a valid value")
                else:
                    entry["stroke_dasharray"] = norm_dash(dash)
            conn_roles[role] = entry
    return text_roles, conn_roles


def audit_svg_checks(plan, style, base, fail):
    figures = plan.get("figures")
    text_roles, conn_roles = load_roles(style, fail)
    result = {
        "elements_checked": 0, "preserved_texts_checked": 0,
        "text_roles": sorted(text_roles), "connector_roles": sorted(conn_roles),
    }
    if not isinstance(figures, list):
        return result
    seen_text, seen_conn = defaultdict(lambda: defaultdict(set)), defaultdict(lambda: defaultdict(set))
    for figure in figures:
        if not isinstance(figure, dict):
            continue
        fid = str(figure.get("id", ""))
        svg_value = figure.get("svg")
        if not svg_value:
            continue
        svg_path = resolve_path(svg_value, base).resolve()
        if not svg_path.is_file():
            continue
        try:
            root = ET.parse(svg_path).getroot()
        except Exception as exc:
            fail("svg_parse", f"{fid}: cannot parse SVG for token checks: {exc}")
            continue
        inside, defs = set(), set()
        for el in root.iter():
            tag = local_name(el.tag)
            if tag == "g" and el.get("data-object-key"):
                for sub in el.iter():
                    inside.add(sub)
            elif tag in ("defs", "marker"):
                for sub in el.iter():
                    defs.add(sub)
        texts = []
        for el in root.iter():
            if local_name(el.tag) != "text":
                continue
            text = norm_text("".join(el.itertext()))
            texts.append(text)
            if el in inside or el in defs:
                continue
            result["elements_checked"] += 1
            role = el.get("data-text-role")
            if not role:
                fail("text_role", f"{fid}: non-object text {text!r} needs data-text-role")
                continue
            if role not in text_roles:
                fail("text_role", f"{fid}: text role {role!r} is not defined in style.tokens.text_roles")
                continue
            spec = text_roles[role]
            actual_size = attr_value(el, "font-size")
            if actual_size is None:
                fail("text_font_size", f"{fid}: non-object text {text!r} has no font-size")
                continue
            actual_font = attr_value(el, "font-family")
            if actual_font is None:
                fail("text_font_family", f"{fid}: non-object text {text!r} has no font-family")
                continue
            actual_size_n = norm_length(actual_size)
            actual_font_n = first_font(actual_font)
            actual_fill = attr_value(el, "fill")
            actual_fill_n = norm_hex(actual_fill) if actual_fill else ""
            seen_text[role][(actual_size_n, actual_font_n.casefold(), actual_fill_n)].add(fid)
            if actual_size_n != spec["size"]:
                fail("text_font_size", f"{fid}: text {text!r} role {role!r} font-size {actual_size!r} != {spec['size']!r}")
            if actual_font_n.casefold() != spec["font"].casefold():
                fail("text_font_family", f"{fid}: text {text!r} role {role!r} font-family {actual_font!r} != {spec['font']!r}")
            if "fill" in spec:
                if actual_fill is None:
                    fail("text_color", f"{fid}: text {text!r} role {role!r} has no fill")
                elif actual_fill_n != spec["fill"]:
                    fail("text_color", f"{fid}: text {text!r} role {role!r} fill {actual_fill!r} != {spec['fill']!r}")
        preserve = figure.get("preserve")
        if isinstance(preserve, dict):
            values = preserve.get("texts", [])
            if not isinstance(values, list):
                fail("preserve", f"{fid}: preserve.texts must be a list")
            else:
                expected_counts = Counter()
                for value in values:
                    if not isinstance(value, str) or not value.strip():
                        fail("preserve", f"{fid}: preserve.texts items must be non-empty strings")
                        continue
                    expected_counts[norm_text(value)] += 1
                    result["preserved_texts_checked"] += 1
                actual_counts = Counter(texts)
                for needle, count in expected_counts.items():
                    actual = actual_counts.get(needle, 0)
                    if actual != count:
                        fail("preserve_text_count", f"{fid}: preserved text {needle!r} appears {actual} time(s), expected {count}")
        for el in root.iter():
            if el in inside or el in defs:
                continue
            tag = local_name(el.tag)
            if tag not in ("line", "polyline", "path"):
                continue
            result["elements_checked"] += 1
            role = el.get("data-connector-role")
            if not role:
                fail("connector_role", f"{fid}: connector <{tag}> needs data-connector-role")
                continue
            if role not in conn_roles:
                fail("connector_role", f"{fid}: connector role {role!r} is not defined in style.tokens.connector_roles")
                continue
            spec = conn_roles[role]
            actual_width = attr_value(el, "stroke-width")
            if actual_width is None:
                fail("connector_stroke_width", f"{fid}: connector <{tag}> has no stroke-width")
                continue
            actual_n = norm_length(actual_width)
            actual_stroke = attr_value(el, "stroke")
            actual_stroke_n = norm_hex(actual_stroke) if actual_stroke else ""
            actual_dash = attr_value(el, "stroke-dasharray")
            actual_dash_n = norm_dash(actual_dash) if actual_dash else ""
            seen_conn[role][(actual_n, actual_stroke_n, actual_dash_n)].add(fid)
            if actual_n != spec["stroke_width"]:
                fail("connector_stroke_width", f"{fid}: connector <{tag}> role {role!r} stroke-width {actual_width!r} != {spec['stroke_width']!r}")
            if "stroke" in spec:
                if actual_stroke is None:
                    fail("connector_color", f"{fid}: connector <{tag}> role {role!r} has no stroke")
                elif actual_stroke_n != spec["stroke"]:
                    fail("connector_color", f"{fid}: connector <{tag}> role {role!r} stroke {actual_stroke!r} != {spec['stroke']!r}")
            if "stroke_dasharray" in spec:
                if actual_dash is None:
                    fail("connector_dash", f"{fid}: connector <{tag}> role {role!r} has no stroke-dasharray")
                elif actual_dash_n != spec["stroke_dasharray"]:
                    fail("connector_dash", f"{fid}: connector <{tag}> role {role!r} stroke-dasharray {actual_dash!r} != {spec['stroke_dasharray']!r}")
    for kind, seen in (("text", seen_text), ("connector", seen_conn)):
        for role, values in seen.items():
            if len(values) > 1:
                detail = "; ".join(f"{value} in {', '.join(sorted(figs))}" for value, figs in sorted(values.items()))
                fail("cross_figure_role", f"{kind} role {role!r} differs across figures: {detail}")
    return result


def norm_ws(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def source_text(path):
    if path.suffix.lower() not in {".md", ".txt", ".json", ".yaml", ".yml", ".csv"}:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            text += "\n" + json.dumps(json.loads(text), ensure_ascii=False)
        except Exception:
            pass
    return norm_ws(text)


def verified_asset_instances(plan, base, amap, fail):
    svg_instances = set()
    figures = plan.get("figures") if isinstance(plan.get("figures"), list) else []
    for figure in figures:
        if not isinstance(figure, dict) or not isinstance(figure.get("id"), str):
            continue
        fid = figure["id"]
        svg_value = figure.get("svg")
        if not isinstance(svg_value, str) or not svg_value.strip():
            continue
        svg_path = resolve_path(svg_value, base).resolve()
        if not svg_path.is_file():
            continue
        try:
            root = ET.parse(svg_path).getroot()
        except Exception as exc:
            fail("svg_parse", f"{fid}: cannot parse SVG while reconciling asset use: {exc}")
            continue
        for el in root.iter():
            if local_name(el.tag) != "g":
                continue
            iid, aid = el.get("data-instance-id"), el.get("data-asset-id")
            if el.get("data-object-key") and iid and aid:
                svg_instances.add((fid, iid, aid))
    map_instances = set()
    if isinstance(amap, dict) and isinstance(amap.get("instances"), list):
        for inst in amap["instances"]:
            if not isinstance(inst, dict):
                continue
            fid, iid, aid = inst.get("figure_id"), inst.get("instance_id"), inst.get("asset_id")
            if isinstance(fid, str) and isinstance(iid, str) and isinstance(aid, str):
                map_instances.add((fid, iid, aid))
    return {aid for _, _, aid in (svg_instances & map_instances) if aid}


def audit_inventory(plan, base, fail, amap=None):
    inv = plan.get("input_inventory")
    if not isinstance(inv, dict):
        fail("inventory", "series_plan.json needs input_inventory")
        return {}
    roots = inv.get("scan_roots")
    actual = set()
    if not isinstance(roots, list) or not roots:
        fail("inventory", "input_inventory.scan_roots must be a non-empty list")
    else:
        for root in roots:
            r = resolve_path(root, base).resolve()
            if not r.is_dir():
                fail("inventory", f"scan root is not a directory: {root}")
            else:
                actual.update(p.resolve() for p in r.rglob("*") if p.is_file())
    files = inv.get("files")
    if not isinstance(files, list):
        fail("inventory", "input_inventory.files must be a list")
        files = []
    declared = set()
    for rec in files:
        if not isinstance(rec, dict) or not isinstance(rec.get("path"), str) or not rec["path"].strip():
            fail("inventory", "files[] entry needs path")
            continue
        p = resolve_path(rec["path"], base).resolve()
        if p in declared:
            fail("inventory_file", f"duplicate input file record: {rec['path']}")
        if not p.is_file():
            fail("inventory_file", f"recorded input file does not exist: {rec['path']}")
        declared.add(p)
        used = rec.get("used")
        if not isinstance(used, bool):
            fail("inventory", f"files[] entry {rec['path']} needs boolean used")
        elif used is False and not str(rec.get("reason", "")).strip():
            fail("inventory", f"unused input file {rec['path']} needs reason")
    for p in sorted(actual - declared):
        fail("inventory_file", f"input file not recorded in inventory.files: {p}")
    for p in sorted(declared - actual):
        fail("inventory_file", f"recorded input file is not under scan_roots: {p}")

    plan_figs = {}
    for figure in plan.get("figures", []) if isinstance(plan.get("figures"), list) else []:
        if isinstance(figure, dict) and figure.get("id"):
            plan_figs[figure["id"]] = figure
    inv_figs = inv.get("figures")
    if not isinstance(inv_figs, list):
        fail("inventory", "input_inventory.figures must be a list")
        inv_figs = []
    inv_fig_ids = set()
    for rec in inv_figs:
        if not isinstance(rec, dict) or not isinstance(rec.get("figure_id"), str) or not rec["figure_id"].strip():
            fail("inventory", "figures[] entry needs figure_id")
            continue
        fid = rec["figure_id"]
        if fid in inv_fig_ids:
            fail("inventory", f"duplicate inventory figure_id {fid!r}")
        inv_fig_ids.add(fid)
        src = rec.get("source_location")
        if not isinstance(src, str) or not src.strip():
            fail("inventory", f"{fid}: needs source_location")
        else:
            p = resolve_path(src, base).resolve()
            if not p.is_file():
                fail("inventory_file", f"{fid}: source file does not exist: {src}")
            if p not in declared:
                fail("inventory_file", f"{fid}: source file not recorded in files: {src}")
        pf = plan_figs.get(fid)
        if pf is None:
            fail("inventory_coverage", f"{fid}: input figure has no plan figure")
        else:
            psrc = pf.get("source_location")
            if not isinstance(psrc, str) or not psrc.strip():
                fail("inventory_coverage", f"{fid}: plan figure needs source_location")
            elif not isinstance(src, str) or resolve_path(psrc, base).resolve() != resolve_path(src, base).resolve():
                fail("inventory_mismatch", f"{fid}: plan figure source_location differs from inventory")
            if rec.get("operation") and pf.get("operation") and rec["operation"] != pf["operation"]:
                fail("inventory_mismatch", f"{fid}: plan operation differs from inventory")
    for fid in sorted(set(plan_figs) - inv_fig_ids):
        fail("inventory_coverage", f"{fid}: plan figure has no input inventory record")

    inv_objs = inv.get("objects")
    if not isinstance(inv_objs, list):
        fail("inventory", "input_inventory.objects must be a list")
        inv_objs = []
    inv_obj_map = {}
    for rec in inv_objs:
        if not isinstance(rec, dict):
            fail("inventory", "objects[] entry must be an object")
            continue
        fid, key = rec.get("figure_id"), rec.get("object_key")
        if not isinstance(fid, str) or not isinstance(key, str) or not fid.strip() or not key.strip():
            fail("inventory", "objects[] entry needs figure_id and object_key")
            continue
        pair = (fid, key)
        if pair in inv_obj_map:
            fail("inventory", f"duplicate input object {fid}.{key}")
            continue
        usage = rec.get("usage", "required")
        if usage not in ("required", "allowed", "forbidden"):
            fail("inventory", f"{fid}.{key}: unknown usage {usage!r}")
        if usage in ("required", "allowed") and not rec.get("asset_id"):
            fail("inventory", f"{fid}.{key}: {usage} object needs asset_id")
        if usage in ("required", "allowed") and not posint(rec.get("count")):
            fail("inventory", f"{fid}.{key}: {usage} count must be a non-negative integer")
        src, ev = rec.get("source_location"), rec.get("evidence")
        if not isinstance(src, str) or not src.strip():
            fail("inventory", f"{fid}.{key}: needs source_location")
        else:
            p = resolve_path(src, base).resolve()
            if not p.is_file():
                fail("inventory_file", f"{fid}.{key}: source file does not exist: {src}")
            if p not in declared:
                fail("inventory_file", f"{fid}.{key}: source file not recorded in files: {src}")
            if not isinstance(ev, str) or not ev.strip():
                fail("inventory", f"{fid}.{key}: needs evidence")
            else:
                text = source_text(p)
                if text is not None and norm_ws(ev) not in text:
                    fail("inventory_evidence", f"{fid}.{key}: evidence not found in {src}")
        inv_obj_map[pair] = {
            "figure_id": fid, "object_key": key, "asset_id": rec.get("asset_id"),
            "count": rec.get("count"), "usage": usage,
        }
    plan_req_map = {}
    for fid, figure in plan_figs.items():
        reqs = figure.get("requirements", [])
        if not isinstance(reqs, list):
            fail("inventory", f"{fid}: requirements must be a list")
            continue
        for req in reqs:
            if not isinstance(req, dict) or not isinstance(req.get("object_key"), str):
                fail("inventory", f"{fid}: requirement needs object_key")
                continue
            key = req["object_key"]
            pair = (fid, key)
            if pair in plan_req_map:
                fail("inventory", f"duplicate plan requirement {fid}.{key}")
                continue
            plan_req_map[pair] = {
                "figure_id": fid, "object_key": key, "asset_id": req.get("asset_id"),
                "count": req.get("count"), "usage": req.get("usage", "required"),
            }
    for pair in sorted(set(inv_obj_map) - set(plan_req_map)):
        fail("inventory_coverage", f"input object {pair[0]}.{pair[1]} missing from plan requirements")
    for pair in sorted(set(plan_req_map) - set(inv_obj_map)):
        fail("inventory_coverage", f"plan requirement {pair[0]}.{pair[1]} has no input inventory record")
    for pair in sorted(set(inv_obj_map) & set(plan_req_map)):
        if inv_obj_map[pair] != plan_req_map[pair]:
            fail("inventory_mismatch", f"{pair[0]}.{pair[1]}: inventory {inv_obj_map[pair]} != plan {plan_req_map[pair]}")

    inv_assets = inv.get("assets")
    if not isinstance(inv_assets, list):
        fail("inventory", "input_inventory.assets must be a list")
        inv_assets = []
    asset_map = {}
    for rec in inv_assets:
        if not isinstance(rec, dict) or not isinstance(rec.get("asset_id"), str) or not rec["asset_id"].strip():
            fail("inventory", "assets[] entry needs asset_id")
            continue
        aid = rec["asset_id"]
        if aid in asset_map:
            fail("inventory", f"duplicate input asset_id {aid!r}")
            continue
        used = rec.get("used")
        if not isinstance(used, bool):
            fail("inventory", f"asset {aid}: needs boolean used")
        if used is False and not str(rec.get("reason", "")).strip():
            fail("inventory", f"unused asset {aid} needs reason")
        src = rec.get("source_location")
        source_kind = "file"
        if not isinstance(src, str) or not src.strip():
            fail("inventory", f"asset {aid}: needs source_location")
        elif src.startswith("vector:"):
            source_kind = "vector"
            if src != f"vector:{aid}":
                fail("inventory_asset", f"asset {aid}: vector source must be vector:{aid}")
        else:
            p = resolve_path(src, base).resolve()
            if not p.is_file():
                fail("inventory_file", f"asset {aid}: source file does not exist: {src}")
            if p not in declared:
                fail("inventory_file", f"asset {aid}: source file not recorded in files: {src}")
        asset_map[aid] = {"used": bool(used), "source": source_kind}
    generated = inv.get("generated_assets", [])
    if generated is None:
        generated = []
    if not isinstance(generated, list):
        fail("inventory", "input_inventory.generated_assets must be a list")
        generated = []
    generated_map = {}
    for rec in generated:
        if not isinstance(rec, dict) or not isinstance(rec.get("asset_id"), str) or not rec["asset_id"].strip():
            fail("inventory", "generated_assets[] entry needs asset_id")
            continue
        aid = rec["asset_id"]
        if aid in asset_map:
            fail("inventory_asset", f"generated asset {aid!r} also declared as input asset")
            continue
        if aid in generated_map:
            fail("inventory", f"duplicate generated asset_id {aid!r}")
            continue
        used = rec.get("used")
        if not isinstance(used, bool):
            fail("inventory", f"generated asset {aid}: needs boolean used")
        if used is False and not str(rec.get("reason", "")).strip():
            fail("inventory", f"unused generated asset {aid} needs reason")
        generated_map[aid] = {"used": bool(used)}

    all_assets = set(asset_map) | set(generated_map)
    for entry in inv_obj_map.values():
        aid = entry.get("asset_id")
        if aid and aid not in all_assets:
            fail("inventory_asset", f"{entry['figure_id']}.{entry['object_key']}: asset {aid!r} not in inventory assets or generated_assets")
    observed_assets = verified_asset_instances(plan, base, amap, fail)
    inv_used = (
        {aid for aid, info in asset_map.items() if info["used"]}
        | {aid for aid, info in generated_map.items() if info["used"]}
    )
    for aid in sorted(inv_used - observed_assets):
        fail("inventory_asset", f"inventory asset marked used but no verified SVG/map instance uses it: {aid}")
    for aid in sorted(observed_assets - inv_used):
        fail("inventory_asset", f"verified SVG/map instances use asset not marked used in inventory: {aid}")

    if isinstance(amap, dict):
        map_sources = defaultdict(set)
        instances = amap.get("instances")
        if isinstance(instances, list):
            for inst in instances:
                if isinstance(inst, dict) and isinstance(inst.get("asset_id"), str):
                    map_sources[inst["asset_id"]].add(inst.get("source"))
        for aid, sources in sorted(map_sources.items()):
            if aid not in all_assets:
                fail("inventory_asset", f"asset_map uses asset {aid!r} not in inventory")
                continue
            if len(sources) != 1:
                fail("inventory_asset", f"asset_map mixes sources for {aid!r}: {sorted(str(s) for s in sources)}")
                continue
            source = next(iter(sources))
            if source == "generated":
                if aid not in generated_map:
                    fail("inventory_asset", f"asset_map marks {aid!r} generated but inventory has it as input")
                elif not generated_map[aid]["used"]:
                    fail("inventory_asset", f"asset_map uses generated asset {aid!r} marked unused")
            elif source == "provided":
                if aid not in asset_map or asset_map[aid]["source"] != "file":
                    fail("inventory_asset", f"asset_map marks {aid!r} provided but inventory has no input file")
                elif not asset_map[aid]["used"]:
                    fail("inventory_asset", f"asset_map uses input asset {aid!r} marked unused")
            elif source == "vector":
                if aid not in asset_map or asset_map[aid]["source"] != "vector":
                    fail("inventory_asset", f"asset_map marks {aid!r} vector but inventory has no vector:{aid} source")
            else:
                fail("inventory_asset", f"asset_map instance for {aid!r} has unknown source {source!r}")
    return {
        "files": len(declared), "figures": len(inv_fig_ids), "objects": len(inv_obj_map),
        "assets": len(asset_map), "generated_assets": len(generated_map),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Reconcile case_id, inventory, output_contract, visual evidence and role tokens.")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--style", required=True)
    parser.add_argument("--map", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--report")
    args = parser.parse_args(argv)
    plan_path = Path(args.plan).resolve()
    base = plan_path.parent
    errors = []

    def fail(code, detail):
        errors.append({"code": code, "detail": detail})

    try:
        plan, case = load_json(plan_path), load_json(args.case)
        style, amap, result = load_json(args.style), load_json(args.map), load_json(args.result)
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [{"code": "read", "detail": str(exc)}]}, ensure_ascii=False, indent=2))
        return 1
    for label, obj in (("plan", plan), ("case", case), ("style", style), ("asset_map", amap), ("result", result)):
        if not isinstance(obj, dict):
            fail("json_type", f"{label} must be a JSON object")
    if errors:
        report = {"ok": False, "case_id": None, "errors": errors}
        if args.report:
            save_json(args.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    case_id = case.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        fail("case_id", "case.json has no non-empty string case_id")
    else:
        for label, obj in (("plan", plan), ("style.json", style), ("asset_map.json", amap), ("result.json", result)):
            if obj.get("case_id") != case_id:
                fail("case_id", f"{label} case_id {obj.get('case_id')!r} != {case_id!r}")
    if "output_contract" not in case:
        fail("output_contract", "case.json has no output_contract")
    elif plan.get("output_contract") != case.get("output_contract"):
        fail("output_contract", "plan output_contract differs from the actual case input")
    if "output_contract" not in plan:
        fail("output_contract", "plan has no output_contract copy from the case input")

    figures = plan.get("figures")
    if not isinstance(figures, list) or not figures:
        fail("figures", "plan.figures must be a non-empty list")
        figures = []
    artifacts = {}
    for figure in figures:
        if not isinstance(figure, dict):
            fail("figure", "figure entry must be an object")
            continue
        fid = figure.get("id")
        if not isinstance(fid, str) or not fid.strip():
            fail("figure", "figure needs a non-empty id")
            continue
        if fid in artifacts:
            fail("figure", f"duplicate figure id {fid!r}")
            continue
        paths = set()
        for key in ("svg", "png"):
            if figure.get(key):
                paths.add(resolve_path(figure[key], base).resolve())
        artifacts[fid] = paths
    checks = plan.get("checks", [])
    if not isinstance(checks, list):
        fail("checks", "plan.checks must be a list")
        checks = []
    visual_checked = 0
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            fail("check", f"checks[{index}] must be an object")
            continue
        if check.get("method") != "visual":
            continue
        visual_checked += 1
        fid, rid = check.get("figure_id"), check.get("requirement_id", f"checks[{index}]")
        if fid != "series" and fid not in artifacts:
            fail("visual_figure", f"{rid}: unknown figure_id {fid!r}")
            continue
        source, output = locate(check.get("source_location"), base), locate(check.get("output_location"), base)
        if source is None:
            fail("visual_source", f"{rid}: missing source_location")
        elif not source.exists():
            fail("visual_source", f"{rid}: source path does not exist: {source}")
        if output is None:
            fail("visual_output", f"{rid}: missing output_location")
        elif not output.exists():
            fail("visual_output", f"{rid}: output path does not exist: {output}")
        if source is not None and output is not None and source == output:
            fail("visual_identity", f"{rid}: source and output are the same path")
        if output is not None and output.exists():
            if fid == "series":
                planned = set().union(*artifacts.values()) if artifacts else set()
                if not planned:
                    fail("visual_output", f"{rid}: plan has no SVG/PNG artifacts")
                elif output.is_file():
                    if output not in planned:
                        fail("visual_output", f"{rid}: series output is not a planned figure file")
                elif output.is_dir():
                    outside = sorted(str(p) for p in planned if output not in p.parents)
                    if outside:
                        fail("visual_output", f"{rid}: planned artifacts outside series output directory: {outside}")
                else:
                    fail("visual_output", f"{rid}: unsupported output path type: {output}")
            else:
                planned = artifacts.get(fid, set())
                if not output.is_file() or output not in planned:
                    fail("visual_output", f"{rid}: output does not match a planned artifact for {fid}")
    token_result = audit_svg_checks(plan, style, base, fail)
    inventory_result = audit_inventory(plan, base, fail, amap)
    report = {
        "ok": not errors, "case_id": case_id, "visual_checks": visual_checked,
        "token_checks": token_result, "inventory": inventory_result, "errors": errors,
    }
    if args.report:
        save_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
