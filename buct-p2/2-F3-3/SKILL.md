---
name: evidence-first-stats
description: "对表格科研数据执行可复核的描述统计、推断统计、效应量与置信区间分析，保留原始快照、源行清洗记录、假设诊断、图表、任务覆盖和合同字段映射。用于读取 case.json/task.md 后的统计分析任务；不用于因果识别、样本量估算、复杂抽样、生存分析或高维建模。"
---

# 证据优先的科研统计分析

## 目标

把带有缺失值、异常值、重复记录或字段口径不明的科研数据转化为可复核结果：保留原始快照、清洗规则、有效样本量、假设检查、效应量、置信区间、图表、运行环境、异常说明、任务覆盖与合同映射。分析前固定问题、变量、单位、分组、配对键和多重比较家族；本 Skill 不替代研究设计，也不自动证明因果。

## 适用与不适用

适用：表格观测数据的描述统计、两组或多组比较、配对比较、相关和分类关联；需要处理缺失值、异常值、重复记录、统计假设、图表选择、代码运行和数据库字段口径的任务。

不适用：因果识别、随机化推断、工具变量、断点回归；样本量估算、检验效能、复杂抽样、生存分析、纵向混合模型；高维组学降维、机器学习建模或自动论文写作。

## 输入与输出

输入：`/input/case.json`、`/input/task.md`、数据字典与输出合同；CSV、TSV 或只读 SQLite；Agent 编写的 `/app/work/analysis_plan.json`；从合同整理的 `/app/work/contract_fields.json`。

输出：`/app/output/analysis_result.json`（完整证据包）；`/app/output/cleaning/`（原始快照、去重表、各分析清洗表和逐行排除日志）；`/app/output/figures/`；`/app/output/result.json`（按原合同组织的最终结果，含 `case_id`、`status`）；`/app/output/contract_check.json`。

`analysis_result.json` 是证据来源，不替代合同要求的 `result.json`。映射时不得改变统计量含义、单位、有效样本量或区间口径。

## 分析计划

顶层字段：`case_id`、`alpha`（默认 0.05）、`seed`、`units`、`assumptions`、`manual_confirmation`、`missing_max_fraction`（默认 0.5）、`data`、`dedupe`、`analyses`、`task_coverage`。

- `data`：`path` 相对输入根；`format` 为 `csv`、`tsv` 或 `sqlite`；SQLite 用 `query`；CSV/TSV 可用 `read` 指定 `sep`、`encoding`、`na_values`、`decimal`、`thousands` 等有限选项。
- `dedupe`：`none`、`exact` 或 `keys`；`keys` 模式必须提供 `keys`。
- `analyses`：非空数组。每项必须有唯一 `id`、`type`，可选 `family`、`outlier`（`retain` 或 `exclude_iqr`）。
- `task_coverage`：任务步骤映射数组，每项包含 `task_step`、`source` 和 `analyses`（已存在分析 id）。计划未声明或引用不存在的分析时，证据包标为 `partial` 并要求人工确认。敏感性分析可不单独列任务步骤，但应在对应任务步骤的分析列表中说明。

分析类型：

- `describe`：`outcome`，可选 `group`；
- `frequencies`：`column` 或 `outcome`，可选 `top`；
- `compare`：`outcome`、`group`，可选 `labels`、`outlier`；
- `paired`：`id`、`x`、`y`，可选 `unit`、`outlier`。`outlier: "exclude_iqr"` 作用于配对差值 `x - y`，不是单列；
- `correlate`：`x`、`y`，可选 `method`（`auto`、`pearson`、`spearman`）；不接受异常值排除；
- `associate`：分类变量 `x`、`y`；不接受异常值排除。

主要分析由任务问题预先指定；事后分析标为探索性。不得靠更换方法、删除数据或重复尝试追求显著。

## 执行流程

1. **固定输入事实。** 读取案例、任务、数据字典和输出合同，确认问题、结局、分组/配对键、单位、允许的清洗方式和合同字段。不得根据文件名或列名猜单位、方向或因果含义；无法确认的写入 `assumptions` 或 `manual_confirmation`。
2. **编写计划与合同映射。** 生成 `/app/work/analysis_plan.json` 和 `/app/work/contract_fields.json`。合同映射格式：

   ```json
   {
     "required_fields": ["case_id", "status", "results.mean_difference"],
     "field_sources": {
       "case_id": {"source": "case_meta"},
       "status": {"source": "run_metadata"},
       "results.mean_difference": {"analyses": ["main"]}
     }
   }
   ```

   `source` 可用标签：`case_meta`、`plan`、`runtime`、`artifact`、`artifacts`、`manual`、`derived`、`input`、`run_metadata`、`task`、`evidence`。统计字段应映射到实际分析 id。
3. **运行分析。**

   ```bash
   python3 "$SKILL_DIR/scripts/run_analysis.py" \
     --plan /app/work/analysis_plan.json \
     --input /input \
     --work /app/work \
     --out /app/output
   ```

4. **核对证据。** 检查原始快照、每个分析的有效 n、缺失/异常排除行、清洗表、排除日志、异常规则、检验方法、假设诊断、统计量、p 值、效应量、区间、单位和图。不得忽略 `errors`、`limitations` 与 `manual_confirmation`。
5. **撰写解释。** 按“估计值 + 区间 + 有效 n + 方法 + 单位 + 条件”回答任务；区分统计显著与实际意义；观察性数据不作因果表述；不显著不写成“没有差异”，显著不写成“证明有效”。
6. **映射并校验合同。**

   ```bash
   python3 "$SKILL_DIR/scripts/check_contract.py" \
     --result /app/output/result.json \
     --fields /app/work/contract_fields.json \
     --evidence /app/output/analysis_result.json \
     --out /app/output/contract_check.json
   ```

   脚本检查字段存在性、`case_id` 与状态合法性、证据包状态冲突、字段来源映射指向的分析是否存在、该分析是否在 `task_coverage` 中被覆盖。缺失字段、非法状态或覆盖链错误导致非零退出；字段未映射或 `task_coverage` 未声明给出警告。

## 默认统计规则

- **原始行与快照**：读入后保留 `__source_row`（1 起算），保存 `cleaning/original_snapshot.csv`。去重或排除只过滤行，不重编源行号。输入已含 `__source_row` 时拒绝运行。
- **缺失值**：按分析完整案例处理，记录逐列缺失、数值转换产生的缺失、排除数量和源行号；不默认插补。排除比例超过阈值时标为 `partial` 并进入人工确认。
- **重复记录**：默认只报告完全重复行，不删除。计划指定 `exact` 或 `keys` 时才删除，输出去重前源行号及 `cleaning/dedupe_removed.csv`。
- **异常值**：IQR 规则默认保留并标记。指定 `outlier: "exclude_iqr"` 时排除并记录边界、数量与源行号；分组比较作用域为结局变量，配对比较作用域为配对差值，描述统计作用域为被描述变量。
- **数值转换**：字符串转数值失败的内容记为缺失，并记录数量和源行。
- **两组比较**：检查正态性和方差齐性。小样本不满足正态时用 Mann-Whitney U；大样本可依据中心极限定理用 t 检验，但保留 Shapiro 结果；方差不等用 Welch t。
- **多组比较**：满足假设时用单因素 ANOVA；正态性或大样本条件满足但方差不齐用 Welch ANOVA；否则用 Kruskal-Wallis。两两比较使用 Holm。
- **配对比较**：排除不完整配对；配对键重复时停止该分析。差值满足条件时用配对 t，否则用 Wilcoxon 符号秩。差值方差为零时返回 `partial`，不伪造 p 值。
- **相关分析**：默认 `auto`。仅当两变量 Shapiro 未拒绝且均无 IQR 异常值时用 Pearson；否则用 Spearman。大样本本身不触发 Pearson。显式指定 Pearson 但检查未通过时标为 `partial`；常量变量标为 `partial`。同时报告 Pearson 与 Spearman 诊断。
- **分类关联**：2×2 表任一期望频数小于 5 时用 Fisher 精确检验；更大列联表若超过 20% 单元格期望频数小于 5 或存在期望频数小于 1，使用卡方但标为 `partial`。效应量为 Cramér's V，不作因果解释。列联表退化时返回 `partial`。
- **效应量与区间**：两组比较报告均值差及区间；参数方法报告 Hedges g；非参数报告秩二列相关与中位数差区间。多组报告 eta 方或 epsilon 方及重抽样区间。配对报告均值差与 Cohen dz 或配对秩二列相关。相关报告系数及区间。
- **区间重抽样**：配对比较与相关分析按共同行索引重抽 `(x[i], y[i])`，不独立重抽两列；独立组比较在组内分别重抽；列联表按行重抽。随机种子固定，区间与检验结论、有效 n 一致。
- **多重比较**：同一 `family` 的主要检验使用 Holm；组内两两比较也使用 Holm。
- **置信区间**：默认 95%，与 `alpha` 一致。区间解释为重复抽样下覆盖参数的概率，不是个体取值范围。
- **数据库字段**：SQLite 只允许单条 `SELECT`/`WITH` 和只读连接；不执行写操作。单位来自数据字典或原表，未知时标记待确认。

## 异常与失败处理

数据文件缺失、字段不存在、计划格式错误、SQL 失败、依赖缺失或计划结构非法：写 `status: "failed"` 并保留错误。部分分析失败、样本不足、零方差、高缺失、稀疏或退化列联表、覆盖映射缺失或冲突、图表失败：写 `status: "partial"`，保留已成功数值并说明原因。图表失败时数值结果保留，原因写入 `errors`、`limitations` 和 `figure_error`。单位不明、分组标签不明、数据字典与任务冲突：保留结果但进入 `manual_confirmation`。

## 证据文件结构

`analysis_result.json` 至少包含：`runtime`（Python、平台、依赖版本、脚本 SHA-256）、`inputs`（数据/计划/任务等哈希）、`audit`、`cleaning`（原始快照、去重信息、缺失策略）、`analyses`、`errors`、`limitations`、`manual_confirmation`、`change_log`、`quality_checks`（含 `coverage`）。

每个调用 `_analysis_data` 的分析在 `cleaning.artifacts` 中给出 `cleaned_table` 与 `exclusions` 的路径、行数和 SHA-256。清洗表包含 `__source_row`；排除日志列出源行号及 `missing_value` 或 `iqr_outlier`。

## 输出合同映射示例

合同未规定结构时，建议至少包含 `case_id`、`status`、`summary`、`results`、`evidence`、`limitations`、`manual_confirmation`。合同已有字段名时不得用示例覆盖。

## 最小调用示例（示意，不是正式案例结果）

示例输入为 `examples/demo.csv`，计划为 `examples/demo_plan.json`，合同字段映射为 `examples/demo_contract_fields.json`，均为演示用合成数据。

```bash
python3 "$SKILL_DIR/scripts/run_analysis.py" \
  --plan "$SKILL_DIR/examples/demo_plan.json" \
  --input "$SKILL_DIR/examples" \
  --work /app/work \
  --out /app/output/demo-run
```

计划片段：

```json
{
  "case_id": "demo-example",
  "data": {"path": "demo.csv", "format": "csv"},
  "units": {"score": "points", "dose": "mg"},
  "dedupe": {"mode": "none"},
  "task_coverage": [
    {"task_step": "比较 A/B 两组 score 差异", "source": "演示问题1",
     "analyses": ["desc", "main", "sens"]},
    {"task_step": "评估 dose 与 score 的关联", "source": "演示问题2",
     "analyses": ["corr"]}
  ],
  "analyses": [
    {"id": "desc", "type": "describe", "outcome": "score", "group": "site"},
    {"id": "main", "type": "compare", "outcome": "score", "group": "site",
     "labels": ["A", "B"], "family": "primary"},
    {"id": "sens", "type": "compare", "outcome": "score", "group": "site",
     "labels": ["A", "B"], "outlier": "exclude_iqr"},
    {"id": "corr", "type": "correlate", "x": "dose", "y": "score", "method": "auto"}
  ]
}
```

示意输出形状（尖括号为占位，不是实测数值）：

```text
{
  "case_id": "<来自计划或 case.json>",
  "status": "completed | partial | failed",
  "runtime": {"scipy": "<版本>", "script_sha256": "<哈希>"},
  "cleaning": {"original_snapshot": {"path": "cleaning/original_snapshot.csv"},
               "dedupe": {"removed": "<整数>"}},
  "analyses": [
    {"id": "main", "status": "completed", "method": "<由诊断选择>",
     "effect": {"mean_difference": {"estimate": "<估计>", "ci": ["<下限>", "<上限>"]}},
     "cleaning": {"n_complete": "<整数>", "artifacts": {"cleaned_table": "<路径>"}}}
  ],
  "quality_checks": {"coverage": {"declared": true, "invalid_references": []}},
  "errors": [],
  "limitations": ["<剩余局限>"]
}
```

## 交付前自查

- 每个推断统计是否有任务步骤、有效 n、方法、假设检查、p 值、效应量、单位与区间？
- 缺失、异常、重复、数值转换及高缺失是否有数量、原始行号和规则记录？
- 配对/相关区间是否按共同行重抽，而不是独立重抽两列？
- `paired` 的异常规则是否按配对差值执行，并与计划一致？
- 相关方法是否依据分布、异常值和明确指定选择，而不是仅凭样本量？
- 稀疏或退化列联表、常量变量、零方差和图表失败是否已标为 `partial` 或异常？
- 多重比较家族是否预先声明并校正？
- 图表是否与变量类型和设计匹配？
- `task_coverage` 是否覆盖主要任务步骤，合同字段是否通过 `field_sources` 指向有效分析或明确来源？
- `result.json` 是否通过 `check_contract.py` 并包含 `case_id`？
- 失败、部分完成和待确认事项是否没有被隐藏？

## 文件、依赖与维护

- `scripts/run_analysis.py`：分析入口；
- `scripts/check_contract.py`：合同字段、来源链与覆盖校验；
- `examples/demo.csv`、`examples/demo_plan.json`、`examples/demo_contract_fields.json`：最小演示资源；
- `requirements.txt`：最低依赖。

依赖为 NumPy、pandas、SciPy、Matplotlib。运行环境预装时无需联网安装。当前 Skill 版本为 1.2.0，以脚本 `VERSION` 为准；修改统计规则或文件接口时须同步更新说明、脚本和示例。不读取凭据、不联网、不执行写数据库操作。
