#!/usr/bin/env python3
"""组装系列图 SVG、导出同一构图 PNG，并核对包内结构与复用映射。仅用标准库。"""
import argparse
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

SVG_NS = "http://www.w3.org/2000/svg"
HEX = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
MISSING = object()


class Fail(Exception):
    pass


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Fail(f"无法读取 JSON {path}: {exc}") from exc


def number(value, label, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Fail(f"{label} 必须是数值")
    value = float(value)
    if not math.isfinite(value) or (positive and value <= 0):
        raise Fail(f"{label} 必须是{'正' if positive else '有限'}数")
    return value


def fmt(value):
    return f"{value:g}"


def under(root, rel, label):
    if not isinstance(rel, str) or not rel:
        raise Fail(f"{label} 必须是非空路径")
    base = root.resolve()
    path = (base / rel).resolve()
    if path != base and base not in path.parents:
        raise Fail(f"{label} 越出交付目录: {rel}")
    return path


def local_file(base, rel, label):
    if not isinstance(rel, str) or not rel:
        raise Fail(f"{label} 必须是非空路径")
    path = (base / rel).resolve()
    if not path.is_file():
        raise Fail(f"{label} 不存在: {path}")
    return path


def attrs(values):
    return "".join(" " + key + "=" + quoteattr(str(value))
                   for key, value in values.items() if value is not None)


def color(value, palette, label):
    if not isinstance(value, str) or not value:
        raise Fail(f"{label} 缺少颜色")
    resolved = palette.get(value, value)
    if not isinstance(resolved, str):
        raise Fail(f"{label} 的颜色值不是字符串")
    if resolved == "none" or HEX.fullmatch(resolved):
        return resolved
    raise Fail(f"{label} 使用了未定义颜色: {value!r}")


def is_png(path):
    try:
        with path.open("rb") as handle:
            return handle.read(8) == PNG_MAGIC
    except OSError:
        return False


def render_png(svg_path, png_path, width):
    png_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = png_path.with_name(png_path.name + ".tmp")
    pixels = str(int(round(width)))
    errors = []
    commands = []
    if shutil.which("rsvg-convert"):
        commands.append(("rsvg-convert", ["rsvg-convert", "-w", pixels, "-o", str(tmp), str(svg_path)]))
    if shutil.which("inkscape"):
        commands.append(("inkscape", ["inkscape", str(svg_path), "--export-type=png",
                                      "--export-width", pixels, "--export-filename", str(tmp)]))
    for name, command in commands:
        try:
            if tmp.exists():
                tmp.unlink()
            proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, check=False)
        except OSError as exc:
            errors.append(f"{name}: {exc}")
            continue
        if proc.returncode == 0 and is_png(tmp):
            os.replace(tmp, png_path)
            return
        errors.append(f"{name}: rc={proc.returncode} {proc.stderr.strip()[:160]}")
    if importlib.util.find_spec("cairosvg") is not None:
        try:
            if tmp.exists():
                tmp.unlink()
            import cairosvg
            cairosvg.svg2png(url=str(svg_path), write_to=str(tmp), output_width=int(round(width)))
        except Exception as exc:
            errors.append(f"cairosvg: {exc}")
        else:
            if is_png(tmp):
                os.replace(tmp, png_path)
                return
            errors.append("cairosvg: 未生成有效 PNG")
    if tmp.exists():
        tmp.unlink()
    detail = " | ".join(errors) if errors else "未找到 rsvg-convert、inkscape 或 cairosvg"
    raise Fail("PNG 导出失败，未生成替代文件: " + detail)


def build(spec_path, out_path, png_path=None):
    spec_path = Path(spec_path).resolve()
    out_path = Path(out_path).resolve()
    spec = load_json(spec_path)
    if not isinstance(spec, dict):
        raise Fail("规格根节点必须是对象")
    base = spec_path.parent
    style = {}
    if spec.get("style"):
        style = load_json(local_file(base, spec["style"], "style"))
    if not isinstance(style, dict):
        raise Fail("style 根节点必须是对象")
    palette = style.get("palette", {})
    font = style.get("font", {})
    stroke_cfg = style.get("stroke", {})
    if not isinstance(palette, dict) or not isinstance(font, dict) or not isinstance(stroke_cfg, dict):
        raise Fail("palette、font、stroke 必须是对象")
    stroke_default = number(stroke_cfg.get("width", 3), "style.stroke.width", True)
    width = number(spec.get("width"), "width", True)
    height = number(spec.get("height"), "height", True)
    bg_raw = spec.get("background", style.get("background"))
    if bg_raw is None:
        raise Fail("缺少 background")
    background = color(bg_raw, palette, "background")
    elements = spec.get("elements")
    if not isinstance(elements, list) or not elements:
        raise Fail("elements 必须是非空数组")

    seen = set()
    markers = {}
    bodies = []
    for index, element in enumerate(elements):
        if not isinstance(element, dict):
            raise Fail(f"第 {index + 1} 个元素不是对象")
        kind = element.get("type")
        common = {}
        if element.get("id") is not None:
            ident = element["id"]
            if not isinstance(ident, str) or not ident or ident in seen:
                raise Fail(f"元素 id 非法或重复: {ident!r}")
            seen.add(ident)
            common["id"] = ident
        for key, attr in (("object", "data-object"), ("asset_id", "data-asset-id"),
                          ("stage", "data-stage")):
            if element.get(key) is not None:
                value = element[key]
                if not isinstance(value, str) or not value:
                    raise Fail(f"元素 {key} 必须是非空字符串")
                common[attr] = value

        if kind == "rect":
            x, y = number(element.get("x"), "rect.x"), number(element.get("y"), "rect.y")
            w = number(element.get("width"), "rect.width", True)
            h = number(element.get("height"), "rect.height", True)
            fill = color(element.get("fill", "none"), palette, "rect.fill")
            stroke = color(element.get("stroke", "none"), palette, "rect.stroke")
            data = {**common, "x": fmt(x), "y": fmt(y), "width": fmt(w), "height": fmt(h),
                    "fill": fill, "stroke": stroke}
            if element.get("rx") is not None:
                data["rx"] = fmt(number(element["rx"], "rect.rx"))
            if stroke != "none":
                data["stroke-width"] = fmt(number(element.get("stroke_width", stroke_default),
                                                  "rect.stroke_width", True))
            bodies.append("<rect" + attrs(data) + "/>")
        elif kind in ("circle", "ellipse"):
            cx, cy = number(element.get("cx"), "cx"), number(element.get("cy"), "cy")
            fill = color(element.get("fill", "none"), palette, "shape.fill")
            stroke = color(element.get("stroke", "none"), palette, "shape.stroke")
            data = {**common, "cx": fmt(cx), "cy": fmt(cy), "fill": fill, "stroke": stroke}
            if kind == "circle":
                data["r"] = fmt(number(element.get("r"), "circle.r", True))
            else:
                data["rx"] = fmt(number(element.get("rx"), "ellipse.rx", True))
                data["ry"] = fmt(number(element.get("ry"), "ellipse.ry", True))
            if stroke != "none":
                data["stroke-width"] = fmt(number(element.get("stroke_width", stroke_default),
                                                  "shape.stroke_width", True))
            bodies.append("<" + kind + attrs(data) + "/>")
        elif kind in ("line", "path"):
            stroke = color(element.get("stroke", "ink"), palette, "line.stroke")
            if stroke == "none":
                raise Fail("连线或路径的 stroke 不能为 none")
            data = {**common, "stroke": stroke, "fill": "none",
                    "stroke-width": fmt(number(element.get("stroke_width", stroke_default),
                                               "line.stroke_width", True)),
                    "stroke-linecap": "round", "stroke-linejoin": "round"}
            if kind == "line":
                for key in ("x1", "y1", "x2", "y2"):
                    data[key] = fmt(number(element.get(key), "line." + key))
            else:
                d = element.get("d")
                if not isinstance(d, str) or not d.strip():
                    raise Fail("path.d 必须是非空路径字符串")
                data["d"] = d
            arrow = element.get("arrow", False)
            if not isinstance(arrow, bool):
                raise Fail("arrow 必须是布尔值")
            if arrow:
                if stroke not in markers:
                    markers[stroke] = f"arrow-{len(markers)}"
                data["marker-end"] = f"url(#{markers[stroke]})"
            bodies.append("<" + kind + attrs(data) + "/>")
        elif kind == "text":
            value = element.get("text")
            if not isinstance(value, str) or not value:
                raise Fail("text.text 必须是非空字符串")
            if "\n" in value or "\r" in value:
                raise Fail("text.text 不得含换行，请拆成多个文本元素")
            family = element.get("family", font.get("family"))
            if not isinstance(family, str) or not family:
                raise Fail("text 缺少字体族")
            size = number(element.get("size", font.get("size")), "text.size", True)
            weight = element.get("weight", font.get("weight", 400))
            anchor = element.get("anchor", "start")
            if anchor not in ("start", "middle", "end"):
                raise Fail("text.anchor 只能是 start、middle 或 end")
            data = {**common, "x": fmt(number(element.get("x"), "text.x")),
                    "y": fmt(number(element.get("y"), "text.y")),
                    "font-family": family, "font-size": fmt(size), "font-weight": str(weight),
                    "text-anchor": anchor, "fill": color(element.get("fill", "ink"), palette, "text.fill")}
            bodies.append("<text" + attrs(data) + ">" + escape(value) + "</text>")
        elif kind == "image":
            x, y = number(element.get("x"), "image.x"), number(element.get("y"), "image.y")
            w = number(element.get("width"), "image.width", True)
            h = number(element.get("height"), "image.height", True)
            asset = local_file(base, element.get("href"), "image.href")
            href = Path(os.path.relpath(asset, out_path.parent)).as_posix()
            data = {**common, "x": fmt(x), "y": fmt(y), "width": fmt(w), "height": fmt(h),
                    "href": href, "preserveAspectRatio": element.get("fit", "xMidYMid meet")}
            bodies.append("<image" + attrs(data) + "/>")
        else:
            raise Fail(f"不支持的元素类型: {kind!r}")

    defs = []
    for stroke, marker_id in markers.items():
        defs.append(
            f'<marker id="{marker_id}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{stroke}"/></marker>'
        )
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             f'<svg xmlns="{SVG_NS}" width="{fmt(width)}" height="{fmt(height)}" '
             f'viewBox="0 0 {fmt(width)} {fmt(height)}">']
    if defs:
        parts.append("<defs>" + "".join(defs) + "</defs>")
    parts.append(f'<rect x="0" y="0" width="{fmt(width)}" height="{fmt(height)}" fill="{background}"/>')
    parts.extend(bodies)
    parts.append("</svg>")
    document = "\n".join(parts)
    try:
        ET.fromstring(document)
    except ET.ParseError as exc:
        raise Fail(f"生成的 SVG 无法解析: {exc}") from exc
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    if png_path is not None:
        render_png(out_path, Path(png_path).resolve(), width)
    return out_path


def count_entries(entries, label):
    if not isinstance(entries, list) or not entries:
        raise Fail(f"{label} 必须是非空数组")
    result = {}
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise Fail(f"{label} 第 {index} 项必须是对象")
        figure, stage, count = entry.get("figure"), entry.get("stage"), entry.get("count")
        if not isinstance(figure, str) or not figure:
            raise Fail(f"{label} 第 {index} 项 figure 非法")
        if not isinstance(stage, str) or not stage:
            raise Fail(f"{label} 第 {index} 项 stage 非法")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise Fail(f"{label} 第 {index} 项 count 必须是正整数")
        key = (figure, stage)
        if key in result:
            raise Fail(f"{label} 重复登记 {figure}/{stage}")
        result[key] = count
    return result


def check_value(value, rule, label, workspace):
    if not isinstance(rule, dict):
        raise Fail(f"{label} 契约规则必须是对象")
    if value is MISSING:
        if rule.get("required", True):
            raise Fail(f"{label} 缺少必填字段")
        return
    if value is None:
        if rule.get("nullable", False):
            return
        raise Fail(f"{label} 不能为空")
    if "enum" in rule:
        allowed = rule["enum"]
        if not isinstance(allowed, list) or value not in allowed:
            raise Fail(f"{label} 不在允许值中")
    if "equals" in rule and value != rule["equals"]:
        raise Fail(f"{label} 与契约值不一致")
    kind = rule.get("type", "any")
    if kind == "string":
        if not isinstance(value, str):
            raise Fail(f"{label} 必须是字符串")
        if len(value) < rule.get("min_length", 0):
            raise Fail(f"{label} 长度不足")
        if "pattern" in rule:
            pattern = rule["pattern"]
            if not isinstance(pattern, str):
                raise Fail(f"{label} pattern 规则非法")
            try:
                matched = re.search(pattern, value)
            except re.error as exc:
                raise Fail(f"{label} pattern 无法编译: {exc}") from exc
            if matched is None:
                raise Fail(f"{label} 不符合模式")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise Fail(f"{label} 必须是整数")
        if "min" in rule and value < rule["min"]:
            raise Fail(f"{label} 小于最小值")
        if "max" in rule and value > rule["max"]:
            raise Fail(f"{label} 大于最大值")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise Fail(f"{label} 必须是有限数")
        if "min" in rule and value < rule["min"]:
            raise Fail(f"{label} 小于最小值")
        if "max" in rule and value > rule["max"]:
            raise Fail(f"{label} 大于最大值")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise Fail(f"{label} 必须是布尔值")
    elif kind == "object":
        if not isinstance(value, dict):
            raise Fail(f"{label} 必须是对象")
        fields = rule.get("fields", {})
        if not isinstance(fields, dict):
            raise Fail(f"{label} fields 规则必须是对象")
        for key, sub in fields.items():
            check_value(value.get(key, MISSING), sub, f"{label}.{key}", workspace)
        if rule.get("allow_extra", True) is False:
            extra = sorted(set(value) - set(fields))
            if extra:
                raise Fail(f"{label} 含未声明字段: {', '.join(extra)}")
    elif kind == "array":
        if not isinstance(value, list):
            raise Fail(f"{label} 必须是数组")
        if len(value) < rule.get("min_items", 0):
            raise Fail(f"{label} 元素数量不足")
        if "items" in rule:
            for index, item in enumerate(value):
                check_value(item, rule["items"], f"{label}[{index}]", workspace)
    elif kind == "path":
        if not isinstance(value, str) or not value:
            raise Fail(f"{label} 必须是路径字符串")
        target = under(workspace, value, label)
        path_kind = rule.get("path_kind", "file")
        if path_kind == "file":
            if not target.is_file() or target.stat().st_size == 0:
                raise Fail(f"{label} 文件不存在或为空: {value}")
        elif path_kind == "dir":
            if not target.is_dir():
                raise Fail(f"{label} 目录不存在: {value}")
        else:
            raise Fail(f"{label} path_kind 非法: {path_kind!r}")
    elif kind == "any":
        pass
    else:
        raise Fail(f"{label} 未知契约类型: {kind!r}")


def verify(project_path):
    project_path = Path(project_path).resolve()
    project = load_json(project_path)
    if not isinstance(project, dict):
        raise Fail("项目索引根节点必须是对象")
    case_id = project.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise Fail("case_id 必须是非空字符串")
    base_value = project.get("base", ".")
    if not isinstance(base_value, str) or not base_value:
        raise Fail("base 必须是非空路径")
    workspace = (project_path.parent / base_value).resolve()
    if not workspace.is_dir():
        raise Fail(f"交付目录不存在: {workspace}")
    style_name = project.get("style")
    if not isinstance(style_name, str) or not style_name:
        raise Fail("缺少 style")
    if not isinstance(load_json(under(workspace, style_name, "style")), dict):
        raise Fail("样式配置根节点必须是对象")

    raw_figures = project.get("figures")
    if not isinstance(raw_figures, list) or not raw_figures:
        raise Fail("figures 必须是非空数组")
    figures = {}
    for figure in raw_figures:
        if not isinstance(figure, dict):
            raise Fail("figures 项必须是对象")
        fig_id = figure.get("id")
        if not isinstance(fig_id, str) or not fig_id or fig_id in figures:
            raise Fail(f"图稿 id 非法或重复: {fig_id!r}")
        svg_path = under(workspace, figure.get("svg"), f"{fig_id}.svg")
        if not svg_path.is_file() or not svg_path.stat().st_size:
            raise Fail(f"SVG 缺失或为空: {figure.get('svg')}")
        try:
            tree = ET.parse(svg_path)
        except ET.ParseError as exc:
            raise Fail(f"SVG 无法解析 {figure['svg']}: {exc}") from exc
        root = tree.getroot()
        if root.tag.rsplit("}", 1)[-1] != "svg":
            raise Fail(f"根元素不是 svg: {figure['svg']}")
        number(root.attrib.get("width"), f"{fig_id}.width", True)
        number(root.attrib.get("height"), f"{fig_id}.height", True)
        png_path = None
        if figure.get("png"):
            png_path = under(workspace, figure["png"], f"{fig_id}.png")
            if not png_path.is_file():
                raise Fail(f"PNG 缺失: {figure['png']}")
            with png_path.open("rb") as handle:
                head = handle.read(24)
            if len(head) < 24 or head[:8] != PNG_MAGIC:
                raise Fail(f"文件不是有效 PNG: {figure['png']}")
            if int.from_bytes(head[16:20], "big") <= 0 or int.from_bytes(head[20:24], "big") <= 0:
                raise Fail(f"PNG 尺寸无效: {figure['png']}")
        figures[fig_id] = {"svg": svg_path, "tree": tree, "png": png_path,
                           "text_editable": figure.get("text_editable", False)}

    asset_map_name = project.get("asset_map")
    if not isinstance(asset_map_name, str) or not asset_map_name:
        raise Fail("缺少 asset_map")
    asset_map = load_json(under(workspace, asset_map_name, "asset_map"))
    if not isinstance(asset_map, dict):
        raise Fail("素材映射根节点必须是对象")
    entries = asset_map.get("objects")
    if not isinstance(entries, list) or not entries:
        raise Fail("asset-map.objects 必须是非空数组")
    rules, asset_ids, expected_by_figure = {}, set(), {}
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise Fail(f"素材映射第 {index} 项必须是对象")
        object_id, asset_id = entry.get("object_id"), entry.get("asset_id")
        if not isinstance(object_id, str) or not object_id or object_id in rules:
            raise Fail(f"object_id 非法或重复: {object_id!r}")
        if not isinstance(asset_id, str) or not asset_id or asset_id in asset_ids:
            raise Fail(f"asset_id 非法或重复: {asset_id!r}")
        asset_path = under(workspace, entry.get("path"), f"{object_id}.path")
        if not asset_path.is_file() or not asset_path.stat().st_size:
            raise Fail(f"主素材缺失或为空: {entry.get('path')}")
        placements = count_entries(entry.get("placements"), f"{object_id}.placements")
        actual = count_entries(entry.get("actual"), f"{object_id}.actual")
        if placements != actual:
            raise Fail(f"{object_id} 的 placements 与 actual 计数不一致")
        if entry.get("status") != "pass":
            raise Fail(f"{object_id} 的映射状态不是 pass")
        if "reference_order" in entry:
            order = entry["reference_order"]
            if isinstance(order, bool) or not isinstance(order, int) or order < 1:
                raise Fail(f"{object_id}.reference_order 必须是正整数")
        for figure_id, stage in placements:
            if figure_id not in figures:
                raise Fail(f"{object_id} 引用了未登记图稿: {figure_id}")
            expected_by_figure.setdefault(figure_id, {})[(object_id, stage)] = placements[(figure_id, stage)]
        rules[object_id] = {"asset_id": asset_id, "path": asset_path}
        asset_ids.add(asset_id)

    for fig_id, info in figures.items():
        actual_counts = {}
        for node in info["tree"].getroot().iter():
            tag = node.tag.rsplit("}", 1)[-1]
            obj = node.attrib.get("data-object")
            aid = node.attrib.get("data-asset-id")
            stage = node.attrib.get("data-stage")
            if not obj:
                if aid or stage:
                    raise Fail(f"{fig_id} 存在缺少 object 的素材元数据")
                if tag == "image":
                    raise Fail(f"{fig_id} 存在未登记的图像素材")
                continue
            if not aid or not stage:
                raise Fail(f"{fig_id} 对象 {obj} 缺少 asset_id 或 stage")
            rule = rules.get(obj)
            if rule is None:
                raise Fail(f"{fig_id} 含未登记对象: {obj}")
            if aid != rule["asset_id"]:
                raise Fail(f"{fig_id} 对象 {obj} 使用了错误素材标识: {aid}")
            if tag == "image":
                href = node.attrib.get("href") or node.attrib.get(XLINK_HREF)
                if not href or href.startswith("data:"):
                    raise Fail(f"{fig_id} 对象 {obj} 缺少本地图像引用")
                target = Path(href)
                resolved = (target if target.is_absolute() else info["svg"].parent / target).resolve()
                if resolved != rule["path"]:
                    raise Fail(f"{fig_id} 对象 {obj} 的图像引用不是登记主素材: {href}")
            key = (obj, stage)
            actual_counts[key] = actual_counts.get(key, 0) + 1
        if info["text_editable"]:
            if not any(n.tag.rsplit("}", 1)[-1] == "text" for n in info["tree"].getroot().iter()):
                raise Fail(f"{fig_id} 声明 text_editable 但没有矢量文本")
        expected_counts = expected_by_figure.get(fig_id, {})
        if actual_counts != expected_counts:
            keys = sorted(set(actual_counts) | set(expected_counts))
            detail = "; ".join(f"{obj}@{stage}: 应为 {expected_counts.get((obj, stage), 0)}，"
                               f"实际 {actual_counts.get((obj, stage), 0)}" for obj, stage in keys)
            raise Fail(f"{fig_id} 对象/阶段计数不一致: {detail}")

    result_name = project.get("result")
    if not isinstance(result_name, str) or not result_name:
        raise Fail("缺少 result")
    result = load_json(under(workspace, result_name, "result"))
    if not isinstance(result, dict):
        raise Fail("result.json 根节点必须是对象")
    if result.get("case_id") != case_id:
        raise Fail("result.json 的 case_id 与项目索引不一致")
    contract = project.get("result_contract")
    if not isinstance(contract, dict):
        raise Fail("缺少 result_contract")
    source = contract.get("source")
    if not isinstance(source, str) or not source:
        raise Fail("result_contract.source 必须是非空字符串")
    fields = contract.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise Fail("result_contract.fields 必须是非空对象")
    case_rule = fields.get("case_id")
    if not isinstance(case_rule, dict) or case_rule.get("equals") != case_id:
        raise Fail("result_contract 未用 fields.case_id.equals 绑定项目 case_id")
    check_value(result, {"type": "object", "fields": fields}, "result", workspace)
    print(f"OK case_id={case_id} figures={len(figures)} objects={len(rules)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="系列图确定性组装与结构核对")
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="由规格生成 SVG，可选导出同一构图 PNG")
    build_parser.add_argument("spec", type=Path)
    build_parser.add_argument("-o", "--output", type=Path, required=True)
    build_parser.add_argument("--png", type=Path)
    verify_parser = sub.add_parser("verify", help="核对项目索引中的交付文件")
    verify_parser.add_argument("project", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            build(args.spec, args.output, args.png)
        else:
            verify(args.project)
    except Fail as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
