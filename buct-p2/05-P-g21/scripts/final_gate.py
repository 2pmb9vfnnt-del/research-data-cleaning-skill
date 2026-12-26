#!/usr/bin/env python3
"""Final delivery gate: reports, freshness, output confinement, baseline and delivery matrix."""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from series import collect_paths, load_json, resolve_path, save_json

ASPECTS = ("nodes", "connections", "direction", "regions")
COMPLETE = {"complete", "completed", "success", "passed"}
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def under(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def present(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value) and all(present(item) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(present(item) for item in value.values())
    return False


def newer(paths, report):
    stamp = report.stat().st_mtime_ns
    return [str(p) for p in paths if p.exists() and p.stat().st_mtime_ns > stamp]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def derive_matrix(figures, base):
    rows = []
    for figure in figures:
        if not isinstance(figure, dict) or not isinstance(figure.get("id"), str):
            continue
        for kind in ("svg", "png"):
            value = figure.get(kind)
            if isinstance(value, str) and value.strip():
                path = resolve_path(value, base).resolve()
                rows.append({
                    "figure_id": figure["id"], "filename": path.name, "format": kind,
                    "required": True, "path": str(path),
                })
    return rows


def validate_delivery(plan, figures, base, out_root, require, fail):
    raw = plan.get("delivery_matrix")
    if raw is None:
        if require:
            fail("delivery_matrix", "series_plan.json needs delivery_matrix with filenames, formats and PNG obligations")
        raw = derive_matrix(figures, base)
    if not isinstance(raw, list):
        fail("delivery_matrix", "delivery_matrix must be a list")
        return []
    fig_ids = {f.get("id") for f in figures if isinstance(f, dict) and isinstance(f.get("id"), str)}
    rows, by = [], {}
    for index, row in enumerate(raw):
        label = f"delivery_matrix[{index}]"
        if not isinstance(row, dict):
            fail("delivery_matrix", f"{label} must be an object")
            continue
        fid, fmt, filename, path, required = (
            row.get("figure_id"), row.get("format"), row.get("filename"), row.get("path"), row.get("required"),
        )
        if not isinstance(fid, str) or fid not in fig_ids:
            fail("delivery_matrix", f"{label}: unknown figure_id {fid!r}")
            continue
        if fmt not in ("svg", "png"):
            fail("delivery_matrix", f"{label}: format must be svg or png")
            continue
        if not isinstance(required, bool):
            fail("delivery_matrix", f"{label}: required must be boolean")
            continue
        if not isinstance(filename, str) or not filename.strip() or Path(filename).name != filename:
            fail("delivery_matrix", f"{label}: filename must be a non-empty basename")
            continue
        if Path(filename).suffix.lower() != "." + fmt:
            fail("delivery_matrix", f"{label}: filename extension must match format")
            continue
        if not isinstance(path, str) or not path.strip():
            fail("delivery_matrix", f"{label}: needs path")
            continue
        resolved = resolve_path(path, base).resolve()
        if resolved.name != filename:
            fail("delivery_matrix", f"{label}: path basename differs from filename")
            continue
        if not under(resolved, out_root):
            fail("path_escape", f"{label}: path is outside output_root: {resolved}")
            continue
        if fmt == "svg" and not required:
            fail("delivery_matrix", f"{label}: SVG delivery must be required")
        entry = by.setdefault(fid, {})
        if fmt in entry:
            fail("delivery_matrix", f"{label}: duplicate {fmt} row for {fid}")
            continue
        entry[fmt] = {"path": str(resolved), "required": required}
        if required:
            if not resolved.is_file() or resolved.stat().st_size == 0:
                fail("artifact_file", f"{label}: required {fmt} is missing, not a file, or empty: {resolved}")
            elif fmt == "svg":
                try:
                    root = ET.parse(resolved).getroot()
                except Exception as exc:
                    fail("delivery_format", f"{label}: SVG cannot be parsed: {exc}")
                else:
                    if local_name(root.tag) != "svg":
                        fail("delivery_format", f"{label}: file root is not <svg>")
            else:
                try:
                    with resolved.open("rb") as fh:
                        signature = fh.read(8)
                except OSError as exc:
                    fail("delivery_format", f"{label}: cannot read PNG: {exc}")
                else:
                    if signature != PNG_SIG:
                        fail("delivery_format", f"{label}: file does not have a PNG signature")
        rows.append({
            "figure_id": fid, "filename": filename, "format": fmt,
            "required": required, "path": str(resolved),
        })
    for figure in figures:
        if not isinstance(figure, dict) or not isinstance(figure.get("id"), str):
            continue
        fid = figure["id"]
        entry = by.get(fid)
        if not entry:
            fail("delivery_matrix", f"{fid}: no delivery rows")
            continue
        if "svg" not in entry:
            fail("delivery_matrix", f"{fid}: missing required SVG row")
        svg_value = figure.get("svg")
        if not isinstance(svg_value, str) or not svg_value.strip():
            fail("delivery_matrix", f"{fid}: figures[].svg is required")
        else:
            svg_path = resolve_path(svg_value, base).resolve()
            if "svg" in entry and entry["svg"]["path"] != str(svg_path):
                fail("delivery_matrix", f"{fid}: figures[].svg differs from delivery_matrix SVG path")
        png_value = figure.get("png")
        if isinstance(png_value, str) and png_value.strip():
            png_path = resolve_path(png_value, base).resolve()
            if "png" not in entry:
                fail("delivery_matrix", f"{fid}: figures[].png has no PNG delivery row")
            elif entry["png"]["path"] != str(png_path):
                fail("delivery_matrix", f"{fid}: figures[].png differs from delivery_matrix PNG path")
            elif not entry["png"]["required"]:
                fail("delivery_matrix", f"{fid}: figures[].png must be required in delivery_matrix")
        elif "png" in entry and entry["png"]["required"]:
            fail("delivery_matrix", f"{fid}: PNG is required by matrix but figures[].png is missing")
    return rows


def evaluate(args):
    errors = []

    def fail(code, detail):
        errors.append({"code": code, "detail": detail})

    try:
        plan = load_json(args.plan)
        case = load_json(args.case)
        style = load_json(args.style)
        amap = load_json(args.map)
        result = load_json(args.result)
        reconciliation = load_json(args.reconciliation)
        audit = load_json(args.audit)
    except Exception as exc:
        return {"ok": False, "case_id": None, "errors": [{"code": "read", "detail": str(exc)}]}

    loaded = {
        "plan": plan, "case": case, "style": style, "asset_map": amap,
        "result": result, "case_reconciliation": reconciliation, "series_audit": audit,
    }
    for label, value in loaded.items():
        if not isinstance(value, dict):
            fail("json_type", f"{label} must be a JSON object")
    if errors:
        return {"ok": False, "case_id": None, "errors": errors}

    plan_path = Path(args.plan).resolve()
    case_path = Path(args.case).resolve()
    style_path = Path(args.style).resolve()
    map_path = Path(args.map).resolve()
    result_path = Path(args.result).resolve()
    rec_path = Path(args.reconciliation).resolve()
    audit_path = Path(args.audit).resolve()

    case_id = case.get("case_id")
    if not isinstance(case_id, str) or not case_id.strip():
        fail("case_id", "case.json needs a non-empty string case_id")
    else:
        for label, obj in loaded.items():
            if obj.get("case_id") != case_id:
                fail("case_id", f"{label} case_id {obj.get('case_id')!r} != {case_id!r}")

    case_root = case.get("output_root")
    if isinstance(case_root, str) and case_root.strip():
        expected_root = resolve_path(case_root, case_path.parent).resolve()
    else:
        expected_root = Path("/app/output").resolve()
    declared_root = plan.get("output_root")
    if not isinstance(declared_root, str) or not declared_root.strip():
        fail("output_root", "series_plan.json needs output_root")
        root = expected_root
    else:
        root = resolve_path(declared_root, plan_path.parent).resolve()
        if root != expected_root:
            fail("output_root", f"plan output_root {root} != expected {expected_root}")
            root = expected_root
    if root == Path("/"):
        fail("output_root", "output_root cannot be the filesystem root")
    if not root.is_dir():
        fail("output_root", f"output_root is not an existing directory: {root}")

    for label, path in (("style.json", style_path), ("asset_map.json", map_path), ("result.json", result_path)):
        if not under(path, root):
            fail("path_escape", f"{label} is outside output_root: {path}")

    artifacts = []

    def output_path(value, base, label, require_file=False):
        if not isinstance(value, str) or not value.strip():
            fail("path", f"{label} needs a non-empty path")
            return None
        text = value.split("#", 1)[0].strip()
        if not text:
            fail("path", f"{label} needs a path before '#': {value!r}")
            return None
        path = resolve_path(text, base).resolve()
        if not under(path, root):
            fail("path_escape", f"{label} is outside output_root: {path}")
            return None
        if require_file and (not path.is_file() or path.stat().st_size == 0):
            fail("artifact_file", f"{label} is missing, not a file, or empty: {path}")
        artifacts.append(path)
        return path

    figures = plan.get("figures")
    if not isinstance(figures, list) or not figures:
        fail("figures", "plan.figures must be a non-empty list")
        figures = []
    for figure in figures:
        if not isinstance(figure, dict) or not figure.get("id"):
            fail("figure", "each figure needs an id")
            continue
        fid = figure["id"]
        for key in ("svg", "png"):
            if figure.get(key):
                output_path(figure[key], plan_path.parent, f"{fid}.{key}", require_file=True)
        preserve = figure.get("preserve")
        if not isinstance(preserve, dict):
            fail("baseline", f"{fid}: preserve must be an object")
            continue
        baseline = preserve.get("baseline")
        if not isinstance(baseline, dict):
            fail("baseline", f"{fid}: preserve.baseline must be an object")
            continue
        visual = preserve.get("visual_checks")
        if not isinstance(visual, list) or not visual:
            fail("baseline", f"{fid}: preserve.visual_checks must be a non-empty list")
            visual = []
        checks = plan.get("checks") if isinstance(plan.get("checks"), list) else []
        by_id = {
            str(item.get("requirement_id")): item
            for item in checks if isinstance(item, dict) and item.get("requirement_id")
        }
        for aspect in ASPECTS:
            value = baseline.get(aspect)
            if not present(value):
                fail("baseline", f"{fid}: preserve.baseline.{aspect} must be non-empty")
            item = f"baseline.{aspect}"
            rid = f"{fid}.{item}"
            if item not in visual and rid not in visual:
                fail("baseline_check", f"{fid}: preserve.visual_checks must include {item!r}")
            check = by_id.get(rid)
            if check is None:
                fail("baseline_check", f"{fid}: missing check {rid!r}")
                continue
            if check.get("figure_id") != fid or check.get("method") != "visual":
                fail("baseline_check", f"{rid}: must use figure_id={fid!r} and method='visual'")
            if check.get("result") != "pass":
                fail("baseline_check", f"{rid}: result must be 'pass', got {check.get('result')!r}")

    matrix = validate_delivery(
        plan, figures, plan_path.parent, root,
        bool(getattr(args, "require_delivery_matrix", False)), fail,
    )
    artifacts.extend(Path(row["path"]) for row in matrix if row.get("path"))

    instances = amap.get("instances")
    if not isinstance(instances, list):
        fail("asset_map", "asset_map.instances must be a list")
        instances = []
    for index, inst in enumerate(instances):
        if not isinstance(inst, dict):
            fail("asset_map", f"instances[{index}] must be an object")
            continue
        label = f"instances[{index}]"
        if inst.get("asset_path"):
            output_path(inst["asset_path"], map_path.parent, f"{label}.asset_path", require_file=True)
        if inst.get("output_location"):
            output_path(inst["output_location"], map_path.parent, f"{label}.output_location")

    inventory = plan.get("input_inventory")
    input_roots = []
    if isinstance(inventory, dict) and isinstance(inventory.get("scan_roots"), list):
        for item in inventory["scan_roots"]:
            if isinstance(item, str) and item.strip():
                input_roots.append(resolve_path(item, plan_path.parent).resolve())
    allowed_roots = [root] + input_roots
    result_paths = []
    collect_paths(result, result_paths)
    for value in result_paths:
        path = resolve_path(value, result_path.parent).resolve()
        if not any(under(path, allowed) for allowed in allowed_roots):
            fail("path_escape", f"result path is outside output_root and input roots: {value}")
        elif under(path, root):
            artifacts.append(path)

    if reconciliation.get("ok") is not True:
        fail("reconciliation_failed", "case_reconciliation.json is not ok")
    if reconciliation.get("errors"):
        fail("reconciliation_failed", f"case_reconciliation.json has errors: {reconciliation['errors']}")
    if audit.get("ok") is not True:
        fail("audit_failed", "series_audit.json is not ok")
    if audit.get("errors"):
        fail("audit_failed", f"series_audit.json has errors: {audit['errors']}")
    if audit.get("unresolved"):
        fail("audit_failed", f"series_audit.json has unresolved items: {audit['unresolved']}")

    base_inputs = [plan_path, case_path, style_path, map_path, result_path]
    if isinstance(inventory, dict) and isinstance(inventory.get("files"), list):
        for rec in inventory["files"]:
            if isinstance(rec, dict) and isinstance(rec.get("path"), str) and rec["path"].strip():
                base_inputs.append(resolve_path(rec["path"], plan_path.parent).resolve())
    base_inputs = list(dict.fromkeys(base_inputs))
    report_inputs = list(dict.fromkeys(base_inputs + [p for p in artifacts if p.exists()]))
    for path in newer(report_inputs, rec_path):
        fail("stale_reconciliation", f"case_reconciliation.json is older than {path}")
    for path in newer(report_inputs + [rec_path], audit_path):
        fail("stale_audit", f"series_audit.json is older than {path}")

    status_rewritten = None
    if errors and isinstance(result, dict):
        status = str(result.get("status", "")).strip().lower()
        if status in COMPLETE:
            fail("result_status", f"result.json status {result.get('status')!r} is forbidden while gate has errors")
            result["status"] = "blocked"
            if result_path.is_file() and under(result_path, root):
                try:
                    save_json(result_path, result)
                    status_rewritten = "blocked"
                except Exception as exc:
                    fail("result_status_write", f"cannot rewrite result.json status: {exc}")

    return {
        "ok": not errors,
        "case_id": case_id,
        "output_root": str(root),
        "baseline_aspects": list(ASPECTS),
        "delivery_matrix": matrix,
        "artifacts_checked": len(artifacts),
        "status_rewritten": status_rewritten,
        "errors": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the final figure-series delivery gate.")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--style", required=True)
    parser.add_argument("--map", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--reconciliation", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--report")
    parser.add_argument("--require-delivery-matrix", action="store_true")
    args = parser.parse_args(argv)
    report = evaluate(args)
    if args.report:
        save_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
