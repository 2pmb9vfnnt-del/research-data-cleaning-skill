# 操作手册与字段约定

## 运行准备

- Python 3.9+；必需 `python-pptx` 1.0.2、Pillow 9+，`lxml`（`python-pptx` 依赖）。从环境已有组件使用；通用部署可在有授权的离线 wheel 库用 `python3 -m pip install --no-index --find-links "$WHEELS" python-pptx==1.0.2 'Pillow>=9'`。依赖来源是各项目上游发布（Python 包来自 PyPI，系统命令取自授权环境或系统发行版），不随包分发。`python-pptx` 的依赖含制图工作簿所需的 XlsxWriter。只使用工具已具备的权限，不修改原始科研文件。`deck.py --help`/子命令 `--help` 给出参数。
- PDF：PyMuPDF 1.23+ 建议（`probe` 与合成夹具用它，验证环境 1.28.2；离线安装同上，将包名换作 `PyMuPDF==1.28.2`）；没有时可用 Poppler 的 `pdfinfo`、`pdftotext`、`pdftoppm`，`pdffonts` 可选。`crop --ocr <tesseract语言>` 需要实际安装相应语言库；只辅助，保留整页和截图回查。非 PDF 附件（DOCX/TSV/CSV/表格等）由 Agent 按环境工具读取，CLI 仍纳入 SHA-256 输入清单。不要破解或跳过加密；索要可读件。
- 预览：环境可用的 LibreOffice Impress（本次合成件实测 26.8.4.1；其他版本须重验） `soffice`/`libreoffice` 或其他确实能导出该 PPTX 的渲染器。可选 `fc-match` 给候选替代名、`jsonschema` 4.18+ 支持复杂合同（不解析外部引用）。没有渲染器时写部分结果，不另造模拟 PDF。
- 交付位置：按 Harbor 初始化 `CASE`、`WORK`、`OUT`、`S`。默认扫描案例目录中不是任务文件/模板/起始件的文件；`--source` 可补列缺失的已知文件。只有任务明示子集时才用 `--explicit-sources-only`，并在计划 `changes` 说明范围。`prep` 重新注册输入；`build`/`render` 会清理自己管理的上一轮衍生产物，禁止混用轮次。需要试版时可在工作目录下另设输出；最终产物必须写回正式输出目录。

## 计划字段

| 位置 | 字段和要点 |
|---|---|
| 根 | `case_id` 原样；`audience`；`duration_sec` 实际时间上限；`slide_constraint:{mode:"exact" 或 "max",count:n}`；`pages` 按讲解顺序；`evidence` 为 ID→对象；`source_review` 为相对文件名→对象。可选 `changes`/`uncertainties` 用列表，后者保留无法判定的细节。默认角色 `cover/question/method/result/limitation/conclusion`；调整角色（如紧凑合并）同时给 `required_roles` 和 `role_rationale`。|
| 根·任务要求 | `requirements:[{item,state,observation,pages,e}]`，按案例将全源必覆盖、版本、特殊版式/证据范围等列为具体验收项。`state:met` 只用于已满足；未能验证用 `unresolved`，缺材料用 `missing`。`pages` 1 起始；纯技术项可不填 `e`，科研内容范围给实际证据。固定文字可在该项加 `pdf_text`（非空字符串）和非空 `pages`，如 `{"item":"正文页脚","pages":[2,3],"pdf_text":"LAB","state":"unresolved","observation":"需对照版式"}`。导出时逐页查该串（仅去空白），不保证位置或可读，图片标志仍目检。`template_decision:{state:"allowed",detail:...}` 仅用于案例允许、两文件模板不同并明确选用起始件的情形。|
| 单条证据 | 证据键以英文字母开头，共 1–20 位，只用英文字母、数字、`_`、`-`。`source` 清单中的相对文件名；PDF `page` 为 1 起始物理页（印刷页另写在 `loc`）；`loc` 具体到章节、段、图/面板、表/行列、数据范围；`quote` 可复查原文片段或原始单元格串；`kind` 取 `metadata/background/method/data/simulation/theory/schematic/limitation/other`；`ownership` 取 `this_work/other/unclear/not_applicable`；`status` 取 `verified/unresolved/missing/not_checked`；`review` 写核对所见（条件、方向、单位、统计和归属），不是只写“已核对”。缺失项写已知定位、缺失原因，不伪造引文。|
| 全源处置 | `source_review[file]` 含 `state`（`used/reviewed_no_use/unreadable/missing`）及 `detail`。工具自动计算实际连到哪些页和哪条证据。结果标题、正文、备注、图表和保留旧对象的证据均计入覆盖；“读过但不用”不得冒充“已用于页”。|
| 单页 | `role,title,title_e,seconds,notes,notes_e` 必填；`body:[{text,e}]`；可选 `visuals` 数组、字符串 `transition`、`qa`、`caveat`（结果引用示意、外部或未知归属则必填）。`title` 即页级主张；`e`/`title_e`/`notes_e` 都是证据 ID 列表，可以一项引用多条，也可让一个精确来源支持几个要点。不要把多个无关结论绑到同一泛泛证据。|
| 装配与改造 | `layout` 用库存里的数字 `id`（省略按几何选择），`reuse` 用起始页序号。`keep:{"4":{"why":"实验室标记","decorative":true}}`（4 为示例原对象 `id`） 表示确属品牌/装饰；要保留研究内容改给 `e:[...]`，不能假装装饰。修改页上未保留的旧内容删除，指定的标题/文本占位符可复写，原版式保留。未采用的起始页记录在报告。未被使用的空占位符删除；母版/版式中的页脚需目检可见状态，不能用手加假页眉替代。|
| 槽位 | `slots` 可部分覆盖：键 `title/body/v1/v2/v3`，值为占位符 `idx` 或盒 `[x,y,w,h]`（相对整张幻灯片，0–1，左上起点）；`reserve` 为同样盒数组，标出不能占用的区域。与 PDF 裁剪的 **`x0,y0,x1,y1`** 不同。普通标题、正文优先复用可写占位符。图表、图片按槽位几何插入独立对象；旧图表型槽转正文时，按槽位补原生文本框，不承诺这些新对象仍与占位符关联。禁止补框时须选兼容版式或记为未满足。明确正文、标题、图注的字号以执行预检，不改变母版。可用根/单页 `font_pt:{title,body,caption,table,chart,source}` 匹配指定层级，低于默认下限会提示。若证据条与图注重复或模板不允许页底增项，在相应单页用 `source_strip:false` 隐藏可见的证据 ID 条，备注与映射仍保留；图注有 ID。|
| 视觉对象 | 共用 `{kind,caption,e}`，`caption` 给原编号/章节、必要条件或说明，不能把原图变成本文结论。图像 `kind:"image",asset:"panel.json"`（`--name panel` 的例子；名以英文字母或数字开头，后接至多 64 个英文字母、数字、`_`、`-`）（相对 `WORK/crops`）；整页裁图也要与科学材料对应，通常只裁所需图表；记录来源 SHA、物理页、区域、渲染方式和 PNG SHA。表 `kind:"table",cells:[["列头",...],...],row_e:[["证据ID"],...]`；图 `kind:"chart"` 另加 `chart:"bar"/"column"/"line"`、`unit` 带单位的轴标签。首列是分类标签，其它列是系列，行必须等宽；`row_e` 与 `cells` 同长（含表头）。保留缺失标记、区间、误差等用表格，不用图表强转。支持最多 3 个视觉对象；密表应拆分或保留原裁图。|

### 原页直通与授权编辑

- 逐条读工单，将不改页列在 `requirements`，在对应页面上用 `"reuse":2,"preserve":true`（示意：原稿第 2 页，按计划数组确定输出页序）。不得省掉必填的主张、证据、讲时和讲稿。可用 `python-pptx` 读取 `sl=Presentation(path).slides[1]`，看 `sl.shapes` 的完整文字、ID 及 `sl.notes_slide.notes_text_frame`（先查 `sl.has_notes_slide`，无备注时不访问）。不要保存回原稿。
- `title` 必须与原标题逐字相同且有可定位的标题框；`body` 按原图形顺序以换行连接须与原文对应（不含页脚），已有 `notes` 也按原串。其他文字、图表、图片等原对象按 ID 写 `keep`，给出依据或装饰说明，逐项复核。不要重建原图为 `visuals`；禁用单页字号覆盖、`slots`、新增 `transition`/`qa` 和可见来源条（`source_strip` 省略或 false）。全局字号不重设原页。若原备注为空，`notes` 仍填有依据的外置讲稿，映射 `original_notes` 记空，原页不新增备注并提示复核；若工单同时要求内嵌，列为未解决。无法对应或编辑要求冲突时不应取消保护强行出稿。
- `preserve:false` 仅在授权修改时使用；同文也会重排并写备注。省略开关仍为改编模式，只有纯标题/正文类占位符、同文同备注、显式 `source_strip:false` 且无字号、布局干预、补充讲解等编辑意图时自动直通（`exact_text`）；不是权限判定。整页保护要显式声明（`explicit`）。核 `build_report.pages[].preservation`、`unchanged_parts` 与证据映射的 `kept`、`original_notes`。原页、已有备注及各自关系部件的字节差异会阻塞完成，包括重新序列化引起的差异；不等于已证明所有依赖、动态域或播放效果不变。相同导出器和字体重导起始件，比对原页、品牌和页脚像素；有冲突保留部分结果。

### 排版与证据的短回路

- 数字错位：数据行除首列外，纯数字字符串会同该行 `row_e` 的 `quote` 对照（字面符号、小数位有意义），缺数列为结构问题，补准确行引文或按源修正，不改原精度。百分号、复合误差、跨行公式等不能依赖此检查；即使命中，仍需检查列、单位、标签和归属。当单个单行引文用竖线或制表符分隔、列数一致，首列外同组值换序也会结构阻塞；按引文原列序对齐表头与数据，勿重写引文。多引文、宽表子集和同值重复仍可能漏检。不要用整表泛引代替逐行核对。
- 双栏留沟：槽不足时先在可用内容槽内分区。正文和两图挤在两栏时，宁可换多槽版式、分到两页或改用小表。无可用槽仍可能补框，须核模板许可。`build_report.pages[].objects[].box` 是图/表实际框，`boxes` 记分配框；表对象另记 `slot`（含注的原分配范围）、`compact`、`table_pt`、`column_pt` 和 `row_pt`（计划值）。其他对象超框仍阻塞。双栏短正文＋表＋图（此顺序）若横分预估表过高或图例/分类挤，在未指定内容槽且容纳、避开保留区时尝试正文下排表、右栏独放图；其余仍需复核实际行高和间距。
- 表注预算（3.1.2）：`slots.vN` 无论给坐标还是 idx 都是硬边界，表和含 ID 的表注合用。先估含 ID 的注高，留 3 pt 间隔；表身按原字号及最长单元格比例分列、逐行估换行，预留至少 7 pt 行增长量，短表不把注推到槽底。常规放不下时，以不可拆词估算列宽下限，按可用余量重分，单元格四边内距改为 2 pt、段落行距从 1.12 调为 1.08 倍，仍由原生表格换行。词宽和行高是保守估计，可能误拒；不会改写单元格插入断行或缩字。若模板连内距行距也锁定，不采用紧凑稿，申请改版。
- 放不下：构建在保存 PPTX 前非零退出，`result.json` 写 `failed`、页和槽，`finish` 保留该错误；先备份再重建。建议值仅供申请，非授权。例：提示 `Slide 3 slots.v1 ... request height 0.66...`，就是保留第三页 `slots.v1` 的 x、y、w，只申请所示 h；宽度建议按 1 pt 递增试算（至多 400 步）。仅代表当前估算下的单维候选，未验邻槽、保留区、版式或实导。若为指定占位符，申请兼容的真实槽，不用自由框覆盖。无法调槽时按许可拆数据行重复表头，或拆列重复标签，`row_e` 与分表逐行对应；重核页限、时长与完整性。无许可不改工单。
- 实导几何（PyMuPDF）：`geometry.table_probes` 按本表顶边起的整宽水平线及行数估底线，用连续抽字行定位表注，`gap_pt` 为注顶减底线。间隔小于 2 pt、底线超分配区 1 pt 以上、紧凑表缺读数等提示复核；无边框、双线、栅格化、异序抽字会误判，null 不能当通过。`collision_probes` 尝试将构建碰框记录的本方文字行包围框与另一方分配框比较；false 不证明实墨迹、背景、跨界或其他对象安全，原静态问题仍须逐条审阅。
- 多系列原生图：PyMuPDF 路径下 `geometry.legend_probes` 在本图框下三分之一内按系列名找独立文本行并记最小非空字级，缺失、重复、偏小会提示。分行、合行、旋转或同名分类均可能误判。柱/条形图还查紧邻左侧填充方块候选 `key_candidate`，缺失或候选间灰度亮度比（加 0.05 后）低于 1.5:1 提醒，不是合规阈值或色彩认证，折线、非方块和渲染器差异须另核；要在实导图中逐一核图例、系列顺序、轴标签与单位。投影或灰度下颜色难分时保留可核数表、加文字提示或换版式，不擅改模板色。
- 图内文字：有 PyMuPDF 时，`crop` 记录相交文本的原始最小字号及裁区尺寸，构建按等比置入后估算 `estimated_min_label_pt`。低于 12 pt 或未知提示复查；扫描图、曲线字、局部裁切、隐藏文字层都可能失准。提高 DPI 不会增大放映字号。图像仍须看原页和导出页全图。
- 导出：`render_record.pages[].geometry` 记录 PDF 文本行、标题候选框和图片框（pt，左上原点的两角坐标）、非空白零号字形数；需 PyMuPDF，Poppler 路径为 null。标题按连续抽取行定位，越槽超过 3 pt 或定位不出提示；图片未找到相差不超过 2 pt 的框也提示。这是字体度量框和几何匹配，不证明同图、无裁切或无遮挡。零号字形可与正确的 PDF 文本层并存，零计数也不是显示证明。
- 缺中文字形且允许替代时，备份本轮后 `deck render --cjk-fallback`，只用于直接 LibreOffice 导出。它将已装 PyMuPDF 的 `Font('cjk')` 缓冲写入临时工作目录，给转换子进程单独指定临时 Fontconfig 配置；不下载、安装、改母版或嵌入 PPTX。此配置可能取代系统字体搜索配置，影响其他字体；`fallback_requested` 记录请求和字体哈希，不表示实际使用或原字体恢复。检查字体许可和任务约束；不支持时保持部分结果。所有页重新审，不能套用前次审阅。

### 最小例（仅接口示意，不是正式结果）

假设使用者已自制 `demo.pdf`（一页文字 `Example: method used a fixed duration.`）、`style.pptx`（有标题占位符的真实版式）以及 `case.json`（`{"case_id":"demo","output_contract":{"required":["case_id","pptx"]}}`），并且输入明确要求仅一页讲方法。按 `SKILL.md` 定义 `deck` 函数，`CASE`、`WORK`、`OUT`、`S` 指向该次演示运行的真实位置。命令：`deck prep --template style.pptx`，读提取页写 `WORK/plan.json`：

```json
{
  "case_id": "demo",
  "audience": "示例组会",
  "duration_sec": 30,
  "slide_constraint": {"mode": "exact", "count": 1},
  "required_roles": ["method"],
  "role_rationale": "本虚构演示仅讲一个方法要点",
  "source_review": {"demo.pdf": {"state": "used", "detail": "通读唯一物理页，方法定位 p.1"}},
  "evidence": {"E1": {"source": "demo.pdf", "page": 1, "loc": "p.1，方法句",
    "quote": "method used a fixed duration", "kind": "method", "ownership": "this_work",
    "status": "verified", "review": "示例：原句只说明时长固定，不给具体时长"}},
  "pages": [{"role": "method", "title": "方法采用固定时长", "title_e": ["E1"],
    "seconds": 30, "notes": "先指出这里交代的是方法设置，不是结果；随后提示原句没有给确切的时长。",
    "notes_e": ["E1"]}]
}
```

执行 `deck build --plan "$WORK/plan.json"`，得到可编辑 `OUT/talk.pptx`、包含第 1 页标题→E1→物理第 1 页的 `OUT/evidence_map.json` 和构建记录。`deck render` 后据实填写 `WORK/review_draft.json` 的副本，再 `deck finish --review "$WORK/review.json"`。若缺 Office，`render` 返回非零，不填假审阅，直接 `deck finish` 保留已完成件；示意最小结果节选为 `{"case_id":"demo","pptx":"talk.pptx","status":"partial"}`，不代表任何实测。随包 `scripts/selftest.py` 可自行生成另外一份多页工程夹具；不提供正式案例或答案。

## 逐页验收及异常恢复

1. `excerpt_check` 对 `verified` 的 PDF 引文，仅做同物理页、去空白、Unicode NFC 的字面定位，保留正负号、大小写和小数点。`hit` 不能认证解读；`not_found` 或 `unavailable` 会挂到引用页的审阅项，跨栏错序、扫描页等须查原页并记录实见。用连续短原句作锚，条件与解释写入 `review`。装配报告提供布局、盒、原对象处置、内容回读和模板 fingerprint。峰值排版要审：没有任意长文本自动缩小；发现边界/交叠/字体过小先改槽/减密度；若布局缺槽而任务禁止补框，则换实际版式或记录冲突。分组、形状外描边和视觉重叠仍需目检；不要把估算值当实测。
2. `render` 用实际 Office PDF 做物理页数/尺寸、逐页 PNG、字体和抽取文本诊断。外部转换先把实际导出件放在工作目录，传 `--pdf "$WORK/export.pdf" --renderer "$NAME" --renderer-version "$VERSION" --deck-sha "$DECK_SHA" --trace "$ACTUAL_COMMAND_OR_TRACE"`（`DECK_SHA` 用当前 `talk.pptx` 文件实际计算）；这是外部转换声明，不证明工具真被运行，必须保存实际记录。不要写假版本。`review_draft.json` 将问题关联在对应页：每页 `state:"ok"` 仅在确实确认后使用，`observation` 写具体所见。`resolutions:[{issue,observed}]` 保留脚本给出的确切问题串并描述如何确认没有问题；实际溢出/遮挡必须修，不作“通过”备注。字体目检时结合实际 PDF 字体和模板使用位置，`font_state:"checked"` 与 `font_substitutions`（观测到的映射列表，没有确认替换则空列表）及 `font_observation`；无法判定用 `unknown`。变化后重新导出，审阅必须绑定新 `render_record.json` SHA。
3. `finish --fields` 支持原合同里的额外顶层/嵌套字段，保留原始 `output_contract` 和 `case_id`。常用必填路径 `pptx`/`pdf`/`evidence_map`/`page_gold`/`render_record`/`preview_files` 可按实际文件补齐；其它字段用被要求的类型填实值，不用空对象掩盖缺失。若合同要求特定产物文件名，用生成件的副本并保留一致哈希，在 `fields` 写真实路径，勿重命名工具掌管的源文件。JSON Schema 的 `required` 按层处理；缺省的可选父对象不要求其子键；已提供的父对象仍按相应结构校验。缺少高级 Schema 验证器会标明，不能伪造完整性。未提供必填路径列入 `missing_contract_fields`，能展开的路径以 null 留位，不能据此称合同已满足。内置校验不是完整 Schema 实现。封闭 Schema 只校验投影，元数据仍在同级保留；若合同禁止额外键或与内置字段类型冲突，保留工具报告到工作区，按原合同另行映射实际值并重新校验；不得提升状态、改写哈希或虚报缺件。
4. 易混状态：缺输入→`run_state.missing`；证据无法确定→`uncertainties`/`run_state.unresolved`；工具报错→`run_state.failed`。PDF 解析失败时可尝试声明可用的第二解析器，扫描页用视觉/OCR，公式保留原样。模板坏/无必需起始件时不切换到空模板冒称通过。已有可编辑稿但时间不足以目检时直接 `finish`，保留 `partial` 及已做件。改动计划或模板后从对应阶段重跑（输入变化先 `prep`）。运行记录的墙钟时长起点为 `prep`；平台原生日志才是完整端到端与重复度量，不人工填估算数字。

## 工程验证与复用

离线执行 `python3 -B "$S/scripts/selftest.py" "$EMPTY_TEST_DIR"`，需 Python 库与 PyMuPDF、全新目录。只有确有 LibreOffice 才传 `--soffice "$OFFICE_EXECUTABLE"` 测本机真实导出分支。通用接口可用作实验组主题、答辩改造、数据表/来源复核模板。自动检查不替代内容科学性、目标 Office 显示及平台同条件对照。
