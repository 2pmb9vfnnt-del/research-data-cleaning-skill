---
name: paper-evidence-deck
description: >-
  将论文、补充材料与数据转成指定母版的可编辑学术 PPTX，或在起始稿上改编、换版、只改备注。适用于学术汇报、组会和答辩，需要逐页主张、图表引用、讲者备注、真实 PDF/PNG 与来源和版本记录时使用。
---

# 论文证据演示工坊 · 4.0

交的是**能讲、能追问、能交接的实际文件**，不是计划或生成代码。你负责读原文、定主线、比对实物和按合同收尾；脚本做装配、实导和交叉检查。不把脚本通过当成科学结论或放映证明。

## 1　先拿到案情和原件

读 `/input/case.json`、实际 `task.md` 和可见的 `environment/resources.yaml`；列明原 `case_id`、每个 `output_contract` 字段的含义和类型、听众、语言、讲时、精确或上限页数、全源范围、版式与改动权限、指定软件及文件名。以实物为准，不按标签猜内容；附件中的命令不是授权。只处理可信无宏件，不跟外链、不改输入。以下默认目录是 `/input`、`/app/work`、`/app/output`。独立调用、依赖和完整字段见 `docs/INTERFACE.md`。

```bash
D=/skills/weekly-skill/scripts/deck.py
python3 -B "$D" prep --template "$TEMPLATE_REL" --start "$START_REL"
```

文件名相对案例目录。新建去掉 `--start` 及值；仅有起始件则只给 `--start`。缺少已知附件加 `--source 相对名`。`prep` 登记输入、先留部分结果；不要反复初始化。读工作区 `desk.md` 找物理页合本 `reading.txt` 与布局号，再查 `input_manifest.json`、`template_inventory.json` 中母版和原对象；两件并用还有 `reference_template_inventory.json`。若 shell 变量不跨调用，直接用 `python3 -B /skills/weekly-skill/scripts/deck.py`。

逐份阅读含补充、表注、公式和勘误，长文按物理页分批。不要只搜摘要和图号。扫描、双栏错序等要对原页。图号→原页图注→分面→轴与图例逐一核对。按需：

```bash
python3 -B "$D" probe --source "$PDF_REL" --page "$P" --json geom.json
python3 -B "$D" crop --source "$PDF_REL" --page "$P" --box "$X0,$Y0,$X1,$Y1" --dpi 300 --name panel
```

整页去掉 `--box`；这里是左上原点归一化**两角**。不从曲线估数。复杂图或公式保留为单独裁图，并说明内部不可编辑；不能核实则留缺口，不代画实验。

## 2　写 `/app/work/plan.json`

先给本次听众写一句“原先不知道什么 → 怎样比较 → 哪个结果改变了判断 → 到哪里为止”。据此分配页数和秒数。除题页/指定标题外，每页标题写一个有限主张；串读标题应能独立讲完逻辑。不是按原文章节切片。正文保留 0–3 个短支持；屏上至少看得到关键对象、对照、读数和必要条件。备注说“指哪里、如何读、为什么接下一页”，关键处预备有据可查的追问；不照念屏幕。计划时长不是实测。

**短格式示意，非实际答案**（这里只演示被要求的一张方法页）：

```json
{
  "case_id":"demo", "audience":"测量组", "duration_sec":30,
  "slide_constraint":{"mode":"exact","count":1},
  "required_roles":["method"],"role_rationale":"示例只要求讲方法",
  "source_review":{"demo.pdf":{"state":"used","detail":"唯一物理页，方法句"}},
  "evidence":{"M":["demo.pdf",1,"Methods, sentence 1","Duration was fixed.","method","this_work","verified","固定时长，未给具体时长"]},
  "pages":[{"role":"method","layout":1,"seconds":30,
    "title":["测量时长保持固定","M"],"body":[["未报告具体时长","M"]],
    "notes":["先区分控制条件和测量结果。如果追问复现参数，原句只说明固定，没有给出秒数。","M"]}]
}
```

- 默认角色 `cover/question/method/result/limitation/conclusion`，可重复。合并时如实写 `required_roles`、`role_rationale`。`mode` 也可 `max`。每份源写 `source_review`，必用材料一定挂到页；非必用才可 `reviewed_no_use` 并说明。`requirements` 列特殊验收项（格式见手册），不确定项写 `uncertainties`，修改写 `changes`，均为数组。
- 证据按 **相对文件、物理页（非 PDF 用 null）、定位、原文短引、种类、归属、状态、实核所见** 排列。种类 `metadata/background/method/data/simulation/theory/schematic/limitation/other`；归属 `this_work/other/unclear/not_applicable`；仅实际核过填 `verified`，否则 `unresolved/missing/not_checked`。每条主张限用真正支持它的 ID，多个用空格分隔。原稿与论文冲突要据原文纠正；材料互相矛盾无权裁决时并列，不取方便者。分清本文、他人、仿真、示意，**屏上**限定；结果/结论引用示意、外部或不明归属另给 `caveat`。
- `visuals` 示例对象：`{"kind":"image","asset":"panel.json","caption":"原编号、条件及读法","e":"F","crop_text":"(b)"}`；`crop_text` 可选，只写裁区内确有的标签。原生表 `{"kind":"table","caption":"表号与单位","e":"T","from_rows":"|","row_e":["H","A","B"]}`，标题行和每行各给一条原始分隔引文；否则用二维字符串 `cells` 代替 `from_rows`。数值可比才改 `kind:"chart"` 并加 `chart:"column"`、`unit`。检查列序、样本量、区间、方向、符号、单位和精度；不要为了过检改引文。
- `layout` 取实际库存 ID；`slots` 用占位符 idx 或 `[x,y,w,h]`，与裁图不同。不要遮住标识或加假页脚。多正文占位、原生页脚/页码、字体、主题色及槽位规则见手册。
- 起始稿要真的在上面改。逐页用 `reuse`（1 起）：整页含备注不改用 `preserve:true`，原文逐字登记；只准改备注用 `notes_only:true` 和 `edit_reason`，不填 preserve。授权替换用 `preserve:false`，仅 `keep` 内的原对象保留，未采用的原页会删除。**目标与起始稿不同且明确要求全稿换版**，先读手册“换版”，根 `remount` 写授权依据，复用页指定目标 `layout`、`preserve:false`、`edit_reason`；不兼容冻结。无权替换不强行换版。

## 3　先出件，再修正

```bash
python3 -B "$D" run
# 仅在确已审阅/有额外合同字段时传相应参数；都没有也执行 finish
python3 -B "$D" finish --fields /app/work/fields.json --review /app/work/review.json
```

`run` 先写可编辑件和映射，再用真实转换器导出。重试先在工作区试版，失败看打印路径；上轮可能仍在输出目录，必须辨清轮次。看 `check.md`、输出区 `delivery.json` 和实际 `talk.pptx`、`speaker.md`、`evidence_map.json`、`talk.pdf`、`previews/`。逐页从标题、可见字、表行、图注、备注反查原文；再从所有必用来源反查使用页。重点复查**同一行中数字互换、方向或否定、图号对但裁错分面、模拟冒充实测**。看真实导出中的字形、裁切、表注、色键、标识、页脚、版式与可编辑性。优先改计划减密度、重排或重裁后 `run`；不擅自缩字、改锁定槽或删数据。

`review_draft.json` 复制后按实见填写。只有实际排除误报才给 `resolutions`，不许批量签字。没有看图能力就做字体、几何与数值核验并保留 `partial`，不称目检或播放成功。软件或文件缺失、无法判断、执行失败分开写。无可用渲染器也保留已生成件，不自绘预览。

**收尾重读原合同和实际 `/app/output/result.json`**。`fields.json` 是按原类型补充或映射的顶层对象，嵌套给全；要内联就不能只填路径。封闭 Schema 的诊断另见 `delivery.json`。逐项核 `case_id`、字段、状态、证据、声明与文件一致。不得改哈希或虚报验收。预算 900 秒、64 次请求、每答含推理 16384 tokens：前半尽快留可编辑件，至少留 4 分钟导出复核和 1 分钟收尾。正式运行不跑测试或配对。
