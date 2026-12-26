# 学术 PPT 模板与格式适配 Skill

## 好任务

科研人员需要把论文和补充材料变成可编辑的学术汇报，常见失败是做出“像 PPT 的图片册”：内容整段粘贴，母版和版式没有真实继承，文本框溢出后缩小字号硬塞，图表被拉伸，图号与正文引用错位，修改和导出过程无法复核；组合形状中的科研图还可能绕过比例、有效 DPI 和来源清单检查。本题要求 Skill 面对真实模板、真实论文和真实页数/时长约束，留下逐页证据和导出记录。

本作品处理这条交付链：在固定模板或真实起始演示稿上组织论文主线，保留母版、版式、主题和占位符关系，逐页建立证据映射，按等比和可读性规则适配图表，递归检查组合内对象，逐页查看导出 PNG 并复核科学语义，再把 PPTX、PDF、逐页 PNG、复核记录、证据映射及审计记录绑定到同一终稿哈希。

## 好作品

作品由 `SKILL.md`、`scripts/audit_deck.py`、`scripts/verified_audit.py`、`scripts/group_guard.py`、`scripts/final_guard.py`、`scripts/delivery_guard.py` 和 `requirements.txt` 组成，不依赖网络、预置案例答案或作者个人文件。`group_guard.py` 是本次新增的递归守卫，在不改动既有审计脚本的前提下补齐组合形状和来源交叉检查，并把结果追加到同一份 `validation.json`，使后续完成守卫与交付守卫能够阻断不完整结果。

调用时先读取实际 `case.json`、`task.md`、论文、模板或起始 deck，以及环境资源说明，然后：

1. 用 `audit_deck.py inventory` 清点幻灯片尺寸、全部母版、版式、主题字体/颜色、占位符几何，以及起始 deck 的页 ID、对象 ID 和备注关系。
2. 从论文、图表和补充材料建立证据账本，保存原始数值、单位、页码、章节、图号和核实状态，并在 `figure_refs` 中记录 `figure_id`、`source_file`、`source_locator`、`display`。
3. 从 `case.json` 读取冻结页数和分钟数；没有精确字段时不得推测。确需补充 `--target-slides`、`--duration-min` 时，必须经 `verified_audit.py` 核验 `task.md` 逐字引用，并拒绝“约”“左右”“不超过”“8-10页”“3至5分钟”等近似、上界或范围措辞。
4. 在模板真实存在的版式上生成或改编 PPTX；逐页解析成品自身的 `slide → slideLayout → slideMaster → theme` 链，并从版式正向解析 `/slideMaster`，与模板或起始 deck 的版式、母版、主题哈希三元组核验。
5. 起始 deck 改编时，在 `run-record.json` 写 `starting_deck.sha256` 和逐页 `retained/edited/added` 清单。至少保留一个原页；`retained` 页须保持原 `slide_id`、对象 ID 集合、备注正文、规范化页面 XML、关系和图片内容，并写 `content_sha256`；新增页不得复用原 `slide_id`。模板有可用占位符但整册零继承时，逐页写 `placeholder_fallbacks`。
6. 使用实际本地 Office 渲染路径导出 PDF 和逐页 PNG，把终稿 PPTX、PDF、逐页 PNG 的哈希写入 `run-record.json`，把终稿哈希写入 `evidence-map.json`。
7. 逐页打开真实 PNG，记录溢出裁切、缺字/字体替换、图片可读性、图例与坐标轴四类复核，写入 `render-review.json`，绑定终稿哈希和每页 PNG 哈希。
8. 逐页对源文写 `semantic-review.json`（v2）：页面结论、数字和图号各有源文引文与 `verdict`；数字按完整数值 token、正负号、百分号、紧邻单位核验；图号核对 display、source 与源引文中同类型图号；每张嵌入图片以 `figure_assets` 记录 `media_sha256`、`figure_id`、`source_file`、`source_locator`、`inventory_complete` 和图片内数字清单，并与 `evidence-map.json` 同页 `figure_refs` 的三元组交叉核验。
9. 运行 `verified_audit.py` 检查冻结约束、页数、页面尺寸、真实继承链、占位符几何、对象越界、自动缩字、显式及继承字号下限、图片比例与有效 DPI、备注、证据字段、终稿哈希绑定，并核对 `result.json` 的 `case_id` 与 `output_contract` 字段。
10. 运行 `group_guard.py`。它递归展开全部 `p:grpSp` 并应用组变换解析子对象有效几何，把组内图片纳入媒体关系、等比、有效 DPI 和 `figure_assets` 核验；同时核对嵌入图来源三元组与证据映射、组内文本字号解析、主题字体到实际页面字体集合、回退字体是否确实出现在 PDF。组合变换无法解析、图片来源三元组缺失、主题字体无 resolved、回退字体不在 PDF、启用字号下限时存在未解析字号，均写成失败并阻断 `complete`。
11. 运行 `final_guard.py` 与 `delivery_guard.py`。后者追加语义覆盖、保留页内容哈希、零继承 fallback、整册一致性、字体解析/PDF 字体一致性和渲染差异终态检查；若 `result.json` 的 `complete` 与必需检查不一致，缺 PDF/PNG、缺逐页或语义复核、引文无法定位、数字/图号未映射、嵌入图片无图表数字清单、整册一致性或字体/渲染终态未闭环，则不得 `complete`，只能 `partial`。脚本只读离线，更新 `validation.json`。

占位符匹配采用严格规则：页面占位符带 `idx` 时只匹配同 `idx`；同类型异 `idx` 的副本不构成继承。字号沿段落、形状列表样式、版式占位符、母版占位符、母版文本样式和演示默认文本样式解析；备注只认正文占位符。字体从文本运行逐级解析，未指定时按标题/正文角色回落到主题 `majorFont/minorFont` 的相应 `latin` 或 `ea`。`evidence-map.json` 的 `figure_refs` 应与语义复核中的 display/source 图号及图片来源三元组一致。`verified_audit.py` 使用 JSON Schema 感知的契约字段识别。`final_guard.py --selftest` 只验证守卫纯函数，不代表案例运行。

脚本不判断科学正确性或视觉美感；无法检查的项目明确写为 `not_run` 或失败。论文或图表不可定位时记录 `missing_material`；脚本无法判断时记录 `cannot_determine`；渲染器不可用时保留已有 PPTX 与证据映射，并把 PDF/PNG 标为缺失或 `not_run`，整体只能 `partial`。PDF 解析依赖为可选安装；扫描 PDF 无语义文本层时须先提供 OCR 文本，否则语义检查不能通过。图片内数字清单的完整性仍由复核者逐张确认，脚本只验证哈希绑定、来源三元组、`inventory_complete` 和已列数字的引文 token，不能自动证明图片中不存在未列数字。组合旋转、翻转或变换缺失时脚本拒绝自动判定几何；无法取得可测自然尺寸的矢量图也不得自动通过比例检查。

## 好效果

本作品不报告平台实测分数、对照提升或正式案例结果。当前交付仅含静态文本，未运行脚本、未读取网络或凭据、未构造固定案例答案；它说明可执行方法、可机械复核的检查项和失败边界。

平台按相同案例、相同模板和相同导出环境运行后，可复核的指标应来自实际产物和记录，包括：版式与占位符继承是否可查、版式是否正向回到正确母版、起始 deck 原页是否真实保留且内容哈希未变、新增页是否使用新页 ID、页内数字和图号是否与源材料一致、语义复核引文是否真实存在于源文、数字是否按完整 token/单位匹配而非子串命中、图号 display/source/引文是否同类型一致、每张顶层及组内嵌入图片是否有图表数字覆盖清单和来源三元组、图片来源是否与证据映射一致、图片是否等比且有效 DPI 足够、组合变换是否可解析、组内文本字号是否可解析、主题字体是否落到实际页面并被记录、PDF 是否确实包含回退字体、冻结页数与时长是否执行、导出件页数与尺寸是否一致、每页证据与备注是否完整、整册一致性记录是否通过、渲染差异是否有明确终态，以及单册返工和人工核对工作量是否下降。评价这些效果需要对照运行日志、产物和逐页检查记录；本说明不能替代实测。

本次未附 GitHub 链接：当前只进行了静态设计与检查，未获授权公开发布，因此不填写无效链接。


发布附记（12 月 26 日）：研发阶段的公开情况以上线时为准，现已授权发布，链接见投稿包 GITHUB_URL.txt。随包创作轨迹为该项目一次独立 DeepSeek 作者修订会话，包含自有父稿或相关模块，并非全部研发会话。之后本地复核：复核表格单元格、图表缓存与备注的语义；关联部件纳入哈希。仅为本地检查，不代表官方评测。
