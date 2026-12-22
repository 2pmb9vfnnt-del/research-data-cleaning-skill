#!/usr/bin/env python3
"""casekit 1.2.0: conservative, auditable cleaning of aggregate tables."""
from __future__ import annotations

import argparse
import codecs
import csv
import hashlib
import io
import json
import platform
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pathlib import Path

VERSION = "1.2.0"
REVIEW_CODES = {
    "unmapped_metric", "unit_unknown", "unit_missing", "invalid_number",
    "invalid_date", "field_count", "out_of_range", "missing_key", "key_conflict",
}
META_KEYS = {
    "description", "desc", "type", "format", "example", "examples", "note",
    "notes", "schema_version", "optional", "path", "filename", "file", "dtype",
    "allowed", "enum", "const",
}


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_jsonl(path: Path, items) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")


def resolve_under(root: str | Path, rel: str) -> Path:
    rootp = Path(root).resolve()
    p = (rootp / rel).resolve()
    if p != rootp and rootp not in p.parents:
        raise ValueError(f"path escapes root: {rel}")
    return p


def artifact_path(out: Path, ref: str) -> Path:
    p = Path(ref)
    if p.is_absolute():
        rp = p.resolve()
        if rp != out and out not in rp.parents:
            raise ValueError(f"path escapes output: {ref}")
        return rp
    return resolve_under(out, ref)


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def decode_table(raw: bytes, enc: str, moji):
    if enc == "auto":
        for bom, name in (
            (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
            (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
            (codecs.BOM_UTF8, "utf-8-sig"),
        ):
            if raw.startswith(bom):
                enc = name
                break
        else:
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(
                    "encoding=auto only accepts a BOM or strictly valid UTF-8; "
                    "run probe and set encoding explicitly"
                ) from exc
            enc = "utf-8"
    try:
        original = raw.decode(enc)
    except UnicodeDecodeError as exc:
        raise ValueError(f"cannot decode as {enc}: {exc}") from exc
    text = original
    if moji:
        e1 = moji.get("encode")
        e2 = moji.get("decode")
        if not e1 or not e2:
            raise ValueError("mojibake_repair requires encode and decode")
        try:
            text = original.encode(e1).decode(e2)
            if moji.get("require_roundtrip", True) and text.encode(e2).decode(e1) != original:
                raise ValueError("mojibake_repair is not round-trip; refused")
        except Exception as exc:
            if isinstance(exc, ValueError) and str(exc).startswith("mojibake_repair"):
                raise
            raise ValueError(f"mojibake_repair failed: {exc}") from exc
    return text, enc, original


def parse_csv(text: str, delim: str, quote: str):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar=quote, strict=True)
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise ValueError("empty_file") from exc
    return headers, list(reader)


def to_decimal(s: str, decimal: str = ".", thousands=None) -> Decimal:
    """Parse only explicitly specified decimal/thousands conventions."""
    t = s.strip()
    if not t or "_" in t:
        raise ValueError("empty or malformed number")
    if decimal not in (".", ","):
        raise ValueError("decimal must be . or ,")
    if thousands is not None:
        if not isinstance(thousands, str) or len(thousands) != 1 or thousands == decimal:
            raise ValueError("invalid thousands separator")
    sign = ""
    if t[0] in "+-":
        sign, t = t[0], t[1:]
    if not t:
        raise ValueError("empty number body")
    parts = re.split(r"[eE]", t)
    if len(parts) > 2:
        raise ValueError("multiple exponents")
    mant, exp = (parts[0], parts[1]) if len(parts) == 2 else (parts[0], "")
    if exp and not re.fullmatch(r"[+-]?\d+", exp):
        raise ValueError("bad exponent")
    if mant.count(decimal) > 1:
        raise ValueError("multiple decimal marks")
    if decimal in mant:
        intp, frac = mant.split(decimal, 1)
    else:
        intp, frac = mant, ""
    if intp and not intp.isdigit() and not thousands:
        raise ValueError("bad integer digits")
    if frac and not frac.isdigit():
        raise ValueError("bad fractional digits")
    if not intp and not frac:
        raise ValueError("no digits")
    if thousands and thousands in frac:
        raise ValueError("thousands separator inside fraction")
    if thousands and thousands in intp:
        groups = intp.split(thousands)
        if len(groups) < 2 or not groups[0].isdigit() or not (1 <= len(groups[0]) <= 3):
            raise ValueError("bad leading thousands group")
        if groups[0].startswith("0"):
            raise ValueError("bad leading thousands group")
        if any(len(g) != 3 or not g.isdigit() for g in groups[1:]):
            raise ValueError("bad thousands grouping")
        intp = "".join(groups)
    elif intp and not intp.isdigit():
        raise ValueError("bad integer digits")
    if not intp:
        intp = "0"
    mant2 = intp + ("." + frac if frac else "")
    d = Decimal(sign + mant2 + ("e" + exp if exp else ""))
    if not d.is_finite():
        raise ValueError("non-finite number")
    return d


def fmt_decimal(d: Decimal, quantize=None) -> str:
    if quantize is not None:
        q = Decimal(str(quantize))
        with localcontext() as ctx:
            ctx.prec = max(60, len(d.as_tuple().digits) + abs(d.adjusted()) + 24)
            d = d.quantize(q, rounding=ROUND_HALF_UP)
    s = format(d, "f")
    if d == 0 and s.startswith("-"):
        s = s[1:]
    return s


def process_table(idx: int, tcfg: dict, input_root: Path, out_root: Path):
    rel = tcfg["input"]
    src = resolve_under(input_root, rel)
    outrel = tcfg.get("output") or f"clean/{Path(rel).stem}.csv"
    outpath = resolve_under(out_root, outrel)
    tid = Path(outrel).stem
    raw = src.read_bytes()
    evdir = out_root / "evidence" / "source"
    evdir.mkdir(parents=True, exist_ok=True)
    snapshot = evdir / f"{idx:02d}_{src.name}"
    snapshot.write_bytes(raw)

    text, enc, original_text = decode_table(raw, tcfg.get("encoding", "auto"), tcfg.get("mojibake_repair"))
    delim = tcfg.get("delimiter", ",")
    quote = tcfg.get("quotechar", '"')
    if not isinstance(delim, str) or len(delim) != 1:
        raise ValueError("delimiter must be one character")
    if not isinstance(quote, str) or len(quote) != 1:
        raise ValueError("quotechar must be one character")
    raw_headers, data_rows = parse_csv(text, delim, quote)
    if original_text != text:
        orig_headers, orig_rows = parse_csv(original_text, delim, quote)
        if len(orig_headers) != len(raw_headers):
            raise ValueError("mojibake_repair changes header field count")
        if len(orig_rows) != len(data_rows):
            raise ValueError("mojibake_repair changes row count")
    else:
        orig_headers, orig_rows = raw_headers, data_rows

    headers = [unicodedata.normalize("NFC", h).replace("\ufeff", "").strip() for h in raw_headers]
    if not headers or any(not h for h in headers):
        raise ValueError("empty or blank header")
    if len(set(headers)) != len(headers):
        raise ValueError("duplicate header after normalization")
    header_changes = [
        {"index": j, "raw": orig_headers[j], "clean": headers[j]}
        for j in range(len(headers)) if orig_headers[j] != headers[j]
    ]

    cols = tcfg.get("columns") or {}
    unknown = set(cols) - set(headers)
    if unknown:
        raise ValueError("columns config for unknown headers: " + ", ".join(sorted(unknown)))
    dropped = tcfg.get("drop_columns") or []
    if isinstance(dropped, str):
        dropped = [dropped]
    drop = set(dropped)
    if not drop <= set(headers):
        raise ValueError("drop_columns includes unknown headers")
    drop_reason = tcfg.get("drop_reason", "")
    outmap = {h: (cols.get(h, {}).get("rename", h)) for h in headers}
    if any(not v for v in outmap.values()):
        raise ValueError("empty output header after rename")
    out_headers = [outmap[h] for h in headers if h not in drop]
    if len(set(out_headers)) != len(out_headers):
        raise ValueError("duplicate output header after rename/drop")

    defaults = tcfg.get("defaults") or {}
    key_cfg = tcfg.get("key") or []
    if isinstance(key_cfg, str):
        key_cfg = [key_cfg]
    dedupe = tcfg.get("dedupe", "exact")
    if dedupe not in ("exact", "none"):
        raise ValueError("dedupe must be exact or none")
    sort_by = tcfg.get("sort_by") or []
    if isinstance(sort_by, str):
        sort_by = [sort_by]
    for k in list(key_cfg) + list(sort_by):
        if k not in headers:
            raise ValueError("unknown key/sort column: " + str(k))

    mrules = tcfg.get("metric_rules") or {}
    crules = tcfg.get("column_rules") or {}
    mc = tcfg.get("metric_column")
    qcols = set()
    if mrules:
        if mc not in headers:
            raise ValueError("metric_column is missing or unknown")
        for name, rule in mrules.items():
            vc = rule.get("value_column")
            uc = rule.get("unit_column")
            if vc not in headers:
                raise ValueError(f"metric {name!r} has invalid value_column")
            if uc and uc not in headers:
                raise ValueError(f"metric {name!r} has invalid unit_column")
            if rule.get("factors") and not uc:
                raise ValueError(f"metric {name!r} factors requires unit_column")
            if cols.get(vc, {}).get("numeric"):
                raise ValueError("put decimal/thousands/quantize in rule, not columns.numeric: " + str(vc))
            qcols.add(vc)
    if crules:
        for vc, rule in crules.items():
            if vc not in headers:
                raise ValueError("column_rules for unknown header: " + str(vc))
            uc = rule.get("unit_column")
            if uc and uc not in headers:
                raise ValueError("column_rules has invalid unit_column: " + str(uc))
            if rule.get("factors") and not uc:
                raise ValueError("column_rules factors requires unit_column: " + str(vc))
            if cols.get(vc, {}).get("numeric"):
                raise ValueError("put decimal/thousands/quantize in rule, not columns.numeric: " + str(vc))
            if vc in qcols:
                raise ValueError("column_rules overlaps metric_rules: " + str(vc))
            qcols.add(vc)

    local_changes, local_flags, local_quarantine = [], [], []
    records = []
    data_count = 0
    field_errors = 0
    review = set()

    for row, orig in zip(data_rows, orig_rows):
        data_count += 1
        row_id = f"{tid}:{data_count + 1}"
        if len(row) != len(headers) or len(orig) != len(headers):
            field_errors += 1
            local_quarantine.append({
                "table": tid, "row_id": row_id, "reason": "field_count",
                "raw": {"_raw_values": orig if len(orig) != len(headers) else row},
            })
            local_flags.append({
                "table": tid, "row_id": row_id, "field": "*", "code": "field_count",
                "detail": f"{len(row)} fields != {len(headers)} headers",
            })
            continue

        raw_row = dict(zip(headers, orig))
        repaired = dict(zip(headers, row))
        work = dict(repaired)
        rec_flags = []
        reasons = defaultdict(list)
        reject = None

        def addf(field, code, detail=""):
            rec_flags.append({"field": field, "code": code, "detail": detail})

        def apply_rule(rule, vcol, ucol):
            nonlocal reject
            val = work.get(vcol, "")
            mcode = rule.get("missing_codes") or {}
            if val in mcode:
                code = mcode[val]
                addf(vcol, code, "raw=" + repr(raw_row.get(vcol, "")))
                work[vcol] = ""
                reasons[vcol].append("code:" + code)
                return
            if val == "":
                return
            try:
                d = to_decimal(val, rule.get("decimal", "."), rule.get("thousands"))
            except (InvalidOperation, ValueError) as exc:
                addf(vcol, "invalid_number", str(exc))
                work[vcol] = ""
                reasons[vcol].append("invalid_number")
                return
            fac = Decimal(1)
            target = None
            converted = False
            if rule.get("factors"):
                if not ucol:
                    raise ValueError("factors requires unit_column: " + vcol)
                unit = work.get(ucol, "")
                factors = rule["factors"]
                if unit not in factors:
                    addf(ucol, "unit_missing" if unit == "" else "unit_unknown", "raw=" + repr(unit))
                    return
                fac = Decimal(str(factors[unit]))
                target = rule.get("canonical_unit", unit)
                converted = True
            elif rule.get("factor") is not None:
                fac = Decimal(str(rule["factor"]))
                target = rule.get("canonical_unit")
                converted = True
            with localcontext() as ctx:
                ctx.prec = max(60, len(d.as_tuple().digits) + 24)
                conv = d * fac
            nv = fmt_decimal(conv, rule.get("quantize"))
            if nv != val:
                work[vcol] = nv
                reasons[vcol].append(f"qc_value(factor={fac})")
            if converted and target and ucol:
                old = work.get(ucol, "")
                if old != target:
                    work[ucol] = target
                    reasons[ucol].append(f"unit:{old}->{target}(factor={fac})")
            bad = False
            detail = []
            if rule.get("min") is not None:
                lo = Decimal(str(rule["min"]))
                ok = conv >= lo if rule.get("inclusive_min", True) else conv > lo
                if not ok:
                    bad = True
                    detail.append(f"min={rule['min']}")
            if rule.get("max") is not None:
                hi = Decimal(str(rule["max"]))
                ok = conv <= hi if rule.get("inclusive_max", True) else conv < hi
                if not ok:
                    bad = True
                    detail.append(f"max={rule['max']}")
            if bad:
                addf(vcol, "out_of_range", f"value={nv} unit={target or ''} " + ",".join(detail))
                act = rule.get("on_qc_fail", "flag")
                if act == "nullify":
                    work[vcol] = ""
                    reasons[vcol].append("out_of_range_nullified")
                elif act == "quarantine":
                    reject = "out_of_range"
                elif act != "flag":
                    raise ValueError("unknown on_qc_fail: " + str(act))

        for h in headers:
            cfg = cols.get(h, {})
            rawv = raw_row[h]
            v = repaired[h]
            if rawv != v:
                reasons[h].append("mojibake_repair")
            nrm = cfg.get("normalize", defaults.get("normalize"))
            if nrm:
                nv = unicodedata.normalize(nrm, v)
                if nv != v:
                    reasons[h].append("unicode:" + nrm)
                    v = nv
            if cfg.get("trim", defaults.get("trim", True)):
                nv = v.strip()
                if nv != v:
                    reasons[h].append("trim")
                    v = nv
            alias = cfg.get("alias") or {}
            if v in alias and v != alias[v]:
                v = alias[v]
                reasons[h].append("alias")
            if cfg.get("casefold"):
                nv = v.casefold()
                if nv != v:
                    reasons[h].append("casefold")
                    v = nv
            codes = cfg.get("codes") or {}
            if v in codes:
                code = codes[v]
                addf(h, code, "raw=" + repr(rawv))
                v = ""
                reasons[h].append("code:" + code)
            dcfg = cfg.get("date")
            if dcfg and v != "":
                try:
                    dt = datetime.strptime(v, dcfg["format"])
                except (ValueError, KeyError) as exc:
                    addf(h, "invalid_date", str(exc))
                    v = ""
                    reasons[h].append("invalid_date")
                else:
                    nv = dt.strftime(dcfg.get("output", "%Y-%m-%d"))
                    if nv != v:
                        reasons[h].append("date_format")
                        v = nv
            num = cfg.get("numeric")
            if num and v != "":
                try:
                    d = to_decimal(v, num.get("decimal", "."), num.get("thousands"))
                except (InvalidOperation, ValueError) as exc:
                    addf(h, "invalid_number", str(exc))
                    v = ""
                    reasons[h].append("invalid_number")
                else:
                    nv = fmt_decimal(d, num.get("quantize"))
                    if nv != v:
                        reasons[h].append("numeric_format")
                        v = nv
            work[h] = v

        if mrules:
            metric_value = work.get(mc, "")
            rule = mrules.get(metric_value)
            if rule is None:
                addf(mc, "unmapped_metric", "metric=" + repr(metric_value))
            else:
                apply_rule(rule, rule["value_column"], rule.get("unit_column"))
        for vc, rule in crules.items():
            apply_rule(rule, vc, rule.get("unit_column"))

        records.append({
            "row_id": row_id, "raw": raw_row, "repaired": repaired, "work": work,
            "flags": rec_flags, "reasons": reasons, "reject_reason": reject,
        })

    if field_errors:
        review.add("field_count")
    if not data_rows:
        review.add("empty_input")
    if key_cfg:
        for rec in records:
            miss = [k for k in key_cfg if rec["work"].get(k, "") == ""]
            if miss:
                rec["flags"].append({
                    "field": ",".join(key_cfg), "code": "missing_key",
                    "detail": "empty:" + ",".join(miss),
                })
                review.add("missing_key")
    elif dedupe != "none":
        review.add("no_key")

    exact_dups = 0
    conflict_groups = 0
    if key_cfg and dedupe != "none":
        groups = defaultdict(list)
        for rec in records:
            if rec["reject_reason"] or any(rec["work"].get(k, "") == "" for k in key_cfg):
                continue
            groups[tuple(rec["work"].get(k, "") for k in key_cfg)].append(rec)
        for grp in groups.values():
            subs = defaultdict(list)
            for rec in grp:
                sig = json.dumps({h: rec["work"][h] for h in headers}, ensure_ascii=False, sort_keys=True)
                subs[sig].append(rec)
            for sub in subs.values():
                for extra in sub[1:]:
                    extra["reject_reason"] = "exact_duplicate"
                    exact_dups += 1
                    extra["flags"].append({
                        "field": ",".join(key_cfg), "code": "exact_duplicate",
                        "detail": "duplicate of " + sub[0]["row_id"],
                    })
            if len(subs) > 1:
                conflict_groups += 1
                review.add("key_conflict")
                for sub in subs.values():
                    sub[0]["flags"].append({
                        "field": ",".join(key_cfg), "code": "key_conflict",
                        "detail": "same key, differing normalized values",
                    })

    for rec in records:
        if rec["reject_reason"]:
            local_quarantine.append({
                "table": tid, "row_id": rec["row_id"], "reason": rec["reject_reason"], "raw": rec["raw"],
            })

    kept = [rec for rec in records if rec["reject_reason"] is None]
    if sort_by:
        kept.sort(key=lambda r: tuple(r["work"].get(k, "") for k in sort_by))

    for rec in records:
        for f in rec["flags"]:
            local_flags.append({
                "table": tid, "row_id": rec["row_id"], "field": f["field"],
                "code": f["code"], "detail": f["detail"],
            })
        for h in headers:
            if rec["work"][h] != rec["raw"][h]:
                reason = ";".join(rec["reasons"].get(h, [])) or "changed"
                if h in drop:
                    reason += ";drop_column"
                entry = {
                    "table": tid, "row_id": rec["row_id"], "field": h,
                    "output_field": outmap[h] if h not in drop else None,
                    "raw": rec["raw"][h], "clean": rec["work"][h], "reason": reason,
                }
                if rec["repaired"][h] != rec["raw"][h]:
                    entry["repaired"] = rec["repaired"][h]
                local_changes.append(entry)

    outpath.parent.mkdir(parents=True, exist_ok=True)
    with outpath.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(out_headers)
        for rec in kept:
            writer.writerow([rec["work"][h] for h in headers if h not in drop])

    total = len(kept)
    fields = []
    for h in headers:
        if h in drop:
            continue
        fcnt, bcnt = Counter(), Counter()
        changed = 0
        for rec in kept:
            if rec["work"][h] != rec["raw"][h]:
                changed += 1
            for f in rec["flags"]:
                if f["field"] == h:
                    fcnt[f["code"]] += 1
                    if rec["work"][h] == "":
                        bcnt[f["code"]] += 1
        miss = sum(1 for rec in kept if rec["work"][h] == "")
        fields.append({
            "source": h, "output": outmap[h], "rows": total, "missing": miss,
            "missing_rate": round(miss / total, 6) if total else 0.0,
            "missing_flag_codes": dict(sorted(bcnt.items())),
            "flag_codes": dict(sorted(fcnt.items())), "changed": changed,
        })

    if not kept:
        review.add("empty_output")
    review |= ({f["code"] for f in local_flags} & REVIEW_CODES)
    result = {
        "id": tid, "input": rel, "source_snapshot": str(snapshot.relative_to(out_root)),
        "input_sha256": sha_bytes(raw), "decoded_encoding": enc, "delimiter": delim,
        "header_changes": header_changes, "dropped_columns": [
            {"source": h, "reason": drop_reason} for h in dropped
        ],
        "output": outrel, "output_sha256": sha_file(outpath),
        "rows_in": data_count, "rows_out": total, "quarantined": len(local_quarantine),
        "exact_duplicates": exact_dups, "key_conflict_groups": conflict_groups,
        "status": "empty" if not kept else "ok", "review": sorted(review), "fields": fields,
        "flags_by_field": dict(sorted(Counter(f["field"] for f in local_flags).items())),
    }
    return result, local_changes, local_flags, local_quarantine


def _disp(x):
    if isinstance(x, (list, tuple)):
        return ", ".join(str(i) for i in x) or "—"
    return str(x) if x not in (None, "") else "—"


def render_report(s: dict) -> str:
    L = [f"# 数据质量报告 — {s['case_id']}", ""]
    L += [
        f"- 状态：{s['status']}；需人工复核：{'是' if s['needs_review'] else '否'}",
        f"- 工具：{s['tool']['name']} {s['tool']['version']}",
        "- 原则：输入只读；不填补缺失；不推断总体统计；改动见 changes.jsonl。", "",
        "## 表级汇总", "",
        "| 表 | 输入行 | 输出行 | 隔离 | 精确重复删除 | 同键冲突组 | 状态 | 复核项 |",
        "|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for t in s["tables"]:
        L.append(
            f"| {t['id']} | {t.get('rows_in', 0)} | {t.get('rows_out', 0)} | "
            f"{t.get('quarantined', 0)} | {t.get('exact_duplicates', 0)} | "
            f"{t.get('key_conflict_groups', 0)} | {t['status']} | "
            f"{', '.join(t.get('review', [])) or '—'} |"
        )
    if s.get("rule_sources"):
        L += ["", "## 规则来源", ""]
        for x in s["rule_sources"]:
            L.append("- " + (x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, sort_keys=True)))
    if s.get("trace"):
        L += ["", "## 工单—规则—产物追踪", "", "| 要求 | 来源 | 规则 | 产物 | 合同字段 |", "|---|---|---|---|---|"]
        for tr in s["trace"]:
            if isinstance(tr, dict):
                L.append(
                    f"| {_disp(tr.get('requirement'))} | {_disp(tr.get('source'))} | "
                    f"{_disp(tr.get('rules'))} | {_disp(tr.get('outputs'))} | {_disp(tr.get('contract'))} |"
                )
    if s.get("downstream"):
        L += ["", "## 下游证据基础", ""]
        for sec in ("statistics", "charts", "database"):
            obj = (s["downstream"] or {}).get(sec)
            if obj is not None:
                L.append(f"- {sec}: " + json.dumps(obj, ensure_ascii=False, sort_keys=True))
    L += ["", "## 字段级检查", ""]
    for t in s["tables"]:
        L.append(f"### {t['id']}")
        if t["status"] == "error":
            L += [f"错误：{t.get('error', '')}", ""]
            continue
        L += ["", "| 字段 | 输出名 | 行数 | 缺失 | 缺失率 | 空白处标记 | 全部标记 | 改动 |", "|---|---|---:|---:|---:|---|---|---:|"]
        def fdict(d):
            return ", ".join(f"{k}={v}" for k, v in d.items()) or "—"
        for f in t.get("fields", []):
            L.append(
                f"| {f['source']} | {f['output']} | {f['rows']} | {f['missing']} | "
                f"{f['missing_rate']:.4f} | {fdict(f['missing_flag_codes'])} | "
                f"{fdict(f['flag_codes'])} | {f['changed']} |"
            )
        if t.get("dropped_columns"):
            L += ["", "删除列：" + ", ".join(x["source"] for x in t["dropped_columns"])]
        L.append("")
    L += ["## 异常汇总", "", "| 标记 | 次数 |", "|---|---:|"]
    for k, v in s["flags_by_code"].items():
        L.append(f"| {k} | {v} |")
    if not s["flags_by_code"]:
        L.append("| — | 0 |")
    L += ["", "## 未决与假设", ""]
    if s["uncertainties"]:
        L += ["- 未决：" + x for x in s["uncertainties"]]
    if s["assumptions"]:
        L += ["- 假设：" + x for x in s["assumptions"]]
    if not s["uncertainties"] and not s["assumptions"]:
        L.append("- 无额外未决事项；具体数据异常见 flags.jsonl。")
    L += ["", "## 复现", "",
          "python /skills/weekly-skill/scripts/casekit.py clean --plan /app/work/cleaning_plan.json --input-root /input --output /app/output",
          "python /skills/weekly-skill/scripts/casekit.py verify --output /app/output --case /input/case.json --result /app/output/result.json --input-root /input",
          "", "## 限制", ""]
    L += ["- " + x for x in s["limitations"]] + [""]
    return "\n".join(L)


def cmd_clean(args):
    plan_path = Path(args.plan)
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes.decode("utf-8-sig"))
    inroot = Path(args.input_root).resolve()
    out = Path(args.output).resolve()
    (out / "evidence").mkdir(parents=True, exist_ok=True)
    (out / "evidence" / "cleaning_plan.json").write_bytes(plan_bytes)
    tables = plan.get("tables") or []
    if not tables:
        raise SystemExit("plan has no tables")
    trace = plan.get("trace") or []
    if not isinstance(trace, list):
        raise SystemExit("trace must be a list")
    for i, tr in enumerate(trace):
        if not isinstance(tr, dict) or not tr.get("requirement"):
            raise SystemExit(f"trace[{i}] missing requirement")
    outs, stems = [], set()
    for t in tables:
        if not t.get("input"):
            raise SystemExit("table entry lacks input")
        o = t.get("output") or f"clean/{Path(t['input']).stem}.csv"
        stem = Path(o).stem
        if stem in stems:
            raise SystemExit("duplicate output stem: " + stem)
        stems.add(stem)
        outs.append(o)

    table_results, changes, flags, quarantine = [], [], [], []
    for i, t in enumerate(tables, 1):
        tid = Path(outs[i - 1]).stem
        try:
            res, lc, lf, lq = process_table(i, t, inroot, out)
            table_results.append(res)
            changes.extend(lc)
            flags.extend(lf)
            quarantine.extend(lq)
        except Exception as exc:
            table_results.append({
                "id": tid, "input": t.get("input"), "output": outs[i - 1],
                "status": "error", "error": f"{type(exc).__name__}: {exc}",
                "rows_in": 0, "rows_out": 0, "quarantined": 0,
                "exact_duplicates": 0, "key_conflict_groups": 0,
                "fields": [], "review": ["error"],
            })

    write_jsonl(out / "changes.jsonl", changes)
    write_jsonl(out / "flags.jsonl", flags)
    with (out / "quarantine.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["table", "row_id", "reason", "raw_row_json"])
        for q in quarantine:
            w.writerow([q["table"], q["row_id"], q["reason"], json.dumps(q["raw"], ensure_ascii=False, sort_keys=True)])

    if all(t["status"] == "error" for t in table_results):
        status = "failed"
    elif any(t["status"] in ("error", "empty") for t in table_results):
        status = "partial"
    else:
        status = "ok"
    flag_counts = Counter(f["code"] for f in flags)
    uncertainties = [str(x) for x in (plan.get("uncertainties") or [])]
    assumptions = [str(x) for x in (plan.get("assumptions") or [])]
    counts = {
        "tables": len(table_results),
        "rows_in": sum(t.get("rows_in", 0) for t in table_results),
        "rows_out": sum(t.get("rows_out", 0) for t in table_results),
        "quarantined": len(quarantine), "changes": len(changes), "flags": len(flags),
    }
    needs_review = bool(
        not plan.get("case_id") or uncertainties or
        any(t.get("review") for t in table_results) or
        (set(flag_counts) & REVIEW_CODES)
    )
    summary = {
        "case_id": plan.get("case_id") or "unidentified-case",
        "status": status, "needs_review": needs_review,
        "tool": {"name": "casekit", "version": VERSION, "python": platform.python_version()},
        "counts": counts, "flags_by_code": dict(sorted(flag_counts.items())),
        "tables": table_results, "uncertainties": uncertainties, "assumptions": assumptions,
        "rule_sources": plan.get("rule_sources") or [],
        "trace": trace, "downstream": plan.get("downstream") or {},
        "limitations": [
            "本工具只解析分隔文本；xlsx、PDF 和其他二进制表格需先用实际工具核对并按原始值导出，另记来源与命令。",
            "不填补缺失、不推断总体统计、不执行统计建模；空白值须结合 flags.jsonl 与数据字典解释。",
            "未自动判断日期顺序、单位归属或跨表主键等价关系；这些必须由字典/工单和显式计划给出。",
            "零字节或缺表头文件整表报错；只有表头无数据行的表输出空表并标记 empty_input。",
        ],
        "outputs": {
            "summary": "summary.json", "report": "report.md", "changes": "changes.jsonl",
            "flags": "flags.jsonl", "quarantine": "quarantine.csv", "manifest": "manifest.json",
            "plan": "evidence/cleaning_plan.json",
        },
    }
    summary_path = out / "summary.json"
    write_json(summary_path, summary)
    report_path = out / "report.md"
    report_path.write_text(render_report(summary), encoding="utf-8")
    tmap = {
        t["id"]: {k: t.get(k) for k in (
            "status", "input", "output", "source_snapshot", "input_sha256",
            "output_sha256", "rows_in", "rows_out", "quarantined",
        )} for t in table_results
    }
    manifest = {
        "tool": summary["tool"], "plan_sha256": sha_bytes(plan_bytes),
        "summary_sha256": sha_file(summary_path), "report_sha256": sha_file(report_path),
        "artifact_sha256": {
            "changes.jsonl": sha_file(out / "changes.jsonl"),
            "flags.jsonl": sha_file(out / "flags.jsonl"),
            "quarantine.csv": sha_file(out / "quarantine.csv"),
        },
        "tables": tmap,
    }
    write_json(out / "manifest.json", manifest)
    print(json.dumps({"status": status, "summary": str(summary_path)}, ensure_ascii=False))


def contract_paths(contract):
    paths = []

    def add(path):
        if path and path not in paths:
            paths.append(path)

    def walk(obj, prefix):
        if isinstance(obj, list):
            for x in obj:
                if isinstance(x, str):
                    add(prefix + tuple(p for p in x.split(".") if p))
                elif isinstance(x, dict):
                    walk(x, prefix)
            return
        if not isinstance(obj, dict):
            return
        for k, v in obj.items():
            if k in META_KEYS:
                continue
            if k in ("result.json", "result", "schema"):
                walk(v, prefix)
                continue
            if k in ("result_fields", "required_fields", "fields", "must_include", "keys", "properties", "required"):
                if isinstance(v, list):
                    for x in v:
                        if isinstance(x, str):
                            add(prefix + tuple(p for p in x.split(".") if p))
                        elif isinstance(x, dict):
                            walk(x, prefix)
                elif isinstance(v, dict):
                    for name, desc in v.items():
                        if name in META_KEYS:
                            continue
                        p = prefix + (name,)
                        add(p)
                        if isinstance(desc, dict) and isinstance(desc.get("properties"), dict):
                            walk(desc["properties"], p)
                continue
            p = prefix + (k,)
            add(p)
            if isinstance(v, dict):
                if isinstance(v.get("properties"), dict):
                    walk(v["properties"], p)
                elif any(kk not in META_KEYS for kk in v):
                    walk(v, p)

    walk(contract, ())
    return paths


def get_path(obj, path):
    cur = obj
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def canon_status(s):
    t = str(s).strip().lower()
    if t in {"ok", "complete", "completed", "success", "succeeded", "pass", "passed"}:
        return "ok"
    if t in {"partial", "partial_success", "needs_review", "incomplete"}:
        return "partial"
    if t in {"failed", "fail", "error", "blocked"}:
        return "failed"
    return None


def cmd_verify(args):
    out = Path(args.output).resolve()
    checks = []

    def ck(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    if not (out / "summary.json").exists() or not (out / "manifest.json").exists():
        ck("exists:summary_or_manifest", False, "missing")
        payload = {"status": "fail", "checks": checks}
        write_json(out / "verification.json", payload)
        print(json.dumps({"status": "fail", "failed": checks}, ensure_ascii=False))
        sys.exit(1)
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    expected = {
        "summary.json": manifest.get("summary_sha256"),
        "report.md": manifest.get("report_sha256"),
        "evidence/cleaning_plan.json": manifest.get("plan_sha256"),
        "changes.jsonl": (manifest.get("artifact_sha256") or {}).get("changes.jsonl"),
        "flags.jsonl": (manifest.get("artifact_sha256") or {}).get("flags.jsonl"),
        "quarantine.csv": (manifest.get("artifact_sha256") or {}).get("quarantine.csv"),
    }
    for fn, exp in expected.items():
        p = out / fn
        if not p.exists():
            ck("exists:" + fn, False, "missing")
            continue
        ck("sha256:" + fn, sha_file(p) == exp, f"expected={exp} actual={sha_file(p)}")

    for t in summary.get("tables", []):
        if t.get("status") == "error":
            continue
        snap = t.get("source_snapshot")
        if snap:
            sp = out / snap
            if not sp.exists():
                ck("snapshot:" + t["id"], False, "missing")
            else:
                ck("snapshot:" + t["id"], sha_file(sp) == t.get("input_sha256"),
                   f"expected={t.get('input_sha256')} actual={sha_file(sp)}")
        if args.input_root and t.get("input"):
            try:
                ip = resolve_under(args.input_root, t["input"])
                ck("input_sha256:" + t["id"], sha_file(ip) == t.get("input_sha256"))
            except Exception as exc:
                ck("input_sha256:" + t["id"], False, str(exc))
        p = out / t["output"]
        if not p.exists():
            ck("exists:" + t["output"], False, "missing")
            continue
        ck("sha256:" + t["output"],
           sha_file(p) == (manifest.get("tables") or {}).get(t["id"], {}).get("output_sha256"))
        with p.open("r", encoding="utf-8", newline="") as fh:
            dr = csv.DictReader(fh)
            hdr = dr.fieldnames or []
            rows = list(dr)
        ck("rows:" + t["id"], len(rows) == t["rows_out"], f"{len(rows)} != {t['rows_out']}")
        for f in t.get("fields", []):
            if f["output"] not in hdr:
                ck(f"field_head:{t['id']}.{f['output']}", False, "missing column")
                continue
            miss = sum(1 for r in rows if (r.get(f["output"]) or "") == "")
            ck(f"missing:{t['id']}.{f['output']}", miss == f["missing"], f"{miss} != {f['missing']}")
            rate = round(miss / len(rows), 6) if rows else 0.0
            ck(f"missing_rate:{t['id']}.{f['output']}", rate == f["missing_rate"],
               f"{rate} != {f['missing_rate']}")

    ck("counts.tables", len(summary["tables"]) == summary["counts"]["tables"])
    ck("counts.rows_in", sum(t.get("rows_in", 0) for t in summary["tables"]) == summary["counts"]["rows_in"])
    ck("counts.rows_out", sum(t.get("rows_out", 0) for t in summary["tables"]) == summary["counts"]["rows_out"])
    fp = out / "flags.jsonl"
    if fp.exists():
        cc = Counter()
        for line in fp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                cc[json.loads(line)["code"]] += 1
        ck("flags_by_code", dict(sorted(cc.items())) == summary.get("flags_by_code", {}),
           f"{dict(cc)} != {summary.get('flags_by_code')}")
        ck("counts.flags", sum(cc.values()) == summary["counts"]["flags"],
           f"{sum(cc.values())} != {summary['counts']['flags']}")
    cp = out / "changes.jsonl"
    if cp.exists():
        n = sum(1 for line in cp.read_text(encoding="utf-8").splitlines() if line.strip())
        ck("counts.changes", n == summary["counts"]["changes"], f"{n} != {summary['counts']['changes']}")
    qp = out / "quarantine.csv"
    if qp.exists():
        with qp.open("r", encoding="utf-8", newline="") as fh:
            n = sum(1 for _ in csv.DictReader(fh))
        ck("counts.quarantined", n == summary["counts"]["quarantined"],
           f"{n} != {summary['counts']['quarantined']}")

    for i, tr in enumerate(summary.get("trace") or []):
        if not isinstance(tr, dict):
            continue
        for ref in as_list(tr.get("outputs")):
            if isinstance(ref, str) and ref.endswith((".csv", ".json", ".jsonl", ".md")):
                try:
                    op = artifact_path(out, ref)
                except Exception as exc:
                    ck(f"trace_output:{i}:{ref}", False, str(exc))
                    continue
                ck(f"trace_output:{i}:{ref}", op.exists(), ref)

    ds = summary.get("downstream") or {}
    if isinstance(ds, dict):
        for sec in ("statistics", "charts", "database"):
            obj = ds.get(sec)
            if not isinstance(obj, dict):
                continue
            for ref in as_list(obj.get("basis")):
                if isinstance(ref, str) and ref.endswith((".csv", ".json", ".jsonl", ".md")):
                    try:
                        op = artifact_path(out, ref)
                    except Exception as exc:
                        ck(f"downstream_{sec}:{ref}", False, str(exc))
                        continue
                    ck(f"downstream_{sec}:{ref}", op.exists(), ref)
            qe = obj.get("query_evidence")
            for ref in as_list(qe):
                if isinstance(ref, str) and ref.endswith((".csv", ".json", ".jsonl", ".md")):
                    try:
                        op = artifact_path(out, ref)
                    except Exception as exc:
                        ck(f"query_evidence:{ref}", False, str(exc))
                        continue
                    ck(f"query_evidence:{ref}", op.exists(), ref)
            if sec == "database" and obj.get("used") and not qe:
                ck("downstream_database.query_evidence", False, "used=true without query_evidence")

    case_obj = None
    if args.case:
        try:
            case_obj = json.loads(Path(args.case).read_text(encoding="utf-8-sig"))
        except Exception as exc:
            ck("case_json_readable", False, str(exc))
        else:
            if not isinstance(case_obj, dict):
                ck("case_json_object", False, "not object")
            else:
                ck("case_json_object", True)
                if "case_id" in case_obj:
                    ck("case_id_matches_case", str(case_obj["case_id"]) == str(summary.get("case_id")),
                       f"{case_obj['case_id']} != {summary.get('case_id')}")

    result = None
    if args.result:
        rp = Path(args.result)
        if not rp.exists():
            ck("result_exists", False, "missing")
        else:
            try:
                result = json.loads(rp.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                ck("result_json", False, str(exc))
            else:
                if not isinstance(result, dict):
                    ck("result_object", False, "not object")
                else:
                    ck("result_object", True)
                    ck("result_case_id", str(result.get("case_id")) == str(summary.get("case_id")),
                       f"{result.get('case_id')} != {summary.get('case_id')}")
                    ck("result.status_present", isinstance(result.get("status"), str) and bool(result["status"]))
                    if isinstance(result.get("status"), str):
                        rs = canon_status(result["status"])
                        ss = summary["status"]
                        ok = (
                            rs is not None and (
                                (ss == "failed" and rs == "failed") or
                                (ss == "partial" and rs in ("partial", "failed")) or
                                (ss == "ok" and rs in ("ok", "partial"))
                            )
                        )
                        ck("result.status_consistent", ok, f"summary={ss} result={result.get('status')}")
                    rc = result.get("counts")
                    ck("result.counts_object", isinstance(rc, dict))
                    if isinstance(rc, dict):
                        for k, v in summary["counts"].items():
                            ck("result.counts." + k, rc.get(k) == v, f"{rc.get(k)} != {v}")
                    for k in ("rows_in", "rows_out", "quarantined", "changes", "flags"):
                        if k in result:
                            ck("result." + k, result[k] == summary["counts"][k],
                               f"{result[k]} != {summary['counts'][k]}")

                    def check_refs(obj, prefix):
                        if isinstance(obj, dict):
                            for k, v in obj.items():
                                check_refs(v, prefix + "." + str(k) if prefix else str(k))
                        elif isinstance(obj, list):
                            for i, v in enumerate(obj):
                                check_refs(v, prefix + f"[{i}]")
                        elif isinstance(obj, str) and obj.endswith((".json", ".md", ".csv", ".jsonl")):
                            try:
                                op = artifact_path(out, obj)
                            except Exception as exc:
                                ck("result_output:" + prefix, False, str(exc))
                            else:
                                ck("result_output:" + prefix, op.exists(), obj)

                    if "outputs" in result:
                        check_refs(result["outputs"], "outputs")

                    if isinstance(case_obj, dict):
                        contract = case_obj.get("output_contract")
                        if contract in (None, {}, []):
                            ck("case.output_contract", False, "missing")
                        else:
                            paths = contract_paths(contract)
                            ck("case.output_contract_paths", bool(paths), "no required fields extracted")
                            for path in paths:
                                ok, val = get_path(result, path)
                                ck("contract:" + ".".join(path), ok and val is not None,
                                   "missing or null in result.json")
                            for i, tr in enumerate(summary.get("trace") or []):
                                if not isinstance(tr, dict):
                                    continue
                                for cpath in as_list(tr.get("contract")):
                                    if isinstance(cpath, str):
                                        ok, _ = get_path(result, tuple(p for p in cpath.split(".") if p))
                                        ck(f"trace_contract:{i}:{cpath}", ok, "missing in result.json")

    passed = all(c["ok"] for c in checks)
    payload = {"status": "pass" if passed else "fail", "checks": checks}
    write_json(out / "verification.json", payload)
    print(json.dumps({"status": payload["status"], "failed": [c for c in checks if not c["ok"]]},
                     ensure_ascii=False))
    if not passed:
        sys.exit(1)


def text_metrics(s: str):
    bad = sum(1 for ch in s if unicodedata.category(ch) in ("Cc", "Co", "Cs") and ch not in "\n\r\t")
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    moji = sum(s.count(x) for x in ("Ã", "Â", "â€", "æ•", "å¤", "ä¸"))
    return bad, cjk, moji


def cmd_probe(args):
    root = Path(args.input).resolve()
    items = []
    files = [
        p for p in sorted(root.rglob("*"))
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    for p in files[:args.max_files]:
        rel = p.relative_to(root)
        data = p.read_bytes()
        it = {"path": str(rel), "size": len(data), "sha256": sha_bytes(data)}
        suf = p.suffix.lower()
        if suf in {".csv", ".tsv", ".txt"}:
            sample = data[:2_000_000]
            if len(data) > len(sample):
                cut = sample.rfind(b"\n")
                if cut > 0:
                    sample = sample[:cut + 1]
            cands = []
            for enc in ("utf-8-sig", "utf-8", "utf-16", "utf-32", "gb18030", "cp1252", "latin-1"):
                try:
                    txt = sample.decode(enc)
                except UnicodeDecodeError:
                    cands.append({"encoding": enc, "ok": False})
                    continue
                bad, cjk, moji = text_metrics(txt)
                cands.append({
                    "encoding": enc, "ok": True, "bad_controls": bad, "cjk": cjk,
                    "mojibake_markers": moji, "sample": " ".join(txt[:60].split()),
                })
            oknames = {c["encoding"] for c in cands if c["ok"]}
            if data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
                sug = "utf-32"
            elif data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
                sug = "utf-16"
            elif data.startswith(codecs.BOM_UTF8):
                sug = "utf-8-sig"
            elif "utf-8" in oknames:
                sug = "utf-8"
            else:
                sug = None
            it["encoding_candidates"] = cands
            it["suggested_encoding"] = {
                "value": sug, "confidence": "high" if sug else "low",
                "note": "probe hint only; verify against header and dictionary, then set encoding explicitly",
            }
            it["mojibake_repairs"] = []
            if "utf-8" in oknames:
                t = sample.decode("utf-8")
                for e1 in ("latin-1", "cp1252"):
                    try:
                        r = t.encode(e1).decode("utf-8")
                    except Exception:
                        continue
                    if text_metrics(r)[2] < text_metrics(t)[2]:
                        it["mojibake_repairs"].append({
                            "mojibake_repair": {"encode": e1, "decode": "utf-8"},
                            "sample": " ".join(r[:60].split()),
                        })
            lines = [x for x in sample.decode("utf-8", errors="replace").splitlines()[:25] if x.strip()]
            ds = []
            for d in (",", "\t", ";", "|"):
                cc = [x.count(d) for x in lines]
                cons = round(sum(c == cc[0] for c in cc) / len(cc), 3) if cc and cc[0] > 0 else 0.0
                ds.append({"delimiter": d, "consistency": cons, "first_counts": cc[:4]})
            ds.sort(key=lambda x: x["consistency"], reverse=True)
            it["delimiter_candidates"] = ds
            it["first_line_preview"] = lines[0][:160] if lines else ""
        elif suf == ".json" and len(data) <= 5_000_000:
            try:
                obj = json.loads(data.decode("utf-8-sig"))
            except Exception as exc:
                it["json_error"] = str(exc)
            else:
                if isinstance(obj, dict):
                    it["json_top_keys"] = list(obj)[:30]
                elif isinstance(obj, list):
                    it["json_list_len"] = len(obj)
        items.append(it)
    write_json(Path(args.output), {"input_root": str(root), "files": items, "file_count": len(items)})
    print(str(Path(args.output)))


def cmd_selftest(args):
    import tempfile
    root = Path(args.assets).resolve()
    with tempfile.TemporaryDirectory(prefix="casekit-selftest-") as d:
        cmd_clean(argparse.Namespace(
            plan=str(root / "plan.example.json"), input_root=str(root), output=d))
        try:
            cmd_verify(argparse.Namespace(
                output=d, case=str(root / "case.example.json"),
                result=str(root / "expected.example.json"), input_root=str(root)))
        except SystemExit:
            print(json.dumps({"selftest": "fail"}, ensure_ascii=False))
            raise
        print(json.dumps({"selftest": "pass", "note": "synthetic example only"}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(prog="casekit", description="Deterministic cleaning and consistency checks")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("probe")
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--max-files", type=int, default=200)
    p = sp.add_parser("clean")
    p.add_argument("--plan", required=True)
    p.add_argument("--input-root", required=True)
    p.add_argument("--output", required=True)
    p = sp.add_parser("verify")
    p.add_argument("--output", required=True)
    p.add_argument("--case")
    p.add_argument("--result")
    p.add_argument("--input-root")
    p = sp.add_parser("selftest")
    p.add_argument("--assets", default=str(Path(__file__).resolve().parent.parent / "assets"))
    args = ap.parse_args()
    if args.cmd == "probe":
        cmd_probe(args)
    elif args.cmd == "clean":
        cmd_clean(args)
    elif args.cmd == "verify":
        cmd_verify(args)
    else:
        cmd_selftest(args)


if __name__ == "__main__":
    main()
