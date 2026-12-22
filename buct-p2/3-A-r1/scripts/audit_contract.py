#!/usr/bin/env python3
"""Audit cross-field figure contracts not covered by numeric recomputation.

Python 3.9+; standard library only.
Exit codes: 0 no failure, 2 contract or input failure, 1 unexpected error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from csv_io import InputDataError, read_csv

DATA_STATUS = {"included", "plotted"}
NO_ERROR = {"", "none", "na"}
REQ_COLUMNS = {
    "figure_id", "panel_id", "mark_id", "mark_role", "statistic", "status",
    "value_axis", "value_field", "color_field", "color_raw", "color_norm",
    "x_raw", "y_raw", "error_kind", "error_low", "error_high",
}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def text(value):
    return "" if value is None else str(value).strip()


def number(value):
    raw = text(value)
    if not raw:
        return None
    try:
        parsed = float(raw)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def close(a, b, abs_tol, rel_tol):
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


class Checks:
    def __init__(self):
        self.items = []

    def add(self, name, ok, detail="", **extra):
        item = {"name": name, "status": "pass" if ok else "fail", "detail": detail}
        item.update(extra)
        self.items.append(item)


def finalize(report, checks):
    items = checks.items
    passed = sum(1 for item in items if item["status"] == "pass")
    failed = sum(1 for item in items if item["status"] == "fail")
    report["checks"] = items
    report["summary"] = {"checks": len(items), "passed": passed, "failed": failed}
    report["status"] = "failed" if failed else "passed"
    report["limitations"] = [
        "Cross-field contract checks complement, not replace, numeric recomputation in audit_plot.py and audit_color.py.",
        "Panels carrying color_scale must normalize panel.mark to heatmap; heatmap panels must carry color_scale.",
        "For non-count heatmap data marks, value_field must equal non-empty color_field. For statistic=count, both fields may be empty, or both may be non-empty and equal; exactly one empty field fails.",
        "For plotted heatmap data marks, the raw value on value_axis must equal color_raw within the declared tolerance; count heatmap raws must be numeric.",
        "Data status is whitelisted to included or plotted; empty/no-error bounds and missing-color fields are judged on raw CSV text before numeric parsing.",
        "Pixel rendering, captions, statistical tests and membership recomputation are outside this script.",
        "The report records input paths and SHA-256 values so merge_qc.py can detect stale reports.",
    ]
    return report


def heatmap_field_problem(value_field, color_field, statistic):
    if statistic == "count":
        if not value_field and not color_field:
            return None
        if not value_field or not color_field:
            return "count heatmap requires both value_field and color_field empty or both non-empty"
        if value_field != color_field:
            return "heatmap value_field must equal color_field"
        return None
    if not color_field or value_field != color_field:
        return "non-count heatmap requires non-empty color_field equal to value_field"
    return None


def audit(args):
    report = {
        "script": "audit_contract.py",
        "version": "1.2",
        "python_min": "3.9",
        "inputs": {},
        "settings": {
            "abs_tol": args.abs_tol,
            "rel_tol": args.rel_tol,
            "tolerance_rule": "abs(actual-expected) <= max(abs_tol, rel_tol * max(abs(actual), abs(expected)))",
        },
    }
    checks = Checks()
    missing_inputs = []
    for label, value in (("plot_data", args.plot_data), ("manifest", args.manifest)):
        path = Path(value)
        if not path.is_file():
            checks.add("input.%s.exists" % label, False, "missing file: %s" % value)
            missing_inputs.append(label)
        else:
            report["inputs"][label] = {
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
    if missing_inputs:
        return finalize(report, checks)

    manifest_path = Path(args.manifest).resolve()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        checks.add("manifest.json", False, "%s: %s" % (type(exc).__name__, exc))
        return finalize(report, checks)
    if not isinstance(manifest, dict):
        checks.add("manifest.type", False, "top-level JSON value must be an object")
        return finalize(report, checks)

    raw_panels = manifest.get("panels")
    if not isinstance(raw_panels, list):
        checks.add("manifest.panels", False, "panels must be a list")
        raw_panels = []
    panels, panel_bad = {}, []
    for panel in raw_panels:
        if not isinstance(panel, dict):
            panel_bad.append({"reason": "panel is not an object"})
            continue
        key = (text(panel.get("figure_id")), text(panel.get("panel_id")))
        if not key[0] or not key[1]:
            panel_bad.append({"reason": "empty figure_id or panel_id"})
        elif key in panels:
            panel_bad.append({"figure_id": key[0], "panel_id": key[1],
                              "reason": "duplicate panel"})
        else:
            panels[key] = panel
    checks.add("manifest.panels", not panel_bad and bool(panels),
               "%d panels; %d problems" % (len(panels), len(panel_bad)),
               details=panel_bad[:100])

    mark_bad, color_panels = [], set()
    for key, panel in panels.items():
        mark = text(panel.get("mark")).lower()
        has_scale = "color_scale" in panel
        if has_scale:
            color_panels.add(key)
            if mark != "heatmap":
                mark_bad.append({"figure_id": key[0], "panel_id": key[1],
                                 "reason": "color_scale panel requires mark=heatmap",
                                 "actual": mark})
        elif mark == "heatmap":
            mark_bad.append({"figure_id": key[0], "panel_id": key[1],
                             "reason": "heatmap panel requires color_scale"})
    checks.add("heatmap.panel_mark", not mark_bad,
               "%d problems" % len(mark_bad), details=mark_bad[:100])

    try:
        fields, rows = read_csv(args.plot_data)
    except InputDataError as exc:
        checks.add("plot_data.csv_readable", False, str(exc))
        return finalize(report, checks)

    missing_columns = sorted(REQ_COLUMNS - set(fields))
    checks.add("plot_data.columns", not missing_columns,
               "missing: %s" % ", ".join(missing_columns) if missing_columns else "")
    if missing_columns:
        return finalize(report, checks)
    checks.add("plot_data.nonempty", bool(rows), "%d rows" % len(rows))

    status_bad, error_bad, missing_bad = [], [], []
    field_bad, raw_bad = [], []
    count_rows = 0
    for file_row, row in enumerate(rows, start=2):
        mark_id = text(row.get("mark_id")) or "<row %d>" % file_row
        role = text(row.get("mark_role")).lower() or "data"
        status = text(row.get("status")).lower()
        error_kind = text(row.get("error_kind")).lower()
        low_text = text(row.get("error_low"))
        high_text = text(row.get("error_high"))

        if error_kind in NO_ERROR:
            if low_text or high_text:
                error_bad.append({"file_row": file_row, "mark_id": mark_id,
                                  "reason": "no-error row must have empty raw error_low and error_high",
                                  "actual": [low_text, high_text]})
        elif not low_text or not high_text:
            error_bad.append({"file_row": file_row, "mark_id": mark_id,
                              "reason": "error bounds require non-empty raw text when error_kind is set"})

        if status == "missing_color":
            if text(row.get("color_raw")) or text(row.get("color_norm")):
                missing_bad.append({"file_row": file_row, "mark_id": mark_id,
                                    "reason": "missing_color requires empty raw color_raw and color_norm",
                                    "actual": [text(row.get("color_raw")), text(row.get("color_norm"))]})
        elif status == "out_of_range" and text(row.get("color_norm")):
            missing_bad.append({"file_row": file_row, "mark_id": mark_id,
                                "reason": "out_of_range requires empty raw color_norm",
                                "actual": text(row.get("color_norm"))})

        if role != "data":
            continue
        if status not in DATA_STATUS:
            status_bad.append({"file_row": file_row, "mark_id": mark_id,
                               "reason": "data status is not in the whitelist",
                               "expected": sorted(DATA_STATUS), "actual": status})
        key = (text(row.get("figure_id")), text(row.get("panel_id")))
        if key not in color_panels:
            continue

        statistic = text(row.get("statistic")).lower()
        if statistic == "count":
            count_rows += 1
        value_axis = text(row.get("value_axis")).lower()
        value_field = text(row.get("value_field"))
        color_field = text(row.get("color_field"))
        problem = heatmap_field_problem(value_field, color_field, statistic)
        if problem:
            field_bad.append({"file_row": file_row, "mark_id": mark_id,
                              "statistic": statistic, "reason": problem,
                              "expected": color_field, "actual": value_field})
        if value_axis not in ("x", "y"):
            raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                            "reason": "heatmap value_axis must be x or y",
                            "actual": value_axis})
            continue
        value_text = text(row.get(value_axis + "_raw"))
        color_text = text(row.get("color_raw"))
        if not value_text or not color_text:
            raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                            "reason": "heatmap raw value and color_raw must be non-empty",
                            "actual": [value_text, color_text]})
            continue
        value_num, color_num = number(value_text), number(color_text)
        if statistic == "count" and (value_num is None or color_num is None):
            raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                            "reason": "count heatmap raw value and color_raw must be numeric",
                            "actual": [value_text, color_text]})
        elif value_num is not None and color_num is not None:
            if not close(value_num, color_num, args.abs_tol, args.rel_tol):
                raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                                "reason": "heatmap axis raw does not match color_raw",
                                "expected": color_num, "actual": value_num})
        elif value_num is None and color_num is None:
            if value_text != color_text:
                raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                                "reason": "non-numeric heatmap raw text differs",
                                "expected": color_text, "actual": value_text})
        else:
            raw_bad.append({"file_row": file_row, "mark_id": mark_id,
                            "reason": "heatmap raw and color_raw mix numeric and non-numeric text",
                            "actual": [value_text, color_text]})

    checks.add("data.status_whitelist", not status_bad,
               "%d problems" % len(status_bad), details=status_bad[:200])
    checks.add("error_bounds.raw_empty", not error_bad,
               "%d problems" % len(error_bad), details=error_bad[:200])
    checks.add("color.missing_raw_empty", not missing_bad,
               "%d problems" % len(missing_bad), details=missing_bad[:200])
    checks.add("heatmap.color_field_match", not field_bad,
               "%d problems" % len(field_bad), details=field_bad[:200])
    checks.add("heatmap.raw_match", not raw_bad,
               "%d problems" % len(raw_bad), details=raw_bad[:200])
    report["summary_extra"] = {
        "panels_checked": len(panels),
        "color_panels": len(color_panels),
        "plot_rows": len(rows),
        "count_heatmap_rows": count_rows,
    }
    return finalize(report, checks)


def main():
    parser = argparse.ArgumentParser(description="Audit cross-field figure contracts.")
    parser.add_argument("--plot-data", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--abs-tol", type=float, required=True)
    parser.add_argument("--rel-tol", type=float, required=True)
    args = parser.parse_args()
    if args.abs_tol < 0 or args.rel_tol < 0:
        parser.error("tolerances must be non-negative")
    try:
        report = audit(args)
        code = 0 if report["status"] != "failed" else 2
    except Exception as exc:
        report = {
            "script": "audit_contract.py",
            "version": "1.2",
            "python_min": "3.9",
            "status": "error",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "checks": [],
            "summary": {"checks": 0, "passed": 0, "failed": 0},
        }
        code = 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("contract audit status=%s -> %s" % (report.get("status"), args.out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
