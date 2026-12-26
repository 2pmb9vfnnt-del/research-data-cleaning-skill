#!/usr/bin/env python3
"""Wrapper for audit_deck.py: task-quote verification and schema-aware contracts.

It does not modify PowerPoint files. It rejects approximate or range wording in
supplementary target quotes and downgrades non-enumerable output contracts to
not_run after the mechanical audit.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_deck  # noqa: E402

CUSTOM = {"--task", "--slides-quote", "--duration-quote", "--target-report"}
APPROX = (
    "约", "大约", "左右", "不超过", "最多", "至多", "至少", "不少于",
    "不大于", "不小于", "≈", "~", "～", "至", "到", "approximately",
    "approx", "about", "around", "at most", "up to", "no more than",
    "no less than", "maximum", "minimum", "max", "between", "≤", "≥",
)
RANGE_RES = (
    re.compile(r"\d+(?:\.\d+)?[-–—~～至到]\d+(?:\.\d+)?(?:张幻灯片|页|张|分钟|min(?:ute)?s?|slides?|pages?)"),
    re.compile(r"(?:between|from)\d+(?:\.\d+)?(?:and|to)\d+(?:\.\d+)?(?:minutes?|min|slides?|pages?)"),
)
FW = str.maketrans("０１２３４５６７８９．", "0123456789.")


def norm(value):
    return re.sub(r"\s+", "", str(value)).translate(FW)


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def unique(items):
    out = []
    for item in items:
        if isinstance(item, str) and item and item not in out:
            out.append(item)
    return out


def contract_fields(oc):
    if isinstance(oc, list):
        return unique([x if isinstance(x, str) else x.get("name") for x in oc if isinstance(x, (str, dict))])
    if not isinstance(oc, dict):
        return []
    props = oc.get("properties")
    if isinstance(props, dict):
        req = oc.get("required") if isinstance(oc.get("required"), list) else []
        return unique(list(props) + [x for x in req if isinstance(x, str)])
    if "$schema" in oc or oc.get("type") == "object":
        req = oc.get("required") if isinstance(oc.get("required"), list) else []
        return unique([x for x in req if isinstance(x, str)])
    for key in ("fields", "required_fields", "required", "schema", "required_outputs", "output_fields"):
        val = oc.get(key)
        if isinstance(val, dict):
            inner = contract_fields(val)
            return inner if inner else unique(list(val))
        if isinstance(val, list):
            return unique([x if isinstance(x, str) else x.get("name") for x in val if isinstance(x, (str, dict))])
    meta = {"description", "notes", "version", "schema", "$schema", "title"}
    return [k for k in oc if k not in meta]


def check_one(kind, expected, quote, task_norm):
    if not quote or not quote.strip():
        return {"status": "fail", "reason": "missing quote"}
    q = norm(quote)
    if q not in task_norm:
        return {"status": "fail", "reason": "quote is not a literal substring of task.md"}
    for pat in RANGE_RES:
        m = pat.search(q)
        if m:
            return {"status": "fail", "reason": "range wording is not an exact target", "match": m.group(0)}
    low = q.lower()
    bad = [m for m in APPROX if m in low]
    if bad:
        return {"status": "fail", "reason": "approximate or bound wording is not an exact target", "markers": bad}
    if kind == "slides":
        pattern = r"(?<!第)(\d+)-?(?:张幻灯片|页|张|slides?|pages?)"
    else:
        pattern = r"(\d+(?:\.\d+)?)-?(?:分钟|min(?:ute)?s?)"
    nums = re.findall(pattern, q)
    if not nums:
        return {"status": "fail", "reason": "quote has no exact number with the required unit"}
    if not any(abs(float(n) - float(expected)) < 1e-9 for n in nums):
        return {"status": "fail", "reason": "quote number does not match target", "found": nums}
    return {"status": "pass", "value": expected, "quote": quote, "numbers": nums}


def verify_supplements(task_path, slides, slides_quote, duration, duration_quote):
    p = Path(task_path)
    report = {
        "schema": "academic-slide-template-adapter/target-audit-v1",
        "kind": "supplement-check",
        "task": {"path": str(p), "exists": p.exists()},
        "targets": {},
        "status": "not_run",
        "issues": [],
    }
    if slides is None and duration is None:
        report["issues"].append("no supplementary target supplied")
        return report
    if not p.exists():
        report["status"] = "fail"
        report["issues"].append("task.md is missing")
        return report
    data = p.read_bytes()
    text = data.decode("utf-8", errors="replace")
    report["task"]["sha256"] = hashlib.sha256(data).hexdigest()
    task_norm = norm(text)
    if slides is not None:
        report["targets"]["slides"] = check_one("slides", slides, slides_quote, task_norm)
    if duration is not None:
        report["targets"]["duration_min"] = check_one("duration", duration, duration_quote, task_norm)
    for item in report["targets"].values():
        if item.get("status") != "pass":
            report["issues"].append(item.get("reason", "target check failed"))
    report["status"] = "pass" if not report["issues"] else "fail"
    return report


def strip_custom(argv):
    kept, vals, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in CUSTOM:
            if i + 1 >= len(argv):
                raise ValueError("%s requires a value" % a)
            vals[a] = argv[i + 1]
            i += 2
            continue
        matched = False
        for name in CUSTOM:
            if a.startswith(name + "="):
                vals[name] = a[len(name) + 1:]
                matched = True
                break
        if matched:
            i += 1
        else:
            kept.append(a)
            i += 1
    return kept, vals


def find_values(argv, name):
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == name:
            if i + 1 < len(argv):
                out.append(argv[i + 1])
                i += 2
                continue
        elif a.startswith(name + "="):
            out.append(a.split("=", 1)[1])
        i += 1
    return out


def parse_num(raw, name):
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise ValueError("%s must be numeric" % name)


def postprocess_report(path):
    p = Path(path)
    if not p.exists():
        return
    report = json.loads(p.read_text(encoding="utf-8"))
    changed = False
    for c in report.get("checks", []):
        if isinstance(c, dict) and c.get("id") == "result_contract" and c.get("status") == "warn":
            c["prior_notes"] = c.get("notes", [])
            c["status"] = "not_run"
            c["message"] = "output_contract or case_id could not be verified; complete is blocked"
            changed = True
    if not changed:
        return
    counts = {"pass": 0, "fail": 0, "warn": 0, "not_run": 0}
    for c in report.get("checks", []):
        if isinstance(c, dict) and c.get("status") in counts:
            counts[c["status"]] += 1
    report["summary"] = {
        "status": "fail" if counts["fail"] else ("pass_with_gaps" if counts["not_run"] else "pass"),
        "exit_code": 1 if counts["fail"] else 0,
        "counts": counts,
        "scope": "mechanical checks only; visual and scientific review remain separate",
    }
    write_json(path, report)


def run_audit_wrapper():
    argv = sys.argv[1:]
    if not argv or argv[0] != "audit":
        return audit_deck.main()
    kept, extras = strip_custom(argv[1:])
    s_vals = find_values(kept, "--target-slides")
    d_vals = find_values(kept, "--duration-min")
    if len(s_vals) > 1 or len(d_vals) > 1:
        print("duplicate target-slides or duration-min", file=sys.stderr)
        return 1
    slides = parse_num(s_vals[0], "--target-slides") if s_vals else None
    duration = parse_num(d_vals[0], "--duration-min") if d_vals else None
    if slides is not None or duration is not None:
        task = extras.get("--task", "/input/task.md")
        report_path = extras.get("--target-report", "/app/work/target-check.json")
        report = verify_supplements(
            task, slides, extras.get("--slides-quote"), duration, extras.get("--duration-quote")
        )
        write_json(report_path, report)
        if report["status"] != "pass":
            print("supplementary target verification failed: %s" % "，".join(report["issues"]), file=sys.stderr)
            return 1
    elif "--slides-quote" in extras or "--duration-quote" in extras:
        print("quote supplied without a corresponding target value", file=sys.stderr)
        return 1
    audit_deck.contract_fields = contract_fields
    sys.argv = [sys.argv[0], "audit"] + kept
    code = audit_deck.main()
    reports = find_values(kept, "--report")
    if reports:
        postprocess_report(reports[-1])
    return code


def selftest():
    fixture = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["case_id"],
        "properties": {
            "case_id": {"type": "string"},
            "status": {"type": "string"},
            "outputs": {"type": "object"},
        },
    }
    fields = contract_fields(fixture)
    assert fields == ["case_id", "status", "outputs"], fields
    assert "type" not in fields and "properties" not in fields
    assert contract_fields({"case_id": "x", "outputs": {}}) == ["case_id", "outputs"]
    assert contract_fields({"fields": ["case_id", "status"]}) == ["case_id", "status"]
    t = norm("共10页")
    assert check_one("slides", 10, "共10页", t)["status"] == "pass"
    assert check_one("slides", 10, "8-10页", t)["status"] == "fail"
    t2 = norm("报告10分钟")
    assert check_one("duration", 10, "10分钟", t2)["status"] == "pass"
    assert check_one("duration", 10, "3至5分钟", t2)["status"] == "fail"
    print("selftest ok")
    return 0


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "selftest":
        return selftest()
    if len(sys.argv) >= 2 and sys.argv[1] == "audit":
        return run_audit_wrapper()
    return audit_deck.main()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as exc:
        print("invocation error: %s" % exc, file=sys.stderr)
        sys.exit(2)
