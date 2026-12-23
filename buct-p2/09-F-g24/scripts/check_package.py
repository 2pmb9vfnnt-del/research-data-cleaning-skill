#!/usr/bin/env python3
"""统一校验入口：按交付状态核对日志、合同、任务约束和渲染声明。

只检查结构、引用、计数和声明一致性，不核验科学事实、证据内容、
模板符合度或图像质量。子校验器在输出目录执行，记录中的相对路径
按输出目录解释。统一入口额外拦截零产物失败包中的空壳映射或版本链，
并拒绝部分包中已核查页面的 null、缺失键或只填部分键。
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

STATUSES = {"complete", "partial", "failed"}
MODES = {"generation", "adaptation", "local_edit"}
EVENT_STATUSES = {"done", "partial", "skipped", "failed"}
OPTIONAL_COUNTS = ("pages_total", "rework_pages", "reorder_moves",
                   "manual_interventions")
FIXED_COUNTS = ("export_rounds", "render_check_rounds", "rollbacks")
EFFICIENCY_KEYS = (
    "case_id", "pages_total", "rework_pages", "reorder_moves",
    "export_rounds", "render_check_rounds", "rollbacks",
    "manual_interventions", "notes",
)
PAGE_CHECK_KEYS = ("overflow", "clipping", "font_substitution",
                   "template_deviation")
FAILED_SHELLS = ("evidence_map.json", "page_lineage.json",
                 "page_diff.json", "versions.json")


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def int_type(value):
    return isinstance(value, int) and not isinstance(value, bool)


def read_json(path, label):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取{label}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label}顶层必须是对象")
    return data


def check_map_metadata(data, case_id, expected_slides):
    """核对映射标识、任务页数约束与可选精确页数。"""
    errors = []
    map_case = data.get("case_id")
    if nonempty(case_id) and map_case != case_id:
        errors.append(
            f"evidence_map.case_id 与输入不一致：{map_case!r} != {case_id!r}"
        )
    slides = data.get("slides")
    count = len(slides) if isinstance(slides, list) else None
    constraints = data.get("task_constraints")
    if not isinstance(constraints, dict):
        errors.append(
            "evidence_map.task_constraints 缺失；须记录 slide_count、"
            "min_slides、max_slides 与 source"
        )
    else:
        if not nonempty(constraints.get("source")):
            errors.append("task_constraints.source 缺失或为空")
        limits = {}
        for key in ("slide_count", "min_slides", "max_slides"):
            value = constraints.get(key)
            if value is None:
                limits[key] = None
            elif not int_type(value) or value < 1:
                errors.append(f"task_constraints.{key} 必须是正整数或 null")
                limits[key] = None
            else:
                limits[key] = value
        exact, low, high = (
            limits.get("slide_count"), limits.get("min_slides"),
            limits.get("max_slides"),
        )
        if exact is not None and count is not None and count != exact:
            errors.append(f"任务规定 {exact} 页，证据映射实际为 {count} 页")
        if low is not None and count is not None and count < low:
            errors.append(f"证据映射 {count} 页少于任务下限 {low} 页")
        if high is not None and count is not None and count > high:
            errors.append(f"证据映射 {count} 页超过任务上限 {high} 页")
        if low is not None and high is not None and low > high:
            errors.append("task_constraints.min_slides 不得大于 max_slides")
        if exact is not None and low is not None and exact < low:
            errors.append("task_constraints.slide_count 不得小于 min_slides")
        if exact is not None and high is not None and exact > high:
            errors.append("task_constraints.slide_count 不得大于 max_slides")
    if expected_slides is not None:
        if not int_type(expected_slides) or expected_slides < 1:
            errors.append("--expected-slides 必须是正整数")
        elif count is not None and count != expected_slides:
            errors.append(
                f"命令行要求 {expected_slides} 页，证据映射实际为 {count} 页"
            )
    return errors


def check_efficiency(data, status, case_id, final_count, render):
    errors = []
    if not nonempty(data.get("case_id")) or data.get("case_id") != case_id:
        errors.append("efficiency_log.case_id 缺失或与 result 不一致")
    missing = [key for key in EFFICIENCY_KEYS if key not in data]
    if missing:
        errors.append("efficiency_log 缺少字段：" + ", ".join(missing))
        return errors
    pages_total = data["pages_total"]
    if pages_total is not None and (
        not int_type(pages_total) or pages_total < 1
    ):
        errors.append("efficiency_log.pages_total 必须是正整数或 null")
    for key in OPTIONAL_COUNTS:
        if key == "pages_total":
            continue
        value = data[key]
        if value is not None and (not int_type(value) or value < 0):
            errors.append(f"efficiency_log.{key} 必须是非负整数或 null")
    for key in FIXED_COUNTS:
        value = data[key]
        if not int_type(value) or value < 0:
            errors.append(f"efficiency_log.{key} 必须是非负整数")
    notes = data.get("notes")
    if not nonempty(notes):
        errors.append("efficiency_log.notes 缺失或为空")
    else:
        for key in OPTIONAL_COUNTS:
            if data[key] is None and f"{key}=null" not in notes:
                errors.append(f"efficiency_log.notes 未说明 {key}=null 的原因")
    rework = data["rework_pages"]
    if status == "failed":
        if pages_total is not None:
            errors.append("零产物失败包 efficiency_log.pages_total 必须为 null")
        if rework is not None:
            errors.append("零产物失败包 efficiency_log.rework_pages 必须为 null")
    elif final_count is not None:
        if not int_type(pages_total) or pages_total != final_count:
            errors.append(
                "存在最终版本时 efficiency_log.pages_total 必须等于最终页数"
            )
    if int_type(pages_total) and int_type(rework):
        if rework > pages_total:
            errors.append("efficiency_log.rework_pages 不得超过 pages_total")
    if status == "complete":
        for key in ("pages_total", "rework_pages", "reorder_moves"):
            if not int_type(data[key]):
                errors.append(f"完成态 efficiency_log.{key} 必须是整数")
        if data["export_rounds"] < 1:
            errors.append("完成态 efficiency_log.export_rounds 至少为 1")
        if data["render_check_rounds"] < 1:
            errors.append("完成态 efficiency_log.render_check_rounds 至少为 1")
    if isinstance(render, dict):
        if render.get("pdf_exported") is True and data["export_rounds"] == 0:
            errors.append("render_manifest 声明已导出 PDF，但 export_rounds 为 0")
        if (
            render.get("page_check_done") is True
            and data["render_check_rounds"] == 0
        ):
            errors.append(
                "render_manifest 声明逐页检查已完成，但 render_check_rounds 为 0"
            )
    return errors


def check_run_log(data, status, case_id):
    errors = []
    if not nonempty(data.get("case_id")) or data.get("case_id") != case_id:
        errors.append("run_log.case_id 缺失或与 result 不一致")
    if data.get("status") != status:
        errors.append("run_log.status 必须等于 result.status")
    mode = data.get("mode")
    if not isinstance(mode, str) or mode not in MODES:
        errors.append("run_log.mode 必须是 generation/adaptation/local_edit")
    events = data.get("events")
    if not isinstance(events, list) or not events:
        errors.append("run_log.events 必须是非空数组")
        return errors
    done = 0
    for index, event in enumerate(events, 1):
        where = f"run_log.events[{index}]"
        if not isinstance(event, dict):
            errors.append(f"{where} 必须是对象")
            continue
        if not nonempty(event.get("stage")):
            errors.append(f"{where}.stage 缺失或为空")
        if not nonempty(event.get("detail")):
            errors.append(f"{where}.detail 缺失或为空")
        event_status = event.get("status")
        if not isinstance(event_status, str) or event_status not in EVENT_STATUSES:
            errors.append(f"{where}.status 必须是 done/partial/skipped/failed")
        elif event_status == "done":
            done += 1
    if status == "complete" and done == 0:
        errors.append("完成态 run_log.events 至少需要一条 done 事件")
    return errors


def check_logs(efficiency, run_log, status, case_id, final_count, render):
    return (
        check_efficiency(efficiency, status, case_id, final_count, render)
        + check_run_log(run_log, status, case_id)
    )


def final_slide_count(data):
    if not isinstance(data, dict):
        return None
    target = data.get("final")
    versions = data.get("versions")
    if not isinstance(versions, list):
        return None
    for entry in versions:
        if isinstance(entry, dict) and entry.get("id") == target:
            count = entry.get("slide_count")
            return count if int_type(count) else None
    return None


def check_failed_shells(output, status):
    """零产物失败包不得残留映射、页级去向、差异或版本链。"""
    if status != "failed":
        return []
    root = Path(output)
    return [
        f"零产物失败包不得包含空壳文件：{name}"
        for name in FAILED_SHELLS if (root / name).is_file()
    ]


def check_render_fields(render, status):
    """已核查页面必须四项齐备；部分包未核查页只能全部省略。

    任何页面一旦出现四项中的任一键，就必须同时给出布尔 overflow/clipping
    和非空 font_substitution/template_deviation。page_check_done 为 true 或
    完成态时，所有页面都必须齐备，不能以全省略表示未核查。
    """
    errors = []
    if not isinstance(render, dict):
        return errors
    pages = render.get("pages")
    if not isinstance(pages, list):
        return errors
    strict = status == "complete" or render.get("page_check_done") is True
    for index, item in enumerate(pages, 1):
        where = f"render_manifest.pages[{index}]"
        if not isinstance(item, dict):
            continue
        present = [key for key in PAGE_CHECK_KEYS if key in item]
        if not present:
            if strict:
                errors.append(
                    f"{where} 缺少 overflow/clipping/"
                    "font_substitution/template_deviation"
                )
            continue
        for key in ("overflow", "clipping"):
            if not isinstance(item.get(key), bool):
                errors.append(f"{where}.{key} 必须为布尔值")
        for key in ("font_substitution", "template_deviation"):
            if not nonempty(item.get(key)):
                errors.append(f"{where}.{key} 缺失或为空")
    return errors


def run_checker(name, arguments, cwd):
    """以输出目录为工作目录启动子校验器，统一相对路径基准。"""
    script = Path(__file__).resolve().parent / name
    command = [sys.executable, str(script), *arguments]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, check=False,
            cwd=str(cwd),
        )
    except OSError as exc:
        print(f"无法启动校验器 {name}：{exc}", file=sys.stderr)
        return 2
    if completed.stdout:
        sys.stdout.write(completed.stdout)
    if completed.stderr:
        sys.stderr.write(completed.stderr)
    return completed.returncode


def main():
    parser = argparse.ArgumentParser(
        description="按 result.status 自动核对日志、合同、任务约束和渲染。"
    )
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument(
        "--expected-slides", type=int,
        help="任务规定的精确页数；省略时以 evidence_map.task_constraints 为准",
    )
    args = parser.parse_args()

    output = Path(args.output).resolve()
    case_path = Path(args.case).resolve()
    result_path = output / "result.json"
    try:
        case_data = read_json(case_path, "case.json")
        result = read_json(result_path, "result.json")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    status = result.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        print("result.status 必须是 complete/partial/failed", file=sys.stderr)
        return 1
    case_id = case_data.get("case_id")
    failure = output / "failure_record.json"
    failure_exists = failure.is_file()
    errors = check_failed_shells(output, status)

    efficiency_path = output / "efficiency_log.json"
    run_log_path = output / "run_log.json"
    for path, label in (
        (efficiency_path, "efficiency_log.json"),
        (run_log_path, "run_log.json"),
    ):
        if not path.is_file():
            errors.append(f"缺少{label}：{path}")
    try:
        efficiency = (
            read_json(efficiency_path, "效率日志")
            if efficiency_path.is_file() else None
        )
        run_log = (
            read_json(run_log_path, "运行日志")
            if run_log_path.is_file() else None
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    versions_path = output / "versions.json"
    render_path = output / "render_manifest.json"
    map_path = output / "evidence_map.json"
    versions_data = render_data = map_data = None
    final_count = None
    if status != "failed":
        for path, label in (
            (versions_path, "versions.json"),
            (render_path, "render_manifest.json"),
            (map_path, "evidence_map.json"),
        ):
            if not path.is_file():
                errors.append(f"缺少交付文件：{label}")
        try:
            if versions_path.is_file():
                versions_data = read_json(versions_path, "版本链")
                final_count = final_slide_count(versions_data)
            if render_path.is_file():
                render_data = read_json(render_path, "渲染声明")
            if map_path.is_file():
                map_data = read_json(map_path, "证据映射")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    if render_data is not None:
        errors.extend(check_render_fields(render_data, status))
    if map_data is not None and status != "failed":
        errors.extend(check_map_metadata(map_data, case_id, args.expected_slides))
    if efficiency is not None and run_log is not None:
        errors.extend(check_logs(
            efficiency, run_log, status, case_id, final_count, render_data
        ))

    codes = []
    contract_args = ["--case", str(case_path), "--result", str(result_path)]
    if failure_exists:
        contract_args += ["--failure-record", str(failure)]
    codes.append(run_checker(
        "check_result_contract.py", contract_args, output
    ))
    delivery_args = ["--result", str(result_path)]
    if failure_exists:
        delivery_args += ["--failure-record", str(failure)]
    if status == "failed":
        codes.append(run_checker(
            "check_delivery_rules.py", delivery_args, output
        ))
    else:
        if versions_path.is_file() and render_path.is_file() \
                and (output / "page_lineage.json").is_file():
            codes.append(run_checker("check_delivery_rules.py", [
                *delivery_args,
                "--page-lineage", str(output / "page_lineage.json"),
                "--versions", str(versions_path),
                "--render-manifest", str(render_path),
            ], output))
        if map_path.is_file():
            map_args = [
                str(map_path),
                "--base", str(output),
                "--require-page-checks",
                "--page-lineage", str(output / "page_lineage.json"),
                "--page-diff", str(output / "page_diff.json"),
                "--render-manifest", str(render_path),
                "--versions", str(versions_path),
            ]
            if status == "partial":
                map_args.append("--allow-partial")
            if args.expected_slides is not None:
                map_args += ["--expected-slides", str(args.expected_slides)]
            codes.append(run_checker("check_evidence_map.py", map_args, output))

    if errors:
        print(f"统一检查发现 {len(errors)} 项日志、文件或约束问题：",
              file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
    if any(code == 2 for code in codes):
        return 2
    if errors or any(code != 0 for code in codes):
        return 1
    print(
        "统一检查通过：状态、日志、合同、任务页数、case_id、页级记录"
        "与渲染声明一致。未核验事实或图像质量。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
