# 计划文件、审计与检查规则

## 计划结构

`plan.json` 为 UTF-8 JSON，`schema_version` 必须为 1。必填：`case_id`、`audience`、`duration_min`（正数）、`base_pptx`、`mode`（`template` 删除模板示例页后新建，`adapt` 保留并修改指定起始页）、`expected_slides`、`task_refs`、`slides`。`task_refs` 包含 `audience`、`duration_min`、`expected_slides` 三个定位对象，写 `{"file": "task.md", "locator": "任务原文位置"}`；构建计算哈希，脚本不能判断定位是否准确。

`base_pptx` 指向实际起始演示文件；布局名、母版序号和适配对象 ID 必须取自 `inspect` 输出。`constraints.min_font_pt` 默认 12；`required_page_types` 缺失或为空时闸门在 `plan.normalized.json` 填入 `["cover", "conclusion"]`，原计划不改写。缺页或乱序使结果不为 `complete`。`title_max_chars` 可选。

`coverage` 键为 `paper_story`、`page_structure`、`figure_refs`、`narrative_logic`、`template_constraints`、`export_rendering`，值为页号或实际产物名；不得引用 `coverage.json` 自身；前三项至少各有一个计划页。

每页字段：`id`、`claim`、`source_refs`、`structural`、`page_type`、`layout`、`master`（仅同名布局时）、`uncertainty`（键必须存在）、`notes`、`texts`、`images`、`delete_placeholders`。`page_type`、`claim`、`notes` 必须非空。适配页还须写 `existing_slide`、`keep_shape_ids`、`delete_shape_ids`。`source_refs` 项为 `{"file": "paper.pdf", "page": 3, "locator": "图 2"}`；`page` 可空但 `locator` 必填。文本项：

```json
{"placeholder": "1", "paragraphs": [{"text": "页面主张", "level": 0}]}
```

无可用占位符时省略 `placeholder`，给出 `box_pt`（左上、宽、高，单位 pt）。图片项须有真实栅格路径、`source_ref`、`alt`、容器，`fit` 只接受 `contain`；同一路径同页出现多次时按页内序号记录放置几何。

## 适配模式与对象清点

`inspect` 输出每张起始页 `objects`，含非占位符对象的 `shape_id`、`name`、`path`、`parent_id`、`kind`、文字预览和几何。`existing_slide` 为起始文件 1 起始页号，每页最多使用一次，计划可重排，未引用旧页删除；已有页不能改版式。适配页必须用 `keep_shape_ids` / `delete_shape_ids` 对每个非占位符对象作出决定；保留组合对象时子对象也须逐个保留或删除；删除对象时不得再列其子对象；未列出使构建失败。占位符仍用 `delete_placeholders`、`texts`、`images` 处理；已有非空占位符必须替换或显式删除。

## 逐页复核文件

渲染完成后，执行者打开 `pages/page-*.png` 并回查源材料，在运行目录写 `page_reviews.json`，绑定当前 `presentation.pptx` 哈希和渲染页哈希（`pages_sha256` 可从 `render_manifest.json` 复制，收尾重算）。除七项检查外，每页必须提供 `review_basis`，为 `facts`、`numbers`、`figure_refs` 写明源定位或依据；结构性页面可写“结构性页面，无事实/数字/图号”。缺依据时收尾判复核不成立、不发布 `page_reviews.json`，结果降级 `partial`。

```json
{
  "schema_version": 1, "case_id": "案例编号",
  "pptx_sha256": "当前 presentation.pptx 的 sha256",
  "pages_sha256": "当前渲染页的 sha256",
  "reviewer": "执行者标识与复核方式", "reviewed_at": "2026-01-01T00:00:00Z",
  "manual_minutes": 12,
  "slides": [{
    "id": "S01",
    "checks": {"facts": true, "numbers": true, "figure_refs": true,
      "visual_text": true, "visual_overlap": true, "fonts": true, "images": true},
    "review_basis": {"facts": "对照 paper.pdf 第 2 页摘要与图 1 核对",
      "numbers": "核对第 2 页图 1 数值与正文", "figure_refs": "图 1 与正文引用一致"},
    "deviations": [], "notes": "复核依据与位置"
  }]
}
```

`checks` 七项必须全为 `true`（表示已核对且可接受）；已接受偏差写入 `deviations`。`slides` 必须按计划顺序覆盖全部页；缺页、顺序不符、哈希过期、任一检查不为 `true` 或 `review_basis` 缺项时只能 `partial`。

## 字体、导出与字符级版面审计

`inspect` 在模板映射追加 `font_preflight` 与 `tool_preflight`。前者从主题字体和显式 `typeface` 收集请求家族，有 `fc-list` 时比对并给出 `missing` 与 `pass`/`missing`，否则 `unverifiable`；后者记录可用 Python 模块与导出器路径。`render` 成功后写入 `font_report`，列出请求家族、PDF 报告字体、匹配与 `absent_in_pdf`。两者只做家族名匹配。

`render` 后必须运行 `python scripts/audit.py check --run-dir <run> --invalidate`。审计读取 `page_map.json`、`render_manifest.json` 与 `presentation.pdf`，用 `rawdict` 的每个字符框做匹配：对象文本规范化后与 PDF 字符序列比较，覆盖跨行、多 span 和重排后的文本；找不到判 `text_not_found_in_pdf`；匹配字符的联合框越出该对象 `geometry_pt` 超过 3 pt 判 `text_outside_shape`。报告写入 `pdf_sha256` 和 `page_map_audit_sha256`（由 `scripts/pagemap_digest.py` 对页、对象名、文本、几何做 canonical JSON 摘要；不因图片元数据回填而改变）。命中时 `--invalidate` 把 `render_manifest.json` 置 `fail` 并移除 `pages_sha256`/`pdf_sha256`。通过时也把 `layout_audit: pass` 和两个摘要写入渲染清单。审计是保守检查，不能替代 PNG 人工复核，也不能证明遮挡、字形替换或科学内容正确。

## 正式收尾与部分发布

`scripts/run_gate.py` 是正式入口，包装 `gate.py`：修正分类优先级（`checkpoint_recovery`、`build_failed`、`dependency_missing` 归 `runtime_failure`，`renderer_missing` 归 `unverifiable`，材料缺失仍由探测归 `missing_material`），并在结果声称 `complete` 前校验审计绑定：`layout_audit=pass`、渲染清单记录的 `layout_audit_pdf_sha256`/`layout_audit_page_map_sha256` 与 `layout_audit.json` 一致、审计的 `pdf_sha256` 等于当前 PDF 哈希、`page_map_audit_sha256` 等于当前 page_map 几何摘要。任一项不满足即写入 `layout_audit_unbound` 并降级 `partial`；审计通过时把 `layout_audit.json` 复制到交付目录，发布隔离清单也包含它。

`run_gate.py` 还包装 `manual_publish`：缺导出器或依赖时，原函数只发布当前可编辑件和运行清单；包装层从 `plan.json` 与 `page_map.json` 回填 `sources`（页型、主张、`source_refs`、图片来源）和 `uncertainty`（计划级、页级、未验证项），并写回运行目录与交付目录的 `result.json`。`manual_publish` 不发布 PDF/PNG，也不把审计标记为通过。

**早发布 partial**：`build` 成功生成 `presentation.pptx` 后，先执行一次 `finalize`，不等待渲染。此时 `render` 未验证、复核未写，结果通常为 `partial`，但当前 case 的 PPTX、计划、页映射和 `result.json` 已进入交付目录；后续渲染或复核中断仍可保留可编辑件。之后再 `render`、`audit`、逐页复核和最终 `finalize`。

**检查点恢复**：构建中途失败且未生成 `presentation.pptx` 时，闸门从最新运行目录的 `checkpoint.pptx` 恢复，接受已完成至少一页且页数不超过 `expected_slides` 的部分检查点。页映射优先读取构建运行目录的 `page_map.partial.json`；缺失或页数不符时，按检查点页序匹配计划条目重建，保留 `slide`、`page_type`、`claim`、`source_refs`、`notes`、母版与版式部件，`objects` 置空并标记 `recovered_from_checkpoint`。恢复后写入 `case_id`、`task_refs`、`status=partial` 与 `recovered_slides` 到映射和构建清单；收尾脚本因页映射与计划页数/顺序不符、缺少渲染清单与哈希绑定而只能给出 `partial`，闸门再追加 `checkpoint_recovery` 问题并强制 `partial`。检查点不可重开、已完成页数为 0 或超过计划时不恢复，按失败结果处置；旧交付仍在隔离目录中保留。

**发布事务**：闸门任何发布（`inspect/build/render/finalize/fail` 失败或部分发布）先把目标目录中 `result.json`、`plan.json`、`presentation.pptx`、`presentation.pdf`、`pages`、`page_map.json`、`coverage.json`、`contract.json`、`validation.json`、`changes.jsonl`、`build_manifest.json`、`render_manifest.json`、`template_map.json`、`page_reviews.json`、`layout_audit.json` 移入 `quarantine/<tag>-<stamp>/`，再复制本次经校验的产物。调用 `finalize.py` 后必须同时满足退出码 0/1、目标 `result.json` 的 `case_id` 匹配和审计绑定才接受完整结果，否则改走部分发布或失败结果，旧结果不会被采用。

**渲染依赖缺失与导出失败**：先隔离旧 PDF、PNG、复核与渲染清单，再用当前 PPTX、计划和页映射收尾发布 `partial`，不发布 PDF；缺导出器记 `unverifiable`，缺 Python 模块记 `runtime_failure`；模块缺失到无法运行收尾时直接复制已有 PPTX、计划和页映射并写 `partial`，包装层仍回填来源与页级不确定性。

**输入诊断**：失败分类不读取错误文本关键词。构建、渲染失败时对 `base_pptx` 做打开探测，对任务引用与源引用做存在性与真实可读探测（PDF 打开、读取指定页并低分辨率渲染；PPTX 打开；文本 UTF-8 读取非空），命中即 `missing_material`；依赖与导出器由探测显式判定；`page_map.json`、`plan.json`、`build_manifest.json` 等内部产物缺失归 `runtime_failure`。

## 洁净复跑与复核边界

每次复跑使用新工作目录和洁净解释器环境，从 `inspect` 重新开始，不复制上次 `template_map.json`、`render_manifest.json`、`pages/`、`layout_audit.json`、`plan.json` 或 `page_reviews.json`。`runs/<run_id>`、`quarantine/<run_id>` 与追加式 `changes.jsonl` 保留每次尝试。结构检查覆盖文件存在、计划快照、任务引用哈希、证据格式与解析、必需页型、顺序、占位符、适配对象清点、字号下限、对象越界、保存后重开、哈希一致、契约完整与结果自检；渲染检查覆盖页数、PNG、空页、跨页文本和实际字体/图片列表；版面审计覆盖对象文本在 PDF 中的存在、字符级框体越界及审计绑定；收尾校验确认记录与当前产物绑定。这些都不证明框内无遮挡、图片对应实验、数字与图号正确、科学结论成立或定位准确；`review_basis` 只验证已填写；字体报告只做名称匹配；检查点恢复只做可重开、页数与映射身份判断，重建映射的 `objects` 为空；探测只证明文件可打开与可读，不证明内容与任务相符。

## 维护与版本

技能版本见 `SKILL.md` frontmatter `version`（当前 1.9.0），`run_gate.py` 同步设置 `gate.SKILL_VERSION`。`scripts/deck.py` 负责模板检查、构建与每页检查点/渲染底层；`scripts/finalize.py` 负责校验、按页内序号重绑定图片放置、在 `verify_reviews` 统一判定 `review_basis` 并发布；`scripts/gate.py` 负责探测、事务发布、页型门禁、检查点部分恢复与映射身份补齐、渲染依赖缺失时的部分发布、结构化失败诊断、收尾绑定与案例历史返工统计；`scripts/run_gate.py` 是正式包装入口，修正分类优先级、审计绑定验收与部分发布来源回填；`scripts/audit.py` 负责字符级 PPTX—PDF 文本存在与对象框体越界审计；`scripts/pagemap_digest.py` 负责 page_map 几何摘要。修改任一层都同步检查清单字段与退出码。提交资源保持 UTF-8 文本、相对路径、无符号链接，数量、大小满足平台限制。
