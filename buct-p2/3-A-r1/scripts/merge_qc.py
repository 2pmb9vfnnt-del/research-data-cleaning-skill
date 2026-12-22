#!/usr/bin/env python3
"""Failure-closed, freshness-aware merger for figure audit and export reports.

Python 3.9+; standard library only.
Exit codes: 0 merged passed or passed_with_uncheckable, 2 merged failed
(including missing, unreadable, unparseable, invalid, failed, error, stale,
manifest-evidence mismatch or nonzero step-exit reports), 1 script error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

NORMAL = {"passed", "passed_with_uncheckable"}
KNOWN = NORMAL | {"failed", "error"}
TARGETS = (
    ("plot", "plot_report"),
    ("color", "color_report"),
    ("contract", "contract_report"),
    ("export", "export_report"),
)
STEP_LABELS = ("plot", "color", "contract", "export")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(manifest_path, expected_sha):
    problems, checked = [], []
    path = Path(manifest_path).resolve()
    if not path.is_file():
        return [{"path": str(path), "reason": "manifest is missing"}], []
    try:
        actual_sha = sha256_file(path)
    except OSError as exc:
        return [{"path": str(path), "reason": "cannot hash manifest: %s" % exc}], []
    if not HEX64.fullmatch(str(expected_sha or "").lower()) or actual_sha != str(expected_sha).lower():
        problems.append({"path": str(path), "reason": "manifest sha256 changed",
                         "expected": expected_sha, "actual": actual_sha})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        problems.append({"path": str(path), "reason": "manifest unreadable: %s" % exc})
        return problems, checked
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list) or not files:
        problems.append({"path": str(path), "reason": "manifest.files is missing or empty"})
        return problems, checked
    for index, entry in enumerate(files):
        if not isinstance(entry, dict):
            problems.append({"path": str(path), "index": index,
                             "reason": "manifest file entry is not an object"})
            continue
        raw_path = entry.get("path")
        role = str(entry.get("role") or "").strip()
        digest = str(entry.get("sha256") or "").strip().lower()
        if not raw_path or not role or not HEX64.fullmatch(digest):
            problems.append({"path": str(path), "index": index,
                             "reason": "manifest entry needs path, role and sha256"})
            continue
        target = Path(str(raw_path))
        if not target.is_absolute():
            target = path.parent / target
        target = target.resolve()
        if target == path:
            problems.append({"path": str(target), "reason": "manifest lists itself"})
            continue
        if not target.is_file():
            problems.append({"path": str(target), "reason": "manifest evidence missing"})
            continue
        try:
            actual = sha256_file(target)
        except OSError as exc:
            problems.append({"path": str(target), "reason": "cannot hash evidence: %s" % exc})
            continue
        if actual != digest:
            problems.append({"path": str(target), "reason": "manifest evidence sha256 changed",
                             "expected": digest, "actual": actual})
        else:
            checked.append({"path": str(target), "sha256": digest, "kind": "manifest_evidence"})
    return problems, checked


def freshness(data, report_path):
    script = str(data.get("script") or "")
    if script == "inspect_export.py":
        raw = data.get("figures")
        if not isinstance(raw, list) or not raw:
            return False, [{"reason": "export report has no figure freshness records"}], []
        items, label = raw, "figure"
    else:
        raw = data.get("inputs")
        if not isinstance(raw, dict) or not raw:
            return False, [{"reason": "report has no input freshness metadata"}], []
        items, label = list(raw.values()), "input"
    problems, checked = [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            problems.append({"index": index, "reason": "freshness record is not an object"})
            continue
        path_text, digest = item.get("path"), str(item.get("sha256") or "").strip().lower()
        if not path_text:
            problems.append({"index": index, "reason": "freshness record has no path"})
            continue
        if not HEX64.fullmatch(digest):
            problems.append({"path": str(path_text), "reason": "freshness record has invalid sha256"})
            continue
        path = Path(str(path_text))
        if not path.is_absolute():
            path = Path(report_path).parent / path
        path = path.resolve()
        if not path.is_file():
            problems.append({"path": str(path), "reason": "recorded %s is missing" % label})
            continue
        try:
            actual = sha256_file(path)
        except OSError as exc:
            problems.append({"path": str(path), "reason": "cannot hash %s: %s" % (label, exc)})
            continue
        if actual != digest:
            problems.append({"path": str(path), "reason": "%s sha256 changed" % label,
                             "expected": digest, "actual": actual})
        else:
            checked.append({"path": str(path), "sha256": digest, "kind": label})
    if script != "inspect_export.py":
        manifest_item = data.get("inputs", {}).get("manifest")
        if not isinstance(manifest_item, dict) or not manifest_item.get("path"):
            problems.append({"reason": "audit report has no manifest freshness record"})
        else:
            path = Path(str(manifest_item["path"]))
            if not path.is_absolute():
                path = Path(report_path).parent / path
            mproblems, mchecked = verify_manifest(path, manifest_item.get("sha256"))
            problems.extend(mproblems)
            checked.extend(mchecked)
    return not problems and bool(checked), problems, checked


def read_report(label, raw_path):
    path = Path(raw_path)
    entry = {"audit": label, "path": str(path), "exists": path.is_file(), "readable": False,
             "parsed": False, "status": "missing", "reason": "", "fresh": False,
             "stale_inputs": [], "checked_inputs": []}
    if not entry["exists"]:
        entry["reason"] = "report file is missing"
        return entry
    try:
        entry["sha256"] = sha256_file(path)
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        entry["status"], entry["reason"] = "unreadable", "%s: %s" % (type(exc).__name__, exc)
        return entry
    except UnicodeDecodeError as exc:
        entry["status"], entry["reason"] = "unparseable", "%s: %s" % (type(exc).__name__, exc)
        return entry
    entry["readable"] = True
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        entry["status"], entry["reason"] = "unparseable", "invalid JSON: %s" % exc
        return entry
    entry["parsed"] = True
    if not isinstance(data, dict):
        entry["status"], entry["reason"] = "invalid", "top-level JSON value must be an object"
        return entry
    status = data.get("status")
    if not isinstance(status, str):
        entry["status"], entry["reason"] = "invalid", "report status is missing or not a string"
        return entry
    status = status.strip().lower()
    if status not in KNOWN:
        entry["status"], entry["reason"] = "invalid", "unrecognized report status: %r" % status
        return entry
    entry["status"] = status
    if isinstance(data.get("summary"), dict):
        entry["summary"] = data["summary"]
    ok, problems, checked = freshness(data, path)
    entry["fresh"] = ok
    entry["stale_inputs"] = problems[:200]
    entry["checked_inputs"] = checked[:500]
    if status in ("failed", "error"):
        reason = data.get("error")
        entry["reason"] = str(reason) if reason else "audit reported status=%s" % status
    elif not ok:
        entry["reason"] = "stale or unverifiable report: %d freshness problem(s)" % len(problems)
    return entry


def parse_step_exits(values):
    codes, problems = {}, []
    for item in values:
        if "=" not in item:
            problems.append({"step_exit": item, "reason": "expected label=code"})
            continue
        label, raw = item.split("=", 1)
        label = label.strip().lower()
        if label not in STEP_LABELS:
            problems.append({"step_exit": item, "reason": "unknown step label"})
            continue
        try:
            code = int(raw.strip())
        except ValueError:
            problems.append({"step_exit": item, "reason": "non-integer exit code"})
            continue
        if label in codes:
            problems.append({"step_exit": item, "reason": "duplicate step label"})
            continue
        codes[label] = code
    if values:
        for label in STEP_LABELS:
            if label not in codes:
                problems.append({"step": label, "reason": "required step exit code missing"})
        for label, code in sorted(codes.items()):
            if code != 0:
                problems.append({"step": label, "step_exit": code,
                                 "reason": "audit or export step exited nonzero"})
    return codes, problems


def main():
    parser = argparse.ArgumentParser(
        description="Merge figure audit and export reports with failure-closed freshness checks.")
    parser.add_argument("--plot-report", required=True)
    parser.add_argument("--color-report", required=True)
    parser.add_argument("--contract-report", required=True)
    parser.add_argument("--export-report", required=True)
    parser.add_argument("--step-exit", action="append", default=None,
                        help="optional label=code for plot/color/contract/export; all four required when used")
    parser.add_argument("--out", required=True)
    try:
        args = parser.parse_args()
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 1
    try:
        paths = {"plot": args.plot_report, "color": args.color_report,
                 "contract": args.contract_report, "export": args.export_report}
        entries = [read_report(label, paths[label]) for label, _ in TARGETS]
        step_codes, step_problems = parse_step_exits(args.step_exit or [])
        bad = [entry for entry in entries if entry["status"] not in NORMAL or not entry["fresh"]]
        uncheckable = [entry for entry in entries
                       if entry["status"] == "passed_with_uncheckable" and entry["fresh"]]
        merged = "failed" if bad or step_problems else ("passed_with_uncheckable" if uncheckable else "passed")
        report = {
            "script": "merge_qc.py", "version": "1.2", "python_min": "3.9",
            "status": merged, "reports": entries,
            "step_exit_checks": {"provided": bool(args.step_exit), "codes": step_codes,
                                 "problems": step_problems},
            "summary": {
                "reports": len(entries),
                "passed": sum(1 for e in entries if e["status"] == "passed" and e["fresh"]),
                "passed_with_uncheckable": len(uncheckable),
                "failed_or_invalid": len(bad),
                "step_failures": len(step_problems),
            },
            "rules": [
                "Four reports are required: plot, color, contract and export.",
                "Any missing, unreadable, unparseable, invalid, failed or error report makes the merged status failed.",
                "Each report must record input or figure paths and SHA-256 values; changed files or metadata make it stale.",
                "Reports carrying a manifest must have every manifest.files evidence entry present with matching SHA-256.",
                "When step exits are supplied, all four plot/color/contract/export codes are required and any nonzero code fails the merge.",
                "Otherwise any passed_with_uncheckable makes the merged status passed_with_uncheckable; only four fresh passed reports produce passed.",
            ],
            "limitations": [
                "The merger verifies status, JSON structure, input and manifest-evidence freshness, and supplied step exits; it does not replace the individual audits.",
                "Hashes are snapshots taken at merge time; changing any recorded or manifest-listed evidence requires re-running the audits or merger.",
                "A passed_with_uncheckable merge still requires the listed manual checks before delivery.",
            ],
        }
        code = 0 if merged != "failed" else 2
    except Exception as exc:
        report = {"script": "merge_qc.py", "version": "1.2", "python_min": "3.9",
                  "status": "error", "error": "%s: %s" % (type(exc).__name__, exc), "reports": []}
        code = 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("qc merge status=%s -> %s" % (report.get("status"), args.out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
