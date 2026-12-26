#!/usr/bin/env python3
"""Delivery gates for paper-evidence-deck.

Layers note, fact-coverage and render-metadata gates over run.py/extras.py.
Static checks only inspect records; they do not certify scientific quality.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = HERE / "run.py"
# Contract-aware wrapper around extras guard-finalize.
EXTRAS = HERE / "gate.py"
VERSION = "1.2.0"
TITLE_ROLES = {"title", "cover"}
BAD_META = {"", "unknown", "n/a", "na", "none", "null", "tbd"}
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _die(message):
    raise SystemExit(f"ERROR: {message}")


def _load(path):
    p = Path(path)
    if not p.is_file():
        _die(f"文件不存在：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        _die(f"JSON 读取失败：{p}: {exc}")


def _dump(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _dedup(items):
    out, seen = [], set()
    for item in items:
        key = str(item)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _norm(value):
    return "".join(str(value or "").split())


def _items(body):
    if isinstance(body, str):
        return [{"text": body}]
    if isinstance(body, dict):
        body = [body]
    out = []
    for item in body or []:
        if isinstance(item, str):
            out.append({"text": item})
        elif isinstance(item, dict):
            out.append({"text": str(item.get("text", ""))})
    return out


def _arg(argv, name):
    for i, tok in enumerate(argv):
        if tok == name:
            return argv[i + 1] if i + 1 < len(argv) else None
        if tok.startswith(name + "="):
            return tok.split("=", 1)[1]
    return None


def notes_repeat_reason(page):
    if not isinstance(page, dict):
        return None
    notes = _norm(page.get("notes"))
    if not notes:
        return None
    title = _norm(page.get("title"))
    claim = _norm(page.get("claim"))
    body = "".join(_norm(x["text"]) for x in _items(page.get("body", [])))
    if notes == title:
        return "标题"
    if notes == claim:
        return "主张"
    if body and notes == body:
        return "正文"
    page_text = title + claim + body
    if len(notes) >= 6 and notes in page_text:
        return "页面文字"
    if body and body in notes and len(notes) <= len(body) + 12:
        return "正文"
    return None


def plan_notes_errors(plan):
    errors = []
    pages = plan.get("pages") if isinstance(plan, dict) else None
    if not isinstance(pages, list):
        return errors
    for page in pages:
        reason = notes_repeat_reason(page)
        if reason:
            errors.append(f"第 {page.get('page', '?')} 页备注与{reason}重复；备注须写解释、过渡或补充证据")
    return errors


def fact_cover_errors(plan):
    """Every non-title page must cover 'claim' and every body item index."""
    errors = []
    pages = plan.get("pages") if isinstance(plan, dict) else None
    if not isinstance(pages, list):
        return ["plan.pages 不是数组"]
    for page in pages:
        if not isinstance(page, dict):
            continue
        label = f"第 {page.get('page', '?')} 页"
        role = str(page.get("role", "")).strip().lower()
        if role in TITLE_ROLES:
            continue
        items = _items(page.get("body", []))
        checks = page.get("fact_checks")
        if not isinstance(checks, list) or not checks:
            errors.append(f"{label} 缺少 fact_checks，无法覆盖主张与正文要点")
            continue
        required = {"claim"} | set(range(1, len(items) + 1))
        covered = set()
        for idx, check in enumerate(checks, 1):
            if not isinstance(check, dict):
                errors.append(f"{label} 第 {idx} 条 fact_checks 不是对象")
                continue
            covers = check.get("covers")
            if not isinstance(covers, list) or not covers:
                errors.append(f"{label} 第 {idx} 条 fact_checks 缺少 covers")
                continue
            for item in covers:
                if item == "claim":
                    covered.add("claim")
                elif isinstance(item, int) and not isinstance(item, bool):
                    if 1 <= item <= len(items):
                        covered.add(item)
                    else:
                        errors.append(f"{label} 第 {idx} 条 covers 要点序号越界：{item}")
                else:
                    errors.append(f"{label} 第 {idx} 条 covers 只能是 'claim' 或正文序号")
        missing = sorted(required - covered, key=lambda x: (isinstance(x, int), x))
        if missing:
            errors.append(f"{label} fact_checks 未覆盖：{', '.join(str(x) for x in missing)}")
    return errors


def render_meta_errors(render, build, metrics=None):
    errors = []
    if not isinstance(render, dict) or not render:
        return ["缺少 render_record.json，无法核对渲染元数据"]
    for key in ("renderer", "version", "office_version"):
        value = str(render.get(key) or "").strip()
        if value.lower() in BAD_META:
            errors.append(f"render_record.{key} 缺失或为占位值")
    if not isinstance(render.get("font_substitutions"), list):
        errors.append("render_record 缺少 font_substitutions 数组")
    stamp = str(render.get("generated_at") or "").strip()
    if not stamp:
        errors.append("render_record 缺少 generated_at")
    else:
        try:
            datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            errors.append("render_record.generated_at 不是 ISO 时间")
    tsha = str(render.get("template_sha256") or "").strip().lower()
    if not SHA_RE.match(tsha):
        errors.append("render_record.template_sha256 缺失或不是 SHA-256")
    source = None
    if isinstance(build, dict):
        source = build.get("template") or build.get("base_deck")
    actual = None
    if source and Path(str(source)).is_file():
        actual = _sha(source)
        if tsha and SHA_RE.match(tsha) and tsha != actual:
            errors.append("render_record.template_sha256 与构建源模板/起始副本不一致")
    else:
        errors.append("无法定位构建源模板或起始副本，不能核对模板哈希")
    if isinstance(metrics, dict):
        mtsha = str(metrics.get("template_sha256") or "").strip().lower()
        if not SHA_RE.match(mtsha):
            errors.append("metrics.template_sha256 缺失或不是 SHA-256")
        elif actual and mtsha != actual:
            errors.append("metrics.template_sha256 与构建源模板/起始副本不一致")
    return errors


def cmd_validate(argv):
    plan_path = _arg(argv, "--plan")
    out_path = _arg(argv, "--out")
    if not plan_path:
        _die("gatekeeper validate 需要 --plan")
    notes = plan_notes_errors(_load(plan_path))
    covers = fact_cover_errors(_load(plan_path))
    proc = subprocess.run([sys.executable, str(RUN), "validate"] + argv)
    rc = proc.returncode
    if out_path and Path(out_path).is_file():
        result = _load(out_path)
        result["notes_gate"] = {"ok": not notes, "errors": notes}
        result["fact_cover_gate"] = {"ok": not covers, "errors": covers}
        errors = result.get("errors") if isinstance(result.get("errors"), list) else []
        for item in notes + covers:
            if item not in errors:
                errors.append(item)
        result["errors"] = errors
        if notes or covers:
            result["ok"] = False
        _dump(out_path, result)
    for item in notes + covers:
        print("ERROR: " + item, file=sys.stderr)
    return rc or (1 if notes or covers else 0)


def cmd_build(argv):
    plan_path = _arg(argv, "--plan")
    report_path = _arg(argv, "--report")
    if not plan_path:
        _die("gatekeeper build 需要 --plan")
    plan = _load(plan_path)
    notes = plan_notes_errors(plan)
    covers = fact_cover_errors(plan)
    if notes or covers:
        if report_path:
            _dump(report_path, {
                "ok": False, "gate": "notes/fact_cover",
                "notes_gate": {"ok": not notes, "errors": notes},
                "fact_cover_gate": {"ok": not covers, "errors": covers},
                "validation_errors": notes + covers,
            })
        print(json.dumps({"ok": False, "notes_gate": notes, "fact_cover_gate": covers},
                         ensure_ascii=False, indent=2))
        return 1
    return subprocess.run([sys.executable, str(RUN), "build"] + argv).returncode


def _merge_gate(result, field, errors, label):
    result[field] = {"ok": not errors, "errors": errors}
    if not errors:
        return
    blocks = result.get("completion_blockers")
    if not isinstance(blocks, list):
        blocks = []
    for item in [f"{label}：{len(errors)} 项"] + errors:
        if item not in blocks:
            blocks.append(item)
    result["completion_blockers"] = blocks
    if result.get("status") == "complete":
        result["status"] = "partial"
    unc = result.get("uncertainties")
    if not isinstance(unc, list):
        unc = []
    result["uncertainties"] = _dedup(unc + errors)


def _write_guard_failure(result_path, case_path, code, reason):
    """Isolate any previous result so a failed finalize cannot leave a stale complete."""
    import contract_rules
    case = {}
    case_id = "unknown"
    try:
        if case_path:
            case = json.loads(Path(case_path).read_text(encoding="utf-8"))
            if isinstance(case, dict) and str(case.get("case_id") or "").strip():
                case_id = str(case["case_id"])
    except Exception:
        pass
    previous = None
    if result_path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        stale = result_path.with_name(f"{result_path.name}.stale-{stamp}")
        try:
            result_path.replace(stale)
            previous = str(stale.resolve())
        except OSError:
            previous = None
    failure = {
        "schema": "paper-evidence-deck.guard_failure.v1",
        "skill": {"name": "paper-evidence-deck", "version": VERSION},
        "case_id": case_id,
        "status": "failed",
        "completion_blockers": [reason],
        "quarantined_previous_result": previous,
        "finalize_returncode": code,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    contract = case.get('output_contract', {}) if isinstance(case, dict) else {}
    failure['skill']['version'] = '2.5.0'
    required = contract_rules.required_paths(contract)
    missing = []
    failure.update(output_contract=contract, sources=[], changes=[], uncertainties=[reason],
                   contract_required_fields=required, contract_missing_fields=missing)
    for key in required:
        fields = key.split('.')
        obj = failure
        for field in fields[:-1]:
            if not isinstance(obj, dict):
                break
            obj = obj.setdefault(field, {})
        if not isinstance(obj, dict) or fields[-1] not in obj:
            missing.append(key)
            if isinstance(obj, dict):
                obj[fields[-1]] = None  # Explicitly unknown, not a fabricated deliverable.
    _dump(result_path, failure)
    return failure


def cmd_guard(argv):
    out_dir = _arg(argv, "--out-dir")
    if not out_dir:
        _die("gatekeeper guard 需要 --out-dir")
    out_dir_p = Path(out_dir)
    result_path = Path(_arg(argv, "--out") or (out_dir_p / "result.json"))
    proc = subprocess.run([sys.executable, str(EXTRAS), "guard-finalize"] + argv,
                          capture_output=True, text=True)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        code = proc.returncode if proc.returncode > 0 else 1
        _write_guard_failure(
            result_path, _arg(argv, "--case"), code,
            f"finalize 失败（退出码 {code}）；旧结果已隔离，不得视为本次成功",
        )
        print(json.dumps({
            "ok": False, "out": str(result_path.resolve()), "status": "failed",
            "reason": "finalize 失败；旧结果已隔离",
        }, ensure_ascii=False))
        return code
    if not result_path.is_file():
        _write_guard_failure(
            result_path, _arg(argv, "--case"), 1,
            "finalize 未写出 result.json；不得视为成功",
        )
        return 1
    result = _load(result_path)
    plan_path = Path(_arg(argv, "--plan") or (out_dir_p / "deck_plan.json"))
    plan = _load(plan_path) if plan_path.is_file() else {}
    notes = plan_notes_errors(plan)
    covers = fact_cover_errors(plan) if plan else ["缺少计划，无法核对事实覆盖"]
    _merge_gate(result, "notes_gate", notes, "备注重复")
    _merge_gate(result, "fact_cover_gate", covers, "事实覆盖")
    build_p = Path(_arg(argv, "--build-report") or (out_dir_p / "build_report.json"))
    build = _load(build_p) if build_p.is_file() else {}
    render_p = Path(_arg(argv, "--render-record") or (out_dir_p / "render_record.json"))
    render = _load(render_p) if render_p.is_file() else {}
    metrics = result.get("metrics")
    meta = render_meta_errors(render, build, metrics if isinstance(metrics, dict) else None)
    _merge_gate(result, "render_meta_gate", meta, "渲染元数据")
    if result.get("completion_blockers") and result.get("status") == "complete":
        result["status"] = "partial"
    if "pptx" not in (result.get("artifacts") or {}):
        result["status"] = "failed"
    _dump(result_path, result)
    print(json.dumps({
        "ok": result.get("status") != "failed",
        "out": str(result_path.resolve()),
        "status": result.get("status"),
        "notes_errors": len(notes),
        "fact_cover_errors": len(covers),
        "render_meta_errors": len(meta),
    }, ensure_ascii=False))
    return 1 if result.get("status") == "failed" else 0


def main():
    if len(sys.argv) < 2:
        _die("用法：gatekeeper.py {validate|build|guard} [args...]")
    command, rest = sys.argv[1], sys.argv[2:]
    if command == "validate":
        return cmd_validate(rest)
    if command == "build":
        return cmd_build(rest)
    if command == "guard":
        return cmd_guard(rest)
    _die(f"未知子命令：{command}")


if __name__ == "__main__":
    sys.exit(main())
