#!/usr/bin/env python3
"""Atomic result lifecycle, runtime manifest and delivery closure audit."""
import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

STATUS = ("complete", "partial", "unable", "failed")
CHECKS = ("structure", "evidence", "numeric", "render", "storyline", "delivery")


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def text(value):
    return str(value).strip() if value is not None else ""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inside(base, path):
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def resolve(base, raw):
    path = Path(str(raw))
    return (path if path.is_absolute() else base / path).resolve()


def atomic_dump(path, value):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def contract_fields(case):
    raw = case.get("output_contract")
    if raw is None and isinstance(case.get("contract"), dict):
        raw = case.get("contract")
    names = []
    if isinstance(raw, dict):
        source = raw.get("fields", raw)
        if isinstance(source, dict):
            return [str(key) for key in source.keys()]
        raw = source
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name") or item.get("field") or item.get("key")
                if name:
                    names.append(str(name))
    return names


def cmd_init(args):
    case = load(args.case)
    case_id = text(case.get("case_id"))
    if not case_id:
        raise ValueError("case.json has no case_id")
    names = contract_fields(case)
    if not names:
        raise ValueError("case.json output_contract could not be read")
    result = Path(args.result)
    if result.exists() and not args.force:
        raise FileExistsError("result already exists; use --force only to restart")
    doc = {
        "case_id": case_id,
        "status": "partial",
        "checks": [{"name": name, "state": "not_run", "detail": "尚未执行"} for name in CHECKS],
        "deliverables": {},
        "uncertainty": ["结果已初始化：尚未生成或核验交付物"],
        "note": "由 delivery.py init 原子写入；后续用 update 原子更新。",
        "updated_at": now(),
    }
    for name in names:
        doc.setdefault(name, case_id if name == "case_id" else None)
    atomic_dump(result, doc)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


def cmd_update(args):
    case = load(args.case)
    case_id = text(case.get("case_id"))
    if not case_id:
        raise ValueError("case.json has no case_id")
    result = load(args.result)
    patch = load(args.patch)
    if not isinstance(result, dict) or not isinstance(patch, dict):
        raise ValueError("result and patch must be JSON objects")
    if "case_id" in patch and str(patch.get("case_id")) != case_id:
        raise ValueError("patch case_id differs from case.json")
    merged = dict(result)
    merged.update(patch)
    merged["case_id"] = case_id
    for name in contract_fields(case):
        if name not in merged:
            raise ValueError("patched result misses contract field: " + name)
    if merged.get("status") not in STATUS:
        raise ValueError("status must be one of " + ", ".join(STATUS))
    merged["updated_at"] = now()
    atomic_dump(args.result, merged)
    print(json.dumps(merged, ensure_ascii=False, indent=2))
    return 0


def tool_info(command, arguments):
    found = shutil.which(command)
    if not found:
        return {"found": False, "command": command}
    try:
        proc = subprocess.run([found] + arguments, capture_output=True, text=True, timeout=20)
        lines = (proc.stdout or proc.stderr or "").strip().splitlines()
        return {
            "found": True,
            "path": found,
            "version": lines[0] if lines else "",
            "exit": proc.returncode,
        }
    except Exception as exc:
        return {"found": True, "path": found, "version": "", "error": str(exc)}


def cmd_env(args):
    packages = {}
    for name in ("python-pptx", "lxml", "Pillow"):
        try:
            packages[name] = importlib.metadata.version(name)
        except Exception as exc:
            packages[name] = "unavailable: " + str(exc)

    report, report_path = None, None
    if args.render_report:
        report_path = Path(args.render_report).resolve()
        if not report_path.is_file():
            raise FileNotFoundError("render report not found: " + str(report_path))
        report = load(report_path)
    recorded = report.get("tools") if isinstance(report, dict) else {}
    recorded = recorded if isinstance(recorded, dict) else {}

    def entry(name, command):
        kept = recorded.get(name)
        if isinstance(kept, dict) and text(kept.get("path")):
            value = {
                "found": True,
                "path": kept["path"],
                "version": kept.get("version", ""),
                "source": "render_report",
            }
            if kept.get("error"):
                value["error"] = kept["error"]
            return value
        value = tool_info(command, ["--version"] if name == "soffice" else ["-v"])
        value["source"] = "probe"
        return value

    doc = {
        "generated_at": now(),
        "python": platform.python_version(),
        "executable": sys.executable,
        "platform": platform.platform(),
        "packages": packages,
        "tools": {
            "soffice": entry("soffice", os.environ.get("SLIDEKIT_SOFFICE", "soffice")),
            "pdftoppm": entry("pdftoppm", "pdftoppm"),
            "pdffonts": tool_info("pdffonts", ["-v"]),
        },
    }
    if report is not None:
        doc["render_report"] = {
            "path": str(report_path),
            "sha256": sha(report_path),
            "deck_sha256": report.get("deck_sha256"),
            "pdf_fonts": report.get("pdf_fonts", []),
            "status": report.get("status"),
            "tools": recorded,
        }
    atomic_dump(args.out, doc)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


def check_generate(history, deck_hash, errors):
    rounds = {}
    if history.is_dir():
        for child in history.iterdir():
            match = re.fullmatch(r"generate_r(\d+)", child.name)
            if match and child.is_dir():
                rounds[int(match.group(1))] = child
    if not rounds:
        errors.append("history: no generate_rN directory")
        return
    numbers = sorted(rounds)
    if numbers != list(range(1, len(numbers) + 1)):
        errors.append("history: generate_rN rounds must be contiguous from 1")
    previous = None
    for number in numbers:
        folder = rounds[number]
        deck_file = folder / "deck.pptx"
        spec_file = folder / "deck_spec.json"
        report_file = folder / "build_report.json"
        for item in (deck_file, spec_file, report_file):
            if not item.is_file():
                errors.append("history: round %d missing %s" % (number, item.name))
        if number > 1:
            for name in ("previous_deck.pptx", "previous_build_report.json"):
                if not (folder / name).is_file():
                    errors.append("history: round %d missing %s" % (number, name))
        if not deck_file.is_file():
            previous = None
            continue
        current = sha(deck_file)
        if report_file.is_file():
            try:
                build = load(report_file)
            except Exception as exc:
                errors.append("history: round %d unreadable build report: %s" % (number, exc))
                build = None
            if isinstance(build, dict):
                if build.get("ok") is not True:
                    errors.append("history: round %d build report is not ok" % number)
                if build.get("sha256") != current:
                    errors.append("history: round %d build report sha256 mismatch" % number)
        if number > 1:
            archive = folder / "previous_deck.pptx"
            if archive.is_file() and (previous is None or sha(archive) != previous):
                errors.append("history: round %d previous_deck hash does not match prior round" % number)
        previous = current
    if previous and deck_hash and deck_hash != previous:
        errors.append("history: delivered deck does not match last generate round")


def check_local(base, history, deck_hash, errors):
    snapshot_path = history / "baseline_r0.json"
    if not snapshot_path.is_file():
        errors.append("local_edit: missing baseline_r0.json")
        return
    try:
        snapshot = load(snapshot_path)
    except Exception as exc:
        errors.append("local_edit: unreadable baseline_r0.json: " + str(exc))
        return
    start = snapshot.get("sha256") if isinstance(snapshot, dict) else None
    if not text(start):
        errors.append("local_edit: baseline_r0.json has no sha256")
        return
    render0_path = base / "render_r0" / "render_report.json"
    if not render0_path.is_file():
        errors.append("local_edit: missing render_r0/render_report.json")
    else:
        try:
            render0 = load(render0_path)
        except Exception as exc:
            errors.append("local_edit: unreadable render_r0 report: " + str(exc))
        else:
            if render0.get("deck_sha256") != start:
                errors.append("local_edit: render_r0 hash does not match baseline snapshot")

    reports = []
    for path in base.glob("edit_report_r*.json"):
        match = re.fullmatch(r"edit_report_r(\d+)\.json", path.name)
        if match:
            reports.append((int(match.group(1)), path))
    reports.sort()
    if not reports:
        errors.append("local_edit: no edit_report_rN.json")
        return
    numbers = [number for number, _ in reports]
    if numbers != list(range(1, len(numbers) + 1)):
        errors.append("local_edit: edit report rounds must be contiguous from 1")
    previous = start
    for number, report_path in reports:
        try:
            report = load(report_path)
        except Exception as exc:
            errors.append("local_edit round %d: unreadable report: %s" % (number, exc))
            continue
        if report.get("ok") is not True:
            errors.append("local_edit round %d: report is not ok" % number)
        if report.get("before_sha256") != previous:
            errors.append("local_edit round %d: before_sha256 does not match prior state" % number)
        rollback_raw = text(report.get("rollback"))
        if not rollback_raw:
            errors.append("local_edit round %d: rollback path is missing" % number)
        else:
            rollback = resolve(base, rollback_raw)
            if not rollback.is_file():
                errors.append("local_edit round %d: rollback file missing" % number)
            elif sha(rollback) != report.get("before_sha256"):
                errors.append("local_edit round %d: rollback hash does not match before_sha256" % number)
        after = report.get("after_sha256")
        if not text(after):
            errors.append("local_edit round %d: after_sha256 is missing" % number)
            continue
        if report.get("deck_sha256") not in (None, after):
            errors.append("local_edit round %d: deck_sha256 differs from after_sha256" % number)
        render_path = base / ("render_r%d" % number) / "render_report.json"
        if not render_path.is_file():
            errors.append("local_edit round %d: missing render_r%d/render_report.json" % (number, number))
        else:
            try:
                render = load(render_path)
            except Exception as exc:
                errors.append("local_edit round %d: unreadable render report: %s" % (number, exc))
            else:
                if render.get("deck_sha256") != after:
                    errors.append("local_edit round %d: render hash does not match after_sha256" % number)
                if render.get("baseline_deck_sha256") != report.get("before_sha256"):
                    errors.append("local_edit round %d: render baseline is not the prior state" % number)
        previous = after
    if deck_hash and deck_hash != previous:
        errors.append("local_edit: delivered deck does not match last edit report")


def check_figures(base, page_map_path, errors):
    if not page_map_path.is_file():
        errors.append("page_map not found: " + str(page_map_path))
        return
    try:
        data = load(page_map_path)
    except Exception as exc:
        errors.append("page_map unreadable: " + str(exc))
        return
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        errors.append("page_map.pages must be a list")
        return
    for page_no, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            continue
        evidence = page.get("evidence") or []
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, dict) or item.get("type") != "figure":
                continue
            raw = text(item.get("asset"))
            if not raw:
                errors.append("page %d figure missing asset" % page_no)
                continue
            asset = resolve(page_map_path.parent, raw)
            if not inside(base, asset):
                errors.append("page %d figure asset outside result directory: %s" % (page_no, raw))
            elif not asset.is_file():
                errors.append("page %d figure asset missing: %s" % (page_no, raw))


def cmd_verify(args):
    result_path = Path(args.result).resolve()
    result = load(result_path)
    if not isinstance(result, dict):
        raise ValueError("result must be a JSON object")
    base = result_path.parent
    errors = []
    case_id = text(result.get("case_id"))
    if not case_id:
        errors.append("result.case_id is missing")
    if result.get("status") not in STATUS:
        errors.append("result.status is invalid")

    env_path = base / "environment.json"
    if not env_path.is_file():
        errors.append("environment.json is missing; run delivery.py env")
    else:
        try:
            environment = load(env_path)
            if not isinstance(environment, dict):
                raise ValueError("must be an object")
            if not text(environment.get("python")):
                errors.append("environment.json has no python version")
            if not isinstance(environment.get("packages"), dict):
                errors.append("environment.json has no packages")
            if not isinstance(environment.get("tools"), dict):
                errors.append("environment.json has no tools")
        except Exception as exc:
            errors.append("environment.json unreadable: " + str(exc))

    deliverables = result.get("deliverables")
    if not isinstance(deliverables, dict):
        errors.append("result.deliverables must be an object")
        deliverables = {}
    deck_hash = None
    raw_deck = deliverables.get("deck")
    if not isinstance(raw_deck, str) or not raw_deck.strip():
        errors.append("result.deliverables.deck is missing")
    else:
        deck_path = resolve(base, raw_deck)
        if not inside(base, deck_path):
            errors.append("delivered deck is outside result directory")
        elif not deck_path.is_file():
            errors.append("delivered deck does not exist")
        else:
            deck_hash = sha(deck_path)

    raw_map = deliverables.get("page_map")
    if not isinstance(raw_map, str) or not raw_map.strip():
        errors.append("result.deliverables.page_map is missing")
    else:
        page_map_path = resolve(base, raw_map)
        if not inside(base, page_map_path):
            errors.append("page_map is outside result directory")
        else:
            check_figures(base, page_map_path, errors)

    mode = None
    req_path = base / "requirements.json"
    if not req_path.is_file():
        errors.append("requirements.json is missing")
    else:
        try:
            req = load(req_path)
            mode = req.get("mode") if isinstance(req, dict) else None
            if mode not in ("generate", "local_edit"):
                errors.append("requirements.mode must be generate or local_edit")
        except Exception as exc:
            errors.append("requirements.json unreadable: " + str(exc))

    history = base / "history"
    if mode in ("generate", "local_edit") and not history.is_dir():
        errors.append("history directory is missing")
    elif mode == "generate" and history.is_dir():
        check_generate(history, deck_hash, errors)
    elif mode == "local_edit" and history.is_dir():
        check_local(base, history, deck_hash, errors)

    report = {
        "kind": "delivery",
        "ok": not errors,
        "case_id": case_id,
        "mode": mode,
        "deck_sha256": deck_hash,
        "errors": errors,
        "checked_at": now(),
        "note": "Checks result lifecycle, archived environment, figure asset closure and rollback hashes; not science or visual content.",
    }
    if args.out:
        atomic_dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    item = sub.add_parser("init")
    item.add_argument("--case", required=True)
    item.add_argument("--result", required=True)
    item.add_argument("--force", action="store_true")

    item = sub.add_parser("update")
    item.add_argument("--case", required=True)
    item.add_argument("--result", required=True)
    item.add_argument("--patch", required=True)

    item = sub.add_parser("env")
    item.add_argument("--out", required=True)
    item.add_argument("--render-report")

    item = sub.add_parser("verify")
    item.add_argument("--result", required=True)
    item.add_argument("--out")

    args = parser.parse_args()
    try:
        if args.cmd == "init":
            return cmd_init(args)
        if args.cmd == "update":
            return cmd_update(args)
        if args.cmd == "env":
            return cmd_env(args)
        return cmd_verify(args)
    except Exception as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
