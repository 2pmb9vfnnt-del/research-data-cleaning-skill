---
name: estimand-stats-audit
description: 对科研 CSV/TSV 与 SQLite 表进行可复核的描述统计、独立或配对组间比较、效应量与置信区间分析，适用于含缺失、异常、重复记录、统计假设、图表、代码运行和数据库字段核查的案例，尤其配合 output_contract 的 /input/case.json 与 task.md 工作流。不用于实验设计、样本量估算、因果断定、机器学习建模或论文代写。
---

# 以估计目标和证据链组织统计分析

## 1. 调用时机与原则

用户要求数据清洗、描述统计、组间比较、效应量、置信区间、统计图或 SQLite 字段核查时使用。先读实际文件，不能由文件名、领域标签或示例推断字段含义。

1. 读取 `/input/case.json`、`/input/task.md`（若实际位置不同，以案例为准）、数据字典、材料清单及 `environment/resources.yaml`。逐条记录任务问题、字段类型、单位、独立观测单位、配对键、合法分母、指定方法、精度与 `output_contract`，形成问题清单并在报告阶段逐条销项。
2. 在 `/app/output/result.json` 尽早保存可更新的部分结果：保留原 `case_id` 与契约全部字段，未答字段为 `null`，写明 `status: "partial"`、已完成项、阻塞项及原因。不得用通用报告替代契约字段。
3. 区分缺材料、无法判断和运行失败。未知单位、未知缺失码、配对关系或重复记录语义均显式保留，不猜测。
4. 原输入只读。中间计划和补充代码置于 `/app/work`；最终 `result.json`、代码副本、日志、图、表和计划快照置于 `/app/output`。

## 2. 数据处置约束

- 缺失标记只按各字段的 `missing` 数组声明；空值和数据库 `NULL` 默认缺失。不设置全局缺失码，不把 `-999`、`9999`、`ND` 等无声明值判为缺失，不填零、不作均值或中位数填补。
- 数值转换失败保留原值、行号和错误；转换为缺失只表示“该数值不可用于计算”，不表示原记录无意义。
- 单位换算必须声明 `from_unit`、目标 `unit` 和乘数 `factor`，且 `factor > 0`。脚本不支持带偏移的温标等换算；不能确认时不换算。
- 整行相同不必然表示重复个体。默认全部保留；只有任务或字典支持时，才设置 `exclude_exact` 排除后续完全相同行。主键重复另行报告，绝不自动删除。
- 离群值按各比较组以 Tukey 1.5×IQR 标记并保留在主分析中。若需排除后的敏感性分析，另写分析记录并列出排除行号，不能替换主结果。
- SQLite 以只读方式打开。跨表查询、复杂过滤或联合须在 `/app/work` 编写只读 SQL，保存 SQL、连接前后行数、未匹配键及查询错误；不得按行序猜测配对。

## 3. 标准调用

设技能安装目录为 `$S=/skills/weekly-skill`。先根据实际材料编写 `/app/work/plan.json`，再运行：

```bash
python "$S/scripts/core_stats.py" \
  --plan /app/work/plan.json \
  --out /app/output/evidence
```

脚本负责确定性的数据检查与常用统计；Agent 负责解释任务、填写计划、补充脚本外分析和按原契约撰写 `result.json`。脚本会把解析后的计划原样复制为 `evidence/plan.json`，并在 `summary.json`、`environment.json` 中记录 `alpha`、`ci_level`、每个比较的 `seed_used`、种子派生说明、来源与脚本哈希；实际生成的图会记录 `figure_sha256`。使用相同数据和相同种子时，重复运行应得到相同数字；如需保留历史，给每次运行另建 `--out` 子目录。脚本部分分析失败不会抹掉其他可答项目。

### 最小调用示例（仅说明接口，不是正式案例结果）

```json
{
  "source": {
    "path": "/input/observations.csv",
    "format": "csv",
    "encoding": "utf-8-sig",
    "delimiter": ","
  },
  "columns": {
    "subject_id": {"type": "category"},
    "arm": {"type": "category", "missing": ["未记录"]},
    "response": {
      "type": "number",
      "from_unit": "µg/L",
      "unit": "mg/L",
      "factor": 0.001,
      "missing": ["NA"]
    }
  },
  "key": ["subject_id", "arm"],
  "duplicates": {"action": "retain"},
  "describe": [
    {"field": "response", "by": "arm"}
  ],
  "comparisons": [
    {
      "id": "arm_response",
      "design": "independent",
      "outcome": "response",
      "group": "arm",
      "groups": ["control", "treatment"],
      "target": "mean",
      "family": "primary",
      "alpha": 0.05,
      "bootstrap": 1000,
      "seed": 2026
    }
  ]
}
```

`groups` 的顺序规定效应方向：第一组减第二组。独立组均值比较省略 `method` 时使用 Welch t；三组及以上使用 Welch ANOVA。分布目标使用 `target: "distribution"`，默认 Mann–Whitney 或 Kruskal–Wallis。`method` 与 `target` 不一致时该分析失败，脚本不会把均值目标写成秩方法，也不会把秩方法结果写成均值差。共享同一分析族的比较填写相同 `family`，脚本在全部成功比较的主检验 p 值上追加 Holm 校正字段 `p_holm_family`。`alpha` 同时决定双侧区间水平 `ci_level = 1 - alpha`：t 区间使用 `t_{1-alpha/2, df}`，bootstrap 区间使用 `alpha/2` 与 `1-alpha/2` 分位点；单侧检验不在脚本支持范围内，须另写代码并说明。

配对示例须改为：

```json
{
  "id": "pre_post",
  "design": "paired",
  "outcome": "response",
  "group": "time",
  "groups": ["pre", "post"],
  "subject": "subject_id",
  "target": "mean",
  "method": "paired_t",
  "family": "primary",
  "alpha": 0.05,
  "bootstrap": 1000,
  "seed": 2026
}
```

配对必须提供 `subject`。脚本先按组内受试者键对全部记录（包含结局缺失记录）检测重复，同一受试者在同一组出现多次时该分析失败；受试者键缺失的原始行列入 `missing_subject_rows`，一侧独有受试者列入 `unpaired_subjects`，两侧均有但任一结局缺失者列入 `incomplete_subjects`，后两者按受试者计数单列，不做行序配对。`n_before_pairing` 为剔除缺失受试者键后各组进入配对的记录数。

Wilcoxon 除匹配秩双列相关外，报告配对 Walsh 平均中位数的 Hodges–Lehmann 位移及 bootstrap 区间；Kruskal 事后的 Dunn 两两比较增补原单位中位数差、Hodges–Lehmann 位移及未作多重校正的逐项区间，同时继续报告 Holm 校正 p 值。示意输出结构如下，数值均须来自实际运行：

```json
{
  "status": "partial",
  "case_id": "原案例标识",
  "主契约字段": null,
  "sources": ["实际材料及字段定位"],
  "uncertainty": ["尚未确认的字段口径"],
  "change_summary": "见 evidence/changes.jsonl",
  "artifacts": {"evidence": "evidence/summary.json", "plan": "evidence/plan.json"}
}
```

## 4. 计划字段

- `source`：`path`；`format` 为 `csv` 或 `sqlite`。CSV 可指定 `encoding`、`delimiter`；SQLite 必须指定 `table`。复杂 SQL 不放入此计划。
- `columns`：每个使用字段声明 `type: number|category`；可选 `unit`、`missing`、`factor`、`from_unit`。`missing` 必须是当前字段的显式标记数组；`factor` 仅用于数值字段且必须同时给出 `from_unit` 和目标 `unit`。
- `key`：可选候选键数组，仅用于报告键重复。
- `duplicates`：`action` 为 `retain` 或 `exclude_exact`；后者必须填写 `reason`。
- `describe`：字段名，或含 `field`、可选 `by` 的对象。
- `comparisons`：每项含唯一 `id`、`outcome`、`group`、`design`；可选 `groups`、`target`、`method`、`family`、`alpha`、`bootstrap`、`seed`。
  - 独立两组：`welch_t`（默认）、`student_t`、`mann_whitney`。
  - 独立多组：`welch_anova`（默认）、`anova`、`kruskal`。
  - 配对两组：`paired_t`（默认）、`wilcoxon`，必须提供 `subject`。
- `alpha` 默认 0.05，必须为 `(0,1)` 内有限数，所有区间为双侧；`bootstrap` 默认 1000 次重抽样，`seed` 默认 2026。区间是逐项区间，不冒充同时置信区间。

种子派生口径：主 bootstrap 使用该比较的 `seed`；独立 Mann–Whitney 与配对 Wilcoxon 的 Hodges–Lehmann bootstrap 使用 `seed + 1`；多组两两比较第 z 对（从 0 起）的 bootstrap 使用 `seed + z + 1`。每个比较在 `summary.json` 中记录 `alpha`、`ci_level`、`seed_used` 与 `seed_note`。

方法口径、效应方向和限制见 [references/methods.md](references/methods.md)。若任务要求回归、重复测量、协变量调整、等效性检验或脚本未实现的估计量，在工作区另写匹配设计的代码；不得以相关分析替代调整回归，不得为获得显著结果更换方法。

## 5. 输出与解释

脚本生成：

- `plan.json`：解析后计划的原文快照，与 `environment.json` 的 `plan_sha256` 对应。
- `summary.json`：来源哈希、样本量对账、描述统计、诊断、检验、效应量、区间、离群行号、警告及逐分析状态；每个成功比较含 `alpha`、`ci_level`、`seed_used`、`seed_note`、`family`、`p_holm_family`（适用时）；若有图，含 `figure` 与 `figure_sha256`。
- `rows.csv`：来源行号、清洗值、`_raw_<字段>` 原始值、分析纳入状态和行级标记。
- `changes.jsonl`：缺失、转换失败、单位换算及重复排除记录。
- `environment.json`：Python、NumPy、SciPy、Matplotlib 版本，计划、输入与脚本哈希，`comparison_seeds` 与命令行。
- `figures/*.png`：真实渲染的分布或比较图，含字段、单位和有效样本量。

报告每项结论至少写研究对象、方向、原单位差值及区间、标准化或秩效应量及区间、检验统计量、自由度（适用时）、原始 p 值和族校正 p 值（适用时）、有效分母、区间水平与方法依据。配对分析另报告完整配对数、缺失受试者键行数、失配受试者数及一侧结局缺失受试者数。Wilcoxon 的 Hodges–Lehmann 位移表示配对差值的 Walsh 平均中位数，不是原始均值差；Kruskal 事后 Dunn 的原单位位移和区间是逐项未校正的描述性估计，不能替代 Dunn 的 Holm 校正 p 值，也不能在分布形状不同时解释为纯位置差。统计显著不等同实际重要；未显著不证明无差异；区间针对总体参数而非个体范围。观察性结果只作关联解释。

正态性和 Levene 结果属于诊断，不单独充当自动选检验的开关。均值目标与 Mann–Whitney 的分布/随机优势目标不得混写；Welch ANOVA 与 Kruskal–Wallis 也不得互换解释。

## 6. 脚本外分析与补充材料登记

回归、复杂 SQL、协变量调整或脚本未覆盖的检验，须在 `/app/work/supplementary/` 编写实际代码或 SQL，运行后把文件复制到 `/app/output/evidence/supplementary/`，并写 `/app/output/evidence/supplementary.json`：

```json
{
  "files": [
    {
      "path": "evidence/supplementary/join.sql",
      "sha256": "运行环境计算的 SHA-256",
      "purpose": "跨表匹配后的配对表导出",
      "command": "sqlite3 -readonly input.db < join.sql",
      "output": "evidence/supplementary/paired_rows.csv"
    }
  ]
}
```

`path` 相对 `/app/output`，必须与文件实际内容一致；不得登记未运行或不存在的结果。

## 7. 交付前审计

逐问检查缺失、异常、重复、统计假设、图表、代码运行和数据库字段七类证据；不适用时写明理由。核对报告数字与 `summary.json`、图与有效样本量、SQL 与导出表、所有变更与原始行号。

```bash
python "$S/scripts/audit_delivery.py" \
  /input/case.json /app/output/result.json /app/output
```

审计器检查常见契约结构（含 `properties/required`、`allOf` 与本地 `$ref`）、`status` 诚实性、`artifacts` 路径存在性、`evidence/plan.json` 与 `environment.plan_sha256` 是否一致、来源哈希、成功比较是否记录 `alpha`/`ci_level`/`seed_used`、图像存在性与 `figure_sha256` 是否一致，以及补充文件存在性与 SHA-256。它不验证统计学适当性，也不替代人工逐问核对。未完成时保留诚实的 `partial`；输入不可读或无任何有效分析时用 `failed`，并保留错误定位。不得虚构依赖版本、运行日志、评测分数或对照结果。

## 8. 运行环境、安装与维护

- 依赖：Python 3.10+，`numpy>=1.24`、`scipy>=1.10`；`matplotlib>=3.7` 可选，缺失时仅跳过图像并写入警告。安装见同目录 `requirements.txt`：

```bash
python -m pip install -r "$S/requirements.txt"
```

- 运行后先检查 `evidence/environment.json` 的实际版本；本技能不预置“已通过验证”的版本号。
- 首次使用可运行合成数据接口自测：`python "$S/scripts/self_test.py"`。该脚本只验证 `alpha` 传递、同种子复现、非法参数、目标—方法冲突、配对重复键（含缺失结局）、缺失受试者键、缺失结局受试者分类、Walsh 中位数和 Dunn 接口等合成断言；不读取正式案例，不构成稳定性或测评结果。
- 维护约定：方法口径以 `references/methods.md` 为准，计划字段以本文件第 4 节为准；两者变更须同步，不写入案例特定字段或答案；保留 `evidence/plan.json`、哈希和变更链以便复核。

## 9. 对照与复跑记录

需要比较基础 Agent 与加载本 Skill 的结果时，两组均按 `references/run_record_template.md` 逐次填写，保存原始输出与耗时、人工修改量和失败恢复记录。空白模板或事后文字描述不能替代实际运行证据。
