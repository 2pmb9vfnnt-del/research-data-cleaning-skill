#!/usr/bin/env python3
"""Provenance, checkpoint, fact-check and contract guards for paper-evidence-deck."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

BUDGET_SEC = 900
BUDGET_REQ = 64
META = {
    "description", "note", "notes", "schema", "version", "_comment",
    "type", "title", "format", "enum", "items", "minimum", "maximum",
}
STAGE_RESUME = {
    "pre_extract": "盘点模板与输入；随后从原始 PDF 提取文本、图注与图像，先写 evidence_ledger.json。",
    "post_ledger": "基于账本写 deck_plan.json；运行 validate；改造起始文件时先 inventory/prepare。",
    "post_plan": "运行 build，再运行 audit；保留 build/audit 报告和哈希。",
    "post_build": "导出 PDF、逐页 PNG，写 render_record.json。",
    "post_render": "运行 guard-finalize，核对 result.json、合同字段、图像绑定、事实回查和状态。",
    "interrupted": "保留已完成项；按 missing/pending 继续；不得把未执行步骤写成成功。",
}


def _die(message):
    raise SystemExit(f"ERROR: {message}")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load(path):
    p = Path(path)
    if not p.is_file():
        _die(f"文件不存在：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        _die(f"JSON 读取失败：{p}: {exc}")


def _write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


def _dedup(items):
    out, seen = [], set()
    for item in items:
        key = str(item)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _norm(value):
    return re.sub(r"\s+", "", str(value or "")).lower()


def _linked(a, b):
    na, nb = _norm(a), _norm(b)
    return bool(na and nb and (na in nb or nb in na))


def _locator_pages(locator):
    pages = set()
    pattern = re.compile(r"(?:pp?\.?|pages?|第)\s*(\d+)(?:\s*[-–—]\s*(\d+))?", re.I)
    for match in pattern.finditer(str(locator or "")):
        lo = int(match.group(1))
        hi = int(match.group(2)) if match.group(2) else lo
        if lo > 0 and hi >= lo:
            pages.update(range(lo, hi + 1))
    return pages


def _same_source(a, b):
    if not a or not b:
        return False
    pa, pb = Path(str(a)), Path(str(b))
    if pa.name == pb.name:
        return True
    try:
        return pa.resolve() == pb.resolve()
    except OSError:
        return False


def check_provenance(plan, plan_path, out_dir=None, ledger=None):
    errors = []
    pages = plan.get("pages") if isinstance(plan, dict) else None
    if not isinstance(pages, list):
        return ["plan.pages 不是数组"]
    records = ledger.get("evidence") if isinstance(ledger, dict) and isinstance(ledger.get("evidence"), list) else []
    by_id = {str(ev.get("id")): ev for ev in records if isinstance(ev, dict) and ev.get("id")}
    if isinstance(ledger, dict) and isinstance(plan, dict):
        if plan.get("case_id") and ledger.get("case_id") and str(plan["case_id"]) != str(ledger["case_id"]):
            errors.append("plan 与 evidence ledger 的 case_id 不一致")
    for page in pages:
        if not isinstance(page, dict):
            continue
        img = page.get("image")
        if not img:
            continue
        label = f"第 {page.get('page', '?')} 页"
        if not isinstance(img, dict):
            errors.append(f"{label} image 不是对象")
            continue
        caption = str(img.get("caption", "")).strip()
        if not caption:
            errors.append(f"{label} image.caption 为空")
        prov = _load_prov(img.get("provenance"), plan_path)
        if not isinstance(prov, dict):
            errors.append(f"{label} image.provenance 缺失或不可读")
            continue
        for key in ("source_file", "caption", "method", "image_sha256", "region_norm", "evidence_id"):
            if key not in prov or prov.get(key) in (None, "", []):
                errors.append(f"{label} provenance 缺字段 {key}")
        try:
            page_no = int(prov.get("page", 0))
        except Exception:
            page_no = 0
        if page_no < 1:
            errors.append(f"{label} provenance.page 非正整数")
        reg = prov.get("region_norm")
        if not (isinstance(reg, list) and len(reg) == 4 and all(isinstance(x, (int, float)) and 0 <= float(x) <= 1 for x in reg)):
            errors.append(f"{label} provenance.region_norm 需为四个 0-1 数值")
        eid = str(img.get("evidence") or "").strip()
        refs = page.get("evidence", [])
        if isinstance(refs, str):
            refs = [refs]
        refset = {str(x) for x in refs or []}
        if not eid:
            errors.append(f"{label} image.evidence 必须给出单一证据编号")
        else:
            if eid not in refset:
                errors.append(f"{label} image.evidence={eid} 未纳入本页 evidence")
            if str(prov.get("evidence_id") or "").strip() != eid:
                errors.append(f"{label} provenance.evidence_id 与 image.evidence 不一致")
            ev = by_id.get(eid)
            if not isinstance(ev, dict):
                errors.append(f"{label} 账本缺少图像证据 {eid}")
            else:
                if not _same_source(prov.get("source_file"), ev.get("source_file")):
                    errors.append(f"{label} 图像来源文件与账本 {eid} 不一致")
                loc_pages = _locator_pages(ev.get("locator"))
                if not loc_pages:
                    errors.append(f"{label} 账本 {eid} 的 locator 未给出物理页")
                elif page_no and page_no not in loc_pages:
                    errors.append(f"{label} 图像物理页 {page_no} 不在账本 {eid} 的 locator 页码范围 {sorted(loc_pages)} 内")
                if not _linked(prov.get("caption"), caption):
                    errors.append(f"{label} 计划图注与 provenance 图注不一致")
                if not _linked(prov.get("caption"), ev.get("quote")):
                    errors.append(f"{label} provenance 图注与账本 {eid} 的 quote 不一致")
        raw_path = img.get("path")
        if not raw_path:
            errors.append(f"{label} image.path 为空")
            continue
        asset = _resolve_asset(raw_path, plan_path, out_dir)
        if not asset.is_file():
            errors.append(f"{label} 图像文件不存在：{raw_path}")
        elif _sha(asset) != prov.get("image_sha256"):
            errors.append(f"{label} 图像 SHA-256 与 provenance 不一致")
    return errors


def check_fact_checks(plan):
    errors = []
    pages = plan.get("pages") if isinstance(plan, dict) else None
    if not isinstance(pages, list) or not pages:
        return ["plan.pages 不是非空数组，无法核对 fact_checks"]
    for page in pages:
        if not isinstance(page, dict):
            continue
        label = f"第 {page.get('page', '?')} 页"
        checks = page.get("fact_checks")
        if checks is None:
            checks = []
        if not isinstance(checks, list):
            errors.append(f"{label} fact_checks 必须是数组")
            continue
        if str(page.get("role", "")).lower() in {"result", "conclusion"} and not checks:
            errors.append(f"{label} 结果/结论页缺少 fact_checks")
        for idx, check in enumerate(checks, 1):
            if not isinstance(check, dict):
                errors.append(f"{label} 第 {idx} 条 fact_checks 不是对象")
                continue
            status = str(check.get("status", "")).strip()
            result = str(check.get("result", "")).strip()
            if status not in {"verified", "unresolved", "failed", "not_checked"}:
                errors.append(f"{label} 第 {idx} 条 fact_checks 缺少合法 status")
            elif status != "verified":
                errors.append(f"{label} 第 {idx} 条 fact_checks 未完成：status={status}")
            if not result:
                errors.append(f"{label} 第 {idx} 条 fact_checks 缺少实际 result")
    return errors


def cmd_figure(a):
    try:
        from PIL import Image
    except ImportError:
        _die("figure 需要 Pillow：python3 -m pip install 'Pillow>=9'")
    src = Path(a.page_image)
    if not src.is_file():
        _die(f"整页图像不存在：{src}")
    source = Path(a.source)
    if not source.is_file():
        _die(f"来源文件不存在：{source}")
    caption = str(a.caption or "").strip()
    if not caption:
        _die("figure 需要非空 caption")
    eid = str(a.evidence_id or "").strip()
    if not eid:
        _die("figure 需要非空 --evidence-id")
    page = int(a.page)
    if page < 1:
        _die("--page 必须是正整数")
    try:
        vals = [float(x) for x in str(a.bbox).split(",")]
    except Exception:
        _die("--bbox 需为 x0,y0,x1,y1 四个 0-1 数值")
    if len(vals) != 4 or any(x < 0 or x > 1 for x in vals):
        _die("--bbox 需为四个 0-1 数值")
    x0, y0, x1, y1 = vals
    if x1 <= x0 or y1 <= y0:
        _die("--bbox 需满足 x1>x0 且 y1>y0")
    try:
        im = Image.open(src)
        im.load()
    except Exception as exc:
        _die(f"无法读取整页图像：{exc}")
    w, h = im.size
    box = (round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))
    if box[2] <= box[0] or box[3] <= box[1]:
        _die("裁剪区域像素尺寸无效")
    out_img = Path(a.out_image)
    if out_img.resolve() == src.resolve():
        _die("--out-image 不得覆盖整页图像")
    out_img.parent.mkdir(parents=True, exist_ok=True)
    try:
        im.crop(box).save(out_img, "PNG")
    except Exception as exc:
        _die(f"图像裁剪或保存失败：{exc}")
    rec = {
        "schema": "paper-evidence-deck.figure_provenance.v1",
        "source_file": str(source.resolve()),
        "page": page,
        "evidence_id": eid,
        "region_norm": vals,
        "method": "full_page" if vals == [0.0, 0.0, 1.0, 1.0] else "crop_from_rendered_page",
        "caption": caption,
        "page_image": str(src.resolve()),
        "page_image_sha256": _sha(src),
        "image_sha256": _sha(out_img),
        "width": box[2] - box[0],
        "height": box[3] - box[1],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _write_json(a.out_json, rec)
    print(json.dumps({
        "ok": True, "image": str(out_img.resolve()),
        "provenance": str(Path(a.out_json).resolve()),
        "image_sha256": rec["image_sha256"], "evidence_id": eid,
    }, ensure_ascii=False))
    return 0


def cmd_checkpoint(a):
    if a.elapsed_sec is not None and a.elapsed_sec < 0:
        _die("--elapsed-sec 不得为负")
    if a.requests_used is not None and a.requests_used < 0:
        _die("--requests-used 不得为负")
    warnings = []
    if a.elapsed_sec is not None and a.elapsed_sec > BUDGET_SEC:
        warnings.append(f"elapsed_sec 超过预算 {BUDGET_SEC}s")
    if a.requests_used is not None and a.requests_used > BUDGET_REQ:
        warnings.append(f"requests_used 超过预算 {BUDGET_REQ}")
    artifacts, missing = [], []
    for raw in a.artifact:
        p = Path(raw)
        if p.is_file():
            artifacts.append({"path": str(p.resolve()), "sha256": _sha(p)})
        else:
            missing.append({"path": str(p), "reason": "not found"})
    for raw in a.pending:
        missing.append({"path": str(raw), "reason": "pending"})
    rec = {
        "schema": "paper-evidence-deck.progress.v1",
        "stage": a.stage,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "budget": {"sec": BUDGET_SEC, "model_requests": BUDGET_REQ},
        "elapsed_sec": a.elapsed_sec,
        "requests_used": a.requests_used,
        "remaining_sec": None if a.elapsed_sec is None else max(0.0, BUDGET_SEC - a.elapsed_sec),
        "remaining_requests": None if a.requests_used is None else max(0, BUDGET_REQ - a.requests_used),
        "artifacts": artifacts,
        "missing": missing,
        "warnings": warnings,
        "resume": STAGE_RESUME[a.stage],
    }
    out = Path(a.out) if a.out else Path(a.work_dir) / "progress.json"
    _write_json(out, rec)
    print(json.dumps({
        "ok": True, "out": str(out.resolve()), "stage": a.stage,
        "artifacts": len(artifacts), "missing": len(missing),
    }, ensure_ascii=False))
    return 0


def _load_prov(raw, plan_path):
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = Path(plan_path).resolve().parent / p
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _resolve_asset(raw, plan_path, out_dir=None):
    p = Path(str(raw))
    if p.is_absolute():
        return p
    cands = [Path(plan_path).resolve().parent / p]
    if out_dir:
        cands.append(Path(out_dir).resolve() / p)
    cands.extend([Path("/app/work") / p, Path("/app/output") / p])
    for cand in cands:
        if cand.is_file():
            return cand
    return cands[0]


def cmd_provenance(a):
    plan_path = Path(a.plan)
    if not plan_path.is_file():
        _die(f"计划不存在：{plan_path}")
    ledger_path = Path(a.ledger)
    if not ledger_path.is_file():
        _die(f"账本不存在：{ledger_path}")
    errors = check_provenance(_load(plan_path), plan_path, ledger=_load(ledger_path))
    res = {"ok": not errors, "errors": errors, "plan": str(plan_path.resolve()), "ledger": str(ledger_path.resolve())}
    if a.out:
        _write_json(a.out, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


def _contract_paths(contract):
    out = []

    def add(path):
        path = str(path).strip(".")
        if path and path not in out:
            out.append(path)

    def walk(node, prefix=""):
        if isinstance(node, str):
            add(f"{prefix}.{node}" if prefix else node)
            return
        if isinstance(node, list):
            for item in node:
                walk(item, prefix)
            return
        if not isinstance(node, dict):
            return
        name = node.get("name") or node.get("field")
        base = prefix
        if isinstance(name, str) and name.strip():
            base = f"{prefix}.{name.strip()}" if prefix else name.strip()
            add(base)
        for key, value in node.items():
            if key in META or key in ("name", "field"):
                continue
            if key in ("required", "required_fields"):
                walk(value, base)
            elif key in ("fields", "properties"):
                if isinstance(value, dict):
                    for fkey, fval in value.items():
                        if fkey in META:
                            continue
                        path = f"{base}.{fkey}" if base else fkey
                        add(path)
                        if isinstance(fval, (dict, list)):
                            walk(fval, path)
                else:
                    walk(value, base)
            else:
                path = f"{base}.{key}" if base else key
                add(path)
                if isinstance(value, (dict, list)):
                    walk(value, path)

    walk(contract, "")
    return out


def _lookup(obj, path):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _present(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return True


def _arg(argv, name):
    for i, tok in enumerate(argv):
        if tok == name:
            return argv[i + 1] if i + 1 < len(argv) else None
        if tok.startswith(name + "="):
            return tok.split("=", 1)[1]
    return None


def cmd_guard(argv):
    case_arg = _arg(argv, "--case")
    out_dir_arg = _arg(argv, "--out-dir")
    if not case_arg or not out_dir_arg:
        _die("guard-finalize 需要 --case 和 --out-dir")
    run_py = Path(__file__).resolve().with_name("run.py")
    if not run_py.is_file():
        _die(f"未找到 run.py：{run_py}")
    proc = subprocess.run([sys.executable, str(run_py), "finalize"] + argv, capture_output=True, text=True)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return proc.returncode
    out_dir = Path(out_dir_arg)
    result_path = Path(_arg(argv, "--out") or (out_dir / "result.json"))
    if not result_path.is_file():
        _die(f"finalize 未写出结果：{result_path}")
    result = _load(result_path)
    case = _load(case_arg)
    required = _contract_paths(case.get("output_contract"))
    missing = [p for p in required if not _present(_lookup(result, p))]
    old_missing = result.get("contract_missing_fields") if isinstance(result.get("contract_missing_fields"), list) else []
    all_missing = _dedup(list(old_missing) + missing)
    blockers = list(result.get("completion_blockers") or [])

    def block(msg):
        if msg not in blockers:
            blockers.append(msg)

    if all_missing:
        block("合同字段缺失或为空：" + ", ".join(all_missing))
    conflicts = result.get("contract_conflicts") if isinstance(result.get("contract_conflicts"), list) else []
    if conflicts:
        block("合同字段冲突：" + ", ".join(str(x) for x in conflicts))

    plan_path = Path(_arg(argv, "--plan") or (out_dir / "deck_plan.json"))
    ledger_path = Path(_arg(argv, "--ledger") or (out_dir / "evidence_ledger.json"))
    plan = _load(plan_path) if plan_path.is_file() else {}
    ledger = _load(ledger_path) if ledger_path.is_file() else {}
    if plan_path.is_file():
        prov_errors = check_provenance(plan, plan_path, out_dir, ledger)
        fact_errors = check_fact_checks(plan)
    else:
        prov_errors = ["缺少 deck_plan.json，无法核对图像绑定"]
        fact_errors = ["缺少 deck_plan.json，无法核对事实回查"]
    if not ledger_path.is_file() and plan:
        prov_errors.append("缺少 evidence_ledger.json，无法核对图像绑定")
    result["provenance_errors"] = prov_errors
    result["fact_check_gate"] = {"ok": not fact_errors, "errors": fact_errors}
    if prov_errors:
        block(f"图像绑定未通过：{len(prov_errors)} 项")
    if fact_errors:
        block(f"事实回查未完成：{len(fact_errors)} 项")
    result["contract_required_fields"] = _dedup(list(result.get("contract_required_fields") or []) + required)
    result["contract_missing_fields"] = all_missing
    result["completion_blockers"] = _dedup(blockers)
    unc = result.get("uncertainties") if isinstance(result.get("uncertainties"), list) else []
    result["uncertainties"] = _dedup(unc + result["completion_blockers"])
    status = result.get("status") if result.get("status") in {"complete", "partial", "failed"} else "partial"
    if result["completion_blockers"] and status == "complete":
        status = "partial"
    if "pptx" not in (result.get("artifacts") or {}):
        status = "failed"
    result["status"] = status
    _write_json(result_path, result)
    print(json.dumps({
        "ok": status != "failed", "out": str(result_path.resolve()), "status": status,
        "missing_contract_fields": all_missing,
        "provenance_errors": len(prov_errors), "fact_check_errors": len(fact_errors),
    }, ensure_ascii=False))
    return 0 if status != "failed" else 1


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "guard-finalize":
        return cmd_guard(sys.argv[2:])
    parser = argparse.ArgumentParser(description="paper-evidence-deck auxiliary tools")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("figure")
    p.add_argument("--page-image", required=True)
    p.add_argument("--page", type=int, required=True)
    p.add_argument("--bbox", default="0,0,1,1")
    p.add_argument("--source", required=True)
    p.add_argument("--evidence-id", required=True)
    p.add_argument("--caption", required=True)
    p.add_argument("--out-image", required=True)
    p.add_argument("--out-json", required=True)
    p.set_defaults(func=cmd_figure)

    p = sub.add_parser("checkpoint")
    p.add_argument("--stage", required=True, choices=["pre_extract", "post_ledger", "post_plan", "post_build", "post_render", "interrupted"])
    p.add_argument("--work-dir", default="/app/work")
    p.add_argument("--out")
    p.add_argument("--artifact", action="append", default=[])
    p.add_argument("--pending", action="append", default=[])
    p.add_argument("--elapsed-sec", type=float)
    p.add_argument("--requests-used", type=int)
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("provenance-check")
    p.add_argument("--plan", required=True)
    p.add_argument("--ledger", required=True)
    p.add_argument("--out")
    p.set_defaults(func=cmd_provenance)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
