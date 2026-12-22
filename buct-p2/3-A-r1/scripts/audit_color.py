#!/usr/bin/env python3
"""Audit numeric color encodings in scientific figure evidence tables.

Python 3.9+; standard library only.
Exit codes: 0 checks complete without failure, 2 verification failure (including
invalid UTF-8, malformed CSV, duplicate headers, wrong field counts, missing or
invalid color_scale.scale and manifest role-binding errors), 1 unexpected error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path

from csv_io import InputDataError, read_csv

PLOTTED = {"included", "plotted"}
NONPLOTTED = {"missing_color", "out_of_range"}
AGG = {"mean", "average", "sum", "median", "sd", "stdev", "std", "min", "max", "value", "raw"}
REQ_PLOT = {
    "figure_id", "panel_id", "mark_id", "mark_role", "statistic",
    "color_field", "color_raw", "color_norm", "n_rows", "n_units", "status",
}
REQ_MEM = {"mark_id", "source_row_id"}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def num(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def integer(value):
    parsed = num(value)
    if parsed is None or not parsed.is_integer():
        return None
    return int(parsed)


def close(a, b, abs_tol, rel_tol):
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def recompute(values, statistic):
    if not values:
        raise ValueError("no observations for statistic")
    if statistic in ("mean", "average"):
        return statistics.mean(values)
    if statistic == "sum":
        return sum(values)
    if statistic == "median":
        return statistics.median(values)
    if statistic in ("sd", "stdev", "std"):
        if len(values) < 2:
            raise ValueError("sample SD requires n >= 2")
        return statistics.stdev(values)
    if statistic == "min":
        return min(values)
    if statistic == "max":
        return max(values)
    if statistic in ("value", "raw"):
        if len(values) != 1:
            raise ValueError("value statistic requires exactly one observation")
        return values[0]
    raise ValueError("unsupported statistic for color: %r" % (statistic,))


def validate_scale(scale):
    if not isinstance(scale, dict):
        raise ValueError("color_scale must be an object")
    vmin, vmax = num(scale.get("vmin")), num(scale.get("vmax"))
    if vmin is None or vmax is None or vmin >= vmax:
        raise ValueError("color_scale vmin/vmax must be finite and vmin < vmax")
    kind = str(scale.get("scale") or "").strip().lower()
    if kind not in ("sequential", "diverging"):
        raise ValueError("color_scale.scale is required and must be 'sequential' or 'diverging'")
    center = None
    if kind == "diverging":
        center = num(scale.get("vcenter"))
        if center is None or not (vmin < center < vmax):
            raise ValueError("diverging color_scale requires vmin < vcenter < vmax")
    policy = str(scale.get("out_of_range") or "not_allowed").strip().lower()
    if policy not in ("not_allowed", "clip"):
        raise ValueError("color_scale.out_of_range must be not_allowed or clip")
    return {"kind": kind, "vmin": vmin, "vmax": vmax, "vcenter": center, "policy": policy}


def normalize_color(value, spec):
    vmin, vmax = spec["vmin"], spec["vmax"]
    if value < vmin or value > vmax:
        if spec["policy"] != "clip":
            raise ValueError(
                "color value %.12g outside [%.12g, %.12g] without out_of_range=clip"
                % (value, vmin, vmax)
            )
        value = min(max(value, vmin), vmax)
    if spec["kind"] == "sequential":
        return (value - vmin) / (vmax - vmin)
    center = spec["vcenter"]
    if value <= center:
        return 0.5 * (value - vmin) / (center - vmin)
    return 0.5 + 0.5 * (value - center) / (vmax - center)


def collect_values(source_ids, observations, field):
    values, missing = [], []
    for source_id in source_ids:
        parsed = num(observations.get(source_id, {}).get(field))
        if parsed is None:
            missing.append(source_id)
        else:
            values.append(parsed)
    return values, missing


def role_map(files, manifest_path):
    mapping = {}
    if not isinstance(files, list):
        return mapping
    for entry in files:
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("role"):
            continue
        path = Path(str(entry["path"]))
        if not path.is_absolute():
            path = manifest_path.parent / path
        mapping.setdefault(str(entry["role"]).strip().lower(), []).append(path.resolve())
    return mapping


def binding_problems(files, manifest_path, plot_data, membership):
    mapping = role_map(files, manifest_path)
    problems = []
    for role, actual in (
        ("plot_data", Path(plot_data).resolve()),
        ("membership", Path(membership).resolve()),
    ):
        listed = mapping.get(role, [])
        if not listed:
            problems.append({"role": role, "reason": "role missing from manifest.files",
                             "expected": str(actual)})
            continue
        mismatched = sorted({str(item) for item in listed if item != actual})
        if mismatched:
            problems.append({"role": role, "reason": "role path does not match CLI input",
                             "expected": str(actual), "mismatched": mismatched})
    return problems


class Checker:
    def __init__(self):
        self.checks = []

    def add(self, name, ok, detail="", **extra):
        status = "pass" if ok is True else ("fail" if ok is False else "uncheckable")
        item = {"name": name, "status": status, "detail": detail}
        item.update(extra)
        self.checks.append(item)


def detail(mark_id, source_ids, reason, expected=None, actual=None):
    item = {"mark_id": mark_id, "source_row_ids": source_ids, "reason": reason}
    if expected is not None:
        item["expected"] = expected
    if actual is not None:
        item["actual"] = actual
    return item


def finalize(report, checker):
    checks = checker.checks
    passed = sum(1 for item in checks if item["status"] == "pass")
    failed = sum(1 for item in checks if item["status"] == "fail")
    uncheckable = sum(1 for item in checks if item["status"] == "uncheckable")
    report["checks"] = checks
    report["summary"] = {"checks": len(checks), "passed": passed, "failed": failed,
                         "uncheckable": uncheckable}
    report["status"] = "failed" if failed else ("passed_with_uncheckable" if uncheckable else "passed")
    report["limitations"] = [
        "color_scale.scale is mandatory and limited to sequential or diverging; missing, qualitative or unknown values fail verification.",
        "Plotted color values are recomputed from membership using plot_data statistic and color_field; count uses member count.",
        "Missing-color and out-of-range cells are recorded as non-plotted annotation rows with no membership and checked for status consistency; their source rows remain in observations and grid coverage is not independently proven.",
        "plot_data and membership roles in manifest.files must resolve to the CLI input paths; role mismatch is a verification failure (exit 2).",
        "Invalid UTF-8, malformed CSV, duplicate headers, wrong record field counts and manifest role-binding errors are verification failures (exit 2); unexpected internal exceptions are script errors (exit 1).",
        "Categorical series colors, visual contrast, color-vision accessibility and actual rendering require separate inspection.",
        "The report records input paths and SHA-256 values so merge_qc.py can detect stale reports.",
    ]
    return report


def audit(args):
    report = {
        "script": "audit_color.py", "version": "1.3", "python_min": "3.9",
        "inputs": {},
        "settings": {
            "abs_tol": args.abs_tol, "rel_tol": args.rel_tol,
            "tolerance_rule": "abs(actual-expected) <= max(abs_tol, rel_tol * max(abs(actual), abs(expected)))",
        },
    }
    checker = Checker()
    paths = {"observations": args.observations, "plot_data": args.plot_data,
             "membership": args.membership, "manifest": args.manifest}
    for key, value in paths.items():
        path = Path(value)
        if not path.is_file():
            checker.add("input.%s.exists" % key, False, "missing file: %s" % value)
        else:
            report["inputs"][key] = {"path": str(path.resolve()), "bytes": path.stat().st_size,
                                     "sha256": sha256_file(path)}
    if len(report["inputs"]) != len(paths):
        return finalize(report, checker)

    manifest_path = Path(args.manifest).resolve()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        checker.add("manifest.json", False, "%s: %s" % (type(exc).__name__, exc))
        return finalize(report, checker)
    if not isinstance(manifest, dict):
        checker.add("manifest.type", False, "top-level JSON value must be an object")
        return finalize(report, checker)

    raw_panels = manifest.get("panels")
    if not isinstance(raw_panels, list):
        checker.add("manifest.panels_type", False, "panels must be a list")
        raw_panels = []
    panels, scales = {}, {}
    for panel in raw_panels:
        if not isinstance(panel, dict):
            continue
        key = (str(panel.get("figure_id") or "").strip(), str(panel.get("panel_id") or "").strip())
        if not key[0] or not key[1] or key in panels:
            continue
        panels[key] = panel
        if "color_scale" not in panel:
            continue
        try:
            scales[key] = validate_scale(panel.get("color_scale"))
            checker.add("color_scale.%s.%s" % key, True, "validated")
        except Exception as exc:
            checker.add("color_scale.%s.%s" % key, False, "%s: %s" % (type(exc).__name__, exc))
    checker.add("manifest.panels", bool(panels), "%d panels" % len(panels))

    bind_bad = binding_problems(manifest.get("files"), manifest_path, args.plot_data, args.membership)
    checker.add("manifest.role_bindings", not bind_bad,
                "%d problems" % len(bind_bad), details=bind_bad[:100])

    try:
        obs_fields, obs_rows = read_csv(args.observations)
        plot_fields, plot_rows = read_csv(args.plot_data)
        mem_fields, mem_rows = read_csv(args.membership)
    except InputDataError as exc:
        checker.add("input.csv_readable", False, str(exc))
        return finalize(report, checker)

    checker.add("observations.columns", "source_row_id" in obs_fields,
                "missing: source_row_id" if "source_row_id" not in obs_fields else "")
    missing_plot = sorted(REQ_PLOT - set(plot_fields))
    missing_mem = sorted(REQ_MEM - set(mem_fields))
    checker.add("plot_data.columns", not missing_plot,
                "missing: %s" % ", ".join(missing_plot) if missing_plot else "")
    checker.add("membership.columns", not missing_mem,
                "missing: %s" % ", ".join(missing_mem) if missing_mem else "")
    if "source_row_id" not in obs_fields or missing_plot or missing_mem:
        return finalize(report, checker)

    observations, bad_obs = {}, []
    for file_row, row in enumerate(obs_rows, start=2):
        source_id = str(row.get("source_row_id") or "").strip()
        if not source_id:
            bad_obs.append({"file_row": file_row, "reason": "empty source_row_id"})
        elif source_id in observations:
            bad_obs.append({"file_row": file_row, "source_row_id": source_id,
                            "reason": "duplicate source_row_id"})
        else:
            observations[source_id] = row
    checker.add("observations.ids", not bad_obs and bool(observations),
                "%d unique ids; %d problems" % (len(observations), len(bad_obs)),
                details=bad_obs[:100])

    members, units, pairs, bad_mem = {}, {}, set(), []
    for file_row, row in enumerate(mem_rows, start=2):
        mark_id = str(row.get("mark_id") or "").strip()
        source_id = str(row.get("source_row_id") or "").strip()
        if not mark_id or not source_id:
            bad_mem.append({"file_row": file_row, "reason": "empty mark_id or source_row_id"})
            continue
        pair = (mark_id, source_id)
        if pair in pairs:
            bad_mem.append({"file_row": file_row, "mark_id": mark_id,
                            "source_row_id": source_id, "reason": "duplicate membership"})
            continue
        pairs.add(pair)
        members.setdefault(mark_id, []).append(source_id)
        unit_id = str(row.get("unit_id") or "").strip() or source_id
        units.setdefault(mark_id, set()).add(unit_id)
    checker.add("membership.rows", not bad_mem,
                "%d rows; %d problems" % (len(mem_rows), len(bad_mem)), details=bad_mem[:100])

    seen_marks, bad_duplicates = set(), []
    for file_row, row in enumerate(plot_rows, start=2):
        mark_id = str(row.get("mark_id") or "").strip()
        if not mark_id:
            bad_duplicates.append({"file_row": file_row, "reason": "empty mark_id"})
        elif mark_id in seen_marks:
            bad_duplicates.append({"file_row": file_row, "mark_id": mark_id,
                                   "reason": "duplicate mark_id"})
        else:
            seen_marks.add(mark_id)
    checker.add("plot_data.mark_ids", not bad_duplicates,
                "%d problems" % len(bad_duplicates), details=bad_duplicates[:100])

    bad_membership_source = []
    for mark_id, source_ids in members.items():
        unknown = [source_id for source_id in source_ids if source_id not in observations]
        if unknown:
            bad_membership_source.append({"mark_id": mark_id, "source_row_ids": unknown})
    checker.add("membership.observations_exist", not bad_membership_source,
                "%d problems" % len(bad_membership_source), details=bad_membership_source[:100])

    bad_scale_rows, bad_values, bad_norms = [], [], []
    bad_status, bad_counts, row_errors = [], [], []
    audited, missing_cells, outside_cells = 0, 0, 0

    for row in plot_rows:
        try:
            mark_id = str(row.get("mark_id") or "").strip()
            source_ids = members.get(mark_id, [])
            key = (str(row.get("figure_id") or "").strip(),
                   str(row.get("panel_id") or "").strip())
            panel = panels.get(key)
            role = str(row.get("mark_role") or "data").strip().lower()
            status = str(row.get("status") or "").strip().lower()
            has_color = any(str(row.get(column) or "").strip()
                            for column in ("color_field", "color_raw", "color_norm"))
            scale = panel.get("color_scale") if panel else None

            if scale is None:
                if role == "data" and has_color:
                    bad_scale_rows.append(detail(
                        mark_id, source_ids, "color fields present without panel.color_scale"))
                continue
            if key not in scales:
                continue
            spec = scales[key]

            if status in NONPLOTTED:
                if role != "annotation":
                    bad_status.append(detail(
                        mark_id, source_ids, "non-plotted color cell must use mark_role=annotation"))
                if source_ids:
                    bad_status.append(detail(
                        mark_id, source_ids, "non-plotted color cell must not have membership"))
                if str(row.get("color_norm") or "").strip():
                    bad_status.append(detail(
                        mark_id, source_ids, "non-plotted color cell must have empty color_norm"))
                raw = num(row.get("color_raw"))
                if status == "missing_color":
                    missing_cells += 1
                    if raw is not None:
                        bad_status.append(detail(
                            mark_id, source_ids,
                            "missing_color cell must have empty or non-numeric color_raw", None, raw))
                else:
                    outside_cells += 1
                    if raw is None:
                        bad_status.append(detail(
                            mark_id, source_ids, "out_of_range cell requires numeric color_raw"))
                    elif spec["vmin"] <= raw <= spec["vmax"]:
                        bad_status.append(detail(
                            mark_id, source_ids,
                            "out_of_range color_raw lies inside color_scale range",
                            [spec["vmin"], spec["vmax"]], raw))
                continue

            if role != "data":
                continue
            if status not in PLOTTED:
                bad_status.append(detail(
                    mark_id, source_ids, "plotted color mark has unsupported status",
                    "included", status))
                continue
            if not source_ids:
                bad_status.append(detail(
                    mark_id, source_ids, "plotted color mark has no membership"))
                continue

            n_rows = integer(row.get("n_rows"))
            if n_rows is None or n_rows != len(source_ids):
                bad_counts.append(detail(
                    mark_id, source_ids, "n_rows does not match membership count",
                    len(source_ids), n_rows))
            expected_units = len(units.get(mark_id, set()))
            n_units = integer(row.get("n_units"))
            if n_units is None or n_units != expected_units:
                bad_counts.append(detail(
                    mark_id, source_ids, "n_units does not match distinct units",
                    expected_units, n_units))

            statistic = str(row.get("statistic") or "").strip().lower()
            color_field = str(row.get("color_field") or "").strip()
            expected = None
            if statistic == "count":
                expected = float(len(source_ids))
            elif statistic in AGG:
                if not color_field:
                    bad_values.append(detail(
                        mark_id, source_ids, "color_field is required for this statistic"))
                else:
                    values, missing = collect_values(source_ids, observations, color_field)
                    if missing:
                        bad_values.append(detail(
                            mark_id, missing, "missing or non-numeric color values in membership"))
                    else:
                        try:
                            expected = recompute(values, statistic)
                        except Exception as exc:
                            bad_values.append(detail(
                                mark_id, source_ids, "%s: %s" % (type(exc).__name__, exc)))
            else:
                bad_values.append(detail(
                    mark_id, source_ids, "unsupported statistic for color",
                    "supported statistic", statistic))

            if expected is not None:
                audited += 1
                raw = num(row.get("color_raw"))
                if raw is None:
                    bad_values.append(detail(
                        mark_id, source_ids, "color_raw is missing or non-numeric", expected, None))
                elif not close(raw, expected, args.abs_tol, args.rel_tol):
                    bad_values.append(detail(
                        mark_id, source_ids, "color_raw does not match recomputation",
                        expected, raw))
                try:
                    expected_norm = normalize_color(expected, spec)
                except Exception as exc:
                    bad_norms.append(detail(
                        mark_id, source_ids, "color normalization failed: %s" % exc,
                        None, row.get("color_norm")))
                else:
                    actual_norm = num(row.get("color_norm"))
                    if actual_norm is None:
                        bad_norms.append(detail(
                            mark_id, source_ids, "color_norm is missing or non-numeric",
                            expected_norm, None))
                    elif not close(actual_norm, expected_norm, args.abs_tol, args.rel_tol):
                        bad_norms.append(detail(
                            mark_id, source_ids, "color_norm does not match color_scale mapping",
                            expected_norm, actual_norm))
        except Exception as exc:
            mark_id = str(row.get("mark_id") or "").strip()
            row_errors.append(detail(
                mark_id, members.get(mark_id, []),
                "row processing failed: %s: %s" % (type(exc).__name__, exc)))

    checker.add("color.declaration", not bad_scale_rows,
                "%d problems" % len(bad_scale_rows), details=bad_scale_rows[:200])
    checker.add("color.status", not bad_status,
                "%d problems" % len(bad_status), details=bad_status[:200])
    checker.add("color.counts", not bad_counts,
                "%d problems" % len(bad_counts), details=bad_counts[:200])
    checker.add("color.values", not bad_values,
                "%d problems" % len(bad_values), details=bad_values[:200])
    checker.add("color.normalization", not bad_norms,
                "%d problems" % len(bad_norms), details=bad_norms[:200])
    checker.add("color.row_processing", not row_errors,
                "%d problems" % len(row_errors), details=row_errors[:200])
    report["summary_extra"] = {
        "audited_color_marks": audited,
        "missing_color_cells": missing_cells,
        "out_of_range_cells": outside_cells,
    }
    return finalize(report, checker)


def main():
    parser = argparse.ArgumentParser(
        description="Audit numeric color encodings in figure evidence tables.")
    parser.add_argument("--observations", required=True)
    parser.add_argument("--plot-data", required=True)
    parser.add_argument("--membership", required=True)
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
            "script": "audit_color.py", "version": "1.3", "python_min": "3.9",
            "status": "error", "error": "%s: %s" % (type(exc).__name__, exc),
            "checks": [], "summary": {"checks": 0, "passed": 0, "failed": 0, "uncheckable": 0},
        }
        code = 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("color audit status=%s -> %s" % (report.get("status"), args.out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
