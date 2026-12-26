---
name: academic-slide-evidence
description: "把实际论文、数据表与真实模板整理为可编辑学术演示稿并建立页级证据映射；支持模板整稿生成、稳定 page_key 的跨轮历史与页级渲染 diff、局部页—形状/备注受控改写、主线页序门禁、带字母数字边界的数值与单位标签校验及交付闭包核验。适用于学术演示生成与修改；不用于无数据支持的图表重绘、从位图反推数值、论文精读或纯文字润色。"
---

# 证据约束下的学术演示生成与受控编辑

## 用途与边界

用于把论文、研究材料或提纲组织为学术幻灯片，或在既有演示稿上压缩、扩写、换受众、换语言、插入图件、修正模板或导出问题。整稿生成需要真实模板与论文或材料；局部编辑还需要实际起始演示稿。页数、受众、时长、语言、模板与输出字段以实际 `/input/case.json`、`/input/task.md` 和原始 `output_contract` 为准。中间文件放 `/app/work`，交付物放 `/app/output`。本 Skill 不补充材料中不存在的结果，不把位图当作可恢复数据，也不把脚本通过等同于科学正确或成稿可播放。

## 安装、路径与依赖

平台把 Skill 安装在 `/skills/weekly-skill`。脚本从安装目录以绝对路径调用：

```bash
SKILL_DIR=${SKILL_DIR:-/skills/weekly-skill}
python -m pip install -r "$SKILL_DIR/requirements.txt"
```

依赖 Python 3.9+、`python-pptx`、`lxml`、`Pillow`，版本见 `requirements.txt`。真实渲染需要 LibreOffice（`soffice`，可用 `SLIDEKIT_SOFFICE` 或 `--soffice` 指定）与 Poppler（`pdftoppm`、`pdffonts`）。脚本只读本地文件，不联网，`--help` 查看参数。

## 工作流程

### 0. 环境探测与结果初始化

先读取运行时实际可见的 `environment/resources.yaml`。在生成研究内容前初始化可解析的 `partial` 结果：

```bash
python "$SKILL_DIR/scripts/delivery.py" init \
  --case /input/case.json --result /app/output/result.json
python "$SKILL_DIR/scripts/delivery.py" env --out /app/output/environment.json
```

`init` 读取 `output_contract` 并镜像全部字段，写入 `status=partial`、`structure`、`evidence`、`numeric`、`render`、`storyline`、`delivery` 六项 `not_run` 检查和 `uncertainty`。已有结果文件时拒绝覆盖；确需重开才用 `--force`。之后用补丁原子更新：

```bash
python "$SKILL_DIR/scripts/delivery.py" update --case /input/case.json \
  --result /app/output/result.json --patch /app/work/result_patch.json
```

补丁只写要变更的顶层字段，未写字段保留。`env` 记录 Python、实际包版本、工具路径与版本；首次渲染后加 `--render-report` 再运行一次，把 `pdffonts` 结果、渲染报告路径与哈希写入环境清单。缺失工具只记录缺失项，不伪造版本。`pdf-text-tool`、`ocr-tool` 只用于读取材料，OCR 或提取不确定性写入 `uncertainty`；`font-discovery` 可核对模板字体。

### 1. 任务模式与约束

无起始稿或任务要求重排整稿为 `generate`；有起始稿且只授权部分页面或字段为 `local_edit`，不因“优化”“编辑”默认重建；范围无法安全确定时保留原稿并记录未决项。从任务原文提取页数、备注、受众与时长，每项附原文定位，写入 `/app/output/requirements.json`：

```json
{
  "case_id": "实际案例标识",
  "mode": "local_edit",
  "page_count": {"value": 12, "source": "task.md 原文定位"},
  "notes": {"required": true, "source": "task.md 原文定位"},
  "audience": {"value": "组会导师与同行", "source": "task.md 原文定位"},
  "duration": {"value": 10, "unit": "min", "source": "task.md 原文定位"}
}
```

`mode` 必须为 `generate` 或 `local_edit`。数值未规定时填 `null`，`source` 必填；`notes.required` 为布尔值或 `null`；`page_map.notes` 始终是字符串。

### 2. 页级证据、主线页序与逐项回查

先提取研究问题、方法、结果、比较和限制，再写页面主张。`page_map.json` 顶层有 `case_id`、`storyline` 和 `pages`。`storyline` 含 `mainline`、`audience_fit`、`duration_fit` 与按页序覆盖全部页面的 `arc[].function`；每页含 `page`、`slide_id`、`role`、`claim`、`order_rationale`、`texts`、`notes`、`images`、`evidence`。非 `organization` 页必须有 `claim` 和文本、数值、表格或图件来源证据；缺 `order_rationale`、孤页或无来源证据不得通过。

先对最终演示稿运行：

```bash
python "$SKILL_DIR/scripts/layoutscan.py" --pptx /app/output/deck.pptx \
  --out /app/output/deck_facts.json
python "$SKILL_DIR/scripts/pagegate.py" \
  --map /app/output/page_map.json --pptx /app/output/deck.pptx \
  --requirements /app/output/requirements.json \
  --out /app/output/pagegate_report.json
```

将 `layoutscan.py` 的 `texts`、`notes`、`images` 原样写入 `page_map`；`texts` 按形状树顺序列出非空文字框，排除日期、页脚、页码占位符，表格按行内制表符、行间换行展开；`images` 为嵌入图片 sha256 前 20 位十六进制列表。

每个证据项有全稿唯一 `id`。文本证据用材料标识、页码（注明物理页或印刷页）、章节和短引文，转述不得伪装成引文。图件证据给 `asset`、`figure_no`、`caption`；位图只引用原图，重绘须登记 `redrawn`、`data_source`、`binding`。所有被引图件先复制到 `/app/output/assets/`，`asset` 用相对 `page_map.json` 的路径；`delivery.py verify` 拒绝指向输出目录外的资产。图件资产哈希必须等于该页某张嵌入图片的哈希。标题、目录、章节分隔页标为 `organization`，不伪造论文引文。

提交前对每个 `text`、`number`、`table`、`figure` 证据逐条回查实际材料，写入 `/app/output/source_recheck.json`：`entries[]` 以 `evidence_id` 对应证据 `id`，`page`、`checked_against`、`result`（`match`/`mismatch`/`unverified`）和 `note` 必填；实质证据必须且只能有一条 `match`。

### 3. 数值与标签的完整印刷形式

`number` 与 `table` 证据必须给出 `value`、`as_printed` 和 `unit_status`；`table` 另有 `quote` 或 `cells`。`value` 使用小数点且不含千分位。`as_printed` 只承载一个数值 token 及其紧邻后缀，前缀仅允许比较或估计符号。`unit_status=unit` 时 `unit` 非空，后缀若存在必须与 `unit` 相同；`dimensionless`、`count`、`probability` 时 `unit` 为空字符串并给出印刷标签 `quantity`。合法后缀为 `%`、`‰`、`‱`、`°`、`°C`、`°F`、`℃`、`℉`、`×`，或与 `unit` 完全相同的单位写法。

页面文字块或备注必须与标签同块出现完整印刷 token。`81.2%` 不能写成 `81.2` 或 `81.2‰`；`F1=0.921` 写 `as_printed: "0.921"`、`quantity: "F1"`，页面需同时出现 `0.921` 与 `F1`。`Top-1=81.2%` 写 `as_printed: "81.2%"`、`quantity: "Top-1"`。标签按字母数字边界匹配，`F10` 不满足 `F1`，`Top-10` 不满足 `Top-1`，`Top-1.5` 也不满足 `Top-1`；标签须作为独立术语出现。`128 ms` 若 `as_printed: "128"`、`unit: "ms"`，页面须以可选空格紧邻写为 `128 ms`，不能只在别处出现 `ms`。`92.40%` 写成 `92.4%`、`128 ms` 写成 `128 s` 均失败。原文以逗号作小数时加 `"decimal_comma": true`。

对最终演示稿运行独立数值门禁：

```bash
python "$SKILL_DIR/scripts/numericgate.py" \
  --map /app/output/page_map.json --pptx /app/output/deck.pptx \
  --out /app/output/numeric_report.json
```

`checkmap.py` 负责页文字、备注、嵌入图与证据字段绑定；`numericgate.py` 负责完整 `as_printed`、后缀、字母数字边界、紧邻单位或 `quantity` 标签。两者共用 `numericgate.validate_numeric`，缺一不得判 `complete`。反例见 `tests/test_label_boundaries.py`。

### 4. 模板版式扫描与整稿生成

```bash
python "$SKILL_DIR/scripts/layoutscan.py" --pptx /app/work/template.pptx \
  --out /app/output/template_layouts.json
```

`usable_layouts` 给出可用版式 `ref`、占位符 `placeholder_idx` 与类型；`has_notes_master` 指示备注母版。`deck_spec.json` 只接受这些版式与编号，每页有全轮唯一的 `page_key`，`texts` 键必须是实际占位符编号，`pictures` 只用于图片占位符，`notes` 写入备注。`page_key` 是逻辑页身份；PPTX 每轮重建会重新分配 `slide_id`。延续页沿用旧键，拆页时原页保留旧键、新页用新键，合并时保留一个键并说明另一键被移除，重排时键随页移动。

`build` 在模板已有幻灯片且未给 `--clear` 时直接失败，不写入输出或历史；只有任务允许丢弃模板示例页时才加 `--clear`。版式、占位符或图片缺失时记录缺失，不静默换版式或缩字。

```bash
python "$SKILL_DIR/scripts/deckguard.py" build --template /app/work/template.pptx \
  --spec /app/work/deck_spec.json --out /app/output/deck.pptx \
  --report /app/output/build_report.json --clear \
  --history-dir /app/output/history --round 1
```

`--history-dir` 与递增 `--round` 保存 `generate_rN/deck.pptx`、`deck_spec.json`、`build_report.json`；第 2 轮起归档 `previous_deck.pptx` 与 `previous_build_report.json`。同一轮目录已存在时拒绝覆盖。每轮 `build` 后立即用该轮归档 spec 渲染：

```bash
# 第 1 轮
python "$SKILL_DIR/scripts/render.py" --deck /app/output/deck.pptx \
  --outdir /app/output/history/render_r1 \
  --keys-from /app/output/history/generate_r1/deck_spec.json
# 第 r 轮（r>1）
python "$SKILL_DIR/scripts/render.py" --deck /app/output/deck.pptx \
  --outdir /app/output/history/render_r$r \
  --keys-from /app/output/history/generate_r$r/deck_spec.json \
  --baseline-dir /app/output/history/render_r$((r-1))
```

最终渲染报告取 `history/render_r<N>/render_report.json`。生成后从最终 `build_report.json` 回填 `page_map.slide_id`，再对最终稿运行 `layoutscan.py` 回填 `texts`/`notes`/`images`。

`generate` 的 `change_log.json` 顶层有 `case_id` 与 `entries`；第 1 轮可为空，第 2 轮起每轮至少一条，字段为 `round`、`reason`、`source`、`spec`，`spec` 指向该轮归档 spec。`checkmap.py --history-dir` 校验轮次连续、归档文件、渲染页键、基线哈希、增删页与重排声明、共有页逐页比较；`delivery.py verify` 另核对 `previous_deck.pptx` 哈希。

### 5. 局部编辑、回退与渲染链

先把起始稿复制到 `/app/output/deck.pptx`，建立不可变基线和整稿渲染，再在副本上做页—对象事务编辑。局部编辑不改页序与页集合，渲染时省略 `--keys-from`：

```bash
python "$SKILL_DIR/scripts/deckguard.py" snapshot --pptx /app/output/deck.pptx \
  --out /app/output/history/baseline_r0.json
python "$SKILL_DIR/scripts/render.py" --deck /app/output/deck.pptx --outdir /app/output/render_r0
cp /app/work/edit_plan_r1.json /app/output/history/edit_plan_r1.json
python "$SKILL_DIR/scripts/deckguard.py" apply --pptx /app/output/deck.pptx \
  --plan /app/work/edit_plan_r1.json --report /app/output/edit_report_r1.json \
  --rollback /app/output/history/deck.rollback_r1.pptx
python "$SKILL_DIR/scripts/render.py" --deck /app/output/deck.pptx \
  --outdir /app/output/render_r1 --baseline-dir /app/output/render_r0
```

计划定稿后必须归档为 `/app/output/history/edit_plan_rN.json`；`apply` 不会自动搬运计划。`checkmap.py` 要求该归档存在、位于输出目录，并把计划中的 `mode`、`scope`、`edits` 与 `edit_report_rN.json` 的操作、对象、理由、来源和结果逐条对账；缺计划、计划在输出目录外或内容不对账均失败。

`edit_plan.scope.targets` 每项为 `{"slide":"<slide_id>","shape_id":"12","field":"text"}` 或 `{"slide":"<slide_id>","field":"notes"}`；`slide` 是实际 `slide_id`。`apply` 只支持 `set_text` 与 `set_notes`，要求段落数一致且已有 run，保留段落格式；不能增删段落或新建备注页。回退副本不得等于演示稿。提交前比较规范化结构、受保护部件、清空文字后的整页结构摘要和非授权内容；版面、母版、主题、媒体、关系、图表、非授权页或形状变化均阻断，越界不提交。

每轮追加到 `change_log.json` 的 `entries`：`round`、`target`、`op`、`reason`、`source`、`before`、`after`；顶层 `case_id` 与 `page_map` 一致。`checkmap.py` 按轮次、目标、操作、理由、来源和前后内容与 `edit_report_rN.json` 精确对账。渲染哈希链必须满足 `baseline_r0.json` 等于 `render_r0`，每轮 `before_sha256`/`after_sha256` 首尾相接，最终演示稿等于最后一轮渲染；任一页未比较、增删页或哈希断链均失败。

局部编辑完整接口示例（占位示意，须替换）：

```json
{
  "mode": "local_edit",
  "scope": {"targets": [
    {"slide": "实际 slide_id", "shape_id": "12", "field": "text"},
    {"slide": "实际 slide_id", "field": "notes"}
  ]},
  "edits": [
    {"op": "set_text", "slide": "实际 slide_id", "shape_id": "12",
     "paragraphs": ["示例新段落一", "示例新段落二"],
     "reason": "压缩方法页并保留限制条件", "source": "task.md 第3条"},
    {"op": "set_notes", "slide": "实际 slide_id",
     "text": "示例新讲稿第一段\n示例新讲稿第二段",
     "reason": "更新讲稿以匹配页面压缩", "source": "task.md 第4条"}
  ]
}
```

### 6. 渲染、目视检查与门禁

整稿渲染在 `history/render_rN/`，局部编辑在 `render_r0/`、`render_rN/`；前后使用同一工具与字体条件。逐页查看 `page-*.png`，检查溢出、裁切、图片缺失、字体替换、页脚与模板约束，写入 `/app/output/visual_review.json`：`case_id`、`method`、`deck_sha256` 抄自最终渲染报告、`pages[]` 逐页连续且 `checked=true`；`issues` 只记未解决问题，任一页未记录或有未解决问题时 `render` 不得 `passed`。

逐页检查后运行：

```bash
python "$SKILL_DIR/scripts/pagegate.py" \
  --map /app/output/page_map.json --pptx /app/output/deck.pptx \
  --requirements /app/output/requirements.json --out /app/output/pagegate_report.json
python "$SKILL_DIR/scripts/checkmap.py" --map /app/output/page_map.json \
  --pptx /app/output/deck.pptx --requirements /app/output/requirements.json \
  --recheck /app/output/source_recheck.json --changes /app/output/change_log.json \
  --history-dir /app/output/history --run-log /app/output/run_log.jsonl \
  --out /app/output/checkmap_report.json
python "$SKILL_DIR/scripts/numericgate.py" --map /app/output/page_map.json \
  --pptx /app/output/deck.pptx --out /app/output/numeric_report.json
```

`checkmap.py` 的 `--edit-report` 对局部编辑逐轮传入，名称必须为 `edit_report_rN.json`。整稿缺 `--history-dir` 或局部编辑缺报告、计划归档、哈希断链时失败。`--run-log` 指向的日志必须非空、每行是含非空 `step` 的 JSON 对象，经 `contractcheck.py log` 写入；空日志或无效行阻断 `evidence`。`pagegate_report.json` 对应 `storyline` 检查；`checkmap_report.json` 对应 `evidence`；`numeric_report.json` 对应 `numeric`。LibreOffice 导出只是代理，不保证 PowerPoint 兼容。

### 7. 交付闭包与 `complete` 硬门禁

建立 `page_map`、完成渲染与目视检查后执行：

```bash
python "$SKILL_DIR/scripts/delivery.py" env \
  --out /app/output/environment.json \
  --render-report /app/output/history/render_r<N>/render_report.json
python "$SKILL_DIR/scripts/delivery.py" verify \
  --result /app/output/result.json --out /app/output/delivery_report.json
```

`delivery.py env` 必须使用最终渲染报告；`contractcheck.py` 会核对环境清单、最终渲染报告路径与哈希、`deck_sha256`、`pdf_fonts` 非空以及实际 `soffice`/`pdftoppm` 记录，缺项不得 `complete`。`delivery.py verify` 通过后，将 `delivery` 写入 `result.json` 的 `checks` 并令 `state=passed`，将 `delivery_report.json` 写入 `deliverables`；未通过时记录 `failed` 及 `detail`。

`result.json` 顶层镜像当前案例 `output_contract` 全部字段，含实际 `case_id`；`deliverables` 只列输出目录内实际已生成文件；`checks` 至少含 `structure`、`evidence`、`numeric`、`render`、`storyline`、`delivery`，状态只用 `passed`/`failed`/`not_run`。`passed` 项提供同目录报告路径，`render` 另提供 `visual_review`。状态取 `complete`/`partial`/`unable`/`failed`；只有六项检查全部 `passed`、所有列出的检查均 `passed`、`deliverables` 含 `deck`、`page_map`、`source_recheck`、`change_log`、`run_log`、`visual_review`、`delivery_report` 时才可 `complete`。最后运行：

```bash
python "$SKILL_DIR/scripts/contractcheck.py" check --case /input/case.json \
  --result /app/output/result.json --out /app/output/contract_report.json
```

运行日志用 `contractcheck.py log` 记录；`--metrics` 只作自报工作量，不是效率证明：

```bash
python "$SKILL_DIR/scripts/contractcheck.py" log --path /app/output/run_log.jsonl \
  --step render_r1 --tool render.py --exit 0 \
  --artifact /app/output/render_r1/render_report.json
```

## 最小调用示例（接口示例，非正式案例结果）

以下路径、版式和 JSON 值均为**接口示例**，不是正式案例结果。

整稿链路：`delivery.py init` → `env` → `layoutscan` → 写 `requirements`、`deck_spec` 与稳定 `page_key` → 确认模板为空或任务允许 `--clear` → `build --history-dir ... --round 1` → `render --keys-from history/generate_r1/deck_spec.json` → 第 2 轮递增 `--round 2`，用 `history/render_r1` 作基线 → 记录 `change_log` → 回填 `page_map`、`storyline`、`order_rationale` → 逐页目视 → `pagegate` → `checkmap --history-dir --run-log` → `numericgate` → `delivery.py env --render-report history/render_rN/render_report.json` → `delivery.py verify` → 更新 `result.json` → `contractcheck check`。每阶段用 `delivery.py update` 原子写结果。

局部编辑链路：`init` → 复制起始稿 → `snapshot` → `render_r0` → 写 `edit_plan_r1.json` 并复制到 `history/edit_plan_r1.json` → `apply --plan ... --report edit_report_r1.json --rollback history/deck.rollback_r1.pptx` → 追加 `change_log` → 回填 `page_map` → `render_r1 --baseline-dir render_r0` → 逐页目视 → `pagegate` → `checkmap --history-dir --run-log --edit-report edit_report_r1.json` → `numericgate` → `delivery.py env --render-report render_r1/render_report.json` → `delivery.py verify` → 更新结果 → `contractcheck check`。多轮继续生成 `edit_report_r2.json`、`render_r2`，并归档 `edit_plan_r2.json`。

【示例】契约完整的初始 `result.json` 顶层（字段名依实际契约，值仅为占位）：

```json
{
  "case_id": "示例标识",
  "status": "partial",
  "checks": [
    {"name": "structure", "state": "not_run", "detail": "尚未执行"},
    {"name": "evidence", "state": "not_run", "detail": "尚未执行"},
    {"name": "numeric", "state": "not_run", "detail": "尚未执行"},
    {"name": "render", "state": "not_run", "detail": "尚未执行"},
    {"name": "storyline", "state": "not_run", "detail": "尚未执行"},
    {"name": "delivery", "state": "not_run", "detail": "尚未执行"}
  ],
  "deliverables": {},
  "uncertainty": ["初始化：尚未生成或核验交付物"],
  "updated_at": "示例时间戳"
}
```

合成冒烟入口仅验证接口链路，不是案例结果：

```bash
python "$SKILL_DIR/scripts/smoke.py"
```

## 失败处置

- 材料缺失或不可读：停止生成研究内容，列出缺失对象并置 `unable`；保留已初始化结果。
- `result.json` 更新中断：用 `delivery.py update` 重试；不用 shell 重定向直接覆盖，避免截断 JSON。
- `pagegate` 报弧线缺页、排序理由缺失、非组织页无来源证据或页数不符：补齐或调整；不得把孤页标为完成。
- `checkmap` 报页文字、备注、嵌入图或映射不一致：先修正演示稿或映射并重跑，不得只改报告。
- `numericgate` 报完整印刷 token、后缀、单位或标签不符：回查原文并修正页面或证据；不得将含数字标签写入 `as_printed`。
- 模板已有示例页且未给 `--clear`：`build` 前置拒绝；任务不允许丢弃示例页时改用局部编辑或同样式空模板。
- 第 2 轮起缺少上一轮输出、报告或历史目录：前置拒绝；不得跳过轮次。
- 模板槽位不足或页数冲突：停止当前页面，不静默缩字、删证据或超页。
- 位图无法取数：引用原图并注明未重绘；不得补造数据。
- 图件资产仍在 `/app/work` 或输出目录外：复制到 `/app/output/assets/` 并更新映射。
- 字体缺失：记录实际替代；不符合模板要求时标记失败。
- 渲染器不可用或导出失败：保留可编辑文件与结构记录，视觉检查记 `not_run` 或 `failed`，状态降级；环境清单仍记录缺失工具。
- 渲染页数少于演示稿页数：视为导出缺页，修复后重新渲染。
- 整稿缺 `page_key`、重复键或历史哈希不符：修复真实 spec、渲染与归档，按新轮次重建；不得覆盖历史或替代基线。
- 局部编辑出现受保护部件、整页结构或备注格式变化：不提交修改，检查回退副本并缩小范围；无法隔离原因时停止继续编辑。
- `previous_deck.pptx` 或回退副本哈希不符：暂停继续编辑，从可用归档恢复并重建哈希链；不得声称可回退。
- 局部编辑计划未归档、在输出目录外或与编辑报告不对账：补齐真实计划或修正报告，不得绕过 `checkmap` 的 `--history-dir`。
- `run_log.jsonl` 缺失、为空或含无效行：用实际步骤补齐；不得手写未执行的记录。
- 目视发现溢出、裁切、缺图或字体替换：修复后重新渲染并更新 `visual_review.json`；演示稿更新后旧报告哈希失效。
- `environment.json` 缺少最终渲染报告、字体清单不完整或与交付稿哈希不一致：`complete` 不得通过；补齐真实环境记录。
- 输出契约无法完全满足：保留已生成产物，逐项说明缺失及原因，状态如实降级；`deliverables` 不列未生成文件。

## 自检顺序

1. `result.json` 已尽早初始化，含 `case_id`、全部 `output_contract` 字段、六项 `not_run` 检查、`deliverables`、`uncertainty`；后续用 `delivery.py update` 原子更新；初始状态保持 `partial`。
2. `requirements.json` 的 `mode`、页数、备注、受众与时长均有原文依据；未规定值为 `null`；`page_map.notes` 为字符串。
3. `page_map.json` 有 `storyline`，`arc` 覆盖 `1..N`；每页有 `role`、`claim`、`order_rationale`；非组织页有来源证据；页数等于演示稿页数与任务要求；`pagegate` 通过。
4. 模板非空时已确认任务允许 `--clear`；每轮 spec 页面有唯一 `page_key`；`generate_r1..N` 连续且每轮有 deck、spec、build report，`r>1` 有上一轮归档。
5. 每轮渲染到对应目录，`r>1` 使用上一轮基线；基线哈希、增删页、重排与共有页比较完整；最终渲染与最终演示稿哈希一致。
6. 局部编辑有 `baseline_r0.json` 与 `render_r0`；每轮 `history/edit_plan_rN.json` 已归档并与 `edit_report_rN.json` 的操作、对象、理由、来源和结果逐条一致；报告按 `edit_report_rN.json` 命名且轮次连续；哈希链首尾相接，每轮比较覆盖全部页且无增删页；最终演示稿等于最后一轮渲染。
7. `page_map` 页序连续，`slide_id` 与实际页一致，`texts`/`notes`/`images` 与演示稿一致；证据 `id` 唯一；数值字段、表格和值、图件嵌入与回查均满足 `checkmap`。
8. `numericgate` 通过：完整 `as_printed` 与合法后缀出现在同一文字块或备注，单位或 `quantity` 同块；`81.2%` 不会以 `81.2` 或 `81.2‰` 通过；`F1` 不匹配 `F10`，`Top-1` 不匹配 `Top-10`。
9. `source_recheck.json` 覆盖全部 `text`/`number`/`table`/`figure` 证据且均为 `match`。
10. `change_log.json` 完整；整稿每轮有原因、来源与可匹配的归档 spec；局部编辑 `round` 为正整数，目标与编辑报告逐条对账。
11. 局部编辑无越界结构差异，回退副本哈希等于 `before_sha256` 且可打开。
12. 渲染报告为 `rendered`，含当前 `deck_sha256` 与 `deck_slides`；PDF 与逐页 PNG 存在且页数相等；目视记录哈希一致、覆盖全部页、`checked=true` 且无未解决问题。
13. `environment.json` 含实际包、工具与最终渲染报告字体清单；`delivery_report.json` 为 `ok=true` 并列入 `checks` 与 `deliverables`。
14. `run_log.jsonl` 非空、逐行可解析且含非空 `step`；`contractcheck` 通过：契约字段、六项必需检查、报告哈希、页数、目视记录与交付物一致；任一缺失保持 `not_run`/`failed`，状态不得 `complete`。

## 已知限制

- `pagegate` 只检查弧线覆盖、排序理由、孤页、页数和数值标签语法，不判断主线取舍、页序优劣或受众与时长分配。
- `apply` 只处理已有文字段落与已有备注段落，不新增形状、段落、页面或图片；换版式、增段、补占位符或无备注页新建备注需重新生成。计划归档由工作流显式复制，不由 `apply` 自动完成。
- `build` 不在模板示例页上追加页面；非空模板必须显式 `--clear`。
- `page_key` 是作者声明的逻辑身份；检查器核对跨轮键的增删、重排与基线哈希，不证明两页语义相同。
- `checkmap` 绑定文字、备注和嵌入图哈希，不验证科学含义、图片内容或版式正确性；计划归档对账验证的是计划与编辑报告一致，不证明编辑理由真实或编辑质量充分。
- `numericgate` 核对完整印刷 token、合法后缀、字母数字边界、紧邻单位或 `quantity` 标签，不解析单位换算、语义或不等式科学含义；`as_printed` 空格归一后按原样匹配，排版空格差异会导致失败，应按实际印刷形式修正证据或页面。边界不解释大小写、同义标签或中文别名。
- 受保护部件与结构摘要能检出图表、关系、版式、背景和形状结构变化，但不证明未变化部件语义正确。
- 像素 diff 对渲染器版本、字体替换和抗锯齿敏感，仅用于定位变化，不是样式或科学证明。
- `delivery.py verify` 与 `contractcheck.py` 校验结果生命周期、资产、哈希链、环境与报告结构，不验证 Agent 记录的理由、回查或目视判断是否真实发生；`run_log` 非空校验也不证明其中步骤真实执行。
- `smoke.py` 只创建合成占位文本，明确不是正式案例结果；缺少 LibreOffice/Poppler 时渲染记 `not_run`。
- LibreOffice 导出是视觉检查代理，未在目标应用打开检查时不得声称已验证播放兼容。
- 本 Skill 不运行基准测试，不声称质量或效率增益；对照结果只能来自真实同条件运行。
