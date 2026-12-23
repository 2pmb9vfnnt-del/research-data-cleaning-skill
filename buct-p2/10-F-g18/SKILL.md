---
name: academic-slide-deck
description: 将论文或科研材料整理为符合指定 pptx 模板的可编辑学术汇报，保留母版、版式、占位符与主题继承，显式处置起始页旧对象，输出逐页证据映射、导出预览、逐页复核与字符级 PPTX—PDF 版面审计；正式闸门要求审计通过并绑定当前 PDF 与 page_map 几何后才允许 complete，部分发布保留来源与页级不确定性。
version: 1.9.0
---

# 学术演示模板适配与证据映射

## 用途与适用条件

本技能从给定模板新建学术演示，或修改给定起始演示文件。页面科学内容须定位到实际论文页码、章节、图、表或数据文件；模板继承、适配修改、失败过程和最终交付可检查。不把文件名、封面标题或领域标签当作论文内容。

先读 `/input/case.json`、`task.md`、实际 PDF、模板和 `environment/resources.yaml`。起始演示文件以案例说明或实际输入为准。临时工作放在 `/app/work`，正式结果由交付闸门发布到 `/app/output`。正式步骤使用 `scripts/run_gate.py`，不直接调用 `gate.py`；`run_gate.py` 包装原闸门，负责审计绑定验收、失败分类和部分发布补全。

## 依赖与安装

设 `SKILL_DIR` 为技能根目录（平台为 `/skills/weekly-skill`）。先探测依赖，再安装缺失项：

```bash
python -c "import pptx, fitz, PIL, lxml; print('python deps ok')"
command -v soffice || command -v libreoffice || true
python -m pip install -r "$SKILL_DIR/requirements.txt"
```

使用 `python-pptx`、`PyMuPDF`、`Pillow`、`lxml`；Office 导出需要 `soffice` 或 `libreoffice`；字体预检可选使用 `fc-list`。缺模块归 `runtime_failure`，缺导出器归 `unverifiable`，输入或模板不可读归 `missing_material`。帮助：`python "$SKILL_DIR/scripts/run_gate.py" --help`。

## 执行顺序

1. **预检与模板检查**。输入缺失时可先用 `run_gate.py fail`；否则：

   ```bash
   python "$SKILL_DIR/scripts/run_gate.py" inspect --base "$BASE" \
     --out /app/work/build01/template_map.json \
     --case /input/case.json --dest /app/output
   ```

   `template_map.json` 记录尺寸、母版、版式、占位符、主题、输入哈希、工具版本、起始页 `objects`、`font_preflight` 与 `tool_preflight`。计划中的布局名、母版序号和适配对象 ID 必须从此处取得。`inspect` 先检查模板文件、Python 模块和子进程错误，再分类写失败结果；模板不可打开归 `missing_material`。

2. **读取源材料并做页计划**。用环境 PDF 工具读实际页面，确认研究问题、方法、结果、限制及图表。计划写明 `audience`、`duration_min`、`expected_slides`，用 `task_refs` 将三者定位到 `task.md`，构建时计算这些文件哈希并记入清单。

   `constraints.required_page_types` 未单列时由闸门把默认值 `["cover", "conclusion"]` 填入 `plan.normalized.json`，不改写原计划；要求封面为首、结论为尾，缺页或乱序时构建降级并自动发布 `partial`。每页写非空 `page_type`、`claim`、`notes`（讲稿/备注）和证据定位，保留 `uncertainty` 键，并在 `coverage` 列出六类要素证据。字段见 `references/authoring.md`，示例见 `examples/example.plan.json`（示例，不是正式结果）。不得把论文整段粘入默认版式。

3. **构建并立即发布当前 case 的 partial**：

   ```bash
   python "$SKILL_DIR/scripts/run_gate.py" build --plan /app/work/plan.json \
     --sources /input --case /input/case.json \
     --out-dir /app/work/build01 --dest /app/output
   ```

   只要 `presentation.pptx` 已生成（`build` 退出 0 或 1），紧接着执行一次收尾，不等渲染：

   ```bash
   python "$SKILL_DIR/scripts/run_gate.py" finalize --run-dir /app/work/build01 \
     --plan /app/work/plan.json --case /input/case.json --dest /app/output
   ```

   此时结果通常为 `partial`，但 `/app/output` 已有当前 case 的 PPTX、计划、页映射与 `result.json`；后续中断不会丢失可编辑件。`build` 按名称选择真实 `SlideLayout`，新建页用 `add_slide`，适配模式不改已有页版式；文本写入指定占位符或明确的新文本框，不自动缩字号；图片等比 contain。适配页须用 `keep_shape_ids`、`delete_shape_ids` 逐个处置旧对象及其子对象。每页保存检查点；保存后异常时闸门从最新运行目录恢复可重开的 `checkpoint.pptx`（已完成至少一页、页数不超过计划），读取或按检查点页序重建已完成页映射，补齐 `case_id`/`task_refs` 并强制发布 `partial`。

4. **导出、版面审计与逐页复核**：

   ```bash
   python "$SKILL_DIR/scripts/run_gate.py" render \
     --pptx /app/work/build01/presentation.pptx --out-dir /app/work/build01 \
     --page-map /app/work/build01/page_map.json \
     --case /input/case.json --dest /app/output
   python "$SKILL_DIR/scripts/audit.py" check \
     --run-dir /app/work/build01 --invalidate
   ```

   渲染先隔离旧 PDF、PNG、旧复核记录和旧审计报告；只有页数一致、非空页、文本未越页边界才发布交付件，并写入 `pdf_sha256` 与 `font_report`。缺导出器或渲染依赖时不丢弃可编辑件：隔离旧渲染件后以当前 PPTX、计划和页映射自动收尾发布 `partial`，不发布 PDF/PNG。

   `audit.py` 使用 `rawdict` 的真实字符框，按规范化连续字符序列匹配 `page_map.json` 的对象文本，覆盖多行、多 span 和重排文本；对象文本未出现在 PDF 中判为丢字，匹配字符框越出该对象几何框 3 pt 判为框体溢出。审计报告写入当前 `pdf_sha256` 与 `page_map_audit_sha256`（page_map 的页、对象名、文本和几何摘要），`--invalidate` 命中时把 `render_manifest.json` 置为 `fail`、移除 `pages_sha256`/`pdf_sha256`。该审计是保守的机械检查，冲突时先修版；它不判断遮挡、字形可读性或科学正确性。

   打开每张 PNG 检查溢出、遮挡、字体、图片和图表可读性，回查论文事实、数字与图号，在运行目录写 `page_reviews.json`，绑定当前 `pptx_sha256` 和 `pages_sha256`，按计划顺序覆盖全部页。每页七项检查为 `facts`、`numbers`、`figure_refs`、`visual_text`、`visual_overlap`、`fonts`、`images`，并填写 `review_basis` 写明源定位或复核依据；缺依据时判复核不成立，不发布 `page_reviews.json`。已接受偏差写入 `deviations`。

5. **收尾校验与发布**：

   ```bash
   python "$SKILL_DIR/scripts/run_gate.py" finalize --run-dir /app/work/build01 \
     --plan /app/work/plan.json --case /input/case.json --dest /app/output
   ```

   `finalize` 先补齐流程绑定：缺计划快照时只从构建运行目录恢复；重算当前 PDF 哈希并与渲染清单比对，缺失或不符时标为失败。随后核对计划快照、任务引用当前哈希与构建清单记录、`coverage` 证据、模板哈希、渲染件与逐页复核哈希；任务引用文件变更或不可读时写入 `task_refs_stale`/`task_ref_unreadable` 并降级为 `partial`。正式入口 `run_gate.py` 在结果声称 `complete` 前再强制核对 `layout_audit.json`：必须 `layout_audit=pass`、渲染清单记录的 PDF 与 page_map 摘要和审计报告一致、审计报告绑定当前 PDF 与当前 page_map 几何摘要；缺失、过期或跳过审计时写入 `layout_audit_unbound` 并降级为 `partial`。结果保留原 `output_contract` 全部字段，补 `case_id`、`status`、`classification`、`main_result`、`sources`、`uncertainty`、`issues`、`page_reviews`、`run`、`validation`，并在写入后自查。退出码：0 完整，1 部分完成，2 失败。

## 发布事务与可复核边界

- 每次发布到 `--dest` 前，闸门把 `result.json`、`plan.json`、`presentation.pptx`、`presentation.pdf`、`pages/`、`page_map.json`、`coverage.json`、`contract.json`、`validation.json`、`changes.jsonl`、`build_manifest.json`、`render_manifest.json`、`template_map.json`、`page_reviews.json`、`layout_audit.json` 中已存在的项整体移入 `dest/quarantine/<tag>-<stamp>/`，再复制本次运行中经校验的产物；失败发布同样隔离，不残留旧 PDF、PNG、复核、审计或清单。
- `run_gate.py` 调用收尾脚本后同时校验子进程退出码、新 `result.json` 的 `case_id` 和审计绑定；退出码不在 0/1、无新结果或声称完整但审计未绑定当前产物时，不采用旧结果，改走部分发布或失败结果。审计通过时把 `layout_audit.json` 复制到交付目录。
- `manual_publish` 只复制当前运行目录的 `plan.json`、`presentation.pptx`、`page_map.json`、`build_manifest.json`、`changes.jsonl`、`template_map.json` 与去除了渲染通过标记的 `validation.json`/失败态 `render_manifest.json`，其余名字全部隔离。正式入口会包装该函数，从 `plan.json` 与 `page_map.json` 回填逐页 `sources`（含 `source_refs`、图片来源）及页级 `uncertainty`，使缺导出器或依赖时仍保留来源定位。
- **检查点恢复**：构建中途失败且 `presentation.pptx` 未生成时，恢复要求检查点可重开、已完成页数在 1 与 `expected_slides` 之间（不要求相等）；页映射优先取构建运行目录的 `page_map.partial.json`，页数不符或缺失时按检查点页序与计划条目重建并标记 `recovered_from_checkpoint`，写入 `case_id`、`task_refs`、`status=partial`。恢复后仍调用收尾脚本，并由闸门追加 `checkpoint_recovery` 问题强制 `partial`；检查点不可重开或无已完成页时不恢复，按失败结果处置。
- 工作目录 `out-dir` 保留 `runs/`、`quarantine/` 与追加式 `changes.jsonl` 作为审计轨迹；隔离只移动不删除。

## 关键规则

- **证据**：内容页至少一个结构化 `source_refs`；结构性页面用 `"structural": true`。任务约束写成事实时定位到 `task.md`。讲稿不新增无来源事实。脚本校验文件存在与字段格式，不核对数字、图号与论文一致。
- **页型门禁**：默认 `cover`、`conclusion` 在闸门层单点定义，构建前后与收尾共用同一判定；缺页或乱序使结果不为 `complete`。
- **覆盖**：六类要素为 `paper_story`、`page_structure`、`figure_refs`、`narrative_logic`、`template_constraints`、`export_rendering`；覆盖值为计划页号或实际产物名，不引用 `coverage.json` 自身；前三项至少各有一个已构建页。
- **模板继承**：记录实际母版、版式、占位符和几何来源；无法证明继承时写替代说明。
- **版式与审计**：先压缩重复表达并保留数字、限制和不确定性，再调换行、对齐、间距；显式字号不得低于 `min_font_pt`；仍溢出则删减或拆页，固定页数冲突时标部分完成。渲染后必须运行 `audit.py check --invalidate`；正式收尾要求审计通过并绑定当前 PDF 与 page_map 几何，否则不得 `complete`。
- **图表**：只用实际抽取的 PNG/JPEG，保持纵横比和坐标轴、图例、样本信息；图号以源图标识为键，正文与讲稿同步；`page_map.json` 按页内序号绑定每次放置。
- **字体与颜色**：默认继承主题，不写死字体名；检查 `font_preflight` 与 `font_report`，导出后回看实际字形；回退、缺字、裁切或图片丢失须记录影响。
- **洁净复跑**：每次运行使用新工作目录名和洁净解释器环境，不复制上次 `template_map.json`、`render_manifest.json`、`pages/`、`layout_audit.json` 或 `page_reviews.json`。

## 失败分类与处置

`classification` 区分 `missing_material`（输入、模板、源 PDF、图片、任务引用缺失或探测不可读）、`unverifiable`（缺导出器、字体比较无法进行或无法完成必要验证）、`runtime_failure`（缺 Python 依赖、内部产物缺失或运行失败）；正常交付为 `complete` 或 `partial`。`run_gate.py` 修正优先级：`checkpoint_recovery`、`build_failed`、`dependency_missing` 为 `runtime_failure`；`renderer_missing` 为 `unverifiable`；材料探测命中仍为 `missing_material`。

闸门不凭错误文本关键词推断材料缺失。失败时对 `base_pptx` 打开探测、对任务引用与源引用执行存在性与真实可读探测（PDF 打开、读取指定页并渲染低分辨率位图；PPTX 打开；文本 UTF-8 读取非空），命中即 `missing_material`；缺模块与缺导出器按显式探测归类；`page_map.json` 等内部产物缺失归 `runtime_failure`。

- 模板或输入缺失、不可读：`missing_material`，不用猜测内容或自制模板冒充结果。
- Python 模块缺失或导入失败：`runtime_failure`，记录缺失模块与安装建议。
- 缺少 `soffice`/`libreoffice`：`unverifiable`；已有 PPTX、计划和页映射时隔离旧渲染件后发布 `partial`，并回填来源与页级不确定性。
- 缺版式或占位符：选最接近的真实版式；缺正文占位符时在版心内加文本框并记录偏差。
- 适配页有未处置旧对象：构建失败并列出对象 ID、类型和路径。
- 固定页数内仍溢出：保留最后可打开版本并列出冲突页。
- 字体缺失或替换：记录 `missing` 与 `absent_in_pdf` 及影响；无法比较时写未验证。
- 导出失败或 PDF 哈希不符：不发布 PDF/PNG，隔离旧件并发布 `partial`。
- 版面审计失败：保留 PDF/PNG 供诊断但不作为通过件，收尾只能 `partial`；修复对象文本、框体或换行后重建、重渲染、重审计。
- 跳过、缺失或过期审计：正式收尾写 `layout_audit_unbound` 并降级 `partial`，不发布 `complete`。
- 未写复核、复核缺页或 `review_basis` 缺依据：保留已验证的 pptx、渲染件和映射，状态 `partial`；补齐后重新渲染生成新哈希绑定的复核。
- 必需页型缺失或顺序不符：构建标 `incomplete`，收尾只能 `partial`。
- 保存 PPTX 后异常：从最新运行目录恢复可重开的 `checkpoint.pptx` 与已完成页映射（页数可少于计划），补齐映射身份并追加 `checkpoint_recovery`，强制 `partial`；无可重开检查点或无已完成页时按失败处置。
- 计划快照缺失或被改动：缺快照时只从构建运行目录恢复；哈希不一致时不覆盖、不认证为完整交付。
- 任务引用文件变更或不可读：写入 `task_refs_stale`/`task_ref_unreadable`，降级 `partial`。

## 最小调用示例（示例，不是正式结果）

`examples/example.plan.json` 使用 `REPLACE-WITH-CASE-ID`、`REPLACE-WITH-BASE-PPTX.pptx`、`REPLACE-WITH-PAPER.pdf` 以及非标准布局名“示例模板-封面/内容/结论”，运行前必须替换为实际值。

```bash
# 示例：BASE 取实际起始演示文件；PLAN 中的占位符和布局名须先替换
python "$SKILL_DIR/scripts/run_gate.py" inspect --base "$BASE" \
  --out /app/work/example/template_map.json --case /input/case.json --dest /app/work/example_delivery
python "$SKILL_DIR/scripts/run_gate.py" build --plan "$SKILL_DIR/examples/example.plan.json" \
  --sources /input --case /input/case.json --out-dir /app/work/example --dest /app/work/example_delivery
python "$SKILL_DIR/scripts/run_gate.py" finalize --run-dir /app/work/example \
  --plan "$SKILL_DIR/examples/example.plan.json" --case /input/case.json --dest /app/work/example_delivery
python "$SKILL_DIR/scripts/run_gate.py" render --pptx /app/work/example/presentation.pptx \
  --out-dir /app/work/example --page-map /app/work/example/page_map.json \
  --case /input/case.json --dest /app/work/example_delivery
python "$SKILL_DIR/scripts/audit.py" check --run-dir /app/work/example --invalidate
# 示例复核：实际使用时须查看 pages/*.png，按当前哈希写 /app/work/example/page_reviews.json
python "$SKILL_DIR/scripts/run_gate.py" finalize --run-dir /app/work/example \
  --plan "$SKILL_DIR/examples/example.plan.json" --case /input/case.json --dest /app/work/example_delivery
```

示意交付目录（`status=complete` 时；是否生成只能由实际日志证明）：

```text
example_delivery/
  result.json plan.json presentation.pptx presentation.pdf
  pages/page-01.png page-02.png page-03.png
  page_reviews.json page_map.json coverage.json contract.json validation.json
  changes.jsonl build_manifest.json render_manifest.json template_map.json layout_audit.json
```

`partial` 时保留已验证的 pptx、计划快照、映射与清单；硬失败时只发布带 `classification` 的 `result.json`，旧交付均在 `quarantine/` 下。
