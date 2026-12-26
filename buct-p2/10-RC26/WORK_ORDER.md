封闭 Schema 时，下文 result.json 中的运行诊断（issues、validation、run 等）改从同目录 delivery.json 读取。实际合同交付仍核对 result.json。

# 工单、版本与独立复查（v2.0.4）

## 输入接口

工单为 UTF-8 JSON，`schema_version:2`。`case_id` 等于原案例（类型也一致）。`mode:"template"` 取真实 `template`（PPTX/POTX）并移除讲解示例页；`mode:"adapt"` 取真实 `start`，如另给了模板就填 `template`。`run --sources` 为相对路径起点；源材料、裁图和题面在运行时按实际文件定位。`audience`、`duration_min`、`expected_slides` 必填；`task_refs` 三个同名键各为 `{file,locator}`，PDF 均加 `page`（**文件**从 1 起，不是印刷页码）。`required_types` 可填任务特定页型（默认首 `cover`、尾 `conclusion`）；`min_font_pt` 依任务，默认 12 pt 是通用最低线，不是建议正文大小。`uncertainty` 记录跨页局限；`revision` 写本次修了哪些页/证据。`slides` 按最终顺序写，`id` 唯一，不用无意义空页补数。

**每页必填** `id/type/claim/notes/seconds/uncertainty/sources/actions`；纯结构页可加 `structural:true`，仍须有真实标题和讲稿。`sources` 不仅列论文：具体写节标题、面板/表行列、统计口径和原文可接受的说法；图表动作还独立绑定它的 `source`。有不同口径或条件时一条主张列多条来源，不写猜测或伪精确范围。各页 `seconds` 合计不超过任务时长。固定页数无特殊要求时可用封面、问题与主线、方法/实验设计、结果、限制、结论作为组织线索（可在页内合并，不机械套固定张数）。

适配时按原页号直接读取起始文件的 `slide.notes_slide.notes_text_frame.text`（先查 `slide.has_notes_slide` 和正文框是否存在）。不改的 `notes` 要逐字符相同，包括换行和软换行。相同则保留原备注，不重新赋值；确需改写时才给新全文，`replace_notes` 是替换正文，不承诺保留旧混排和链接。新增记 `create_notes`。`page_map.json` 中 `notes_xml` 给出原始（没有则 null）和重开后备注 XML 树摘要，忽略前缀和格式缩进，不是 ZIP 原字节或关系文件哈希。重开核对全文和预期摘要；严格限改还应对照原件解包检查。

## 真实版式与对象动作

`layout` 用 `inspect.template.layouts[].key`，如 `ppt/slideLayouts/slideLayout2.xml`（示意），不用显示名。`ph:"title"|"body"|"picture"` 按检查清单选第一个匹配；比较页、双栏用具体 `ph` 索引更可靠。`box_pt:[x,y,w,h]` 以左上、宽高定义，均 pt。**先从清单读页面尺寸、布局/母版元素、占位符框/内边距，再定版心。** 为重复页型固定各列位置、标题宽/高、图注与页脚保护区；无任务字号规定时从标题约 28–36、正文约 18–24、图注约 14–16 pt 起试，以实际视觉验收为准。背景、主题字体/颜色默认继承。颜色不作单一语义区分，图表保留原标签、线型和单位。模板页脚/日期/页码可能只是潜在占位符，不自动启用；按案例核验实际呈现，若需固定页码可用明确的页码占位符写最终顺序，或由实际原生工具启用域后重新验收。

- 新建页省略 `existing`。适配页设 `existing` 为起始文件 1 起始页号，每个仅一次；原页换序不改变 slide ID。已无需的原页只有 `drop_slides` 逐个授权才能丢；如保留图形还链接到弃页，用 `link_redirect:{"起始页号":"最终工单页ID"}` 显式处置，留下跳转变化记录。
- 适配页以 `keep:[id]`、`delete:[id]`、`actions:[{"id":id,…}]` 对所有实有旧对象逐一处置。`keep` 组合默认连子对象原样留，允许另指定子对象删除或精改；删组后不要再写子对象。空内容占位符可被回收；母版/版式元素不属于原页对象清单。保持同一布局时可省略 `layout`；换版要显式给目标 key。跨模板保留同画布原页和原生依赖，走真实母版关系；匹合同型同索引优先，否则唯一同型，或 `ph_map:{"旧对象id":目标idx}`；其余不能安全套用时明示删重建。`keep` 不授权修改原对象 idx。`inherit_template:true` 明确授权清除当页背景与色映射覆盖并恢复可见性；否则保留旧覆盖并在复核记录是否符合任务。`inherit_geometry:true` 仅在显式原占位符改写时清除局部变换，让模板几何生效。带覆盖、组合内局部坐标、旋转等复杂元素必须看真实渲染，不凭几何框放行。
- `op:"text"`（可省略）：`text` 是单字符串，或段落数组 `["…",{"text":"…","level":0,"size_pt":18,"bold":true}]`。按 `id` 改正文默认沿用段落与首个可见 run 的样式；如需保持混排样式、原超链接等，改用 `op:"edit_runs"`，例如 `edits:[{"paragraph":0,"run":1,"before":"旧内容","after":"新内容"}]`；两个索引均从 0 起，取实际 `inventory`。显式 `reset_style:true` 清原段落、末尾字符属性和占位符本地分级样式，放弃沿用旧 run；未指定字号时回归继承，不等于清除所有形状/文本框属性。`inherit_template`、`inherit_geometry`、`reset_style` 分别作用于页、槽几何和文本，不相互替代。占位符新写默认不硬写字体；缺槽位可加文本框 `box_pt`，用 `role:"title"` 区分标题。字号可用 `size_pt` 按页型统一设置。
- `op:"image"`：指定 `file`（PNG/JPEG）、`alt`（真实图号及内容）、`source:{file,page?,locator}` 加 `ph/id/box_pt`。始终等比 contain、不裁坐标轴。真实图片占位符保留 `p:ph`；已有图片占位符用 `id` 原位更换填充，若原位置是局部覆盖且要重新按版式取框，显式给 `inherit_geometry:true`。换图将重置旧图片填充效果；容器内有效尺寸是有据可查的局部覆盖；通用槽位退化为嵌入式普通图片，仍保留真实页版式。仅在任务授权、版心允许且实际图片槽过窄时，可给 **顶层图片占位符** 的图动作加 `fit_width_pt`，填大于原宽的容器总宽（pt）。保持中心、高度上限、等比、`p:ph`；越界拒绝，左右扩展会触发偏差复核，并不保证邻物避让或放大有效。锁定版心时不得用它。矢量/特殊图优先 `keep` 原对象；从 PDF 裁图用下方接口。不要凭“原页几号图”抽取，必须看到图、标签和图注范围。
- `op:"table"`：`box_pt` + `cells` 等列字符串二维数组 + `source`；仅在真实表值可读时创建。`op:"edit_cells"` 按 `id` 修改旧原生表，给 `edits:[{"row":0,"col":1,"before":"原值","after":"新值"}]`（0 起始）和 `source`；合并子格拒写。`op:"chart"`：`box_pt` + `chart_type:"column"|"line"|"bar"` + `categories` + `series:[{"name":"组名","values":[1,2,null]}]` + `source`，可加 `units`。保留原生图的工作簿；新增图只是支持的基础图种，误差条、多轴、原始小面板不自行从近似值重建。缺测用 `null`，不填 0。优先保留需继续编辑的原生元素，不把既有表或图扁平化。

### 原生图字号

- `op:"chart"` 是**新图**。刻度 `axis_pt` 默认 16，图例 `legend_pt` 和轴标题 `axis_title_pt` 默认 18，各默认值不低于 `min_font_pt + 0.25`（预留导出量化余量，不是下调验收线）。默认单系列不设图例；有 `units` 才创建数值轴标题。可单独显式指定存在的项，数值为 pt，不低于工单下限，最多两位小数、至多 400。不要用调小字号代替换版。保留主题字族和配色，不承诺导出器一定用到主题字族。
- 继承图**默认保留**。原对象在 `keep` 即不能同时改；`inherit_template`、`reset_style` 及字号下限本身均不授权。只有实际要求明确允许修改指定图样式，才在该 `existing` 页从 `keep` 移出对应 ID，将如下示意对象放进 `actions`。只准修图例就只写 `legend_pt`，不要带另两项：

```json
{"op":"chart_font","id":3,"authorize_style":true,"authorization":{"file":"task.md","locator":"实际改版指令中允许调整该页该图字号的条款"},"legend_pt":18}
```

- `authorize_style` 必须是布尔真，`authorization` 按证据来源规则绑定实际文件及定位（PDF 加 `page`）。工具核文件、摘要和页码，不理解授权条款，不能自行添加授权。若还获准修轴，增加 `axis_pt`（类别/日期/数值轴刻度）、`axis_title_pt`（现有轴标题）。这两个分别作用于对应的全部轴；只获准改单条轴时不要套用。至少指定一项，不传位置、数据、配色或其他选项。仅处理未旋转顶层原生图，拒改共享部件、直接外链、无本地文字样式的链接轴标题及不存在的目标。不新建缺失图例或轴标题，不改轴范围、系列、工作簿、图框或颜色。换母版本身仍会影响主题色的实际呈现。
- 对指定项设置段落默认字号并提升较小的本地显式字号，保留更大的显式值；缺少本地字号时写入目标值，不能推断原渲染字号，先实导确认不会缩小。`build.json.changes` 和页映射记录 `font_targets_pt`、`font_changes`（节点、原显式值或 null、目标值）、图表 XML 树摘要及嵌入包摘要。比对修改前后的图表 XML、关系和 XLSX；检查导出 `chart_region_text` 与源图逐字对应，核实字号、漏标、线条遮挡和图例挤压。空间不够先申请更大容器或换版；不擅改图框。双轴、特殊图种、组合、自动抽稀刻度、数据标签及复杂文本仍须逐图核查。

### PDF 裁图（示意）

先看源 PDF 的实际第 `N` 页，以左上点度量 `x0 y0 x1 y1`（与工单 `box_pt` 不同）；取整张实际图、轴、图例与必要面板标签。保持原图比例，低清晰度时从 PDF 重裁，不插值冒充新增细节。`crop` 旁产同名 `.crop.json`；PDF 裁图动作应加 `crop_meta`，即可把实际裁区、DPI、来源页与输入图哈希锁定。

```bash
python -B "$K" crop --pdf "$PAPER" --page "$N" --clip "$X0" "$Y0" "$X1" "$Y1" --dpi 220 --out "$W/figure.png"
```

### 保存前拦截与恢复

- `source_crop_glyph_zero`：`crop` 写 PNG 前、`run` 读取绑定裁区时各自查源 PDF 字形轨迹。对裁区反旋转，检查相交的非空白、非格式控制零字形；报源文件、页、裁区、字体、计数和未旋转坐标样框。本检查不从抽取码点推测缺字。回到可靠源件；不得删元数据、用旧图或裁掉必需信息绕过检查。纯位图、转曲及非零错误字形仍须目检；新增图无可估字的绑定裁区时有 `image_glyphs_unverified` 通知。
- `source_image_conflict`：新增或替换的顶层图片与另一顶层图片实际放置框相交，按图层顺序报两框。避免源图内容被盖住；透明装饰、背景图和有意叠放也可能被保守拦下。不是通用遮挡识别，未变旧图之间、文字、矢量对象仍须实查。
- `footer_image_conflict`：新增、替换或重绑版式/恢复母版显示后的顶层图片，按实际放置框检查与已填页脚、日期、页码等占位符及可见版式/母版底部固定文字框的相交。固定文字取顶边在画布下五分之一内的非占位符；不把休眠的母版占位符视作已显示。框相交是保守保护，不等于已证实遮挡，透明边和宽文字框也可能触发。按报告的页、对象和 `[x,y,w,h]` 重选获准图位或版式，不擅改模板、缩图或隐藏页脚。组合、旋转、未解析框和其他区域仍需看实导。
- 以上命中退出 2。`crop` 看标准错误，使用新输出名；`run` 不交本次冲突稿，查 `result.json.issues`（若同案例前次有效件仍保留，查工作区 `failed-*.json`）。修工单、换可靠材料后重新 `run`，不能用旧构建 `publish` 代替。实际无解则报限制，不编造替代信息。

## 如何读导出提示

- `build.json.notices`：有可信裁图元数据且裁区有可抽取文字时，按源字号 × 图片放置宽度(pt) × DPI / (像素宽 × 72) 估最小标字；`page_map.json` 对应图动作的 `crop_text_scale` 记例字和估算。低于工单下限报 `estimated_crop_text_below_floor`。`picture_slot_width_override` 需核对授权、原/新容器、周边空白。没有可测文字、标字已转曲或元数据不足时不能据此判断清晰度。
- `render.json.audit`：先处理缺文、越界、图片不匹配；`pdf_line_overlap` 以不同 PDF 行的非空字符框相交为线索，包括母版文本；`pdf_line_crosses_object` 看文字行是否穿过顶层图表、表或图片的边。`chart_region_text` 是原生图区域内的可抽取行，不证明归属或数值正确；`chart_region_below_floor` 按提取字号（两位小数）与下限直接比，普通文字沿用 0.8 pt 容差。`chart_labels_unverified`：无可抽取行，或基础柱/条/线图图例、首系列字符串类别、轴标题与 PDF 行不能逐项匹配；断行、隐藏条目、组合与长串可能误报。自动刻度值、文字实际可见性不由此保证。`slide_number_mismatch`：对独立未旋转、仅有单一 slidenum 域的页码占位符，按 firstSlideNum（默认 1）及最终页序查框内唯一、未占用的整行数字，而非匹配缓存 `‹#›`；命中时记录 `cached_field`、实际文字与坐标。`pdf_glyph_zero` 按字体列零字形次数及样例框。`pdf_text_under_image` 指先绘制的整块文字框落入后绘制的图像框，`paint:文字序号+图像序号` 对应 PDF 绘制顺序，框为 `[x0,y0,x1,y1]`；须核实透明度、裁切和实际遮挡。以上均须对照实际预览：同一行内叠字、整块遮盖、图内文字和其他缺字均可能漏检，贴边和有意叠放亦可能误报。

- `estimated_crop_text_below_floor`、`chart_region_below_floor` 同步进入结果 `issues`，阻止 `complete`（包括已提交偏差的情况）。保留可编辑草稿和成功生成的预览，不能把 `partial` 当验收通过。换获准图位或可靠大字源件再 `run`；无明确修改权限则报告未解决。没有可测信息不能当作达标。

## 复核和发布

`result.json.validation.review_binding` 有本轮哈希（同时绑定 `render.json` 的页哈希和审计），复制到 `reviews.json.binding`。逐页真实对源、看预览后写记录；**以下仅示意字段，不是已通过记录**：

```json
{
  "binding": {},
  "method": "说明实际查看 PDF/PNG 并回查哪些源文件；不可用则如实写",
  "slides": [{
    "id": "S1",
    "science": {"status": "unknown", "basis": "写实际校对的初始来源、数值/分母、单位与推断边界"},
    "figures": {"status": "unknown", "basis": "核对图号、面板、对应数字和讲稿"},
    "readability": {"status": "unknown", "basis": "核对字形、字号、对比度和图轴图例"},
    "layout": {"status": "unknown", "basis": "核对留白、对齐、遮挡、越界及模板 chrome"},
    "fidelity": {"status": "unknown", "basis": "对照演示/预览中的保留元素、裁区与主题偏差"},
    "deviations": []
  }]
}
```

只在实际核对且可接受时写 `pass`，有错误用 `fail`，看不到用 `unknown`。机械审计命中先修。若亲查为误报或模板授权偏差，逐项用 `{code,id,accepted:true,basis}`（`id` 原样取审计项的数字或 `lines:…`、`paint:…`、`font:…`；构建通知有 `object_id` 时将它填入 `id`，无则省略）；写偏差位置、证据及剩余风险。不能因时间不足把丢图、事实不符、文本遮挡标为接受。修改工单则重新 `run`，不能重用旧预览/复核；真实 PDF 来自别的授权原生引擎时用 `render` 接入，记录引擎和导出时 PPTX SHA-256（这是执行者见证，不是可证明的原生进程记录）。不要从 `run` 内置导出路径提供同名外部 PDF。查看 `render.json.audit` 的逐页字体/对象记录与 `build.json.notices`。

`result_fields`（工单内）或 `publish` 命令的 `--fields`（外置 JSON 对象，不用重构）绑定真实契约扩展字段。常用 `pptx_path/pdf_path/page_evidence/...` 自带映射；未知字段先保留 null、记原因，不声称通过。例如 `{"editable":{"file":{"$file":"presentation.pptx"}},"citations":{"$result":"sources"}}`，键名及类型按实际 `output_contract`。`$file` 只解析当次输出真实文件，`$result` 取现有结果的点分字段。`--fields` 仅本次生效，后续 `render` 或 `publish` 要再次传入，长期值宜写进 `result_fields`。标准状态、来源绑定、检查记录不能由覆盖伪造。本地检查常见字段与基本嵌套类型；复杂契约（如联合类型/取值语义）需对照原文自查。验完检查 `case_id`、`contract_issues`、`issues`、实际目录，不用以最终对话替代 `result.json`。

## 产物、依赖与限界

- `presentation.pptx`：原生、可重开的包；`work_order.json`：工单快照；`page_map.json`：真实页序、证据、备注、对象、部件关系、输入/输出元素签名；`build.json`：原始文件哈希、工具版本、逐次变更、尺寸/包检查。`presentation.pdf`、逐页 PNG、`render.json`（真实渲染/字体/字符框记录）只在实际生成并绑定后发布。结果会标记 `complete/partial/failed`，错误类型区分缺材料、不可验证、运行故障。构建阶段已成但导出挂起时，早交付仍可用。发布是单进程顺序操作，旧已知件归档到工作区，最后替换结果；不要并行向同一交付目录写。
- Python 3.10+；`requirements.txt` 声明第三方依赖：python-pptx 操作 PresentationML，PyMuPDF 读取/裁图/渲染实际 PDF，Pillow 校验图像，lxml 核对 OOXML，XlsxWriter 供原生图嵌入数据。对应发行包来自 PyPI，兼容版本见包根 `requirements.txt`。平台只用资源表现有环境。在获准的独立预备环境、已备齐可信离线 wheel（含传递依赖）时可用 `python -m pip install --no-index --find-links "$WHEELS" -r "$SKILL/requirements.txt"`；`WHEELS` 指本地 wheel 目录。导出优先支持 JSON 过滤选项的 LibreOffice Impress CLI（建议 7.4+，本地试用 26.8.4.1；转换和版本查询均无界面、独立 profile）。请求无损压缩、不降采样，参数记录于 `render.json.engine.requested_filter`；具体是否生效须核实，文件可能更大。使用系统 PATH 中的 `soffice` 或 `libreoffice`，默认导出限时 105 秒（`--deadline` 可改）；字体需实际环境可用，不内置字体、论文或二进制模板。命令帮助 `python -B "$K" --help`。
- 图像匹配用导出位图框，PDF 图被展开为图元时可能报出待复核；不同 PDF 抽字顺序、连字、竖排、旋转、组合中的局部坐标也需人工核验。结构检查不证明无遮挡/科学准确、跨 Office 版本像素一致或所有高级扩展都互通。模板与起始件画布不一致时不自动缩放；同页子组合变换、Master 上的特殊对象、裁切滤镜、页脚动态域、嵌入字体、复杂动画/宏/外部链接不自动迁移或等同验证。若工具不支持任务必要高级能力，留真实可核验的部分并写清限制，不交截图壳结果。
