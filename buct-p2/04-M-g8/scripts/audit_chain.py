#!/usr/bin/env python3
"""Case-agnostic provenance helpers for the auditable analysis skill."""

import argparse
import hashlib
import json
import math
import os
import stat
import sys
import tempfile
from pathlib import Path


STAGE_ORDER = (
    "manifest",
    "profile",
    "clean",
    "query/analysis",
    "figures",
    "report",
    "verify",
)
STAGE_SET = set(STAGE_ORDER)


def _reject_nonfinite_constant(token):
    raise ValueError("non-finite JSON constant: %s" % token)


def _ensure_finite(value, path="$"):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number at %s" % path)
    elif isinstance(value, dict):
        for key, item in value.items():
            _ensure_finite(item, "%s.%s" % (path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _ensure_finite(item, "%s[%d]" % (path, index))


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                obj,
                handle,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(root, target):
    if target is None:
        target = root
    try:
        text = os.fsdecode(target)
    except TypeError:
        text = str(target)
    try:
        return Path(text).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return text


def _add_exception(errors, path, exc):
    errors.append({
        "path": path,
        "error": "%s: %s" % (type(exc).__name__, exc),
    })


def build_manifest(root):
    root = Path(root).resolve()
    if not root.is_dir():
        raise OSError("input directory does not exist: %s" % root)

    files = []
    symlinks = []
    errors = []

    def on_walk_error(exc):
        _add_exception(
            errors,
            _relative(root, getattr(exc, "filename", None)),
            exc,
        )

    for dirpath, dirnames, filenames in os.walk(
        root, followlinks=False, onerror=on_walk_error
    ):
        base = Path(dirpath)
        dirnames.sort()
        filenames.sort()

        for name in list(dirnames):
            candidate = base / name
            if os.path.islink(candidate):
                dirnames.remove(name)
                rel = candidate.relative_to(root).as_posix()
                try:
                    target = os.readlink(candidate)
                except OSError as exc:
                    _add_exception(errors, rel, exc)
                    continue
                symlinks.append({"path": rel, "target": target})

        for name in filenames:
            candidate = base / name
            rel = candidate.relative_to(root).as_posix()
            if os.path.islink(candidate):
                try:
                    target = os.readlink(candidate)
                except OSError as exc:
                    _add_exception(errors, rel, exc)
                else:
                    symlinks.append({"path": rel, "target": target})
                continue

            try:
                info = candidate.lstat()
            except OSError as exc:
                _add_exception(errors, rel, exc)
                continue

            if not stat.S_ISREG(info.st_mode):
                errors.append({"path": rel, "error": "not a regular file"})
                continue

            try:
                digest = file_sha256(candidate)
            except OSError as exc:
                _add_exception(errors, rel, exc)
                continue

            files.append({
                "path": rel,
                "bytes": info.st_size,
                "sha256": digest,
            })

    files.sort(key=lambda item: item["path"])
    symlinks.sort(key=lambda item: item["path"])
    errors.sort(key=lambda item: (item["path"], item["error"]))
    return {
        "schema": "input-manifest/v1",
        "root": str(root),
        "ok": not errors,
        "file_count": len(files),
        "total_bytes": sum(item["bytes"] for item in files),
        "files": files,
        "symlinks": symlinks,
        "errors": errors,
    }


def is_nonnegative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def string_list(value, allow_empty=False):
    return (
        isinstance(value, list)
        and (allow_empty or bool(value))
        and all(nonempty_str(item) for item in value)
    )


def load_json(path, label, errors):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = json.load(handle, parse_constant=_reject_nonfinite_constant)
        _ensure_finite(value)
        return value
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        errors.append("cannot read %s: %s" % (label, exc))
        return None


def validate_rules(rules, errors):
    if not isinstance(rules, dict) or not isinstance(rules.get("rules"), list):
        errors.append("rules file must be an object with a rules array")
        return None

    rule_ids = set()
    for index, rule in enumerate(rules["rules"], start=1):
        label = "rule %d" % index
        if not isinstance(rule, dict):
            errors.append("%s must be an object" % label)
            continue

        rule_id = rule.get("rule_id")
        if not nonempty_str(rule_id):
            errors.append("%s missing non-empty rule_id" % label)
        else:
            label = "rule %s" % rule_id
            if rule_id in rule_ids:
                errors.append("%s is duplicated" % label)
            else:
                rule_ids.add(rule_id)

        if not is_nonnegative_int(rule.get("priority")):
            errors.append("%s.priority must be a non-negative integer" % label)
        for key in ("condition", "effect"):
            if not nonempty_str(rule.get(key)):
                errors.append("%s.%s must be a non-empty string" % (label, key))
        if not string_list(rule.get("columns")):
            errors.append("%s.columns must be a non-empty array of strings" % label)

    return rule_ids


def validate_registry(registry, rule_ids_available, errors):
    if not isinstance(registry, dict):
        errors.append("result registry must be a top-level object")
        return None

    result_ids = set(registry.keys())
    for result_id, entry in registry.items():
        label = "result %s" % result_id
        if not nonempty_str(result_id):
            errors.append("%s has an invalid result_id" % label)
        if not isinstance(entry, dict):
            errors.append("%s must be an object" % label)
            continue

        for key in ("n_num", "n_den"):
            if key not in entry:
                errors.append("%s missing %s" % (label, key))
                continue
            value = entry[key]
            if value is None:
                if not nonempty_str(entry.get("undefined_reason")):
                    errors.append("%s.%s is null without undefined_reason" % (label, key))
            elif not is_nonnegative_int(value):
                errors.append("%s.%s must be a non-negative integer or null" % (label, key))

        if "value" not in entry:
            errors.append("%s missing value" % label)
        elif entry["value"] is None and not nonempty_str(entry.get("undefined_reason")):
            errors.append("%s.value is null without undefined_reason" % label)

        for key in (
            "numerator_definition",
            "denominator_definition",
            "analysis_view",
            "missing_policy",
            "source_locator",
        ):
            if not nonempty_str(entry.get(key)):
                errors.append("%s.%s must be a non-empty string" % (label, key))

        result_rules = entry.get("rule_ids")
        if not string_list(result_rules, allow_empty=True):
            errors.append("%s.rule_ids must be an array of non-empty strings" % label)
        elif rule_ids_available is not None:
            for rule_id in result_rules:
                if rule_id not in rule_ids_available:
                    errors.append("%s references missing rule_id: %s" % (label, rule_id))

    return result_ids


def check_ledger(ledger_path, rules_path, registry_path):
    errors = []
    ledger = load_json(ledger_path, "ledger", errors)
    rules = load_json(rules_path, "rules", errors)
    registry = load_json(registry_path, "result registry", errors)

    rule_ids_available = validate_rules(rules, errors) if rules is not None else None
    registry_ids = (
        validate_registry(registry, rule_ids_available, errors)
        if registry is not None
        else None
    )

    if ledger is None:
        return {
            "ok": False,
            "steps": 0,
            "rules": len(rule_ids_available) if rule_ids_available is not None else 0,
            "results": len(registry_ids) if registry_ids is not None else 0,
            "errors": errors,
        }

    steps = ledger.get("steps") if isinstance(ledger, dict) else None
    if not isinstance(steps, list) or not steps:
        errors.append("ledger.steps must be a non-empty array")
        steps = []

    source_n = ledger.get("source_n") if isinstance(ledger, dict) else None
    if source_n is not None and not is_nonnegative_int(source_n):
        errors.append("ledger.source_n must be a non-negative integer")
        source_n = None

    seen_index = {}
    steps_by_id = {}
    branch_last = {}

    for index, step in enumerate(steps, start=1):
        label = "step %d" % index
        if not isinstance(step, dict):
            errors.append("%s must be an object" % label)
            continue

        step_id = step.get("step_id")
        if not nonempty_str(step_id):
            errors.append("%s missing non-empty step_id" % label)
        else:
            label = "step %s" % step_id
            if step_id in seen_index:
                errors.append("%s is duplicated" % label)

        stage = step.get("stage")
        if not nonempty_str(stage) or stage not in STAGE_SET:
            errors.append("%s.stage must be one of %s" % (label, ", ".join(STAGE_ORDER)))

        branch = step.get("branch")
        if not nonempty_str(branch):
            errors.append("%s.branch must be a non-empty string" % label)

        if "parent_step_id" not in step:
            errors.append("%s missing parent_step_id" % label)
            parent = None
        else:
            parent = step.get("parent_step_id")
            if parent is not None and not nonempty_str(parent):
                errors.append("%s.parent_step_id must be null or a non-empty string" % label)
                parent = None

        for key in ("before", "kept", "removed"):
            if not is_nonnegative_int(step.get(key)):
                errors.append("%s.%s must be a non-negative integer" % (label, key))

        step_rules = step.get("rule_ids")
        if not string_list(step_rules, allow_empty=True):
            errors.append("%s.rule_ids must be an array of non-empty strings" % label)
        elif rule_ids_available is not None:
            for rule_id in step_rules:
                if rule_id not in rule_ids_available:
                    errors.append("%s references missing rule_id: %s" % (label, rule_id))

        step_results = step.get("result_ids")
        if not string_list(step_results, allow_empty=True):
            errors.append("%s.result_ids must be an array of non-empty strings" % label)
        elif registry_ids is not None:
            for result_id in step_results:
                if result_id not in registry_ids:
                    errors.append("%s references missing result_id: %s" % (label, result_id))

        before = step.get("before")
        kept = step.get("kept")
        removed = step.get("removed")
        if all(is_nonnegative_int(v) for v in (before, kept, removed)):
            if before != kept + removed:
                errors.append(
                    "%s does not close: before=%d kept=%d removed=%d"
                    % (label, before, kept, removed)
                )

        reasons = step.get("removed_reasons")
        if reasons is not None:
            if (
                not isinstance(reasons, dict)
                or any(not nonempty_str(key) for key in reasons.keys())
                or any(not is_nonnegative_int(value) for value in reasons.values())
            ):
                errors.append(
                    "%s.removed_reasons must map labels to non-negative integers" % label
                )
            elif is_nonnegative_int(removed) and sum(reasons.values()) != removed:
                errors.append("%s.removed_reasons sum does not equal removed" % label)

        if not nonempty_str(step_id) or step_id in seen_index:
            continue

        if parent is not None:
            if parent not in seen_index:
                errors.append(
                    "%s.parent_step_id must reference an earlier step: %s" % (label, parent)
                )
            else:
                parent_step = steps_by_id[parent]
                parent_kept = parent_step.get("kept")
                if (
                    is_nonnegative_int(before)
                    and is_nonnegative_int(parent_kept)
                    and before != parent_kept
                ):
                    errors.append(
                        "%s.before=%d does not equal parent %s kept=%d"
                        % (label, before, parent, parent_kept)
                    )
        elif source_n is not None and is_nonnegative_int(before) and before != source_n:
            errors.append(
                "%s root before=%d does not equal ledger.source_n=%d"
                % (label, before, source_n)
            )

        if nonempty_str(branch):
            if branch in branch_last and parent != branch_last[branch]:
                errors.append(
                    "%s branch %s is not a single chain; use a new branch for a fork"
                    % (label, branch)
                )
            branch_last[branch] = step_id

        seen_index[step_id] = index
        steps_by_id[step_id] = step

    return {
        "ok": not errors,
        "steps": len(steps),
        "branches": len(branch_last),
        "rules": len(rule_ids_available) if rule_ids_available is not None else 0,
        "results": len(registry_ids) if registry_ids is not None else 0,
        "errors": errors,
    }


def _parse_contract_item(item):
    if isinstance(item, str):
        return item, {"type": None, "required": True}
    if isinstance(item, dict):
        name = item.get("name") or item.get("field") or item.get("key")
        if not nonempty_str(name):
            raise ValueError("contract item missing name/field/key")
        required = item.get("required", True)
        if not isinstance(required, bool):
            raise ValueError("required must be boolean")
        return name, {"type": item.get("type"), "required": required}
    raise ValueError("contract item must be string or object")


def extract_contract(case, errors):
    if not isinstance(case, dict) or "output_contract" not in case:
        errors.append("case.json missing output_contract")
        return None

    raw = case["output_contract"]
    if isinstance(raw, dict):
        if "fields" in raw and isinstance(raw["fields"], (dict, list)):
            inner = raw["fields"]
        elif "required_fields" in raw and isinstance(raw["required_fields"], (dict, list)):
            inner = raw["required_fields"]
        else:
            inner = raw
    elif isinstance(raw, list):
        inner = raw
    else:
        errors.append("output_contract must be an object or array")
        return None

    fields = {}
    if isinstance(inner, dict):
        for name, value in inner.items():
            if not nonempty_str(name):
                errors.append("output_contract has an empty field name")
                continue
            if isinstance(value, str):
                fields[name] = {"type": value, "required": True}
            elif isinstance(value, dict):
                required = value.get("required", True)
                if not isinstance(required, bool):
                    errors.append("output_contract.%s.required must be boolean" % name)
                    continue
                fields[name] = {"type": value.get("type"), "required": required}
            elif value is None:
                fields[name] = {"type": None, "required": True}
            else:
                errors.append("output_contract.%s has unsupported specification" % name)
    else:
        for item in inner:
            try:
                name, spec = _parse_contract_item(item)
            except ValueError as exc:
                errors.append("output_contract field: %s" % exc)
                continue
            if name in fields:
                errors.append("output_contract duplicates field %s" % name)
                continue
            fields[name] = spec

    if not fields:
        errors.append("output_contract has no verifiable fields")
        return None
    return fields


def parse_type_tokens(spec):
    if isinstance(spec, str):
        parts = spec.replace("|", ",").split(",")
        tokens = [part.strip().lower() for part in parts if part.strip()]
    elif isinstance(spec, list):
        tokens = []
        for part in spec:
            if not isinstance(part, str):
                raise ValueError("type list must contain strings")
            tokens.extend(
                token.strip().lower()
                for token in part.replace("|", ",").split(",")
                if token.strip()
            )
    else:
        raise ValueError("type specification must be a string or array")
    if not tokens:
        raise ValueError("empty type specification")
    return tokens


def value_matches_type(value, spec):
    tokens = parse_type_tokens(spec)
    for token in tokens:
        if token in ("any", "*"):
            return True
        if token in ("null", "none") and value is None:
            return True
        if token in ("string", "str") and isinstance(value, str):
            return True
        if token in ("boolean", "bool") and isinstance(value, bool):
            return True
        if token in ("integer", "int") and isinstance(value, int) and not isinstance(value, bool):
            return True
        if (
            token in ("number", "float")
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            return True
        if token in ("object", "dict", "mapping") and isinstance(value, dict):
            return True
        if token in ("array", "list") and isinstance(value, list):
            return True
    return False


def check_contract(case_path, result_path, checklist_path, registry_path):
    errors = []
    case = load_json(case_path, "case", errors)
    result = load_json(result_path, "result", errors)
    checklist = load_json(checklist_path, "checklist", errors)
    registry = load_json(registry_path, "registry", errors)

    contract = extract_contract(case, errors) if case is not None else None
    if not isinstance(result, dict):
        errors.append("result.json must be a JSON object")
        result = {}
    if registry is not None and not isinstance(registry, dict):
        errors.append("result registry must be a JSON object")
        registry = None

    case_id = case.get("case_id") if isinstance(case, dict) else None
    if not nonempty_str(result.get("case_id")):
        errors.append("result.json missing non-empty case_id")
    elif nonempty_str(case_id) and result["case_id"] != case_id:
        errors.append("result.json case_id does not match case.json")

    items = []
    if not isinstance(checklist, dict) or not isinstance(checklist.get("items"), list):
        errors.append("checklist must be an object with an items array")
    else:
        items = checklist["items"]

    output_root = Path(result_path).resolve().parent
    contract_covered = set()
    contract_done = set()

    for index, item in enumerate(items, start=1):
        label = "checklist item %d" % index
        if not isinstance(item, dict):
            errors.append("%s must be an object" % label)
            continue

        requirement_id = item.get("requirement_id")
        if not nonempty_str(requirement_id):
            errors.append("%s missing non-empty requirement_id" % label)
        else:
            label = "checklist item %s" % requirement_id

        required = item.get("required", True)
        if not isinstance(required, bool):
            errors.append("%s.required must be boolean" % label)
            required = True

        status = item.get("status")
        if status not in ("done", "partial", "missing", "not_applicable"):
            errors.append("%s.status is not supported" % label)

        source = item.get("source")
        contract_field = item.get("contract_field")
        if source == "output_contract":
            if not nonempty_str(contract_field):
                errors.append("%s missing contract_field" % label)
            elif contract is not None and contract_field not in contract:
                errors.append("%s references unknown contract_field: %s" % (label, contract_field))
            if nonempty_str(contract_field):
                contract_covered.add(contract_field)
                if status == "done":
                    contract_done.add(contract_field)

        if required and status != "done":
            errors.append("%s is required but status is %s" % (label, status))

        result_ids = item.get("result_ids")
        if result_ids is None:
            result_ids = []
        if not string_list(result_ids, allow_empty=True):
            errors.append("%s.result_ids must be an array of non-empty strings" % label)
        elif registry is not None:
            for result_id in result_ids:
                if result_id not in registry:
                    errors.append("%s references missing result_id: %s" % (label, result_id))

        if status != "done":
            continue

        artifact = item.get("artifact")
        if not nonempty_str(artifact):
            errors.append("%s is done but has no artifact path" % label)
        else:
            artifact_path = Path(artifact)
            if not artifact_path.is_absolute():
                artifact_path = output_root / artifact_path
            try:
                resolved = artifact_path.resolve()
                resolved.relative_to(output_root)
            except (OSError, ValueError):
                errors.append(
                    "%s artifact is outside output root: %s" % (label, artifact)
                )
            else:
                if not resolved.exists():
                    errors.append("%s artifact does not exist: %s" % (label, artifact))

    if contract is not None:
        for name, spec in contract.items():
            if name not in result:
                errors.append("result.json missing contract field: %s" % name)
                continue
            if spec["type"] is not None:
                try:
                    matched = value_matches_type(result[name], spec["type"])
                except ValueError as exc:
                    errors.append("contract field %s has unsupported type: %s" % (name, exc))
                else:
                    if not matched:
                        errors.append(
                            "contract field %s type mismatch: expected %s"
                            % (name, spec["type"])
                        )
            if name not in contract_covered:
                errors.append(
                    "contract field %s has no task_checklist item" % name
                )
            if spec["required"] and name not in contract_done:
                errors.append(
                    "contract field %s has no done task_checklist item" % name
                )

    return {
        "ok": not errors,
        "contract_fields": len(contract) if contract is not None else 0,
        "checklist_items": len(items),
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Create input manifests and check analysis provenance."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    snapshot_parser = subparsers.add_parser("snapshot")
    snapshot_parser.add_argument("input_dir")
    snapshot_parser.add_argument("output")

    ledger_parser = subparsers.add_parser("check-ledger")
    ledger_parser.add_argument("ledger")
    ledger_parser.add_argument("--rules", required=True)
    ledger_parser.add_argument("--registry", required=True)

    contract_parser = subparsers.add_parser("check-contract")
    contract_parser.add_argument("case")
    contract_parser.add_argument("result")
    contract_parser.add_argument("--checklist", required=True)
    contract_parser.add_argument("--registry", required=True)

    args = parser.parse_args()

    if args.command == "snapshot":
        try:
            manifest = build_manifest(args.input_dir)
            atomic_write_json(args.output, manifest)
            print(json.dumps({
                "ok": manifest["ok"],
                "file_count": manifest["file_count"],
                "symlink_count": len(manifest["symlinks"]),
                "error_count": len(manifest["errors"]),
            }, ensure_ascii=False))
        except OSError as exc:
            print(json.dumps({"ok": False, "errors": [str(exc)]}, ensure_ascii=False))
            return 1
        return 0 if manifest["ok"] else 1

    if args.command == "check-ledger":
        report = check_ledger(args.ledger, args.rules, args.registry)
    else:
        report = check_contract(args.case, args.result, args.checklist, args.registry)

    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
