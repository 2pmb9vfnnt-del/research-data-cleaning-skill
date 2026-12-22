#!/usr/bin/env python3
"""Run the three figure audits, export inspection and failure-closed QC merge.

Previous reports are invalidated before work starts and new reports are built in
a per-run staging directory, so a startup or child failure cannot leave an old
passing conclusion in place. Python 3.9+; standard library only.
Exit codes: 0 merged passed/passed_with_uncheckable, 2 merged or step failure,
1 usage, startup or script error.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPORT_NAMES = ("plot_report.json", "color_report.json", "contract_report.json",
                "export_report.json", "qc_commands.json", "qc_report.json")
STEPS = ("plot", "color", "contract", "export")


def atomic_json(path, payload):
    temp = path.with_name(".%s.tmp.%d" % (path.name, os.getpid()))
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def invalidate(out_dir):
    atomic_json(out_dir / "qc_report.json", {
        "script": "run_qc.py", "version": "1.1", "status": "error",
        "reason": "a QC run started and did not complete; previous reports were invalidated",
        "reports": [],
    })
    for name in REPORT_NAMES:
        if name == "qc_report.json":
            continue
        target = out_dir / name
        if target.is_file() or target.is_symlink():
            target.unlink()


def invoke(command, log):
    entry = {"argv": command}
    try:
        proc = subprocess.run(command, capture_output=True, text=True, check=False)
        entry.update({"returncode": proc.returncode,
                      "stdout_tail": proc.stdout[-2000:], "stderr_tail": proc.stderr[-2000:]})
    except OSError as exc:
        entry.update({"returncode": -1, "stdout_tail": "",
                      "stderr_tail": "%s: %s" % (type(exc).__name__, exc)})
    log.append(entry)
    return entry["returncode"]


def parser():
    p = argparse.ArgumentParser(description="Run figure audits and merge with fixed paths.")
    p.add_argument("--observations", required=True)
    p.add_argument("--plot-data", required=True)
    p.add_argument("--membership", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--figure", action="append", required=True)
    p.add_argument("--width-mm", type=float, required=True)
    p.add_argument("--min-dpi", type=float, default=300.0)
    p.add_argument("--width-tolerance-mm", type=float, default=0.5)
    p.add_argument("--abs-tol", type=float, default=1e-9)
    p.add_argument("--rel-tol", type=float, default=1e-9)
    p.add_argument("--out-dir", required=True)
    return p


def main():
    try:
        args = parser().parse_args()
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 1
    out_dir = Path(args.out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        invalidate(out_dir)
    except OSError as exc:
        print("run_qc error: cannot invalidate output directory: %s" % exc)
        return 1
    if args.width_mm <= 0 or args.min_dpi <= 0 or args.width_tolerance_mm < 0:
        atomic_json(out_dir / "qc_report.json", {
            "script": "run_qc.py", "version": "1.1", "status": "error",
            "reason": "invalid numeric arguments: width-mm and min-dpi must be positive, tolerance non-negative",
            "reports": []})
        print("error: invalid numeric arguments")
        return 1
    if args.abs_tol < 0 or args.rel_tol < 0:
        atomic_json(out_dir / "qc_report.json", {
            "script": "run_qc.py", "version": "1.1", "status": "error",
            "reason": "invalid numeric arguments: tolerances must be non-negative", "reports": []})
        print("error: tolerances must be non-negative")
        return 1
    staging = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=".qc_run_", dir=str(out_dir)))
        py = sys.executable
        plot_report = str(staging / "plot_report.json")
        color_report = str(staging / "color_report.json")
        contract_report = str(staging / "contract_report.json")
        export_report = str(staging / "export_report.json")
        qc_report = str(staging / "qc_report.json")
        common = ["--observations", args.observations, "--plot-data", args.plot_data,
                  "--membership", args.membership, "--manifest", args.manifest,
                  "--abs-tol", str(args.abs_tol), "--rel-tol", str(args.rel_tol)]
        commands = [
            [py, str(HERE / "audit_plot.py")] + common + ["--out", plot_report],
            [py, str(HERE / "audit_color.py")] + common + ["--out", color_report],
            [py, str(HERE / "audit_contract.py"), "--plot-data", args.plot_data,
             "--manifest", args.manifest, "--abs-tol", str(args.abs_tol),
             "--rel-tol", str(args.rel_tol), "--out", contract_report],
        ]
        export_cmd = [py, str(HERE / "inspect_export.py")]
        for figure in args.figure:
            export_cmd += ["--figure", figure]
        export_cmd += ["--width-mm", str(args.width_mm), "--min-dpi", str(args.min_dpi),
                       "--width-tolerance-mm", str(args.width_tolerance_mm),
                       "--out", export_report]
        commands.append(export_cmd)
        log = []
        for command in commands:
            invoke(command, log)
        step_codes = {label: log[index]["returncode"] for index, label in enumerate(STEPS)}
        merge_cmd = [py, str(HERE / "merge_qc.py"),
                     "--plot-report", plot_report, "--color-report", color_report,
                     "--contract-report", contract_report, "--export-report", export_report,
                     "--out", qc_report]
        for label in STEPS:
            merge_cmd += ["--step-exit", "%s=%d" % (label, step_codes[label])]
        merge_code = invoke(merge_cmd, log)
        atomic_json(staging / "qc_commands.json", {
            "script": "run_qc.py", "version": "1.1", "staging_dir": str(staging),
            "step_exits": step_codes, "commands": log})

        stage_qc = staging / "qc_report.json"
        report = None
        if stage_qc.is_file():
            try:
                report = json.loads(stage_qc.read_text(encoding="utf-8"))
            except Exception:
                report = None
        report_status = report.get("status") if isinstance(report, dict) else None
        final_ok = (merge_code == 0 and all(code == 0 for code in step_codes.values())
                    and report_status in ("passed", "passed_with_uncheckable"))
        if not final_ok and report_status in ("passed", "passed_with_uncheckable"):
            report = {"script": "run_qc.py", "version": "1.1", "status": "failed",
                      "reason": "one or more audit steps failed or the merger did not complete",
                      "step_exits": step_codes, "merge_returncode": merge_code, "reports": []}
            atomic_json(stage_qc, report)
        elif not stage_qc.is_file() or report is None or report_status not in (
                "passed", "passed_with_uncheckable", "failed", "error"):
            report = {"script": "run_qc.py", "version": "1.1", "status": "failed",
                      "reason": "merger produced no valid report",
                      "step_exits": step_codes, "merge_returncode": merge_code, "reports": []}
            atomic_json(stage_qc, report)
        for name in REPORT_NAMES:
            source = staging / name
            if source.is_file():
                os.replace(source, out_dir / name)
        if final_ok:
            return 0
        if merge_code in (0, 2) and all(code >= 0 for code in step_codes.values()):
            return 2
        return 1
    except Exception as exc:
        print("run_qc error: %s: %s" % (type(exc).__name__, exc))
        return 1
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
