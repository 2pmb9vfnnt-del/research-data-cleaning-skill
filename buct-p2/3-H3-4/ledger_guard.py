"""Structural closure check for the machine-readable evidence ledger.

Executes the ledger field_contract, checks identifiers, required fields,
references, types and status consistency. It does not validate numbers,
statistics, captions or rendered visuals. Python 3.9+, standard library.
"""
import json
import math
import re
import sys
from pathlib import Path

_STATUS = {"success", "partial", "failed"}
_RESULT = {"PASS", "FAIL", "UNVERIFIED"}
_SCOPE = ("structural closure and field_contract checks only; not numeric, "
          "statistical, caption or visual validation")
_CORE = {
    "E": ("id", "path", "role", "sha256", "format", "sheet_or_table",
          "rows", "columns", "unit", "read_method"),
    "S": ("id", "kind", "method", "scope", "n_level", "inputs",
          "affected_rows", "reason", "confirmation"),
    "V": ("id", "layer_id", "plot_type", "rationale", "rejected_types",
          "geom", "aes", "input_refs", "stat", "n_level",
          "error_definition", "caption_name", "color_range"),
    "C": ("id", "text", "refs", "values", "check_ids"),
    "K": ("id", "target", "expected", "actual", "result", "evidence"),
}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _present(value):
    """True for a meaningful value; zero and false are valid, blanks are not."""
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value) and all(_present(item) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(_nonempty(key) and _present(item)
                                   for key, item in value.items())
    return False


def _contract(ledger, errors):
    raw = ledger.get("field_contract")
    if not isinstance(raw, dict):
        errors.append("field_contract: expected an object")
        raw = {}
    out = {}
    for kind, core in _CORE.items():
        fields = raw.get(kind)
        if (not isinstance(fields, list) or not fields
                or not all(_nonempty(field) for field in fields)):
            errors.append(f"field_contract.{kind}: expected a non-empty list of field names")
            fields = list(core)
        else:
            if len(set(fields)) != len(fields):
                errors.append(f"field_contract.{kind}: duplicate field names")
            missing = [field for field in core if field not in fields]
            if missing:
                errors.append(f"field_contract.{kind}: cannot drop core fields: "
                              + ", ".join(missing))
            fields = list(dict.fromkeys(list(fields) + missing))
        out[kind] = fields
    return out


def _records(ledger, kind, errors):
    raw = ledger.get(kind)
    if not isinstance(raw, list):
        errors.append(f"{kind}: expected a list")
        return {}
    found = {}
    for pos, rec in enumerate(raw, 1):
        if not isinstance(rec, dict):
            errors.append(f"{kind}[{pos}]: expected an object")
            continue
        rid = rec.get("id")
        if not _nonempty(rid) or not re.fullmatch(kind + r"-[A-Za-z0-9_.-]+", rid):
            errors.append(f"{kind}[{pos}]: invalid or missing id")
            continue
        if rid in found:
            errors.append(f"{kind}: duplicate id {rid}")
        else:
            found[rid] = rec
    return found


def _check_fields(rec, kind, fields, errors, where):
    for field in fields:
        if field not in rec:
            errors.append(f"{where}: missing {field}")
        elif not _present(rec[field]):
            errors.append(f"{where}: empty {field}")


def _refs(rec, key, allowed, errors, where):
    refs = rec.get(key)
    if not isinstance(refs, list) or not refs or not all(_nonempty(x) for x in refs):
        errors.append(f"{where}: {key} must be a non-empty list of IDs")
        return
    for ref in refs:
        if ref not in allowed:
            errors.append(f"{where}: unknown reference {ref} in {key}")


def _ref_values(rec, key):
    raw = rec.get(key)
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def validate(ledger):
    """Return a structural report for a loaded ledger object."""
    errors = []
    warnings = []
    if not isinstance(ledger, dict):
        return {"structure": "FAIL", "errors": ["ledger: expected a JSON object"],
                "warnings": [], "counts": {}, "scope": _SCOPE}

    status = ledger.get("status")
    if status not in _STATUS:
        errors.append("status must be success, partial or failed")
    if not _nonempty(ledger.get("case_id")):
        if status == "success":
            errors.append("success requires a non-empty case_id")
        else:
            warnings.append("case_id is empty")

    contract = _contract(ledger, errors)
    e = _records(ledger, "E", errors)
    s = _records(ledger, "S", errors)
    v = _records(ledger, "V", errors)
    c = _records(ledger, "C", errors)
    k = _records(ledger, "K", errors)
    allowed_inputs = set(e) | set(s)

    for rid, rec in e.items():
        where = f"E {rid}"
        _check_fields(rec, "E", contract["E"], errors, where)
        sha = rec.get("sha256")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            errors.append(f"{where}: sha256 must be 64 lowercase hex digits")
        for key in ("rows", "columns"):
            value = rec.get(key)
            if type(value) is not int or value < 0:
                errors.append(f"{where}: {key} must be a non-negative integer")

    for rid, rec in s.items():
        where = f"S {rid}"
        _check_fields(rec, "S", contract["S"], errors, where)
        _refs(rec, "inputs", allowed_inputs, errors, where)
        value = rec.get("affected_rows")
        if type(value) is not int or value < 0:
            errors.append(f"{where}: affected_rows must be a non-negative integer")

    for rid, rec in v.items():
        where = f"V {rid}"
        _check_fields(rec, "V", contract["V"], errors, where)
        _refs(rec, "input_refs", allowed_inputs, errors, where)
        aes = rec.get("aes")
        if not isinstance(aes, dict) or not aes:
            errors.append(f"{where}: aes must be a non-empty mapping")

    for rid, rec in c.items():
        where = f"C {rid}"
        _check_fields(rec, "C", contract["C"], errors, where)
        _refs(rec, "refs", set(v) | set(s), errors, where)
        _refs(rec, "check_ids", set(k), errors, where)

    for rid, rec in k.items():
        where = f"K {rid}"
        _check_fields(rec, "K", contract["K"], errors, where)
        if rec.get("result") not in _RESULT:
            errors.append(f"{where}: result must be PASS, FAIL or UNVERIFIED")

    anomalies = ledger.get("anomalies")
    if not isinstance(anomalies, list):
        errors.append("anomalies: expected a list")
        anomalies = []
    for pos, item in enumerate(anomalies, 1):
        if not isinstance(item, dict):
            errors.append(f"anomalies[{pos}]: expected an object")
            continue
        for key in ("id", "type", "detail", "impact", "action", "status"):
            if not _nonempty(item.get(key)):
                errors.append(f"anomalies[{pos}]: missing {key}")
        if "blocking" in item and type(item.get("blocking")) is not bool:
            errors.append(f"anomalies[{pos}]: blocking must be boolean")

    changes = ledger.get("changes")
    if not isinstance(changes, list):
        errors.append("changes: expected a list")
    uncertainties = ledger.get("uncertainties", [])
    if not isinstance(uncertainties, list):
        errors.append("uncertainties: expected a list")

    if status == "success":
        for kind, index in (("E", e), ("S", s), ("V", v), ("C", c), ("K", k)):
            if not index:
                errors.append(f"success requires at least one {kind} record")
        for rid, rec in k.items():
            if rec.get("result") != "PASS":
                errors.append(f"success conflicts with {rid} result {rec.get('result')}")
        cited_v = set()
        for rec in c.values():
            cited_v.update(ref for ref in _ref_values(rec, "refs") if ref in v)
        for rid in v:
            if rid not in cited_v:
                errors.append(f"success requires V {rid} to be referenced by at least one C record")
        for item in anomalies:
            if (isinstance(item, dict) and item.get("blocking") is True
                    and item.get("status") != "resolved"):
                errors.append(f"success conflicts with blocking anomaly {item.get('id')}")

    for kind, index in (("E", e), ("S", s), ("V", v), ("C", c), ("K", k)):
        if not index:
            warnings.append(f"{kind} is empty")
    bad = [rid for rid, rec in k.items() if rec.get("result") != "PASS"]
    if bad:
        warnings.append("non-PASS checks present: " + ", ".join(bad))

    return {
        "structure": "FAIL" if errors else "PASS",
        "errors": errors,
        "warnings": warnings,
        "counts": {kind: len(index) for kind, index in
                   (("E", e), ("S", s), ("V", v), ("C", c), ("K", k))},
        "anomalies": len(anomalies),
        "scope": _SCOPE,
    }


def validate_file(path):
    """Read a UTF-8 JSON ledger and return a structural report."""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"structure": "FAIL", "errors": [f"{type(exc).__name__}: {exc}"],
                "warnings": [], "counts": {}, "scope": _SCOPE}
    return validate(data)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python ledger_guard.py evidence.json")
        raise SystemExit(2)
    report = validate_file(sys.argv[1])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["structure"] == "PASS" else 1)
