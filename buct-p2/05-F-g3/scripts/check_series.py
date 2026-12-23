#!/usr/bin/env python3
"""检查系列图清单、SVG 主稿、预览和结果文件的确定性一致性。"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

HIDDEN = {"defs", "clippath", "mask", "pattern", "symbol", "marker"}
STYLE_KEYS = ("colors", "fonts", "strokes", "icons", "object_rendering")
STATUSES = {"passed", "failed", "not_checked"}


class Report:
    def __init__(self, allow_draft: bool) -> None:
        self.allow_draft = allow_draft
        self.require_complete = False
        self.errors: list[str] = []
        self.pending: list[str] = []
        self.warnings: list[str] = []

    def hard(self, message: str) -> None:
        self.errors.append(message)

    def require(self, condition: bool, message: str) -> None:
        if not condition:
            (self.pending if self.allow_draft else self.errors).append(message)

    def complete_only(self, message: str) -> None:
        (self.errors if self.require_complete else self.warnings).append(message)


def local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1] if "}" in name else name


def is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_int(value: Any, minimum: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def locate(raw: str, base: Path) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (base / path).resolve()


def load_json(path: Path, rep: Report, label: str) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        rep.hard(f"{label}: 无法读取 JSON：{path}（{exc}）")
        return None


def check_file(path: Path, rep: Report, label: str) -> bool:
    if not path.is_file():
        rep.require(False, f"{label}: 文件不存在：{path}")
        return False
    try:
        if path.stat().st_size <= 0:
            rep.require(False, f"{label}: 文件为空：{path}")
            return False
    except OSError as exc:
        rep.hard(f"{label}: 无法读取文件信息：{path}（{exc}）")
        return False
    return True


def check_style(data: Any, rep: Report) -> str | None:
    if not isinstance(data, dict):
        rep.hard("样式配置: 顶层必须是对象")
        return None
    if data.get("schema_version") != 1:
        rep.hard("样式配置: schema_version 必须为 1")
    version = data.get("version")
    if not is_text(version):
        rep.hard("样式配置: 缺少 version")
        return None
    ref = data.get("primary_reference")
    if ref is not None and not isinstance(ref, str):
        rep.hard("样式配置: primary_reference 必须为字符串或 null")
    for key in STYLE_KEYS:
        items = data.get(key)
        if not isinstance(items, list):
            rep.hard(f"样式配置: {key} 必须为数组")
            continue
        seen: set[str] = set()
        for index, item in enumerate(items):
            label = f"样式配置 {key}[{index}]"
            if not isinstance(item, dict):
                rep.hard(f"{label}: 必须是对象")
                continue
            role = item.get("role")
            basis = item.get("basis")
            status = item.get("status")
            if not is_text(role):
                rep.hard(f"{label}: 缺少 role")
            elif role in seen:
                rep.hard(f"{label}: role 重复：{role}")
            else:
                seen.add(role)
            if not is_text(basis):
                rep.hard(f"{label}: 缺少 basis")
            if status not in {"explicit", "confirmed", "derived", "unresolved"}:
                rep.hard(f"{label}: status 非法")
                continue
            if status == "unresolved":
                rep.complete_only(f"{label}: 样式仍未解决（{role}）")
                continue
            if key == "colors":
                value = item.get("value")
                if not isinstance(value, str) or not re.fullmatch(
                    r"(#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?|none|transparent|currentColor)", value
                ):
                    rep.hard(f"{label}: 颜色取值非法")
            elif key == "fonts":
                if not is_text(item.get("family")):
                    rep.hard(f"{label}: 缺少 family")
                size = item.get("size_px")
                if not (is_number(size) and size > 0):
                    rep.hard(f"{label}: size_px 必须为正数")
                weight = item.get("weight")
                if weight is not None and not (is_int(weight, 1) or is_text(weight)):
                    rep.hard(f"{label}: weight 必须为正整数或字符串")
            elif key == "strokes":
                width = item.get("width_px")
                if not (is_number(width) and width > 0):
                    rep.hard(f"{label}: width_px 必须为正数")
                dash = item.get("dash", [])
                if not isinstance(dash, list) or any(
                    not (is_number(value) and value >= 0) for value in dash
                ):
                    rep.hard(f"{label}: dash 必须为非负数数组")
            elif key == "icons":
                if not is_text(item.get("shape")):
                    rep.hard(f"{label}: 缺少 shape")
            else:
                if not is_text(item.get("rule")):
                    rep.hard(f"{label}: 缺少 rule")
    changelog = data.get("changelog")
    if changelog is not None and not isinstance(changelog, list):
        rep.hard("样式配置: changelog 必须为数组")
    return version


def parse_length(value: str | None) -> float | None:
    if not value:
        return None
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(?:px)?\s*", value)
    return float(match.group(1)) if match else None


def ratio_close(left: float, right: float) -> bool:
    return abs(left - right) / max(abs(right), 1e-9) <= 0.02


def check_png(path: Path, width: int | None, height: int | None, rep: Report, label: str) -> None:
    try:
        with path.open("rb") as handle:
            head = handle.read(24)
    except OSError as exc:
        rep.hard(f"{label}: 无法读取预览：{exc}")
        return
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        rep.require(False, f"{label}: 不是有效的 PNG 文件")
        return
    actual_width, actual_height = struct.unpack(">II", head[16:24])
    if width is not None and height is not None:
        rep.require(
            actual_width == width and actual_height == height,
            f"{label}: PNG 尺寸 {actual_width}x{actual_height} 与清单 {width}x{height} 不一致",
        )


def check_svg(
    path: Path,
    figure: dict[str, Any],
    expected_nodes: set[str],
    style_version: str | None,
    base: Path,
    rep: Report,
) -> dict[tuple[str, str, str], int]:
    figure_id = str(figure.get("figure_id", "?"))
    label = f"SVG {figure_id}"
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        rep.hard(f"{label}: 无法解析：{path}（{exc}）")
        return {}
    if local_name(root.tag) != "svg":
        rep.hard(f"{label}: 根元素不是 svg")
        return {}

    layout = figure.get("layout")
    actual_layout = root.attrib.get("data-layout")
    rep.require(
        isinstance(layout, str) and actual_layout == layout,
        f"{label}: data-layout={actual_layout!r} 与清单 {layout!r} 不一致",
    )
    if style_version is not None:
        actual_version = root.attrib.get("data-style-version")
        rep.require(
            actual_version == style_version,
            f"{label}: data-style-version={actual_version!r} 与清单样式版本不一致",
        )

    parent = {child: node for node in root.iter() for child in node}
    id_map: dict[str, ET.Element] = {}
    for element in root.iter():
        value = element.attrib.get("id")
        if value:
            if value in id_map:
                rep.hard(f"{label}: SVG id 重复：{value}")
            id_map[value] = element

    def under_hidden(element: ET.Element) -> bool:
        current: ET.Element | None = element
        while current is not None:
            if local_name(current.tag).lower() in HIDDEN:
                return True
            current = parent.get(current)
        return False

    def nearest_node(element: ET.Element) -> str | None:
        current: ET.Element | None = element
        while current is not None:
            node_id = current.attrib.get("data-node-id")
            if node_id:
                return node_id
            current = parent.get(current)
        return None

    node_ids: set[str] = set()
    for element in root.iter():
        node_id = element.attrib.get("data-node-id")
        if node_id:
            if node_id in node_ids:
                rep.hard(f"{label}: 节点标记重复：{node_id}")
            node_ids.add(node_id)
    missing_nodes = sorted(expected_nodes - node_ids)
    extra_nodes = sorted(node_ids - expected_nodes)
    if missing_nodes:
        rep.require(False, f"{label}: 缺少节点标记：{', '.join(missing_nodes)}")
    if extra_nodes:
        rep.require(False, f"{label}: 存在未登记节点标记：{', '.join(extra_nodes)}")

    texts = {
        normalize_text("".join(element.itertext()))
        for element in root.iter()
        if local_name(element.tag) == "text"
    }
    locked = figure.get("locked_text", [])
    if not isinstance(locked, list):
        rep.hard(f"{label}: locked_text 必须为数组")
        locked = []
    for index, item in enumerate(locked):
        item_label = f"{label}: locked_text[{index}]"
        if not isinstance(item, dict):
            rep.hard(f"{item_label}: 必须是对象")
            continue
        value = item.get("text")
        mode = item.get("mode")
        if not is_text(value):
            rep.hard(f"{item_label}: 缺少 text")
            continue
        wanted = normalize_text(value)
        if mode == "svg_text":
            rep.require(wanted in texts, f"{label}: SVG 文本中找不到锁定内容：{wanted}")
        elif mode == "raster_locked":
            layer_id = item.get("layer_id")
            source = item.get("source")
            if not is_text(layer_id):
                rep.hard(f"{item_label}: raster_locked 需要 layer_id")
                continue
            if not is_text(source):
                rep.hard(f"{item_label}: raster_locked 需要 source")
                continue
            if not locate(source, base).is_file():
                rep.require(False, f"{item_label}: 锁定来源不存在：{source}")
            layer = id_map.get(layer_id)
            if layer is None:
                rep.require(False, f"{label}: 找不到栅格锁定图层 {layer_id}")
                continue
            if layer.attrib.get("data-locked-layer") != "raster":
                rep.require(False, f"{label}: 图层 {layer_id} 未标记 data-locked-layer=raster")
                continue
            if under_hidden(layer):
                rep.require(False, f"{label}: 栅格锁定图层 {layer_id} 位于隐藏容器内")
                continue
            if not any(local_name(element.tag) == "image" for element in layer.iter()):
                rep.require(False, f"{label}: 锁定图层 {layer_id} 内没有 image")
                continue
            if any(
                local_name(element.tag) == "text"
                and normalize_text("".join(element.itertext())) == wanted
                for element in layer.iter()
            ):
                rep.require(
                    False,
                    f"{label}: 锁定标签 {wanted} 在栅格图层 {layer_id} 内又被写成 text，可能重复显示",
                )
        else:
            rep.hard(f"{item_label}: mode 必须为 svg_text 或 raster_locked")

    placements: dict[tuple[str, str, str], int] = {}
    for element in root.iter():
        asset_id = element.attrib.get("data-asset-id")
        if not asset_id or under_hidden(element):
            continue
        node_id = nearest_node(element)
        if not node_id:
            rep.require(False, f"{label}: 素材 {asset_id} 不在任何 data-node-id 分组内")
            continue
        key = (figure_id, node_id, asset_id)
        placements[key] = placements.get(key, 0) + 1

    width = parse_length(root.attrib.get("width"))
    height = parse_length(root.attrib.get("height"))
    svg_ratio = width / height if width and height else None
    view_box = root.attrib.get("viewBox")
    view_ratio = None
    if view_box:
        parts = [part for part in re.split(r"[\s,]+", view_box.strip()) if part]
        if len(parts) == 4:
            try:
                numbers = [float(part) for part in parts]
                if numbers[2] > 0 and numbers[3] > 0:
                    view_ratio = numbers[2] / numbers[3]
            except ValueError:
                view_ratio = None
    if svg_ratio is None:
        svg_ratio = view_ratio
    rep.require(svg_ratio is not None, f"{label}: 缺少可解析的尺寸或 viewBox")
    figure_width = figure.get("width_px")
    figure_height = figure.get("height_px")
    if svg_ratio is not None and is_int(figure_width) and is_int(figure_height):
        rep.require(
            ratio_close(svg_ratio, figure_width / figure_height),
            f"{label}: SVG 宽高比与清单预览尺寸不一致",
        )

    for element in root.iter():
        for key, value in element.attrib.items():
            if local_name(key) != "href":
                continue
            if value.startswith(("#", "data:", "http:", "https:", "mailto:", "tel:")):
                continue
            if not locate(value, path.parent).is_file():
                rep.require(False, f"{label}: 引用了不存在的本地文件：{value}")
    return placements


def has_dotted(obj: Any, dotted: str) -> bool:
    current = obj
    for part in dotted.split("."):
        if not part or not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def run(args: argparse.Namespace) -> int:
    rep = Report(args.allow_draft)
    manifest_path = Path(args.manifest).resolve()
    if not manifest_path.is_file():
        print(f"FAIL: 清单不存在：{manifest_path}", file=sys.stderr)
        return 2
    base = Path(args.base).resolve() if args.base else manifest_path.parent
    data = load_json(manifest_path, rep, "清单")
    if data is None:
        for item in rep.errors:
            print(f"ERROR: {item}", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print("FAIL: 清单顶层必须是对象", file=sys.stderr)
        return 1

    if data.get("schema_version") != 1:
        rep.hard("清单: schema_version 必须为 1")
    case_id = data.get("case_id")
    if not is_text(case_id):
        rep.hard("清单: case_id 必须为非空字符串")
    status = data.get("run_status")
    if status not in {"draft", "complete", "limited"}:
        rep.hard("清单: run_status 必须为 draft、complete 或 limited")
    rep.require_complete = status == "complete"
    if status == "draft":
        rep.require(False, "清单: run_status 仍为 draft")

    style_raw = data.get("style")
    style_path = locate(style_raw, base) if is_text(style_raw) else None
    if style_path is None:
        rep.hard("清单: 缺少 style 路径")
    style_version = None
    if style_path is not None and check_file(style_path, rep, "样式配置"):
        style_data = load_json(style_path, rep, "样式配置")
        if style_data is not None:
            style_version = check_style(style_data, rep)
    declared_version = data.get("style_version")
    if not is_text(declared_version):
        rep.hard("清单: 缺少 style_version")
    elif style_version is not None and declared_version != style_version:
        rep.hard(f"清单: style_version={declared_version} 与样式文件版本 {style_version} 不一致")

    assets = data.get("assets", [])
    assets_by_id: dict[str, dict[str, Any]] = {}
    if not isinstance(assets, list):
        rep.hard("清单: assets 必须为数组")
        assets = []
    for index, asset in enumerate(assets):
        label = f"asset[{index}]"
        if not isinstance(asset, dict):
            rep.hard(f"{label}: 必须是对象")
            continue
        asset_id = asset.get("asset_id")
        if not is_text(asset_id):
            rep.hard(f"{label}: 缺少 asset_id")
            continue
        if asset_id in assets_by_id:
            rep.hard(f"{label}: asset_id 重复：{asset_id}")
            continue
        assets_by_id[asset_id] = asset
        if not is_text(asset.get("role")) or not is_text(asset.get("handling")):
            rep.hard(f"{label}: 缺少 role 或 handling")
        raw_path = asset.get("path")
        want_hash = asset.get("sha256")
        if not isinstance(want_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", want_hash):
            rep.hard(f"{label}: sha256 必须为 64 位十六进制")
            want_hash = None
        if not is_text(raw_path):
            rep.hard(f"{label}: 缺少 path")
            continue
        asset_path = locate(raw_path, base)
        if check_file(asset_path, rep, f"素材 {asset_id}") and want_hash is not None:
            digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()
            rep.require(
                digest.lower() == want_hash.lower(),
                f"素材 {asset_id}: SHA-256 与清单不一致",
            )

    figures = data.get("figures", [])
    if not isinstance(figures, list):
        rep.hard("清单: figures 必须为数组")
        figures = []
    if status == "complete" and not figures:
        rep.complete_only("清单: complete 状态至少需要一张图稿")
    figures_by_id: dict[str, dict[str, Any]] = {}
    figures_nodes: dict[str, set[str]] = {}
    actual_counts: dict[tuple[str, str, str], int] = {}
    raster_figures: set[str] = set()
    for index, figure in enumerate(figures):
        label = f"figure[{index}]"
        if not isinstance(figure, dict):
            rep.hard(f"{label}: 必须是对象")
            continue
        figure_id = figure.get("figure_id")
        if not is_text(figure_id):
            rep.hard(f"{label}: 缺少 figure_id")
            continue
        if figure_id in figures_by_id:
            rep.hard(f"{label}: figure_id 重复：{figure_id}")
            continue
        figures_by_id[figure_id] = figure
        if not isinstance(figure.get("layout"), str) or not figure.get("layout", "").strip():
            rep.hard(f"图 {figure_id}: 缺少 layout")
        for field in ("width_px", "height_px"):
            if not is_int(figure.get(field)):
                rep.hard(f"图 {figure_id}: {field} 必须为正整数像素尺寸")
        source = figure.get("source")
        if source is not None:
            if not is_text(source):
                rep.hard(f"图 {figure_id}: source 必须为路径字符串或 null")
            elif not locate(source, base).is_file():
                rep.require(False, f"图 {figure_id}: 来源文件不存在：{source}")

        expected_nodes: set[str] = set()
        nodes = figure.get("nodes", [])
        if not isinstance(nodes, list):
            rep.hard(f"图 {figure_id}: nodes 必须为数组")
            nodes = []
        for node_index, node in enumerate(nodes):
            if not isinstance(node, dict) or not is_text(node.get("node_id")):
                rep.hard(f"图 {figure_id}: nodes[{node_index}] 缺少 node_id")
                continue
            node_id = node["node_id"]
            if node_id in expected_nodes:
                rep.hard(f"图 {figure_id}: node_id 重复：{node_id}")
            expected_nodes.add(node_id)
        figures_nodes[figure_id] = expected_nodes

        locked = figure.get("locked_text", [])
        if not isinstance(locked, list):
            rep.hard(f"图 {figure_id}: locked_text 必须为数组")
        else:
            for item in locked:
                if isinstance(item, dict) and item.get("mode") == "raster_locked":
                    raster_figures.add(figure_id)

        svg_raw = figure.get("svg")
        svg_path = locate(svg_raw, base) if is_text(svg_raw) else None
        if svg_path is None:
            rep.hard(f"图 {figure_id}: 缺少 svg 主稿路径")
        elif check_file(svg_path, rep, f"图 {figure_id} SVG"):
            placements = check_svg(svg_path, figure, expected_nodes, style_version, base, rep)
            for key, count in placements.items():
                actual_counts[key] = actual_counts.get(key, 0) + count

        preview_raw = figure.get("preview")
        preview_path = locate(preview_raw, base) if is_text(preview_raw) else None
        if preview_path is None:
            rep.hard(f"图 {figure_id}: 缺少 preview 路径")
        elif check_file(preview_path, rep, f"图 {figure_id} 预览"):
            width = figure.get("width_px") if is_int(figure.get("width_px")) else None
            height = figure.get("height_px") if is_int(figure.get("height_px")) else None
            check_png(preview_path, width, height, rep, f"图 {figure_id}")

    bindings = data.get("bindings", [])
    if not isinstance(bindings, list):
        rep.hard("清单: bindings 必须为数组")
        bindings = []
    declared_keys: set[tuple[str, str, str]] = set()
    for index, binding in enumerate(bindings):
        label = f"binding[{index}]"
        if not isinstance(binding, dict):
            rep.hard(f"{label}: 必须是对象")
            continue
        figure_id = binding.get("figure_id")
        node_id = binding.get("node_id")
        asset_id = binding.get("asset_id")
        if not all(is_text(value) for value in (figure_id, node_id, asset_id)):
            rep.hard(f"{label}: figure_id、node_id、asset_id 均须为非空字符串")
            continue
        key = (figure_id, node_id, asset_id)
        if key in declared_keys:
            rep.hard(f"{label}: 绑定重复：{figure_id}/{node_id}/{asset_id}")
        declared_keys.add(key)
        if figure_id not in figures_by_id:
            rep.hard(f"{label}: 未登记图稿 {figure_id}")
        elif node_id not in figures_nodes.get(figure_id, set()):
            rep.hard(f"{label}: 节点 {node_id} 不在图 {figure_id} 的 nodes 中，属悬空绑定")
        if asset_id not in assets_by_id:
            rep.hard(f"{label}: 未登记素材 {asset_id}")
        expected = binding.get("expected_count")
        observed = binding.get("observed_count")
        if not is_int(expected, 0):
            rep.hard(f"{label}: expected_count 必须为非负整数")
        if not is_int(observed, 0):
            rep.require(False, f"{label}: observed_count 尚未填写为非负整数")
        actual = actual_counts.get(key, 0)
        if is_int(expected, 0):
            rep.require(
                actual == expected,
                f"绑定 {figure_id}/{node_id}/{asset_id}: SVG 实际出现 {actual} 次，预期 {expected} 次",
            )
            if is_int(observed, 0):
                rep.require(
                    observed == actual,
                    f"绑定 {figure_id}/{node_id}/{asset_id}: observed_count={observed} 与实际 {actual} 不一致",
                )
    for key, count in sorted(actual_counts.items()):
        if key not in declared_keys:
            rep.require(
                False,
                f"SVG 中出现未声明绑定：{key[0]}/{key[1]}/{key[2]}（{count} 次）",
            )

    deliverables = data.get("deliverables", [])
    if not isinstance(deliverables, list):
        rep.hard("清单: deliverables 必须为数组")
        deliverables = []
    deliverable_paths: set[Path] = set()
    for index, item in enumerate(deliverables):
        label = f"deliverable[{index}]"
        if not isinstance(item, dict):
            rep.hard(f"{label}: 必须是对象")
            continue
        raw_path = item.get("path")
        if not is_text(raw_path):
            rep.hard(f"{label}: 缺少 path")
            continue
        path = locate(raw_path, base)
        if path in deliverable_paths:
            rep.hard(f"{label}: 交付路径重复：{path}")
        deliverable_paths.add(path)
        required = item.get("required")
        if not isinstance(required, bool):
            rep.hard(f"{label}: required 必须为布尔值")
        elif required:
            check_file(path, rep, f"交付文件 {path.name}")
    if rep.require_complete and style_path is not None and style_path not in deliverable_paths:
        rep.complete_only("清单: 最终样式配置未登记为交付物")

    result_raw = args.result if args.result else data.get("result_path")
    result_path = locate(result_raw, base) if is_text(result_raw) else None
    if result_path is None:
        rep.hard("清单: 缺少 result_path")
    elif check_file(result_path, rep, "结果文件"):
        result = load_json(result_path, rep, "结果文件")
        if isinstance(result, dict):
            result_case = result.get("case_id")
            if is_text(case_id):
                rep.require(
                    result_case == case_id,
                    f"结果文件: case_id={result_case!r} 与清单 {case_id!r} 不一致",
                )
            contract = data.get("result_contract")
            fields = contract.get("required_fields") if isinstance(contract, dict) else None
            if not isinstance(fields, list) or not fields:
                rep.hard("清单: result_contract.required_fields 必须为非空数组")
            else:
                for field in fields:
                    if not is_text(field):
                        rep.hard("清单: required_fields 只能包含字符串")
                    elif not has_dotted(result, field):
                        rep.require(False, f"结果文件: 缺少强制字段 {field}")
        elif result is not None:
            rep.hard("结果文件: 顶层必须是对象")

    review = data.get("review")
    if not isinstance(review, dict):
        rep.hard("清单: review 必须为对象")
        review = {}
    notes = review.get("notes")
    if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
        rep.hard("清单: review.notes 必须为字符串数组")
        notes = []
    if "visual_checked" in review:
        rep.warnings.append("review.visual_checked 已弃用，请使用 review.figures 的逐图记录")
    fig_reviews = review.get("figures")
    if not isinstance(fig_reviews, dict):
        rep.require(False, "review.figures 必须为对象")
        fig_reviews = {}
    for figure_id in fig_reviews:
        if figure_id not in figures_by_id:
            rep.hard(f"review.figures 含未登记图稿：{figure_id}")
    for figure_id in figures_by_id:
        item = fig_reviews.get(figure_id)
        if not isinstance(item, dict):
            rep.require(False, f"图 {figure_id}: 缺少逐图视觉核对记录 review.figures.{figure_id}")
            continue
        for key in ("content", "bindings", "style"):
            value = item.get(key)
            if value not in STATUSES:
                rep.hard(f"图 {figure_id}: review.{key} 必须为 passed、failed 或 not_checked")
            elif value != "passed":
                rep.require(False, f"图 {figure_id}: {key} 视觉核对状态为 {value}")
        limitations = item.get("limitations", [])
        if not isinstance(limitations, list) or any(not isinstance(x, str) for x in limitations):
            rep.hard(f"图 {figure_id}: review.limitations 必须为字符串数组")
        if figure_id in raster_figures and item.get("content") != "passed":
            rep.require(False, f"图 {figure_id}: 使用栅格锁定标签，content 必须实际核对为 passed")
    if status == "limited" and not any(note.strip() for note in notes):
        rep.require(False, "清单: limited 状态必须在 review.notes 说明限制")

    for item in rep.warnings:
        print(f"NOTICE: {item}", file=sys.stderr)
    if rep.errors:
        print("FAIL", file=sys.stderr)
        for item in rep.errors:
            print(f"ERROR: {item}", file=sys.stderr)
    elif rep.pending:
        title = "LIMITED" if status == "limited" else "DRAFT CHECK PASSED (存在未完成项)"
        print(title)
        for item in rep.pending:
            print(f"PENDING: {item}")
    else:
        print("PASS: 结构、文件、计数标记、文本和结果契约检查通过")
        print("注意：素材视觉身份、科学含义和跨图风格仍须视觉核对。")
    return 1 if rep.errors else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="系列图清单 JSON")
    parser.add_argument("--base", help="相对路径基准；默认使用清单所在目录")
    parser.add_argument("--result", help="覆盖清单中的 result_path")
    parser.add_argument("--allow-draft", action="store_true", help="生成过程中的初步检查")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
