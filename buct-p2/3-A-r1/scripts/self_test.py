#!/usr/bin/env python3
"""Offline synthetic self-tests for the figure evidence scripts.

No official case data is used. Python 3.9+; standard library only.
Exit code 0 when all checks pass, 1 otherwise.
"""
from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable
FAILURES = []


def check(condition, name):
    if not condition:
        FAILURES.append(name)
        print("FAIL", name)
    else:
        print("ok  ", name)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(script, *args):
    proc = subprocess.run([PY, str(HERE / script)] + [str(a) for a in args],
                          capture_output=True, text=True, check=False)
    return proc.returncode


def write_csv(path, header, rows):
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)


CONTRACT_HEADER = [
    "figure_id", "panel_id", "mark_id", "mark_role", "statistic", "status",
    "value_axis", "value_field", "color_field", "color_raw", "color_norm",
    "x_raw", "y_raw", "error_kind", "error_low", "error_high",
]
PLOT_HEADER = [
    "figure_id", "panel_id", "series_id", "mark_id", "mark_role", "statistic",
    "value_axis", "value_field", "x_field", "y_field", "x_raw", "y_raw",
    "x_plot", "y_plot", "n_rows", "n_units", "error_kind", "error_low",
    "error_high", "status", "color_field", "color_raw", "color_norm",
]


def contract_row(**overrides):
    row = {
        "figure_id": "F1", "panel_id": "A", "mark_id": "m1", "mark_role": "data",
        "statistic": "count", "status": "included", "value_axis": "y",
        "value_field": "", "color_field": "", "color_raw": "5", "color_norm": "0.5",
        "x_raw": "1", "y_raw": "5", "error_kind": "", "error_low": "", "error_high": "",
    }
    row.update(overrides)
    return [row[column] for column in CONTRACT_HEADER]


def contract_fixture(root, row, with_scale=True):
    panel = {
        "figure_id": "F1", "panel_id": "A", "mark": "heatmap",
        "x_axis": {"type": "categorical", "transform": {"kind": "category"}},
        "y_axis": {"type": "continuous", "transform": {"kind": "identity"}},
        "series": [{"series_id": "s"}],
    }
    if with_scale:
        panel["color_scale"] = {"vmin": 0, "vmax": 10, "scale": "sequential"}
    manifest = {"schema_version": "1.0", "case_id": "synthetic-selftest",
                "panels": [panel], "files": []}
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    plot_path = root / "plot_data.csv"
    write_csv(plot_path, CONTRACT_HEADER, [row])
    return manifest_path, plot_path


def test_contract():
    positive = contract_row()
    negative = [
        ("non_count_field_mismatch", contract_row(statistic="mean", value_field="v1", color_field="v2")),
        ("count_one_field_empty", contract_row(statistic="count", value_field="", color_field="v")),
        ("raw_mismatch", contract_row(y_raw="4", color_raw="5")),
        ("no_error_kind_with_na_bound", contract_row(error_low="NA")),
        ("invalid_status", contract_row(status="ok")),
        ("missing_color_nonempty_raw", contract_row(
            mark_role="annotation", status="missing_color", color_raw="NA", color_norm="")),
        ("invalid_value_axis", contract_row(value_axis="color")),
    ]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        manifest_path, plot_path = contract_fixture(root, positive)
        out = root / "report.json"
        code = run("audit_contract.py", "--plot-data", plot_path, "--manifest", manifest_path,
                   "--abs-tol", "1e-9", "--rel-tol", "1e-9", "--out", out)
        report = json.loads(out.read_text(encoding="utf-8"))
        check(code == 0 and report.get("status") == "passed", "contract positive count heatmap")
        for name, row in negative:
            case_root = root / name
            case_root.mkdir()
            manifest_path, plot_path = contract_fixture(case_root, row)
            out = case_root / "report.json"
            code = run("audit_contract.py", "--plot-data", plot_path,
                       "--manifest", manifest_path, "--abs-tol", "1e-9",
                       "--rel-tol", "1e-9", "--out", out)
            check(code == 2, "contract negative " + name)
        case_root = root / "missing_scale"
        case_root.mkdir()
        manifest_path, plot_path = contract_fixture(case_root, positive, with_scale=False)
        out = case_root / "report.json"
        code = run("audit_contract.py", "--plot-data", plot_path,
                   "--manifest", manifest_path, "--abs-tol", "1e-9",
                   "--rel-tol", "1e-9", "--out", out)
        check(code == 2, "contract negative missing color_scale")
        bad = root / "duplicate_header.csv"
        bad.write_text(",".join(CONTRACT_HEADER + ["mark_id"]) + "\n"
                       + ",".join(positive + ["m1"]) + "\n", encoding="utf-8")
        out = root / "duplicate.json"
        code = run("audit_contract.py", "--plot-data", bad,
                   "--manifest", manifest_path, "--abs-tol", "1e-9",
                   "--rel-tol", "1e-9", "--out", out)
        check(code == 2, "csv duplicate header rejected")


def audit_manifest(root, plot_path, mem_path):
    files = []
    for name, role in (("analysis.py", "analysis_code"), ("captions.md", "captions"),
                       ("fig.pdf", "figure_export")):
        target = root / name
        target.write_text("synthetic\n", encoding="utf-8")
        files.append({"path": str(target.resolve()), "role": role, "sha256": sha(target)})
    for path, role in ((plot_path, "plot_data"), (mem_path, "membership")):
        files.append({"path": str(path.resolve()), "role": role, "sha256": sha(path)})
    manifest = {
        "schema_version": "1.0", "case_id": "synthetic-numeric",
        "panels": [{
            "figure_id": "F1", "panel_id": "A", "mark": "bar",
            "x_axis": {"type": "categorical", "transform": {"kind": "category"}},
            "y_axis": {"type": "continuous", "transform": {"kind": "identity"}},
            "series": [{"series_id": "s"}],
        }],
        "files": files,
    }
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def test_numeric_audit():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        obs = root / "observations.csv"
        write_csv(obs, ["source_row_id", "value"], [["r1", "1"], ["r2", "3"]])
        mem = root / "membership.csv"
        write_csv(mem, ["mark_id", "source_row_id"], [["m1", "r1"], ["m1", "r2"]])
        plot = root / "plot_data.csv"
        row = ["F1", "A", "s", "m1", "data", "mean", "y", "value", "", "", "Cat", "2",
               "0", "2", "2", "2", "", "", "", "included", "", "", ""]
        write_csv(plot, PLOT_HEADER, [row])
        manifest = audit_manifest(root, plot, mem)
        out = root / "plot_report.json"
        args = ["--observations", obs, "--plot-data", plot, "--membership", mem,
                "--manifest", manifest, "--abs-tol", "1e-9", "--rel-tol", "1e-9", "--out", out]
        code = run("audit_plot.py", *args)
        report = json.loads(out.read_text(encoding="utf-8"))
        check(code == 0 and report.get("status") == "passed_with_uncheckable",
              "numeric audit positive")
        row[11] = "9"
        write_csv(plot, PLOT_HEADER, [row])
        audit_manifest(root, plot, mem)
        code = run("audit_plot.py", *args)
        check(code == 2, "numeric audit negative aggregate mismatch")


def make_merge_reports(root, statuses=None, corrupt=None):
    statuses = statuses or {}
    root.mkdir(parents=True, exist_ok=True)
    evidence = root / "evidence.csv"
    evidence.write_text("a,b\n1,2\n", encoding="utf-8")
    manifest = root / "figure_manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": "1.0", "case_id": "synthetic-merge", "panels": [],
        "files": [{"path": str(evidence.resolve()), "role": "plot_data",
                   "sha256": sha(evidence)}],
    }), encoding="utf-8")
    paths, tracked = {}, {"manifest": manifest, "evidence": evidence}
    for key in ("plot", "color", "contract"):
        target = root / (key + "_input.csv")
        target.write_text("a,b\n1,2\n", encoding="utf-8")
        tracked[key] = target
        report = {
            "script": {"plot": "audit_plot.py", "color": "audit_color.py",
                       "contract": "audit_contract.py"}[key],
            "version": "synthetic", "status": statuses.get(key, "passed"),
            "inputs": {"main": {"path": str(target.resolve()), "sha256": sha(target)},
                       "manifest": {"path": str(manifest.resolve()), "sha256": sha(manifest)}},
        }
        paths[key] = root / (key + "_report.json")
        paths[key].write_text(json.dumps(report), encoding="utf-8")
    figure = root / "figure.png"
    figure.write_bytes(b"synthetic-preview-placeholder")
    paths["export"] = root / "export_report.json"
    paths["export"].write_text(json.dumps({
        "script": "inspect_export.py", "version": "synthetic",
        "status": statuses.get("export", "passed"),
        "figures": [{"path": str(figure.resolve()), "sha256": sha(figure)}],
    }), encoding="utf-8")
    if corrupt:
        paths[corrupt].write_text("{", encoding="utf-8")
    return paths, tracked


def merge(root, paths, step_codes=None):
    out = root / "qc_report.json"
    args = ["--plot-report", paths["plot"], "--color-report", paths["color"],
            "--contract-report", paths["contract"], "--export-report", paths["export"]]
    if step_codes is not None:
        for label in ("plot", "color", "contract", "export"):
            args += ["--step-exit", "%s=%d" % (label, step_codes.get(label, 0))]
    args += ["--out", out]
    code = run("merge_qc.py", *args)
    status = json.loads(out.read_text(encoding="utf-8")).get("status") if out.exists() else None
    return code, status


def test_merge():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, tracked = make_merge_reports(root)
        code, status = merge(root, paths, {"plot": 0, "color": 0, "contract": 0, "export": 0})
        check(code == 0 and status == "passed", "merge all fresh passed")
        tracked["evidence"].write_text("changed\n", encoding="utf-8")
        code, status = merge(root, paths)
        check(code == 2 and status == "failed", "merge manifest evidence change fails")
        tracked["evidence"].write_text("a,b\n1,2\n", encoding="utf-8")
        tracked["plot"].write_text("changed\n", encoding="utf-8")
        code, status = merge(root, paths)
        check(code == 2 and status == "failed", "merge stale input fails")
        root_step = root / "step"
        paths, _ = make_merge_reports(root_step)
        code, status = merge(root_step, paths, {"plot": 2})
        check(code == 2 and status == "failed", "merge nonzero step exit fails")
        root_err = root / "error_status"
        paths, _ = make_merge_reports(root_err, statuses={"export": "error"})
        code, status = merge(root_err, paths)
        check(code == 2 and status == "failed", "merge export error fails")
        root_missing = root / "missing_report"
        paths, _ = make_merge_reports(root_missing)
        paths["export"] = root_missing / "absent.json"
        code, status = merge(root_missing, paths)
        check(code == 2 and status == "failed", "merge missing report fails")
        root_corrupt = root / "corrupt_report"
        paths, _ = make_merge_reports(root_corrupt, corrupt="color")
        code, status = merge(root_corrupt, paths)
        check(code == 2 and status == "failed", "merge unparseable report fails")


def test_run_qc_invalidation():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        out = root / "out"
        out.mkdir()
        (out / "qc_report.json").write_text('{"status": "passed"}', encoding="utf-8")
        (out / "plot_report.json").write_text('{"status": "passed"}', encoding="utf-8")
        code = run("run_qc.py", "--observations", root / "missing_obs.csv",
                   "--plot-data", root / "missing_plot.csv",
                   "--membership", root / "missing_membership.csv",
                   "--manifest", root / "missing_manifest.json",
                   "--figure", root / "missing_figure.pdf", "--width-mm", "90",
                   "--out-dir", out)
        status = json.loads((out / "qc_report.json").read_text(encoding="utf-8")).get("status")
        check(code == 2 and status == "failed", "run_qc invalidates old passing report on failure")
        check((out / "qc_commands.json").is_file(), "run_qc records command log on failure")


def main():
    try:
        test_contract()
        test_numeric_audit()
        test_merge()
        test_run_qc_invalidation()
    except Exception as exc:
        print("self-test error: %s: %s" % (type(exc).__name__, exc))
        return 1
    print("self-test failures:", len(FAILURES))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
