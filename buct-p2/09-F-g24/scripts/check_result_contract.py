#!/usr/bin/env python3
"""检查 result.json 的合同字段；可选核对零产物失败包。

默认只检查 case_id 与 output_contract 声明的顶层字段。--failure-record
额外检查失败类别、限制、阻断字段为 null 的原因，以及已登记产物是否存在。
字段检查不核验科学事实、证据或渲染。
"""

import argparse
import json
import sys
from pathlib import Path

ALIASES = ("fields", "output_fields", "outputs")
NAME_KEYS = ("name", "field", "key")
META_KEYS = {
    "$schema", "$id", "$defs", "definitions", "title", "description", "type",
    "properties", "required", "additionalProperties", "version", "contract_version",
}
CATEGORIES = {"missing_material", "undetermined", "execution_failure"}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def dict_keys(mapping):
    if not isinstance(mapping, dict):
        return None
    names = set()
    for key in mapping:
        if not nonempty(key):
            return None
        names.add(key.strip())
    return names


def required_names(required):
    if not isinstance(required, list):
        return None
    names = set()
    for item in required:
        if not nonempty(item):
            return None
        names.add(item.strip())
    return names


def schema_names(schema):
    if not isinstance(schema, dict):
        return None
    if "properties" not in schema and "required" not in schema:
        return None
    props = set()
    req = set()
    if "properties" in schema:
        props = dict_keys(schema["properties"])
        if props is None:
            return None
    if "required" in schema:
        req = required_names(schema["required"])
        if req is None:
            return None
    names = props | req
    return names or None


def alias_names(value):
    if isinstance(value, str):
        return {value.strip()} if nonempty(value) else None
    if isinstance(value, list):
        names = set()
        for item in value:
            if nonempty(item):
                names.add(item.strip())
            elif isinstance(item, dict):
                tag = None
                for key in NAME_KEYS:
                    if nonempty(item.get(key)):
                        tag = item[key].strip()
                        break
                if tag is None:
                    return None
                names.add(tag)
            else:
                return None
        return names or None
    if isinstance(value, dict):
        names = dict_keys(value)
        return names or None
    return None


def extract_declared_fields(contract):
    if isinstance(contract, list):
        return alias_names(contract)
    if not isinstance(contract, dict):
        return None
    if "properties" in contract or "required" in contract:
        return schema_names(contract)
    for alias in ALIASES:
        if alias in contract:
            return alias_names(contract[alias])
    names = {
        key.strip()
        for key in contract
        if isinstance(key, str) and key.strip() and not key.startswith("$")
    }
    if not names or names <= META_KEYS:
        return None
    return names


def load_json(path, label):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取{label}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label}顶层必须是对象")
    return data


def string_list(value, allow_empty):
    return (
        isinstance(value, list)
        and (allow_empty or bool(value))
        and all(nonempty(item) for item in value)
    )


def check_failure(record, result, fields, case_id, record_path):
    errors = []
    record_case = record.get("case_id")
    if not nonempty(record_case):
        errors.append("failure_record.case_id 缺失或为空")
    elif nonempty(case_id) and record_case != case_id:
        errors.append("failure_record.case_id 与输入不一致")

    if record.get("status") != "failed":
        errors.append("failure_record.status 必须为 failed")
    if record.get("artifact_level") != "none":
        errors.append("failure_record.artifact_level 必须为 none")
    if not isinstance(record.get("category"), str) or record["category"] not in CATEGORIES:
        errors.append(
            "failure_record.category 必须是 missing_material/undetermined/execution_failure"
        )
    for key in ("stage", "reason", "limits"):
        if not nonempty(record.get(key)):
            errors.append(f"failure_record.{key} 缺失或为空")
    if not string_list(record.get("blockers"), False):
        errors.append("failure_record.blockers 必须是非空字符串数组")

    missing = record.get("missing_items")
    if record.get("category") == "missing_material":
        if not string_list(missing, False):
            errors.append("missing_material 时 missing_items 必须是非空字符串数组")
    elif missing is not None and not string_list(missing, True):
        errors.append("failure_record.missing_items 必须是字符串数组")

    blocked = record.get("blocked_fields")
    if not isinstance(blocked, dict) or not blocked:
        errors.append("failure_record.blocked_fields 必须是非空对象")
    else:
        for field, why in blocked.items():
            if not nonempty(field) or field not in fields:
                errors.append(f"blocked_fields 含未知合同字段：{field!r}")
                continue
            if not nonempty(why):
                errors.append(f"blocked_fields.{field} 缺少阻断原因")
            if result.get(field) is not None:
                errors.append(f"result.{field} 被阻断时必须为 null，不能填占位值")

    existing = record.get("existing_artifacts", [])
    if not isinstance(existing, list) or any(not nonempty(item) for item in existing):
        errors.append("existing_artifacts 必须是路径字符串数组")
    else:
        for item in existing:
            path = Path(item)
            if not path.is_absolute():
                path = record_path.parent / path
            if not path.is_file():
                errors.append(f"existing_artifacts 不存在：{item}")
    return errors


def main():
    parser = argparse.ArgumentParser(
        description="检查 result.json 的 case_id 和 output_contract 顶层字段。"
    )
    parser.add_argument("--case", default="/input/case.json", help="输入 case.json 路径")
    parser.add_argument("--result", default="/app/output/result.json", help="输出 result.json 路径")
    parser.add_argument("--failure-record", help="零产物失败记录 failure_record.json 路径")
    args = parser.parse_args()

    try:
        case_data = load_json(args.case, "case.json")
        result_data = load_json(args.result, "result.json")
        failure = load_json(args.failure_record, "失败记录") if args.failure_record else None
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    case_id = case_data.get("case_id")
    errors = []
    result_case_id = result_data.get("case_id")
    if not nonempty(result_case_id):
        errors.append("result.json 的 case_id 缺失或为空")
    elif nonempty(case_id) and result_case_id != case_id:
        errors.append(
            f"result.json 的 case_id 与输入不一致：{result_case_id!r} != {case_id!r}"
        )

    if "output_contract" not in case_data:
        print("case.json 缺少 output_contract，无法检查合同字段", file=sys.stderr)
        return 2
    fields = extract_declared_fields(case_data["output_contract"])
    if not fields:
        print(
            "无法从 output_contract 确定顶层字段（声明为空、形状异常或字段映射歧义），请按原合同人工复核",
            file=sys.stderr,
        )
        return 2

    missing = sorted(field for field in fields if field not in result_data)
    if missing:
        errors.append("result.json 缺少合同字段：" + ", ".join(missing))

    if failure is not None:
        errors.extend(
            check_failure(failure, result_data, fields, case_id, Path(args.failure_record))
        )

    if errors:
        print(f"检查未通过，共 {len(errors)} 项：", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    message = (
        f"合同字段检查通过：{len(fields)} 个声明字段，case_id 一致。"
        "未核验字段内容、证据或渲染。"
    )
    if failure is not None:
        message += "零产物失败记录结构检查通过（阻断字段为 null，类别、原因和限制已登记）。"
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
