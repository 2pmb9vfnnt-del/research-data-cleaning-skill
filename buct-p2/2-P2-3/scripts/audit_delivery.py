#!/usr/bin/env python3
"""结构、状态、路径与证据一致性审计；不判断统计方法是否正确。"""
import hashlib
import json
import sys
from pathlib import Path

SCHEMA_KEYS = {"type", "description", "required", "items", "enum", "properties",
               "$defs", "definitions", "allOf", "anyOf", "oneOf", "$ref", "title", "default"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def resolve_ref(node, root):
    seen = set()
    while isinstance(node, dict) and isinstance(node.get("$ref"), str):
        ref = node["$ref"]
        if ref in seen:
            return {}
        seen.add(ref)
        cur = root
        for part in ref.lstrip("#/").split("/"):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if not isinstance(cur, dict):
            return {}
        node = cur
    return node


def field_specs(contract, root=None):
    root = root if root is not None else contract
    contract = resolve_ref(contract, root)
    if isinstance(contract, list):
        answer = {}
        for item in contract:
            if isinstance(item, str):
                answer[item] = {}
            elif isinstance(item, dict):
                name = item.get("name", item.get("field"))
                if name:
                    answer[name] = item
        return answer
    if not isinstance(contract, dict):
        return {}
    specs = {}
    for part in contract.get("allOf", []) if isinstance(contract.get("allOf"), list) else []:
        specs.update(field_specs(part, root))
    if isinstance(contract.get("properties"), dict):
        specs.update(contract["properties"])
        for name in contract.get("required", []) or []:
            if isinstance(name, str):
                specs.setdefault(name, {})
        return specs
    if isinstance(contract.get("fields"), (dict, list)):
        return field_specs(contract["fields"], root)
    if set(contract) & SCHEMA_KEYS:
        for name in contract.get("required", []) or []:
            if isinstance(name, str):
                specs.setdefault(name, {})
        return specs
    return contract


def artifact_paths(value):
    if isinstance(value, str):
        if value.strip():
            yield value
    elif isinstance(value, list):
        for item in value:
            yield from artifact_paths(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from artifact_paths(item)


def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage: audit_delivery.py case.json result.json output_dir")
    case_path, result_path, output_dir = map(Path, sys.argv[1:])
    case = json.loads(case_path.read_text(encoding="utf-8"))
    result = json.loads(result_path.read_text(encoding="utf-8"))
    errors, warnings, checked = [], [], []

    def local(text):
        p = Path(str(text))
        return p if p.is_absolute() else output_dir / p

    if not case.get("case_id"):
        errors.append("案例缺少 case_id")
    elif result.get("case_id") != case.get("case_id"):
        errors.append("case_id 缺失或与案例不一致")
    root_schema = case.get("output_contract", {})
    specs = field_specs(root_schema, root_schema)
    if not specs:
        warnings.append("未能自动展开 output_contract；必须人工逐字段核对")
    for name, spec in specs.items():
        checked.append(name)
        if name not in result:
            errors.append("缺少契约字段: " + name)
            continue
        if result[name] is None:
            warnings.append("契约字段仍为 null: " + name)
        nested = field_specs(spec, root_schema)
        if nested:
            if isinstance(result[name], dict):
                for child in nested:
                    if child not in result[name]:
                        errors.append("缺少嵌套契约字段: %s.%s" % (name, child))
            elif result[name] is not None:
                warnings.append("嵌套契约字段不是对象: " + name)
    for name in ("status", "sources", "uncertainty", "change_summary"):
        if name not in result:
            errors.append("缺少诚实性字段: " + name)
    if result.get("status") not in ("success", "partial", "failed"):
        errors.append("status 必须为 success、partial 或 failed")
    if result.get("status") == "success" and any(result.get(name) is None for name in specs):
        errors.append("status=success 但仍有 null 契约字段")
    if "artifacts" not in result:
        warnings.append("缺少 artifacts 字段，无法核对产物路径")
    else:
        paths = list(artifact_paths(result.get("artifacts", {})))
        if not paths:
            warnings.append("artifacts 中没有可核对的路径字符串")
        for text in paths:
            if not local(text).exists():
                errors.append("产物不存在: " + text)

    evidence = output_dir / "evidence"
    env_path = evidence / "environment.json"
    if env_path.exists():
        try:
            env = json.loads(env_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append("environment.json 不可解析: " + str(exc))
            env = {}
        plan_copy = evidence / "plan.json"
        if not plan_copy.exists():
            errors.append("缺少解析后计划快照 evidence/plan.json")
        elif env.get("plan_sha256") and sha256(plan_copy) != env["plan_sha256"]:
            errors.append("evidence/plan.json 与 environment.plan_sha256 不一致")
        summary_path = evidence / "summary.json"
        if not summary_path.exists():
            errors.append("缺少 evidence/summary.json")
        else:
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append("summary.json 不可解析: " + str(exc))
                summary = {}
            src = summary.get("source", {}) if isinstance(summary.get("source"), dict) else {}
            if env.get("source_sha256") and src.get("sha256") != env["source_sha256"]:
                errors.append("summary.source.sha256 与 environment.source_sha256 不一致")
            for item in summary.get("comparisons", []) or []:
                if not isinstance(item, dict) or item.get("status") != "success":
                    continue
                cid = item.get("id", "?")
                for key in ("alpha", "ci_level", "seed_used"):
                    if key not in item:
                        errors.append("比较 %s 缺少 %s（需记录 alpha、区间水平与种子）" % (cid, key))
                fig = item.get("figure")
                if fig:
                    fig_path = local(fig)
                    if not fig_path.exists():
                        errors.append("比较 %s 的图像不存在: %s" % (cid, fig))
                    elif not item.get("figure_sha256"):
                        errors.append("比较 %s 缺少 figure_sha256" % cid)
                    elif sha256(fig_path) != item["figure_sha256"]:
                        errors.append("比较 %s 的图像 SHA-256 不一致: %s" % (cid, fig))
                elif item.get("figure_sha256"):
                    errors.append("比较 %s 有 figure_sha256 但无 figure 路径" % cid)
    else:
        warnings.append("未发现 evidence/environment.json，无法核对计划快照与哈希")

    supp_path = evidence / "supplementary.json"
    if supp_path.exists():
        try:
            supp = json.loads(supp_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append("supplementary.json 不可解析: " + str(exc))
            supp = {}
        files = supp.get("files", []) if isinstance(supp, dict) else []
        if not isinstance(files, list):
            errors.append("supplementary.json 的 files 必须为数组")
            files = []
        for entry in files:
            if not isinstance(entry, dict) or not entry.get("path"):
                errors.append("supplementary.json 条目缺少 path")
                continue
            p = local(entry["path"])
            if not p.exists():
                errors.append("补充代码/SQL 不存在: " + str(entry["path"]))
            elif entry.get("sha256") and sha256(p) != entry["sha256"]:
                errors.append("补充文件哈希不一致: " + str(entry["path"]))

    report = {"valid_structure": not errors, "errors": errors, "warnings": warnings,
              "contract_fields_checked": checked,
              "scope": "结构、状态、路径、图像哈希与补充文件哈希一致性检查；不含统计正确性或数值一致性认证"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
