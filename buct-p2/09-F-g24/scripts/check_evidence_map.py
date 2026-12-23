#!/usr/bin/env python3
"""检查 evidence_map.json，并可选交叉核对最终或部分交付包。

只核对结构、声明、路径、页号与版本引用。page_lineage 记录原稿到最终稿
的全程去向，page_diff 记录最终版本 base 到最终版本的一步过渡，两者均
支持多对多 split/merge。render_manifest 可用 --require-page-checks 要求
逐页登记溢出、裁切、字体替换与模板偏差。不核验科学事实、证据或渲染质量。
"""

import argparse
import json
import sys
from pathlib import Path

ASSET_MODES = {"original", "redraw", "schematic"}
LINK_CHANGES = {"keep", "rewrite", "move", "delete", "add", "merge", "split"}
SINGLE_CHANGES = {"keep", "rewrite", "move"}
PAGE_CHECK_KEYS = ("overflow", "clipping", "font_substitution", "template_deviation")


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def int_gte(value, low):
    return type(value) is int and value >= low


def resolve(path, args):
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(args.base or ".") / candidate
    return candidate


def same_file(left, right, args):
    return resolve(left, args).resolve() == resolve(right, args).resolve()


def file_present(path, args):
    return resolve(path, args).is_file()


def read_json(path, label):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"无法读取{label}：{exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(f"{label}顶层必须是对象", file=sys.stderr)
        return None
    return data


def check_map(data, args):
    errors = []
    if not nonempty(data.get("case_id")):
        errors.append("case_id 缺失或为空")

    sources = data.get("sources")
    if not isinstance(sources, list):
        errors.append("sources 必须是数组")
        sources = []
    source_ids = set()
    for index, item in enumerate(sources, 1):
        where = f"sources[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        source_id = item.get("id")
        if not nonempty(source_id):
            errors.append(f"{where}.id 缺失或为空")
        elif source_id in source_ids:
            errors.append(f"{where}.id 重复：{source_id}")
        else:
            source_ids.add(source_id)
        for key in ("file", "locator", "supports", "extraction", "uncertainty"):
            if not nonempty(item.get(key)):
                errors.append(f"{where}.{key} 缺失或为空")
        source_file = item.get("file")
        if (
            not args.skip_file_check
            and nonempty(source_file)
            and not file_present(source_file, args)
        ):
            errors.append(f"{where}.file 不存在：{source_file}")

    slides = data.get("slides")
    if not isinstance(slides, list):
        errors.append("slides 必须是数组")
        slides = []
    elif not slides:
        errors.append("slides 不能为空")

    slide_numbers = set()
    asset_ids = set()
    for index, item in enumerate(slides, 1):
        where = f"slides[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        number = item.get("slide")
        if not int_gte(number, 1):
            errors.append(f"{where}.slide 必须是正整数")
        elif number in slide_numbers:
            errors.append(f"{where}.slide 重复：{number}")
        else:
            slide_numbers.add(number)
        for key in ("claim", "role", "layout", "notes"):
            if not nonempty(item.get(key)):
                errors.append(f"{where}.{key} 缺失或为空")

        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in ("navigation", "content"):
            errors.append(f"{where}.kind 必须是 navigation 或 content")

        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            errors.append(f"{where}.evidence 必须是数组")
            evidence = []
        else:
            for evidence_id in evidence:
                if not isinstance(evidence_id, str) or evidence_id not in source_ids:
                    errors.append(f"{where}.evidence 引用未知来源：{evidence_id!r}")
            if kind == "content" and not evidence:
                errors.append(f"{where} 内容页 evidence 不能为空")

        assets = item.get("assets")
        if not isinstance(assets, list):
            errors.append(f"{where}.assets 必须是数组（无图表时写 []）")
            continue
        for asset_index, asset in enumerate(assets, 1):
            asset_where = f"{where}.assets[{asset_index}]"
            if not isinstance(asset, dict):
                errors.append(f"{asset_where} 必须是对象")
                continue
            asset_id = asset.get("id")
            if not nonempty(asset_id):
                errors.append(f"{asset_where}.id 缺失或为空")
            elif asset_id in asset_ids:
                errors.append(f"{asset_where}.id 重复：{asset_id}")
            else:
                asset_ids.add(asset_id)
            mode = asset.get("mode")
            if not isinstance(mode, str) or mode not in ASSET_MODES:
                errors.append(f"{asset_where}.mode 必须是 original/redraw/schematic")
            if not nonempty(asset.get("locator")):
                errors.append(f"{asset_where}.locator 缺失或为空")
            asset_evidence = asset.get("evidence")
            if not isinstance(asset_evidence, list) or not asset_evidence:
                errors.append(f"{asset_where}.evidence 必须是非空数组")
            else:
                for evidence_id in asset_evidence:
                    if not isinstance(evidence_id, str) or evidence_id not in source_ids:
                        errors.append(
                            f"{asset_where}.evidence 引用未知来源：{evidence_id!r}"
                        )

    if slide_numbers:
        contiguous = set(range(1, len(slide_numbers) + 1))
        if slide_numbers != contiguous:
            errors.append("证据映射 slide 页码必须连续覆盖 1 到 N")

    if args.expected_slides is not None:
        if args.expected_slides < 1:
            errors.append("--expected-slides 必须是正整数")
        else:
            expected = set(range(1, args.expected_slides + 1))
            missing = sorted(expected - slide_numbers)
            extra = sorted(slide_numbers - expected)
            if missing:
                errors.append(f"证据映射缺少页码：{missing}")
            if extra:
                errors.append(f"证据映射包含超出期望页数的页码：{extra}")

    return errors, source_ids, slide_numbers, asset_ids


def validate_links(items, prefix, src_key, tgt_key, base_count, target_count,
                   source_ids, args, need_objects=False, need_render=False):
    """校验页去向/页级过渡链接：覆盖、独占、重复组合与多对多标签。"""
    errors = []
    records = []
    seen_pairs = set()
    for index, item in enumerate(items, 1):
        where = f"{prefix}[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        before = item.get(src_key)
        after = item.get(tgt_key)
        if not (before is None or int_gte(before, 1)):
            errors.append(f"{where}.{src_key} 必须是正整数或 null")
            before = None
        if not (after is None or int_gte(after, 1)):
            errors.append(f"{where}.{tgt_key} 必须是正整数或 null")
            after = None
        change = item.get("change")
        if not isinstance(change, str) or change not in LINK_CHANGES:
            errors.append(
                f"{where}.change 必须是 keep/rewrite/move/merge/split/delete/add"
            )
            continue
        if change == "add":
            if before is not None or after is None:
                errors.append(f"{where} 为 add 时需要 {src_key}=null 且 {tgt_key} 为页码")
        elif change == "delete":
            if before is None or after is not None:
                errors.append(f"{where} 为 delete 时需要 {src_key} 为页码且 {tgt_key}=null")
        elif before is None or after is None:
            errors.append(f"{where} 的 change={change} 需要同时有 {src_key} 与 {tgt_key}")
        if before is not None and base_count is not None and not 1 <= before <= base_count:
            errors.append(f"{where}.{src_key} 超出基准页数：{before}")
        if after is not None and not 1 <= after <= target_count:
            errors.append(f"{where}.{tgt_key} 超出目标页数：{after}")
        pair = (before, after)
        if pair in seen_pairs:
            errors.append(f"{where} 的基准页/目标页组合重复：{pair}")
        seen_pairs.add(pair)
        if not nonempty(item.get("reason")):
            errors.append(f"{where}.reason 缺失或为空")
        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            errors.append(f"{where}.evidence 必须是数组")
        else:
            for evidence_id in evidence:
                if not isinstance(evidence_id, str) or evidence_id not in source_ids:
                    errors.append(f"{where}.evidence 引用未知来源：{evidence_id!r}")
        if need_objects:
            objects = item.get("objects")
            if not isinstance(objects, list):
                errors.append(f"{where}.objects 必须是数组")
            else:
                for obj in objects:
                    if not nonempty(obj):
                        errors.append(f"{where}.objects 必须是字符串数组")
                        break
        if need_render:
            checked = item.get("render_checked")
            if not isinstance(checked, bool):
                errors.append(f"{where}.render_checked 必须是布尔值")
            elif checked is not True and not args.allow_partial:
                errors.append(f"{where}.render_checked 必须为 true 才能作为最终包通过")
        records.append({"before": before, "after": after, "change": change})

    before_map, after_map = {}, {}
    for record in records:
        if record["before"] is not None:
            before_map.setdefault(record["before"], []).append(record)
        if record["after"] is not None:
            after_map.setdefault(record["after"], []).append(record)
    if base_count is not None:
        for number in range(1, base_count + 1):
            if number not in before_map:
                errors.append(f"基准第 {number} 页缺少去向记录")
    for number in range(1, target_count + 1):
        if number not in after_map:
            errors.append(f"目标第 {number} 页缺少来源记录")
    for number, recs in before_map.items():
        if any(r["change"] == "delete" for r in recs) and len(recs) > 1:
            errors.append(f"基准第 {number} 页为 delete 时不得再映射其他目标页")
    for number, recs in after_map.items():
        adds = [r for r in recs if r["change"] == "add"]
        derived = [r for r in recs if r["before"] is not None]
        if adds:
            if len(adds) != 1 or derived:
                errors.append(f"目标第 {number} 页只能新增一次，不能与基准派生混用")
        elif not derived:
            errors.append(f"目标第 {number} 页缺少基准来源或新增记录")

    targets_by_before, sources_by_after = {}, {}
    for record in records:
        if record["before"] is not None and record["after"] is not None:
            targets_by_before.setdefault(record["before"], []).append(record)
            sources_by_after.setdefault(record["after"], []).append(record)
    for record in records:
        if record["before"] is None or record["after"] is None:
            continue
        multi_target = len(targets_by_before[record["before"]]) > 1
        multi_source = len(sources_by_after[record["after"]]) > 1
        if multi_target and multi_source:
            allowed = {"split", "merge"}
            hint = "基准页拆向多页且目标汇入多源时只能用 split 或 merge"
        elif multi_target:
            allowed = {"split"}
            hint = "基准页拆向多个目标时必须使用 split"
        elif multi_source:
            allowed = {"merge"}
            hint = "目标页汇入多个基准页时必须使用 merge"
        else:
            allowed = SINGLE_CHANGES
            hint = "单页到单页只能使用 keep/rewrite/move"
        if record["change"] not in allowed:
            errors.append(
                f"基准第 {record['before']} 页到目标第 {record['after']} 页的 "
                f"change={record['change']} 不合法：{hint}"
            )
        elif record["change"] == "keep" and record["before"] != record["after"]:
            errors.append(
                f"基准第 {record['before']} 页到目标第 {record['after']} 页使用 keep 时必须同号"
            )
        elif record["change"] == "move" and record["before"] == record["after"]:
            errors.append(
                f"基准第 {record['before']} 页到目标第 {record['after']} 页使用 move 时必须异号"
            )
    return errors


def check_lineage(data, args, case_id, expected_pages, source_ids, final_id, entries, order):
    errors = []
    if not nonempty(data.get("case_id")):
        errors.append("page_lineage.case_id 缺失或为空")
    elif nonempty(case_id) and data["case_id"] != case_id:
        errors.append("page_lineage.case_id 与证据映射不一致")

    original_version = data.get("original_version")
    final_version = data.get("final_version")
    if original_version is not None and not nonempty(original_version):
        errors.append("page_lineage.original_version 必须是版本标识或 null")
    if not nonempty(final_version):
        errors.append("page_lineage.final_version 缺失或为空")
    elif nonempty(final_id) and final_version != final_id:
        errors.append(f"page_lineage.final_version 应为最终版本 {final_id!r}")

    original_count = data.get("original_slide_count")
    if not int_gte(original_count, 0):
        errors.append("page_lineage.original_slide_count 必须是非负整数")
        original_count = None
    final_count = data.get("final_slide_count")
    if not int_gte(final_count, 0) or final_count != expected_pages:
        errors.append(
            f"page_lineage.final_slide_count 必须等于证据映射页数 {expected_pages}"
        )

    if original_version is None:
        if original_count not in (None, 0):
            errors.append("无原稿时 original_version 为 null 且原稿页数必须为 0")
    elif nonempty(original_version):
        if original_version not in entries:
            errors.append(f"page_lineage.original_version 指向未知版本：{original_version}")
        else:
            if (
                original_count is not None
                and entries[original_version].get("slide_count") != original_count
            ):
                errors.append(
                    f"page_lineage.original_slide_count 与版本 {original_version} 的 slide_count 不一致"
                )
            if final_id in order and order[original_version] >= order[final_id]:
                errors.append("page_lineage.original_version 必须早于最终版本")

    links = data.get("links")
    if not isinstance(links, list) or not links:
        errors.append("page_lineage.links 必须是非空数组")
        links = []
    errors.extend(validate_links(
        links, "page_lineage.links", "from", "to",
        original_count, expected_pages, source_ids, args,
    ))
    return errors


def check_diff(data, args, expected_pages, source_ids, final_id, final_entry, entries):
    errors = []
    from_version = data.get("from_version")
    to_version = data.get("to_version")
    if not nonempty(from_version):
        errors.append("page_diff.from_version 缺失或为空")
    if not nonempty(to_version):
        errors.append("page_diff.to_version 缺失或为空")
    elif nonempty(final_id) and to_version != final_id:
        errors.append(f"page_diff.to_version 应为最终版本 {final_id!r}")

    if final_entry is not None and nonempty(from_version):
        expected_from = final_entry.get("base") or "none"
        if from_version != expected_from:
            errors.append(
                f"page_diff.from_version 应为最终版本 base {expected_from!r}，"
                f"实际为 {from_version!r}"
            )

    base_count = data.get("base_slide_count")
    if not int_gte(base_count, 0):
        errors.append("page_diff.base_slide_count 必须是非负整数")
        base_count = None
    target_count = data.get("target_slide_count")
    if not int_gte(target_count, 0) or target_count != expected_pages:
        errors.append(
            f"page_diff.target_slide_count 必须等于证据映射页数 {expected_pages}"
        )

    if nonempty(from_version):
        if from_version == "none":
            if base_count not in (None, 0):
                errors.append("from_version 为 none 时 base_slide_count 必须为 0")
        elif from_version not in entries:
            errors.append(f"page_diff.from_version 指向未知版本：{from_version}")
        else:
            if (
                base_count is not None
                and entries[from_version].get("slide_count") != base_count
            ):
                errors.append(
                    f"page_diff.base_slide_count 与版本 {from_version} 的 slide_count 不一致"
                )
            if from_version == to_version:
                errors.append("page_diff 的 from_version 与 to_version 不得相同")

    links = data.get("links")
    if not isinstance(links, list):
        errors.append("page_diff.links 必须是数组")
        links = []
    elif not links:
        errors.append("page_diff.links 不能为空")
    errors.extend(validate_links(
        links, "page_diff.links", "before", "after",
        base_count, expected_pages, source_ids, args,
        need_objects=True, need_render=True,
    ))
    return errors


def check_findings(item, where, args, errors):
    for key in ("overflow", "clipping"):
        value = item.get(key)
        if value is None:
            if not args.allow_partial:
                errors.append(f"{where}.{key} 必须逐页登记（最终包需为布尔值）")
        elif not isinstance(value, bool):
            errors.append(f"{where}.{key} 必须是布尔值")
    for key in ("font_substitution", "template_deviation"):
        value = item.get(key)
        if nonempty(value):
            continue
        if not args.allow_partial:
            errors.append(f"{where}.{key} 缺失或为空（无偏差写\"无\"或实际说明）")


def check_render(data, args, expected_pages):
    errors = []
    version = data.get("version")
    if not nonempty(version):
        errors.append("render_manifest.version 缺失或为空")
    if not nonempty(data.get("renderer")):
        errors.append("render_manifest.renderer 缺失或为空")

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
            if value is not True and not args.allow_partial:
                errors.append(f"render_manifest.{key} 必须为 true（{label}未声明完成）")
    complete = all(flags[key] is True for key in flags)

    pdf = data.get("pdf")
    if nonempty(pdf):
        if not args.skip_file_check and not file_present(pdf, args):
            errors.append(f"render_manifest.pdf 不存在：{pdf}")
    elif not args.allow_partial or complete:
        errors.append("render_manifest.pdf 缺失或为空")

    count = data.get("page_count")
    pages = data.get("pages")
    if not isinstance(pages, list):
        errors.append("render_manifest.pages 必须是数组")
        pages = []

    if not args.allow_partial or complete:
        if count != expected_pages:
            errors.append(
                f"render_manifest.page_count 必须等于证据映射页数 {expected_pages}"
            )
        if len(pages) != expected_pages:
            errors.append(
                f"render_manifest.pages 数量 {len(pages)} 不等于证据映射页数 {expected_pages}"
            )
    else:
        if type(count) is not int or count < 0 or count != len(pages):
            errors.append("部分渲染记录中 page_count 必须是非负整数且等于 pages 数量")
        elif count > expected_pages:
            errors.append(
                f"部分渲染记录的 page_count 不得超过证据映射页数 {expected_pages}"
            )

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
        elif not args.skip_file_check and not file_present(png, args):
            errors.append(f"{where}.png 不存在：{png}")
        if args.require_page_checks or any(key in item for key in PAGE_CHECK_KEYS):
            check_findings(item, where, args, errors)
    return errors, version


def check_versions(data, args, expected_pages):
    errors = []
    final = data.get("final")
    final_key = final if nonempty(final) else None
    if final_key is None:
        errors.append("versions.final 缺失或为空")

    versions = data.get("versions")
    if not isinstance(versions, list):
        errors.append("versions.versions 必须是数组")
        versions = []
    elif not versions:
        errors.append("versions.versions 不能为空")

    entries = {}
    order = {}
    for index, item in enumerate(versions):
        where = f"versions[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} 必须是对象")
            continue
        version_id = item.get("id")
        if not nonempty(version_id):
            errors.append(f"{where}.id 缺失或为空")
            continue
        if version_id in entries:
            errors.append(f"{where}.id 重复：{version_id}")
            continue
        entries[version_id] = item
        order[version_id] = index
        base = item.get("base")
        if base is not None and not nonempty(base):
            errors.append(f"{where}.base 必须是版本标识或 null")
        if not nonempty(item.get("status")):
            errors.append(f"{where}.status 缺失或为空")
        if not int_gte(item.get("slide_count"), 1):
            errors.append(f"{where}.slide_count 必须是正整数")
        deck = item.get("deck")
        if not nonempty(deck):
            errors.append(f"{where}.deck 缺失或为空")
        elif not args.skip_file_check and not file_present(deck, args):
            errors.append(f"{where}.deck 不存在：{deck}")
        for key in ("page_diff", "render"):
            value = item.get(key)
            if value is None:
                continue
            if not nonempty(value):
                errors.append(f"{where}.{key} 必须是路径字符串或 null")
            elif not args.skip_file_check and not file_present(value, args):
                errors.append(f"{where}.{key} 不存在：{value}")

    for version_id, item in entries.items():
        base = item.get("base")
        if nonempty(base):
            if base not in entries:
                errors.append(f"版本 {version_id} 的 base 指向未知版本：{base}")
            elif order[base] >= order[version_id]:
                errors.append(f"版本 {version_id} 的 base 必须指向更早版本：{base}")
        if item.get("status") == "final" and version_id != final_key:
            errors.append(f"版本 {version_id} 标记为 final，但不是 versions.final")

    final_entry = entries.get(final_key) if final_key is not None else None
    if final_key is not None and final_entry is None:
        errors.append(f"versions.final 指向未知版本：{final_key}")
    if final_entry is not None:
        if final_entry.get("status") != "final":
            errors.append("versions.final 对应版本的 status 必须为 final")
        if not args.allow_partial and not nonempty(final_entry.get("page_diff")):
            errors.append("最终版本必须提供 page_diff")
        if not args.allow_partial and not nonempty(final_entry.get("render")):
            errors.append("最终版本必须提供 render")
        if final_entry.get("slide_count") != expected_pages:
            errors.append(
                f"最终版本 slide_count {final_entry.get('slide_count')!r} "
                f"必须等于证据映射页数 {expected_pages}"
            )
    return errors, final_key, entries, order, final_entry


def main():
    parser = argparse.ArgumentParser(
        description="检查 evidence_map.json，并可选交叉核对最终或部分交付包。"
    )
    parser.add_argument(
        "map", nargs="?", default="/app/output/evidence_map.json",
        help="证据映射 JSON 文件路径",
    )
    parser.add_argument("--base", help="相对文件路径的基准目录，默认当前目录")
    parser.add_argument(
        "--expected-slides", type=int,
        help="期望页数，要求 slide 恰为 1 到 N",
    )
    parser.add_argument(
        "--skip-file-check", action="store_true",
        help="仅检查结构和引用，不检查文件是否存在",
    )
    parser.add_argument(
        "--allow-partial", action="store_true",
        help="按部分包核对：放宽完成声明与产物存在性，结构、页覆盖与版本引用规则不变",
    )
    parser.add_argument(
        "--require-page-checks", action="store_true",
        help="要求 render_manifest 每页登记 overflow/clipping/font_substitution/template_deviation",
    )
    parser.add_argument("--page-lineage", help="page_lineage.json 路径")
    parser.add_argument("--page-diff", help="page_diff.json 路径")
    parser.add_argument("--render-manifest", help="render_manifest.json 路径")
    parser.add_argument("--versions", help="versions.json 路径")
    args = parser.parse_args()

    data = read_json(args.map, "证据映射")
    if data is None:
        return 2
    errors, source_ids, slide_numbers, asset_ids = check_map(data, args)
    expected_pages = len(slide_numbers)

    cross_paths = [
        args.page_lineage, args.page_diff, args.render_manifest, args.versions,
    ]
    cross_done = False
    if any(cross_paths) and not all(cross_paths):
        errors.append(
            "--page-lineage、--page-diff、--render-manifest、--versions 必须同时提供，才能核对交付包"
        )
    elif all(cross_paths):
        loaded = {}
        for key, path, label in (
            ("lineage", args.page_lineage, "原稿页去向"),
            ("diff", args.page_diff, "逐页差异"),
            ("render", args.render_manifest, "渲染声明"),
            ("versions", args.versions, "版本链"),
        ):
            obj = read_json(path, label)
            if obj is None:
                return 2
            loaded[key] = obj

        render_errors, render_version = check_render(
            loaded["render"], args, expected_pages
        )
        version_errors, final_id, entries, order, final_entry = check_versions(
            loaded["versions"], args, expected_pages
        )
        lineage_errors = check_lineage(
            loaded["lineage"], args, data.get("case_id"), expected_pages,
            source_ids, final_id, entries, order,
        )
        diff_errors = check_diff(
            loaded["diff"], args, expected_pages, source_ids,
            final_id, final_entry, entries,
        )
        errors.extend(render_errors)
        errors.extend(version_errors)
        errors.extend(lineage_errors)
        errors.extend(diff_errors)
        cross_done = True

        if final_entry is not None:
            if (
                nonempty(render_version)
                and nonempty(final_id)
                and render_version != final_id
            ):
                errors.append(
                    f"render_manifest.version 应为最终版本 {final_id!r}，"
                    f"实际为 {render_version!r}"
                )
            for key, passed, label in (
                ("page_diff", args.page_diff, "逐页差异"),
                ("render", args.render_manifest, "渲染声明"),
            ):
                value = final_entry.get(key)
                if nonempty(value) and not same_file(value, passed, args):
                    errors.append(
                        f"versions 最终版本的 {key} 与传入{label}文件不一致"
                    )

    if errors:
        print(f"检查未通过，共 {len(errors)} 项：", file=sys.stderr)
        for error in errors[:100]:
            print(f"- {error}", file=sys.stderr)
        if len(errors) > 100:
            print(f"- 其余 {len(errors) - 100} 项未显示", file=sys.stderr)
        return 1

    message = (
        f"结构检查通过：{len(source_ids)} 条来源，"
        f"{len(slide_numbers)} 页，{len(asset_ids)} 项资产。"
    )
    if cross_done:
        if args.allow_partial:
            message += "部分包核对通过（多对多页去向与差异、逐页渲染记录、版本引用一致，含未完成声明）。"
        else:
            message += "最终包交叉核对通过（多对多页去向与差异、逐页渲染记录、版本引用一致）。"
    print(message + "未核验事实、原稿版本页数、PDF 页树或图像内容。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
