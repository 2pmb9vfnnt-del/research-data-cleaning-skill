# G01 系列图的素材与风格统一：Skill 提交说明

## 好任务

本 Skill 面向有跨图复用要求的科研系列图。输入是一组已有、待新增或待替换的图稿，以及对象说明、素材范围、参考样式和案例输出契约；产出风格统一的图稿、可继续复用的样式配置与素材映射，以及符合当前案例契约的 `result.json`。

它处理三类任务：按指定对象和数量复用素材、跨图统一对象画法/图标/配色/字体、在新增或替换图稿时沿用既有规则。不处理输入未给出的科学内容创造、缺失对象臆测、没有系列复用要求的单图美化，以及用相似图形替代缺失指定素材。

## 好作品

入口 `SKILL.md` 按“清单与需求—样式与素材—科学基线—合成—视觉核对—对账与门禁”组织。`references/input-inventory.md` 规定输入文件、输入素材、生成资产和对象需求的双向对账；`references/delivery-matrix.md` 规定逐图交付矩阵，固定指定文件名、格式和 PNG 义务；`references/schemas.md` 给出计划、样式、素材映射、场景和结果字段；`scripts/series.py` 提供 `compose`、`render`、`audit`；`scripts/check_case.py` 核对清单、案例契约、角色令牌和保留文本；`scripts/verify_extra.py` 在原始审计之后追加生成记录摘要与数值多重计数校验，并写出合并后的 `series_audit.json`；`scripts/final_gate.py` 是最终交付门禁。`tests/` 保留原有契约、箭头、清单、连接线、最终门禁和端到端测试。

主要设计点：

- 计划必须写 `output_root`，通常为 `/app/output`；输入清单与对象需求双向核对，区分 `required`、`allowed`、`forbidden` 和真实数量。
- 计划新增 `delivery_matrix`，每图登记 SVG 和必要的 PNG 文件名、格式、`required` 与路径；正式门禁以 `--require-delivery-matrix` 运行，校验文件名是纯 basename、扩展名与格式一致、路径位于 `output_root`，并验证 SVG 根元素和 PNG 签名。
- 输入素材与生成资产分开登记，`asset_map.json` 的来源分类必须与清单一致；同一 `object_key` 只绑定一个 `asset_id`，同一 `asset_id` 只绑定一个路径、文件摘要或矢量几何。
- 每个对象实例以唯一 `(figure_id, instance_id)` 连接 SVG 与映射表；组内图片、规范素材摘要、矢量几何、对象组样式继承、角色令牌和箭头颜色均由脚本检查。
- 每图 `preserve.baseline` 强制填写节点、连接、方向和指定保留区域，并必须存在对应的 `visual` 检查记录；文字和数值继续按基线核对，数值按多重集合计数。
- 生成资产必须提供 `generation.tool`、`generation.prompt` 和 `generation.sha256`；`verify_extra.py` 将其与实际 `asset_path` 摘要绑定，缺记录或摘要不符会阻断最终门禁。
- 对账、原始审计、附加审计和最终门禁分开执行。最终门禁要求两份报告均为真、无错误和未决项，且报告时间不早于输入与产物；图稿、配置、素材和结果必须位于 `output_root` 内，结果引用只能指向输出根或输入根。
- 最终门禁失败时会把 `result.json` 中残留的 `complete`、`completed`、`success`、`passed` 改写为 `blocked`，避免失败状态与完成声明并存；修复后必须按顺序重跑对账、审计、附加审计和门禁。
- 渲染器和字体不可用、位图语义无法辨认、契约含未支持结构时保留未决或部分完成，不伪造 PNG、完成状态或实测结论。

实现只用 Python 标准库，未复制参赛者或上游代码。图像合成依靠结构化的可编辑 SVG，生图模型负责对象级素材；这一取舍避免整图重绘改变文字、数值和连接关系。

## 好效果

本轮只做静态设计与文件级检查，未调用生图模型、未执行 `scripts/series.py`、`scripts/check_case.py`、`scripts/verify_extra.py`、`scripts/final_gate.py` 或任何测试文件，未运行平台案例。因此没有实测图像效果、测试通过率或基准分数可报告。

静态核对覆盖：`SKILL.md` 具备 `name`、`description` YAML frontmatter 和调用示例；`delivery_matrix` 字段、文件名/格式/PNG 义务与 `final_gate.py --require-delivery-matrix` 的校验逻辑对应；门禁失败时完成状态改写为 `blocked` 的分支与说明一致；对账、审计、附加审计和门禁命令顺序闭合。原有测试未修改；由于未执行，不能声称测试通过，也不能声称新矩阵逻辑已在运行时验证。

仍未知：脚本在不同 Python 版本的语法兼容性、渲染器与字体可用性、实际生图效果、视觉检查的可靠性、最终门禁能否发现报告内部伪造的 `ok`、预算内能否完成系列图。真实 `output_contract` 使用未支持结构时仍会未决。本稿尚未发布 GitHub 仓库，根目录未提供 `GITHUB_URL.txt`；正式提交前必须补一个未登录浏览器可访问的真实作品链接。


发布附记（12 月 26 日）：研发阶段的公开情况以上线时为准，现已授权发布，链接见投稿包 GITHUB_URL.txt。随包创作轨迹为该项目一次独立 DeepSeek 作者修订会话，包含自有父稿或相关模块，并非全部研发会话。之后本地复核：无额外程序修改。仅为本地检查，不代表官方评测。
