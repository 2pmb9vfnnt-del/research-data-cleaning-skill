# 逐图交付矩阵

`series_plan.json` 的 `delivery_matrix` 固定每张图的交付文件名、格式与 PNG 义务；`final_gate.py --require-delivery-matrix` 会校验它。缺省矩阵只能由 `figures[].svg` 和 `figures[].png` 推导，不能表达案例额外的 PNG 义务，因此正式执行必须显式填写。

## 字段

- `figure_id`：计划 `figures[].id`，每图至少一条记录。
- `filename`：纯文件名，不含目录；必须与 `path` 的文件名相同，扩展名必须与 `format` 一致。
- `format`：`svg` 或 `png`。
- `required`：布尔值。SVG 必须为 `true`；案例要求 PNG 时，PNG 记录也必须为 `true`。`required: false` 只能表示不要求交付的可选稿件。
- `path`：实际交付路径，按 `series_plan.json` 所在目录解析，必须位于 `output_root` 内，并与 `figures[].svg` 或 `figures[].png` 一致。

## 示例

```json
"delivery_matrix": [
  {
    "figure_id": "fig01",
    "filename": "fig01.svg",
    "format": "svg",
    "required": true,
    "path": "/app/output/figures/fig01.svg"
  },
  {
    "figure_id": "fig01",
    "filename": "fig01.png",
    "format": "png",
    "required": true,
    "path": "/app/output/figures/fig01.png"
  }
]
```

## 门禁义务

- 每张图必须有一条必交 SVG；`figures[].svg` 指向同一路径。
- 存在 `figures[].png` 时，矩阵必须有对应 PNG 记录且 `required: true`；矩阵要求必交 PNG 时，计划必须写出对应 `figures[].png`。
- 必交文件必须存在且非空；SVG 必须解析为 `<svg>` 根元素，PNG 必须具有 PNG 文件签名。
- `final_gate.json` 会写出校验后的 `delivery_matrix`。门禁失败时，`result.json` 中的 `complete`、`completed`、`success`、`passed` 会被改写为 `blocked`，不得手改回。
