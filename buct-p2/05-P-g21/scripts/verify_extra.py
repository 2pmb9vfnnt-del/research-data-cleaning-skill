#!/usr/bin/env python3
"""Extra deterministic audit: generated provenance and numeric multiplicity."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET

SHA256_HEX = re.compile(r"[0-9a-f]{64}")
NUMBER_LIKE = re.compile(r"[0-9.,%+\-]+")


def load_json(path):
    with Path(path).open(encoding="utf-8") as fh:
        return json.load(fh)


def save_json(path, obj):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def norm_text(value):
    return re.sub(r"\s+", " ", str(value)).strip()


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def resolve(value, base):
    path = Path(str(value))
    return path if path.is_absolute() else Path(base) / path


def count_numbers(haystack, needle):
    if NUMBER_LIKE.fullmatch(needle):
        pattern = rf"(?<![0-9.]){re.escape(needle)}(?![0-9.])"
        return len(re.findall(pattern, haystack))
    count = haystack.count(needle)
    if count == 0:
        count = re.sub(r"\s+", "", haystack).count(re.sub(r"\s+", "", needle))
    return count


def add_error(report, code, detail):
    errors = report.get("errors")
    if not isinstance(errors, list):
        errors = []
        report["errors"] = errors
    item = {"code": code, "detail": detail}
    if item not in errors:
        errors.append(item)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Extend the series audit with generated provenance and numeric multiplicity.")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--map", required=True)
    parser.add_argument("--audit", required=True, help="raw series audit report")
    parser.add_argument("--report", required=True, help="combined audit report")
    args = parser.parse_args(argv)

    try:
        plan = load_json(args.plan)
        amap = load_json(args.map)
        report = load_json(args.audit)
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [{"code": "read", "detail": str(exc)}]}, ensure_ascii=False, indent=2))
        return 1
    if not isinstance(plan, dict) or not isinstance(amap, dict) or not isinstance(report, dict):
        print(json.dumps({"ok": False, "errors": [{"code": "read", "detail": "plan, map and audit must be JSON objects"}]}, ensure_ascii=False, indent=2))
        return 1

    for key in ("errors", "unresolved"):
        if not isinstance(report.get(key), list):
            report[key] = []

    plan_base = Path(args.plan).resolve().parent
    map_base = Path(args.map).resolve().parent
    inventory = plan.get("input_inventory") if isinstance(plan.get("input_inventory"), dict) else {}
    generated = {}
    records = inventory.get("generated_assets")
    if isinstance(records, list):
        for rec in records:
            if isinstance(rec, dict) and isinstance(rec.get("asset_id"), str):
                generated[rec["asset_id"]] = rec

    for aid, rec in generated.items():
        if rec.get("used") is not True:
            continue
        generation = rec.get("generation")
        if not isinstance(generation, dict):
            add_error(report, "generated_record", f"generated asset {aid}: missing generation record")
            continue
        for field in ("tool", "prompt"):
            value = generation.get(field)
            if not isinstance(value, str) or not value.strip():
                add_error(report, "generated_record", f"generated asset {aid}: generation.{field} must be non-empty")
        digest = generation.get("sha256")
        if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
            add_error(report, "generated_record", f"generated asset {aid}: generation.sha256 must be a lowercase sha256 hex string")

    instances = amap.get("instances") if isinstance(amap.get("instances"), list) else []
    checked_generated = set()
    for inst in instances:
        if not isinstance(inst, dict) or inst.get("source") != "generated":
            continue
        aid = inst.get("asset_id")
        label = f"{inst.get('figure_id')}.{inst.get('instance_id')}"
        rec = generated.get(aid) if isinstance(aid, str) else None
        if rec is None:
            add_error(report, "generated_record", f"{label}: generated asset {aid!r} missing from generated_assets")
            continue
        generation = rec.get("generation")
        if not isinstance(generation, dict):
            if rec.get("used") is not True:
                add_error(report, "generated_record", f"{label}: missing generation record")
            continue
        digest = generation.get("sha256")
        if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
            continue
        asset_path = inst.get("asset_path")
        if not isinstance(asset_path, str) or not asset_path.strip():
            continue
        path = resolve(asset_path, map_base)
        if not path.is_file() or path.stat().st_size == 0:
            continue
        actual = sha256_file(path)
        key = (aid, actual)
        if key in checked_generated:
            continue
        checked_generated.add(key)
        if digest != actual:
            add_error(report, "generated_digest", f"{label}: generation.sha256 != actual asset digest {actual}")

    figures = plan.get("figures") if isinstance(plan.get("figures"), list) else []
    number_items = 0
    for figure in figures:
        if not isinstance(figure, dict):
            continue
        fid = str(figure.get("id", ""))
        preserve = figure.get("preserve") if isinstance(figure.get("preserve"), dict) else {}
        numbers = preserve.get("numbers")
        svg_value = figure.get("svg")
        if not isinstance(svg_value, str) or not svg_value.strip():
            continue
        svg_path = resolve(svg_value, plan_base)
        if not svg_path.is_file():
            continue
        try:
            root = ET.parse(svg_path).getroot()
        except Exception:
            continue
        texts = [norm_text("".join(el.itertext())) for el in root.iter() if local_name(el.tag) == "text"]
        haystack = " ".join(texts)
        if numbers is None:
            continue
        if not isinstance(numbers, list):
            add_error(report, "preserve_number_count", f"{fid}: preserve.numbers must be a list")
            continue
        expected = Counter()
        for value in numbers:
            if not isinstance(value, str) or not value.strip():
                add_error(report, "preserve_number_count", f"{fid}: preserve.numbers items must be non-empty strings")
                continue
            expected[norm_text(value)] += 1
            number_items += 1
        for value, count in expected.items():
            actual = count_numbers(haystack, value)
            if actual != count:
                add_error(report, "preserve_number_count", f"{fid}: number {value!r} appears {actual} time(s), expected {count}")

    report["extra_checked"] = {"generated_assets": len(generated), "number_items": number_items}
    report["ok"] = bool(report.get("ok") is True and not report["errors"] and not report["unresolved"])
    summary = report.get("summary")
    if isinstance(summary, dict):
        summary["errors"] = len(report["errors"])
        summary["unresolved"] = len(report["unresolved"])
    save_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
