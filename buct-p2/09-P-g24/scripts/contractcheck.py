#!/usr/bin/env python3
"""Mirror output_contract and enforce completion gates against real artifacts."""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

VALID_STATES = ("passed", "failed", "not_run")
VALID_STATUS = ("complete", "partial", "unable", "failed")
REQUIRED_CHECKS = ("structure", "evidence", "numeric", "storyline", "render", "delivery")
REQUIRED_LINKS = (
    "deck", "page_map", "source_recheck", "change_log",
    "run_log", "visual_review", "delivery_report",
)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text(value):
    return str(value).strip() if value is not None else ""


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


def resolve(base, raw):
    path = Path(str(raw))
    return (path if path.is_absolute() else base / path).resolve()


def inside(base, path):
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def require_file(base, raw, label, errors):
    path = resolve(base, raw)
    if not inside(base, path):
        errors.append(label + ": artifact outside result directory")
        return None
    if not path.is_file():
        errors.append(label + ": file does not exist: " + str(path))
        return None
    return path


def check_visual(base, raw, case_id, expected, expected_hash, errors):
    label = "visual_review"
    path = require_file(base, raw, label, errors)
    if path is None:
        return
    data = load(path)
    if not isinstance(data, dict):
        errors.append(label + ": must be an object")
        return
    if str(data.get("case_id") or "") != case_id:
        errors.append(label + ": case_id mismatch")
    if not text(data.get("method")):
        errors.append(label + ": method is missing")
    if data.get("deck_sha256") != expected_hash:
        errors.append(label + ": deck_sha256 does not match delivered deck")
    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        errors.append(label + ": pages must be a non-empty list")
        return
    if len(pages) != expected:
        errors.append("%s: %d page records != %d rendered pages" % (label, len(pages), expected))
    for position, page in enumerate(pages, 1):
        here = "%s page %d" % (label, position)
        if not isinstance(page, dict):
            errors.append(here + ": entry must be an object")
            continue
        if page.get("page") != position:
            errors.append(here + ": page number is not contiguous")
        if page.get("checked") is not True:
            errors.append(here + ": visual check not recorded as checked")
        issues = page.get("issues")
        if not isinstance(issues, list):
            errors.append(here + ": issues must be a list")
        elif issues:
            errors.append(here + ": unresolved visual issue listed")


def check_environment(base, expected_hash, errors):
    label = "environment"
    path = base / "environment.json"
    if not path.is_file():
        errors.append(label + ": environment.json is missing")
        return
    try:
        env = load(path)
    except Exception as exc:
        errors.append(label + ": unreadable JSON: " + str(exc))
        return
    if not isinstance(env, dict):
        errors.append(label + ": must be an object")
        return
    if not text(env.get("python")):
        errors.append(label + ": python version is missing")
    if not isinstance(env.get("packages"), dict):
        errors.append(label + ": packages is missing")
    if not isinstance(env.get("tools"), dict):
        errors.append(label + ": tools is missing")
    rr = env.get("render_report")
    if not isinstance(rr, dict):
        errors.append(label + ": final render_report record is missing")
        return
    raw = text(rr.get("path"))
    report_path = require_file(base, raw, label + " render report", errors) if raw else None
    if report_path is not None:
        if rr.get("sha256") != sha256(report_path):
            errors.append(label + ": render report sha256 mismatch")
        report = load(report_path)
        if not isinstance(report, dict) or report.get("status") != "rendered":
            errors.append(label + ": linked render report is not rendered")
        elif report.get("deck_sha256") != expected_hash:
            errors.append(label + ": linked render report is not the delivered deck")
        elif rr.get("deck_sha256") != expected_hash:
            errors.append(label + ": environment deck_sha256 mismatch")
    fonts = rr.get("pdf_fonts")
    if not isinstance(fonts, list) or not fonts:
        errors.append(label + ": final PDF font list is missing")
    tools = rr.get("tools")
    if not isinstance(tools, dict):
        errors.append(label + ": render tool record is missing")
    else:
        for tool in ("soffice", "pdftoppm"):
            record = tools.get(tool)
            if not isinstance(record, dict) or record.get("found") is not True:
                errors.append(label + ": render tool record missing: " + tool)


def check_artifact(name, item, base, case_id, expected_hash, errors):
    label = "check %s artifact" % name
    raw = item.get("artifact")
    if not text(raw):
        errors.append(label + ": path is missing")
        return None
    path = require_file(base, raw, label, errors)
    if path is None:
        return None
    try:
        report = load(path)
    except Exception as exc:
        errors.append(label + ": unreadable JSON: " + str(exc))
        return None
    if not isinstance(report, dict):
        errors.append(label + ": report must be an object")
        return None
    if name == "structure":
        if report.get("ok") is not True:
            errors.append(label + ": structure report is not ok")
        if "slides" not in report and not ("changes" in report and "scope" in report):
            errors.append(label + ": not a deckguard build/edit report")
        if report.get("kind") == "evidence":
            errors.append(label + ": evidence report supplied as structure report")
        deck = report.get("output") if "slides" in report else report.get("deck")
        if not text(deck):
            errors.append(label + ": structure report has no deck path")
        else:
            require_file(base, deck, label + " deck", errors)
    elif name == "evidence":
        if report.get("kind") != "evidence" or report.get("ok") is not True:
            errors.append(label + ": evidence report must have kind=evidence and ok=true")
        req = report.get("requirements") or {}
        gates = report.get("gates") or {}
        if req.get("supplied") is not True:
            errors.append(label + ": requirements.json was not applied")
        if str(req.get("case_id") or "") != case_id:
            errors.append(label + ": requirements case_id mismatch")
        if report.get("deck_slides") != report.get("page_count"):
            errors.append(label + ": page_map count differs from deck_slides")
        for gate in ("page_count", "notes"):
            if not isinstance(gates.get(gate), dict) or gates[gate].get("ok") is not True:
                errors.append(label + ": gate not passed: " + gate)
    elif name == "numeric":
        if report.get("kind") != "numeric" or report.get("ok") is not True:
            errors.append(label + ": numeric report must have kind=numeric and ok=true")
        if str(report.get("case_id") or "") != case_id:
            errors.append(label + ": numeric case_id mismatch")
        deck = report.get("deck")
        if not text(deck):
            errors.append(label + ": numeric report has no deck path")
        else:
            require_file(base, deck, label + " deck", errors)
    elif name == "render":
        if report.get("status") != "rendered":
            errors.append(label + ": status is not rendered")
            return report
        pdf = report.get("pdf")
        if not isinstance(pdf, str):
            errors.append(label + ": rendered PDF missing")
        else:
            require_file(base, pdf, label + " PDF", errors)
        images = report.get("page_images")
        count = 0
        if not isinstance(images, list) or not images:
            errors.append(label + ": no page images recorded")
        else:
            count = len(images)
            for image in images:
                if not isinstance(image, str):
                    errors.append(label + ": invalid page image path")
                else:
                    require_file(base, image, label + " page image", errors)
        report["_rendered_pages"] = count
        if report.get("page_count") != count:
            errors.append(label + ": page_count does not match page images")
        deck_slides = report.get("deck_slides")
        if not isinstance(deck_slides, int) or isinstance(deck_slides, bool):
            errors.append(label + ": deck_slides is missing")
        elif deck_slides != count:
            errors.append(label + ": rendered pages %d != deck slides %s" % (count, deck_slides))
        visual = item.get("visual_review")
        if not text(visual):
            errors.append(label + ": visual_review path missing")
        else:
            check_visual(base, visual, case_id, count, expected_hash, errors)
    elif name == "storyline":
        if report.get("kind") != "storyline" or report.get("ok") is not True:
            errors.append(label + ": storyline report must have kind=storyline and ok=true")
        if str(report.get("case_id") or "") != case_id:
            errors.append(label + ": storyline case_id mismatch")
        deck = report.get("deck")
        if not text(deck):
            errors.append(label + ": storyline report has no deck path")
        else:
            require_file(base, deck, label + " deck", errors)
    elif name == "delivery":
        if report.get("kind") != "delivery" or report.get("ok") is not True:
            errors.append(label + ": delivery report must have kind=delivery and ok=true")
        if str(report.get("case_id") or "") != case_id:
            errors.append(label + ": delivery case_id mismatch")
        check_environment(base, expected_hash, errors)
    return report


def check(args):
    errors = []
    case = load(args.case)
    result = load(args.result)
    base = Path(args.result).resolve().parent
    case_id = str(case.get("case_id") or "")
    if not case_id:
        errors.append("case.json has no case_id")
    if str(result.get("case_id") or "") != case_id:
        errors.append("result.case_id does not match case.json case_id")
    names = contract_fields(case)
    if not names:
        errors.append("case.json output_contract could not be read")
    for name in names:
        if name not in result:
            errors.append("result.json misses contract field: " + name)

    links = result.get("deliverables")
    deck_hash = None
    if links is not None and not isinstance(links, dict):
        errors.append("result.deliverables must be an object")
        links = None
    elif isinstance(links, dict):
        if "deck" in links and not isinstance(links["deck"], str):
            errors.append("result.deliverables.deck must be a single path")
        for key, raw in links.items():
            items = raw if isinstance(raw, list) else [raw]
            for value in items:
                if not isinstance(value, str) or not value.strip():
                    errors.append("result.deliverables.%s must be a path or path list" % key)
                else:
                    path = require_file(base, value, "result.deliverables." + str(key), errors)
                    if key == "deck" and path is not None and isinstance(raw, str):
                        deck_hash = sha256(path)

    status = result.get("status")
    if status not in VALID_STATUS:
        errors.append("status must be one of " + ", ".join(VALID_STATUS))
    checks = result.get("checks")
    seen, reports = {}, {}
    if not isinstance(checks, list) or not checks:
        errors.append("checks must be a non-empty list")
        checks = []
    for item in checks:
        if not isinstance(item, dict):
            errors.append("each check must be an object")
            continue
        name = str(item.get("name") or "unnamed")
        if name in seen:
            errors.append("duplicate check: " + name)
        seen[name] = item
        state = item.get("state")
        if state not in VALID_STATES:
            errors.append("check state invalid: " + name)
        if state != "passed" and not text(item.get("detail")) and not item.get("evidence"):
            errors.append("non-passed check needs detail or evidence: " + name)
        if name in REQUIRED_CHECKS and state == "passed":
            report = check_artifact(name, item, base, case_id, deck_hash, errors)
            if isinstance(report, dict):
                reports[name] = report

    for name, report in reports.items():
        recorded = report.get("deck_sha256") or report.get("sha256")
        if not isinstance(recorded, str) or not recorded.strip():
            errors.append("check %s report has no deck hash" % name)
        elif not deck_hash:
            errors.append("check %s passed but result.deliverables.deck is missing" % name)
        elif recorded != deck_hash:
            errors.append("check %s deck hash does not match result.deliverables.deck" % name)

    if "structure" in reports and "render" in reports:
        structure, render = reports["structure"], reports["render"]
        structure_deck = structure.get("output") or structure.get("deck")
        render_deck = render.get("deck")
        if structure_deck and render_deck:
            if Path(str(structure_deck)).resolve() != Path(str(render_deck)).resolve():
                errors.append("render report deck does not match structure report deck")
        slides = structure.get("slides")
        rendered = render.get("_rendered_pages")
        if isinstance(slides, list) and isinstance(rendered, int) and len(slides) != rendered:
            errors.append("rendered pages %d != structure slides %d" % (rendered, len(slides)))
    if "evidence" in reports and "render" in reports:
        slides = reports["evidence"].get("deck_slides")
        rendered = reports["render"].get("_rendered_pages")
        if isinstance(slides, int) and isinstance(rendered, int) and slides != rendered:
            errors.append("rendered pages %d != evidence deck_slides %d" % (rendered, slides))

    if status == "complete":
        for name in REQUIRED_CHECKS:
            if name not in seen:
                errors.append("complete requires check: " + name)
            elif seen[name].get("state") != "passed":
                errors.append("complete requires passed check: " + name)
        if any(item.get("state") != "passed" for item in checks if isinstance(item, dict)):
            errors.append("status complete while some checks are not passed")
        if not isinstance(links, dict):
            errors.append("complete requires result.deliverables object")
        else:
            for key in REQUIRED_LINKS:
                if links.get(key) in (None, "", []):
                    errors.append("result.deliverables misses: " + key)

    if not isinstance(result.get("uncertainty"), list):
        errors.append("uncertainty must be a list, possibly empty")
    report = {
        "ok": not errors,
        "case_id": case_id,
        "contract_fields": names,
        "required_checks": list(REQUIRED_CHECKS),
        "required_deliverables": list(REQUIRED_LINKS),
        "errors": errors,
        "note": "Checks contract mirroring, required checks, same-deck hashes, deliverables, page counts, visual review, final environment/font record and delivery report.",
    }
    if args.out:
        dump(args.out, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def log(args):
    path = Path(args.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    metrics = None
    if args.metrics:
        metrics = load(args.metrics)
        if not isinstance(metrics, dict):
            raise ValueError("metrics must be a JSON object")
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "step": args.step,
        "tool": args.tool,
        "exit": args.exit,
        "artifact": args.artifact,
        "note": args.note,
    }
    if metrics is not None:
        entry["metrics"] = metrics
        entry["metrics_note"] = "Self-reported workload; not validated evidence of gain."
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    item = sub.add_parser("check")
    item.add_argument("--case", required=True)
    item.add_argument("--result", required=True)
    item.add_argument("--out")
    item = sub.add_parser("log")
    item.add_argument("--path", required=True)
    item.add_argument("--step", required=True)
    item.add_argument("--tool")
    item.add_argument("--exit", type=int)
    item.add_argument("--artifact")
    item.add_argument("--note", default="")
    item.add_argument("--metrics")
    args = parser.parse_args()
    try:
        if args.cmd == "check":
            return check(args)
        return log(args)
    except Exception as exc:
        print("ERROR:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
