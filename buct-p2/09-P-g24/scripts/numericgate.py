#!/usr/bin/env python3
"""Full printed-token gate: exact as_printed, legal suffix and bounded unit/label."""
import argparse
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

NUM = re.compile(
    r"(?<![\d.,])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:[.,]\d+)?(?:[eE][-+]?\d+)?(?![\d.,])"
)
USTATUS = {"unit", "dimensionless", "count", "probability"}
RATIO_SUFFIX = {"%", "％", "‰", "‱", "°", "°C", "°F", "℃", "℉", "×"}
PREFIX_CHARS = set("<>≤≥≈~±")


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def text(value):
    return str(value).strip() if value is not None else ""


def norm(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def term_pattern(term, unit=False):
    escaped = re.escape(term)
    if re.search(r"[A-Za-z0-9]", term):
        left = r"(?<![A-Za-z])" if unit else r"(?<![A-Za-z0-9])"
        escaped = left + escaped + r"(?![A-Za-z0-9]|[.,]\d)"
    return escaped


def parse_printed(tok, dc=False):
    raw = tok.replace("\u00a0", "")
    sign = ""
    if raw[:1] in "+-":
        sign, raw = raw[0], raw[1:]
    if dc:
        if raw.count(",") != 1:
            return None
        left, right = raw.split(",")
        left = left.replace(".", "")
        if "." in right:
            return None
        raw = left + "." + right
    else:
        if "," in raw and "." in raw:
            left, right = raw.split(".", 1)
            if "." in right:
                return None
            groups = left.split(",")
            if not (1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:])):
                return None
            raw = "".join(groups) + "." + right
        elif "," in raw:
            parts = raw.split(",")
            if len(parts) >= 2 and len(parts[-1]) != 3:
                if len(parts) != 2:
                    return None
                raw = parts[0] + "." + parts[1]
            elif (len(parts) >= 2 and 1 <= len(parts[0]) <= 3
                  and all(len(g) == 3 for g in parts[1:])):
                raw = "".join(parts)
            else:
                return None
        elif raw.count(".") > 1:
            return None
    try:
        return Decimal(sign + raw)
    except InvalidOperation:
        return None


def same_printed_precision(value, parsed):
    """Compare numeric equality and decimal scale; 92.40 and 92.4 differ here."""
    return value.as_tuple() == parsed.as_tuple()


def dec_value(value):
    if isinstance(value, bool) or value is None:
        return None
    raw = str(value).replace("\u00a0", "").strip()
    if "," in raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def build_pattern(item):
    printed = norm(item.get("as_printed"))
    status = item.get("unit_status")
    unit = norm(item.get("unit"))
    quantity = norm(item.get("quantity"))
    if status not in USTATUS:
        return None, "unit_status is invalid"
    if not printed:
        return None, "as_printed is empty"
    found = NUM.findall(printed)
    if len(found) != 1:
        return None, "as_printed must contain exactly one numeric token"
    match = NUM.search(printed)
    prefix = printed[:match.start()].strip()
    suffix = printed[match.end():].strip()
    if prefix and (not all(ch in PREFIX_CHARS for ch in prefix)):
        return None, "as_printed prefix must be a comparison or approximation sign"
    if status == "unit":
        if not unit:
            return None, "unit_status=unit needs unit"
        if suffix and suffix.replace(" ", "") != unit.replace(" ", ""):
            return None, "as_printed suffix does not match unit"
        term = unit
    else:
        if unit:
            return None, "unit must be empty for " + status
        if not quantity:
            return None, status + " needs quantity"
        if suffix and suffix not in RATIO_SUFFIX:
            return None, "unsupported suffix in as_printed: " + suffix
        term = quantity
    body = re.escape(printed)
    if status == "unit" and not suffix:
        body += r"(?:\s*" + re.escape(unit) + r")"
    body = r"(?<![\d.,])" + body + r"(?![A-Za-z%％‰‱]|\d|[.,]\d)"
    return {
        "pattern": body, "term": term, "printed": printed,
        "suffix": suffix, "term_unit": status == "unit",
    }, None


def bound(blocks, pattern, term, unit=False):
    term_pat = term_pattern(term, unit)
    for block in blocks:
        value = norm(block)
        if re.search(pattern, value) and re.search(term_pat, value):
            return True
    return False


def validate_numeric(item, blocks=None):
    """Validate one number/table item; blocks may be page texts plus notes."""
    if not isinstance(item, dict):
        return ["numeric evidence must be an object"]
    errors = []
    value_raw = item.get("value")
    if value_raw in (None, ""):
        errors.append("value is missing")
    printed = norm(item.get("as_printed"))
    if not printed:
        errors.append("as_printed is missing")
    status = item.get("unit_status")
    if status not in USTATUS:
        errors.append("unit_status is invalid")
    elif status == "unit":
        if not norm(item.get("unit")):
            errors.append("unit_status=unit needs non-empty unit")
    else:
        if text(item.get("unit")):
            errors.append("unit must be empty when unit_status=%s" % status)
        if not norm(item.get("quantity")):
            errors.append("unit_status=%s needs non-empty quantity" % status)
    if value_raw in (None, "") or not printed:
        return errors
    spec, problem = build_pattern(item)
    if problem:
        errors.append(problem)
        return errors
    match = NUM.search(printed)
    token = match.group(0)
    value = dec_value(value_raw)
    if value is None:
        errors.append("value must be numeric without thousands separators")
    else:
        parsed = parse_printed(token, bool(item.get("decimal_comma")))
        if parsed is None or parsed != value:
            errors.append(
                "value %s does not equal printed token %s" % (value, token)
            )
        elif not same_printed_precision(value, parsed):
            errors.append(
                "value %s and printed token %s differ in printed decimal precision"
                % (value, token)
            )
    if blocks is not None and not bound(
        blocks, spec["pattern"], spec["term"], spec["term_unit"]
    ):
        errors.append(
            "full printed token %r with label %r not found together in one page block"
            % (spec["printed"], spec["term"])
        )
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--map", required=True)
    parser.add_argument("--pptx", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    errors = []
    deck = Path(args.pptx).resolve()
    data = load(args.map)
    if not isinstance(data, dict):
        errors.append("page_map must be an object")
        data = {}
    case_id = text(data.get("case_id"))
    if not case_id:
        errors.append("page_map.case_id is missing")
    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        errors.append("page_map.pages must be a non-empty list")
        pages = []
    checked = 0
    for page_no, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            errors.append("page %d must be an object" % page_no)
            continue
        texts = page.get("texts")
        notes = page.get("notes")
        if not isinstance(texts, list) or not all(isinstance(v, str) for v in texts):
            errors.append("page %d texts must be a string list" % page_no)
            continue
        if not isinstance(notes, str):
            errors.append("page %d notes must be a string" % page_no)
            continue
        blocks = texts + [notes]
        evidence = page.get("evidence")
        if not isinstance(evidence, list):
            errors.append("page %d evidence must be a list" % page_no)
            continue
        for pos, item in enumerate(evidence, 1):
            if not isinstance(item, dict) or item.get("type") not in ("number", "table"):
                continue
            here = "page %d evidence %d" % (page_no, pos)
            checked += 1
            for problem in validate_numeric(item, blocks):
                errors.append(here + ": " + problem)

    report = {
        "kind": "numeric",
        "ok": not errors,
        "case_id": case_id,
        "deck": str(deck),
        "deck_sha256": sha256(deck),
        "numeric_items": checked,
        "errors": errors,
        "note": (
            "Checks full as_printed text, allowed suffix, alphanumeric term boundaries "
            "and adjacent unit or quantity label; not scientific semantics or conversion."
        ),
    }
    dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
