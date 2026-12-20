# Ledger 1.0 | 完整最小调用

本包为自编脚本和合成材料。Python 3.9+，仅标准库，不联网，不安装依赖。路径相对包根，或用绝对路径从其他目录运行。以文本读取数据，别让电子表格自动执行公式或改写编号。

```sh
python3 example/demo.py ./example-out
python3 example-out/batch/ledger.py check ./example-out/batch
# 单独复跑同一输入（换一个不存在的目录）
python3 ledger.py example/source.csv example/plan.json ./other-out
```

`example/order.md` 是字典兼工单，`example/case.json` 为**示例**契约。demo 会在新目录产生 `result.json` 和 `batch/` 实物。**示例输出节选，非平台结果**：

```text
review
verified review
arm,metric,audit_id,clean_value,clean_unit,qc
A,mass,1,1.000,g,ok
A,shift,3,-9,mm,ok
B,mass,4,,g,missing
```

示例共 15 条；emit 12、merge 1、hold 2；原缺失 3/15，结果空值 6/12（另有无效 1、不可判 2）；标记 1 保留。review_ids 是 7、8、9、14、15。逐条见账本而非靠状态词猜。`result.py` 独立使用见 SKILL，示例 demo 不是通用契约转换器。

## 把新工单编译为 plan.json

先复制示例配置到工作区，按实际字典重建，JSON 不写注释或重复键。脚本不理解工单自然语言。所有读数、因子、界值、别名、键和单位均用字符串。

|参数|含义|
|---|---|
|source, basis|输入标识与工单/规则定位。可用对象列出每个动作对应的条款；不会自动验证出处。|
|encoding, sep|可选，默认 utf-8-sig 和逗号；TSV 用 `"\t"`。首行为唯一非空列名，双引号包字段，所有记录等宽。|
|key, metric, value, unit|原列名；key 是有序数组，必须含 metric，不含 value/unit。键不可用保留输出列名。每行一个业务数值。|
|archive|其他列须逐一列在此数组；只进原始账本，不参与判断。只适合来源定位等非实质属性；若有实质属性须先决定如何比较与交付。|
|trim, aliases, key_missing|可选。trim 是允许去两端空白的列名数组；aliases 仅键列的一步精确映射如 `{"arm":{"ctrl":"CTRL"}}`；key_missing 如 `{"arm":["NA"]}`。先 trim 再映射再识别缺键；空白键必隔离。缺失编码不要当别名。|
|duplicates|`collapse_equal` 仅当同键全为有值、换算后十进制数值与 QC 状态一致时按输入顺序留首；否则整组隔离。`hold` 所有重键隔离，`keep` 全保留且非等组待查。仅按明确要求选择。|
|metrics|以规范指标串为键；每项含 basis（逐指标出处）、target（目标单位）、units（允许单位→正乘数，如 `{"µg":"0.001","mg":"1"}` 到 mg；**不是自动量纲推理**）。空单位只有字典明示时才映射空串。|
|missing|每指标必填，原始 token → 语义类别；确认无缺失码才用 `{}`；空值须显式列 `""`，否则视为无法解析。`ND` 与限下等须按各自语义记，不概括成零。|
|repair, translate|可选，原串→合法数字串的精确格式修复优先，否则按单字符表一次替换，如 `{"−":"-","２":"2"}`。只允许工单/来源证实的等价形式，不作内容纠错。两者都在 missing 判断后执行；转换恰好撞上缺失码时待审。若不同字形都是缺失码，逐一列入 missing。|
|min, max, outside|上下界可分别省略，按目标单位、含端点；设界必须明确越界 `flag` 保值待查或 `invalid` 留空。不同区间动作、跨列约束、非乘法变换需改代码。|

**适用边界**：内存内小中型长表，默认 Python csv 字段大小限制，点十进制/科学计数（最多 200 字符、Decimal 指数绝对值 ≤500），拒绝无穷与非数。无自动舍入，保留精度证据看原串，乘积显示位数不代表新增有效位。相同数字不一定代表可合并（如精度、表注不同）；不满足判等前提勿用 collapse_equal。不同规则版本可用不同规范指标或拆批，跨批重键另查。日期、文本、ID 不作数值转换。无效/缺失的单行仍输出空读数；不符合要求时另作带桥接表的投影。

## 查账与维护

- `source.bin` 为传入文件逐字节快照，`plan.json`、`ledger.py` 为实际执行版本，`run.json` 记 Python、状态、复跑命令及 SHA-256。进入批目录按 replay 可复跑。适配前资料另存；发布结果后勿改批内文件。
- `audit.jsonl` 一行一条输入，id 从 1 开始，lines 是含表头的物理行闭区间，raw 保留解码后的全字段，key/metric 是规范值。events 为 `[列名,规则码,细节]`，结合 plan.basis 和 metrics[metric].basis 追溯；convert 记录因子，candidate 是目标数值（可被 QC 拒绝），value 是 QC 后可用值，unit 表示目标而非原单位已确认。review 为待查原因。duplicate=equal/conflict/incomplete 分别指全有值一致、至少两种有效签名、其余不全；unkeyed 不参加比较。group 为首成员 ID，不代表必已采纳；merge 指向该代表，hold 仅在账本保留，emit 以 audit_id 关联 `clean.csv`。每个合并成员仍可回到原值。
- `quality.json` 的 overall 与 metrics 共用一套口径。input 按输入记录，states 与 routes 各自互斥完备；fields 含每列原始空白数 raw_blank、各类事件次数和触发事件的去重记录数 rows。重复单列 duplicate_groups 与 duplicate_members；affected_rows 为触发事件或非 single 的并集。review_ids 是待裁决/复查子集，不等于所有异常。missing_fraction 仅指已识别的值缺失；output_blank_fraction 从落盘表重算；两者均是 `[分子,分母]`，分母 0 不算比率。未出现的计数键为 0，未配置的语义检查不表示通过。展开数据按原始行与格另报，不能把长表行率冒充原表行率。
- `check` 重新解析快照与规则、核每条账本、按顺序逐字段比较清洗表、重算质量报告和校验散列；不能检出错误的业务前提。`processed` 仅无待审，不保证非空；`review` 查 review_ids，`empty` 检查是否取错表。缺输入 `missing_material`，错列、损坏、解码错误等 `failed`，非零退出；目录已存在或不可写可能只有 stderr，记录错误并换新可写目录，不消费残片。不要覆盖上一次成功结果。
- 修改规则后保留新版本与差异说明；至少复跑示例，按原始键比较变化的组、状态、转换因子与空值分母，再查工单。若按新规则合法改变示例预期，同时更新说明和反例。
