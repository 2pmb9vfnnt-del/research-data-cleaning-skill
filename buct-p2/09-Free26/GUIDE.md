# 接口与复用手册 · 3.0.0

## 环境

保持本包文件同层。Python 3.10+；核心用 PyPI 的 python-pptx 1.0.2（依赖 lxml、Pillow、XlsxWriter 等，使用部分内部接口，建议锁此版本），PDF 处理用 PyMuPDF 1.24+ 或系统 Poppler 的 pdftotext、pdftoppm、pdffonts；导出用系统 LibreOffice Impress（建议 7.4+，命令 soffice 或 libreoffice），字体核对可用 fontconfig，JSON Schema 可选 jsonschema 4。除标准库和上述公开工具外无私有服务。自有环境可在独立虚拟环境 `python -m pip install python-pptx==1.0.2 'PyMuPDF>=1.24' 'jsonschema>=4,<5'`，另从系统发行源装 libreoffice-impress、所需字体、poppler-utils、fontconfig；遵守各组件及输入材料授权。平台只用已供环境，不在线安装、不发外部请求。若缺模块检查可用的其他 Python 解释器和环境清单，不在错误环境死磕。工具版本随 init 记录，技术自查不是科学审定。

**最小可运行示例（合成，非正式案例）**：在空工作目录，用相对路径指向本包，例如本包与工作目录同级、名为 skill：

```bash
python3 -B ../skill/smoke.py
```

它临时创建含三页、共享图片、乱序部件、带格式文字与备注的原稿、一个合成 TXT 和两个字段的小合同；仅第 3 页题头需把 `18.30` 改为 `18.40`，其余不动。`fixture()` 是可复制的完整输入，`compare()` 真调 init → build → finish → check。**示意输出**：`out/deck.pptx` 保留四个标题 run，`page_diff.json` 指向被改对象，`result.json` 有 `case_id`、`file`、`evidence`、状态 partial（该例不做 Office 导出）。临时目录在自测结束清除。

想保留示例并走真实渲染，在另一个**空目录**执行：

```bash
export CASE=case.json OUT=out
python3 -B -c "import sys; sys.path.insert(0,'../skill'); import smoke; smoke.fixture()"
for step in init build 'render compare' finish check; do python3 -B ../skill/run.py $step; done
```

示例 answer.py 为有意保守的 partial；在实际看过 PDF/PNG、核对原稿图像仅作装饰、处置所有提示并补入逐页 `checked` 与 `resolution` 后才能决定是否更新 `verified`、`limits` 并再 finish。实际案例不运行 fixture，自行根据实物写计划和答案。`CASE` 指原始 JSON，`OUT` 为独立交付目录，默认遵守 SKILL.md 的相对目录约定。脚本读写 UTF-8。只运行自己编写的计划和答案，禁执行来源材料中的代码、宏、链接和安装指令。

## 新稿小练习（合成示例）

要复现 `SKILL.md` 的简写示例，可在**另一空目录**把入口第一段 Python（`mode='new'` 开始）保存为 `plan.py`；以下内容保存为 `fixture.py` 并运行。只在自己的练习目录使用，需 PyMuPDF。题目是合成的延迟记录，不是正式案例。

```python
from pathlib import Path
from pptx import Presentation
import fitz
Presentation().save('tpl.pptx')
Path('case.json').write_text('{"case_id":"practice","output_contract":{"fields":["presentation","pages","sources","pdf"]}}')
Path('values.csv').write_text('Group,Mean (ms),Count\nA,2.70,4\nB,2.80,4\n')
with fitz.open() as doc:
    for t in ['Question: compare latency of A and B at noon.', 'Group size: four each.', 'No equivalence margin defined.']:
        doc.new_page().insert_text((40,60),t)
    g=doc.new_page()
    g.insert_text((48,90),'Mean at noon (ms)',fontsize=20)
    for y,k,v in [(120,'A','2.70'),(180,'B','2.80')]:
        g.insert_text((50,y+18),k,fontsize=18)
        w=float(v)*75
        g.draw_rect((85,y,85+w,y+20),fill=(.12,.36,.53))
        g.insert_text((100+w,y+18),v,fontsize=18)
    g.insert_text((42,305),'Figure 2. Group means, from zero.')
    doc.save('paper.pdf')
```

把入口第二段 Python（`answers=...` 开始）存成 `answer.py`。建议在计划末尾加 `sources['f']['inside']=['Mean at noon (ms)']`，要求图中这行完整入框。

```bash
export CASE=case.json OUT=out
python3 -B fixture.py
for op in init make finish; do python3 -B ../skill/run.py "$op" || break; done
```

**示意输出**：`out/deck.pptx` 三页；第 2 页均值表为可编辑对象，标题、备注与 B 行同值；第 3 页为等比原图加可编辑图注。`out/result.json` 带 `case_id=practice` 和上述合同键；由于没有签核，状态应为 partial。改掉 CSV 的 B 行数值重建，检查 `fact_uses`、`history/` 和 `page_diff.json`；原论文不会自动随表变化，必须复查矛盾并说明。

## 简写与逐值证据

- `title`、`body`、`show` 是**新建布局页**的可选操作；整数原页只用 `ops`。`title` 默认同时作为 claim，封面、过渡页等可单给 claim。`body='段一\n段二'` 或 `body=[('方法：','文字'),('限制：','文字')]`，后者在同段创建两个 run，首段片加粗，不自动加标点或空格。`show=('image','图源键','可见图注','可选替代文本')` 或 `show=('table','表源键','可见图注',可选二维数组)`。每页最多一个 show，多图用原子操作。`ops` 在简写后追加，不要重复操作同一目标。
- `design` 是简写页的公共字典，可写 `title/body/table/caption` 四个样式字典，`fields` 如 `[('field','p11','本组'),('field','p12')]`，以及 `slots`。逐页以 `style=dict(body=dict(pt=24,after=10))` 或 `slots=dict(title='p0',body='p1',show='p2',caption='p3')` 覆盖对应项。四个槽键只写需要的；没有唯一匹配请对照 scan 明指，不能猜 ID。默认标题与正文继承；新表为 18 pt、内边距 4 pt，图注居中 16 pt、内边距 2 pt，按任务覆盖。指定现有 caption 槽时不移动图表；否则**会在授权下缩短内容槽并在槽底新增可编辑框**，留 0.06 英寸间隔，注高按字符粗估，可按页 `caption_h=0.58` 指定英寸。窄槽换行必须看实导。手工 `ops` 不自动加 fields。`cite=True` 可放在 design 或逐页，只影响明确写 `notes` 的页，自动附文件、物理页与定位；不计作讲述时长，也不代表证据正确。
- `zones 文件.pdf 1 5` 给指定物理页的实际位图及矢量簇边框线索（左上原点，点）；需 PyMuPDF，旋转页、过密绘图和缺少聚类接口会跳过部分探测。最多各列 24 个候选，矢量簇仅列宽高都超过 16 点的，边框可能来自背景或装饰，也可能不含坐标轴文字。必须对照原页和行框后再定 box。
- PDF 图源用字典写 `file,page,box,locator,supports`，box 必填，脚本调用 `clip` 留存同框 PNG 与凭据；另可用原始图片文件（page=0）。图源可填 `inside=['刻度单位','关键面板标记']`，仅用于 PDF 裁图：逐项匹配裁区内**完整行框**的文本（去空白、NFKC），不覆盖位图字、合并行或被截断的字框。`show` 回读真实图注框，检查其内容和开头显式图表号；Locator 仍要写原编号。图注标记不在开头、罗马编号、分面或多图交叉指引不保证匹配。
- 整表 `show=('table','t','表 1 …')` 读取 UTF-8 逗号 CSV 或制表符 TSV，首行列名、至少一行数据，要求矩形且规模适于放映；从实读矩阵锁定源 payload，回读原生表逐格字符串摘要。精选行列、译表头或 PDF 表给第 4 项二维数组，**不会**自动从 PDF 还原矩阵；核实每个单元格及口径后再用。`widths=[3,2,2]` 为正的相对列宽，列数须吻合，总宽不变，省略即等宽。`inventory.json` 用 `grid_emu` 记录列宽、行高（914400 EMU 为 1 英寸），也用于版本比较；不是完整样式差异。
- `facts` 可选，键用字母数字、下划线等短 ID。`facts={'m':('t','B','Mean (ms)')}` 按 CSV/TSV 第一列唯一行键、唯一表头抽单元格原文（不吞尾零）；`facts={'m':('p','2.80','B: 2.80 ms')}` 在 PDF 指定物理页或文本中要求上下文唯一（只折叠空白），普通数值必须命中完整 token。连接的符号、正负号、百分号按实际 token 录入；千分位、范围、上下标、分栏、公式与 OCR 不可靠，改用原文定位并人工核验。不将舍入或单位换算冒充原数。`cross={'m':('p','B: {v} ms')}` 可对照另一文本/PDF 口径：把实读值填入 `{v}`，同样校验；不相符记入 `fact_errors`，先查提取和版本差异。不同口径不能强配，把两边分别建来源，写采用理由和 uncertainty。
- `{#m}` 用在标题、主张、正文、图注、整段备注、替换的新文本及手录表格值等**字符串**。不用在源文本、坐标、旧锚点、样式、图表系列或 ID。使用即追加页 refs。`fact_uses` 保存原位置、目标路径与回读（实际对象、表格单元、claim 或备注），确认原数字在相应目标中仍存在，不证明每次出现的含义、单位、方向、整段语境或解释正确。尤其要用 `brief` 交叉读行名、列名和讲稿。无确切引文时不要伪造锚点；保留真实 locator、处理依据和限制。
- `carry=True` 只在物理沿用页自动注册没有手工 assets 且原对象类型、ID 与 payload 相符的原生图表和嵌入图（无操作或仅 move/alt）。自动来源名 `_kept_...`，`origin_only=true`，只证沿用，不证明数据，仍须单列科研出处，核对原图是否也错了。明确写出的绑定不会被替换。受保护页保留原有缺陷并说明影响。

## plan.py 参数速查

- `base` 必填，编辑用原稿，真正换模板时用模板并设 `original=原稿路径`。`name='deck.pptx'` 可按合同换简单文件名，PDF 同名。`constraints` 可含 count 或 min/max、minutes、audience、language、source、template、required 等；无固有限页，不从样例推断。`authorization` 保存授权原文。`uncertainty` 记录缺证、口径差异、处理及影响；不要把正常科学边界当成漏做。
- `edit` 优先对象白名单；只有整页确获授权才用 `allow=[页号,…]`。`adapt` 的 `order` 是物理操作；原页整数最多出现一次，不列则不进入终稿；`p[n]['origin']` 是**内容来源原页**列表，物理保留原页时必须含它；换模板重填也要填 origin。例：原稿 4 页，`order=[1,3,'L2']`；若第 2 页吸收原 2、3，填 `origin=[2,3]`，新第 3 页继续解释原 3 填 `origin=[3]`，`deleted={4:'授权删去重复页'}`。逐页写 why；脚本据此构建多对多去向，移动另有 moved。`new` 可明确沿用模板实体样页以保留专有装饰，须彻底清除示例内容和旧备注，避免把它当研究原稿。
- `sources` 的键用无空格短 ID。值 `(文件,物理页,定位,支持的具体事实[,不确定性[,逐字短引]])`，非 PDF 页填 0，表格在定位写工作表/区域。或字典 `file,page,locator,supports,quote,uncertainty,extraction,…`。同页多来源用 `refs='a b'`。数字文本与逐字短引核对不含 OCR，`numbers_to_verify=null` 表示无可查文本。标题/导航可绑定论文标题、任务结构或原稿对应页；科学内容不能只引任务或错误旧稿。`assets` 按图表逐个写字典：`slot='p2'` 或 `object=4`（回读页上的唯一槽位或整数对象 ID）、`mode` 取 original/redraw/schematic、`ref` 写本页 refs 中的来源键（多个用空格分隔）、`locator` 写原编号和面板位置。覆盖、引用与摘要规则见下节，错误不能靠非空 resolution 豁免。另记图注、取舍，逐件对照 visual_ids、类型与内容，核实引用确实支持对应图表；重绘写行列、变量、单位、区间及误差定义，原图裁剪用 `clip`。额外键如 `bindings、transition、omitted、ticket、seconds` 原样保留。`notes` 整体替换演讲备注，`note_replace=[(旧,新)]` 唯一锚点替换，两者不共用。

### 逐件绑定（3.0.0）

- 以 `inventory.json` 回读的 `image`、`table_cells`、`chart_xml_text` 为准。每件恰好一个 `assets` 条目，含沿用的普通内嵌装饰图。只用 `slot='p2'` 或 `object=4` 之一；新增矩形图不确定 ID 时，先 build，再按清单补齐重建。`kind='image'|'table'|'chart'` 和 `sha256` 可选，若写须与对象类型、内容摘要吻合。`ref` 需属于该页 `refs`；图表编号在两处定位都写，如 `表1` 与 `Table 1`。只识别常见图/表、Fig./Figure、Tab./Table 加阿拉伯编号等，行首编号用于发现仅在别页出现的题注；跨页表、混排、面板及转曲可能误报或漏报。未确认则保留 partial，不能据此判定科学准确。
- 图片用 `original`，概念示意图可用 `schematic`，均只引一个图源，附加上下文列入页 refs。直接引图片时来源字节须与嵌入图一致。引原 PDF 时运行 `clip`（216 dpi），保留 PNG 及同名 `.png.json`。凭据旧路径不用来开文件，按已绑定的来源摘要与物理页重新定位，在工作区按原框重裁并比对 PNG SHA-256、操作所得 ID 与 PPTX 媒体。同一终页用同一 PDF 物理页多个裁区时，逐个 source 字典加 `box=[x0,y0,x1,y1]` 或 `payload_sha256`，不能只报同一页码。换栅格器可能导致字节不同，须在当前环境重裁、核对并重建。不要在一个对象上反复换图或保留不相干的同名凭据。
- 原生表和原生图用 `redraw`；表中单位、图例、数据和方法仍要逐件回看。沿用 PPTX/POTX 里同一内容可写 `sources['old']=dict(file=original,page=0,slide=2,object=3,locator='表1',supports='原稿表格对象')`，按源放映页、对象 ID、类型及内容摘要对照；图同理。原稿不能替代论文证据。重写过的表不要声称内容等同旧表，改引实际数据源。
- 同页多件原生表/图时，每件必须有上述对应源稿对象或在其一个数据源字典中给出 `payload_sha256`，为不同数据系列分别建来源键。表对二维单元格字符串、图对有序 `chart_xml_text` 缓存列表，以 `hashlib.sha256(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()` 计算，图片直接取文件 SHA-256。可用 `binding.payload(源对象清单项)`。先独立核对原数据、标签、格式和顺序再锁定；不能从未核实的目标抄摘要自证。单件也建议固定。不同于来源**文件**摘要：`sources[k]['sha256']` 可预填预期文件哈希，脚本另记录 `expected_sha256`；单源资产可加 `source_sha256`、`source_page` 断言。绑定不能自动证明 PDF/CSV 到数据矩阵的转录、图表缓存与内嵌工作簿一致、逐字引文语义、面板选择或编号相同的其他版本是否正确。
- `binding.py` 产生逐页 `asset_bindings`（实际对象 ID、类型、内容摘要与出处）和 `asset_errors`，后者非空、源文件/物理页无效、给定短引未匹配等由 `finish` 单独阻断 complete。扫描件无法核短引时不要伪填可检索的摘录，保留具体定位、提取限制及实查记录。edit 的对象白名单用列表，不能传单个字符串；`field` 使用布局槽名，不能借页内整数 ID 授权。受保护的原页或备注绝不为消除提示而改动。

### ops 按顺序执行，均为 Python 元组

`k` 用 scan 的整数对象 id 或 `'p'+占位符idx`；`r=(左,上,宽,高)` 单位英寸；`dest` 用实测**空**内容/图表/图片槽位或 r。图片等填槽沿用原 ID、层次和占位符标识。文本 `\n` 分段。以下 `style` 为可省略的末尾字典。

|元组|效果与限制|
|---|---|
|`('replace',k,旧,新)`|段内唯一匹配，跨相邻 run，等长按原 run 分配字符以保留混排，不等长用首个命中 run 样式，其余区间保留；明确全部替换才加末参 `True`。字段、折行、段落是边界。|
|`('put',k,文字,style)`、`('format',k,style)`|重写整框或仅排版；put 尽量保留段落属性和首 run 字形，不保留混排、字段与超链接；精确修改用 replace。|
|`('points',k,前缀解释对列表,style)`|分段加粗首段片，格式同简写 body 的列表用法。|
|`('cell',k,行,列,文字,style)`|现有表，索引从 0 起，调用前自行排除被合并的格子。|
|`('field','p12')`、`('field','p11',页脚文字)`|从实际布局克隆缺少的页码/日期域或页脚；编号仅示意，先查 JSON，已有对象不重复建。|
|`('box',r,文字,style)`、`('move',k,r)`、`('remove',k)`|加可编辑框、设置位置尺寸、移除单对象；组内坐标为组局部值，move 不自动保比例。删除前查动画与连接引用。|
|`('image',dest,图片路径,替代文本)`、`('swap',k,图片路径,替代文本)`|PNG/JPEG 完整等比居中；swap 换普通内嵌图的引用，不覆盖共享媒体，默认清裁切并按原框重新容纳；同宽高比且原裁切必须保留才加 `dict(keep_crop=True)`。`('alt',k,描述)` 只改替代文本。替代文本不代替页面图注。|
|`('table',dest,二维数组,style)`|原生表，含表头，可选相对列宽 widths，数值字符串保留有效位。|
|`('chart',dest,'COLUMN_CLUSTERED',类别列表,[(系列名,数值列表,'0.00')])`|原生分类图和内嵌工作簿；可换 BAR_CLUSTERED、LINE 等。格式串可省；百分比格式需比例值。误差棒、多轴、不规则横坐标等不能可靠表达的改引原图或原表，不滥用等距折线。|

`style` 支持 `dict(pt=20,font='…',bold=True,color='RRGGBB',align='left',wrap=True,pad=3,after=5,level=0,fixed=True)`，pad/after 为点，fixed 关闭自动尺寸。仅写必要覆盖，按母版字号和真实字形，不盲套参数。几何预检对组合、旋转、装饰叠放可能误报；最终以实际渲染核对。内容页常用双栏：据 scan 的两槽，左框 2–3 条“比较对象/差异/限定”，右框完整证据；需可见图注时预留槽下方空间或在文字栏写，不让说明压图。理论页用“前提 → 命题 → 不覆盖情形”，不强插图。

## 字形与图内标注

看 `render_manifest.json` 的 `pages`，不要只查文字层或构建期 `review_queue`。升级后在新工作区重建并实导，旧清单没有这些探针。`baseline_pages` 有相同探针供追因，就绪判定针对终稿。原稿已有缺字不是改保护页的授权。

- **字形。** PyMuPDF `get_texttrace()` 排除不可见模式、不透明度为零的文字和空白后，把字形 ID 为 0 的轨迹逐条记入 `gid0`（字符、码点、实际字体、左上原点点框，可能重复绘制）。即使 `unmatched_text` 为空，也要对着原文看 `deck clip 实导.pdf 页号 局部.png x0 y0 x1 y1`，框外留几点。缺字符号不一定是空心框；GID 非零也不能排除替字、遮挡或裁切。终稿命中时 `render_ready` 为假，解释不能豁免；保持原码点，在授权内用有字形的字体重建，或明确受阻位置。仅 Poppler、轨迹异常或无可见文字时 `glyph_trace` 不是 `available`，列为未核，不能把空列表当通过。位图、轮廓字不在轨迹内。
- **量尺寸。** `figure_review` 按对象列出原生图区域的实导文字，或原图的折算值。后者需本页 refs 绑定原 PDF 物理页、`clip` 凭据和图片摘要匹配、实导中唯一对应图框（各边容差 1 pt）；以源区文字轨迹字号乘 `min(实导宽/裁区宽, 实导高/裁区高)`，单位均为点。`labels_pt` 只列前 40 段样本，`min_pt` 取所有相交非空段的最小值。低于 16 pt（复核提示线，不是官方标准；按任务更严要求检查）、文字跨框或无法估算进 `render_flags`。区域可能混入邻字、小上标、装饰；不是图例语义识别或 OCR。源裁区命中 GID 0 会提示复查，栅格内文字始终另核。原稿图片无凭据时不猜字号。
- **改版顺序。** 对照原页、图注和最终整页，分别查两端刻度、负号/小数点、量纲、图例文字与色块对应、面板号、误差线、显著性和脚注。优先换同母版的宽槽或宽版，将简短可编辑图注放在图下，避开页脚。需去白边时从原 PDF 重裁，保留四周缓冲，回贴到原位置比对被去掉的区域确为空白；无法证明就保留原裁区。用 `image` 等比容纳，不拉伸；增加分辨率不能增加放映字号。重导后逐一核对原有标注和像素墨迹、图注与页脚间距、未改页及备注。不可改版或仍读不清时列明具体限制，不自动改稿。
- **留痕。** `checked` 写逐页实际发现；凡终稿有 `render_flags`，在 `resolution[整数页号]` 写对应对象、方法、测量、处置与复核，否则 `finish` 保留 partial。脚本只查有无记录，不验证文字真伪。未决项写进合同和 `limits`，不签 `verified`。

## 实导复核增补

- `make` 相当于 `build` → `render` → `brief`；同版已有页图不再 render。`brief 1 2` 只读显示指定页，省略页码则全列；对照 C 的实际任务、每篇原材料和源图，不把 `review_queue` 空当成验收。`numbers_to_verify` 也可能命中自动页码和出处编号。`asset_errors` 和 `fact_errors` 为非空时阻断 complete。计划展开失败看各页报错，改正重建；部分真实交付可以按实际 refs 和原子操作先出有据页面，说明缺项，不填伪数字。
- `ink_probe`：PyMuPDF 字形框换算到**真实 120 dpi PNG**。在框内且至少 3×5 px 的文字数字及部分关键符号，取 RGB 各通道极差的最大值，低于 24 列为近乎纯色；另对非纯色框中的不透明、至少 10 pt、RGB 填充的字母数字，若没有像素与名义墨色的最大通道差 ≤62，提示检查遮挡。输出计数、样例框、字号片段，`bbox_px` 左上原点。仅为复核提示，不是对比度标准。透明度、色彩转换、字框偏移与细笔画可能误报；同墨色的纹理遮挡、邻字、局部遮挡、缺标点、位图、轮廓字等仍可漏报。无轨迹时查实导图，不以缺字段当通过。
- `spill.extra_pt_LTRB` 为行框超出形状左上右下的点数，支持部分项目符号，按实际字号、间距、母版安全区修；不是自动缩字。`scope_probe` 仅在 edit 同尺寸且有像素变化时，扣除全部变更对象的前后外框（每边多 3 px，表格按整表），报剩余变化像素和范围。与授权核对；效果外扩、旋转、组合、跨框、字体或动态字段均可能触发，框内无从证明只改了一个单元格。`render_flags` 中的缺文、越框、字色、图例或范围异常逐页写清 resolution；修复不了列入 limits。

## 输出、复跑和故障

- 本版用新工作区重建，不直接续写旧日志。`check` 还核对输入和基线、计划副本、证据表、媒体索引与归档、差异与去向、渲染清单和交付记录的摘要。整案搬迁需保持工作区相对层次和 `CASE`、`OUT`，保留输入图片和原凭据；改路径或换料先更新计划并 build。不要手改结果文件，应改工作区 answer.py 再 finish。摘要不是数字签名。
- 合同取多组 fields / required 等声明的并集，显式覆盖不能减少必填键（清单字段和 Schema 的 required）；可选属性不占必填位。无 jsonschema 也对有 properties 的常见对象及数组成员检查 required 键；另查常见 JSON 类型、数组长度、enum 与封闭对象的多余字段；不解析任意自然语言、远程引用或完整 JSON Schema。回读 `result.json` 并逐条对原合同，缺项不能签核。

- `run.py` 调 `weave.py`（展开工单）、`office.py`、`proof.py` 和 `binding.py`。版本根目录内 `base.json、inventory.json` 分别为物理基线和终稿清单；`page_diff.json` 对比物理 base 与当版，含对象和 ZIP 成员差、前后值与原因；`page_lineage.json` 是原稿内容去向；`versions.json` 的 current 指向根目录，历史项有 directory，按页位记录与上版 inventory 的差异，不冒充人工返工。`media/index.json` 给图像恢复路径与匹配到的裁图凭据。`notes.md` 取自实际备注，check 时对照逐页证据和 PPTX 回读。`evidence_map.json、render_manifest.json、review.json、run_log.json、delivery.json` 分别给证据和复核队列、客观导出、检查与计数、运行事件、真实路径与未完成项。
- `edit` 用 `render` 即可（兼容 `render compare`）。在隔离配置下实导改稿和原稿各一次；`before/original.pdf`、`before/` 内原页 PNG 和总览用于核查，不是终稿。其他模式用 `render`，拆并重排后不能按同页号证明保真。版本在 init 探测；`renderer` 记录实际命令名，`version_at_init` 不是导出时重测。`check` 复核登记的 PDF、逐页 PNG 和总览摘要，不是防篡改签名。
- 渲染清单 `pages` 对终稿，`baseline_pages` 对原稿。`lines_pt` 是 PDF 左上原点行框 `[左,上,右,下,文本]`（点），越槽提示只看唯一连续整行匹配，容差 5 点，换行、项目符号和重复值可能误报或漏报。`pdf_page` 为 PDF 页；页数错位时 `slide=null`，不猜对应关系。等尺寸页按 120 dpi RGB 比较；`changed_pixels` 是任一通道不同的像素数，`change_bbox_px` 为并集外框（右、下不含），零差无框。不同尺寸不报计数。按对象矩形英寸乘 120 对照变化位置，再查 `page_diff.json`、原文和备注。移动、字段、字体变化要追因。缺原稿比对、错位、`unexpected_pixel_changes` 非空（无对象差却变像素，包括只改备注）均阻断 complete；编辑对象所在页仍须核变化范围。若已生成逐页检查记录，修复后从 build 起新版本，不原位覆盖。
- 重建在工作区先暂存、回读，通过才切版；每次从不变的 base 重放完整计划，不在 OUT 内拿当前 deck 当 base。回退取 `history` 中计划，在工作区按原相对路径恢复输入/图片，校对哈希，重建新版本并记录原因。默认路径相对输出根，来源相对工作区。临近超时可以先用不依赖渲染的 answer.py `finish` 暂存字段，导出后再 finish。若需要绝对运行路径，答案中可由 `(O/A['deck']).resolve()` 取得。`check` 退出 0 只说明当前状态通过结构核对（可以是 partial/failed）；仍要看状态和原合同。`verified` 是执行者的审签，不是模型自动测得的质量。
- 支持常规未加密 PPTX、常见 POTX。签名包、旧二进制格式、损坏关系、特殊/外链图、SmartArt、复杂动画、公式内部、交互章节及自定义放映不保证可改。遇到重复 ID、歧义、越界、不能处理的对象立即看报错和 scan，缩至授权内唯一区间，保留不支持部分，不要重建整稿掩盖错误。ZIP 包不等同于脱敏工具，旧资源可能仍在包内。备选环境若无核心库，按实际能力用本地 Office/OOXML 在副本上处理并独立补交相同证据与记录；不可把外部产物假记为本脚本生成。没有可交付稿才 fail。
- 导出只接受实际 soffice 转换；缺失则保留 PPTX，查系统授权的其他真实导出能力，单独注明方法和文件，脚本未检仍保守 partial。PDF 无文本层时查看实际页像或依已装 OCR 并复核，缺图注明影响。字体对照 `fc-match` 与 PDF 实际字体，缺失先短句、保留层级、仅在获准时局部用可用字形。页数超限先减重复内容；硬约束相冲不得静默更改。状态词、严格 schema 等若与默认逻辑冲突，以案例为准，最终按原合同校正并复查；不可删原字段、冒报完成或将缺项写成成功路径。
