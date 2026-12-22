---
name: estimand-stats-audit
description: 对科研 CSV/TSV 与 SQLite 表进行可复核的描述统计、独立或配对组间比较、效应量与置信区间分析。适用于含缺失、异常、重复记录、统计假设、图表和数据库字段核查的任务，尤其适用于 Harbor 的 /input/case.json、task.md 与 output_contract 工作流。不用于实验设计、样本量估算、因果断定、机器学习建模或论文代写。
---

# 以估计目标和证据链组织统计分析

版本 0.6.0。本技能独立实现，统计口径采用公开的 Welch–Satterthwaite、Holm、Hedges g、秩双列相关与 Walsh 平均中位数定义，不复制第三方代码。更新时同步修改本文件与 `scripts/`，并在运行产物的 `environment.json` 中记录实际脚本哈希。未指定维护人时，由使用该技能的课题负责人维护版本记录。

## 1. 调用时机与约束

用户要求数据清洗、描述统计、组间比较、效应量、置信区间、统计图或 SQLite 字段核查时使用。先读实际文件，不能由文件名、领域标签或示例推断字段含义。

1. 读取 `/input/case.json`、`/input/task.md`（若实际位置不同，以案例为准）、数据字典、材料清单及 `environment/resources.yaml`。记录原始任务逐问、字段类型、单位、独立观测单位、配对键、合法分母、指定方法、精度和 `output_contract`。
2. 在 `/app/output/result.json` 尽早保存可更新的部分结果：保留原 `case_id` 和契约全部字段，未答字段为 `null`，并写明 `status: "partial"`、已完成项、阻塞项及原因。不得用通用报告替代契约字段。
3. 区分缺材料、无法判断和运行失败。未知单位、未知缺失码、配对关系或重复记录语义均须显式保留，不猜测。
4. 原输入只读。中间计划和补充代码置于 `/app/work`，最终结果、代码副本、日志、图和表置于 `/app/output`。证据输出目录必须为空；重跑时换用新的空目录或先归档旧目录，脚本拒绝写入非空目录，避免旧图混入新封存清单。

## 2. 环境与依赖

设技能安装目录为 `$S=/skills/weekly-skill`。脚本依赖 Python 3.9 及以上、NumPy 1.20 及以上、SciPy 1.7 及以上、Matplotlib 3.4 及以上；`requirements.txt` 给出声明式下限，实际解析版本由 `environment.json` 记录。上述下限未在本轮运行验证，若平台预装版本更高，以实际 `environment.json` 为准。脚本不使用网络、数据库驱动或外部数据资源；SQLite 使用 Python 标准库。

```bash
python --version
python -m pip install -r "$S/requirements.txt"
```

## 3. 数据处置约束

- 缺失标记只能按字段声明。空值、空字符串和数据库 `NULL` 默认缺失；不得自行把 `-999`、`9999`、`ND` 等判为缺失，也不得用计划级全局特殊码覆盖字段语义。不填零、不作均值或中位数填补。
- 数值转换失败保留原值、行号和错误。转换为缺失只表示“该数值不可用于计算”，不表示原记录无意义。
- 日期字段须显式声明 `type: "date"` 与 `date_format`（默认 `%Y-%m-%d`），按格式严格解析并规范为 ISO 日期；`2024-1-1` 不得被 `%Y-%m-%d` 接受，解析失败记入 `conversion_failed`。不把 Excel 序列号、模糊月日或混合格式猜成日期；日期仅用于范围、频数或分组标签，不得作为数值结局。
- 单位换算必须给出源单位、目标单位和正的有限乘数。不能确认时不换算。
- 整行相同不必然表示重复个体。默认保留全部记录；只有任务或字典支持时，才设置 `duplicates.action: "exclude_exact"` 排除后续完全相同行，并填写 `reason`。主键重复另行报告，绝不自动删除。
- 离群值按各比较组以 Tukey 1.5×IQR 标记并保留在主分析中。排除后的敏感性分析另写分析记录，列出排除行号，不能替换主结果。
- 组别标签按字符串比较。配置的 `groups` 与清洗值不一致、标签重复或某组无记录时，该分析失败，不静默建立空组。
- SQLite 以只读方式打开。跨表查询、复杂过滤或联合须在 `/app/work` 编写只读 SQL，保存 SQL、连接前后行数、未匹配键及查询错误；不得按行序猜测配对。

## 4. 标准调用

先根据实际材料编写 `/app/work/plan.json`，再运行：

```bash
python "$S/scripts/core_stats.py" --plan /app/work/plan.json --out /app/output/evidence
```

`--out` 必须为空目录。若目录已存在且非空，脚本在写入前以非零状态退出并说明原因；应换用新的空目录（如 `evidence_run2`）或先归档旧证据目录。若需按预先声明的比较族作跨比较校正，在计划顶层加入：

```json
"multiplicity": {"families": [{"name": "primary", "comparisons": ["id_a", "id_b"], "reason": "预设主要终点"}]}
```

脚本负责确定性的数据检查与常用统计；Agent 负责解释任务、填写计划、补充脚本外分析和按原契约撰写 `result.json`。单个比较或描述统计失败会保留在 `summary.json` 中，不抹掉其他可答项目。

### 最小调用示例（仅说明接口，不是正式案例结果）

```json
{
  "source": {"path": "/input/observations.csv", "format": "csv", "encoding": "utf-8-sig", "delimiter": ","},
  "columns": {
    "subject_id": {"type": "category"},
    "arm": {"type": "category", "missing": ["未记录"]},
    "visit_date": {"type": "date", "date_format": "%Y-%m-%d"},
    "response": {"type": "number", "unit": "mmol/L", "missing": ["NA"]}
  },
  "key": ["subject_id", "arm"],
  "duplicates": {"action": "retain"},
  "describe": [{"field": "response", "by": "arm"}, {"field": "visit_date"}],
  "comparisons": [{
    "id": "arm_response", "design": "independent", "outcome": "response",
    "group": "arm", "groups": ["control", "treatment"], "target": "mean",
    "alpha": 0.05, "bootstrap": 1000, "seed": 2026
  }]
}
```

`groups` 的顺序规定效应方向：第一组减第二组。独立组均值比较省略 `method` 时使用 Welch t；三组及以上使用 Welch ANOVA。分布目标使用 `target: "distribution"`。配对示例须改为 `"design": "paired"`、`"group": "time"`、`"groups": ["pre","post"]`、`"subject": "subject_id"`；均值目标默认 `paired_t`，分布目标默认 `wilcoxon`，并同时报告 Walsh 平均中位数（原单位位置估计）及其区间。原单位整数或小数据也可把 `bootstrap` 设为 0 以跳过重抽样，但结果须标明区间不可用。

示意输出结构如下，数值均须来自实际运行：

```json
{
  "status": "partial",
  "case_id": "原案例标识",
  "原契约字段": null,
  "sources": ["实际材料及字段定位"],
  "uncertainty": ["尚未确认的字段口径"],
  "change_summary": "见 evidence/changes.jsonl；封存见 evidence/seal/manifest.json",
  "artifacts": {"evidence": "evidence/summary.json"}
}
```

## 5. 计划字段

- `source`：`path`；`format` 为 `csv` 或 `sqlite`。CSV 可指定 `encoding`、`delimiter`；SQLite 必须指定 `table`。复杂 SQL 不放入此计划。
- `columns`：每个使用字段声明 `type: number|category|date`；可选 `unit`、`missing`、`factor`、`date_format`。`missing` 是字段级原始标记数组；`factor` 仅用于数值字段，表示清洗值等于原数值乘以该正数因子。
- `key`：可选候选键数组，仅用于报告键重复。
- `duplicates`：`action` 为 `retain` 或 `exclude_exact`；后者必须填写 `reason`。
- `describe`：字段名，或含 `field`、可选 `by` 的对象。数值描述自动生成直方图或分组箱线图，分类与日期生成频数图，并记录 `figure_reason`；空白或失败只影响该图。
- `comparisons`：每项含唯一 `id`、`outcome`、`group`、`design`；可选 `groups`、`target`、`method`、`alpha`、`bootstrap`、`seed`、`subject`。`outcome` 必须为数值字段。
  - 独立两组，`target: "mean"`：`welch_t`（默认）、`student_t`。
  - 独立多组，`target: "mean"`：`welch_anova`（默认）、`anova`。
  - 独立分布目标，`target: "distribution"`：两组 `mann_whitney`，多组 `kruskal`。
  - 配对两组，`target: "mean"`：`paired_t`（默认）；`target: "distribution"`：`wilcoxon`。配对必须提供 `subject`。
- `multiplicity`：可选对象，含 `families` 数组；每个族有唯一 `name`、至少两个已存在的比较 `id`、可选 `reason`。每个比较最多属于一个族。脚本在全部比较结束后，对族内未降级且主检验 p 可用的比较执行 Holm 校正，结果写入对应比较的 `multiplicity_family` 和 `summary.json` 的 `multiplicity_families`。高缺失降级比较不参与跨比较校正并记录为跳过；同一多组比较内部原有的两两 Holm 校正保持不变。未声明族时，如果计划含多个比较，只写入未作跨比较校正的警告，不推断校正范围。
- `alpha` 默认 0.05，区间均为双侧并在所有 t 区间与 bootstrap 区间中按 `1-α` 计算；结果同时记录 `alpha` 与 `ci_level`。自助区间默认 1000 次重抽样并记录种子。区间是逐项区间，不冒充同时置信区间。
- `target` 与 `method` 不一致、方法不适用于组数或设计、配对缺少 `subject`、比较 `id` 重复、`groups` 标签重复时，脚本在分析前报错或将该分析标记为失败，不猜测替代方法。

方法口径、效应方向和限制见 [references/methods.md](references/methods.md)。报告与对照记录模板见 [references/templates.md](references/templates.md)。若任务要求回归、重复测量、协变量调整、等效性检验或脚本未实现的估计量，在工作区另写匹配设计的代码；不得以相关分析替代调整回归，不得为获得显著结果更换方法。

## 6. 高缺失与配对损失

比较前按每个比较组的有效结局与缺失结局计算缺失比例。配对比较的候选集合取两组受试者键的并集：完整对数除以并集大小得到 `pairing_loss`。`unmatched_subjects` 仅含只出现在一侧的键，`outcome_missing_subjects` 仅含双侧均出现但对应结局缺失的键；`pairing_loss_breakdown` 给出完整配对、未匹配键总数、任一侧结局缺失键数及候选总数，并校验三部分之和等于候选并集。同组内受试者键重复或受试者键缺失时该分析失败，不静默配对。键列表超过 100 项时仅列前 100 项并给出总数和截断提示。任一缺失比例或配对损失达到 0.20 时记录 `quality_flag: "elevated_missing"` 并写入警告；达到 0.50 时记录 `quality_flag: "high_missing"`、`interpretation_limit: "descriptive_only"`，该比较状态为 `degraded`，总体状态至少为 `partial`。此时保留已算出的数值、图和行级证据，但不得把 p 值或区间作为主要总体推断；应核查缺失机制、补充敏感性分析，或在契约中明确报告数据不足。阈值是操作规则，不证明缺失随机或非随机。

## 7. 输出与解释

脚本生成：

- `summary.json`：来源哈希、样本量对账、描述统计、诊断、检验、效应量、区间、离群行号、警告、缺失比例、配对审计、多重比较族记录及逐分析状态。
- `rows.csv`：来源行号、清洗值、分析纳入状态和行级标记。
- `changes.jsonl`：缺失、转换失败、单位换算及重复排除记录。
- `environment.json`：Python、NumPy、SciPy、Matplotlib 版本，计划、输入与脚本哈希。
- `figures/*.png`：真实渲染的描述图或比较图，含字段、单位和有效样本量；描述图的选图理由写在对应 `summary.json` 记录。
- `seal/manifest.json`：本次运行封存角色清单、完整文件 SHA-256、源文件哈希、快照策略和运行日志；计划与脚本副本也在 `seal/`。不超过 5MB 的原始输入复制为 `source_snapshot.*`，超过时只封存哈希并记录原因。输出目录须为空，因此清单不会混入旧图或旧摘要。

报告每项结论至少写研究对象、方向、原单位差值及区间、标准化或秩效应量及区间、检验统计量、自由度（适用时）、原始 p 值、比较内部校正 p 值、计划的跨比较 Holm 校正 p 值（若适用）、有效分母及方法依据。统计显著不等同实际重要；未显著不证明无差异；区间针对总体参数而非个体范围。观察性结果只作关联解释。

正态性和 Levene 结果属于诊断，不单独充当自动选检验的开关。均值目标与 Mann–Whitney 的分布/随机优势目标不得混写；Welch ANOVA 与 Kruskal–Wallis 也不得互换解释。诊断非有限时记录为不可用或缺失，不使其他分析结果失效。多组均值比较的 $\eta^2$ 仅是去均值平方和的描述量，不是 Welch ANOVA 的推断效应量，脚本不为其构造区间；多组推断和实际差异以 Holm 校正后的两两原单位差值及成对 Hedges g 区间解释。Kruskal–Wallis 的 $\epsilon^2$ 不附带区间，也不得改写成均值效应。配对 Wilcoxon 的 Walsh 平均中位数是配对差值的位置估计，不能写成独立组 Hodges–Lehmann 差或均值差。

## 8. 交付前审计与独立复算

逐问检查缺失、异常、重复、统计假设、图表、代码运行和数据库字段七类证据；不适用时写明理由。核对报告数字与 `summary.json`、图与有效样本量、SQL 与导出表、所有变更与原始行号；对 `degraded` 比较核对是否已写明解释限制；对跨比较校正核对多重比较族成员、跳过项和 Holm 结果。

```bash
python "$S/scripts/audit_delivery.py" /input/case.json /app/output/result.json /app/output
python "$S/scripts/selfcheck.py"
```

审计器检查常见契约结构、诚实字段、产物存在性、封存清单中必需角色和全部文件哈希，并核对结果状态与 `summary.json` 状态、来源哈希是否一致；不验证统计学适当性，也不替代人工逐问核对。自查脚本在临时目录生成非正式合成数据，独立复算均值差、Welch 统计量、Hedges g、配对损失分类、严格日期解析、封存哈希、Welch ANOVA、配对 Wilcoxon 的 Walsh 平均中位数与秩双列相关、计划级 Holm、bootstrap 重跑一致性、非空输出目录拒绝，并用缺字段和篡改哈希夹具检查审计器失败路径。它只检测实现回归，不能证明真实案例的方法选择正确。脚本未实际运行前不得把自查结果写成通过。未完成时保留诚实的 `partial`；输入不可读或无任何有效分析时用 `failed`，并保留错误定位。不得虚构依赖版本、运行日志、评测分数或对照结果。对外提交前按 `references/templates.md` 保存报告和对照记录，再删除或脱敏任何凭证。
