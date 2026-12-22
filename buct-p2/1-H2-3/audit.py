#!/usr/bin/env python3
"""Run recheck.py on a JSON packet and optionally compare a read-back projection."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from recheck import VERSION, compare, replay

ALLOWED = {"rows", "links", "rules", "edges", "observations", "places", "ties"}


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key: %s" % key)
        out[key] = value
    return out


def _reject_constant(value):
    raise ValueError("non-finite JSON constant: %s" % value)


def _unpack(data, name, width, required):
    if name not in data:
        if required:
            raise ValueError("packet missing %r" % name)
        return []
    value = data[name]
    if not isinstance(value, list):
        raise ValueError("%s must be a JSON array" % name)
    result = []
    for pos, item in enumerate(value):
        if not isinstance(item, list) or len(item) != width:
            raise ValueError("%s[%d] must be an array of %d fields" % (name, pos, width))
        result.append(tuple(item))
    return result


def _load(path):
    raw = Path(path).read_bytes()
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs,
                      parse_constant=_reject_constant)
    if not isinstance(data, dict):
        raise ValueError("packet must be a JSON object")
    return raw, data


def _parse(data):
    unknown = sorted(set(data) - ALLOWED)
    if unknown:
        raise ValueError("unknown packet keys: %s" % ", ".join(unknown))
    rows = _unpack(data, "rows", 6, True)
    links = _unpack(data, "links", 4, True)
    rules = _unpack(data, "rules", 10, True)
    edges = _unpack(data, "edges", 3, False)
    has_obs = "observations" in data
    observations = _unpack(data, "observations", 5, False)
    places = None
    ties = None
    if has_obs:
        places = data.get("places")
        if type(places) is not int or not 0 <= places <= 100:
            raise ValueError("places must be an integer from 0 to 100")
        ties = data.get("ties", "even")
        if ties not in ("even", "away"):
            raise ValueError("ties must be 'even' or 'away'")
    elif "places" in data or "ties" in data:
        raise ValueError("places/ties require observations")
    return rows, links, rules, edges, observations, has_obs, places, ties


def audit_packet(data, digest):
    rows, links, rules, edges, observations, has_obs, places, ties = _parse(data)
    verdicts = replay(rows, links, rules, edges)
    counts = {}
    for verdict in verdicts.values():
        status = verdict["status"]
        counts[status] = counts.get(status, 0) + 1
    compared = None
    if has_obs:
        differences = compare(verdicts, observations, places, ties)
        compared = {
            "places": places,
            "ties": ties,
            "difference_count": len(differences),
            "differences": {
                rid: {
                    "expected": list(expected) if expected is not None else None,
                    "seen": [list(seen) for seen in seen],
                }
                for rid, (expected, seen) in differences.items()
            },
        }
    return {
        "recheck_version": VERSION,
        "input_sha256": digest,
        "input_counts": {
            "rows": len(rows),
            "links": len(links),
            "rules": len(rules),
            "edges": len(edges),
            "observations": len(observations),
        },
        "status_counts": dict(sorted(counts.items())),
        "verdicts": verdicts,
        "compare": compared,
    }


def _render(report):
    return json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _write(path, text):
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, str(dest))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", help="input packet JSON")
    parser.add_argument("--out", help="write the report here; default is stdout")
    args = parser.parse_args(argv)
    try:
        packet_path = Path(args.packet)
        out_path = Path(args.out) if args.out else None
        if out_path is not None and out_path.resolve() == packet_path.resolve():
            raise ValueError("--out must differ from the packet path")
        raw, data = _load(packet_path)
        report = audit_packet(data, hashlib.sha256(raw).hexdigest())
        text = _render(report)
        if out_path is None:
            sys.stdout.write(text)
        else:
            _write(out_path, text)
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        parser.exit(2, "audit.py: %s\n" % exc)


if __name__ == "__main__":
    main()
