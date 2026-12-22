# 提交说明：scientific-figure-evidence

## 好任务

科研数据可视化的常见问题不在“能否出图”，而在图上的每个元素是否与源数据一一对应：清洗口径是否保留，统计量和样本量是否可复算，误差线是否说明含义，颜色编码是否按声明色标映射，缺失和越界单元是否被显式处理，导出尺寸与分辨率是否可用。任一环节出错，图仍可能看起来完整，但结论可能已经被改变。本题要求把原始表格或数据库查询结果推进到可投稿或可复核的图件，同时保留规则、代码、图注和质量检查；这适合做成可复用 Skill，并在固定案例上比较加载与不加载 Skill 的差异。

## 好作品

本作品是一套“源数据到图元”的证据链流程，入口为 `SKILL.md`，辅助资源为 `assets/figure_manifest.schema.json`、`assets/paired_metrics_template.csv`、`scripts/csv_io.py`（1.1）、`scripts/audit_plot.py`（1.5）、`scripts/audit_color.py`（1.3）、`scripts/audit_contract.py`（1.2）、`scripts/inspect_export.py`（1.3）、`scripts/merge_qc.py`（1.2）、`scripts/run_qc.py`（1.1）与 `scripts/self_test.py`（1.1）。

使用流程：读取 `case.json`、`task.md`、数据字典和 `environment/resources.yaml`；把输入字节复制到 `/app/work/raw_snapshot/` 并记录源路径、快照路径和 SHA-256；清洗并保留源行；按任务需要计算描述统计或推断统计；按数据结构选择图型；用同一份 `plot_data.csv` 绘图并生成 `plot_membership.csv`、`figure_manifest.json` 和 `captions.md`；运行 `run_qc.py` 按统一参数完成图元、颜色、契约、导出检查和失败封闭合并；把主结果、证据定位、状态、不确定性和变更记录写入 `result.json`。`/app/work` 仅放快照和中间件；最终分析代码、清洗/统计表、绘图数据、成员表、manifest、图注、图件及全部报告统一写入 `/app/output`，供独立接手和重跑。

输入为实际表格、SQLite 数据库或查询结果，以及任务说明、数据字典和输出合同。输出为符合当次合同的 `result.json`、可重跑的分析代码/SQL、清洗与统计中间表、图件、图注、质量检查、异常说明和变更记录。

关键契约：`mark_id` 在同一份 `plot_data.csv` 内全局唯一；`figure_manifest.json` 的 `files` 至少包含 `plot_data`、`membership`、`analysis_code`、`captions`、`figure_export` 五类证据角色，缺项失败；`plot_data` 与 `membership` 角色路径必须与 CLI 输入一致，错绑返回 2。热图面板须写 `mark=heatmap`，`color_scale` 显式声明 `vmin`、`vmax`、`scale`（仅 `sequential` 或 `diverging`），缺少 `scale` 或写作 `qualitative` 均失败；使用 `color_field, color_raw, color_norm`，并把同一统计值写入 `value_axis=y`（或 `x`）对应的 `value_field`、`y_raw`/`x_raw`。`audit_contract.py` 对非计数热图强制 `color_field` 非空且 `value_field=color_field`，并要求对应 raw 与 `color_raw` 相等；对 `statistic=count` 允许两字段同时为空，或二者非空且同源，`value_axis=color` 非法。未绘制的缺失色和越界单元以显式状态记录，不静默裁剪；无误差时误差界按原始文本留空，数据状态只允许 `included` 或 `plotted`。

脚本边界：`csv_io.py` 用引号状态机和逐行字段数核对实现严格 CSV 解析，拒绝非法 UTF-8、未闭合引号、游离引号、重复表头与错误字段数；默认每表 64 MiB/100000 行，超限使审计返回 2，只能由运行者用 `FIG_AUDIT_MAX_BYTES`、`FIG_AUDIT_MAX_ROWS` 显式提高并对整表审计，不允许抽样或分片后宣称全量通过。`audit_plot.py` 复算聚合量、分位数、须端点、连续轴变换、误差界、引用完整性、清单哈希、证据角色和角色路径绑定；分类轴、日期时间轴、非颜色标注图元和 `stats_refs` 输出不可检查项，不显示裸 `passed`。`audit_color.py` 复算颜色值与顺序/发散色标归一化，核验缺失色与越界占位状态。`audit_contract.py` 负责热图跨字段契约；`inspect_export.py` 检查页面或像素尺寸、有效 DPI、PDF 结构及 MediaBox 与字体元数据、SVG 结构与字体属性；PDF 结构非法和损坏交叉引用返回 2，字体与最小字号仍为不可检查。`merge_qc.py` 对四份报告实行失败封闭和新鲜度检查，除复核报告输入哈希，还读取报告所含 manifest 并复核其中全部证据文件哈希，同时检查 `run_qc.py` 传入的步骤退出码；任一缺失、损坏、无效、`failed`、`error`、证据变化、步骤非零或陈旧即合并失败。`run_qc.py` 启动时原子写入未完成标记并清除旧报告，在独立暂存目录运行各步，记录命令与退出码，合并后发布本次报告，避免启动失败或子进程异常时复用旧通过结论；它只编排，不替代各脚本判定。`self_test.py` 用临时合成小样覆盖契约正负例、数值聚合审计、manifest 证据单改、步骤非零退出、旧报告作废、损坏 CSV 与合并分支，不内置正式案例。

依赖与降级：运行前探测并记录 Python、绘图库、渲染器和字体版本到 `run_manifest.json`。仅当任务与环境允许时安装缺失依赖并记录命令；否则使用已允许的可用后端，仍无法渲染或缺 CJK 字形时保留清洗/统计证据并将结果标为 `partial`，不以乱码或伪造预览声称完成。所有命令使用 `SKILL_DIR` 和输入输出路径，不依赖个人目录。导出报告、命令日志与合并报告分别写 `/app/output/export_report.json`、`/app/output/qc_commands.json`、`/app/output/qc_report.json`，重跑单项审计、修改证据或 manifest 后必须重新运行合并。

适用边界：科研表格和数据库数据的描述统计、分组比较、分布、趋势、相关、构成、热图及发表级导出。不承担实验设计、统计方法创新、论文写作或图像后期美化；目标期刊未知时只制作通用设置，不声称特定期刊合规。

## 好效果

本版没有运行平台固定案例，没有实测分数、耗时或成功率，也不提供预制的三案例答案或白板。效果比较应由平台在相同案例、相同任务和可比条件下完成，比较加载与不加载 Skill 的 Agent 实际输出；`assets/paired_metrics_template.csv` 提供按 `case_id`、`repetition`、`metric_id` 联结 `baseline` 与 `skill` 记录的空表头，不预填成绩。

设计上的增益点集中在：输入快照与源行可追溯；聚合值可由成员表独立复算；误差线有明确单位和含义；热图颜色值与色标映射可复算，缺失和越界单元显式记录；非计数热图字段同源与计数热图空字段由独立契约审计交叉核验；三项数值审计共用严格读取器，并在超大输入上失败封闭；四份报告按路径、哈希、manifest 全部证据和步骤退出码合并，陈旧、损坏、缺失报告或证据单改不会被合并成通过；每次运行先作废旧报告再于独立目录生成新报告，启动或子进程失败不残留旧通过结论；一键运行入口减少逐条命令拼写和遗漏；合成自测脚本覆盖契约、数值审计、证据单改、步骤失败与合并状态分支。最终证据落在 `/app/output`，他方可从该目录重跑审计与合并，并按快照复核。其实际收益仍须通过合同漏项、图元数值不一致、统计标注缺项、导出失败、不可复跑步骤和人工修补次数等指标测量，当前设计稿不预写结论。

## 边界、验证状态与合规

本轮为设计与静态修订：未运行脚本，未执行正式案例，未联网，未读取凭据，未发布 GitHub 仓库，因此未附 `GITHUB_URL.txt`，也不伪造链接。未取得可解析的 `output-contract` 字段定义，故 Skill 要求现场读取并保留当次合同全部字段。新增的旧报告作废、manifest 证据哈希复核、步骤退出码封闭和 `self_test.py` 分支仍需目标环境首跑，测试覆盖声明以脚本实际分支为准；`run_qc.py` 的启动、路径和退出码同样需首跑确认。审计脚本正负例、PDF/PNG 损坏样例、环境上限超限分支、读取器环境变量和字体降级分支均未实测。规则骨架吸收了公开的 scientific-visualization 与 validate-data 文档中的通用原则，独立重写为证据链流程与脚本；未复制上游代码，未内置 Concrete、Iris、Wine 或任何固定案例的答案、列值、图件或查询结果。公开链接由发布步骤另附，当前不声称匿名可访问。依赖以现场 `environment/resources.yaml` 为准；脚本仅依赖 Python 标准库，非 PNG 位图检查可选依赖 Pillow。


---
发布附记：定稿已获授权公开，参赛包另附 GITHUB_URL.txt。创作轨迹为本版真实独立修订会话，输入包含自有父稿与评审反馈。研发检查不代表官方实测。
