#!/usr/bin/env python3
"""Audit source-to-mark traceability for scientific figures.

Python 3.9+; standard library only.
Exit codes: 0 checks complete without failure, 2 verification failure (including
invalid UTF-8, malformed CSV, duplicate headers, wrong field counts and manifest
role-binding errors), 1 unexpected script error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path

from csv_io import InputDataError, read_csv

AGG = {"mean", "average", "sum", "median", "sd", "stdev", "std", "min", "max", "value", "raw"}
QSTAT = {"q1", "q3", "lower_whisker", "upper_whisker"}
REQ_ROLES = ["plot_data", "membership", "analysis_code", "captions", "figure_export"]
REQ_PLOT = {
    "figure_id", "panel_id", "series_id", "mark_id", "mark_role", "statistic",
    "value_axis", "value_field", "x_field", "y_field", "x_raw", "y_raw",
    "x_plot", "y_plot", "n_rows", "n_units", "error_kind", "error_low",
    "error_high", "status",
}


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


def transform(raw, spec):
    if not isinstance(spec, dict):
        raise ValueError("missing transform")
    kind = spec.get("kind")
    try:
        factor = float(spec.get("factor", 1.0))
        offset = float(spec.get("offset", 0.0))
    except (TypeError, ValueError):
        raise ValueError("non-numeric factor or offset")
    value = factor * raw + offset
    if kind == "identity":
        return value
    if kind == "log10":
        if value <= 0:
            raise ValueError("log10 requires a positive value")
        return math.log10(value)
    raise ValueError("unsupported transform kind: %r" % (kind,))


def quantile_linear(values, p):
    ordered = sorted(values)
    if not ordered:
        raise ValueError("quantile requires at least one observation")
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * p
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def whiskers_tukey(values):
    q1 = quantile_linear(values, 0.25)
    q3 = quantile_linear(values, 0.75)
    iqr = q3 - q1
    lower_limit = q1 - 1.5 * iqr
    upper_limit = q3 + 1.5 * iqr
    lower = min(value for value in values if value >= lower_limit)
    upper = max(value for value in values if value <= upper_limit)
    return lower, upper


def boxplot_spec(panel):
    spec = panel.get("boxplot") if isinstance(panel, dict) else None
    if not isinstance(spec, dict):
        return None, None
    return spec.get("quantile_method"), spec.get("whisker_rule")


def collect_values(source_ids, observations, field):
    values, missing = [], []
    for source_id in source_ids:
        parsed = num(observations.get(source_id, {}).get(field))
        if parsed is None:
            missing.append(source_id)
        else:
            values.append(parsed)
    return values, missing


def bin_center_for_values(values, bins):
    if not isinstance(bins, list) or len(bins) < 2:
        return None
    try:
        edges = [float(item) for item in bins]
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(item) for item in edges):
        return None
    if any(edges[i + 1] <= edges[i] for i in range(len(edges) - 1)):
        return None
    hits = []
    for value in values:
        found = None
        for i in range(len(edges) - 1):
            low, high = edges[i], edges[i + 1]
            if low <= value < high or (i == len(edges) - 2 and value == high):
                found = i
                break
        if found is None:
            return None
        hits.append(found)
    if not hits or len(set(hits)) != 1:
        return None
    i = hits[0]
    return (edges[i] + edges[i + 1]) / 2.0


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
    raise ValueError("unsupported statistic: %r" % (statistic,))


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
    for role, actual in (("plot_data", Path(plot_data).resolve()),
                         ("membership", Path(membership).resolve())):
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


class Audit:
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
    report["summary"] = {"checks": len(checks), "passed": passed, "failed": failed, "uncheckable": uncheckable}
    report["status"] = "failed" if failed else ("passed_with_uncheckable" if uncheckable else "passed")
    report["limitations"] = [
        "Automatic checks cover continuous numeric transforms, source-field recomputation on both continuous axes, aggregate and quantile recomputation, counts, supported error bounds, manifest file hashes, required evidence roles and plot_data/membership role-path binding.",
        "mark_id must be globally unique within plot_data.csv; membership is keyed by mark_id only.",
        "value_axis must be x or y; heatmap color statistics are duplicated on y or x and audited by audit_color.py, not declared as value_axis=color.",
        "For a continuous non-value axis, x_field or y_field is required for data marks; a single member maps directly, and multiple members require panel.bins covering one bin and use its arithmetic center.",
        "Error-bound recomputation supports sd/se/range/iqr on continuous value axes, requiring declared boxplot quantile_method=linear and whisker_rule=tukey_1.5 where applicable; other error kinds are uncheckable.",
        "SD and SE require statistic mean, one row per independent unit and n >= 2; repeated units are uncheckable without a declared unit-level aggregation rule.",
        "Categorical and datetime axes, non-color annotation marks and declared stats_refs are explicitly reported as uncheckable; they require manual or tool-assisted inspection and prevent a bare passed status.",
        "Invalid UTF-8, malformed CSV, duplicate headers, wrong record field counts and manifest role-binding errors are verification failures (exit 2); unexpected internal exceptions are script errors (exit 1).",
    ]
    return report


def audit(args):
    report = {
        "script": "audit_plot.py", "version": "1.5", "python_min": "3.9",
        "inputs": {},
        "settings": {
            "abs_tol": args.abs_tol, "rel_tol": args.rel_tol,
            "tolerance_rule": "abs(actual-expected) <= max(abs_tol, rel_tol * max(abs(actual), abs(expected)))",
        },
    }
    checker = Audit()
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
        checker.add("manifest.json", True, "parsed")
    except Exception as exc:
        checker.add("manifest.json", False, "%s: %s" % (type(exc).__name__, exc))
        return finalize(report, checker)
    if not isinstance(manifest, dict):
        checker.add("manifest.type", False, "top-level JSON value must be an object")
        return finalize(report, checker)

    required_top = ["schema_version", "case_id", "panels", "files"]
    missing_top = [key for key in required_top if key not in manifest]
    checker.add("manifest.required_fields", not missing_top,
                "missing: %s" % ", ".join(missing_top) if missing_top else "")
    checker.add("manifest.schema_version", manifest.get("schema_version") == "1.0",
                "expected 1.0, got %r" % (manifest.get("schema_version"),))

    raw_panels = manifest.get("panels")
    if not isinstance(raw_panels, list):
        checker.add("manifest.panels_type", False, "panels must be a list")
        raw_panels = []
    panels, bad_panels = {}, []
    for panel in raw_panels:
        if not isinstance(panel, dict):
            bad_panels.append({"reason": "panel is not an object"})
            continue
        key = (str(panel.get("figure_id") or "").strip(), str(panel.get("panel_id") or "").strip())
        if not key[0] or not key[1]:
            bad_panels.append({"reason": "empty figure_id or panel_id"})
        elif key in panels:
            bad_panels.append({"figure_id": key[0], "panel_id": key[1], "reason": "duplicate panel"})
        else:
            panels[key] = panel
    checker.add("manifest.panels", not bad_panels and bool(panels),
                "%d panels; %d problems" % (len(panels), len(bad_panels)), details=bad_panels[:100])

    bad_axes = []
    for (figure_id, panel_id), panel in panels.items():
        for axis_name in ("x_axis", "y_axis"):
            axis = panel.get(axis_name)
            if not isinstance(axis, dict):
                bad_axes.append({"figure_id": figure_id, "panel_id": panel_id,
                                 "reason": "%s missing" % axis_name})
                continue
            axis_type = axis.get("type")
            if axis_type not in ("continuous", "categorical", "datetime"):
                bad_axes.append({"figure_id": figure_id, "panel_id": panel_id,
                                 "reason": "%s type invalid" % axis_name})
            transform_spec = axis.get("transform")
            if not isinstance(transform_spec, dict):
                bad_axes.append({"figure_id": figure_id, "panel_id": panel_id,
                                 "reason": "%s transform missing" % axis_name})
            elif axis_type == "continuous" and transform_spec.get("kind") not in ("identity", "log10"):
                bad_axes.append({"figure_id": figure_id, "panel_id": panel_id,
                                 "reason": "%s continuous transform invalid" % axis_name})
    checker.add("manifest.axes", not bad_axes, "%d problems" % len(bad_axes), details=bad_axes[:100])

    files = manifest.get("files")
    bad_files = []
    if not isinstance(files, list) or not files:
        bad_files.append({"reason": "files must be a non-empty list"})
    else:
        for entry in files:
            if not isinstance(entry, dict):
                bad_files.append({"reason": "file entry is not an object"})
                continue
            path_text, role, expected_hash = entry.get("path"), entry.get("role"), entry.get("sha256")
            if not path_text or not role or not expected_hash:
                bad_files.append({"reason": "path, role and sha256 are required", "entry": entry})
                continue
            path = Path(str(path_text))
            if not path.is_absolute():
                path = manifest_path.parent / path
            resolved = path.resolve()
            if resolved == manifest_path:
                bad_files.append({"path": str(path), "reason": "manifest must not list itself"})
            elif not resolved.is_file():
                bad_files.append({"path": str(path), "reason": "file missing"})
            else:
                actual_hash = sha256_file(resolved)
                if actual_hash.lower() != str(expected_hash).lower():
                    bad_files.append({"path": str(path), "reason": "sha256 mismatch",
                                      "expected": expected_hash, "actual": actual_hash})
    checker.add("manifest.files", not bad_files,
                "%d files; %d problems" % (len(files) if isinstance(files, list) else 0, len(bad_files)),
                details=bad_files[:100])

    present_roles = set()
    if isinstance(files, list):
        for entry in files:
            if isinstance(entry, dict) and entry.get("role"):
                present_roles.add(str(entry.get("role")).strip().lower())
    missing_roles = [role for role in REQ_ROLES if role not in present_roles]
    checker.add("manifest.required_file_roles", not missing_roles,
                "missing: %s" % ", ".join(missing_roles) if missing_roles else "",
                required=REQ_ROLES, present=sorted(present_roles))

    bind_bad = binding_problems(files, manifest_path, args.plot_data, args.membership)
    checker.add("manifest.role_bindings", not bind_bad,
                "%d problems" % len(bind_bad), details=bind_bad[:100])

    try:
        obs_fields, obs_rows = read_csv(args.observations)
        plot_fields, plot_rows = read_csv(args.plot_data)
        mem_fields, mem_rows = read_csv(args.membership)
    except InputDataError as exc:
        checker.add("input.csv_readable", False, str(exc))
        return finalize(report, checker)

    missing_obs = [] if "source_row_id" in obs_fields else ["source_row_id"]
    missing_plot = sorted(REQ_PLOT - set(plot_fields))
    missing_mem = sorted({"mark_id", "source_row_id"} - set(mem_fields))
    checker.add("observations.columns", not missing_obs,
                "missing: %s" % ", ".join(missing_obs) if missing_obs else "")
    checker.add("plot_data.columns", not missing_plot,
                "missing: %s" % ", ".join(missing_plot) if missing_plot else "")
    checker.add("membership.columns", not missing_mem,
                "missing: %s" % ", ".join(missing_mem) if missing_mem else "")
    if missing_obs or missing_plot or missing_mem:
        return finalize(report, checker)

    observations, bad_obs = {}, []
    for file_row, row in enumerate(obs_rows, start=2):
        source_id = str(row.get("source_row_id") or "").strip()
        if not source_id:
            bad_obs.append({"file_row": file_row, "reason": "empty source_row_id"})
        elif source_id in observations:
            bad_obs.append({"file_row": file_row, "source_row_id": source_id, "reason": "duplicate source_row_id"})
        else:
            observations[source_id] = row
    checker.add("observations.ids", not bad_obs and bool(observations),
                "%d unique ids; %d problems" % (len(observations), len(bad_obs)), details=bad_obs[:100])

    members, units, pairs, bad_mem = {}, {}, set(), []
    for file_row, row in enumerate(mem_rows, start=2):
        mark_id = str(row.get("mark_id") or "").strip()
        source_id = str(row.get("source_row_id") or "").strip()
        if not mark_id or not source_id:
            bad_mem.append({"file_row": file_row, "reason": "empty mark_id or source_row_id"})
            continue
        pair = (mark_id, source_id)
        if pair in pairs:
            bad_mem.append({"file_row": file_row, "mark_id": mark_id, "source_row_id": source_id,
                            "reason": "duplicate membership"})
            continue
        pairs.add(pair)
        members.setdefault(mark_id, []).append(source_id)
        unit_id = str(row.get("unit_id") or "").strip() or source_id
        units.setdefault(mark_id, set()).add(unit_id)
    checker.add("membership.rows", not bad_mem and bool(mem_rows),
                "%d rows; %d problems" % (len(mem_rows), len(bad_mem)), details=bad_mem[:100])

    plots, bad_plots = {}, []
    for file_row, row in enumerate(plot_rows, start=2):
        mark_id = str(row.get("mark_id") or "").strip()
        if not mark_id:
            bad_plots.append({"file_row": file_row, "reason": "empty mark_id"})
        elif mark_id in plots:
            bad_plots.append({"file_row": file_row, "mark_id": mark_id, "reason": "duplicate mark_id"})
        else:
            plots[mark_id] = row
    checker.add("plot_data.rows", not bad_plots and bool(plot_rows),
                "%d marks; %d problems" % (len(plots), len(bad_plots)), details=bad_plots[:100])

    bad_roles, data_rows, annotations = [], [], []
    for mark_id, row in plots.items():
        role = str(row.get("mark_role") or "data").strip().lower()
        if role not in ("data", "annotation", "reference", "decor"):
            bad_roles.append({"mark_id": mark_id, "reason": "invalid mark_role", "actual": role})
        elif role == "data":
            data_rows.append(row)
        elif role == "annotation":
            status = str(row.get("status") or "").strip().lower()
            if status not in ("missing_color", "out_of_range"):
                annotations.append({"mark_id": mark_id, "status": status,
                                    "reason": "annotation mark is not recomputed"})
    checker.add("plot_data.mark_roles", not bad_roles, "%d problems" % len(bad_roles), details=bad_roles[:100])
    checker.add("plot_data.data_marks", bool(data_rows), "%d data marks" % len(data_rows))
    checker.add("plot_data.annotations_uncheckable", None if annotations else True,
                "%d annotation marks require verification" % len(annotations), details=annotations[:200])

    stats_refs = []
    for (figure_id, panel_id), panel in panels.items():
        refs = panel.get("stats_refs")
        if refs:
            stats_refs.append({"figure_id": figure_id, "panel_id": panel_id, "stats_refs": refs,
                               "reason": "declared statistical references are not verified by audit_plot.py"})
    checker.add("manifest.stats_refs_uncheckable", None if stats_refs else True,
                "%d panels declare stats_refs" % len(stats_refs), details=stats_refs[:100])

    bad_coverage = []
    for row in data_rows:
        mark_id = str(row.get("mark_id") or "").strip()
        if mark_id not in members:
            bad_coverage.append({"mark_id": mark_id, "reason": "data mark has no membership"})
    for mark_id in members:
        if mark_id not in plots:
            bad_coverage.append({"mark_id": mark_id, "reason": "membership mark is absent from plot_data"})
    checker.add("membership.plot_coverage", not bad_coverage, "%d problems" % len(bad_coverage),
                details=bad_coverage[:100])

    bad_member_source = []
    for mark_id, source_ids in members.items():
        unknown = [source_id for source_id in source_ids if source_id not in observations]
        if unknown:
            bad_member_source.append({"mark_id": mark_id, "source_row_ids": unknown})
    checker.add("membership.observations_exist", not bad_member_source,
                "%d problems" % len(bad_member_source), details=bad_member_source[:100])

    bad_panel_refs = []
    for row in plots.values():
        key = (str(row.get("figure_id") or "").strip(), str(row.get("panel_id") or "").strip())
        if key not in panels:
            bad_panel_refs.append({"mark_id": row.get("mark_id"), "figure_id": key[0],
                                   "panel_id": key[1], "reason": "panel not found"})
    checker.add("plot_data.panel_refs", not bad_panel_refs, "%d problems" % len(bad_panel_refs),
                details=bad_panel_refs[:100])

    bad_series = []
    for row in data_rows:
        key = (str(row.get("figure_id") or "").strip(), str(row.get("panel_id") or "").strip())
        panel = panels.get(key)
        if not panel:
            continue
        series = panel.get("series")
        if not isinstance(series, list) or not series:
            bad_series.append({"mark_id": row.get("mark_id"), "reason": "panel has no series list"})
            continue
        series_ids = {str(item.get("series_id")) for item in series if isinstance(item, dict)}
        if str(row.get("series_id") or "").strip() not in series_ids:
            bad_series.append({"mark_id": row.get("mark_id"), "series_id": row.get("series_id"),
                               "reason": "series not declared in panel"})
    checker.add("plot_data.series_refs", not bad_series, "%d problems" % len(bad_series), details=bad_series[:100])

    empty_marks, bad_counts, bad_values, uncheckable_values = [], [], [], []
    bad_transforms, bad_errors, uncheckable_errors, row_errors = [], [], [], []
    axis_uncheckable = {}

    for row in data_rows:
        mark_id = str(row.get("mark_id") or "").strip()
        source_ids = members.get(mark_id, [])
        try:
            if not source_ids:
                empty_marks.append(detail(mark_id, [], "data mark has no members and must not be drawn"))
                continue

            figure_id = str(row.get("figure_id") or "").strip()
            panel_id = str(row.get("panel_id") or "").strip()
            panel = panels.get((figure_id, panel_id))

            n_rows = integer(row.get("n_rows"))
            if n_rows is None or n_rows != len(source_ids):
                bad_counts.append(detail(mark_id, source_ids, "n_rows does not match membership count",
                                         len(source_ids), n_rows))
            expected_units = len(units.get(mark_id, set()))
            n_units = integer(row.get("n_units"))
            if n_units is None or n_units != expected_units:
                bad_counts.append(detail(mark_id, source_ids, "n_units does not match distinct units",
                                         expected_units, n_units))

            value_axis = str(row.get("value_axis") or "").strip().lower()
            if value_axis not in ("x", "y"):
                bad_values.append(detail(
                    mark_id, source_ids,
                    "value_axis must be x or y; heatmap color values use y or x and are audited by audit_color.py",
                    "x|y", value_axis))
                value_raw = None
            else:
                value_raw = num(row.get(value_axis + "_raw"))

            value_field = str(row.get("value_field") or "").strip()
            source_values, missing_ids = [], []
            if value_field:
                source_values, missing_ids = collect_values(source_ids, observations, value_field)
            statistic = str(row.get("statistic") or "").strip().lower()
            expected = None
            if statistic == "count":
                expected = float(len(source_ids))
            elif statistic in AGG:
                if not value_field:
                    bad_values.append(detail(mark_id, source_ids, "value_field is empty"))
                elif missing_ids:
                    bad_values.append(detail(mark_id, missing_ids, "missing or non-numeric values in membership"))
                else:
                    try:
                        expected = recompute(source_values, statistic)
                    except Exception as exc:
                        bad_values.append(detail(mark_id, source_ids, "%s: %s" % (type(exc).__name__, exc)))
            elif statistic in QSTAT:
                if not value_field:
                    bad_values.append(detail(mark_id, source_ids, "value_field is empty"))
                elif missing_ids:
                    bad_values.append(detail(mark_id, missing_ids, "missing or non-numeric values in membership"))
                else:
                    quantile_method, whisker_rule = boxplot_spec(panel)
                    quantile_method = str(quantile_method).lower() if quantile_method is not None else None
                    whisker_rule = str(whisker_rule).lower() if whisker_rule is not None else None
                    if statistic in ("q1", "q3"):
                        if quantile_method != "linear":
                            uncheckable_values.append(detail(
                                mark_id, source_ids,
                                "panel.boxplot.quantile_method must be 'linear' for quantile recomputation"))
                        else:
                            try:
                                expected = quantile_linear(source_values, 0.25 if statistic == "q1" else 0.75)
                            except Exception as exc:
                                bad_values.append(detail(mark_id, source_ids,
                                                         "%s: %s" % (type(exc).__name__, exc)))
                    else:
                        if quantile_method != "linear" or whisker_rule != "tukey_1.5":
                            uncheckable_values.append(detail(
                                mark_id, source_ids,
                                "panel.boxplot must declare quantile_method=linear and whisker_rule=tukey_1.5"))
                        else:
                            try:
                                lower_whisker, upper_whisker = whiskers_tukey(source_values)
                                expected = lower_whisker if statistic == "lower_whisker" else upper_whisker
                            except Exception as exc:
                                bad_values.append(detail(mark_id, source_ids,
                                                         "%s: %s" % (type(exc).__name__, exc)))
            else:
                bad_values.append(detail(mark_id, source_ids, "unsupported statistic",
                                         "supported statistic", statistic))

            if expected is not None:
                if value_raw is None:
                    bad_values.append(detail(mark_id, source_ids,
                                             "value on value_axis is missing or non-numeric", expected, None))
                elif not close(value_raw, expected, args.abs_tol, args.rel_tol):
                    bad_values.append(detail(mark_id, source_ids,
                                             "aggregate does not match recomputation", expected, value_raw))

            if panel:
                for axis_name in ("x", "y"):
                    axis_spec = panel.get(axis_name + "_axis") or {}
                    axis_type = axis_spec.get("type")
                    if axis_type == "continuous":
                        raw = num(row.get(axis_name + "_raw"))
                        plotted = num(row.get(axis_name + "_plot"))
                        if raw is None or plotted is None:
                            bad_transforms.append(detail(
                                mark_id, source_ids,
                                "%s continuous coordinate missing or non-numeric" % axis_name))
                        else:
                            try:
                                expected_plot = transform(raw, axis_spec.get("transform"))
                            except Exception as exc:
                                bad_transforms.append(detail(mark_id, source_ids,
                                                             "%s transform failed: %s" % (axis_name, exc)))
                            else:
                                if not close(plotted, expected_plot, args.abs_tol, args.rel_tol):
                                    bad_transforms.append(detail(
                                        mark_id, source_ids,
                                        "%s plot coordinate does not match transform" % axis_name,
                                        expected_plot, plotted))
                        if axis_name != value_axis:
                            field = str(row.get(axis_name + "_field") or "").strip()
                            if not field:
                                bad_transforms.append(detail(
                                    mark_id, source_ids,
                                    "continuous %s axis requires %s_field" % (axis_name, axis_name)))
                            else:
                                axis_values, axis_missing = collect_values(source_ids, observations, field)
                                if axis_missing:
                                    bad_transforms.append(detail(
                                        mark_id, axis_missing,
                                        "missing or non-numeric source values for %s_field" % axis_name))
                                elif not axis_values:
                                    bad_transforms.append(detail(
                                        mark_id, source_ids,
                                        "no source values for continuous %s axis" % axis_name))
                                else:
                                    if len(axis_values) == 1:
                                        expected_raw = axis_values[0]
                                    else:
                                        expected_raw = bin_center_for_values(
                                            axis_values, panel.get("bins") if panel else None)
                                    if expected_raw is None:
                                        bad_transforms.append(detail(
                                            mark_id, source_ids,
                                            "multiple source values on continuous %s axis require panel.bins covering one bin" % axis_name,
                                            None, raw))
                                    elif raw is not None and not close(
                                        raw, expected_raw, args.abs_tol, args.rel_tol
                                    ):
                                        bad_transforms.append(detail(
                                            mark_id, source_ids,
                                            "%s raw coordinate does not match source field %s" % (axis_name, field),
                                            expected_raw, raw))
                    elif axis_type in ("categorical", "datetime"):
                        key = (figure_id, panel_id, axis_name, axis_type)
                        axis_uncheckable[key] = axis_uncheckable.get(key, 0) + 1
                    else:
                        bad_transforms.append(detail(mark_id, source_ids,
                                                     "%s axis type invalid" % axis_name))

            error_kind = str(row.get("error_kind") or "").strip().lower()
            error_low = num(row.get("error_low"))
            error_high = num(row.get("error_high"))
            if error_kind in ("", "none", "na"):
                if error_low is not None or error_high is not None:
                    bad_errors.append(detail(mark_id, source_ids, "error bounds present without error_kind"))
            else:
                if error_low is None or error_high is None:
                    bad_errors.append(detail(mark_id, source_ids, "error_low and error_high are required"))
                else:
                    if error_low > error_high + args.abs_tol:
                        bad_errors.append(detail(mark_id, source_ids, "error_low exceeds error_high",
                                                 error_low, error_high))
                    if panel and value_axis in ("x", "y"):
                        axis_spec = panel.get(value_axis + "_axis") or {}
                        if axis_spec.get("type") == "continuous":
                            value_plot = num(row.get(value_axis + "_plot"))
                            if value_plot is not None and not (
                                error_low - args.abs_tol <= value_plot <= error_high + args.abs_tol
                            ):
                                bad_errors.append(detail(mark_id, source_ids, "value is outside error bounds",
                                                         [error_low, error_high], value_plot))

                    raw_bounds, reason = None, None
                    if statistic == "count":
                        reason = "error bound recomputation is not defined for count statistic"
                    elif not source_values or missing_ids:
                        reason = "member values unavailable for error recomputation"
                    elif error_kind in ("sd", "se"):
                        if statistic not in ("mean", "average"):
                            reason = "error_kind %s requires statistic mean" % error_kind
                        elif len(source_ids) != expected_units:
                            reason = "repeated unit_id requires a declared unit-level aggregation rule"
                        elif len(source_values) < 2:
                            reason = "sample SD requires n >= 2"
                        else:
                            mean_value = statistics.mean(source_values)
                            sd_value = statistics.stdev(source_values)
                            delta = sd_value if error_kind == "sd" else sd_value / math.sqrt(len(source_values))
                            raw_bounds = (mean_value - delta, mean_value + delta)
                    elif error_kind == "range":
                        if source_values:
                            raw_bounds = (min(source_values), max(source_values))
                        else:
                            reason = "range requires member values"
                    elif error_kind == "iqr":
                        quantile_method, _ = boxplot_spec(panel)
                        if str(quantile_method).lower() != "linear":
                            reason = "panel.boxplot.quantile_method must be 'linear' for IQR error bounds"
                        else:
                            try:
                                raw_bounds = (quantile_linear(source_values, 0.25),
                                              quantile_linear(source_values, 0.75))
                            except Exception as exc:
                                reason = "%s: %s" % (type(exc).__name__, exc)
                    else:
                        reason = "no independent recomputation rule for error_kind %r" % error_kind

                    if reason:
                        uncheckable_errors.append(detail(mark_id, source_ids, reason))
                    elif raw_bounds is not None:
                        if not panel or value_axis not in ("x", "y"):
                            uncheckable_errors.append(detail(
                                mark_id, source_ids, "panel or value_axis unavailable for error recomputation"))
                        else:
                            axis_spec = panel.get(value_axis + "_axis") or {}
                            if axis_spec.get("type") != "continuous":
                                uncheckable_errors.append(detail(
                                    mark_id, source_ids,
                                    "error recomputation requires a continuous value axis"))
                            else:
                                try:
                                    expected_low = transform(raw_bounds[0], axis_spec.get("transform"))
                                    expected_high = transform(raw_bounds[1], axis_spec.get("transform"))
                                except Exception as exc:
                                    bad_errors.append(detail(
                                        mark_id, source_ids,
                                        "error bound transform failed: %s" % exc,
                                        list(raw_bounds), [error_low, error_high]))
                                else:
                                    if (not close(error_low, expected_low, args.abs_tol, args.rel_tol)
                                            or not close(error_high, expected_high, args.abs_tol, args.rel_tol)):
                                        bad_errors.append(detail(
                                            mark_id, source_ids,
                                            "error bounds do not match recomputation",
                                            [expected_low, expected_high], [error_low, error_high]))

            status = str(row.get("status") or "").strip().lower()
            if not status:
                bad_values.append(detail(mark_id, source_ids, "status is empty"))
            elif status in ("missing", "excluded", "not_applicable", "na", "none"):
                bad_values.append(detail(mark_id, source_ids, "non-plotted status used for a data mark",
                                         "included", status))
        except Exception as exc:
            row_errors.append(detail(mark_id, source_ids,
                                     "mark processing failed: %s: %s" % (type(exc).__name__, exc)))

    axis_items = [
        {"figure_id": key[0], "panel_id": key[1], "axis": key[2], "axis_type": key[3],
         "data_marks": count,
         "reason": "categorical or datetime axis: category mapping, ordering and datetime parsing are not automatically verified"}
        for key, count in sorted(axis_uncheckable.items())
    ]
    checker.add("plot_data.empty_members", not empty_marks, "%d problems" % len(empty_marks),
                details=empty_marks[:200])
    checker.add("plot_data.counts", not bad_counts, "%d problems" % len(bad_counts), details=bad_counts[:200])
    checker.add("plot_data.aggregates", not bad_values, "%d problems" % len(bad_values), details=bad_values[:200])
    checker.add("plot_data.aggregates_uncheckable", None if uncheckable_values else True,
                "%d uncheckable marks" % len(uncheckable_values), details=uncheckable_values[:200])
    checker.add("plot_data.transforms", not bad_transforms, "%d problems" % len(bad_transforms),
                details=bad_transforms[:200])
    checker.add("plot_data.axis_uncheckable", None if axis_items else True,
                "%d panel axes require manual inspection" % len(axis_items), details=axis_items[:200])
    checker.add("plot_data.error_bounds", not bad_errors, "%d problems" % len(bad_errors),
                details=bad_errors[:200])
    checker.add("plot_data.error_bounds_uncheckable", None if uncheckable_errors else True,
                "%d uncheckable error bounds" % len(uncheckable_errors), details=uncheckable_errors[:200])
    checker.add("plot_data.row_processing", not row_errors, "%d problems" % len(row_errors),
                details=row_errors[:200])
    return finalize(report, checker)


def main():
    parser = argparse.ArgumentParser(description="Audit source-to-mark traceability.")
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
            "script": "audit_plot.py", "version": "1.5", "python_min": "3.9", "status": "error",
            "error": "%s: %s" % (type(exc).__name__, exc), "checks": [],
            "summary": {"checks": 0, "passed": 0, "failed": 0, "uncheckable": 0},
        }
        code = 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("audit status=%s -> %s" % (report.get("status"), args.out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
