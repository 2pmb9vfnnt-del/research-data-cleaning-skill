---
name: series-figure-asset-style
description: "面向科研系列图的素材复用与风格统一：生图前建立输入清单、对象需求、科学内容基线和逐图交付矩阵，按 object_key 绑定唯一规范素材或矢量几何与角色令牌；对账后由审计、附加校验和最终门禁核验双报告时效、生成记录摘要、数值多重计数、产物根目录、路径边界和完成状态。适用于新增、替换或统一既有系列图；不用于创造输入未给出的科学内容，也不用于没有系列复用要求的单图美化。"
---

# 系列图素材与风格统一

## 适用与边界

- 输入提供已有、待新增或待替换的图稿，以及对象含义、素材、数量、参考样式和保留要求。
- 任务要求实际生成系列图，并留下可复用的素材映射和样式配置。
- 首次使用时读取当前生图或渲染工具的实际参数与文件返回约定，不假定固定工具名。
- 不补充输入未给出的科学结论、数据、节点、连接关系或缺失对象；不把可用素材自动当成必需素材；不用相似图形替代缺失的指定素材。

## 输入与输出

必读 `/input/case.json`、`/input/task.md`、图稿、对象说明、素材和参考图。文件名只用于定位，不能据此推断身份或科学含义。

默认输出位于 `/app/output/`：图稿 SVG（案例要求时附 PNG）、`style.json`、`asset_map.json`、`result.json`、`case_reconciliation.json`、`series_audit_raw.json`、合并后的 `series_audit.json` 和最终门禁报告。计划中的 `output_root` 必须等于案例指定的输出根；案例未指定时为 `/app/output`。

## 执行流程

### 1. 建立清单、需求与逐图交付矩阵

写 `/app/work/series_plan.json`，包含当前 `case_id`、`output_contract`、`output_root`、`input_inventory` 和 `delivery_matrix`。清单必须列出扫描根下全部实际文件，并逐图记录来源和操作，逐对象记录 `(figure_id, object_key)`、`asset_id`、`count`、`usage`、来源依据。输入素材放入 `assets`，生图产生的资产只放入 `generated_assets`，不得互相混写或写成输入文件。

`delivery_matrix` 逐图登记交付文件名、格式和 PNG 义务：每图至少一条 `format: "svg"` 且 `required: true` 的记录；案例要求 PNG 时增加 `format: "png"`、`required: true` 的记录；`filename` 必须是纯文件名，`path` 必须与 `figures[].svg` 或 `figures[].png` 指向同一文件。字段和示例见 `references/delivery-matrix.md`。

`figures[].requirements[]` 与清单 `objects[]` 必须逐项双向相等。`required` 恰好出现 `count` 次，`allowed` 不超过 `count`，`forbidden` 不得出现。实际使用的资产集合必须与清单中 `used: true` 的输入素材和生成资产并集一致。字段与失败码见 `references/input-inventory.md`。

### 2. 建立可复用样式与规范素材

从指定参考提取 `style.json`：`tokens.background` 必须是有效十六进制颜色；文字角色定义 `font`、`size` 及可选 `fill`；连线角色定义 `stroke_width` 及可选 `stroke`、`stroke_dasharray`。角色名和层级来自输入或参考样式，不得自造层级或把全系列压成单一值。样式来源须可追溯，无法追溯的值标为 fallback。

每个 `object_key` 对应一个 `asset_id` 和一个规范文件或一份规范矢量几何。同一对象跨图复用同一 `asset_id` 和同一规范素材；状态或内部结构不同则新建 `object_key`。`provided` 使用原始指定素材，其源文件 SHA-256 必须等于规范素材；`vector` 记录组内规范 `geometry` 与 `geometry_digest`。`generated` 在 `generated_assets` 中登记生图或改写产物，并写 `generation.tool`、`generation.prompt` 和生成文件的小写 SHA-256 `generation.sha256`；`verify_extra.py` 会将其与 `asset_map` 的 `asset_path` 实际摘要比对。同一 `asset_id` 不得绑定多个路径、内容摘要或几何。

### 3. 冻结每图科学内容基线

每张图的 `preserve` 必须包含：

- `texts`：完整 `<text>` 文本的出现次数，多重集合；
- `numbers`：需要保留的数值，按多重集合计数；
- `baseline.nodes`：节点身份、数量或“无节点”的明确说明；
- `baseline.connections`：连接关系或“无连接”的明确说明；
- `baseline.direction`：方向、布局或“无方向性”的明确说明；
- `baseline.regions`：指定保留区域或“无指定保留区域”的明确说明；
- `visual_checks`：至少包含 `baseline.nodes`、`baseline.connections`、`baseline.direction`、`baseline.regions`，可另加其他视觉检查项。

四项 `baseline` 均不得为空。每项必须在 `checks[]` 中有对应 `<figure_id>.baseline.<aspect>` 的 `method: "visual"` 记录；另需至少一条 `figure_id: "series"` 的视觉检查。视觉记录必须填写本案真实存在的源路径和输出路径，并分别标明 `result` 为 `pass`、`fail` 或 `unresolved`。脚本只能检查字段、文件、结构和显式记录，不能证明视觉判断确实做过或语义正确。

### 4. 合成图稿

每张图写 scene JSON，用 `scripts/series.py compose` 合成。科学对象实例放在带 `object_key`、`instance_id`、`asset_id` 的 `<g>` 中，组内只能使用 `object_rules` 继承的样式；不得在组或后代上写本地展示属性覆盖，也不得嵌入 `<style>`。`provided`/`generated` 实例必须包含解析到规范 `asset_path` 的 `<image>`；全部 `<image>` 必须位于受审计对象组内。`vector` 实例不得含 `<image>`，其组内几何必须等于规范几何。

对象组外的文字使用 `text_role`；对象组外的每个 `line`、`polyline`、`path` 都必须有已定义的 `connector_role`，无论是否带箭头。箭头颜色由连线角色 `stroke` 派生，不支持独立 `arrow_color`。scene 的背景只能省略或写 `$background`。`compose` 和 `render` 的目标路径必须与 `delivery_matrix` 一致；新增或替换图稿时沿用既有 `style.json` 和 `asset_map.json`，并重新审计完整系列。

### 5. 渲染与视觉核对

案例要求 PNG 时运行 `render`，且输出路径必须等于矩阵中 `required: true` 的 PNG 路径。渲染器不可用时保留 SVG 和已验证配置，如实报告缺少渲染能力，不得伪造 PNG 或写全部完成。逐图对照源图和基线，检查对象身份与数量、标签、数值、连接、方向、面板顺序和指定保留区域；再并排检查跨图同类对象的画法、图标、配色和字体。看不清或无法可靠辨认的项目标为 `unresolved`，不得用整体视觉相似替代逐项检查。

### 6. 对账、审计与最终门禁

先写 `result.json`，其中必须含真实 `case_id`，并按当前 `output_contract` 投影全部字段。路径字段必须指向存在且非空的普通文件。随后依次运行：

```bash
python /skills/weekly-skill/scripts/series.py compose --scene /app/work/scenes/fig01.json --style /app/output/style.json --out /app/output/figures/fig01.svg
python /skills/weekly-skill/scripts/series.py render --svg /app/output/figures/fig01.svg --png /app/output/figures/fig01.png
python /skills/weekly-skill/scripts/check_case.py --plan /app/work/series_plan.json --case /input/case.json --style /app/output/style.json --map /app/output/asset_map.json --result /app/output/result.json --report /app/output/case_reconciliation.json
python /skills/weekly-skill/scripts/series.py audit --plan /app/work/series_plan.json --style /app/output/style.json --map /app/output/asset_map.json --result /app/output/result.json --report /app/output/series_audit_raw.json
python /skills/weekly-skill/scripts/verify_extra.py --plan /app/work/series_plan.json --map /app/output/asset_map.json --audit /app/output/series_audit_raw.json --report /app/output/series_audit.json
python /skills/weekly-skill/scripts/final_gate.py --plan /app/work/series_plan.json --case /input/case.json --style /app/output/style.json --map /app/output/asset_map.json --result /app/output/result.json --reconciliation /app/output/case_reconciliation.json --audit /app/output/series_audit.json --report /app/output/final_gate.json --require-delivery-matrix
```

`verify_extra.py` 必须在 `series.py audit` 之后、`final_gate.py` 之前运行；它读取 `series_audit_raw.json` 并写出合并后的 `series_audit.json`。它校验生成资产的 `generation` 记录与实际文件摘要，以及 `preserve.numbers` 的多重计数；失败时不得继续运行最终门禁。`final_gate.py` 必须最后运行。它要求：

- `case_reconciliation.json` 和 `series_audit.json` 的 `ok` 均为真，无错误，审计无未决项，且 `case_id` 与案例一致；
- 对账报告不早于输入和产物，审计报告不早于对账报告、输入和产物，防止旧报告放行；
- 图稿、配置、素材、结果路径均位于 `output_root` 内；结果中的路径只能指向输出根或声明的输入根，禁止目录穿越；
- 每图四项 `baseline` 完整，并存在对应的 `visual` 检查记录；
- `delivery_matrix` 完整且与图稿路径一致，要求交付的 SVG 可解析、PNG 具备 PNG 签名，必交文件存在且非空；
- 存在任何错误、未决、旧报告或路径越界时，`result.json` 不得声明 `complete`、`completed`、`success` 或 `passed`。

最终门禁失败时会把 `result.json` 中的上述完成状态改写为 `blocked`，不得为放行而手改回。修改后必须重跑 compose、对账、审计、附加审计和最终门禁，不得删改检查项或手改报告放行。最终是否完成以 `final_gate.json` 的 `ok` 和实际 `result.json` 状态为准。

## 判断规则

- `case.json` 缺失、`case_id` 不一致、`output_contract` 或 `output_root` 与输入不一致：停止交付并标为失败或未决。
- 清单漏文件、对象与需求不对应、数量或使用类型不符、生成资产混入输入素材：先修正清单或计划，不得绕过对账。
- `delivery_matrix` 缺行、文件名与路径不一致、格式与扩展名不符、必交 PNG 文件缺失或不是 PNG：补齐图稿与矩阵后重跑门禁，不用占位文件或改扩展名绕过。
- 指定素材缺失、不可读或与规范素材摘要不一致：不用近似素材顶替，记录受影响对象和人工接管位置。
- 对象实例、素材 ID、`image href`、矢量几何或规范文件摘要任一不一致：回到原始素材修正，不靠改名或隐藏对象消除差异。
- 跨图同一对象或角色出现不同颜色、字体、线宽、虚线或几何：统一到同一规则后重新审计；不得把多个值当成合法集合。
- 节点、连接、方向、文字、数值或保留区域发生漂移：淘汰候选并从原始图稿重新生成，不把视觉上“差不多”作为放行理由。
- 生成资产缺少 `generation` 记录、`tool`/`prompt` 为空或 `sha256` 与实际生成文件不符：阻止交付，补齐真实记录或重新生成，不伪造摘要。
- 对象组内出现局部样式覆盖、组外图片、无角色连线或箭头颜色与连线不符：修正结构后重跑合成与审计。
- 渲染器、字体或生图工具不可用，或位图语义无法可靠核验：保留已验证部分，写明限制和未决项，不得声称全部完成。
- 预算不足或同一错误无新约束地重复出现：停止重复尝试，交付已验证图稿与可复用配置，如实报告部分完成。

## 调用示例

用户：按 `/input/case.json` 和 `/input/task.md` 统一这组图，新增第 4 张，保留已有对象、标签、数值和连接方向，并给出可复用配置；案例要求 SVG 与 PNG。

执行时：读取材料，写含 `output_root`、`input_inventory`、四项 `baseline` 和 `delivery_matrix` 的 `/app/work/series_plan.json`；建立 `style.json`、规范素材和 `asset_map.json`；逐图写 scene 并用 `compose` 生成矩阵指定 SVG，按 PNG 义务 `render`；完成逐图与系列视觉检查；写 `result.json` 后依次运行 `check_case`、`series.py audit`、`verify_extra` 和带 `--require-delivery-matrix` 的 `final_gate`。只有最终门禁通过且无未决项，才把状态写为完成。
