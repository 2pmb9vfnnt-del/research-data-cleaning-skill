# 输入清单与双向对账

`series_plan.json` 必须包含 `input_inventory`。它把实际输入文件、逐图对象、输入素材、生成资产和数量来源固定下来，`check_case.py` 再与 `figures[].requirements[]` 双向核对。`references/schemas.md` 中其余字段继续有效。

## 字段

    "input_inventory": {
      "scan_roots": ["/input"],
      "files": [
        {"path": "/input/case.json", "kind": "case", "used": true},
        {"path": "/input/task.md", "kind": "task", "used": true},
        {"path": "/input/figures/fig01.png", "kind": "figure", "used": true},
        {"path": "/input/assets/cell.png", "kind": "asset", "used": true}
      ],
      "figures": [
        {
          "figure_id": "fig01",
          "source_location": "/input/figures/fig01.png",
          "operation": "unify"
        }
      ],
      "objects": [
        {
          "figure_id": "fig01",
          "object_key": "cell",
          "asset_id": "cell_icon",
          "count": 2,
          "usage": "required",
          "source_location": "/input/task.md",
          "evidence": "两个细胞节点"
        }
      ],
      "assets": [
        {
          "asset_id": "cell_icon",
          "source_location": "/input/assets/cell.png",
          "used": true
        }
      ],
      "generated_assets": [
        {
          "asset_id": "cell_generated",
          "used": true,
          "generation": {
            "tool": "实际生图工具名",
            "prompt": "实际提示词或编辑指令",
            "sha256": "生成文件的小写 SHA-256"
          }
        }
      ]
    }

- `scan_roots`：输入根目录，不是输出目录。`check_case` 递归列出其中所有普通文件，与 `files[].path` 做集合相等比较；漏列或多列都失败。
- `files`：每个输入文件一条，含 `path`、`kind`、`used`。`used: false` 必须有非空 `reason`；未使用的参考图、备选素材也要登记。生成资产不是输入文件，不得写入 `files`。
- `figures`：每张输入或待增补图稿一条，`figure_id` 必须与计划 `figures[].id` 一一对应。计划中的 `source_location`、`operation` 必须与这里一致。
- `objects`：每个需要生成或保留的对象一条。`(figure_id, object_key)` 唯一；`asset_id`、`count`、`usage` 必须与计划 requirement 逐项相等。文本来源的 `evidence` 必须是源文件中的可检索片段；图像来源写视觉依据。
- `assets`：只登记输入素材或矢量伪素材。文件型 `source_location` 必须存在于已登记 `files`；矢量素材写 `vector:<asset_id>`，其中 `asset_id` 不带前缀。`used: false` 必须有 `reason`，且不得被计划使用。
- `generated_assets`：登记由生图工具或流程产生的资产，字段为 `asset_id`、`used`，未使用时另写 `reason`。`used: true` 时必须提供 `generation`，含非空 `tool`、`prompt` 和 64 位小写十六进制 `sha256`。这类资产没有输入源文件，不要求也不得伪造 `files`/`assets` 记录；`asset_id` 不得与输入 `assets` 重复。没有 `generated_assets` 时可省略该键，表示没有生成资产。
- 计划中所有实际使用的 `asset_id` 必须对应 `assets` 或 `generated_assets` 中 `used: true` 的条目；清单中任一 `used: true` 的资产必须被计划中的非 `forbidden`、正数量 requirement 使用。计划使用集合与清单已使用集合按并集双向比较。
- `asset_map.json` 的实例来源必须与清单分类一致：`provided` 只能使用文件型输入素材，`vector` 只能使用 `vector:<asset_id>`，`generated` 只能使用 `generated_assets`。同一 `asset_id` 混用来源即失败。

## 生成记录与摘要绑定

`generated` 资产在 `asset_map.json` 中写 `source_location: "generated:<asset_id>"` 和实际输出 `asset_path`。`verify_extra.py` 在 `series.py audit` 之后读取 `generated_assets`，检查每条已使用生成资产的 `generation.tool`、`generation.prompt` 和 `generation.sha256`，并计算 `asset_path` 文件的实际 SHA-256 与之比较。缺少记录、字段为空、摘要格式错误或摘要不一致时，附加审计失败，最终门禁不得放行。生成记录不得写入账号、密码、令牌或 API Key。

## 检查失败码

- `inventory_file`：扫描根文件未登记，或登记的路径不在扫描根内。
- `inventory_coverage`：清单对象在计划中缺失，或计划 requirement 在清单中没有来源。
- `inventory_mismatch`：同一 `(figure_id, object_key)` 的 `asset_id`、`count` 或 `usage` 不等。
- `inventory_evidence`：文本来源的 `evidence` 在源文件中找不到。
- `inventory_asset`：清单资产与计划实际使用资产不一致；输入素材、生成资产或矢量来源分类冲突；`asset_map` 来源与清单不符。
- `inventory`：结构缺失或字段类型错误。

附加审计失败码：

- `generated_record`：已使用生成资产缺少 `generation`，或 `tool`/`prompt`/`sha256` 缺失、为空、格式错误；或 `asset_map` 的生成实例没有对应登记。
- `generated_digest`：`generation.sha256` 与 `asset_path` 实际文件摘要不一致。
- `preserve_number_count`：`preserve.numbers` 中某个数值的出现次数与声明次数不等，或条目不是非空字符串。
