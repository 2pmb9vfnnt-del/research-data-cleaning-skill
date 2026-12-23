---
name: evidence-bound-academic-slides
description: "依据实际论文、模板和可选原稿，按生成、适配或局部编辑三种互斥模式制作可编辑学术演示稿，并交付页级证据映射、页级去向、最终过渡、逐页渲染、版本链、运行和效率日志；任务页数约束、来源定位、逐页字段齐备性与 case_id 纳入统一校验。无演示稿可交付时走零产物失败路径。适用于事实可追溯、模板受控和修改范围受限的科研汇报；不用于文献综述、独立润色、新可视化算法或演示软件开发。"
---

# 证据绑定的学术演示生成与局部编辑

## 1. 模式、授权与边界

读取实际输入后按顺序只判定一个模式，记录依据与授权原文：

1. 无原稿：`generation`。
2. 有原稿且任务明确放弃原结构另起新稿：`generation`；未明确授权不得采用。
3. 有原稿且改变受众、页数、模板、语言或页序：`adaptation`；删页属于页数变化，换模板仍须逐页登记内容来源。
4. 有原稿且只改指定页面或对象，页数、页序、模板、语言不变：`local_edit`。
5. 局部修改与全局需求同时存在时进入 `adaptation`；仍不明确时保留原稿，按 `local_edit` 处理，登记待确认项，不整稿替换。

原始演示稿只读。任何模式都登记原页数和逐页去向。无原稿时 `original_version` 为 `null`、原稿页数为 `0`，最终页全部登记为新增。不按文件名、领域标签或模型记忆补造内容，也不按综述、实验、理论标签预设页序。本 Skill 不负责文献综述、文字润色、科学绘图算法或演示软件开发。

## 2. 输入输出、检查点与失败路径

实际输入包括 `/input/case.json`、`/input/task.md`、论文、补充材料、数据表、模板、原稿、受众、语言、时长、页数、引用格式、修改范围，以及 `environment/resources.yaml` 中的实际工具和版本。运行时读取实际文件，不假定版式名、页码、槽位或内容。

结果写入 `/app/output`，中间版本写入 `/app/work`。至少形成可编辑演示稿、实际导出的 PDF 与逐页 PNG，以及 `evidence_map.json`、`page_lineage.json`、`page_diff.json`、`render_manifest.json`、`versions.json`、`efficiency_log.json`、`run_log.json`、输入与工具版本记录和未解决问题记录。`result.json` 必须保留 `case_id` 与 `output_contract` 的全部原始字段，记录模式、状态、路径、证据定位、不确定性和变更记录；不得用自定义结构替代原合同字段。

读取合同后立即写入首个 `result.json` 检查点：保留合同声明的全部顶层字段并暂置 `null`，`case_id` 写实际值，`status` 写 `partial`；在 `run_log.json` 登记未产出项和待执行步骤。随后在证据登记、可编辑初稿、首次完整导出、修复完成四个节点更新。检查点中的 `null`、空数组和待办路径不得当作结果，实际文件存在前不得写入成功路径。预算可能中断时，先保存当前可编辑文件和已完成记录。

状态只取 `complete`、`partial`、`failed`。`failed` 只用于没有任何可编辑演示稿可交付的零产物路径；已有演示稿但导出或检查未完成时用 `partial`。存在 `failure_record.json` 时，`result.status` 必须为 `failed`，反之亦然。异常类别另记 `missing_material`、`undetermined`、`execution_failure`。所有状态都保留全部合同字段：未取得的值写 `null` 并说明原因，不删除字段。

### 2.1 零产物失败路径

没有任何实际存在的可编辑演示稿文件时，不创建空壳 `evidence_map.json`、`page_lineage.json`、`page_diff.json` 或版本链，不伪造页数、deck 路径或链接；改为在 `/app/output/failure_record.json` 写记录，至少含 `case_id`、`status: "failed"`、`artifact_level: "none"`、`stage`、`category`、`reason`、`blockers`、`missing_items`、`blocked_fields`、`existing_artifacts`、`limits`。`blocked_fields` 的键必须是 `output_contract` 声明的顶层字段，值为非空原因；对应 `result.json` 字段必须为 `null`，不得写 `[]`、`{}` 或空字符串。`blockers` 为非空数组；`missing_material` 时 `missing_items` 为非空数组；`existing_artifacts` 只列实际存在的日志或其他产物。已有检查点时，改写同一个 `result.json` 为 `failed` 并清空被阻断字段。`run_log.json` 和 `efficiency_log.json` 仍须保留：前者记录失败阶段，后者 `pages_total` 与 `rework_pages` 为 `null`，未执行次数记 `0`。

统一入口在 `failed` 状态下若发现 `evidence_map.json`、`page_lineage.json`、`page_diff.json` 或 `versions.json` 任一文件，即判不通过；合规失败包只保留失败记录、日志和实际存在的其他产物。

### 2.2 运行与效率日志

`run_log.json` 结构固定为 `{"case_id","mode","status","events":[{"stage","status","detail"}]}`。`mode` 取 `generation`、`adaptation` 或 `local_edit`；顶层 `status` 必须等于 `result.status`；`events` 非空，事件 `status` 取 `done`、`partial`、`skipped` 或 `failed`，`stage` 与 `detail` 非空。完成状态至少有一条 `done` 事件。

`efficiency_log.json` 结构固定为 `{"case_id","pages_total","rework_pages","reorder_moves","export_rounds","render_check_rounds","rollbacks","manual_interventions","notes"}`。字段口径：`pages_total` 为最终页数，未形成演示文件时为 `null`；`rework_pages` 为首次完整导出后修改过的不同页面数，不按轮次累计，从未完整导出时为 `null`；`reorder_moves` 为页序形成后接受的移动次数，局部编辑不重排时为 `0`，未形成页序时为 `null`；`export_rounds` 含失败尝试，未尝试时为 `0`；`render_check_rounds` 为实际逐页核查轮次，未核查时为 `0`；`rollbacks` 为实际回退次数；`manual_interventions` 无法观测时为 `null`。未测量不得写 `0`，`0` 仅用于确认次数为零；`notes` 非空，对每个 `null` 字段写 `字段=null：原因`。完成态要求 `pages_total` 等于最终页数，`rework_pages` 与 `reorder_moves` 为整数，`export_rounds` 和 `render_check_rounds` 至少为 `1`。

## 3. 证据与资产

先登记将进入页面的数字、事实、图注、限制和比较条件，再写页面。每条来源记录 `id`、`file`、`locator`、`supports`、`extraction`、`uncertainty`；`locator` 保留 PDF 物理页码与印刷页码（不同时分别记录）、章节、图号、表号或数据区域。数字保留原始符号、有效数字、单位、实验条件和比较基准，不得按印象取整；派生值记录公式、输入证据和计算过程，并标为派生。OCR 或版面解析结果须标记提取方式；关键数字、上下标、单位、图例和显著性标记须对照页面图像确认，无法确认时写 `undetermined`。

`evidence_map.json` 含 `case_id`、`sources`、`slides`、`task_constraints`。`task_constraints` 至少含 `slide_count`、`min_slides`、`max_slides` 和 `source`：任务规定精确页数时写整数，仅限制上限或下限时对应写整数、其余写 `null`，未规定页数时三项均写 `null`；`source` 记录 `task.md` 或实际任务说明中的出处，不得凭模板页数或常识填写。统一校验会核对任务页数约束、映射页数和最终页数是否一致。

每页记录 `slide`、`kind`、`role`、`claim`、`evidence`、`assets`、`layout`、`notes`。`kind` 取 `navigation` 或 `content`；内容页 `evidence` 非空；导航页仅限封面、目录、章节分隔和致谢，不写无来源结论。`assets` 为数组，无图表写 `[]`；资产记录全稿唯一 `id`、`mode`、`evidence` 和 `locator`。`mode` 取 `original`、`redraw` 或 `schematic`。

原图引用保留原图号、图注、单位、误差线、显著性标记和比较条件，只裁无关空白。数据驱动重绘必须有实际数据表或可核验数值，记录数据文件、列映射、坐标、单位、误差含义和原图出处。位图无法取数时，不得从曲线外观反推数据，引用原图或声明不能重绘。概念示意须有来源支持并标为示意。禁止占位图、无来源曲线，以及与原文或原图注不一致的编号、单位、图例和标注。

## 4. 执行流程

### 4.1 `generation`

围绕“研究问题—方法—结果—限制”形成主线，再按受众、时长和模板容量安排页序；论文的原始章节顺序不自动等于讲解顺序。每页登记叙事角色、唯一主主张、支撑证据、资产、模板布局或占位符、讲解要点与前后关系。结果页可按论证重排，但不得改换原图号、表号，不得把不同条件下的结果拼成一个结论。

使用实际母版、版式、主题、字号层级、配色和页脚，优先填充既有占位符并保留继承样式；正文保持可编辑文本，图表尽量使用可编辑对象，不用整页截图替代页面。槽位不足时，选用最接近的现有布局或做最小范围的本地补充并记录偏差，不因单页改写母版。每页写入演讲备注，说明讲解顺序、证据定位和过渡。页数不足时，先合并支撑性内容，保留关键结果与限制，不用不可读缩排或删除限制来掩盖冲突。

### 4.2 `adaptation`

观察基线全部页面，为每页建立运行期稳定标识，用于跟踪移动、合并和拆分。`page_lineage.json` 记录原稿到最终稿的全程去向，字段为 `case_id`、`original_version`、`final_version`、`original_slide_count`、`final_slide_count`、`links`；每条 link 含 `from`、`to`、`change`、`reason`、`evidence`。`change` 取 `keep`、`rewrite`、`move`、`merge`、`split`、`delete`、`add`。原稿每页及新增页都须有记录，删除页保留原页与原因。修改在版本副本中执行；工具若要求从目标模板新建，也须逐页登记全部原页与最终页的对应关系。

`page_diff.json` 只记录最终版本从其直接 `base` 到最终版本的一步页级过渡，字段为 `from_version`、`to_version`、`base_slide_count`、`target_slide_count`、`links`；每条 link 含 `before`、`after`、`change`、`objects`、`reason`、`evidence`、`render_checked`。`objects` 为字符串数组。`from_version` 等于最终版本的 `base`，无 `base` 时写 `"none"`，此时 `base_slide_count` 为 `0`，全部目标页为 `add`。

两者使用同一套链接规则：基准页指向多个目标页时用 `split`；目标页汇入多个基准页时用 `merge`；两端同时成立时两种均可；单页到单页只用 `keep`、`rewrite`、`move`，`keep` 必须同号，`move` 必须异号。`delete` 的目标或后页为 `null` 且不得再映射其他页；`add` 的来源或前页为 `null`，每个目标页至多新增一次，且不得与派生链接混用；每个基准页和目标页至少被一条链接覆盖，同一组合不得重复。`page_lineage` 有原稿时，`original_slide_count` 等于原稿基线版本页数；无原稿时为 `0`，且链接全为 `add`。最终包要求 `page_diff` 每项 `render_checked` 为 `true`，部分包可写 `false`。

完成后核对原页去向是否全部登记、保留页的内容与备注是否不变、改写页证据是否闭合、删除是否在授权范围、新增页是否有来源；未授权变化回退到更局部处理，并保留失败版本。最后一次版本过渡发生拆分或合并时，同样按上述规则记录，不要强行写成一対一。

### 4.3 `local_edit`

从最近已接受的版本复制新版本，只修改白名单内的页面和对象。优先对象级操作：替换指定段落或文字、调整局部文本框、替换指定图片，保留未要求改动对象的样式、位置、尺寸、替代文本和备注。不以“统一格式”为由重排或重设未授权页面；替换文字后溢出时，只调整目标对象的局部排版或压缩该页内容。

保存后做语义比较，而非只看 ZIP 字节差异：比较页序、页数、文本、形状类型与几何位置、图片引用与内容哈希、备注、布局和母版引用。普通库保存可能重写整包，字节变化不能单独证明内容被改。对照修改前的渲染，检查未授权页面；发现可见或语义变化即回退该页或对象，改用更局部的操作重试，并保留失败版本。像素差异可能来自抗锯齿或渲染器差异，不能只用统一阈值判定内容被改坏。

### 4.4 渲染、版本与交付

`versions.json` 含 `final` 和 `versions`；每项含 `id`、`base`、`deck`、`slide_count`、`page_diff`、`render`、`status`。版本号唯一，`base` 为 `null` 或指向更早版本；只允许一个 `status` 为 `final` 且等于 `final`。每版不可变，记录修改页面与对象、原因、证据变化、未解决问题及可交付性；回退时复制旧版本并新增记录，不在交付版上覆盖。

`render_manifest.json` 记录一次真实导出与逐页检查：`version`、`renderer`、`pdf`、`page_count`、`pages`、`pdf_exported`、`page_check_done`、`notes_checked`。`pages` 按 1 到 N 排列，每项含 `slide`、`png`、`overflow`、`clipping`、`font_substitution`、`template_deviation`。`overflow`、`clipping` 为布尔值，`true` 表示检出、`false` 表示未检出，不得用字符串、数字或 `null` 代替；`font_substitution`、`template_deviation` 非空，无偏差写“无”，有偏差写明现象与影响。已核查页面的四项字段必须同时齐备；不得对已核查页面填 `null`、只填部分键或省略其中一项。部分包中尚未核查的页面可省略全部四项，此时 `page_check_done` 必须为 `false`；`page_check_done` 为 `true` 或最终包时，每一页都必须具备上述四项。最终包要求 `overflow` 与 `clipping` 均为 `false`、`page_count` 等于证据映射页数、PDF 与全部 PNG 实际存在。部分记录 `pages` 列出已生成的前缀，`page_count` 等于所列页数且不超过总页数，未生成 PDF 时 `pdf` 写 `null`。

实际逐页检查页数、页面尺寸、页序、文本溢出与重叠、裁切、空占位符、图片变形与非预期裁切、字体替换及其版面影响、图注与证据一致性、局部编辑前后未授权页面是否变化。自动检测只用于定位，结论须结合渲染图。修复只触及失败页面或对象，随后重新导出并保存记录；渲染器不可用或导出失败时不得声明渲染通过。

## 5. 异常处置

| 情况 | 处置 |
|---|---|
| 必需材料缺失 | 标 `missing_material`，列出缺失项及影响；不按领域常识补齐 |
| 材料存在但事实无法确认 | 标 `undetermined`，保留定位、不确定性与待确认项 |
| 工具、解析或导出失败 | 标 `execution_failure`，保存日志及已有可编辑产物 |
| 模板槽位不足 | 用最接近的现有布局或最小本地补充并记录偏差；不全局改写母版 |
| 字体缺失或替换 | 检查实际导出影响并逐页记录；不虚称字体一致或已嵌入 |
| 页数无法容纳必要证据 | 保留主线、关键结果和限制，记录取舍；不牺牲可读性 |
| 适配或局部编辑影响未授权页面 | 回退该变更，缩小范围重试，保留失败版本 |
| 位图图表无法取数 | 引用原图或标不能重绘；不从外观反推数据 |
| 无可编辑演示稿可交付 | 走第 2.1 节零产物失败路径，不创建空壳页数、映射或版本链 |

材料缺失、事实无法判断与运行失败分别报告，不合并为笼统的“无法完成”；三者都保留全部合同字段、限制说明和已完成产物。

## 6. 完成判据与校验

只有实际产物支持时，才声明对应项完成：演示稿可打开、可编辑，页数、页序、叙事角色和备注符合任务；主线覆盖研究问题、方法、主要结果和限制；关键数字、图表、图注与引用可追溯且未改写事实；模板约束保留，局部编辑无未授权连带变化，适配时每页去向可核对；最终版本已实际导出，并逐页记录溢出、裁切、字体替换与模板偏差；来源、版本、修改、渲染与不确定性记录足以支持独立复核。技术文件检查只说明结构与文件状态，不单独证明科学内容或演示质量。

`result.status` 为 `complete` 时，必须同时满足：最终版本存在且 deck 可定位；最终版本指向实际 PDF 与最终渲染记录；`pdf_exported`、`page_check_done`、`notes_checked` 均为 `true`；逐页检查覆盖全部页面且 `overflow`、`clipping` 均为 `false`；效率日志满足完成态要求。缺少 PDF、逐页检查未完成或最终页仍声明溢出时，只能为 `partial`，或按失败路径报告。

本 Skill 及校验器按版本 `1.10.0` 交付，仅依赖 Python 3.8 及以上标准库。论文解析、演示生成、导出和渲染工具不锁定版本；运行时从 `environment/resources.yaml` 和实际命令版本输出登记。统一入口 `scripts/check_package.py` 读取 `result.status`，自动为部分包启用 `--allow-partial`，自动纳入实际存在的 `failure_record.json`，校验运行与效率日志、任务页数约束、`case_id` 一致性、逐页渲染字段和失败包空壳文件，再调用三个现有校验器。它先把 `--output` 解析为绝对路径，并让子校验器在输出目录执行，因此记录中的相对路径无论从 `/app/work` 还是其他目录调用，都按输出目录解释。统一入口对部分包中的未核查页面只允许四项全部省略，禁止 `null`、缺失键或只填部分键；`page_check_done` 为 `true` 时按完整逐页记录检查。

```bash
python3 /skills/weekly-skill/scripts/check_package.py \
  --case /input/case.json --output /app/output \
  --expected-slides 8
```

`--expected-slides` 仅在任务规定精确页数时使用；省略时以 `evidence_map.task_constraints` 为页数约束来源。`task_constraints` 缺失、`case_id` 与输入不一致、页数约束与映射或最终页不一致，均返回非零。退出码 `0` 表示通过；`1` 表示字段、引用、枚举、合同字段、失败记录、状态一致性、页级去向与过渡、最终交付、逐页渲染记录、日志、任务页数、失败包空壳或标识存在错误；`2` 表示文件不可读、JSON 无效或合同形状无法解析。`check_result_contract.py` 检查合同字段和零产物失败包；`check_evidence_map.py` 检查证据映射，并交叉核对页级去向、最终过渡、渲染和版本链；`check_delivery_rules.py` 检查状态、失败记录与最终版本、PDF、逐页检查的联动。三者均不核验科学事实、证据准确性、模板符合度或图像内容，通过后仍须人工核对。随附 `tests/` 为静态回归用例；交付前应在目标环境运行，但不得把未运行或失败说成通过。

### 调用示例（接口示意，不是正式案例结果）

- **生成**：“使用 evidence-bound-academic-slides，依据给定论文和模板生成 8 页组会汇报，并给出证据映射与导出件。”在 `task_constraints.slide_count` 写 `8`，在 `source` 记录任务出处。
- **适配**：“基于现有演示稿更换评审受众并压缩到 6 页；允许原第 3、4 页内容重组为最终第 3、4 页，并逐条登记。”原稿页去向与最终版本过渡均按多对多链接记录，页数约束写 `6`。
- **局部编辑**：“仅修改第 4 页结果图和第 5 页一条结论，其他页面保持不变。”
- **零产物失败**：“使用 evidence-bound-academic-slides；若指定论文缺失，不创建假页数或空壳演示稿，按失败记录报告。”
- **示意输出**：先有保留合同字段的 `result.json` 检查点；完成后指向实际可编辑演示稿、PDF、逐页 PNG、证据映射、原稿页去向、最终页级 diff、逐页渲染声明、版本链，以及运行和效率日志；无演示稿时指向 `failure_record.json`，被阻断字段为 `null`，并写明原因与限制。
