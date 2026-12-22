#!/usr/bin/env python3
"""Structural delivery audit; does not judge statistical appropriateness."""
import hashlib
import json
import sys
from pathlib import Path

METADATA = {
    "description", "note", "notes", "status", "kind", "type",
    "label", "title", "sha256", "role", "reason",
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def field_specs(contract):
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
    for key in ("fields", "properties"):
        if isinstance(contract.get(key), (dict, list)):
            return field_specs(contract[key])
    required = contract.get("required")
    if isinstance(required, list):
        return {name: {} for name in required if isinstance(name, str)}
    schema_words = {"type", "description", "required", "items", "enum", "properties"}
    if set(contract) & schema_words:
        return {}
    return contract


def artifact_paths(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from artifact_paths(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in METADATA:
                continue
            yield from artifact_paths(item)


def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage: audit_delivery.py case.json result.json output_dir")
    case_path, result_path, output_dir = map(Path, sys.argv[1:])
    errors, warnings, checked = [], [], []
    try:
        case = json.loads(case_path.read_text(encoding="utf-8"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(json.dumps({"valid_structure": False,
                          "errors": ["读取失败: " + str(exc)], "warnings": [],
                          "contract_fields_checked": [],
                          "scope": "结构、封存、状态与路径检查"}, ensure_ascii=False, indent=2))
        raise SystemExit(1)
    if not isinstance(case, dict) or not isinstance(result, dict):
        print(json.dumps({"valid_structure": False,
                          "errors": ["案例或结果不是 JSON 对象"],
                          "warnings": [], "contract_fields_checked": []},
                         ensure_ascii=False, indent=2))
        raise SystemExit(1)
    if "case_id" not in case:
        errors.append("案例缺少 case_id")
    if result.get("case_id") != case.get("case_id"):
        errors.append("case_id 缺失或与案例不一致")
    specs = field_specs(case.get("output_contract", {}))
    if not specs:
        warnings.append("未能自动展开 output_contract；必须人工逐字段核对")
    for name, spec in specs.items():
        checked.append(name)
        if name not in result:
            errors.append("缺少契约字段: " + name)
            continue
        value = result[name]
        if value is None:
            warnings.append("契约字段仍为 null: " + name)
        nested = field_specs(spec) if isinstance(spec, dict) else {}
        if nested:
            if not isinstance(value, dict):
                if value is not None:
                    errors.append("契约字段应为嵌套对象: " + name)
                continue
            for child in nested:
                if child not in value:
                    errors.append("缺少嵌套契约字段: %s.%s" % (name, child))
                elif value[child] is None:
                    warnings.append("嵌套契约字段仍为 null: %s.%s" % (name, child))
    for name in ("status", "sources", "uncertainty", "change_summary"):
        if name not in result:
            errors.append("缺少诚实性字段: " + name)
    if result.get("status") not in ("success", "partial", "failed"):
        errors.append("status 必须为 success、partial 或 failed")
    if result.get("status") == "success" and any(result.get(name) is None for name in specs):
        errors.append("status=success 但仍有 null 契约字段")
    for text in artifact_paths(result.get("artifacts", {})):
        if not text:
            continue
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = output_dir / candidate
        if not candidate.exists():
            errors.append("产物不存在: " + text)

    summaries = sorted(output_dir.rglob("summary.json"))
    manifests = sorted(p for p in output_dir.rglob("manifest.json") if p.parent.name == "seal")
    if result.get("status") in ("success", "partial") and not summaries:
        errors.append("非 failed 结果缺少 summary.json 证据")
    if summaries and not manifests:
        errors.append("存在 summary.json 但缺少 seal/manifest.json 封存清单")
    for manifest_path in manifests:
        base = manifest_path.parent.parent
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append("封存清单读取失败 %s: %s" % (manifest_path, exc))
            continue
        listed = {}
        for item in manifest.get("files", []):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                listed[item["path"]] = item
        required = manifest.get("required", {})
        if not isinstance(required, dict) or not required:
            errors.append("封存清单缺少 required 角色映射: " + str(manifest_path))
        for role, rel in required.items():
            if rel not in listed:
                errors.append("封存清单缺少必需角色 %s: %s" % (role, rel))
        for rel, item in listed.items():
            target = base / rel
            if not target.is_file():
                errors.append("封存文件不存在: " + rel)
                continue
            if sha256(target) != item.get("sha256"):
                errors.append("封存哈希不匹配: " + rel)
        source = manifest.get("source") or {}
        if source.get("snapshot"):
            if source["snapshot"] not in listed:
                errors.append("源快照未列入封存清单")
            elif source.get("sha256") and listed[source["snapshot"]].get("sha256") != source["sha256"]:
                errors.append("源快照哈希与来源哈希不一致")
        summary_file = base / "summary.json"
        if summary_file.is_file():
            try:
                summary = json.loads(summary_file.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append("证据 summary.json 无法读取: " + str(exc))
                continue
            evidence_source = (summary.get("source") or {}).get("sha256")
            if source.get("sha256") and evidence_source and source["sha256"] != evidence_source:
                errors.append("封存来源哈希与 summary.json 不一致")
            if result.get("status") == "success" and summary.get("status") != "success":
                errors.append("result=success 但证据 summary 状态为 " + str(summary.get("status")))
    report = {
        "valid_structure": not errors,
        "errors": errors,
        "warnings": warnings,
        "contract_fields_checked": checked,
        "sealed_manifests_checked": [str(p) for p in manifests],
        "scope": "结构、诚实字段、产物路径、封存哈希及状态一致性；不含统计正确性或数值解释认证",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if errors else 0)


if __name__ == "__main__":
    main()
