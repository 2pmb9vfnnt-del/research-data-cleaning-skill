---
name: statistical-analysis-audit
description: 对科研表格和数据库做可复核统计分析与结果解读。用于契约核对、观察身份与更正、缺失异常清洗、描述统计、独立或配对比较、效应量与置信区间、图表及限制说明。
---

# 先核实观察单位，再计算差异 · v6

## 调用与适用边界

处理 `/input/case.json`、`/input/task.md` 及实际附件，在 `/app/work` 生成并运行案例脚本，在 `/app/output` 交付 `result.json`、清洗表、图、代码、日志和环境记录。`output_contract` 是字段、类型和路径的最高依据；本说明与其冲突时以契约为准，无法满足的字段说明原因并标为受限。依赖与路径以 `environment/resources.yaml` 和实测环境为准。不得按数据集名称、领域标签或原论文惯例补造单位、分组、样本数或结果。

适用于具有明确观察单位的表格或数据库分析：描述统计、两组独立比较、配对比较、分组差异和关联分析。三组以上、列联表、生存、复杂抽样、聚类、纵向、因果推断和高维模型不在核心模块默认范围，可用环境中已核对接口的工具完成，但须按第 4 节记录方法、版本、假设和诊断，无法支持时只交付可核部分并说明未完成项。本 Skill 不负责实验设计、样本量估算或论文写作。

同目录：`cohort_guard.py` v2（观察身份、签收更正、配对核查）；`stats_guard.py` v6（核心统计、峰度、区间、校正和非中心 t 配对效应区间）；`test_guards.py`（合成回归）。核心模块仅依赖 Python 3.9+ 标准库。模块缺失或接口不符时停止相关计算，不以近似代码冒充。

## 1. 冻结契约、材料与字段口径

读取任务、`case.json`、输出约定、字典和附件，记录文件名、定位、编码、行列数、版本和 SHA-256，为每表建立来源索引（文件、工作表或页、主键、原行号）。同阶段冻结分析计划：总体、独立观察单位、观察键、组别来源、配对键、终点、纳排规则、目标估计量、对比方向、检验组、单双侧、α（未指定取双侧 0.05）、实际重要阈值及出处；计划不按最终结果改写。逐字段记录含义、类型、尺度、单位、缺失码、合法范围和依据；单位换算写公式；尺度未知时只报告原始尺度和不受尺度影响的量；含义或可比性不明时暂停相关比较。冲突并列保留定位，无依据不自行选择。

SQLite 只读打开，不因失败创建空库。先查 `sqlite_master`、`PRAGMA table_info`，再查 `typeof` 分布、NULL、键频次、连接基数和未匹配两侧；保存 SQL、绑定值、行数、计数和错误。按授权键核对快照与数据库，列出差异、精度容限和选源理由。两种载体不能直接拼成样本，查询失败不能当空表。

## 2. 确定生效观察和独立单位

观察 ID、受试者 ID、配对 ID 与可变标签分开。没有可靠身份依据时保留逐行来源并标记疑似重复，不按测量值折叠；只有设计或映射能证明单位独立后才推断。字段值相同不表示同一观察，受试者号不必然区分独立观察。

签收更正或重复导出调用 `cohort_guard.effective`，需提供观察键依据、原表、候选更正表、签收清单、未生效清单和已证实重复关系。`receipts`、`excluded` 必须无交叠覆盖全部候选更正；签收项按更正表零基索引绑定预期键元组和出处，重复项只能指向保留行。未决候选、同键冲突、重复链、孤立签收或最终组别未定均触发 `ValueError`；保留报错和来源，补证后重跑或隔离完整冲突集，不得捕错后沿用旧表。模块验证结构，不能鉴定凭据真伪，也不能发现未上传候选。

配对分析须由设计或受试者映射证明两端一一对应，不能按排序、等长或数值接近配对。调用 `cohort_guard.paired` 前把键转为不丢前导零的文本；它只列完整对和未完整清单，不自动均值、补零或把单端改成独立观察。多时点数据使用适配的重复测量方法。

## 3. 清洗、描述与图形

逐步保存规则、来源、处理前后值、受影响 ID、分母和数量变化。区分非法值、结构性缺失、未测、未知和真实零；分类、日期、数值、单位分别解析。每个变量、组和终点报告总数、有效 n、缺失数及比例；逐分析列纳入名单和排除原因，不整表静默删行。缺失比例高、组间不均衡或疑似非随机时，按合理上下界或情景复算；使用多重插补须记录模型、次数、种子、诊断和合并结果。完整案例偏差须说明，无法支持目标时降级。

领域不可能值先查源，未决值隔离。统计异常按领域界限或组内 `Q1−1.5×IQR`、`Q3+1.5×IQR` 标记，可用 `outlier_flags`；样本过小或 IQR 为零时改用有来源的领域界限并记录。合法极值在主分析保留，另报稳健摘要和去除标记后的敏感性结果，比较方向与幅度，不因异常直接删除。

总体和分组报告 n、均值、样本标准差（分母 n−1）、中位数、Q1/Q3、范围、偏度、峰度、分布形态和单位，使用 `describe`。分位数口径为排序后零基位置 `(n−1)p` 线性插值；偏度采用调整 Fisher–Pearson G1，n<3 或方差为零时为 `None`；峰度采用调整 Fisher 超额峰度 G2，n<4 或方差为零时为 `None`。峰形、多峰性和尾部形态结合直方图、ECDF、分位数和分组摘要判断，需要其他口径时记录公式。分类变量报告频数、明确分母和百分比。图形按问题选择：分布用直方图或 ECDF，小样本叠加原始点；组间比较用箱线图加点；配对资料按配对键连线或画差值；关联用散点图；类别比例图显示分母；缺失用缺失矩阵。保存绘图数据、代码、轴单位和误差条含义，检查图与表一致。

## 4. 选择方法与计算

先检查独立性、分布、影响点和样本量。按分析单位检查模型残差或配对差值，不检查混合总体。可报告 Shapiro–Wilk、Brown–Forsythe 等诊断统计量和 p，但须说明小样本低功效、大样本敏感；不得仅凭预检 p 值自动切换方法。方法选择依据是目标估计量、设计、假设和事先计划。

`stats_guard` 核心接口均使用双侧区间：

- `describe(values)`：有效 n、缺失数、均值、样本 SD、中位数、线性插值 Q1/Q3、范围、偏度、峰度和口径；n<3 或零方差时偏度为 `None`，n<4 或零方差时峰度为 `None`。
- `mean_ci(values, alpha=0.05)`：单组均值 t 区间；样本 SD 为零时拒绝。
- `welch(a, b, alpha=0.05)`：独立两组均值差 `a−b`，Welch–Satterthwaite 自由度、t、双侧 p 和同自由度 t 区间；每组 n≥2，零标准误报错。异方差下直接作为主分析，不因方差齐性预检显著与否更换。
- `paired_t(first, second, alpha=0.05)`：给定已对齐配对向量，计算 `second−first` 的均值、配对 t、均值差区间和 `dz`；`dz` 区间由非中心 t 反演（df=n−1，非中心参数 `dz√n`），返回 `dz_ci_low`、`dz_ci_high`、`dz_ci_method`、`dz_ci_confidence`，依赖配对差值近似正态。任一缺失的对被排除并计数；差值方差为零时报错。只有存在配对映射时使用。差值均值恰为 0 时，区间端点为 ±z_{1−α/2}/√n，可作为独立解析校验。
- `hedges_g(a, b, B=10000, seed=42, alpha=0.05)`：方向 `a−b`，合并组内标准差和精确小样本校正因子 J；区间为独立组内重抽的百分位 bootstrap，返回失败重抽数并拒绝失败比例超过 5% 的结果。小样本、偏态或大量并列值时只是近似区间。
- `adjust_p(pvals, method='holm')`：返回与输入同序的调整 p，支持 `holm`、`bh`。预定验证性比较用 Holm；探索性比较可用 BH 并说明依赖假设。同一结果已校正后不得重复校正。
- `outlier_flags(values)`：对齐的标记、边界和规则；不得把标记自动当删除依据。

`welch` 和 `paired_t` 返回 `p`、`p_underflow` 与 `p_method`。`p_underflow` 为真表示双精度下溢而非精确零，报告写 `p < 5e-324` 或改用高精度复核，不写 `p=0`。自由度超过 `1e14` 时 `p_method` 为 `normal_limit`，表示双精度下 t 分布与正态极限不可区分；仍保留方法标记。均值、方差、标准误、自由度、t、区间或效应量任一步不能表示为有限双精度值时，核心函数抛出 `ValueError`，不返回 `inf` 或 `NaN`。

核心模块之外的三组以上比较、分类列联表、生存、复杂抽样、聚类、纵向和高维模型不默认实现。若环境中有可用工具，调用前核对接口和版本，并保存记录：

```json
{"target":"...","design":"...","tool":"...","version":"...","function":"...","params":{},"assumptions":[],"diagnostics":{},"effect_size":{"name":"...","value":null,"ci":null,"method":"..."},"p_value":null,"n":null,"status":"complete|partial|blocked","reason":"..."}
```

三组以上先明确总体检验与事后比较族，报告匹配的总体效应量和校正后的成对区间，不把三组塞进两样本 t 检验。分类数据先报告列联表、期望频数和适用检验，再报告关联强度及区间；期望频数不足时改用精确方法或降级。假设不成立、工具不可用或单位不明时，只交付描述统计、图形和可确认部分，将 `status` 标为 `partial` 或 `blocked`，在 `exceptions` 写明 `blocked_methods`、原因和恢复条件；不得补造 p 值或效应量。秩检验、符号检验、回归和复杂模型使用环境工具时，明确目标（如 Mann–Whitney 通常检验随机优势而非单独中位数差）、统计量、自由度、效应量口径和区间方法，保存参数与版本。不得为得到显著性改变目标或更换方法。

## 5. 解释、验收与交付

先报告方向、估计值、单位、有效 n 和置信区间，再列方法、统计量、自由度、p、效应量和限制。统一获益方向后，对同量纲的预设实际重要阈值 δ：区间下界高于 δ 才支持超过阈值，上界低于 δ 才支持未达到阈值，跨越或触及阈值仍属不确定。无阈值时只报幅度，不把统计显著写成实际有效；不显著不等于等效；区间描述参数不确定性而非个体范围；观察性关联不作因果表述。

`result.json` 至少保留 `case_id` 和约定字段；无更明确结构时使用 `case_id,status,inputs,plan,rules,cleaning,descriptives,inference,effects,figures,evidence,uncertainty,exceptions,changes,reproducibility`，需要时增加 `blocked_methods`。状态使用 `complete/partial/blocked/failed`，分别说明缺失材料、证据不足和执行失败，并给出影响、待确认项和恢复步骤。严格 JSON，不写 `NaN`/`Infinity`；极小 p 按下溢规则处理。每个结论按“输入定位→规则→分析集→结果行”回链，保存原始值、规则表、脚本、日志、依赖版本、随机种子、命令和退出码。

### 逐案核对清单

平台三个固定案例逐案填写，不在 Skill 中预置结果。每案在 `work/checklist.md` 或等价表中至少保留以下行，并在 `reproducibility.checklist` 记录路径；若 `output_contract` 不允许额外字段，则将清单作为证据附件保存：

| 任务步骤 | 契约字段 | 证据路径 | 状态 | 异常/恢复 |
| --- | --- | --- | --- | --- |
| 输入与来源冻结 | `inputs` | 源文件快照、SHA-256、解析日志 | `complete/partial/blocked` | 缺文件或编码失败时记 `failed`，不补造 |
| 计划与字段口径 | `plan`、`rules` | 计划文件、字段字典、单位换算表 | `complete/partial` | 单位或分组不明时暂停相关比较 |
| 观察身份与清洗 | `cleaning` | `cohort_guard` 审计、规则表、纳入名单 | `complete/partial` | 未决更正或重复冲突写 `ValueError` 与恢复条件 |
| 描述统计与图形 | `descriptives`、`figures` | 统计表、绘图数据、图文件 | `complete/partial` | 图形与表不一致时禁止交付 |
| 推断、效应量与区间 | `inference`、`effects` | 函数参数、返回对象、诊断 | `complete/partial/blocked` | 假设不成立或超边界时写 `blocked_methods` |
| 结论与异常 | `uncertainty`、`exceptions` | 回链表、失败记录、人工确认项 | `complete/partial` | 不静默修改或掩盖异常 |
| 复现与日志 | `reproducibility` | 命令、退出码、版本、种子、日志 | `complete/partial` | 未复跑前不标完整 |

交付前独立重算关键数字，检查计数、方向、区间方法、单位和有效数字；复跑并打开输出文件核验。可编辑 Office、幻灯片或图解另附真实 PDF/PNG 预览。只有契约、证据、计算和输出均满足时才标为完成；只完成部分环节时尽早保存可复核部分并标明未完成范围，不以完整性为由补造缺失数值。

## 6. 维护、版本与更新

- 版本：Skill v6；`stats_guard.py` v6；`cohort_guard.py` v2；`test_guards.py` 与 v6 配套。
- 职责：方法维护者负责公式、边界、接口和测试；复核者发布前独立重跑合成测试与至少一个固定案例，核对 `result.json`、日志和报告数字。
- 更新：修改公式、清洗规则、输出字段或适用边界时，同步更新版本号、本说明、相关测试和 `SUBMISSION.md` 的局限说明。发布前运行 `python -m unittest -v test_guards.py`，再运行一个固定案例，确认无 `NaN`/`Infinity`、计数与方向一致、区间口径与报告一致，并记录变更、命令和退出码。
- 兼容：核心模块保持 Python 3.9+ 标准库；新增依赖写入环境说明和 `resources.yaml`，不得依赖作者个人路径或未说明的手工步骤。

## 7. 最小调用示例（合成数据，非正式案例）

```python
import json, sys
from pathlib import Path
sys.path.insert(0, '/skills/weekly-skill')
from cohort_guard import effective
from stats_guard import describe, welch, hedges_g

rows = [
    {"obs": "01", "lot": "A", "y": 4.0}, {"obs": "02", "lot": "A", "y": 5.0},
    {"obs": "03", "lot": "A", "y": 6.0}, {"obs": "04", "lot": "B", "y": 1.0},
    {"obs": "05", "lot": "B", "y": 2.0}, {"obs": "06", "lot": "B", "y": 30.0},
]
amend = [{"obs": "06", "lot": "B", "y": 3.0}]
eff, audit = effective(rows, amend, identity=("obs",), evidence="合成字典§1",
    group="lot", receipts=[(0, ("06",), "合成更正单#7")], excluded=[], duplicates=[])
groups = {"A": [], "B": []}
for row in eff:
    groups[row["lot"]].append(row["y"])
result = {
    "case_id": "synthetic-demo", "status": "complete",
    "inputs": [{"file": "inline-synthetic", "rows": len(rows)}],
    "plan": {"unit": "obs", "group": "lot", "endpoint": "y", "direction": "A-B", "alpha": 0.05},
    "rules": [{"id": "receipt#7", "action": "06.y: 30.0 -> 3.0"}],
    "cleaning": {"audit": audit, "group_n": {g: len(v) for g, v in groups.items()}},
    "descriptives": {g: describe(v) for g, v in groups.items()},
    "inference": welch(groups["A"], groups["B"]),
    "effects": hedges_g(groups["A"], groups["B"], B=500, seed=42),
    "figures": [], "evidence": {"code": "stats_guard.py v6", "seed": 42},
    "uncertainty": ["合成小样本；bootstrap 区间为近似"],
    "exceptions": [], "changes": ["合成演示，不是正式案例结果"],
    "reproducibility": {"python": "3.9+", "deps": "stdlib", "command": "python synthetic_demo.py"},
}
out_path = Path('/app/output/result.json')
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(
    json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2),
    encoding='utf-8')
print(f'wrote {out_path}')
```

示意输出（合成数据，节选，非正式结果；完整字段由函数返回）：

```json
{"case_id":"synthetic-demo","status":"complete",
 "descriptives":{"A":{"n":3,"mean":5.0,"sd":1.0},"B":{"n":3,"mean":2.0,"sd":1.0}},
 "inference":{"estimate":3.0,"df":4.0,"t":3.6742,"p":0.0213,"ci_low":0.7330,"ci_high":5.2670,"p_underflow":false},
 "effects":{"estimate":2.3937,"method":"exact-J Hedges g; percentile bootstrap"}}
```

契约受限示例（合成，非正式结果）：输出约定要求生存分析字段而核心模块未覆盖时，不补造数值。

```python
limited = {
    "case_id": "synthetic-demo", "status": "partial",
    "completed": ["descriptives", "welch", "hedges_g"],
    "blocked_methods": [{"field": "survival_hr", "reason": "核心模块未实现生存模型",
                         "needed": "确认环境工具、版本和前提假设"}],
    "exceptions": [{"type": "contract_gap", "impact": "无法满足 survival_hr",
                    "recovery": "工具可用后补算，或由委托方确认降级范围"}],
    "uncertainty": ["未完成字段不作数值推断"],
}
```

示例只说明接口、文件写出和调用顺序，不表示任何官方案例结果，也不证明统计假设成立。
