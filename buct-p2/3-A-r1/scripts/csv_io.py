#!/usr/bin/env python3
"""Strict, bounded CSV reader shared by the figure audit scripts.

Python 3.9+; standard library only.
"""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path

DEFAULT_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_ROWS = 100000
BYTES_ENV = "FIG_AUDIT_MAX_BYTES"
ROWS_ENV = "FIG_AUDIT_MAX_ROWS"


class InputDataError(Exception):
    """Supplied input is unreadable, not UTF-8, malformed CSV or outside bounds."""


def _positive_limit(name, default):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise InputDataError("%s must be a positive integer" % name) from exc
    if value <= 0:
        raise InputDataError("%s must be a positive integer" % name)
    return value


def _validate_text(text, path):
    state = "start"
    line = 1
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for ch in normalized:
        if state == "start":
            if ch == '"':
                state = "quoted"
            elif ch == ",":
                state = "start"
            elif ch == "\n":
                line += 1
            else:
                state = "unquoted"
        elif state == "unquoted":
            if ch == ",":
                state = "start"
            elif ch == "\n":
                state = "start"
                line += 1
            elif ch == '"':
                raise InputDataError(
                    "stray double quote in unquoted field at line %d in %s" % (line, path)
                )
        elif state == "quoted":
            if ch == '"':
                state = "after_quote"
            elif ch == "\n":
                line += 1
        else:  # after_quote
            if ch == '"':
                state = "quoted"
            elif ch == ",":
                state = "start"
            elif ch == "\n":
                state = "start"
                line += 1
            else:
                raise InputDataError(
                    "unexpected character after closing quote at line %d in %s" % (line, path)
                )
    if state == "quoted":
        raise InputDataError("unterminated quoted field in %s" % (path,))


def read_csv(path):
    """Return (header, records) or raise InputDataError.

    Bounds are explicit: default 64 MiB and 100000 records per CSV. Exceeding a
    bound is an input failure, never a silent truncation or partial success.
    """
    max_bytes = _positive_limit(BYTES_ENV, DEFAULT_MAX_BYTES)
    max_rows = _positive_limit(ROWS_ENV, DEFAULT_MAX_ROWS)
    try:
        size = Path(path).stat().st_size
    except OSError as exc:
        raise InputDataError("cannot stat %s: %s" % (path, exc)) from exc
    if size > max_bytes:
        raise InputDataError(
            "file %s has %d bytes, above bounded audit limit %d; set %s explicitly for a full audit"
            % (path, size, max_bytes, BYTES_ENV)
        )
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise InputDataError("cannot read %s: %s" % (path, exc)) from exc
    if len(data) > max_bytes:
        raise InputDataError(
            "file %s exceeds bounded audit limit %d bytes; set %s explicitly for a full audit"
            % (path, max_bytes, BYTES_ENV)
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputDataError("invalid UTF-8 in %s: %s" % (path, exc)) from exc

    _validate_text(text, path)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise InputDataError("empty CSV: %s" % (path,)) from exc
        if not header:
            raise InputDataError("empty header row in %s" % (path,))
        if any(name == "" for name in header):
            raise InputDataError("empty column name in header of %s" % (path,))

        seen = set()
        duplicates = []
        for name in header:
            if name in seen and name not in duplicates:
                duplicates.append(name)
            seen.add(name)
        if duplicates:
            raise InputDataError(
                "duplicate column name(s) in header of %s: %s" % (path, ", ".join(duplicates))
            )

        expected = len(header)
        records = []
        for record_index, row in enumerate(reader, start=1):
            if record_index > max_rows:
                raise InputDataError(
                    "file %s exceeds bounded audit limit of %d records; set %s explicitly for a full audit"
                    % (path, max_rows, ROWS_ENV)
                )
            if len(row) != expected:
                raise InputDataError(
                    "record %d in %s has %d fields, expected %d"
                    % (record_index, path, len(row), expected)
                )
            records.append(dict(zip(header, row)))
    except csv.Error as exc:
        raise InputDataError("malformed CSV in %s: %s" % (path, exc)) from exc
    return header, records
