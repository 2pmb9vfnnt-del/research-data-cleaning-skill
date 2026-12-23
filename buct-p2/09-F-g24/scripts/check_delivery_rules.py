#!/usr/bin/env python3
"""检查交付状态、最终版本与渲染声明的一致性。

检查 result.status 与零产物失败记录、page_lineage 的 keep/move 页号、
versions 最终版本、render_manifest 的导出声明与逐页检查。status 为
complete 时必须能证明最终版本存在、PDF 已实际导出、逐页检查完成且
最终页无 overflow/clipping。不核验科学事实、证据内容或渲染质量。
"""

import argparse
import json
import sys
from pathlib import Path

STATUSES = {"complete", "partial", "failed"}
PAGE_CHECK_KEYS = ("overflow", "clipping", "font_substitution", "template_deviation")


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def read_object(path, label):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"无法读取{label}：{exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(f"{label}顶层必须是对象", file=sys.stderr)
        return None
    return data


def same_file(left, right):
    return Path(left).resolve() == Path(right).resolve()


def check_status(result, failure):
    errors = []
    status = result.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        errors.append("result.status 必须是 complete/partial/failed")
    if failure is not None:
        if status != "failed":
            errors.append("提供 failure_record 时 result.status 必须为 failed")
        if failure.get("status") != "failed":
            errors.append("failure_record.status 必须为 failed")
        if failure.get("artifact_level") != "none":
            errors.append("failure_record.artifact_level 必须为 none")
    elif status == "failed":
        errors.append("result.status 为 failed 时必须提供 --failure-record")
    return errors


def check_lineage(lineage):
    errors = []
    links = lineage.get("links")
    if not isinstance(links, list):
        errors.append("page_lineage.links 必须是数组")
        return errors
    for index, item in enumerate(links, 1):
        where = f"page_lineage.links[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        change = item.get("change")
        if change not in ("keep", "move"):
            continue
        source_page = item.get("from")
        target_page = item.get("to")
        if type(source_page) is not int or type(target_page) is not int:
            errors.append(f"{where} 使用 {change} 时必须同时提供整数 from 与 to")
            continue
        if change == "keep" and source_page != target_page:
            errors.append(
                f"{where} 使用 keep 时必须同号：{source_page} -> {target_page}"
            )
        if change == "move" and source_page == target_page:
            errors.append(
                f"{where} 使用 move 时必须异号：{source_page} -> {target_page}"
            )
    return errors


def check_versions(data, status, errors):
    final = data.get("final")
    if not nonempty(final):
        errors.append("versions.final 缺失或为空")
        final = None
    items = data.get("versions")
    if not isinstance(items, list) or not items:
        errors.append("versions.versions 必须是非空数组")
        return final, None, {}
    entries = {}
    order = {}
    for index, item in enumerate(items):
        where = f"versions.versions[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        version_id = item.get("id")
        if not nonempty(version_id):
            errors.append(f"{where}.id 缺失或为空")
        elif version_id in entries:
            errors.append(f"{where}.id 重复：{version_id}")
        else:
            entries[version_id] = item
            order[version_id] = index
        if "base" not in item:
            errors.append(f"{where}.base 缺失")
        elif item.get("base") is not None and not nonempty(item.get("base")):
            errors.append(f"{where}.base 必须是版本标识或 null")
        if not nonempty(item.get("status")):
            errors.append(f"{where}.status 缺失或为空")
        count = item.get("slide_count")
        if type(count) is not int or count < 1:
            errors.append(f"{where}.slide_count 必须是正整数")
        deck = item.get("deck")
        if not nonempty(deck):
            errors.append(f"{where}.deck 缺失或为空")
        elif not Path(deck).is_file():
            errors.append(f"{where}.deck 不存在：{deck}")
        for key in ("page_diff", "render"):
            value = item.get(key)
            if value is None:
                continue
            if not nonempty(value):
                errors.append(f"{where}.{key} 必须是路径字符串或 null")
            elif not Path(value).is_file():
                errors.append(f"{where}.{key} 不存在：{value}")

    for version_id, item in entries.items():
        base = item.get("base")
        if base is not None:
            if not nonempty(base):
                errors.append(f"版本 {version_id} 的 base 必须是版本标识或 null")
            elif base not in entries:
                errors.append(f"版本 {version_id} 的 base 指向未知版本：{base}")
            elif order[base] >= order[version_id]:
                errors.append(f"版本 {version_id} 的 base 必须指向更早版本：{base}")
        if item.get("status") == "final" and version_id != final:
            errors.append(f"版本 {version_id} 标记为 final，但不是 versions.final")

    final_entry = entries.get(final) if final is not None else None
    if final is not None and final_entry is None:
        errors.append(f"versions.final 指向未知版本：{final}")
    if final_entry is not None:
        if final_entry.get("status") != "final":
            errors.append("versions.final 对应版本的 status 必须为 final")
        if status == "complete":
            if not nonempty(final_entry.get("page_diff")):
                errors.append("最终版本必须提供 page_diff")
            if not nonempty(final_entry.get("render")):
                errors.append("最终版本必须提供 render")
    return final, final_entry, entries


def check_render(data, status, expected_pages, errors):
    flags = {}
    for key, label in (
        ("pdf_exported", "PDF 导出"),
        ("page_check_done", "逐页渲染检查"),
        ("notes_checked", "演讲备注检查"),
    ):
        value = data.get(key)
        if not isinstance(value, bool):
            errors.append(f"render_manifest.{key} 必须是布尔值（{label}状态）")
            flags[key] = None
        else:
            flags[key] = value

    pdf = data.get("pdf")
    if nonempty(pdf):
        if not Path(pdf).is_file():
            errors.append(f"render_manifest.pdf 不存在：{pdf}")
    if flags["pdf_exported"] is True and not nonempty(pdf):
        errors.append("render_manifest.pdf_exported 为 true 时 pdf 必须给出实际路径")

    if status == "complete":
        for key, label in (
            ("pdf_exported", "PDF 导出"),
            ("page_check_done", "逐页渲染检查"),
            ("notes_checked", "演讲备注检查"),
        ):
            if flags[key] is not True:
                errors.append(
                    f"result.status 为 complete 时 render_manifest.{key} 必须为 true"
                )
        if not nonempty(pdf):
            errors.append("result.status 为 complete 时必须提供实际导出的 PDF")

    pages = data.get("pages")
    if not isinstance(pages, list):
        errors.append("render_manifest.pages 必须是数组")
        pages = []
    count = data.get("page_count")
    if type(count) is not int or count < 0:
        errors.append("render_manifest.page_count 必须是非负整数")
        count = None
    else:
        if count != len(pages):
            errors.append("render_manifest.page_count 必须等于 pages 数量")
        if (
            status == "complete"
            and expected_pages is not None
            and count != expected_pages
        ):
            errors.append(
                f"result.status 为 complete 时 page_count 必须等于总页数 {expected_pages}"
            )

    if (
        status == "complete"
        and expected_pages is not None
        and len(pages) != expected_pages
    ):
        errors.append(
            f"result.status 为 complete 时 pages 必须覆盖全部 {expected_pages} 页"
        )

    require_checks = status == "complete" or flags["page_check_done"] is True
    for index, item in enumerate(pages, 1):
        where = f"render_manifest.pages[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        if item.get("slide") != index:
            errors.append(f"{where}.slide 必须按 1 到 N 顺序为 {index}")
        png = item.get("png")
        if not nonempty(png):
            errors.append(f"{where}.png 缺失或为空")
        elif not Path(png).is_file():
            errors.append(f"{where}.png 不存在：{png}")
        if require_checks:
            for key in ("overflow", "clipping"):
                value = item.get(key)
                if not isinstance(value, bool):
                    errors.append(
                        f"{where}.{key} 必须为布尔值（true 表示检出，false 表示未检出）"
                    )
                elif status == "complete" and value is True:
                    errors.append(f"最终包 {where}.{key} 必须为 false（未检出）")
            for key in ("font_substitution", "template_deviation"):
                if not nonempty(item.get(key)):
                    errors.append(f"{where}.{key} 缺失或为空（无偏差写\"无\"）")

    if flags["page_check_done"] is True and status != "complete":
        if not pages:
            errors.append("page_check_done 为 true 时 pages 不能为空")
        if expected_pages is not None and (
            count != expected_pages or len(pages) != expected_pages
        ):
            errors.append(
                "page_check_done 为 true 时 page_count 与 pages 必须覆盖全部页"
            )


def check_binding(result, lineage, versions, render, final_id, final_entry,
                  expected_pages, args, errors):
    status = result.get("status")
    if status == "complete":
        if versions is None:
            errors.append("result.status 为 complete 时必须提供 --versions")
        if render is None:
            errors.append("result.status 为 complete 时必须提供 --render-manifest")
    if status != "complete":
        return

    if final_entry is not None:
        deck = final_entry.get("deck")
        if not nonempty(deck):
            errors.append("最终版本 deck 缺失或为空")
        elif not Path(deck).is_file():
            errors.append(f"最终版本 deck 不存在：{deck}")
        count = final_entry.get("slide_count")
        if expected_pages is not None and count != expected_pages:
            errors.append("最终版本 slide_count 必须等于核对页数")
        if render is not None:
            render_version = render.get("version")
            if not nonempty(render_version):
                errors.append("render_manifest.version 缺失或为空")
            elif final_id is not None and render_version != final_id:
                errors.append(
                    f"render_manifest.version 应为最终版本 {final_id!r}，"
                    f"实际为 {render_version!r}"
                )
            pointer = final_entry.get("render")
            if (
                args.render_manifest
                and nonempty(pointer)
                and not same_file(pointer, args.render_manifest)
            ):
                errors.append("versions 最终版本的 render 与传入渲染文件不一致")

    if lineage is not None and final_id is not None:
        lineage_version = lineage.get("final_version")
        if nonempty(lineage_version) and lineage_version != final_id:
            errors.append("page_lineage.final_version 应为最终版本")


def main():
    parser = argparse.ArgumentParser(
        description="检查 result.status、最终版本、失败记录与逐页渲染声明。"
    )
    parser.add_argument(
        "--result", default="/app/output/result.json",
        help="result.json 路径",
    )
    parser.add_argument(
        "--page-lineage",
        help="page_lineage.json 路径；无演示稿时省略",
    )
    parser.add_argument(
        "--failure-record",
        help="failure_record.json 路径",
    )
    parser.add_argument(
        "--versions",
        help="versions.json 路径；与 --render-manifest 同时提供",
    )
    parser.add_argument(
        "--render-manifest",
        help="render_manifest.json 路径；与 --versions 同时提供",
    )
    args = parser.parse_args()

    result = read_object(args.result, "result.json")
    if result is None:
        return 2
    failure = None
    if args.failure_record:
        failure = read_object(args.failure_record, "failure_record")
        if failure is None:
            return 2
    lineage = None
    if args.page_lineage:
        lineage = read_object(args.page_lineage, "page_lineage")
        if lineage is None:
            return 2
    versions = None
    if args.versions:
        versions = read_object(args.versions, "versions")
        if versions is None:
            return 2
    render = None
    if args.render_manifest:
        render = read_object(args.render_manifest, "render_manifest")
        if render is None:
            return 2

    errors = []
    if bool(args.versions) != bool(args.render_manifest):
        errors.append("--versions 与 --render-manifest 必须同时提供")

    errors.extend(check_status(result, failure))
    if lineage is not None:
        errors.extend(check_lineage(lineage))

    final_id = None
    final_entry = None
    if versions is not None:
        final_id, final_entry, _ = check_versions(
            versions, result.get("status"), errors
        )

    lineage_count = None
    if lineage is not None and type(lineage.get("final_slide_count")) is int:
        lineage_count = lineage["final_slide_count"]
    version_count = None
    if final_entry is not None and type(final_entry.get("slide_count")) is int:
        version_count = final_entry["slide_count"]
    if (
        lineage_count is not None
        and version_count is not None
        and lineage_count != version_count
    ):
        errors.append("page_lineage.final_slide_count 与最终版本 slide_count 不一致")
    expected_pages = version_count if version_count is not None else lineage_count

    if render is not None:
        check_render(render, result.get("status"), expected_pages, errors)
    check_binding(
        result, lineage, versions, render, final_id, final_entry,
        expected_pages, args, errors,
    )

    if errors:
        print(f"交付规则检查未通过，共 {len(errors)} 项：", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print(
        "交付规则检查通过：status 合法且与失败记录一致，"
        "page_lineage 的 keep/move 页号规则成立，"
        "最终版本与逐页渲染声明满足当前状态要求。未核验事实、证据或渲染质量。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
