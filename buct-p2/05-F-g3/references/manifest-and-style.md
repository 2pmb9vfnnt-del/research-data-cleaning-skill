# 清单与样式契约

## 路径与工作方式

清单中的绝对路径按原值解析；相对路径相对于 `--base`，未给 `--base` 时相对于清单所在目录。最终交付文件使用案例规定的路径，内部工作文件只能放在工作目录。

`width_px`、`height_px` 是最终预览的实际像素尺寸；SVG 的比例必须与之匹配，但可以带独立 `viewBox` 缩放。无论案例是否要求交付 SVG，都保留可编辑 SVG 主稿用于组装、核对和复用；是否作为最终文件交付由案例契约决定。

## 清单字段

- `case_id`：输入中的准确值，不得改写。
- `run_status`：`draft`、`complete` 或 `limited`。只有全部强制图稿的逐图核对通过且完成其余检查才可为 `complete`；受限交付须说明未满足项。
- `style`、`style_version`：最终复用配置路径和版本；SVG 根元素与清单必须一致。
- `result_path`、`result_contract.required_fields`：结果文件路径和契约字段名。字段用点号表示嵌套，顶层 `case_id` 始终检查。
- `assets`：每项含 `asset_id`、`path`、`sha256`、`role`、`handling`。哈希标识实际输入，不能用名称代替。
- `figures`：每项含 `figure_id`、可空的 `source`、`layout`、`width_px`、`height_px`、`svg`、`preview`、`nodes`、`locked_text`、`preserve`。
- `nodes`：每项至少有稳定的 `node_id`；可用 `kind`、`label` 等说明科学含义。节点集合就是该图要求保留的节点清单。
- `locked_text`：每项是对象，不是裸字符串。详见下节。
- `preserve`：不能由机器判断的保留项，例如节点位置关系、连线方向、坐标轴、图例和科学颜色编码，必须进行视觉核对。
- `bindings`：`figure_id`、`node_id`、`asset_id`、`expected_count`、`observed_count`。预期值来自输入；实际值在检查和查看图稿后填写。
- `deliverables`：每项含 `path`、`role`、`required`。案例要求的实际产物都应登记；`complete` 还要求样式配置已登记为交付物。
- `review`：逐图核对记录和限制说明。详见下节。

## 锁定文本的两种模式

`locked_text` 的每一项格式为 `{"text": "...", "mode": "..."}`。

- `mode: "svg_text"`：最终 SVG 中存在完整的 `<text>` 元素，其规范化文本与 `text` 精确匹配。脚本不把拆分片段自动拼接为带空格的句子；组装时必须写入完整文本或正确保留原有文本元素。
- `mode: "raster_locked"`：该标签只从源栅格原样保留。该项必须同时提供 `layer_id` 和 `source`。SVG 中须存在唯一 `id` 等于 `layer_id` 的可见元素，且该元素标记 `data-locked-layer="raster"`，内部包含 `<image>`；`source` 指向原始图稿且文件存在。同一锁定图层内不得再出现与 `text` 相同的 `<text>`，以免重复显示。脚本不进行 OCR，因此该图 `review.figures.<figure_id>.content` 必须实际核对为 `passed`。

不得为了让脚本通过而添加不可见 `<text>`、零尺寸文本或把同一标签同时写入栅格层和文本层。若标签可以从源图重建，优先使用 `svg_text`；只有无法可靠重建或必须保留原始像素时才使用 `raster_locked`。

## 逐图核对记录

`review` 格式如下：

```json
{
  "figures": {
    "fig1": {
      "content": "passed",
      "bindings": "passed",
      "style": "passed",
      "limitations": []
    }
  },
  "notes": []
}
```

`figures` 的键必须覆盖清单中的每张图。三个状态字段均取 `passed`、`failed` 或 `not_checked`。只有实际打开最终预览并核对后才能写 `passed`；未查看写 `not_checked`，确认有问题写 `failed`。`limitations` 记录看不清、无法判断或回退项。`notes` 记录整体限制、未决问题和人工核对结论；`limited` 状态必须在 `notes` 中说明原因。

## 样式配置

模板含 `colors`、`fonts`、`strokes`、`icons`、`object_rendering` 五类角色。每项必须记录 `role`、`basis`、`status`，非未解决项还要给出取值：

- `colors`：`value`，使用十六进制颜色、`none`、`transparent` 或 `currentColor`。
- `fonts`：`family`、`size_px`，可选 `weight` 和 `style`。
- `strokes`：`width_px`，可选 `dash`。
- `icons`：`shape` 及尺寸、描边等不冲突的附加字段。
- `object_rendering`：`rule`，写清对象画法、轮廓、阴影、圆角和允许的变化。

`status` 取 `explicit`（案例明确）、`confirmed`（已确认配置）、`derived`（从参考提取）或 `unresolved`。派生值不是新的事实；存在冲突或缺失的强制样式必须记为未解决。不得把数据分类颜色当成全局装饰色覆盖，科学颜色语义应保存在图稿内容和 `preserve` 中。

`primary_reference` 记录唯一主参考路径；没有单张主参考时可为空，但必须在 `basis` 中说明规则来源。不得用“上一张成图”充当主参考。

## SVG 可检查结构

- 根 `<svg>`：`data-layout` 等于清单的布局值，`data-style-version` 等于样式版本。
- 节点组：`data-node-id` 唯一，覆盖清单节点且不新增未登记的节点标记。
- 素材出现：`data-asset-id` 放在节点组内或其子元素上，每个可见出现单独计数。不要把它放入 `<defs>`、`<mask>`、`<pattern>`、`<symbol>` 或 `<marker>` 后再靠引用隐藏计数。
- 科学文字：可重建时使用真实 `<text>`；只能保留源像素时使用带 `id` 和 `data-locked-layer="raster"` 的可见 `<image>` 图层，并在清单中登记为 `raster_locked`。
- 本地图片引用：使用可解析的相对路径或内嵌数据；脚本会拒绝指向不存在本地文件的链接。

这些属性和结构用于验证，不是可见内容。视觉上是否真的使用了指定素材、对象画法是否一致以及文字是否被栅格层重复绘制，仍须检查最终图。
