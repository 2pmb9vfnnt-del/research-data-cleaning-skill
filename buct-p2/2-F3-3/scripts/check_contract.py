#!/usr/bin/env python3
"""Validate result.json, source mappings and task-coverage links."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SOURCES = {
    "case_meta", "plan", "runtime", "artifact", "artifacts", "manual",
    "derived", "input", "run_metadata", "task", "evidence",
}


def _load_spec(obj):
    if isinstance(obj, list) and all(isinstance(x, str) for x in obj):
        return list(obj), {}
    if isinstance(obj, dict):
        for key in ("required_fields", "fields", "required"):
            if key in obj and isinstance(obj[key], list):
                src = obj.get("field_sources")
                return [str(x) for x in obj[key]], src if isinstance(src, dict) else {}
        if "output_contract" in obj:
            req, src = _load_spec(obj["output_contract"])
            if req is not None:
                top = obj.get("field_sources")
                return req, top if isinstance(top, dict) else src
    return None, {}


def _get(obj, dotted):
    cur = obj
    for part in str(dotted).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def _parse_source(spec, ev_ids):
    analyses, source, err = [], None, None
    if isinstance(spec, str):
        if spec in ev_ids:
            analyses = [spec]
        else:
            source = spec
    elif isinstance(spec, list):
        analyses = [str(x) for x in spec]
    elif isinstance(spec, dict):
        a = spec.get("analyses", [])
        if isinstance(a, str):
            a = [a]
        if not isinstance(a, list):
            err = "analyses 必须是数组或字符串"
        else:
            analyses = [str(x) for x in a]
        s = spec.get("source")
        if s is not None:
            source = str(s)
    else:
        err = "来源映射必须是字符串、数组或对象"
    if err is None and not analyses and not source:
        err = "来源映射为空"
    if source is not None and source not in SOURCES:
        err = f"未知来源标签: {source}"
    return analyses, source, err


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default="/app/output/result.json")
    ap.add_argument("--fields")
    ap.add_argument("--contract", default="/input/case.json")
    ap.add_argument("--evidence")
    ap.add_argument("--out", default="/app/output/contract_check.json")
    args = ap.parse_args()
    report = {
        "status": "passed",
        "missing_fields": [],
        "null_fields": [],
        "unmapped_fields": [],
        "coverage": {
            "task_coverage_declared": False,
            "task_steps": 0,
            "referenced_analyses": [],
            "field_mappings": {},
            "errors": [],
            "warnings": [],
        },
        "errors": [],
    }
    result = None
    try:
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("result.json 顶层必须是对象")
    except Exception as exc:
        report["status"] = "failed"
        report["errors"].append(f"无法读取 result.json: {exc}")

    required, sources = None, {}
    if not report["errors"]:
        try:
            src = json.loads(Path(args.fields or args.contract).read_text(encoding="utf-8"))
            required, sources = _load_spec(src)
        except Exception as exc:
            report["errors"].append(f"无法读取合同字段来源: {exc}")
    if required is None and not report["errors"]:
        report["status"] = "failed"
        report["errors"].append("未能从合同提取字段列表；请用 --fields 提供 required_fields。")

    if not report["errors"]:
        for p in required:
            ok, val = _get(result, p)
            if not ok:
                report["missing_fields"].append(p)
            elif val is None:
                report["null_fields"].append(p)
        cid = result.get("case_id")
        st = result.get("status")
        if not isinstance(cid, str) or not cid.strip():
            report["errors"].append("case_id 缺失或为空")
        if st not in ("completed", "partial", "failed"):
            report["errors"].append("status 必须是 completed、partial 或 failed")

    ev = None
    ev_ids = []
    declared = False
    refs = set()
    if args.evidence:
        try:
            ev = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
            if not isinstance(ev, dict):
                raise ValueError("证据包顶层必须是对象")
            ev_ids = [str(a.get("id")) for a in ev.get("analyses", [])
                      if isinstance(a, dict) and a.get("id") is not None]
            plan = ev.get("plan") if isinstance(ev.get("plan"), dict) else {}
            tc = plan.get("task_coverage")
            if isinstance(tc, list) and tc:
                declared = True
                for item in tc:
                    if isinstance(item, dict):
                        refs.update(str(x) for x in (item.get("analyses") or []))
                report["coverage"]["task_steps"] = len(tc)
                invalid = sorted(refs - set(ev_ids))
                if invalid:
                    report["coverage"]["errors"].append(
                        "task_coverage 引用不存在的分析: " + ", ".join(invalid))
            else:
                report["coverage"]["warnings"].append(
                    "证据包未声明 task_coverage，无法核验任务步骤到分析项的覆盖。")
        except Exception as exc:
            report["errors"].append(f"无法读取证据包: {exc}")
    else:
        report["coverage"]["warnings"].append("未提供证据包，字段来源中的分析无法核验。")

    if ev is not None:
        cid = result.get("case_id") if isinstance(result, dict) else None
        st = result.get("status") if isinstance(result, dict) else None
        if ev.get("case_id") and cid and str(ev["case_id"]) != str(cid):
            report["errors"].append("result.json 与证据包的 case_id 不一致")
        if st == "completed" and ev.get("status") in ("partial", "failed"):
            report["errors"].append("证据包非 completed，最终结果不得标为 completed")

    if required is not None and not report["errors"]:
        for p in required:
            if p not in sources:
                report["unmapped_fields"].append(p)
                continue
            analyses, source, err = _parse_source(sources[p], ev_ids)
            if err:
                report["coverage"]["errors"].append(f"{p}: {err}")
                continue
            report["coverage"]["field_mappings"][p] = {
                "analyses": analyses, "source": source,
            }
            if analyses and ev is None:
                report["coverage"]["warnings"].append(f"{p}: 无证据包，无法核验分析引用。")
                continue
            for aid in analyses:
                if aid not in ev_ids:
                    report["coverage"]["errors"].append(
                        f"{p}: 引用的分析 {aid} 不存在于证据包。")
                elif declared and aid not in refs:
                    report["coverage"]["errors"].append(
                        f"{p}: 分析 {aid} 未被任何 task_coverage 步骤覆盖。")

    report["coverage"]["task_coverage_declared"] = declared
    report["coverage"]["referenced_analyses"] = sorted(refs)
    if (report["missing_fields"] or report["errors"]
            or report["coverage"]["errors"]):
        report["status"] = "failed"
    elif (report["null_fields"] or report["unmapped_fields"]
          or report["coverage"]["warnings"]):
        report["status"] = "warning"
    try:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    except Exception:
        pass
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] in ("passed", "warning") else 1


if __name__ == "__main__":
    sys.exit(main())
