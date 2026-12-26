# 运行手册 · 4.0.0

## 环境与最小调用

只处理获准读取的可信、无宏、本地材料。不要启用宏或外链。`scripts/deck.py` 是统一入口；同目录的模块随它加载，`selftest.py` 仅作独立工程测试。运行时不下载资源。模板由工单提供，不能以脚本自带的空白主题替代。自动化依赖如下：

- Python 3.9+；`python-pptx==1.0.2`（装配、读回、图表，涉及内部接口，换版本先回归），Pillow 9+（图像和色彩），以及它们的依赖 lxml、XlsxWriter 等。优先用既有环境。包来自各项目上游发布，通用部署可用已授权的离线 PyPI wheel 库：`python3 -m pip install --no-index --find-links "$WHEELS" python-pptx==1.0.2 'Pillow>=9' 'PyMuPDF>=1.23'`。不要在任务中自行提权、下载或改系统。
- 推荐 PyMuPDF 1.23+ 做 PDF、裁图、表格候选、逐页几何与色彩核查。无它时可用 Poppler 的 `pdfinfo`、`pdftotext`、`pdftoppm`（可选 `pdffonts`），不提供 `probe` 与精细几何；缺两者则记录解析或预览失败。OCR 可选 Tesseract 5 及实际有的语言库；OCR 仅供定位。加密不绕过，索要授权可读件。DOCX、XLSX 等用环境许可的解析器另读，并纳入登记；引文检查不解析这些二进制格式。
- 实导用系统发行或环境预置的 LibreOffice Impress（`soffice` 或 `libreoffice`），转换进程采用独立临时用户目录和无界面模式。`fc-match`（Fontconfig）仅作候选字体诊断。可选 `jsonschema>=4.18` 校验复杂合同，用上述离线方式安装，禁止解析外部引用。没有时只做内置结构子集校验。实际依赖版本写入交付记录。合成开发环境 Python 3.15.2、Pillow 13.0.0、lxml 6.2.1、XlsxWriter 3.3.7、PyMuPDF 1.28.2、LibreOffice 26.8.4.1，未装 jsonschema。与其他环境和指定软件版本的行为可能不同。

**最小例（输入、调用、输出均为示例，非正式案例）**。独立使用者在空实验目录令 `S` 为本包根目录，在同一 shell 运行。以下仅为造例而生成模板和一页方法材料；示例要求只讲一页、30 秒。真实任务务必用收到的输入和工单。

```bash
export S
python3 -B - <<'PY'
import json,os,pathlib,pymupdf
from pptx import Presentation
r=pathlib.Path('input'); r.mkdir(); w=pathlib.Path('work'); w.mkdir()
Presentation().save(r/'style.pptx')
d=pymupdf.open(); p=d.new_page(); p.insert_text((50,80),'Methods. Duration was fixed. No duration value is reported.'); d.save(r/'demo.pdf'); d.close()
case={'case_id':'demo','output_contract':['case_id','status','pptx','pdf','evidence_map'],'request':'One methods slide for the measurement group, 30 seconds.'}
(r/'case.json').write_text(json.dumps(case),encoding='utf-8')
# 仅示例：使用入口中与这份虚构材料相配的短格式示意。
example=(pathlib.Path(os.environ['S'])/'SKILL.md').read_text(encoding='utf-8').split('```json\n',1)[1].split('```',1)[0]
(w/'plan.json').write_text(example,encoding='utf-8')
PY
deck() { python3 -B "$S/scripts/deck.py" --case input/case.json --work work --out output "$@"; }
deck prep --template style.pptx
# 读 desk.md、原件及版式后，实际使用时在此编写该案例自己的 work/plan.json
deck run
deck finish
```

这里省略目检，示意结果节选：`{"case_id":"demo","status":"partial","pptx":"talk.pptx","pdf":"talk.pdf","evidence_map":"evidence_map.json"}`。地图中第 1 页标题和讲者提示指向 M，定位在 demo.pdf 物理 1 页。无转换器则没有 PDF、`run` 非零；仍可 `finish` 留已有件。正式使用边界与顺序见 `SKILL.md`。以下以 `deck` 代表入口（正式环境用默认路径，不带例子的全局参数）。

## 输入、计划及讲解

`deck --help`、`deck 子命令 --help` 查参数。全局参数在子命令前。`prep --template 目标.pptx [--start 原稿.pptx]`，两者至少一项；POTX 会在工作区只转换主内容类型为可读 PPTX 副本。默认登记案例目录下除任务说明、资源清单、模板、起始件、隐藏路径外的文件，核对 `inputs_found` 并用 `--source` 补登记。只有工单明确限定子集时才 `--explicit-sources-only` 配合逐个 `--source`，在 `changes` 说明。案例正文嵌有唯一证据时可显式登记 `--source case.json`，定位精确到字段，不把任务指令当研究发现。

`WORK/desk.md` 是短索引，非事实层；`sources/<摘要前缀>/reading.txt` 保留物理页界，`p0001.txt` 等逐页存档。`input_manifest.json` 有 SHA-256、稀疏页与候选图注，`template_inventory.json` 含实际画幅、跨母版布局 ID、各层形状、placeholder idx、原页完整普通文字与备注，分组/复杂图表须另查原稿。`reference_template_inventory.json` 是同时给出目标与原稿时的目标库存。

计划为 UTF-8 JSON。短格式见入口；也可用下列完整格式，逐条混用。输出 `deck_plan.json` 是展开版。证据 ID 以英文字母起，共 1–20 个英文字母、数字、下划线或短横。所有证据引用用 ID 数组或空格分隔字符串。

|位置|要求|
|---|---|
|根|`case_id` 原样，`audience`、`duration_sec`（秒，上限）、`slide_constraint:{mode,count}`、`source_review`、`evidence`、有序 `pages`。可选 `required_roles` 和非空 `role_rationale`、`changes`、`uncertainties`、`requirements`。时长与页序按工单，而不是默认角色凑页。|
|全源|`source_review[相对文件名]:{state,detail}`。`used` 有实际页链接；`reviewed_no_use` 说明已读范围及不用原因；`unreadable`/`missing` 写受阻内容与影响。主文、附录、补充数据、勘误均反向查页。|
|约束|`requirements` 例：`[{"item":"指定页脚","state":"met","observation":"采用目标母版固定文字，导出另查","pages":[2,3],"pdf_text":"LAB"}]`，`pages` 从 1 起。科研范围给 `e`，看是否落到指定页，逐页必有则分条登记。`pdf_text` 按页仅查去空白的字面串；图标、位置另核。未解决用 `unresolved`、缺件用 `missing`，不能只为签完而填 met。|
|证据|`evidence[ID]:{source,page,loc,quote,kind,ownership,status,review}`。种类、归属和状态用入口枚举。PDF 的 `page` 是 1 起物理页，印刷页码、章节/段落、图号/分面、表号/行列或公式写 `loc`；`quote` 用连续短原串，表头与各行分别给，`review` 记核到的条件、方向、误差和归属。图无文字则引同页可核标签/图注或明确记录为图像观察而非原句，保留裁图定位与目检。缺失项保留已知出处，`quote` 明写无可用引文及原因，不能假造。|
|单页|`role,title,title_e,seconds,notes,notes_e`。`body:[{text,e}]`，可选 `transition`、`qa`、`caveat` 字符串和 `visuals`。口头补充、问答、边界都用 `notes_e` 覆盖。`notes` 本身要能说；`transition` 是衔接语，不是动画。脚本写原生备注并附讲时、证据定位。`speaker.md` 是按计划时钟展开的外置手卡，不是讲时实测。|

**把长文变成可讲的比较**：先辨别实验、观察、仿真或综述。实验给对象/分母、对照、指标与方向，尤其误差定义和重复层级；观察研究说相关而非因果；理论给假设与适用域；综述说清谁做了什么、不同协议为何不能合并。主结果页不要只写“性能提升”：先说比较口径，指出最能区分解释的一组数据，再说例外、代价或未知。数值派生须获允许，保留原数、算法和精度，标为据源计算。没有原图、统计检验、显著性或跨场景验证就不要补造。末页回到听众要做的判断。把删减理由、反例和易被追问的分母放进备注，不把关键前提只藏在备注。

## 起始稿、换版与定位

`reuse` 指原页序号，不是 slide_id。不能重复。原图形按库存 `id` 而非 idx 编号。逐页选以下模式：

1. `preserve:true`：冻结显示与已有备注。照录 `title` 和已有 `notes`，普通正文按原对象顺序拼接，保留换行。其他对象如图用 `keep:{"5":{"why":"保留原图","e":"F"}}`，确属装饰才 `decorative:true`。不填新图、槽位、样式、额外话术或来源条。无原备注时另给外置 `notes`，原页不加，报告限制。回读页和备注的 XML 与各自关系部件，字节有异即阻塞。仍要查依赖、动态域、原稿和成品同环境实导。标题无法定位等情况不擅自解除保护。
2. `notes_only:true` 加 `edit_reason`，不填 `preserve`：保留页内显示，正文和其他物件照上面登记，授权后更新备注。已有备注原串在映射的 `original_notes`；新增备注会新增关系，不能宣称关系不变。全局页脚、字号等不重设冻结页和仅备注页。
3. `preserve:false`：授权改写。默认保留该页原版式；`keep` 指定需原样留下的对象，其他旧内容会移除或替换，备注重写。被保留的对象会占空间，不重复写入。省略开关不是冻结保护，只有纯文本严格同文同备注且显式关闭来源条等极窄条件可能走 `exact_text`。原稿未被引用的页会删除。核 `dispositions`、`dropped_start_pages` 与 `changes`。模板含样例页但要求基于这些页修改时，按起始稿登记，不能当作仅提供母版。

**换版**：两件均有时先查 `compared_to_supplied_template` 和画布。若只允许沿用不同的起始设计，按实际授权写 `template_decision:{state:"allowed",detail:"依据…"}`。若要求基于原页整体改到另一套目标母版，在根写 `"remount":"工单明确要求替换全稿设计、清理旧页并改用目标"`，每个复用页均需 `preserve:false`、目标库存 `layout` 和 `edit_reason`。脚本以起始演示包为基础保留复用页身份，导入目标母版、版式、主题、表样式，替换画幅和默认文字样式，清除旧页背景/配色覆盖并连接目标占位符；不引入模板样例页。改画幅不能直接 keep；同画幅也仅支持保留非占位对象。目标嵌入字体、外部依赖、复杂关系、动画/转场或冻结要求不适用。不是对任意 OOXML 的无损迁移；有播放设置、节、自定义放映、链接、分组、旧注释或特殊备注母版要另核。冲突保留部分，不以选择单件冒充双重满足。`build_report.json` 查原页 `prior`、新页 ID、`layout_part`/`master_part`、模板部件指纹与实际文件摘要。

**版式**：`layout` 用跨母版数字 ID，未指定时按几何选择。常规 `slots:{title:0,body:1,v1:2}` 用真实占位符 idx，也可给相对整张幻灯片的 `[x,y,w,h]`；`reserve` 为这类框的数组。正文多槽时改用 `body:[{"text":"…","e":"A","idx":1},{"text":"…","e":"B","idx":2}]`，所有正文均给 idx，不再设 slots.body。文本优先写普通占位符；图表、图片按槽位几何放独立对象，不保证仍有占位符链接。槽不足可能分区或补框，禁止补框时必须选兼容布局，检查 `bindings` 与实际对象。`source_strip:true` 可申请加可见 ID 行，默认不开；图注本身有 ID。页脚文字用 `footer:"授权原串"`，动态页码 `number:true`，允许根或单页设置，只从唯一的原生页脚、页码域占位符创建；已有静态品牌不要重复加，覆盖前先核页脚权限，若封面不用可在该页设 false。页码默认从 1 核起。

`font_pt` 根或页级整数 pt，默认 `title:30,body:22,caption:14,table:16,chart:14,source:13`，按目标层级设置。生成文字不靠自动缩字，默认会显式设置字号、行距和无项目符号，保留母版不等于严格继承字体规则。若模板锁死这些属性，须核可行性，不能称无损。只有许可时用根/页级 `style:{"title":{"theme":"LIGHT_1","bold":true},"body":{"theme":"LIGHT_1"}}` 等选择原主题色或 `latin`、`east_asian` 字体；支持 title/body/caption/source，单页按角色覆盖。柱/条形可用 `series_theme:["DARK_1","ACCENT_1"]` 等每系列一个不同主题槽，不能擅改指定颜色。核背景反差、主色与明暗两种投影，不依赖颜色传达唯一信息。

## 图表、证据与预检

- `probe` 需 PyMuPDF，给块/内嵌图/表的候选几何，表格合并项、分面和边界要对原页。`crop` 支持 PDF、PNG、JPEG 等静态图，图片输入用 `--page 1`，`--name` 用字母数字开头，可接字母数字、`_`、`-`，最多 65 字符。`--ocr 语言库名` 可选。裁剪名如 `panel` 对应 `WORK/crops/panel.json` 与 PNG，映射里有原文件 SHA、区域、物理页、截图 SHA 和导出方法。不要裁掉坐标、图例、分母或误差定义，分面错位时回原页重取；图内文字按置入后的最小 pt 估算，提高 DPI 不能放大字号。`label_probe` 给可抽取的内部和跨界文字样本；`crop_text` 只查完整位于裁区的截取文本，不等于正确识图。
- 每页 `visuals` 最多 3 个。共用 `kind,caption,e`，caption 说明原编号、必要条件、数据与示意/重绘之别；`image` 再给 `asset`。`table` 或 `chart` 示例：`{"kind":"chart","chart":"column","unit":"Delay (ms)","caption":"按表号与列次写明出处","e":"T","cells":[["Run","Before","After"],["A","4.20","2.10"]],"row_e":["H","A"]}`。每个单元格用原始非空字符串，每行含表头必有 `row_e`；原串若是单行、每行一个 verified ID，改用 `from_rows` 指定 `"|"`、`"\t"` 或 `","` 可从引文拆列而不抄第二遍；核合并表头和所有列次。纯数值才画原生 `bar/column/line`，至多 12 类 4 系列，工作簿存数值，尾零按表和引文回查；不丢区间、百分号、缺失或复杂误差来强画。表最多 15 行 9 列，过密换布局或在许可下分组。
- `from_rows` 不能代替原文检查。`excerpt_check` 按 NFC 去空白做物理页 PDF 或小型 UTF-8 文本文件（如 TSV）字面查找；`hit` 不证明分母、列次或推论正确，短引也可能恰好命中别处。`not_found`/`unavailable` 回查原件。表行纯数字会对行引文，单一分隔行还对列位；计划 `fact_checks` 在证据地图逐条给可识别的数字、常见单位和图号。单位在同源同页同表的括号表头/表题中可作为 `table_context` 间接依据，仍要查每列量纲。层析、统计符号、换算、负号、全角字符及标注语言等可能误报或漏报。按来源修复，不能改引文去迁就生成文本。
- `compare_columns:["参考列头","比较列头"]` 可指定两个可比数据列，同量纲、同指标才用。恰为 Before/After 等常用前后列名时也会试读。`pair_probe` 只对纯数字逐行比较，核标题中部分升降词与箭头方向；对呈现为实测的示意/仿真、本文与他人归属混用也仅做词面提示。没有发现问题不代表推论成立。逐条问：数字是不是属于这个组？列次是否反了？否定有没有丢？范围是否扩大？
- 表与含 ID 的表注合用硬槽。优先按内容分列，必要时在槽内收内距和行距、重分列宽，保留字串与字号。禁止这些改变的模板不要用紧凑稿。无安全排法会在保存前拒绝，并提示所需单维空间，估值不是授权，也可能误拒。按许可换版式或拆列重复标签、拆行重复表头，连带更新证据、讲时和页数。不能擅自解锁、扩框、降字号或删数据。

## 实导、交付与恢复

1. `run` 等于先 `build` 后 `render`，默认计划 `WORK/plan.json`，可用 `--plan 文件`；可 `--soffice 可执行程序`，默认导出超时 90 秒，`--timeout 秒` 调整。首次成功构建立即发布可编辑 PPTX、`deck_plan.json`、`speaker.md`、`evidence_map.json`、`build_report.json` 和部分结果。结构/几何报警不一定返回非零，读 `delivery.json`。重复 `run` 发现输出中已有 talk.pptx 时在工作区 `retry-*` 另做一套，构建或实导失败、原本无结构问题而本轮新增时不替换原输出；错误记录在打印的试版路径。成功切换把旧的受管文件移到 `previous-*`。此移动不是原子事务，重要版本另备份。失败后核对仍在输出中的版本并据实说明未完成项；`check.md` 或审阅草案可能指向试版。不要串用轮次。单独 `prep`、`build`、`render` 会清理对应旧件；`prep` 只在首次或输入变更时用。自定文件名/副本由调用者自行同步和核哈希。
2. `render_record.json` 有实际命令方式、版本、文件哈希、页数/尺寸、逐页字体和预览。PyMuPDF 下看 `geometry`：`text_probes` 比对连续字行和槽位，`glyph_id_zero` 查缺失字形候选；`contrast_samples` 用 PDF 字色和实渲染区域众数像素估反差，覆盖率不足的区域跳过，低于 2.9:1 是检查提示而非标准；`table_probes` 以横线和表注文字估间隔，`gap_pt` 小于 2 或读不到须特别复看；`legend_probes` 查多系列图例文字/键，`column_probes` 仅在多系列正值簇状柱形、可定位色键、标签和线性刻度等条件下反测柱高与系列次序。`not_measured`/null 绝不算通过。多栏、遮挡、复杂背景、非方块图例、文字转曲或扫描图片会误判。`work/check.md` 为导出时的排查索引，不代表最终结果。逐页实看导出与源文件，另查小字、遮挡、字形、颜色、图内标签、母版和编辑/播放要求。
3. 未指定软件或版本不能冒称实测。有真实外部转换器时先 `build`，再 `render --pdf WORK内真实导出.pdf --renderer 名称 --renderer-version 版本 --deck-sha 当前PPTX的SHA256 --trace 实际命令或记录`，这是声明，仍须保存实际轨迹。无转换器就保留 `partial`。中文缺字先核现有字体；只有许可临时替代、PyMuPDF 可用且已备份时才试 `render --cjk-fallback`，用临时 Fontconfig 指向 PyMuPDF 内置 CJK 字体，仅影响直接 LibreOffice 子进程。可能替代其他字体且不保证生效，不会把字体嵌入 PPTX。检查授权，全部重审，不改变系统配置。
4. `finish [--fields 文件] [--review 文件]`：审阅用 `review_draft.json` 副本，逐页 `state:"ok"` 只在确实完成视觉与原文核查后用，`observation` 写具体所见，`resolutions` 保留对应 issue 并逐条给 `observed`；真实问题应改稿，不签掉。`font_state:"checked"` 配 `font_observation`、`font_substitutions` 列表；不明填 `unknown`。绑定当前 `render_sha256`，变更重导后旧审阅不可沿用。无能力目检就省略 `--review`。不把自动试验写成人工验收。
5. 按原合同交 `result.json`（始终含 case_id），`delivery.json` 存原始合同及工具全诊断。工具尝试推断 Schema 必填及旧式列表/字段树，常见顶层 `pptx/pdf/evidence_map/page_gold/render_record/speaker_notes/preview_files` 按实际文件给路径或路径列表。`page_gold` 指本次逐页参考地图，不是独立认证。对照合同逐一检查字段、类型、路径、数组每项和嵌套语义；推断器不能读懂自然语言合同。要内联内容、指定路径或自定字段时在 `fields` 传完整顶层值（非深合并），如 `{"slides_meta":{"count":1}}`。`sources`、`changes`、`artifacts` 等同名业务字段也可映射，原工具值留在 delivery。不要传 `case_id,status,stage,output_contract,run_state,generated_at,observed_wall_time_sec` 或缺件/阻塞诊断等保留键。若合同与保留键冲突，另据实按原结构映射并复核，保留诊断、不升状态。`additionalProperties:false` 且有 `properties` 时只投影合同字段和 case_id；禁止 case_id 的矛盾不能签完。检查最终 `missing_contract_fields`、`completion_blockers`，早期 null 不算交付。字段文件每次 finish 重传。缺件、未知、运行失败分别在 `run_state.missing/unresolved/failed`；无法自审为完整保留 `partial`，失败记录与有效部分同交。
6. 复跑从原件和摘要开始，按 `versions`、模板/起始件和来源清单重做 prep。裁图按页图对象顺序，将 `evidence_map.json` 的 `provenance` 中相对文件、物理页、`region_norm`、原 DPI 及 `deck_plan.json` 对应 asset 名（去 `.json`）传给 crop。将展开计划放到工作区，重做 run 和 finish。比较实际页序、版式、逐页地图、实导与原生数据，不要求含时间戳的压缩包逐字节相同。工具墙钟只从 prep 开始，不代替端到端测量。

维护：`python3 -B "$S/scripts/selftest.py" "$NEW_EMPTY_DIR"` 用自造工程件回归装配、引文、表、图、错误路径和部分交付；具备真实 LibreOffice 时追加 `--soffice "$OFFICE_EXECUTABLE"`。故障注入会使自测目录最终停在失败样本，按退出码与末行判定测试。仅在独立空目录运行。变更模板或 Office 版本后须另外复验实际演示、字体和导出。`core.py/evidence.py` 管计划与证据，`slides.py/mount.py` 管原生装配，`sources.py` 管物理页，`quality.py/ink.py` 管实导探针，`desk.py` 管工作区索引，`contract_rules.py/deck.py` 管合同和各阶段。
