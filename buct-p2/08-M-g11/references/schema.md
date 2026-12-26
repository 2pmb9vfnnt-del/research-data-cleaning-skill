# 内部数据结构（schema 1.2，兼容扩展）

字段与 `output_contract` 冲突时以合同为准，在适配层映射并保留原字段名。

## constraints.json

```json
{
  "case_id": "string",
  "slide_count": 12,
  "slide_count_mode": "exact|max",
  "slide_count_note": "task rule, e.g. title not counted",
  "duration_seconds": 600,
  "duration_mode": "exact|max",
  "min_effective_dpi": 96,
  "required_start_slides": [{"start_slide_id": "1", "allowed_actions": ["keep"], "note": "must remain"}]
}
```

`slide_count` 只与 `counts_toward_slide_total=true` 的页数比较；`duration_seconds` 只与 `counts_toward_time=true` 的秒数比较。`allowed_actions` 取 `keep|edit|move`；存在该项时须提供 baseline。`min_effective_dpi` 仅在任务、模板或明确审查规则给出时填写。

## evidence_map.json

```json
{
  "case_id": "string",
  "sources": [{"source_id":"P1","path":"input/paper.pdf","sha256":"hex","document_type":"paper|template|start_deck","read_status":"read|partial|unreadable","notes":""}],
  "evidence": [{
    "evidence_id":"E01","source_id":"P1","pdf_page":3,"printed_page":"2",
    "section":"Results","label":"Fig. 2","locator":"optional free text",
    "evidence_type":"main_result|method|limitation|prior_work|schematic|background|data",
    "excerpt":"short quotation or caption anchor","values":"number, unit, condition",
    "asset_ids":["A01"],"supports_claim":"claim this evidence supports",
    "confidence":"high|medium|low","uncertainty":[]
  }]
}
```

证据至少有一个定位：`pdf_page`、`printed_page`、`section`、`label` 或 `locator`。缺失字段留空，不补造。

## page_plan.json

顶层 `case_id`、`slides`、可选 `total_seconds`。每页字段：

| 字段 | 说明 |
|---|---|
| `slide_id` | 唯一 ID |
| `purpose` | `title, outline, agenda, question, gap, method, result, discussion, limitation, conclusion, closing, acknowledgment, references, divider, appendix` |
| `assertion_title` | 表达该页主张的标题 |
| `claim` | 该页要听众记住的一个主要判断 |
| `evidence_ids` | 可解析证据 ID；非结构且非 `keep` 页必须有 |
| `source_anchors` | 结构化锚点列表，每个至少一个定位字段并匹配本页证据 |
| `source_labels` | 页面来源标注对象列表，`{"text":"...","anchor":0}` |
| `on_slide_text` | 页面实际短语列表 |
| `visual_assets` | 资产对象列表 |
| `layout_id` | 模板实际布局编号或 `slideLayoutN.xml` |
| `speaker_notes` | 不逐句复述页面的讲解备注 |
| `transition` | 与下一页的衔接 |
| `qa_backup` | 被追问时可回查的证据或说明 |
| `target_seconds` | 计划秒数 |
| `weight` | 计入时长时的正权重 |
| `time_rationale` | 权重和取舍理由 |
| `counts_toward_time` | 默认 true；false 时 `target_seconds=0` |
| `counts_toward_slide_total` | 默认 true；false 时不计入页数约束 |
| `start_origin` | 可空；`{"start_slide_id":"1","action":"keep|edit|move"}` |
| `priority` | `core|support|optional` |
| `status` | `planned|drafted|rendered|verified|blocked` |
| `uncertainty` | 未决或限制列表 |
| `science_check` | 非结构且非 `keep` 页必需，见下 |

结构页 `title|outline|agenda|closing|acknowledgment|references|divider` 可不要求内容证据。`keep` 页不要求新证据锚点或 `science_check`，但计划文本须与基线文本精确一致且页序位置不变。`keep` 页还须保持表格单元格文本、无文字矢量形状集合和外链关系目标集合不变。`blocked` 页使计划检查失败。

### science_check

```json
{
  "numbers_units": [{"on_slide":"12.4%","source":"12.4%","location":"Fig. 2 (p. 3)","evidence_id":"E01","result":"match"}],
  "method_names": [{"on_slide":"XGBoost","source":"XGBoost","location":"Methods (p. 2)","evidence_id":"E02","result":"match"}],
  "attribution": {"types":["own_result"], "note":"本文结果，不是示意图或他人结果"}
}
```

`numbers_units` 和 `method_names` 为列表，可为空；`result` 取 `match|rounded|converted|not_applicable`，非 `match` 必须有 `note`。`on_slide` 须是页面实际显示的精确值或方法名，且在标题或 `on_slide_text` 中以完整 token 出现；`source` 是对应原文值或名称；`location` 是论文定位；非 `not_applicable` 项须有本页存在的 `evidence_id`。`numbers_units` 在 `result=match` 时按保留符号、小数点与单位的结构化形式比较，单位区分大小写，`124` 与 `12.4%`、`-3` 与 `3`、`3` 与 `3%`、`3 m` 与 `3 M` 均不相等；`method_names` 按保留标点的紧凑文本比较。标题和正文中每个数字（忽略图/表/式编号）须被某个非 `not_applicable` 项覆盖。`attribution.types` 取 `own_result|prior_work|schematic|background|not_applicable`，`note` 必填。比较前统一空白及减号、破折号写法。此字段是人工复核记录，不由脚本证明科学正确。

`check_science.py --evidence` 还会核验每个非 `not_applicable` 项的 `location`：若引用页码，须等于证据 `pdf_page`（证据缺页码则失败）；若引用图/表/式编号，须与证据 `label` 规范化一致；整体至少命中证据的页码、图表编号、章节或 `locator` 之一。报告记录当前 `plan_sha256` 与 `evidence_sha256`。

### source_anchors 与 source_labels

```json
[{"source_id":"P1","pdf_page":3,"printed_page":"2","section":"Results","label":"Fig. 2"}]
```

每个锚点必须逐项匹配本页某条证据的对应字段；错图号或错页码必须无法匹配。

```json
[{"text":"Source: Fig. 2 (p. 3)","anchor":0}]
```

`anchor` 是 `source_anchors` 的零基索引；每个非结构非 `keep` 页的每个锚点至少被一个标注引用。标注 `text` 必须含锚点 `label` 的规范化文本。`p. N`、`pp. N-M`、`page N` 或 `第N页` 均指 PDF 物理页；只要标注含页码，锚点就必须有 `pdf_page` 且每个页码值都等于它。印刷页码只写锚点。

### visual_assets

```json
[{
  "asset_id":"A01","kind":"figure_result|table_result|schematic|formula|photo|other",
  "object_type":"image|native_table","evidence_id":"E01",
  "source_anchor":{"source_id":"P1","pdf_page":3,"label":"Fig. 2"},
  "shape_name":"","crop_or_transform":"none","asset_sha256":"64-hex-or-empty"
}]
```

`image`：`rendered|verified` 时必须提供 64 位十六进制媒体哈希；`audit_deck.py` 对非 `keep` 页双向核对，`edit`/`move` 起始页先扣除基线同哈希继承装饰，再核对新增图片。`native_table`：`shape_name` 必填，`asset_sha256` 必须为空；新增未登记表格按 error 阻断，继承起始表格豁免。资产 `source_anchor` 必须匹配其证据且是页面锚点子集。`schematic` 证据不得登记为结果图。

## template_baseline.json

由 `audit_deck.py --template ... [--start-deck ...] --write-baseline` 生成，记录页面尺寸、模板部件原始与规范化 XML 哈希、`allowed_changed_parts` 和 `start_slides`。每个起始页记录：

```json
{"start_slide_id":"1","position":1,"part":"ppt/slides/slide1.xml","layout":"ppt/slideLayouts/slideLayout1.xml",
 "sha256":"64-hex","text_blocks":["..."],"images":{"<sha256>":1},
 "tables":["Table 1"],"table_contents":["cell|cells\nrow2|cells"],
 "vector_shapes":["canonical-xml-sha256"],"external_objects":["https://..."]}
```

`position` 是绝对页序，`keep` 页必须保持。`text_blocks` 只收集非表格文本形状；`table_contents` 按文档顺序记录表格行与单元格文本；`vector_shapes` 记录无文字非图片、非表格形状的规范化 XML 哈希；`external_objects` 记录页面关系中的外链目标。三项共同用于 `keep` 等值核对。`images` 是图片媒体哈希计数，也是 `edit`/`move` 页继承装饰扣除依据。只有任务明确授权修改字体或主题时，才能把对应部件加入允许列表。原始哈希不同而规范化哈希一致时只记 `info`。

## render_record.json

```json
{
  "status":"pass","deck":"/app/output/deck.pptx","deck_sha256":"64-hex",
  "pdf":"/app/output/deck.pdf","page_count":12,
  "pages":[{"page":1,"png":"/app/output/previews/slide-001.png"}],
  "tool":{"name":"actual renderer","version":"actual version"}
}
```

`check_result.py` 在 `complete` 时要求：`status=pass`；渲染工具名和版本非空；PDF 存在非空；`page_count` 为正整数且等于 `pages` 数量；页号恰为 `1..page_count`；每页 PNG 存在非空；`deck_sha256` 与当前 PPTX 文件哈希一致；`render_record.deck` 必须与结果声明的主 deck 指向同一实际文件。

## visual_review.json

逐页视觉复核或人工抽查后的记录。由复核者按实际 PNG 填写，不以自动几何检查替代：

```json
{
  "status":"pass","deck_sha256":"64-hex",
  "pages":[
    {"page":1,"png":"/app/output/previews/slide-001.png","png_sha256":"64-hex","reviewed":true,"issues":[]},
    {"page":2,"png":"/app/output/previews/slide-002.png","png_sha256":"64-hex","reviewed":true,
     "issues":[{"type":"overlap","disposition":"resolved","note":"调整文本框后重新导出"}]}
  ]
}
```

`check_result.py` 在 `complete` 时要求：`status=pass`；`deck_sha256` 等于当前渲染 deck 哈希；页面覆盖 `1..render_record.page_count` 且不重复；每页 `reviewed=true`；`png` 存在非空且 `png_sha256` 匹配文件；每页 `issues` 为列表，问题项含 `type`、`disposition`、`note`。`disposition` 取 `resolved|false_positive|accepted`；越界、裁切、重叠、缺字、字体缺失或替换等异常不得以 `accepted` 放行，须修改后记为 `resolved`，或提供具体 `note` 记为 `false_positive`。未记录该文件或存在未解决项时不得标记 `complete`。

## exact_text_check.json

由 `check_exact_text.py --deck --plan --report` 生成，记录 `case_id`、`plan_sha256`、`deck_sha256`、`errors`、`slides` 和 `summary.ok`。它按宽松空白但保留大小写、百分号、符号和单位的方式核对计划标题、`on_slide_text` 与来源标注出现在对应页面。`check_result.py` 在 `complete` 时强制该文件存在、`summary.ok=true`、`errors` 为空、`slides` 非空，且两个哈希分别等于当前 `page_plan` 与结果主 deck；文件变动后须重跑。

## contract.json

从 `output_contract` 提取，字段路径用点号表示。

```json
{
  "case_id":"string",
  "primary_deck_field":"artifacts.deck",
  "required_fields":["case_id","status","artifacts.deck","evidence_map"],
  "required_present_fields":["open_issues","change_record"],
  "allowed_status":["complete","partial","failed"],
  "require_checks":["validation.plan","validation.deck","validation.science","validation.visual"],
  "require_change_record":true,
  "required_artifact_paths":["/app/output/deck.pptx","/app/output/evidence_map.json"]
}
```

`primary_deck_field` 可省略，默认依次寻找 `artifacts.deck`、`artifacts.editable_deck`、`artifacts.presentation`、`deck`。`required_fields` 要求存在且非空；`required_present_fields` 只要求键存在；`require_checks` 在 `complete` 时必须全部 `pass`，在 `partial` 时允许 `pass|not_run|not_applicable`、不允许 `fail`。结果中任何以输出目录为前缀、带文件后缀的字符串路径都会检查存在。`complete` 额外强制要求 `validation.render=pass`、`validation.science=pass`、`validation.visual=pass`、科学报告与严格文本报告通过且哈希对应当前文件，逐页渲染记录和视觉复核记录通过，存在非空 PDF/PNG，结果主 deck 与渲染 deck 为同一实际文件，`open_issues` 为空且 `change_record` 非空。计划与证据文件可由 `--plan`、`--evidence`、结果中的 `page_plan`/`evidence_map` 字段或输出目录默认路径提供。

## result.json 推荐字段

```json
{
  "case_id":"string",
  "status":"complete|partial|failed",
  "artifacts":{"deck":"/app/output/deck.pptx","pdf":"/app/output/deck.pdf"},
  "page_plan":"/app/output/page_plan.json",
  "evidence_map":"/app/output/evidence_map.json",
  "science_report":"/app/output/science_check.json",
  "exact_text_report":"/app/output/exact_text_check.json",
  "render_record":"/app/output/render_record.json",
  "visual_review":"/app/output/visual_review.json",
  "sources":[],
  "validation":{"plan":"pass","deck":"pass","science":"pass","exact":"pass","render":"pass","visual":"pass"},
  "change_record":[],
  "open_issues":[],
  "uncertainties":[]
}
```

`run_record.md` 记录输入哈希、实际工具/字体/模板版本、生成与修改步骤、渲染结果和未执行项；若平台允许，可另记阶段起止时间、模型请求数、人工修改页数与核对人。

## science_check.json

由 `check_science.py --plan --evidence --report` 生成：

```json
{
  "case_id":"string","plan_sha256":"64-hex","evidence_sha256":"64-hex",
  "errors":[],"pages":[],"summary":{"ok":true}
}
```

`check_result.py` 在 `complete` 时要求其 `summary.ok=true`、`errors` 为空、`pages` 非空，且两个哈希分别等于当前计划和证据映射。

## build_deck.py 最小接口

```bash
python scripts/build_deck.py --plan PLAN --template TEMPLATE --output OUT.pptx --report BUILD.json [--start-deck START.pptx]
```

只写原生标题、正文、来源标注与备注，不支持图像和原生表格；遇到 `visual_assets` 非空、任何非空 `start_origin` 或含幻灯片页的非空 `--start-deck` 即失败。依赖离线预装的 `python-pptx`（以 1.0.2 为基准），不是通用模板排版器。
