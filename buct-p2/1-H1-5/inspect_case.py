"""Read-only source manifest for research aggregate-table cleaning.

Standard library only. The script records raw-byte and structural evidence; it
does not clean data, choose scientific rules, or infer units. An encoding is
marked selected only when a BOM or strict UTF-8 decoding makes it unambiguous
(plus a unique UTF-16 candidate in NUL-dense data). Otherwise selected is null.
"""
import argparse
import codecs
import csv
import hashlib
import io
import json
import os
import sys
import unicodedata
from pathlib import Path

VERSION = "1.0"
DECODE_LIMIT = 16 * 1024 * 1024
ROW_LIMIT = 50000
TABLE_SUFFIXES = {".csv", ".tsv", ".tab"}
TEXT_SUFFIXES = TABLE_SUFFIXES | {".txt", ".md", ".json", ".yaml", ".yml"}
DELIMITERS = (",", "\t", ";", "|")
CANDIDATES = ("utf-8", "utf-16-le", "utf-16-be", "gb18030", "big5", "cp1252", "latin-1")
BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
MOJIBAKE_MARKERS = ("Ã", "Â", "â€", "Î", "Ð", "ï»¿")


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def text_summary(text):
    return {
        "decoded_chars": len(text),
        "replacement_chars": text.count("\ufffd"),
        "control_chars": sum(
            1 for ch in text
            if unicodedata.category(ch) == "Cc" and ch not in "\t\n\r"
        ),
        "mojibake_signals": [m for m in MOJIBAKE_MARKERS if m in text],
        "preview": text[:160],
    }


def decode_text(data):
    info = {
        "selected": None,
        "bom": None,
        "attempts": [],
        "utf8_replacement_bytes": b"\xef\xbf\xbd" in data,
    }
    attempts = info["attempts"]
    text = None

    for bom, encoding in BOMS:
        if data.startswith(bom):
            info["bom"] = encoding
            payload = data[len(bom):]
            try:
                candidate = payload.decode(encoding, "strict")
            except UnicodeDecodeError as exc:
                attempts.append({
                    "encoding": encoding,
                    "bom": True,
                    "ok": False,
                    "error_at": exc.start,
                    "error_after_bom": True,
                })
            else:
                attempts.append({"encoding": encoding, "bom": True, "ok": True})
                info["selected"] = encoding
                text = candidate
            return info, text

    for encoding in CANDIDATES:
        try:
            candidate = data.decode(encoding, "strict")
        except UnicodeDecodeError as exc:
            attempts.append({
                "encoding": encoding,
                "bom": False,
                "ok": False,
                "error_at": exc.start,
            })
        else:
            attempts.append({"encoding": encoding, "bom": False, "ok": True})
            if encoding == "utf-8" and text is None:
                info["selected"] = encoding
                text = candidate

    if text is None and data:
        nul_count = data.count(b"\x00")
        if nul_count >= max(1, len(data) // 8):
            ok16 = [
                item["encoding"] for item in attempts
                if item["ok"] and item["encoding"] in ("utf-16-le", "utf-16-be")
            ]
            if len(ok16) == 1:
                text = data.decode(ok16[0], "strict")
                info["selected"] = ok16[0]

    if text is not None:
        info.update(text_summary(text))
    return info, text


def probe_table(text, delimiter):
    rows = []
    truncated = False
    error = None
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        for index, row in enumerate(reader):
            if index >= ROW_LIMIT:
                truncated = True
                break
            rows.append(row)
    except csv.Error as exc:
        error = str(exc)

    counts = [len(row) for row in rows if any(cell.strip() for cell in row)]
    if counts:
        mode = max(set(counts), key=lambda n: (counts.count(n), n))
        score = (counts.count(mode), mode)
    else:
        mode = 0
        score = (0, 0)
    return {
        "rows": rows,
        "truncated": truncated,
        "error": error,
        "mode": mode,
        "score": score,
    }


def profile_table(text):
    best = None
    for delimiter in DELIMITERS:
        result = probe_table(text, delimiter)
        if best is None or result["score"] > best["score"]:
            best = result
            best["delimiter"] = delimiter

    rows = best["rows"]
    mode = best["mode"]
    blank_rows = 0
    irregular = []
    for index, row in enumerate(rows):
        if not any(cell.strip() for cell in row):
            blank_rows += 1
            continue
        if len(row) != mode and len(irregular) < 10:
            irregular.append({"row": index + 1, "fields": len(row)})

    header = None
    for row in rows:
        if any(cell.strip() for cell in row):
            header = row
            break

    duplicates = []
    if header is not None:
        counts = {}
        for cell in header:
            name = cell.strip()
            if name:
                counts[name] = counts.get(name, 0) + 1
        duplicates = [
            {"name": name, "count": count}
            for name, count in sorted(counts.items())
            if count > 1
        ]

    return {
        "delimiter": best["delimiter"],
        "rows_seen": len(rows),
        "truncated": best["truncated"],
        "blank_rows": blank_rows,
        "expected_fields": mode,
        "irregular_rows": irregular,
        "header": header if header is not None else [],
        "empty_header_cells": (
            sum(1 for cell in header if not cell.strip()) if header is not None else 0
        ),
        "header_duplicates": duplicates,
        "csv_error": best["error"],
    }


def inspect_file(path, root):
    relative = path.relative_to(root).as_posix()
    size = path.stat().st_size
    record = {
        "path": relative,
        "size": size,
        "sha256": sha256_file(path),
    }
    suffix = path.suffix.lower()
    if suffix in TABLE_SUFFIXES:
        kind = "table"
    elif suffix == ".json":
        kind = "json"
    elif suffix in TEXT_SUFFIXES:
        kind = "text"
    else:
        kind = "binary"
    record["kind"] = kind

    if kind == "binary":
        return record
    if size > DECODE_LIMIT:
        record["decode_skipped"] = "file exceeds %d bytes" % DECODE_LIMIT
        return record

    data = path.read_bytes()
    encoding_info, text = decode_text(data)
    record["encoding"] = encoding_info
    if text is None:
        return record

    if kind == "json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            record["json"] = {
                "error": exc.msg,
                "line": exc.lineno,
                "column": exc.colno,
            }
        else:
            record["json"] = {"root_type": type(payload).__name__}

    if kind == "table":
        record["table"] = profile_table(text)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Write a read-only source manifest for an input directory."
    )
    parser.add_argument("--input", required=True, help="read-only input directory")
    parser.add_argument(
        "--out",
        default="/app/work/source_manifest.json",
        help="manifest output path; must not be inside the input directory",
    )
    args = parser.parse_args(argv)

    try:
        root = Path(args.input).resolve(strict=True)
    except OSError as exc:
        print("inspect_case error: %s" % exc, file=sys.stderr)
        return 1
    if not root.is_dir():
        print("inspect_case error: input is not a directory", file=sys.stderr)
        return 1
    out = Path(args.out).resolve()
    if out == root or root in out.parents:
        print("inspect_case error: output must not be inside input", file=sys.stderr)
        return 2

    files = []
    skipped_symlinks = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = sorted(dirnames)
        for name in list(dirnames):
            candidate = current / name
            if candidate.is_symlink():
                skipped_symlinks.append(candidate.relative_to(root).as_posix())
                dirnames.remove(name)
        for name in sorted(filenames):
            path = current / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                skipped_symlinks.append(relative)
                continue
            try:
                files.append(inspect_file(path, root))
            except (OSError, ValueError) as exc:
                files.append({"path": relative, "error": str(exc)})

    files.sort(key=lambda item: item.get("path", ""))
    manifest = {
        "tool": "inspect_case",
        "version": VERSION,
        "input_root": str(root),
        "file_count": len(files),
        "files": files,
        "skipped_symlinks": sorted(skipped_symlinks),
    }

    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except OSError as exc:
        print("inspect_case error: cannot write manifest: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
