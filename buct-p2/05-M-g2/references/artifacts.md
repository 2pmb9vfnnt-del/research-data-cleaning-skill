# 产物字段约定

以下为包内默认值，案例另有规定时以案例为准。工作文件放在 `/app/work`，最终文件放在 `/app/output`。除 `project.json` 和规格文件外，交付目录中的路径均相对交付根目录。

## 1. 样式配置 `style-config.json`

```json
{
  "palette": {"ink": "#1F2937", "background": "#FFFFFF", "accent": "#C2410C"},
  "font": {"family": "Noto Sans CJK SC", "size": 28, "weight": 400},
  "stroke": {"width": 3},
  "background": "background",
  "arrow": {"style": "solid", "head": "filled"},
  "notes": ["实际回退字体记录在此"]
}
```

`figkit` 读取 `palette`、`font`、`stroke`、`background`；其余规则原样保留供跨图复用。颜色值须为 `#RGB`、`#RRGGBB`、`#RRGGBBAA`、`none` 或 `palette` 键。字体不可用时记录实际回退字体，不把回退值写成精确继承。

## 2. 图稿规格

```json
{
  "style": "../../output/style-config.json",
  "width": 1200,
  "height": 800,
  "background": "background",
  "elements": [
    {"type": "rect", "id": "panel-a", "x": 20, "y": 20, "width": 500, "height": 300,
     "fill": "none", "stroke": "ink"},
    {"type": "image", "x": 80, "y": 80, "width": 120, "height": 120,
     "href": "../../output/assets/tcell.png", "object": "Tcell", "asset_id": "A1",
     "stage": "activation"},
    {"type": "line", "x1": 220, "y1": 140, "x2": 360, "y2": 140,
     "stroke": "ink", "arrow": true},
    {"type": "text", "x": 400, "y": 148, "text": "T cell", "anchor": "start"}
  ]
}
```

路径相对于规格文件。支持 `rect`、`circle`、`ellipse`、`line`、`path`、`text`、`image`；绘制顺序即层叠顺序。元素可设唯一 `id`、稳定对象标识 `object`、主素材标识 `asset_id` 和阶段 `stage`，分别写入 `id`、`data-object`、`data-asset-id`、`data-stage`。凡 `object` 元素必须同时具备 `asset_id` 与 `stage`；所有 `image` 均须登记对象、素材和阶段。`text` 保持单行原文，复杂标签拆为多个文本元素。线条可设 `arrow`。`image` 接受本地栅格或 SVG 素材，路径必须存在。

## 3. 素材映射 `asset-map.json`

```json
{
  "objects": [
    {
      "object_id": "Tcell",
      "asset_id": "A1",
      "path": "assets/tcell.png",
      "placements": [
        {"figure": "fig-01", "stage": "activation", "count": 1}
      ],
      "actual": [
        {"figure": "fig-01", "stage": "activation", "count": 1}
      ],
      "status": "pass"
    }
  ]
}
```

`object_id` 与 `asset_id` 各自唯一，一个对象对应一个跨图主素材。`placements` 是案例指定的逐图逐阶段应出现数；`actual` 须与其一致，并与 SVG 实测计数一致。`count` 为正整数。`status` 在最终映射中为 `pass`。可选 `reference_order` 为正整数时一并校验。

## 4. 项目索引 `project.json`

```json
{
  "case_id": "case-0101",
  "base": "../output",
  "style": "style-config.json",
  "asset_map": "asset-map.json",
  "figures": [
    {
      "id": "fig-01",
      "svg": "figures/fig-01.svg",
      "png": "figures/fig-01.png",
      "text_editable": true
    }
  ],
  "result": "result.json",
  "result_contract": {
    "source": "/input/case.json#/output_contract",
    "fields": {
      "case_id": {"equals": "case-0101"},
      "figures": {
        "type": "array",
        "min_items": 1,
        "items": {
          "type": "object",
          "fields": {
            "id": {"type": "string", "min_length": 1},
            "svg": {"type": "path"},
            "png": {"type": "path"}
          }
        }
      }
    }
  }
}
```

`base` 可指向项目索引之外的交付目录，其余路径相对于 `base`。图稿实例数由 `asset-map.json` 统一声明，不在项目索引重复填写。`result_contract.source` 记录案例契约位置；`fields` 必须按 `output_contract` 全文转写，包含所有嵌套字段和路径。`verify` 要求 `fields.case_id.equals` 与项目 `case_id` 相同。

## 5. 结果契约规则

规则是递归对象，字段默认必填；可设 `required: false`、`nullable: true`、`equals`、`enum`、`type`、`min_length`、`pattern`、`min`、`max`、`min_items`、`items`、`fields`、`allow_extra`、`path_kind`。`type` 支持 `string`、`integer`、`number`、`boolean`、`object`、`array`、`path`、`any`；`path` 默认校验工作目录内非空文件，`path_kind: dir` 校验目录。`equals` 可绑定标量或嵌套值。路径字段必须使用 `type: path` 才能获得文件存在性检查。

## 6. 验收记录

在 `/app/work/verification.json` 记录 `${case_id}`、逐图内容锁、工具能力与路线、每幅图的 01→04 结果及证据、修复原因、回退版本和未核实事项。状态只用 `pass`、`fail`、`not_verifiable`；强制项的 `not_verifiable` 不得计为通过。
