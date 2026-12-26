# 三重复配对复核规程

## 目的与边界

用于比较同一固定案例下“不加载 Skill（baseline）”与“加载 paper-evidence-deck（skill）”的交付结果。规程只定义如何配对、记录和复算日志中已有的字段；不定义隐藏测例，不生成基础 Agent 答案，不替代平台固定白板和评审质量评分。

## 固定条件与重复

- 同一案例输入、同一原始模板或起始演示文件、同一页数约束、同一受众与时长、同一 PDF/Office/渲染工具版本。
- 每个条件独立运行 3 次，`repetition` 取 1、2、3；每次使用新的工作目录与输出目录。
- 按 repetition 配对：baseline#1 对 skill#1，依此类推。平台另行暂停的实际服务失败不混入有效重复，恢复后记录新运行。
- 人工修改页数指首次机器交付后为达到可汇报状态而实际修改的页面；记录页码列表与数量，不估算。
- 同页数约束不等于每次实际页数相同：`exact` 模式要求实际页数等于目标且两条件相等；`max` 模式允许两条件实际页数不同，但都不得超过上限。

## 模板哈希口径

- `input_template_sha256`：原始输入模板或原始起始演示文件的 SHA-256，用于配对比较；同一原始输入的 baseline 与 skill 必须一致。
- `template_sha256`：实际传给 `build` 的模板或清理副本（例如 `starting_deck.clean.pptx`）的 SHA-256，用于渲染、审计和门禁核验；改造起始文件时可与 `input_template_sha256` 不同。
- 未改造起始文件时，两个字段可相同。技能条件不得用清理副本哈希替代原始输入哈希参与配对；缺失输入哈希时配对脚本可回退使用 `template_sha256`，但改造起始文件时应显式填写。
- `render_record.json` 的 `template_sha256` 必须等于实际构建源（即 `metrics.json` 的 `template_sha256`），不得与原始输入哈希混用。

## 运行目录与日志

每个运行目录至少保留：`metrics.json`；技能条件必须另保留 `result.json`、`deck_plan.json`、`evidence_ledger.json`、`audit_report.json`、`render_record.json`、`talk.pptx`、`talk.pdf` 与 `previews/*.png`。缺少任一原生日志、证据账本、演示文件、导出 PDF 或逐页预览，`pairing.py` 即判 `ok=false`；技能条件不得仅凭 `metrics.json` 或以回退字段替代原生报告。预览 PNG 数量必须等于该次运行的 `page_count`。baseline 若由平台生成不同格式的日志，由记录方按其原生字段填写 `metrics.json`，同时保留平台原始日志；不得改写或补造未观察字段。运行目录不存在时记 `ok=false`，不崩溃、不补造指标。

`metrics.json` 字段：

```json
{
  "condition": "baseline 或 skill",
  "repetition": 1,
  "case_id": "demo-not-eval",
  "wall_time_sec": 123.4,
  "manual_edit_count": 1,
  "manual_edit_pages": [3],
  "page_count": 8,
  "slide_constraint": {"mode": "exact", "count": 8},
  "input_template_sha256": "<原始模板/起始 deck 的 64 位十六进制>",
  "template_sha256": "<实际构建源的 64 位十六进制>",
  "software": {"renderer": "实际工具名", "version": "实际版本", "office_version": "实际版本"},
  "status": "complete",
  "notes": "仅记录实际观察值"
}
```

`wall_time_sec` 是从任务开始到写出最终结果的墙钟秒数；`manual_edit_count` 是人工修改页数，必须等于 `manual_edit_pages` 的页码数量。`status` 须与该次运行最终结果一致。数值仅为字段示意，不得作为实测。`software` 三项不得填 `unknown`。

可选回退字段（仅在缺少对应原生报告时填写，并保留原生日志）：`audit_ok`、`completion_blockers`、`fact_checks_total`、`fact_checks_verified`。技能条件不得依赖这些回退字段替代原生日志。

## 配对清单与复算

清单示例（虚构）：

```json
{
  "comparison_id": "demo-not-eval",
  "runs": [
    {"condition": "baseline", "repetition": 1, "dir": "/runs/baseline-1"},
    {"condition": "baseline", "repetition": 2, "dir": "/runs/baseline-2"},
    {"condition": "baseline", "repetition": 3, "dir": "/runs/baseline-3"},
    {"condition": "skill", "repetition": 1, "dir": "/runs/skill-1"},
    {"condition": "skill", "repetition": 2, "dir": "/runs/skill-2"},
    {"condition": "skill", "repetition": 3, "dir": "/runs/skill-3"}
  ]
}
```

运行：

```bash
python3 scripts/pairing.py --manifest /app/work/pair_manifest.json --out /app/work/paired_report.json
```

脚本检查：两条件各 3 个唯一重复；每对 `case_id`、`slide_constraint`、原始输入模板哈希、`software` 一致且有效；原始输入哈希优先取 `input_template_sha256`，缺失时回退 `template_sha256`；`template_sha256` 与实际构建源一致并可由 `render_record.json` 复核。技能目录缺少 `result.json`、`audit_report.json`、`render_record.json`、`deck_plan.json`、`evidence_ledger.json`、`talk.pptx`、`talk.pdf` 或 `previews/*.png` 即无效；预览数量须等于 `page_count`。`exact` 模式要求实际页数等于目标且两条件相等，`max` 模式要求两条件实际页数均不超过上限而不强求彼此相等；`metrics.json` 中条件、重复、页码与结果记录一致；`result.json`、`audit_report.json`、`render_record.json` 存在时核对 PPTX/PDF/计划/账本哈希链。输出逐对原始字段、差值、分条件均值/中位数与 `invalid_reasons`；任一结构或配对问题使 `ok=false` 并返回非零。

## 质量与白板

脚本从原生日志输出 `status`、`audit_ok`、`notes_gate_ok`、`hash_chain_ok`、`fact_checks_verified/total`、`completion_blockers` 等可复核字段，并标记 `quality_recomputable`；baseline 缺原生报告时该标记为 false，不据此推断质量。科学正确性、主线清晰度、版面合规等质量判断须由平台固定白板或评审按相同案例与 repetition 配对评分，另行合并；本 Skill 不预填白板分数，不把日志通过等同于科学质量通过。

## 验收与限制

验收条件：`paired_report.json` 的 `ok=true`，两条件各 3 次，逐对条件一致，耗时与人工修改页数均可由原始 `metrics.json` 重算；技能条件原生日志与交付件齐全且质量字段可复算，缺失的 baseline 字段被明确列出而非补造。缺指标、缺重复、版本不一致、哈希链断裂、skill 原生日志或交付件缺失、预览不足、运行目录缺失或模板/约束不一致时，必须报告原因并停止比较，不得修改日志使其通过。
