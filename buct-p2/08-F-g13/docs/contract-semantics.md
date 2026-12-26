# 合同解析语义与极小正反例

## 规则

- JSON Schema 合同只把各层 `required` 数组中的键视为必填。
- `properties` 中未被本层 `required` 引用的键是可选键，缺席不产生合同缺失。
- 嵌套 `required` 仅在父属性本身必填时递归生效；父属性可选时，其内部 `required` 不要求出现。
- 非 Schema 合同继续支持：`required`、`required_fields`、`fields`、`name`、`field`、字符串/列表字段路径，以及裸映射键及其嵌套映射键。
- 官方入口为 `gatekeeper.py guard`，经 `gate.py` 调用 `extras.py guard-finalize`，并由 `run.py` 在 `finalize` 前装载同一规则。直接调用 `extras.py guard-finalize` 不属于本语义承诺的入口。

## 正例

合同：

```json
{
  "type": "object",
  "properties": {
    "status": {"type": "string"},
    "slides_meta": {
      "type": "object",
      "properties": {
        "count": {"type": "integer"},
        "audience": {"type": "string"}
      },
      "required": ["count"]
    },
    "optional_note": {"type": "string"}
  },
  "required": ["status", "slides_meta"]
}
```

解析结果：

```json
["status", "slides_meta", "slides_meta.count"]
```

结果只含 `status` 与 `slides_meta.count`，缺少 `optional_note` 和 `slides_meta.audience` 时不报合同缺失。原因是后两者只是 `properties` 中的可选键。

## 反例

同一合同下，结果缺少 `slides_meta.count` 时，`guard` 应报告 `slides_meta.count` 缺失；这是必填父对象 `slides_meta` 内部的 `required`。若结果缺少根层 `required` 列出的 `status`，也应报告缺失。若只缺 `optional_note` 或 `slides_meta.audience` 而报告缺失，即属于把 JSON Schema `properties` 误当必填的回归。

非 Schema 合同 `{"required": ["status", "sources"]}` 仍解析为 `["status", "sources"]`；裸映射 `{"slides_meta": {"count": {"type": "integer"}}}` 仍解析为 `["slides_meta", "slides_meta.count"]`。
