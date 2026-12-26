#!/usr/bin/env python3
"""Compose semantic SVG scenes and audit a scientific figure series."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote
import xml.etree.ElementTree as ET

XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
PRES = (
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-opacity", "stroke-width",
    "stroke-linecap", "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset",
    "font-family", "font-size", "font-weight", "font-style", "text-anchor",
    "dominant-baseline", "opacity", "color", "display", "visibility",
    "marker-start", "marker-mid", "marker-end", "paint-order", "clip-rule",
    "stop-color", "stop-opacity",
)
STYLE_MAP = {
    "font": "font-family", "font_family": "font-family", "font_size": "font-size",
    "font_weight": "font-weight", "text_anchor": "text-anchor",
    "stroke_width": "stroke-width", "stroke_linecap": "stroke-linecap",
    "stroke_linejoin": "stroke-linejoin", "stroke_dasharray": "stroke-dasharray",
    "fill": "fill", "stroke": "stroke", "opacity": "opacity",
}
GROUP_STYLE_KEYS = {
    "style", "fill", "stroke", "stroke_width", "opacity", "font", "font_family",
    "font_size", "font_weight", "text_anchor", "stroke_linecap", "stroke_linejoin",
    "stroke_dasharray",
}
CONNECTORS = ("line", "polyline", "path")
ALLOW_EMPTY = {"limitations", "warnings", "issues", "notes", "errors"}
TYPES = {"string", "array", "object", "boolean", "integer", "number", "null", "file", "path"}
HANDLED = {"type", "const", "enum", "properties", "required", "items", "format"}
ANNOT = {"$schema", "$id", "$comment", "title", "description", "default", "examples",
         "deprecated", "readOnly", "writeOnly"}
FORMATS = {"path", "file"}
GEO_IGNORE = set(PRES) | {"id", "class", "style", "role", "tabindex", "focusable"}
HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")


def load_json(path):
    with Path(path).open(encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path, obj):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def resolve_path(value, base):
    path = Path(str(value))
    return path if path.is_absolute() else Path(base) / path


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def norm_text(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def norm_hex(value):
    text = str(value).strip().strip("\"'").lower()
    if re.fullmatch(r"#[0-9a-f]{3,4}", text):
        text = "#" + "".join(ch * 2 for ch in text[1:])
    if re.fullmatch(r"#[0-9a-f]{6}", text):
        return text + "ff"
    if re.fullmatch(r"#[0-9a-f]{8}", text):
        return text
    return text


def norm_length(value):
    text = str(value).strip()
    if text.lower().endswith("px"):
        text = text[:-2].strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return str(float(text))
    return text


def norm_dash(value):
    text = str(value).strip().lower()
    if not text or text == "none":
        return text
    return " ".join(re.sub(r"\s*,\s*", " ", text).split())


def parse_inline_style(el):
    out = {}
    for part in el.get("style", "").split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            out[key.strip().lower()] = value.strip()
    return out


def attr_value(el, name):
    value = el.get(name)
    return value if value is not None else parse_inline_style(el).get(name)


def first_font(value):
    return str(value).split(",")[0].strip().strip("\"'")


def resolve_value(value, tokens):
    if isinstance(value, str) and value.startswith("$"):
        key = value[1:]
        if key not in tokens:
            raise ValueError(f"unknown style token {value}")
        return tokens[key]
    return value


def resolve_style(style, tokens, where):
    return {key: resolve_value(val, tokens) for key, val in style.items()}


def style_to_attrs(style):
    return {STYLE_MAP[key]: value for key, value in style.items() if key in STYLE_MAP}


def attrs_str(attrs):
    return "".join(
        f' {key}="{html.escape(str(value), quote=True)}"'
        for key, value in attrs.items() if value is not None
    )


def collected_style(item, tokens, text=False):
    style = dict(item.get("style", {})) if isinstance(item.get("style"), dict) else {}
    keys = ["fill", "stroke", "opacity", "stroke_width", "stroke_linecap",
            "stroke_linejoin", "stroke_dasharray"]
    if text:
        keys += ["font", "font_family", "font_size", "font_weight", "text_anchor"]
    for key in keys:
        if key in item:
            style[key] = item[key]
    if text:
        for short, full in (("size", "font_size"), ("anchor", "text_anchor"), ("weight", "font_weight")):
            if short in item:
                style[full] = item[short]
    return resolve_style(style, tokens, "style")


def role_style(item, tokens, kind):
    role = item.get("text_role") if kind == "text" else item.get("connector_role")
    if not role:
        return {}, {}
    key = "text_roles" if kind == "text" else "connector_roles"
    spec = (tokens.get(key) or {}).get(role)
    if not isinstance(spec, dict):
        raise ValueError(f"{kind} role {role!r} is not defined")
    if kind == "text":
        font = resolve_value(spec.get("font", spec.get("font_family")), tokens)
        size = resolve_value(spec.get("size", spec.get("font_size")), tokens)
        if font is None or size is None:
            raise ValueError(f"text role {role!r} needs font and size")
        out = {"font": font, "font_size": size}
        fill = spec.get("fill", spec.get("color"))
        if fill is not None:
            out["fill"] = resolve_value(fill, tokens)
        return out, {"data-text-role": role}
    width = resolve_value(spec.get("stroke_width", spec.get("width")), tokens)
    if width is None:
        raise ValueError(f"connector role {role!r} needs stroke_width")
    out = {"stroke_width": width}
    stroke = spec.get("stroke", spec.get("color"))
    if stroke is not None:
        out["stroke"] = resolve_value(stroke, tokens)
    dash = spec.get("stroke_dasharray", spec.get("dasharray"))
    if dash is not None:
        out["stroke_dasharray"] = resolve_value(dash, tokens)
    return out, {"data-connector-role": role}


def merge_role(style, extra, where):
    for key, value in extra.items():
        if key in style and str(style[key]) != str(value):
            raise ValueError(f"{where}: scene style conflicts with role for {key}")
        style[key] = value


def arrow_stroke(item, tokens, where):
    role = item.get("connector_role")
    if not role:
        raise ValueError(f"arrow at {where} needs connector_role")
    spec = (tokens.get("connector_roles") or {}).get(role)
    if not isinstance(spec, dict):
        raise ValueError(f"connector_role {role!r} is not defined at {where}")
    raw = spec.get("stroke", spec.get("color"))
    if raw is None:
        raise ValueError(f"connector_role {role!r} must define stroke for arrows at {where}")
    color = resolve_value(raw, tokens)
    if not isinstance(color, str) or color.strip().lower() in ("", "none", "transparent", "currentcolor"):
        raise ValueError(f"connector_role {role!r} stroke is invalid for arrows at {where}")
    return color


def arrow_marker_id(color):
    return "arrow-" + norm_hex(color).lstrip("#")


def arrow_colors(items, tokens):
    out = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("arrow"):
            if item.get("type") not in CONNECTORS:
                raise ValueError(f"arrow is only supported on {CONNECTORS}, got {item.get('type')!r}")
            color = arrow_stroke(item, tokens, "scene")
            out[arrow_marker_id(color)] = color
        out.update(arrow_colors(item.get("items", []), tokens))
    return out


def render_item(item, tokens, rules, where, inside=False):
    kind = item.get("type")
    if item.get("arrow") and kind not in CONNECTORS:
        raise ValueError(f"arrow is only supported on {CONNECTORS} at {where}")
    if inside and item.get("arrow"):
        raise ValueError(f"arrow {where} inside object group is not allowed")
    if inside and item.get("style"):
        raise ValueError(f"descendant {where} inside object group cannot override style")
    if kind in CONNECTORS and not inside and not item.get("connector_role"):
        raise ValueError(f"connector {where} needs connector_role")

    if kind == "g":
        attrs, style = {}, {}
        object_key = item.get("object_key")
        if object_key:
            if inside:
                raise ValueError(f"nested object group at {where} is not allowed")
            if object_key not in rules:
                raise ValueError(f"object_key {object_key!r} is not defined in style.object_rules")
            if not item.get("instance_id") or not item.get("asset_id"):
                raise ValueError(f"group {object_key!r} needs instance_id and asset_id at {where}")
            if any(key in item for key in GROUP_STYLE_KEYS):
                raise ValueError(f"group {object_key!r} cannot override style at {where}")
            style = resolve_style(rules[object_key], tokens, where)
            attrs.update({
                "data-object-key": object_key,
                "data-instance-id": item["instance_id"],
                "data-asset-id": item["asset_id"],
            })
        if item.get("id"):
            attrs["id"] = item["id"]
        if item.get("transform"):
            attrs["transform"] = item["transform"]
        if style:
            attrs["data-style"] = json.dumps(style, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            attrs.update(style_to_attrs(style))
        child_inside = bool(object_key) or inside
        children = "".join(
            render_item(child, tokens, rules, f"{where}.items[{i}]", child_inside)
            for i, child in enumerate(item.get("items", []))
        )
        return f"<g{attrs_str(attrs)}>{children}</g>"

    if kind == "text":
        if inside and item.get("text_role"):
            raise ValueError(f"text role {where} inside object group is not allowed")
        style = collected_style(item, tokens, text=True)
        extra, role_attr = role_style(item, tokens, "text")
        merge_role(style, extra, where)
        if inside and style:
            raise ValueError(f"text {where} inside object group cannot override style")
        attrs = {"x": item.get("x", 0), "y": item.get("y", 0)}
        attrs.update(style_to_attrs(style))
        attrs.update(role_attr)
        if item.get("id"):
            attrs["id"] = item["id"]
        return f"<text{attrs_str(attrs)}>{html.escape(str(item.get('value', '')))}</text>"

    if kind == "image":
        if not item.get("href"):
            raise ValueError(f"image {where} needs href")
        attrs = {key: item[key] for key in ("x", "y", "width", "height", "href", "preserveAspectRatio") if key in item}
        if "w" in item:
            attrs["width"] = item["w"]
        if "h" in item:
            attrs["height"] = item["h"]
        if item.get("id"):
            attrs["id"] = item["id"]
        return f"<image{attrs_str(attrs)}/>"

    if kind not in ("rect", "circle", "ellipse", "line", "polyline", "polygon", "path"):
        raise ValueError(f"unsupported scene item type {kind!r} at {where}")
    attrs = {}
    if kind == "rect":
        for key in ("x", "y", "width", "height", "rx", "ry"):
            if key in item:
                attrs[key] = item[key]
        if "w" in item:
            attrs["width"] = item["w"]
        if "h" in item:
            attrs["height"] = item["h"]
    elif kind == "circle":
        attrs.update({key: item[key] for key in ("cx", "cy", "r") if key in item})
    elif kind == "ellipse":
        attrs.update({key: item[key] for key in ("cx", "cy", "rx", "ry") if key in item})
    elif kind == "line":
        attrs.update({key: item[key] for key in ("x1", "y1", "x2", "y2") if key in item})
    elif kind in ("polyline", "polygon"):
        points = item.get("points", [])
        attrs["points"] = points if isinstance(points, str) else " ".join(f"{p[0]},{p[1]}" for p in points)
    else:
        if "d" not in item:
            raise ValueError(f"path item needs d at {where}")
        attrs["d"] = item["d"]

    style = collected_style(item, tokens)
    extra, role_attr = role_style(item, tokens, "connector")
    if inside and item.get("connector_role"):
        raise ValueError(f"connector role {where} inside object group is not allowed")
    merge_role(style, extra, where)
    if inside and style:
        raise ValueError(f"shape {where} inside object group cannot override style")
    attrs.update(style_to_attrs(style))
    attrs.update(role_attr)
    if kind in CONNECTORS and item.get("arrow"):
        attrs["marker-end"] = f"url(#{arrow_marker_id(arrow_stroke(item, tokens, where))})"
    if item.get("id"):
        attrs["id"] = item["id"]
    return f"<{kind}{attrs_str(attrs)}/>"


def compose(scene_path, style_path, out_path):
    scene = load_json(scene_path)
    style = load_json(style_path)
    tokens = style.get("tokens", {})
    rules = style.get("object_rules", {})
    if "arrow_color" in scene:
        raise ValueError("arrow_color is not supported; arrows derive from connector_roles.<role>.stroke")
    width, height = scene.get("width", 1200), scene.get("height", 800)
    raw_background = scene.get("background", "$background")
    if raw_background != "$background":
        raise ValueError("scene background must be omitted or '$background'; other values are rejected")
    background = resolve_value(raw_background, tokens)
    if not isinstance(background, str) or not HEX_COLOR.fullmatch(background.strip()):
        raise ValueError(f"style.tokens.background must be a hex color, got {background!r}")
    markers = arrow_colors(scene.get("items", []), tokens)
    defs = ""
    if markers:
        defs = "<defs>" + "".join(
            f'<marker id="{mid}" viewBox="0 0 10 10" refX="8" refY="5" '
            'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{html.escape(str(color), quote=True)}"/>'
            "</marker>"
            for mid, color in sorted(markers.items())
        ) + "</defs>"
    body = "".join(render_item(item, tokens, rules, f"items[{i}]") for i, item in enumerate(scene.get("items", [])))
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">\n'
        f"{defs}\n"
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="{html.escape(str(background), quote=True)}"/>\n'
        f"{body}\n</svg>\n"
    )
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(svg, encoding="utf-8")


def render_png(svg_path, png_path):
    svg, png = Path(svg_path), Path(png_path)
    if not svg.exists():
        raise FileNotFoundError(f"SVG not found: {svg}")
    png.parent.mkdir(parents=True, exist_ok=True)
    try:
        import cairosvg  # type: ignore
        cairosvg.svg2png(url=str(svg), write_to=str(png))
        if png.exists() and png.stat().st_size > 0:
            return
    except Exception:
        pass
    for command in (
        ["rsvg-convert", "-o", str(png), str(svg)],
        ["inkscape", str(svg), "--export-type=png", f"--export-filename={png}"],
        ["resvg", str(svg), str(png)],
        ["magick", str(svg), str(png)],
        ["convert", str(svg), str(png)],
    ):
        if not shutil.which(command[0]):
            continue
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        except Exception:
            continue
        if result.returncode == 0 and png.exists() and png.stat().st_size > 0:
            return
    raise RuntimeError("PNG rendering failed; install cairosvg or rsvg-convert/inkscape/resvg/ImageMagick")


def norm_pres(name, value):
    text = str(value).strip()
    if name in ("fill", "stroke", "stop-color", "color"):
        return norm_hex(text)
    if name == "font-family":
        return first_font(text)
    return text


def local_pres(el):
    out = {}
    for attr in PRES:
        if el.get(attr) is not None:
            out[attr] = el.get(attr)
    for key, value in parse_inline_style(el).items():
        if key in PRES:
            out[key] = value
    return out


def group_style(group):
    return {attr: norm_pres(attr, group.get(attr)) for attr in PRES if group.get(attr) is not None}


def group_hrefs(group):
    out = []
    for element in group.iter():
        if local_name(element.tag) == "image":
            href = element.get("href") or element.get(XLINK_HREF)
            if href:
                out.append(href)
    return out


def marker_fills(root):
    markers = {}
    for el in root.iter():
        if local_name(el.tag) != "marker" or not el.get("id"):
            continue
        fills = set()
        for sub in el.iter():
            if sub is el:
                continue
            if local_name(sub.tag) in ("path", "polygon", "circle", "rect", "ellipse", "line", "polyline"):
                fill = attr_value(sub, "fill")
                if fill and fill.strip().lower() not in ("none", "transparent", "currentcolor"):
                    fills.add(norm_hex(fill))
        if not fills:
            fill = attr_value(el, "fill")
            if fill and fill.strip().lower() not in ("none", "transparent", "currentcolor"):
                fills.add(norm_hex(fill))
        markers[el.get("id")] = fills
    return markers


def canonical_geometry(group):
    records = []

    def walk(el):
        tag = local_name(el.tag)
        if tag in ("style", "title", "desc", "metadata"):
            return
        attrs = {}
        for raw_key, raw_value in el.attrib.items():
            raw = str(raw_key)
            if "xmlns" in raw.lower():
                continue
            key = local_name(raw_key)
            if key in GEO_IGNORE or key.startswith("data-") or key.startswith("aria-"):
                continue
            attrs[key] = " ".join(str(raw_value).split())
        record = {"tag": tag, "attrs": attrs}
        if tag == "text":
            record["text"] = norm_text("".join(el.itertext()))
        records.append(record)
        for child in el:
            walk(child)

    for child in group:
        walk(child)
    return records


def geometry_digest(records):
    payload = json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def canonical_style(style, object_key):
    rules = style.get("object_rules", {})
    if object_key not in rules:
        raise ValueError(f"object_key {object_key!r} missing from style.object_rules")
    return resolve_style(rules[object_key], style.get("tokens", {}), f"object_rules.{object_key}")


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_descendant_style(group, expected, label, err):
    for element in group.iter():
        if element is group:
            continue
        tag = local_name(element.tag)
        if tag == "style":
            err("style_override", f"{label}: embedded <style> inside object group is not allowed")
            continue
        for attr, value in local_pres(element).items():
            if attr not in expected:
                err("style_override", f"{label}: <{tag}> sets {attr} without object_rules value")
            elif norm_pres(attr, value) != expected[attr]:
                err("style_override", f"{label}: <{tag}> {attr}={value!r} overrides {expected[attr]!r}")


def has_preserved_text(haystack, compact, needle):
    if re.fullmatch(r"[0-9.,%+\-]+", needle):
        return re.search(rf"(?<![0-9.]){re.escape(needle)}(?![0-9.])", haystack) is not None
    return needle in haystack or re.sub(r"\s+", "", needle) in compact


def posint(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def field_schema(spec):
    out = {k: v for k, v in spec.items() if k not in ("name", "required")}
    if "required" in spec and not isinstance(spec["required"], bool):
        out["required"] = spec["required"]
    return out


def contract_schema(contract):
    if isinstance(contract, bool):
        return contract
    if isinstance(contract, dict) and "schema" in contract:
        return contract_schema(contract["schema"])
    if isinstance(contract, list):
        req, props = [], {}
        for item in contract:
            if isinstance(item, str):
                req.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                if item.get("required", True):
                    req.append(item["name"])
                props[item["name"]] = field_schema(item)
            else:
                raise ValueError("output_contract list item is not a field name")
        return {"type": "object", "required": list(dict.fromkeys(req)), "properties": props}
    if not isinstance(contract, dict):
        raise ValueError("output_contract is neither a list nor an object")
    custom = ("required", "required_fields", "output_fields", "fields", "outputs")
    if "$schema" in contract or "properties" in contract or (
        isinstance(contract.get("type"), (str, list)) and not any(k in contract for k in custom)
    ):
        return contract
    required, props = None, {}
    for key in ("required", "required_fields", "output_fields"):
        if key in contract:
            value = contract[key]
            if isinstance(value, list) and all(isinstance(x, str) for x in value):
                required = list(dict.fromkeys(value))
            elif isinstance(value, dict):
                required = list(dict.fromkeys(str(k) for k in value))
                props.update({str(k): field_schema(v) for k, v in value.items() if isinstance(v, dict)})
            else:
                raise ValueError(f"output_contract.{key} is not a string list or object")
            break
    if required is None:
        for key in ("fields", "outputs"):
            if key in contract:
                value = contract[key]
                if isinstance(value, list) and all(isinstance(x, str) for x in value):
                    required = list(dict.fromkeys(value))
                elif isinstance(value, list) and all(isinstance(x, dict) and isinstance(x.get("name"), str) for x in value):
                    required = list(dict.fromkeys(x["name"] for x in value if x.get("required", True)))
                    props.update({x["name"]: field_schema(x) for x in value})
                elif isinstance(value, dict):
                    required = list(dict.fromkeys(str(k) for k in value))
                    props.update({str(k): field_schema(v) for k, v in value.items() if isinstance(v, dict)})
                else:
                    raise ValueError(f"output_contract.{key} is not a field list or object")
                break
    if required is None:
        raise ValueError("unrecognized output_contract structure")
    schema = {"type": "object", "required": list(dict.fromkeys(required)), "properties": props}
    for key, value in contract.items():
        if key not in custom and key != "properties":
            schema[key] = value
    return schema


def is_empty(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    return isinstance(value, (list, dict, tuple)) and len(value) == 0


def type_ok(value, kind):
    if kind == "string":
        return isinstance(value, str)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "null":
        return value is None
    if kind in ("file", "path"):
        return isinstance(value, str) and bool(value.strip())
    return False


def validate_schema(value, spec, path, base, err, unk):
    if spec is True or spec is None:
        return
    if spec is False:
        err("contract_schema", f"{path}: value is not allowed by false schema")
        return
    if not isinstance(spec, dict):
        unk("contract_schema", f"{path}: schema is not an object")
        return
    for key in spec:
        if key not in HANDLED and key not in ANNOT:
            unk("contract_schema", f"{path}: unsupported schema keyword {key!r}")
    kinds = []
    if spec.get("type") is not None:
        raw = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        if not all(isinstance(k, str) for k in raw):
            unk("contract_schema", f"{path}: type must be a string or string list")
        else:
            for kind in raw:
                if kind not in TYPES:
                    unk("contract_schema", f"{path}: unsupported type {kind!r}")
            known = [k for k in raw if k in TYPES]
            if known and not any(type_ok(value, k) for k in known):
                err("contract_type", f"{path} has type {type(value).__name__}, expected {raw}")
                return
            kinds = raw
    if "const" in spec and value != spec["const"]:
        err("contract_const", f"{path} value {value!r} != const {spec['const']!r}")
    if "enum" in spec:
        if not isinstance(spec["enum"], list):
            unk("contract_schema", f"{path}: enum must be a list")
        elif value not in spec["enum"]:
            err("contract_enum", f"{path} value {value!r} is not in {spec['enum']}")
    props = spec.get("properties")
    if props is not None and not isinstance(props, dict):
        unk("contract_schema", f"{path}: properties must be an object")
        props = {}
    props = props or {}
    checked = set()
    required = spec.get("required")
    if required is not None:
        if not (isinstance(required, list) and all(isinstance(x, str) for x in required)):
            unk("contract_schema", f"{path}: required must be a string list")
        elif not isinstance(value, dict):
            err("contract_type", f"{path}: expected object for required fields")
        else:
            for name in required:
                if name not in value:
                    err("contract_required", f"{path}.{name}: missing required field")
                    continue
                child = value[name]
                if is_empty(child) and name not in ALLOW_EMPTY:
                    err("contract_empty", f"{path}.{name}: required field is empty")
                validate_schema(child, props.get(name, {}), f"{path}.{name}", base, err, unk)
                checked.add(name)
    if isinstance(value, dict):
        for name, subspec in props.items():
            if name in value and name not in checked:
                validate_schema(value[name], subspec, f"{path}.{name}", base, err, unk)
    if "items" in spec and isinstance(value, list):
        items = spec["items"]
        if isinstance(items, list):
            unk("contract_schema", f"{path}: tuple items are not supported")
        elif isinstance(items, (dict, bool)) or items is None:
            for index, item in enumerate(value):
                validate_schema(item, items, f"{path}[{index}]", base, err, unk)
        else:
            unk("contract_schema", f"{path}: items must be a schema")
    fmt = spec.get("format")
    fmt_ok = False
    if fmt is not None:
        if not isinstance(fmt, str):
            unk("contract_schema", f"{path}: format must be a string")
        elif fmt not in FORMATS:
            unk("contract_schema", f"{path}: unsupported format {fmt!r}")
        else:
            fmt_ok = True
    if fmt_ok or any(k in ("file", "path") for k in kinds):
        if not isinstance(value, str) or not value.strip():
            err("contract_format", f"{path}: path field must be a non-empty string")
        else:
            target = resolve_path(value, base)
            if not target.exists():
                err("contract_file", f"{path} points to missing path: {value}")
            elif not target.is_file():
                err("contract_file", f"{path} points to a directory, not a regular file: {value}")
            elif target.stat().st_size == 0:
                err("contract_file", f"{path} points to an empty file: {value}")


def path_like(value):
    if not isinstance(value, str) or "://" in value:
        return False
    text = value.strip()
    if not text:
        return False
    if text.startswith(("/", "./", "../")):
        return True
    return bool(re.search(r"\.(svg|png|jpe?g|pdf|json|ya?ml|md|csv|tex)$", text, re.I))


def collect_paths(value, out):
    if path_like(value):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            collect_paths(item, out)
    elif isinstance(value, dict):
        for item in value.values():
            collect_paths(item, out)


def allowed_colors(style):
    colors = {"none", "transparent", "currentcolor"}

    def add(value):
        if isinstance(value, str) and value.strip().startswith("#"):
            colors.add(norm_hex(value))

    def walk(obj):
        if isinstance(obj, str):
            add(obj)
        elif isinstance(obj, dict):
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for value in obj:
                walk(value)

    walk(style.get("tokens", {}))
    walk(style.get("object_rules", {}))
    return colors


def color_violations(root, allowed):
    bad = set()
    for element in root.iter():
        for attr in ("fill", "stroke", "stop-color", "color"):
            value = element.get(attr)
            if not value or value.strip().lower() in ("none", "transparent", "currentcolor") or value.strip().startswith("url("):
                continue
            if norm_hex(value) not in allowed:
                bad.add(value)
        for color in re.findall(r"#[0-9a-fA-F]{3,8}", element.get("style", "")):
            if norm_hex(color) not in allowed:
                bad.add(color)
    return sorted(bad)


def allowed_fonts(style):
    fonts = {str(f) for f in style.get("fonts", []) if isinstance(f, str) and f.strip()}
    for key, value in style.get("tokens", {}).items():
        if key.startswith("font") and isinstance(value, str):
            fonts.add(value)
    for rule in style.get("object_rules", {}).values():
        if isinstance(rule, dict):
            for key in ("font", "font_family"):
                value = rule.get(key)
                if isinstance(value, str) and not value.startswith("$"):
                    fonts.add(value)
    return fonts


def font_violations(root, allowed):
    bad = set()
    for element in root.iter():
        candidates = []
        if element.get("font-family"):
            candidates.append(element.get("font-family"))
        match = re.search(r"font-family\s*:\s*([^;]+)", element.get("style", ""))
        if match:
            candidates.append(match.group(1).strip())
        for value in candidates:
            if first_font(value) not in allowed:
                bad.add(value)
    return sorted(bad)


def svg_texts(root):
    return [norm_text("".join(el.itertext())) for el in root.iter() if local_name(el.tag) == "text"]


def audit(args):
    plan_path = Path(args.plan).resolve()
    plan, style = load_json(plan_path), load_json(args.style)
    amap, result = load_json(args.map), load_json(args.result)
    result_base = Path(args.result).resolve().parent
    errors, unresolved, warnings = [], [], []

    def err(code, detail):
        errors.append({"code": code, "detail": detail})

    def unk(code, detail):
        unresolved.append({"code": code, "detail": detail})

    def warn(code, detail):
        warnings.append({"code": code, "detail": detail})

    if not isinstance(plan, dict) or not isinstance(style, dict):
        raise ValueError("plan and style must be JSON objects")
    if not isinstance(amap, dict):
        err("asset_map", "asset_map.json must contain an object")
        amap = {}
    if not isinstance(result, dict):
        err("result", "result.json must contain an object")
        result = {}
    case_id = plan.get("case_id")
    if not case_id:
        err("case_id", "series_plan.json has no case_id")
    for label, obj in (("asset_map.json", amap), ("result.json", result)):
        if obj.get("case_id") != case_id:
            err("case_id", f"{label} case_id {obj.get('case_id')!r} != plan case_id {case_id!r}")
    if style.get("case_id") and style.get("case_id") != case_id:
        err("case_id", f"style.json case_id {style.get('case_id')!r} != plan case_id {case_id!r}")
    contract = plan.get("output_contract")
    if contract is None:
        unk("output_contract", "series_plan.json has no output_contract; required fields need manual verification")
    else:
        try:
            schema = contract_schema(contract)
        except Exception as exc:
            unk("output_contract", f"{exc}; required fields need manual verification")
        else:
            validate_schema(result, schema, "result", result_base, err, unk)

    figures = plan.get("figures")
    if not isinstance(figures, list) or not figures:
        err("figures", "plan.figures must be a non-empty list")
        figures = []
    figure_ids, figure_svgs, reqs_by_fid = set(), {}, {}
    svg_instances, map_instances = {}, {}
    svg_counts, map_counts = Counter(), Counter()
    assets_by_key, asset_sigs = defaultdict(set), {}

    for figure in figures:
        if not isinstance(figure, dict) or not figure.get("id"):
            err("figure", "each figure needs an id")
            continue
        fid = figure["id"]
        if fid in figure_ids:
            err("figure", f"duplicate figure id {fid!r}")
            continue
        figure_ids.add(fid)
        reqs = figure.get("requirements", [])
        if not isinstance(reqs, list):
            err("requirements", f"{fid}: requirements must be a list")
            reqs = []
        if not reqs:
            warn("requirements", f"{fid}: no object requirements listed")
        reqmap = {}
        for req in reqs:
            if not isinstance(req, dict) or not req.get("object_key"):
                err("requirement", f"{fid}: requirement needs object_key")
                continue
            key = req["object_key"]
            if key in reqmap:
                err("requirement", f"{fid}.{key}: duplicate requirement for object_key")
                continue
            reqmap[key] = req
            usage = req.get("usage", "required")
            if usage not in ("required", "allowed", "forbidden"):
                err("requirement", f"{fid}.{key}: unknown usage {usage!r}")
            if usage in ("required", "allowed"):
                if not posint(req.get("count")):
                    err("requirement", f"{fid}.{key}: {usage} count must be a non-negative integer")
                if not req.get("asset_id"):
                    err("requirement", f"{fid}.{key}: {usage} requirement needs asset_id")
        reqs_by_fid[fid] = reqmap
        svg_value = figure.get("svg")
        if not svg_value:
            err("figure", f"{fid}: missing svg path")
            continue
        svg_path = resolve_path(svg_value, plan_path.parent)
        figure_svgs[fid] = svg_path.resolve()
        if not svg_path.is_file() or svg_path.stat().st_size == 0:
            err("figure_file", f"{fid}: SVG missing, not a file, or empty: {svg_path}")
            continue
        try:
            root = ET.parse(svg_path).getroot()
        except Exception as exc:
            err("svg_parse", f"{fid}: cannot parse SVG: {exc}")
            continue
        if local_name(root.tag) != "svg":
            err("svg_root", f"{fid}: root element is not <svg>")
        if figure.get("png"):
            png_path = resolve_path(figure["png"], plan_path.parent)
            if not png_path.is_file() or png_path.stat().st_size == 0:
                err("png_file", f"{fid}: PNG missing, not a file, or empty: {png_path}")
        groups = [el for el in root.iter() if local_name(el.tag) == "g" and el.get("data-object-key")]
        if not groups and any(local_name(el.tag) == "image" for el in root.iter()):
            err("editable_svg", f"{fid}: SVG has images but no semantic object groups")
        top = [el for el in list(root) if local_name(el.tag) not in ("defs", "title", "desc", "metadata")]
        if len(top) == 1 and local_name(top[0].tag) == "image":
            err("editable_svg", f"{fid}: SVG is a single embedded image, not editable structure")
        for group in groups:
            object_key, instance_id, asset_id = group.get("data-object-key"), group.get("data-instance-id"), group.get("data-asset-id")
            label = f"{fid}.{instance_id or object_key}"
            svg_counts[(fid, object_key)] += 1
            if group.get("style"):
                err("style_actual", f"{label}: object group must not use inline style")
            if not instance_id:
                err("instance_id", f"{fid}.{object_key}: group lacks data-instance-id")
            else:
                pair = (fid, instance_id)
                if pair in svg_instances:
                    err("duplicate_instance", f"{fid}.{instance_id}: duplicate SVG instance")
                else:
                    geometry = canonical_geometry(group)
                    svg_instances[pair] = {
                        "object_key": object_key, "asset_id": asset_id,
                        "hrefs": group_hrefs(group), "geometry": geometry,
                        "geometry_digest": geometry_digest(geometry), "svg_dir": svg_path.parent,
                    }
            if not asset_id:
                err("asset_id", f"{label}: group lacks data-asset-id")
            req = reqmap.get(object_key)
            if req is None:
                err("unlisted_object", f"{label}: object_key {object_key!r} has no plan requirement")
            elif req.get("asset_id") and asset_id != req.get("asset_id"):
                err("svg_asset", f"{label}: SVG asset_id {asset_id!r} != planned {req.get('asset_id')!r}")
            try:
                canonical = canonical_style(style, object_key)
                expected_style = {key: norm_pres(key, value) for key, value in style_to_attrs(canonical).items()}
            except Exception as exc:
                err("style_trace", f"{label}: {exc}")
                canonical = None
                expected_style = None
            raw_style = group.get("data-style")
            if canonical is not None:
                if raw_style:
                    try:
                        observed = json.loads(raw_style)
                    except Exception as exc:
                        err("style_trace", f"{label}: invalid data-style: {exc}")
                    else:
                        if observed != canonical:
                            err("style_mismatch", f"{label}: data-style differs from object_rules")
                else:
                    err("style_trace", f"{label}: group lacks data-style")
                if group_style(group) != expected_style:
                    err("style_actual", f"{label}: actual SVG style {group_style(group)} != object_rules {expected_style}")
                check_descendant_style(group, expected_style, label, err)
            if asset_id:
                assets_by_key[object_key].add(asset_id)
        mapped_images = {sub for group in groups for sub in group.iter() if local_name(sub.tag) == "image"}
        for el in root.iter():
            if local_name(el.tag) == "image" and el not in mapped_images:
                href = el.get("href") or el.get(XLINK_HREF) or ""
                err("unmapped_image", f"{fid}: <image> outside audited object groups: {href}")
        markers = marker_fills(root)
        for el in root.iter():
            marker_end = attr_value(el, "marker-end")
            if not marker_end or local_name(el.tag) in ("marker", "defs"):
                continue
            match = re.search(r"url\(\s*#([^)\s]+)\s*\)", marker_end)
            if not match:
                err("arrow_marker", f"{fid}: unsupported marker-end {marker_end!r}")
                continue
            mid = match.group(1)
            fills = markers.get(mid)
            if fills is None:
                err("arrow_marker", f"{fid}: marker-end references missing marker #{mid}")
                continue
            if not fills:
                err("arrow_marker", f"{fid}: marker #{mid} has no fill")
                continue
            stroke = attr_value(el, "stroke")
            if not stroke or str(stroke).strip().lower() in ("none", "transparent", "currentcolor"):
                err("arrow_marker", f"{fid}: arrow connector has no stroke for marker #{mid}")
                continue
            expected = norm_hex(stroke)
            if any(fill != expected for fill in fills):
                err("arrow_marker", f"{fid}: marker #{mid} fill differs from connector stroke {expected}")
        preserve = figure.get("preserve", {})
        if not isinstance(preserve, dict):
            err("preserve", f"{fid}: preserve must be an object")
            preserve = {}
        texts = svg_texts(root)
        haystack, compact = " ".join(texts), re.sub(r"\s+", "", " ".join(texts))
        for field in ("texts", "numbers"):
            values = preserve.get(field, [])
            if not isinstance(values, list):
                err("preserve", f"{fid}: preserve.{field} must be a list")
                continue
            for value in values:
                if not has_preserved_text(haystack, compact, norm_text(value)):
                    err("preserve", f"{fid}: missing preserve.{field} item {value!r} in SVG <text>")
        if preserve.get("texts") and not texts:
            err("editable_text", f"{fid}: preserve.texts requested but SVG has no <text> elements")
        bad_colors = color_violations(root, allowed_colors(style))
        if bad_colors:
            err("palette", f"{fid}: colors not in style tokens: {bad_colors}")
        fonts = allowed_fonts(style)
        if fonts:
            bad_fonts = font_violations(root, fonts)
            if bad_fonts:
                err("font", f"{fid}: fonts not in style.fonts: {bad_fonts}")

    instances = amap.get("instances")
    if not isinstance(instances, list):
        err("asset_map", "asset_map.instances must be a list")
        instances = []
    map_base = Path(args.map).resolve().parent
    for inst in instances:
        if not isinstance(inst, dict):
            err("asset_map", "instance entry must be an object")
            continue
        fid, iid, object_key, asset_id = inst.get("figure_id"), inst.get("instance_id"), inst.get("object_key"), inst.get("asset_id")
        if fid not in figure_ids:
            err("asset_map", f"instance {iid!r} refers to unknown figure {fid!r}")
        if not iid:
            err("asset_map", f"instance for {fid}.{object_key} missing instance_id")
            continue
        pair = (fid, iid)
        label = f"{fid}.{iid}"
        if pair in map_instances:
            err("duplicate_instance", f"{label}: duplicate asset_map instance")
        map_instances[pair] = {"object_key": object_key, "asset_id": asset_id}
        if not object_key:
            err("asset_map", f"{label}: missing object_key")
        else:
            map_counts[(fid, object_key)] += 1
            if object_key not in reqs_by_fid.get(fid, {}):
                err("asset_map", f"{label}: object_key {object_key!r} has no plan requirement")
            elif reqs_by_fid[fid][object_key].get("asset_id") and asset_id != reqs_by_fid[fid][object_key].get("asset_id"):
                err("map_asset", f"{label}: asset_id {asset_id!r} != planned {reqs_by_fid[fid][object_key].get('asset_id')!r}")
        if not asset_id:
            err("traceability", f"{label}: missing asset_id")
        else:
            assets_by_key[object_key].add(asset_id)
        source = inst.get("source")
        if source not in ("provided", "generated", "vector"):
            err("asset_map", f"{label}: source must be provided, generated or vector")
        asset_path, resolved_asset = inst.get("asset_path"), None
        if source in ("provided", "generated"):
            if not asset_path:
                err("asset_file", f"{label}: {source} needs asset_path")
            else:
                path = resolve_path(asset_path, map_base)
                if not path.is_file() or path.stat().st_size == 0:
                    err("asset_file", f"{label}: asset missing, not a file, or empty: {path}")
                else:
                    resolved_asset = path.resolve()
        elif source == "vector" and asset_path:
            path = resolve_path(asset_path, map_base)
            if not path.is_file() or path.stat().st_size == 0:
                err("asset_file", f"{label}: asset missing, not a file, or empty: {path}")
            else:
                resolved_asset = path.resolve()
        geom, gdigest = None, None
        if source == "vector":
            geom = inst.get("geometry")
            if not isinstance(geom, list) or not geom or not all(isinstance(r, dict) and isinstance(r.get("tag"), str) for r in geom):
                err("vector_geometry", f"{label}: vector needs non-empty geometry records")
                geom = None
            else:
                gdigest = geometry_digest(geom)
                declared = inst.get("geometry_digest")
                if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared):
                    err("vector_geometry", f"{label}: geometry_digest must be a lowercase sha256 hex string")
                elif declared != gdigest:
                    err("vector_geometry", f"{label}: geometry_digest does not match geometry")
        if asset_id and source in ("provided", "generated", "vector"):
            sig = (source, str(resolved_asset) if resolved_asset else None,
                   file_digest(resolved_asset) if resolved_asset else None,
                   gdigest if source == "vector" else None)
            if asset_id in asset_sigs and asset_sigs[asset_id] != sig:
                err("asset_binding", f"{label}: asset_id {asset_id!r} binds to different path, content or geometry")
            else:
                asset_sigs[asset_id] = sig
        source_location = inst.get("source_location")
        if not source_location:
            err("traceability", f"{label}: missing source_location")
        elif source == "provided":
            clean = str(source_location).split("#")[0]
            src = resolve_path(clean, map_base) if clean else None
            if src is None or not src.is_file() or src.stat().st_size == 0:
                err("source_location", f"{label}: provided source must be an existing non-empty file: {source_location}")
            elif resolved_asset is not None:
                try:
                    if file_digest(src) != file_digest(resolved_asset):
                        err("provided_digest", f"{label}: provided asset differs from source file {source_location}")
                except OSError as exc:
                    err("source_location", f"{label}: cannot read provided source: {exc}")
        output_location = inst.get("output_location")
        if not output_location or "#" not in str(output_location):
            err("traceability", f"{label}: output_location must be <svg_path>#data-instance-id={iid}")
        else:
            loc_svg_text, fragment = str(output_location).split("#", 1)
            loc_svg = resolve_path(loc_svg_text, map_base)
            if not loc_svg.is_file() or loc_svg.stat().st_size == 0:
                err("output_location", f"{label}: output_location SVG missing, not a file, or empty: {loc_svg}")
            elif fid in figure_svgs and loc_svg.resolve() != figure_svgs[fid]:
                err("output_location", f"{label}: output_location SVG {loc_svg.resolve()} != planned {figure_svgs[fid]}")
            params = {}
            for piece in fragment.split("&"):
                if "=" in piece:
                    key, value = piece.split("=", 1)
                    params.setdefault(key, []).append(unquote(value))
            if params.get("data-instance-id") != [iid]:
                err("output_location", f"{label}: output_location fragment must set data-instance-id={iid}")
        svg_inst = svg_instances.get(pair)
        if svg_inst is None:
            err("orphan_instance", f"{label}: asset_map instance has no matching SVG group")
        else:
            if svg_inst["object_key"] != object_key:
                err("instance_mismatch", f"{label}: SVG object_key {svg_inst['object_key']!r} != map {object_key!r}")
            if svg_inst["asset_id"] != asset_id:
                err("instance_mismatch", f"{label}: SVG asset_id {svg_inst['asset_id']!r} != map {asset_id!r}")
            hrefs = svg_inst["hrefs"]
            if source in ("provided", "generated"):
                if not hrefs:
                    err("asset_href", f"{label}: SVG group has no <image href> for {source} asset")
                elif resolved_asset is not None:
                    for href in hrefs:
                        if href.startswith("data:") or "://" in href:
                            err("asset_href", f"{label}: image href is not a local asset file: {href}")
                            continue
                        actual = resolve_path(unquote(href), svg_inst["svg_dir"]).resolve()
                        if actual != resolved_asset:
                            err("asset_href", f"{label}: image href {actual} != asset_path {resolved_asset}")
            elif source == "vector":
                if hrefs:
                    err("asset_href", f"{label}: vector instance contains <image> elements")
                if geom is not None and svg_inst["geometry"] != geom:
                    err("vector_geometry", f"{label}: SVG object geometry differs from asset_map geometry")
                if gdigest and svg_inst["geometry_digest"] != gdigest:
                    err("vector_geometry", f"{label}: SVG geometry digest differs from asset_map digest")
        if "style" in inst:
            try:
                canonical = canonical_style(style, object_key)
            except Exception as exc:
                err("style_rule", f"{label}: {exc}")
            else:
                if inst["style"] != canonical:
                    err("style_mismatch", f"{label}: map style differs from object_rules")
        else:
            warn("asset_map", f"{label}: no style copy")

    for pair in sorted(set(svg_instances) - set(map_instances)):
        err("unmapped_instance", f"{pair[0]}.{pair[1]}: SVG group has no asset_map instance")
    for fid in sorted(figure_ids):
        for object_key, req in reqs_by_fid.get(fid, {}).items():
            usage = req.get("usage", "required")
            for label, counts in (("SVG", svg_counts), ("map", map_counts)):
                actual = counts.get((fid, object_key), 0)
                if usage == "required" and posint(req.get("count")) and actual != req["count"]:
                    err(f"{label.lower()}_count", f"{fid}.{object_key}: {label} has {actual}, expected {req['count']}")
                elif usage == "allowed" and posint(req.get("count")) and actual > req["count"]:
                    err(f"{label.lower()}_count", f"{fid}.{object_key}: {label} has {actual}, above allowed {req['count']}")
                elif usage == "forbidden" and actual:
                    err(f"{label.lower()}_count", f"{fid}.{object_key}: forbidden object recorded {actual} time(s) in {label}")
    for object_key, ids in assets_by_key.items():
        if len(ids) > 1:
            err("asset_drift", f"{object_key}: multiple asset_id values: {sorted(ids)}")

    checks = plan.get("checks", [])
    if checks is None:
        checks = []
    if not isinstance(checks, list):
        err("checks", "plan.checks must be a list")
        checks = []
    checks_by_fid, check_ids = defaultdict(list), set()
    if not checks:
        err("checks", "no visual checks recorded; scientific content is unverified")
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            err("check", f"checks[{index}] must be an object")
            continue
        required_fields = ("requirement_id", "figure_id", "method", "expected", "observed",
                           "source_location", "output_location", "result")
        missing = [field for field in required_fields if not check.get(field)]
        if missing:
            err("check", f"checks[{index}] missing fields {missing}")
            continue
        fid = check["figure_id"]
        if fid != "series" and fid not in figure_ids:
            err("check", f"checks[{index}] refers to unknown figure {fid!r}")
        if check["method"] not in ("structured", "visual", "file_check"):
            err("check", f"checks[{index}] has unknown method {check['method']!r}")
        rid = str(check["requirement_id"])
        if rid in check_ids:
            err("check_duplicate", f"duplicate requirement_id {rid!r}")
        check_ids.add(rid)
        checks_by_fid[fid].append(check)
        if check["result"] == "fail":
            err("check_failed", f"{rid}: {check['expected']} / {check['observed']}")
        elif check["result"] == "unresolved":
            unk("check_unresolved", f"{rid}: unresolved visual or semantic verification")
        elif check["result"] != "pass":
            err("check", f"checks[{index}] has unknown result {check['result']!r}")
    for figure in figures:
        if not isinstance(figure, dict) or not figure.get("id"):
            continue
        fid = figure["id"]
        preserve = figure.get("preserve", {})
        visual_checks = preserve.get("visual_checks") if isinstance(preserve, dict) else None
        if not isinstance(visual_checks, list) or not visual_checks:
            err("baseline_checks", f"{fid}: preserve.visual_checks must be a non-empty list")
            continue
        for item in visual_checks:
            if not isinstance(item, str) or not item.strip():
                err("baseline_checks", f"{fid}: visual_checks items must be non-empty strings")
                continue
            rid = item if item.startswith(fid + ".") else f"{fid}.{item}"
            if rid not in check_ids:
                err("check_coverage", f"{fid}: missing visual check {rid!r}")
            elif not any(str(c["requirement_id"]) == rid and c["method"] == "visual" for c in checks_by_fid.get(fid, [])):
                err("check_method", f"{fid}: check {rid!r} must use method 'visual'")
    if not any(c["method"] == "visual" for c in checks_by_fid.get("series", [])):
        err("check_coverage", "missing series-level visual check (figure_id='series', method='visual')")

    result_paths = []
    collect_paths(result, result_paths)
    resolved_result = []
    for value in result_paths:
        path = resolve_path(value, result_base)
        if not path.is_file() or path.stat().st_size == 0:
            err("result_path", f"result.json references missing, non-file, or empty path: {value}")
        resolved_result.append(path.resolve())
    expected_artifacts = []
    for figure in figures:
        if isinstance(figure, dict):
            for key in ("svg", "png"):
                if figure.get(key):
                    expected_artifacts.append(resolve_path(figure[key], plan_path.parent).resolve())
    for path in expected_artifacts:
        if path not in resolved_result:
            err("result_artifacts", f"result.json does not reference planned artifact: {path}")
    blocking = bool(errors or unresolved)
    status = str(result.get("status", "")).lower()
    if blocking and status in ("complete", "completed", "success", "passed"):
        err("result_status", f"result.json status {result.get('status')!r} is not allowed while errors or unresolved items exist")
    report = {
        "ok": not errors and not unresolved,
        "case_id": case_id,
        "figures_checked": sorted(figure_ids),
        "errors": errors,
        "unresolved": unresolved,
        "warnings": warnings,
        "summary": {"errors": len(errors), "unresolved": len(unresolved), "checks": len(checks)},
    }
    if args.report:
        save_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def cmd_compose(args):
    compose(args.scene, args.style, args.out)
    return 0


def cmd_render(args):
    render_png(args.svg, args.png)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compose and audit a scientific figure series.")
    sub = parser.add_subparsers(dest="command", required=True)
    item = sub.add_parser("compose", help="compose a semantic SVG from a scene JSON")
    item.add_argument("--scene", required=True)
    item.add_argument("--style", required=True)
    item.add_argument("--out", required=True)
    item.set_defaults(func=cmd_compose)
    item = sub.add_parser("render", help="render an SVG to PNG")
    item.add_argument("--svg", required=True)
    item.add_argument("--png", required=True)
    item.set_defaults(func=cmd_render)
    item = sub.add_parser("audit", help="audit plan, style, asset map, result and SVG files")
    item.add_argument("--plan", required=True)
    item.add_argument("--style", required=True)
    item.add_argument("--map", required=True)
    item.add_argument("--result", required=True)
    item.add_argument("--report")
    item.set_defaults(func=audit)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
