#!/usr/bin/env python3
"""Required-path extraction for mixed JSON Schema and legacy contracts.

JSON Schema semantics:
- Only names in a schema's own ``required`` array are mandatory.
- Nested ``required`` paths are required only when the parent property itself
  is required; optional properties never become mandatory.
- Optional keys in ``properties`` that never appear in ``required`` are ignored.

Legacy contract semantics retained:
- strings/lists of field paths;
- ``required``, ``required_fields``, ``fields``;
- objects carrying ``name`` or ``field``;
- bare mapping keys, including their nested mapping keys.
"""
from __future__ import annotations

from typing import Any, List

_META = {
    "description", "note", "notes", "schema", "version", "_comment",
    "$schema", "title", "type", "format", "enum", "items",
    "minimum", "maximum", "additionalProperties",
}


def _join(prefix: str, name: str) -> str:
    return f"{prefix}.{name}" if prefix else name


def _add(out: List[str], path: str) -> None:
    path = str(path).strip(".")
    if path and path not in out:
        out.append(path)


def _is_schema(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    if isinstance(node.get("properties"), dict):
        return True
    if "$schema" in node:
        return True
    if node.get("type") == "object" and (
        "required" in node or "additionalProperties" in node
    ):
        return True
    return False


def _schema_required(node: dict, prefix: str, out: List[str]) -> None:
    props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
    raw = node.get("required")
    if isinstance(raw, str):
        names = [raw]
    elif isinstance(raw, list):
        names = [x for x in raw if isinstance(x, str)]
    else:
        names = []
    for name in names:
        name = name.strip()
        if not name:
            continue
        path = _join(prefix, name)
        _add(out, path)
        sub = props.get(name)
        if isinstance(sub, dict):
            _schema_required(sub, path, out)


def _legacy(node: Any, prefix: str, out: List[str]) -> None:
    if node is None:
        return
    if isinstance(node, str):
        _add(out, _join(prefix, node))
        return
    if isinstance(node, list):
        for item in node:
            _legacy(item, prefix, out)
        return
    if not isinstance(node, dict):
        return
    if _is_schema(node):
        _schema_required(node, prefix, out)
        return

    base = prefix
    name = node.get("name") if isinstance(node.get("name"), str) and node.get("name").strip() else None
    if not name and isinstance(node.get("field"), str) and node.get("field").strip():
        name = node.get("field")
    if name:
        base = _join(prefix, name.strip())
        _add(out, base)

    explicit = False
    for key in ("required", "required_fields", "fields"):
        if key in node:
            explicit = True
            _legacy(node[key], base, out)
    if name or explicit:
        return

    for key, value in node.items():
        if key in _META or str(key).startswith("$"):
            continue
        path = _join(prefix, str(key))
        _add(out, path)
        if isinstance(value, (dict, list)):
            _legacy(value, path, out)


def required_paths(contract: Any) -> List[str]:
    out: List[str] = []
    _legacy(contract, "", out)
    return out


# Alias used by run.py when patching deck_tool._contract_fields.
required_fields = required_paths
