# 好任务

学术汇报的难点在于内容取舍、页序组织和修改边界：哪些结果独立成页、方法压到几条、图 3 和图 4 谁先出现，以及修改一页时不破坏模板、母版和其他页。常见失败包括整稿重建时改写全部页面、局部修改连带改变版式或图表关系、缺图时补造曲线、只确认 PPTX 能保存而不检查导出结果、数值从正文抄错或丢失单位，以及只到最后才写结果文件，导致中途失败后无法判断已交付部分。本作品把任务约束提取、主线页序门禁、页级证据映射、完整印刷数值校验、模板槽位约束、整稿逐轮历史与页级渲染定位、受控局部编辑、回退副本校验、编辑计划归档、非空运行日志核验和结果原子更新放进同一条交付链。

# 好作品

本 Skill 有两类操作路径，并共用一条可审计交付链。

整稿生成：`layoutscan.py` 扫描真实模板的可用版式、占位符编号与备注母版状态；`deckguard.py build` 只按实际版式和占位符填充文字、图片与备注，不覆盖版式、母版和主题；`--clear` 仅在任务允许丢弃模板示例页时使用。`build` 在模板已有幻灯片且未给 `--clear` 时前置拒绝。每页在 `deck_spec.json` 中必须带唯一 `page_key`，因为 PPTX 每轮重建会按页序重新分配 `slide_id`。`--history-dir` 与递增 `--round` 在覆写前归档旧稿和旧报告，并保存本轮 deck、spec 与 `build_report.json`，同一轮目录拒绝覆盖。每轮必须用该轮归档 spec 的 `--keys-from` 渲染到 `history/render_rN`；第 2 轮起加 `--baseline-dir`，`render.py` 按 `page_key` 对齐页面，显式记录 `added`、`removed`、`reordered` 与共有页 `changed_pixels`。`delivery.py verify` 进一步核对每轮 `previous_deck.pptx` 的哈希等于上一轮演示稿。

局部编辑：`snapshot` 建立不可变基线；编辑计划以“页—形状”或“页—备注”声明授权范围；`apply` 只改写授权对象，并在提交前比较编辑前后的规范化结构、受保护部件、清空文字后的整页结构摘要和非授权内容。受保护部件包括版式、背景、母版、主题、媒体、`presentation` 部件、非授权页/形状/备注，以及图表、嵌入对象、图示、墨迹、批注、标签和幻灯片/备注页关系部件。`set_text` 与 `set_notes` 保留原有段落/run 结构，要求段落数一致，不能借此增删段落；`set_notes` 只处理已有备注页。回退副本路径不得等于演示稿；越界时不提交并保留回退副本。局部编辑不改变页集合，渲染使用稳定的 `slide_id` 作为页键，并形成 `baseline_r0.json`、`render_r0`、`edit_report_rN.json` 与 `render_rN` 的哈希链；`delivery.py verify` 核对各轮回退副本哈希等于 `before_sha256`。每轮计划必须归档为 `history/edit_plan_rN.json`，`checkmap.py` 核对归档位于输出目录，并把计划的 `mode`、`scope`、`edits` 与编辑报告的操作、对象、理由、来源和结果逐条对账；缺计划、计划在输出目录外或内容不对账会阻断 `complete`。

主线页序门禁：`pagegate.py` 要求 `page_map.json` 顶层有 `storyline`（`mainline`、`audience_fit`、`duration_fit`、`arc`），`arc` 按页序覆盖全部页面且每页有 `function`；每页有 `role`、`claim`、`order_rationale`，非 `organization` 页必须有 `text`/`number`/`table`/`figure` 来源证据。缺页、缺排序理由、非组织页无证据或页数不符均失败；该门禁只检查结构和覆盖关系，不替代对主线取舍和讲解质量的人工判断。

数值与标签：`number` 与 `table` 证据统一要求 `value`、`as_printed` 与 `unit_status`，`table` 另有 `quote` 或 `cells`。`as_printed` 只承载一个数值 token 及其紧邻后缀，合法后缀为百分号、千分号、度数或与 `unit` 相同的单位写法；`unit_status=unit` 时 `unit` 必须非空，无量纲数、计数和 p 值等用 `dimensionless`、`count` 或 `probability`，`unit` 为空字符串并给出印刷标签 `quantity`。独立 `numericgate.py` 对 `page_map` 做硬门禁：完整印刷 token 必须与标签同块出现，`81.2%` 写成 `81.2` 或 `81.2‰` 均失败；`F1=0.921` 应以 `as_printed: "0.921"`、`quantity: "F1"` 表示，页面同时出现 `0.921` 与 `F1`；`128 ms` 若 `as_printed` 为 `128`，页面须紧邻写出单位，不能只在别处出现 `ms`。标签和单位按字母数字边界匹配，`F10` 不匹配 `F1`，`Top-10` 不匹配 `Top-1`，`Top-1.5` 也不匹配 `Top-1`；单位紧邻数字时仍允许无空格写法。`numericgate.validate_numeric` 同时供 `checkmap.py` 复用，避免两处边界不一致；反例见 `tests/test_label_boundaries.py`。`numericgate` 报告为 `numeric` 检查，缺失时 `complete` 不通过。

结果与交付闭包：`delivery.py init` 在任何研究内容生成前读取 `output_contract`，写入契约字段齐全、`status=partial` 的可解析 `result.json`；阶段更新使用 `delivery.py update` 原子替换，中断时保留旧的有效版本。`page_map` 中所有图件资产须复制到 `/app/output/assets/` 并使用输出目录内路径，移走 `/app/work` 后仍可复核。`delivery.py env` 记录实际 Python、包版本、工具路径与版本，并在渲染后写入 `pdffonts` 结果；依赖在 `requirements.txt` 中按精确版本声明。`delivery.py verify` 汇总环境清单、图件资产闭包、整稿/局部编辑归档哈希与回退副本哈希；通过后才能把 `delivery` 作为 `passed` 检查写入结果。`checkmap.py` 还要求 `--run-log` 指向的日志非空、每行是含非空 `step` 的 JSON 对象；空日志或无效行使证据检查失败。`contractcheck.py` 将 `numeric` 和 `delivery` 纳入 `complete` 硬门禁，并核对最终渲染报告路径与哈希、`deck_sha256`、非空字体清单、工具记录与交付物；缺环境、缺字体清单或交付报告失败均不得 `complete`。`pagegate` 报告列入 `storyline` 检查，`checkmap` 报告列入 `evidence` 检查，`numericgate` 报告列入 `numeric` 检查；未执行时不得声称完整交付。

`render.py` 导出整稿 PDF 与逐页 PNG、记录演示稿哈希并要求 Agent 逐页目视写入 `visual_review.json`；`contractcheck.py` 校验 `result.json` 镜像 `output_contract`、`deliverables` 指向真实文件，并核对结构、证据、数值、渲染报告、目视记录与交付演示稿的哈希一致。未渲染、缺页、目视未完成、数值门禁失败、运行日志为空或环境清单缺项时不得判 `complete`。

脚本以安装目录绝对路径调用（`SKILL_DIR` 默认 `/skills/weekly-skill`），依赖版本见 `requirements.txt`，可从任意目录执行。`smoke.py` 提供明确标注的合成冒烟入口，覆盖数值标签解析、模板填充、局部编辑、可选渲染和回退副本哈希；缺少 LibreOffice/Poppler 时渲染项记为 `not_run`。`SKILL.md` 给出结果初始化与原子更新、页面标识、`storyline` 与 `order_rationale`、证据字段、整稿与局部编辑命令、计划归档、页序与数值门禁、运行日志、诚实 `partial` 示例、失败处置与已知限制。适用条件是能读取实际任务、科研材料、模板和起始稿。它不负责论文精读、文献综述、科研绘图算法，不生成不存在的图表，不自动增删页、换版式或修改母版。

# 好效果

本轮仍只做设计与静态自检，未运行案例或脚本、未联网、未生成正式结果或对照数据，因此不声称质量增益、效率增益或已通过评测。实际价值需在相同案例、相同模型、相同预算和相同模板条件下，对比加载前后的页序正确性、主线覆盖、数字、单位与图表一致性、非目标页及图表关系保护、返工次数与渲染失败项来核验。

设计层面的可检验约束包括：整稿以稳定 `page_key` 追踪跨轮页面，增删页和重排有显式记录，基线哈希必须来自上一轮；非空模板未 `--clear` 时 `build` 前置拒绝；`storyline.arc` 必须覆盖全部页面，每页给出 `order_rationale`，非组织页必须有来源证据，页数须同时匹配演示稿与任务要求；局部编辑必须提供页—对象范围、理由与来源，未授权结构、图表、嵌入对象、关系或备注格式变化不提交且保留可校验的回退副本；每轮计划归档后与编辑报告逐条对账；每轮真实渲染并逐页比较；页级映射同时绑定 `slide_id`、实际页文字、备注和嵌入图哈希；数值门禁绑定完整 `as_printed`、合法后缀、字母数字标签边界及同一文字块内的单位或 `quantity` 标签；每个实质证据按唯一 `id` 逐项回查；运行日志必须非空且每行可解析；结构、证据、数值、渲染报告、目视记录、环境清单与交付演示稿的哈希必须一致；结果文件在开始时即具备契约字段，并通过原子更新避免中断留下截断 JSON；图件资产归档在输出目录内，移走工作目录后仍可核对。这些机制目前仍只是设计假设，尚无对照证据。GitHub 链接未获授权，未提交 `GITHUB_URL.txt`，也不虚构链接或评测记录。

`requirements.txt` 已按精确版本声明，`delivery.py env` 会记录运行时实际版本；二者是否能在清洁环境复装一致、渲染器与字体是否稳定，仍需实际执行核验，本稿未声称完成该验证。`smoke.py` 与新增反例文件本轮同样未执行，不能替代真实环境冒烟。实现为独立编写，未复制上游或公开选手稿的脚本、阈值与文案；接口约定（`/input`、`/app/work`、`/app/output`、`result.json` 与 `output_contract`）依据题面。


发布附记（12 月 26 日）：研发阶段的公开情况以上线时为准，现已授权发布，链接见投稿包 GITHUB_URL.txt。随包创作轨迹为该项目一次独立 DeepSeek 作者修订会话，包含自有父稿或相关模块，并非全部研发会话。之后本地复核：纠正反向断言，毫秒不能接受秒；另加带空格的正例。从 numericgate 导入数字工具。仅为本地检查，不代表官方评测。
