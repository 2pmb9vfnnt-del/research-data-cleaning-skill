---
name: scientific-table-cleanroom
description: 按数据字典、工单和逐指标/逐列 QC 规则对科研汇总表做可复核清洗：修复编码/分隔符等存储故障，识别并处理重复记录，依据显式单位因子换算，标记缺失与越界，生成字段级质量报告、工单追踪与一致性校验。用于需要保留原始值、禁止填造缺失、并交付可复跑日志的 CSV/TSV 表格任务；不用于统计建模、总体推断或从原始实验数据重新计算汇总值。
---

# 科研汇总表无损清洗与复核

## 定位

把“脏表”变成可复核的干净表，同时保留原始值、逐字段改动、问题标记、规则计划、工单追踪和哈希证据。默认策略是**不填补、不猜值、不改写源文件**。所有清洗动作必须能追溯到 `task.md`、`case.json`、数据字典、逐指标 QC 规则或明确工单。

固定案例的实际文件是事实依据。若领域标签、文件名或历史描述与实际文件不一致，以实际文件和工单为准，并把差异写入计划的 `uncertainties`。不要寻找或假定存在 `quality-gold.md`；缺失的隐藏溯源不是可用输入。

## 适用与不适用

适用：

- 科研汇总表/汇总转录表的缺失值、异常值、重复记录、单位与日期格式、编码与分隔符故障。
- 需要生成字段级质量报告、检查报告数字与结果表一致、按记录复跑。
- CSV、TSV、TXT 等分隔文本；表结构、主键、单位因子和 QC 边界可由字典/工单明确给出。
- 长表（`metric_column` + `metric_rules`）或宽表按列配置（`column_rules`）。

不适用或必须停下：

- 从原始实验数据重新计算汇总值、总体推断、统计建模或假设检验。
- 没有字段语义、单位规则或主键依据却要求“自动修好”。
- 二进制表格、PDF 或 Office 文件。先用实际读取工具核对内容并按原始值导出为分隔文本，记录导出命令和来源；不要凭文件名补造表内容。
- 用户只要求普通翻译、论文写作或图表美化。

## 证据优先级与硬约束

1. `case.json` 的 `output_contract` 和 `task.md` 明确要求优先；其次是数据字典、逐指标 QC 规则、清洗工单；最后才是本 Skill 默认值。
2. 冲突时采用更严格、更保留原始信息的处理，并把冲突写入 `uncertainties`，不要静默选一个。
3. **不填补缺失值**。不能按均值、中位数、零、前值或模型生成值填表；空值保持为空，用 `flags.jsonl` 区分原因。
4. **不推断总体统计**。不因一个值看起来异常就删除或盖帽；只有工单明确的物理边界或 QC 规则可以标记/隔离。
5. `/input` 只读。工作文件写 `/app/work`，交付物写 `/app/output`。
6. 任何改变值的动作必须同时写入 `changes.jsonl`；任何未解决或需要人确认的情况必须写入 `uncertainties` 或 `flags.jsonl`。
7. 报告必须由结果表同一份汇总对象生成；不要手改报告数字。`verify` 会重算源快照、输入哈希、输出字段缺失、合同字段、状态与计数。

## 工作流

### 1. 冻结输入并盘点

先读 `/input/case.json`、`/input/task.md`、数据字典、逐指标 QC 规则和清洗工单，确认：

- `case_id`、`output_contract` 要求哪些结果字段、嵌套和文件；
- 哪些表需要清洗、主键是什么、单位/数值列是什么；
- 缺失码（空串、`ND`、`-999` 等）分别代表什么语义；
- 哪些动作是允许的（只标记、置空、隔离），哪些禁止（均值填补、推断总体统计）。

运行只读盘点：

```bash
python /skills/weekly-skill/scripts/casekit.py probe \
  --input /input --output /app/work/inventory.json
```

`probe` 给出的编码和分隔符只是候选提示，不是结论。必须对照文件头、数据字典和实际值确认；不确定时在计划中明确记录，不要把候选当事实。

### 2. 写清洗计划

在 `/app/work/cleaning_plan.json` 写显式规则；可复制 `assets/plan.example.json`，但必须替换为实际表、列名和规则。`columns`、`metric_column`、`key`、`sort_by` 使用输入表头；表头先做 Unicode NFC 和首尾空白清理，配置键使用清理后的表头名。

计划顶层：

- `case_id`：必须与 `case.json` 一致。
- `tables`：每张表一项。
- `trace`：工单/任务要求到规则、产物和合同字段的逐项追踪。每项至少含 `requirement`，建议含 `source`、`rules`、`outputs`、`contract`。`outputs` 是相对输出目录的文件路径；`contract` 是 `result.json` 中的点路径。
- `downstream`：统计、图表、数据库查询的证据基础。可含 `statistics`、`charts`、`database` 三节，每节给出 `basis`（清洗表路径）、`assumptions`、`record_columns`；数据库查询给出 `used`、`query_evidence`。`query_evidence` 是实际查询结果/日志文件路径，不允许虚构。
- `uncertainties`、`assumptions`、`rule_sources`。

每张表：

- `input`、`output`：相对 `--input-root` 和 `--output` 的路径；输出词干必须唯一。
- `encoding`：显式编码（如 `utf-8-sig`、`gb18030`、`cp1252`）。`auto` 只接受 BOM 或严格可解码的 UTF-8；否则报错。
- `mojibake_repair`：可选，形如 `{"encode":"latin-1","decode":"utf-8"}`；必须由 `probe` 和实际表头验证，且脚本检查往返一致。修复前的原始单元格文本会进入 `changes.jsonl` 的 `raw`；若修复文本与原始文本不同，另记 `repaired`。
- `delimiter`、`quotechar`：默认逗号和双引号。
- `columns`：按输入表头配置 `rename`、`trim`、`normalize`、`casefold`、`alias`、`codes`、`date`、`numeric`。
- `defaults`：表级默认值；`trim` 默认 `true`。
- `key`：真实主键列列表；没有主键写 `[]` 并把 `dedupe` 设为 `none`，在 `uncertainties` 说明。
- `dedupe`：`exact`（默认）或 `none`。`exact` 只合并归一化后键和全部字段完全相同的记录；同键但值不同的记录必须保留并标记 `key_conflict`。
- `metric_column`、`metric_rules`：长表逐指标规则。每个指标给 `value_column`、`unit_column`、`canonical_unit`、`factors`、`missing_codes`、`min`、`max`、`inclusive_min`、`inclusive_max`、`quantize`、`on_qc_fail`。
- `column_rules`：宽表按列 QC。键是数值列名，值支持 `unit_column`、`canonical_unit`、`factors`、`factor`、`missing_codes`、`min`、`max`、`inclusive_min`、`inclusive_max`、`quantize`、`on_qc_fail`。
- `sort_by`、`drop_columns`、`drop_reason`：可选。`drop_columns` 记录的列名进入 `summary.tables[*].dropped_columns`；删除列若在删除前发生值变化，仍会在 `changes.jsonl` 记录并把 `output_field` 置为 `null`。
- `metric_rules`/`column_rules` 管辖的数值列不要再配置 `columns.*.numeric`；小数位、千分位和舍入位数写在规则内，避免二次解析丢失缺失码语义。

列级配置含义：

- `codes`：原值到语义标记的映射，例如 `{"": "missing_source", "-999": "invalid_qc", "ND": "not_detected"}`。映射后单元格为空，语义写入 `flags.jsonl`。不要把“未检测”或“低于检出限”映射为 0。
- `date`：显式格式，例如 `{"format": "%d/%m/%Y", "output": "%Y-%m-%d"}`。不自动判断日/月顺序；格式不符标记 `invalid_date` 并置空。
- `numeric`：`decimal`、`thousands`、`quantize`。默认小数点为 `.`，不把逗号自动当千分位；有歧义时不解析并标记 `invalid_number`。若声明 `thousands`，整数部分必须满足首组 1–3 位、其后每组 3 位且首组不得以 0 开头；畸形分组（如 `1,23`、`1234,567`、`12,34,567`）整值拒绝。`quantize` 是规则显式要求的输出位数，舍入为 `ROUND_HALF_UP`，舍入前列值保留在 `changes.jsonl`。
- `factors`：允许的单位到标准单位的精确因子，用字符串保存；未知单位不换算，保留原值并标记 `unit_unknown`；空单位标记 `unit_missing`。
- `on_qc_fail`：默认 `flag`；只有工单明确允许时才可用 `nullify` 或 `quarantine`。`flag` 不删除原值。

### 3. 执行清洗

```bash
python /skills/weekly-skill/scripts/casekit.py clean \
  --plan /app/work/cleaning_plan.json \
  --input-root /input \
  --output /app/output
```

脚本只写 `/app/output`，会把每张源表原样快照到 `evidence/source/`，并把计划原文复制为 `evidence/cleaning_plan.json`。检查 `summary.json` 的 `status`、`needs_review`、`tables[*].review` 和 `flags.jsonl`。发现 `key_conflict`、`unmapped_metric`、`unit_unknown`、`invalid_number`、`out_of_range`、`missing_key` 时，先回查工单/字典；不能用新规则悄悄覆盖，必须更新计划并重跑或写入 `uncertainties`。

### 4. 形成结果

把实际提供给任务的文本材料（`case.json`、`task.md`、字典、工单）原样复制到 `/app/output/evidence/inputs/`，不要修改内容，不要复制不存在的答案文件。

按 `case.json`/`task.md` 的 `output_contract` 生成 `/app/output/result.json`。至少保留：

- 与 `case.json` 一致的 `case_id`；
- 实际运行状态（完整、部分完成、受阻）及失败原因；
- `counts` 对象，数值必须引自 `summary.json`；
- `outputs`：`clean` 表、`summary.json`、`report.md`、`changes.jsonl`、`flags.jsonl`、`quarantine.csv` 的路径；
- 规则来源、原始快照、运行日志和哈希；
- 不确定性、人工确认项、限制和未完成项。

如果 `output_contract` 使用特定字段名或嵌套，保留原字段名，不要把本 Skill 的示例结构强行套上去。`result.json` 中的计数和状态必须引自 `summary.json`，不要手写与结果表不一致的数字。`verify` 会递归提取 `output_contract` 中的必需字段路径（含 `result_fields`、`required`、`fields`、`properties` 及嵌套对象），要求 `result.json` 实际给出且不为 `null`；若合同把 `outputs` 写成映射，`result.json` 的 `outputs` 也需保留对应键和存在的文件路径。

统计、图表和数据库证据边界：本 Skill 只交付清洗表、字段级质量报告和下游证据基础；若任务明确要求统计量、图表数据或数据库查询结果，必须另外在 `/app/output/analysis/` 保存输入表哈希、分析代码/查询文本、参数、输出文件和假设，不得把未运行的分析写成结果。没有数据库连接或查询工具时，明确写 `database.used=false` 或未完成原因。

### 5. 复跑与一致性校验

```bash
python /skills/weekly-skill/scripts/casekit.py verify \
  --output /app/output \
  --case /input/case.json \
  --result /app/output/result.json \
  --input-root /input
```

`verify` 检查并重算：各证据文件的 SHA-256；每张表源快照与输入哈希是否一致；输出表存在、行数、字段缺失数和缺失率；`flags.jsonl`、`changes.jsonl`、`quarantine.csv` 的计数；`summary.json` 的表数、行数、标记总数；`result.json` 的 `case_id`、状态是否与摘要一致、`counts` 是否等于摘要计数、合同必需字段是否齐全且非空、结果中声明的输出文件是否存在、`trace` 产物与合同字段是否存在、`downstream.basis` 与数据库查询证据文件是否存在。若失败，先修复产品或计划再重跑，不要删除失败记录。安装路径不是 `/skills/weekly-skill` 时，替换命令中的脚本路径。

### 6. 交付前自查与最小示例复跑

```bash
python /skills/weekly-skill/scripts/casekit.py selftest \
  --assets /skills/weekly-skill/assets
```

自查：

- 是否读了实际文件，而不是按文件名为所有列补造规则；
- 是否保留原始快照和逐字段改动；乱码修复前原值是否进入 `raw`；
- 是否把缺失、未检测、低于检出限、无效 QC 值区分开；
- 是否只对工单允许的字段做单位换算，并保留原单位/因子记录；
- 千分位、小数点和日期格式是否来自显式配置，畸形数值是否被标记而不是硬解析；
- 是否对同键冲突保留双方并标记，而不是任意挑一条；
- 是否没有均值填补、没有总体推断、没有未记录的删除；
- `trace` 是否覆盖工单要求到规则、产物和合同字段；
- `verify` 是否通过；失败时是否如实写入 `limitations` 和 `status`。

## 调用示例（示例不是正式结果）

`assets/plan.example.json`、`assets/tables/example.csv`、`assets/case.example.json` 与 `assets/expected.example.json` 共同构成最小可复跑示例。`expected.example.json` 是人为标注的**示意输出**，不是任何固定案例的答案。

```bash
python /skills/weekly-skill/scripts/casekit.py probe \
  --input /skills/weekly-skill/assets --output /app/work/inventory.json

python /skills/weekly-skill/scripts/casekit.py clean \
  --plan /skills/weekly-skill/assets/plan.example.json \
  --input-root /skills/weekly-skill/assets \
  --output /app/work/example_out

python /skills/weekly-skill/scripts/casekit.py verify \
  --output /app/work/example_out \
  --case /skills/weekly-skill/assets/case.example.json \
  --result /skills/weekly-skill/assets/expected.example.json \
  --input-root /skills/weekly-skill/assets
```

示意输出（由示例计划生成；示例中的 `A`/`a` 归一后同键但值不同，故保留两条并标记冲突）：

```json
{
  "case_id": "EXAMPLE-NOT-A-REAL-CASE",
  "status": "ok",
  "counts": {
    "tables": 1,
    "rows_in": 4,
    "rows_out": 4,
    "quarantined": 0,
    "changes": 7,
    "flags": 6
  }
}
```

该示例的 7 项改动为：第1行 `series_id` 大小写、`value` 单位换算、`unit`；第3行 `series_id`、`value` 由 `ND` 置空、`quality_note` 由 `ND` 置空；第4行 `series_id` 大小写。第2行无改动。

## 异常处理

| 情况 | 动作 |
|---|---|
| 零字节或完全无表头 | 整表报 `error`，不生成猜测后的表；其他表继续处理。 |
| 只有表头、无数据行 | 输出空表并标记 `empty_input`，状态置为 `empty`，整体为部分完成；不要补行。 |
| 整列为空或全为缺失码 | 保留空列，报告 100% 缺失及原因标记；不要填均值或 0。 |
| 编码候选互相冲突或 `auto` 不能严格解码 | 整表报错，记录候选和原因，不生成猜测后的表。 |
| 表头重复、空表头、字段数不匹配 | 重复/空表头整表报错；单行字段数不匹配则隔离该行并标记 `field_count`。 |
| 主键为空或同键值冲突 | 分别标记 `missing_key`、`key_conflict`；同键冲突保留全部候选，不任意选一条。 |
| 单位未知或单位缺失 | 保留原值和原单位，标记 `unit_unknown`/`unit_missing`；不换算、不按边界判定。 |
| 数值不可解析、千分位畸形或日期格式不符 | 标记 `invalid_number`/`invalid_date`，按规则置空，写入改动日志。 |
| 越界值 | 默认保留并标记 `out_of_range`；只有工单明确时才 `nullify` 或 `quarantine`。 |
| 文件损坏、权限不足、输出不可写 | 记录具体错误，已成功的表保持可用，整体状态为部分完成或失败；不要覆盖 `/input`。 |
| 缺少字典、工单或 `output_contract` | 不得自行补造规则；把阻塞点写入 `uncertainties`/`limitations`，只交付已验证部分。 |

## 产物

- `clean/<表>.csv`：清洗后的表，保持输出字段；空白表示未检测或缺失，需结合标记解释。
- `summary.json`：机器可读的表级、字段级、标记、计数、追踪和下游证据摘要。
- `report.md`：由 `summary.json` 生成的字段级质量报告。
- `changes.jsonl`：逐记录、逐字段的 `raw`/`clean`/`reason`；乱码修复时保留修复前原值与修复后值。
- `flags.jsonl`：缺失码、范围、单位、日期、主键冲突等标记。
- `quarantine.csv`：隔离记录及原始行 JSON。
- `evidence/source/`、`evidence/cleaning_plan.json`：原始快照与规则计划。
- `manifest.json`：输入/输出/计划/报告的 SHA-256。
- `verification.json`：`verify` 的检查结果。

## 版本与依赖

- 引擎：`casekit.py 1.2.0`。
- 依赖：Python 3 标准库；默认使用 `csv`、`decimal`、`unicodedata` 和 `hashlib`。
- 借鉴说明：代码为独立实现，未复制上游或参赛者代码；字段语义和 QC 边界来自任务输入，不内置案例规则。
- 维护：修改规则格式或校验逻辑时同步更新 `VERSION`、本文件、`assets/plan.example.json` 和 `SUBMISSION.md`。
