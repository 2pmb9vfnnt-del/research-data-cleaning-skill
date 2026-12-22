#!/usr/bin/env python3
import argparse, hashlib, json, re
from pathlib import Path

ALLOWED_FIGURE_KEYS = {
    "id", "type", "source", "x", "y", "group", "fields", "filters", "missing", "order",
    "x_scale", "y_scale", "x_label", "y_label", "title", "bins", "line_order",
    "show_points", "stat", "error", "method"
}
KINDS = {"data", "figure", "statistic", "export", "contract", "text", "other"}
STATUSES = {"covered", "unsupported", "not_applicable"}
REPEAT_VALUES = {"none", "present", "unknown"}
INDEPENDENCE_VALUES = {"assumed", "not_assumed", "unknown"}
VISUAL_KEYS = {"text_not_clipped", "cjk_glyphs", "legend_ticks", "special_symbols",
               "grayscale", "panel_bounds", "group_texture_or_marker"}


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def nonempty(v):
    return isinstance(v, str) and bool(v.strip())


def dedupe(vals):
    return list(dict.fromkeys(vals))


def extract_contract_fields(obj):
    if isinstance(obj, list):
        return dedupe(str(x) for x in obj if isinstance(x, str) and x.strip())
    if not isinstance(obj, dict):
        return []
    names = []
    req = obj.get("required")
    if isinstance(req, list):
        names += [str(x) for x in req if isinstance(x, str) and x.strip()]
    props = obj.get("properties")
    if isinstance(props, dict):
        names += list(props.keys())
    fields = obj.get("fields")
    if isinstance(fields, dict):
        names += list(fields.keys())
    elif isinstance(fields, list):
        for item in fields:
            if isinstance(item, str) and item.strip():
                names.append(item)
            elif isinstance(item, dict):
                for key in ("name", "id", "field", "key"):
                    if nonempty(item.get(key)):
                        names.append(item[key])
                        break
    if not names and "output_contract" in obj:
        names = extract_contract_fields(obj["output_contract"])
    if not names:
        skip = {"$schema", "$id", "title", "description", "type", "required",
                "properties", "fields", "output_contract"}
        names = [key for key in obj.keys() if key not in skip]
    return dedupe(str(x) for x in names)


def contract_covers(path, field):
    return path == field or path.startswith(field + ".") or path.startswith(field + "[")


def has_field(obj, path):
    if isinstance(obj, dict) and path in obj:
        return True
    cur = obj
    for part in re.split(r"\.", path):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False
    return True


def check_design(design, spec, errors):
    if not isinstance(design, dict):
        errors.append("figure_spec.json 必须包含 design 对象")
        return
    if not nonempty(design.get("observational_unit")):
        errors.append("design.observational_unit 必须写明观测单位")
    if design.get("repeated_measure") not in REPEAT_VALUES:
        errors.append("design.repeated_measure 必须为 none/present/unknown")
    if design.get("independence") not in INDEPENDENCE_VALUES:
        errors.append("design.independence 必须为 assumed/not_assumed/unknown")
    if design.get("inference") != "descriptive_only":
        errors.append("当前实现只支持 descriptive_only；推断统计要求应标为 unsupported 或另行实现")
    restricted = design.get("repeated_measure") != "none" or design.get("independence") != "assumed"
    if restricted:
        for fig in spec.get("figures", []):
            if fig.get("type") == "bar" and fig.get("error") == "ci95":
                errors.append("设计未允许独立样本95%区间时，图 %s 不得使用 ci95" % fig.get("id"))
    pol = spec.get("policy")
    if not isinstance(pol, dict):
        errors.append("figure_spec.policy 必须是对象")
    elif not isinstance(pol.get("min_n", 3), int) or pol.get("min_n", 3) < 1:
        errors.append("policy.min_n 必须为正整数")


def check_figures(spec, errors):
    raw = spec.get("figures")
    if not isinstance(raw, list) or not raw:
        errors.append("figure_spec.figures 必须是非空数组")
        return {}, set()
    ids, by_id, sources, fields = set(), {}, spec.get("sources", {}), spec.get("fields", {})
    for fig in raw:
        if not isinstance(fig, dict):
            errors.append("figures 中存在非对象项")
            continue
        fid, kind = fig.get("id"), fig.get("type")
        if not nonempty(fid) or not re.fullmatch(r"[A-Za-z0-9_-]+", str(fid)):
            errors.append("图 id 必须匹配 [A-Za-z0-9_-]+")
            continue
        if fid in ids:
            errors.append("图 id 重复: " + str(fid))
        ids.add(fid)
        by_id[fid] = fig
        unk = set(fig) - ALLOWED_FIGURE_KEYS
        if unk:
            errors.append(str(fid) + " 存在未实现图字段: " + ", ".join(sorted(unk)))
        if kind not in {"scatter", "line", "histogram", "box", "bar", "heatmap"}:
            errors.append(str(fid) + " 图型无效")
        if fig.get("source") not in sources:
            errors.append(str(fid) + " 引用了不存在的源")
        need = {"scatter": ("x", "y"), "line": ("x", "y"), "histogram": ("x", "bins"),
                "box": ("x", "y"), "bar": ("x", "y")}.get(kind, ())
        for key in need:
            if key not in fig:
                errors.append(str(fid) + " 缺少字段: " + key)
        if kind == "heatmap":
            names = fig.get("fields")
            if not isinstance(names, list) or len(names) < 2 or len(set(names)) != len(names):
                errors.append(str(fid) + " 热图需要至少两个不同字段")
        for key in ("x", "y", "group"):
            if fig.get(key) and fig[key] not in fields:
                errors.append(str(fid) + " 引用了未声明字段: " + str(fig[key]))
        if kind == "bar":
            if fig.get("stat", "mean") not in {"mean", "raw"}:
                errors.append(str(fid) + " 的 stat 只能为 mean/raw")
            if fig.get("error", "none") not in {"none", "sd", "sem", "ci95"}:
                errors.append(str(fid) + " 的 error 无效")
            if fig.get("stat", "mean") == "raw" and (fig.get("error", "none") != "none" or fig.get("group")):
                errors.append(str(fid) + " 的 raw 柱不得声明误差线或 group")
        elif "stat" in fig or "error" in fig:
            errors.append(str(fid) + " 非柱状图不得声明 stat/error")
    return by_id, ids


def read_audit(path, spec_path, case_id, errors):
    info = {"status": "not_provided", "figures": [], "png_files": [],
            "audit_sha256": None, "frozen_spec_sha256": None}
    if not path:
        return info
    try:
        info["audit_sha256"] = sha256(path)
        audit = load_json(path)
    except Exception as exc:
        errors.append("无法读取 audit.json: " + str(exc))
        info["status"] = "invalid"
        return info
    if not isinstance(audit, dict):
        errors.append("audit.json 必须是JSON对象")
        info["status"] = "invalid"
        return info
    audit_ok = not audit.get("errors")
    info["frozen_spec_sha256"] = audit.get("frozen_spec_sha256")
    if audit.get("case_id") != case_id:
        errors.append("audit.json 的 case_id 与计划不一致")
        audit_ok = False
    try:
        if audit.get("frozen_spec_sha256") != sha256(spec_path):
            errors.append("audit.json 的冻结工单哈希与当前工单不一致")
            audit_ok = False
    except Exception as exc:
        errors.append("无法核对冻结工单哈希: " + str(exc))
        audit_ok = False
    if audit.get("errors"):
        errs = audit.get("errors")
        n = len(errs) if isinstance(errs, list) else "非数组"
        errors.append("渲染期审计仍有错误: %s 条" % n)
        audit_ok = False
    figs = audit.get("figures")
    if not isinstance(figs, list):
        errors.append("audit.json.figures 必须是数组")
        figs = []
        audit_ok = False
    root = Path(path).resolve().parent
    ids = []
    for item in figs:
        if not isinstance(item, dict):
            errors.append("audit.json.figures 存在非对象项")
            audit_ok = False
            continue
        fid = item.get("id")
        ids.append(fid)
        arts = item.get("artifacts")
        png = arts.get("png") if isinstance(arts, dict) else None
        rel = png.get("path") if isinstance(png, dict) else None
        if not nonempty(rel):
            errors.append("图 %s 的审计记录缺少PNG路径" % fid)
            audit_ok = False
            continue
        fp = (root / rel).resolve()
        if not fp.is_file():
            errors.append("图 %s 的PNG不存在: %s" % (fid, rel))
            audit_ok = False
        info["png_files"].append(Path(rel).as_posix())
    if len(ids) != len(set(ids)):
        errors.append("audit.json.figures 存在重复图 id")
        audit_ok = False
    spec = load_json(spec_path)
    spec_ids = [f.get("id") for f in spec.get("figures", []) if isinstance(f, dict)]
    if set(ids) != set(spec_ids):
        errors.append("审计图集与工单图集不一致: 缺少=%s 多出=%s" % (
            sorted(set(spec_ids) - set(ids)), sorted(set(ids) - set(spec_ids))))
        audit_ok = False
    info["figures"] = ids
    info["status"] = "passed" if audit_ok else "failed"
    return info


def norm_path(value, root):
    p = Path(str(value))
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root).as_posix()
        except ValueError:
            return p.as_posix()
    s = p.as_posix()
    while s.startswith("./"):
        s = s[2:]
    return s


def check_visual(path, expected_pngs, root, errors):
    if not path:
        return {"status": "not_performed", "reason": "未提供 visual_review.json"}
    try:
        visual = load_json(path)
    except Exception as exc:
        errors.append("无法读取目视记录: " + str(exc))
        return {"status": "not_performed", "error": str(exc)}
    if not isinstance(visual, dict):
        errors.append("visual_review.json 必须是JSON对象")
        return {"status": "not_performed"}
    status = visual.get("status")
    if status not in {"not_performed", "passed", "failed", "partial"}:
        errors.append("visual_review.status 必须为 not_performed/passed/failed/partial")
    if status == "passed":
        checks = visual.get("checks")
        if not isinstance(checks, dict) or not checks:
            errors.append("visual_review.status=passed 需要非空 checks")
        else:
            missing = sorted(VISUAL_KEYS - set(checks))
            if missing:
                errors.append("visual_review 缺少检查项: " + ", ".join(missing))
            failed = [k for k, v in checks.items() if v is not True]
            if failed:
                errors.append("visual_review 仍有未通过项: " + ", ".join(failed))
        reviewed = visual.get("reviewed_files")
        if not isinstance(reviewed, list) or not reviewed:
            errors.append("visual_review.status=passed 需要 reviewed_files")
        else:
            reviewed_set = {norm_path(x, root) for x in reviewed}
            missing_png = sorted(set(expected_pngs) - reviewed_set)
            if missing_png:
                errors.append("visual_review 未覆盖全部审计PNG: " + ", ".join(missing_png))
    elif status in {"failed", "partial"} and not nonempty(visual.get("notes")):
        errors.append("visual_review 为 failed/partial 时必须写 notes")
    return visual


def check_machine(path, errors, audit_info):
    if not path:
        return {"status": "not_provided"}
    try:
        obj = load_json(path)
    except Exception as exc:
        errors.append("无法读取机器审计: " + str(exc))
        return {"status": "invalid", "error": str(exc)}
    if not isinstance(obj, dict):
        errors.append("机器审计必须是JSON对象")
        return {"status": "invalid"}
    status = obj.get("status")
    if status != "passed":
        errors.append("机器审计未通过: " + str(status))
    if obj.get("errors"):
        errors.append("机器审计仍有错误")
    exp_a = audit_info.get("audit_sha256") if isinstance(audit_info, dict) else None
    exp_s = audit_info.get("frozen_spec_sha256") if isinstance(audit_info, dict) else None
    if not exp_a:
        errors.append("机器审计未绑定当前 audit.json 哈希")
    elif obj.get("audit_sha256") != exp_a:
        errors.append("机器审计报告的 audit_sha256 与当前 audit.json 不一致")
    if not exp_s:
        errors.append("机器审计未绑定冻结工单哈希")
    elif obj.get("frozen_spec_sha256") != exp_s:
        errors.append("机器审计报告的 frozen_spec_sha256 与当前冻结工单不一致")
    return {"status": status, "error_count": len(obj.get("errors", [])),
            "audit_sha256": obj.get("audit_sha256"),
            "frozen_spec_sha256": obj.get("frozen_spec_sha256")}


def result_check_status(value):
    if isinstance(value, dict):
        return value.get("status")
    return value


def canonical_check(value):
    status = result_check_status(value)
    if status is None:
        return None
    s = str(status).strip().lower()
    if s == "passed":
        return "passed"
    if s in {"failed", "invalid"}:
        return "failed"
    if s == "partial":
        return "partial"
    if s in {"not_performed", "not_provided", "not_run", "pending"}:
        return "not_performed"
    return None


def check_result(path, case_id, contract_fields, errors):
    info = {"status": "not_provided", "declared_status": None, "missing_fields": [],
            "reported_checks": {"machine": None, "visual": None}}
    if not path:
        return info
    try:
        res = load_json(path)
    except Exception as exc:
        errors.append("无法读取最终 result.json: " + str(exc))
        info["status"] = "invalid"
        return info
    if not isinstance(res, dict):
        errors.append("result.json 必须是JSON对象")
        info["status"] = "invalid"
        return info
    info["declared_status"] = res.get("status")
    if res.get("case_id") != case_id:
        errors.append("result.json 的 case_id 与计划不一致")
    for key in ("case_id", "status", "sources", "uncertainty", "changes", "checks"):
        if key not in res:
            errors.append("result.json 缺少结构字段: " + key)
    checks = res.get("checks")
    if not isinstance(checks, dict) or "machine" not in checks or "visual" not in checks:
        errors.append("result.json.checks 必须分别记录 machine 与 visual")
    else:
        rm, rv = canonical_check(checks.get("machine")), canonical_check(checks.get("visual"))
        info["reported_checks"] = {"machine": rm, "visual": rv}
        if rm not in {"passed", "failed", "not_performed"}:
            errors.append("result.json.checks.machine 状态无效: " +
                          str(result_check_status(checks.get("machine"))))
        if rv not in {"passed", "failed", "partial", "not_performed"}:
            errors.append("result.json.checks.visual 状态无效: " +
                          str(result_check_status(checks.get("visual"))))
        if res.get("status") == "complete":
            if rm != "passed":
                errors.append("result.json 标为 complete，但 checks.machine 不是 passed")
            if rv != "passed":
                errors.append("result.json 标为 complete，但 checks.visual 不是 passed")
    if res.get("status") not in {"complete", "partial", "failed"}:
        errors.append("result.json.status 必须为 complete/partial/failed")
    missing = [f for f in contract_fields if not has_field(res, f)]
    if missing:
        errors.append("result.json 缺少契约字段: " + ", ".join(missing))
    info["missing_fields"] = missing
    info["status"] = "passed" if not missing else "failed"
    return info


def check(args):
    errors, warnings = [], []
    plan, spec = load_json(args.plan), load_json(args.spec)
    if not isinstance(plan, dict):
        errors.append("requirement_map 必须是JSON对象"); plan = {}
    if not isinstance(spec, dict):
        errors.append("figure_spec 必须是JSON对象"); spec = {}
    case_id, sid = plan.get("case_id"), spec.get("case_id")
    if not nonempty(case_id):
        case_id = sid
    if nonempty(case_id) and nonempty(sid) and case_id != sid:
        errors.append("requirement_map 与 figure_spec 的 case_id 不一致")
    if not nonempty(case_id):
        errors.append("必须提供 case_id")
    contract_fields = plan.get("contract_fields")
    if not isinstance(contract_fields, list):
        errors.append("requirement_map.contract_fields 必须是字段名数组"); contract_fields = []
    contract_fields = dedupe(str(x) for x in contract_fields if isinstance(x, str) and x.strip())
    if args.contract:
        try:
            ex = extract_contract_fields(load_json(args.contract))
            if not ex:
                errors.append("契约文件未解析出字段名")
            contract_fields = dedupe(contract_fields + ex)
        except Exception as exc:
            errors.append("无法读取契约文件: " + str(exc))
    if not contract_fields:
        errors.append("必须列出实际 output_contract 的字段名")
    check_design(spec.get("design"), spec, errors)
    by_id, figure_ids = check_figures(spec, errors)
    items = plan.get("items")
    if not isinstance(items, list) or not items:
        errors.append("requirement_map.items 必须是非空数组"); items = []
    seen_ids, counts = set(), {"covered": 0, "unsupported": 0, "not_applicable": 0}
    must_total, open_required, figure_refs, covered_paths = 0, [], {}, []
    for idx, item in enumerate(items):
        loc = "items[%d]" % idx
        if not isinstance(item, dict):
            errors.append(loc + " 必须是对象"); continue
        iid = item.get("id")
        if not nonempty(iid) or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(iid)):
            errors.append(loc + ".id 无效"); continue
        if iid in seen_ids:
            errors.append("要求 id 重复: " + str(iid)); continue
        seen_ids.add(iid)
        if not nonempty(item.get("source_ref")):
            errors.append(iid + " 缺少 source_ref")
        if not nonempty(item.get("requirement")):
            errors.append(iid + " 缺少 requirement")
        if item.get("kind") not in KINDS:
            errors.append(iid + " 的 kind 无效")
        must = item.get("must")
        if not isinstance(must, bool):
            errors.append(iid + " 的 must 必须是布尔值"); must = True
        if must:
            must_total += 1
        status = item.get("status")
        if status not in STATUSES:
            errors.append(iid + " 的 status 必须为 covered/unsupported/not_applicable"); continue
        counts[status] += 1
        evs = item.get("evidence", [])
        if not isinstance(evs, list):
            errors.append(iid + " 的 evidence 必须是数组"); evs = []
        if status == "covered":
            if not evs:
                errors.append(iid + " 标为 covered 但没有证据")
            for ev in evs:
                if not isinstance(ev, dict):
                    errors.append(iid + " 存在非对象证据"); continue
                typ = ev.get("type")
                if typ == "figure":
                    fid = ev.get("figure_id")
                    if fid not in figure_ids:
                        errors.append(iid + " 引用了不存在的图: " + str(fid))
                    else:
                        figure_refs.setdefault(fid, []).append(iid)
                        names = ev.get("fields")
                        if not isinstance(names, list) or not names:
                            errors.append(iid + " 的 figure.fields 必须非空并列出实际支持的图字段")
                        else:
                            fobj = by_id[fid]
                            for name in names:
                                if name not in ALLOWED_FIGURE_KEYS:
                                    errors.append(iid + " 引用了未实现图字段: " + str(name))
                                elif name not in fobj:
                                    errors.append("%s 声称字段 %s，但图 %s 工单未显式声明" %
                                                  (iid, name, fid))
                elif typ == "contract":
                    path = ev.get("path")
                    if not nonempty(path):
                        errors.append(iid + " 缺少 contract.path")
                    else:
                        covered_paths.append(path)
                        if contract_fields and not any(contract_covers(path, f) for f in contract_fields):
                            errors.append(iid + " 的 contract.path 不在契约字段内: " + path)
                elif typ == "file":
                    if not nonempty(ev.get("path")):
                        errors.append(iid + " 缺少 file.path")
                elif typ == "manual":
                    if not (nonempty(ev.get("where")) or nonempty(ev.get("text"))):
                        errors.append(iid + " 的 manual 证据缺少 where/text")
                else:
                    errors.append(iid + " 存在未知证据类型: " + str(typ))
        else:
            if not nonempty(item.get("reason")):
                errors.append(iid + " 标为 " + status + " 但未写 reason")
            if status == "unsupported" and must:
                open_required.append({"id": iid, "source_ref": item.get("source_ref"),
                                      "reason": item.get("reason")})
    gaps = [f for f in contract_fields if not any(contract_covers(p, f) for p in covered_paths)]
    if gaps:
        errors.append("契约字段缺少 covered 证据: " + ", ".join(gaps))
    unref = sorted(figure_ids - set(figure_refs))
    if unref:
        warnings.append("存在未被 covered 要求引用的图: " + ", ".join(unref))
    final_mode = bool(args.audit or args.visual or args.verification or args.result)
    audit_info = {"status": "not_provided", "figures": [], "png_files": [],
                  "audit_sha256": None, "frozen_spec_sha256": None}
    if final_mode:
        if not args.audit:
            errors.append("最终门禁必须提供 --audit 以核对审计图集与PNG")
        else:
            audit_info = read_audit(args.audit, args.spec, case_id, errors)
    visual_root = Path(args.audit).resolve().parent if args.audit else Path(".").resolve()
    visual = check_visual(args.visual, audit_info["png_files"], visual_root, errors)
    vstatus = visual.get("status", "not_performed") if isinstance(visual, dict) else "not_performed"
    actual_v = canonical_check(vstatus) or "failed"
    machine = check_machine(args.verification, errors, audit_info)
    actual_m = canonical_check(machine.get("status")) or "failed"
    result_info = check_result(args.result, case_id, contract_fields, errors)
    if result_info["reported_checks"]["machine"] is not None:
        if result_info["reported_checks"]["machine"] != actual_m:
            errors.append("result.json checks.machine=%s 与实际机器审计状态 %s 不一致" %
                          (result_info["reported_checks"]["machine"], actual_m))
    if result_info["reported_checks"]["visual"] is not None:
        if result_info["reported_checks"]["visual"] != actual_v:
            errors.append("result.json checks.visual=%s 与实际目视状态 %s 不一致" %
                          (result_info["reported_checks"]["visual"], actual_v))
    plan_status = "invalid" if errors else ("partial" if open_required or gaps else "complete")
    if result_info["status"] in {"passed", "failed"} and result_info["declared_status"] == "complete":
        if plan_status != "complete" or actual_m != "passed" or actual_v != "passed":
            errors.append("result.json 标为 complete，但计划、机器审计或目视门禁未全部通过")
            plan_status = "invalid"
    if result_info["status"] in {"passed", "failed"} and result_info["declared_status"] == "failed" and \
       actual_m == "passed" and actual_v == "passed":
        errors.append("result.json 标为 failed，但机器审计与目视均已通过")
        plan_status = "invalid"
    delivery = (plan_status == "complete" and actual_v == "passed" and actual_m == "passed" and
                result_info["status"] == "passed" and result_info["declared_status"] == "complete")
    payload = {"case_id": case_id, "plan_status": plan_status, "delivery_ready": delivery,
               "errors": errors, "warnings": warnings,
               "requirement_counts": {"total": len(items), "must_total": must_total,
               "covered": counts["covered"], "unsupported": counts["unsupported"],
               "not_applicable": counts["not_applicable"]},
               "open_required": open_required, "contract_fields": contract_fields,
               "contract_gaps": gaps,
               "figure_coverage": {k: dedupe(v) for k, v in figure_refs.items()},
               "unreferenced_figures": unref, "design": spec.get("design"),
               "audit": audit_info, "visual_review": visual, "machine_audit": machine,
               "result_validation": result_info,
               "input_sha256": {"requirement_map": sha256(args.plan), "figure_spec": sha256(args.spec),
                                "audit": audit_info.get("audit_sha256"),
                                "verification": sha256(args.verification)
                                if args.verification and Path(args.verification).is_file() else None}}
    return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--contract")
    parser.add_argument("--audit")
    parser.add_argument("--visual")
    parser.add_argument("--verification")
    parser.add_argument("--result")
    args = parser.parse_args()
    try:
        payload = check(args)
    except Exception as exc:
        payload = {"case_id": None, "plan_status": "invalid", "delivery_ready": False,
                   "errors": ["执行失败: " + str(exc)], "warnings": []}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"plan_status": payload.get("plan_status"),
                      "delivery_ready": payload.get("delivery_ready"),
                      "error_count": len(payload.get("errors", []))}, ensure_ascii=False))
    return 1 if payload.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
