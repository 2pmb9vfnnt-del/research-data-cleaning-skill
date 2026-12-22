# 提交说明

## 好任务

真实科研汇总表常由仪器导出、人工转录和跨表合并形成。数值列可能混有 `-999`、空白、`ND` 等不同语义；同一主键可能因空格、大小写和单位写法不同而近似重复；编码和分隔符故障会让表头或数值整体失真。若用均值填缺失、把“未检测”当作 0、直接删重复或静默改单位，后续统计和报告会一起偏离原始记录。

本题修订明确指出：固定案例是带有明确存储/编码故障的历史汇总表转录，并提供数据字典、逐指标单位/QC 规则和清洗工单。因此真正需要的是以原始记录为依据的无损清洗、异常标记、字段级质量报告和可复核复跑，而不是重新做实验汇总或填补缺失值。

## 好作品

交付物是一个可安装的 Skill 和确定性清洗引擎：

- `SKILL.md`：规定证据优先级、工作流、规则配置、工单追踪、下游证据边界、异常处理和交付前自查。
- `scripts/casekit.py`（1.2.0）：
  - `probe` 只读盘点输入文件，提示编码、分隔符和可能的乱码修复，但不自动决定；
  - `clean` 按外部 JSON 计划执行编码解码、表头归一化、日期/数值解析、逐指标与宽表逐列 QC、单位换算、物理边界检查、主键精确去重和日志生成；
  - `verify` 重算源快照与输入哈希，核对输出表行数和字段缺失/缺失率，核对标记、改动、隔离和摘要计数，并检查 `result.json` 的 `case_id`、状态一致性、`counts` 一致性、合同必需字段非空、结果声明的输出文件和 `trace`/`downstream` 证据文件；
  - `selftest` 用合成示例复跑 `clean` 与 `verify`，用于检查示例闭环，不等于固定案例结果。
- `assets/plan.example.json`、`assets/tables/example.csv`、`assets/case.example.json`：最小可复跑示例。
- `assets/expected.example.json`：标明为示例的示意输出，不是任何固定案例答案。

关键行为：

- 缺失码映射后保留空值并写入 `flags.jsonl`；不填均值、不填 0。
- 同键且归一化后完全相同的记录才合并；同键但值不同的记录保留全部并标记 `key_conflict`。
- 单位换算只用计划中显式给出的精确因子；未知单位保留原值并标记。
- 千分位必须符合分组规则；畸形数值整值拒绝并标记，不靠删除分隔符硬解析。
- 乱码修复做整表往返校验，修复前原值进入 `changes.jsonl` 的 `raw`，修复后值单列 `repaired`。
- 宽表可用 `column_rules` 做列级 QC；长表可用 `metric_rules` 做逐指标 QC。
- 越界默认只标记，不删除；`nullify`/`quarantine` 仅在工单明确允许时使用。
- 原始表快照、计划原文、逐字段改动、工单追踪和字段级报告均保留；报告与摘要由同一对象生成。
- `drop_columns` 的删除列进入 `summary.tables[*].dropped_columns`；删除前发生值变化的单元格仍在 `changes.jsonl` 留下 `output_field=null` 的记录。
- `verify` 递归读取 `case.json` 的 `output_contract`，检查 `result.json` 是否提供合同要求的字段路径且不为空，而不是只核对 `case_id`。

适用条件：CSV/TSV/TXT 分隔文本；字典或工单能给出字段语义、主键、单位因子、缺失码和 QC 边界。二进制表格需先用实际读取工具核对并按原始值导出，另记来源。不适用于统计建模、总体推断、缺失填补或从原始实验重新计算汇总值。

公开调用方式：

```bash
python /skills/weekly-skill/scripts/casekit.py probe --input /input --output /app/work/inventory.json
python /skills/weekly-skill/scripts/casekit.py clean --plan /app/work/cleaning_plan.json --input-root /input --output /app/output
python /skills/weekly-skill/scripts/casekit.py verify --output /app/output --case /input/case.json --result /app/output/result.json --input-root /input
python /skills/weekly-skill/scripts/casekit.py selftest --assets /skills/weekly-skill/assets
```

## 好效果

本设计的效果来自可检查的机制，尚不是正式对照实验的实测结论：

- 质量增益：把缺失、未检测、无效 QC、越界、单位未知、主键冲突分开记录；避免均值填补、误删近似重复、把未检测当 0 和把畸形千分位当数字；报告计数由结果摘要直接生成。
- 效率增益：编码、分隔符、单位换算、去重、统计和一致性检查由同一确定性脚本完成，减少逐表手改和报告数字对不上的返工。
- 可验证性：每个改动有 `row_id`、原值、清洗值、原因；源快照、报告、摘要和结果表哈希写入 `manifest.json`；`verify` 重算快照和字段缺失，并核对合同字段、状态、计数、追踪和下游证据文件。

**实证局限**：本轮只做静态设计与文件交付，未运行三个固定案例，未生成正式结果、对照分数或 GitHub 公开链接；因此不能声称已测得质量或效率提升。若案例需要二进制表格或未提供明确的单位/QC 规则，本 Skill 会保留限制和未决项，而不会补造数据或答案。

平台对照时建议固定以下口径（仅为待执行方案，不是实测结果）：

- 同一输入、同一工具权限、同一预算下比较基础 Agent 与加载本 Skill 的 Agent，三个固定案例各三次。
- 质量指标按错误类别统计：缺失语义误判、未检测当 0、异常误删/误盖帽、近似重复漏检/误删、单位或千分位错误、报告数字与结果表不一致、未记录改动。
- 人工改表量：从首次产物到验收通过之间，对清洗表单元格做的人工修改行数，按发生修改的行计数，重复修改同一行重复计。
- 返工轮次：同一案例因清洗或报告错误重新执行 `clean` 或重写 `result.json` 的次数。
- 端到端耗时：从任务开始到 `result.json` 通过 `verify` 的墙钟时间，扣除平台暂停；同时记录工具调用数。
- 增益可验证性：保存每次产物的 `changes.jsonl`、`flags.jsonl`、`verification.json` 和人工 diff，由平台在相同白板下生成对照；本提交包不预置分数。


---
发布附记（2026-12-22）：以上为研发期说明。定稿时已获作者授权公开；公开目录与参赛作品文件一致，投稿包另附 GITHUB_URL.txt。创作记录为本版真实独立作者会话，输入含此前自有草稿，未拼接其他轮次。仅作静态核验，不宣称官方实测结果。
