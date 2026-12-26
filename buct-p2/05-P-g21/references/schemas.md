# 数据与场景格式

示例中的 `case-EXAMPLE` 不是测试案例。相对路径分别相对 plan、asset_map 或 result.json 所在文件解析；实际案例的 `output_contract` 与 `output_root` 优先。最终交付以 `final_gate.py` 为准。

## series_plan.json

```json
{
  "case_id": "case-EXAMPLE",
  "output_contract": {"required": ["case_id", "figures", "style_config", "asset_map"]},
  "output_root": "/app/output",
  "input_inventory": {
    "scan_roots": ["/input"],
    "files": [{"path": "/input/task.md", "kind": "task", "used": true}],
    "figures": [{"figure_id": "fig01", "source_location": "/input/figures/fig01.png", "operation": "unify"}],
    "objects": [{
      "figure_id": "fig01", "object_key": "cell", "asset_id": "cell_icon",
      "count": 2, "usage": "required",
      "source_location": "/input/task.md", "evidence": "两个细胞节点"
    }],
    "assets": [{"asset_id": "cell_icon", "source_location": "/input/assets/cell.png", "used": true}],
    "generated_assets": []
  },
  "figures": [{
    "id": "fig01",
    "operation": "unify",
    "source_location": "/input/figures/fig01.png",
    "svg": "/app/output/figures/fig01.svg",
    "png": "/app/output/figures/fig01.png",
    "preserve": {
      "texts": ["示例标签"],
      "numbers": ["12"],
      "baseline": {
        "nodes": "两个细胞节点，身份和数量不变",
        "connections": "两条有向连接，方向由左至右",
        "direction": "整体布局从左到右",
        "regions": "保留右下角图例"
      },
      "visual_checks": ["baseline.nodes", "baseline.connections", "baseline.direction", "baseline.regions"]
    },
    "requirements": [
      {"object_key": "cell", "asset_id": "cell_icon", "count": 2, "usage": "required"}
    ]
  }],
  "checks": [
    {
      "requirement_id": "fig01.baseline.nodes",
      "figure_id": "fig01", "method": "visual",
      "expected": "两个细胞节点身份和数量不变",
      "observed": "逐图对照源图与输出图",
      "source_location": "/input/figures/fig01.png",
      "output_location": "/app/output/figures/fig01.svg",
      "result": "pass"
    },
    {
      "requirement_id": "series.style",
      "figure_id": "series", "method": "visual",
      "expected": "同类对象跨图画法、配色和字体一致",
      "observed": "并排核对全部系列图",
      "source_location": "/input/figures/",
      "output_location": "/app/output/figures/",
      "result": "pass"
    }
  ]
}
```

`output_root` 必填，默认必须为 `/app/output`；案例显式给出时才可用案例值。`preserve.baseline` 的 `nodes`、`connections`、`direction`、`regions` 均必填且非空，并分别对应 `visual_checks` 中的 `baseline.<aspect>` 和 `<figure_id>.baseline.<aspect>` 视觉检查。`checks[]` 每条含 `requirement_id`、`figure_id`、`method`、`expected`、`observed`、`source_location`、`output_location`、`result`；`result` 为 `pass`、`fail` 或 `unresolved`。计划中的每张 SVG 和指定 PNG 必须真实存在且位于 `output_root` 内。输入清单字段与失败码见 `references/input-inventory.md`。

## style.json

```json
{
  "version": 1,
  "case_id": "case-EXAMPLE",
  "sources": [{"path": "/input/style_reference.png", "scope": "palette/font/stroke/roles"}],
  "fonts": ["Noto Sans CJK SC"],
  "tokens": {
    "background": "#FFFFFF",
    "ink": "#1F2933",
    "primary": "#2F6F9F",
    "connector": "#52606D",
    "text_roles": {"label": {"font": "Noto Sans CJK SC", "size": 18, "fill": "$ink"}},
    "connector_roles": {"primary": {"stroke_width": 2.5, "stroke": "$connector"}}
  },
  "object_rules": {
    "cell": {"fill": "$primary", "stroke": "$ink", "stroke_width": 2}
  }
}
```

`tokens.background` 必须是有效十六进制颜色；`text_roles` 和 `connector_roles` 必须非空。文字角色定义 `font`、`size` 及可选 `fill`；连线角色定义 `stroke_width` 及可选 `stroke`、`stroke_dasharray`。所有角色字体列入 `fonts`。`object_rules` 的值可用 `$token`，对象组及其后代不得覆盖。角色名和层级来自输入或参考样式。

## asset_map.json

```json
{
  "version": 1,
  "case_id": "case-EXAMPLE",
  "instances": [{
    "instance_id": "fig01.cell.1",
    "figure_id": "fig01",
    "object_key": "cell",
    "asset_id": "cell_icon",
    "asset_path": "/app/output/assets/cell_icon.png",
    "source": "provided",
    "source_location": "/input/assets/cell_icon.png",
    "output_location": "/app/output/figures/fig01.svg#data-instance-id=fig01.cell.1"
  }],
  "differences": []
}
```

`source` 取 `provided`、`generated` 或 `vector`。`provided`/`generated` 必须有存在且非空的 `asset_path`，SVG 组内 `<image href>` 解析后等于该路径；`provided` 的源文件摘要必须等于 `asset_path` 文件；`generated` 的 `source_location` 写 `generated:<asset_id>` 并已在清单 `generated_assets` 登记。`vector` 组不含 `<image>`，实例写 `geometry` 和按紧凑 JSON 计算的小写 SHA-256 `geometry_digest`。同一 `asset_id` 只能绑定一个路径、内容摘要和几何；同一 `object_key` 不得漂移到多个 `asset_id`。所有素材和输出图稿须位于 `output_root` 内。

## scene JSON

```json
{
  "width": 1200,
  "height": 700,
  "background": "$background",
  "items": [
    {
      "type": "g",
      "object_key": "cell",
      "instance_id": "fig01.cell.1",
      "asset_id": "cell_icon",
      "transform": "translate(80 120)",
      "items": [
        {"type": "rect", "x": 0, "y": 0, "width": 240, "height": 160, "rx": 16},
        {"type": "image", "x": 16, "y": 16, "width": 208, "height": 128, "href": "../assets/cell_icon.png"}
      ]
    },
    {
      "type": "text", "x": 790, "y": 215, "value": "示例标签",
      "text_role": "label", "anchor": "middle"
    },
    {
      "type": "line", "x1": 330, "y1": 200, "x2": 610, "y2": 200,
      "connector_role": "primary", "arrow": true
    }
  ]
}
```

对象组必须带 `object_key`、`instance_id`、`asset_id`，不得覆盖样式；组内后代不得写本地展示属性或 `<style>`。对象组外文字写 `text_role`，对象组外 `line`、`polyline`、`path` 均写 `connector_role`，无箭头也不豁免。箭头只支持这三类，颜色由角色 `stroke` 派生。scene 背景只能省略或写 `$background`；其他背景值由 `compose` 拒绝。

## result.json 与最终门禁

字段由当前 `output_contract` 决定，最小硬约束是真实 `case_id`；必须递归满足嵌套必填字段、类型、枚举、常量和路径文件要求。路径字段必须指向存在的非空普通文件。仅示意：

```json
{
  "case_id": "case-EXAMPLE",
  "figures": ["/app/output/figures/fig01.svg"],
  "style_config": "/app/output/style.json",
  "asset_map": "/app/output/asset_map.json",
  "status": "complete",
  "limitations": []
}
```

`final_gate.py` 在 `check_case` 和 `series.py audit` 之后运行，要求两份报告 `ok`、无错误、无未决，且报告不早于输入和产物；图稿、配置、素材、结果路径位于 `output_root` 内，结果路径只能指向输出根或声明的输入根；四项 `baseline` 和对应视觉检查齐全。存在错误、未决、旧报告或路径越界时，`status` 不得为 `complete`、`completed`、`success` 或 `passed`。最终以 `final_gate.json` 的 `ok` 和实际结果状态为准。
