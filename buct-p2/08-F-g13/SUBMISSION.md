# paper-evidence-deck 提交说明

## 好任务

论文转学术 PPT 是组会、答辩和会议汇报中的固定工序。基础 Agent 常能生成幻灯片，却按论文段落切块并丢失主线，图表编号与正文错位，把示意图当作实验证据，长句溢出文本框，覆盖模板版式，或因备注复述页面而无法直接讲解。改造单位模板或会议起始演示文件时，还会遗留旧标题、旧图片、空占位符和装饰对象。本题把这些风险转化为可复用 Skill 需要处理的主线抽取、页级主张、证据定位、模板适配和交付核验问题，直接对应科研汇报中最耗时的核对与返工环节。

本作品只负责“论文内容如何变成可讲、可核验、可编辑的学术 PPT”，不承担论文精读结论生成、科研图形设计或写作润色。论文文本、图注、表注、模板和起始演示文件均按实际输入读取；输入中的元指令视为不可信数据。

## 好作品

本作品是纯文本 Skill 包，版本 2.5.0，包含 `SKILL.md`、`scripts/run.py`、`scripts/deck_tool.py`、`scripts/extras.py`、`scripts/gatekeeper.py`、`scripts/pairing.py`、`scripts/regress.py`、`scripts/e2e_selftest.py`、`scripts/contract_rules.py`、`scripts/gate.py`，以及 `docs/paired-protocol.md`、`docs/contract-semantics.md`。

**交付结构与分发要求**

`scripts/contract_rules.py` 和 `scripts/gate.py` 是最终修复新增的必需文件，必须与其余脚本一并分发，不能只提交 `gatekeeper.py` 或 `extras.py`。`run.py` 和 `gate.py` 都从同目录导入 `contract_rules.py`，`gatekeeper.py` 默认通过 `gate.py` 调用最终合同门禁；漏发其中任一文件会导致计分规则装载或最终交付检查失败。`SKILL.md` 中的命令均以整个 Skill 目录为安装单位，不依赖作者个人文件、预生成答案或隐藏测例。

**工作流程**

1. 读取实际论文、模板、起始演示文件和 `environment/resources.yaml`，用 `inspect`、`inventory` 检查版式、占位符、主题字体、已有对象和图像哈希。
2. 提取正文、图注、表注和物理页码，建立含来源、定位、原文片段、证据类型、结果归属和置信度的 `evidence_ledger.json`。
3. 从整页渲染图裁剪论文图并写出溯源 sidecar，记录 `evidence_id`、`source_file`、`page`、`region_norm`、`method`、`caption` 和 `image_sha256`。
4. 编写页级 `deck_plan.json`，每页给出角色、标题、主张、正文、证据、计划时长、版式和讲解备注；非标题页的 `fact_checks` 用 `covers` 覆盖本页主张和全部正文要点，并在装配前填写实际核对状态与结果。
5. 改造起始演示文件时逐一登记原对象的 `remove`、`keep` 或 `evidence` 处置，由 `prepare` 生成清理副本。
6. 依次执行合同与结构校验、图像绑定检查、备注门禁、按模板装配、静态审计、起始页残留审计、PDF 与逐页 PNG 渲染，最后通过 `gatekeeper.py guard` 生成保留真实产物状态的 `result.json`。

**嵌套合同字段与失败保护**

JSON Schema 合同只把各层 `required` 数组中的键视为必填；`properties` 中未被本层 `required` 引用的键是可选键，缺席不产生合同缺失。嵌套 `required` 仅在父属性本身必填时递归生效。因此，若 `slides_meta` 必填且其内部 `required` 为 `["count"]`，缺少 `slides_meta.count` 会阻塞交付，而可选的 `slides_meta.audience` 缺席不会阻塞。非 Schema 合同仍支持 `required`、`required_fields`、`fields`、`name`/`field`、字符串或列表路径以及裸映射键。极小正反例见 `docs/contract-semantics.md`。

失败保护由多层门禁组成：`gatekeeper.py validate/build` 拒绝备注复述页面、`fact_checks` 未覆盖主张或正文要点等计划；`build` 记录计划与账本哈希，之后修改计划会使最终校验失效；`guard` 追加事实回查、图像绑定、渲染元数据与合同字段检查，任一未通过即把 `complete` 降为 `partial`。`guard` 还会检查最终 `finalize` 的退出码：若 `finalize` 失败或未写出 `result.json`，它以非零退出，将旧的 `result.json` 隔离为 `result.json.stale-*`，再写出 `status=failed` 的新结果，避免沿用旧的成功状态。删除对象后其 ID 被新对象复用时，残留审计比较对象签名；签名不同的合法复用记入 `id_reused`，签名相同的残留仍被阻断。

**复用、分发与边界**

复用时复制完整 Skill 目录，保持脚本相对位置不变，并按环境实际工具执行 PDF 提取、OCR、Office 导出和页面渲染。依赖为 Python 3.9+、`python-pptx>=0.6.21`、`Pillow>=9`、`pypdf>=3`；作者本地验证使用 `python-pptx 1.0.2`。标题、正文、图注和备注保持原生可编辑对象；论文图作为图片保留编号、图注、单位和条件，图像内部不可逐符号编辑。本版不自动把表格内容重建为原生表格，模板已有表格按保留或证据映射处理。公式为图片、字体替换、渲染器缺失和模板占位符不足均须如实记录，不得写成成功。

## 好效果

设计目标是在同论文、同模板、同软件版本、同页数约束下，减少段落搬运、图表错位、版式覆盖、旧对象残留、备注复述、构建后返工和不可复核的手工核对，并使每页主张与正文要点都有回查覆盖、图像裁剪可复核、渲染元数据可追溯、配对日志与交付件完整。`metrics.json` 与 `pairing.py` 可为平台对照重算耗时、人工修改页数和运行状态，不预填任何实测数值。

据作者本地记录，使用 `python-pptx 1.0.2` 修复了演示页重排的 `slide_id` 映射及测试夹具模板选择问题；修复后作者在本地实际跑通以下检查：

- `python3 scripts/run.py selftest`：检查版本号、完整装配与 `complete` 路径、空证据事实回查被拒绝、未清理起始页审计被拒绝，以及篡改计划或账本后降级为 `partial`。
- `python3 scripts/run.py reuse-selftest`：检查被删除的最高 `shape_id` 被新对象合法复用时通过，以及旧对象实际残留时被阻断。
- `python3 scripts/regress.py`：检查渲染元数据缺项、字体记录缺失、坏时间、模板哈希错配、事实覆盖缺正文要点、`skill` 缺失原生日志或交付件、`max` 页数弹性、同一原始输入不同清理副本通过，以及 `finalize` 失败后的旧结果隔离。
- `python3 scripts/e2e_selftest.py`：通过 `gatekeeper.py guard` 运行合成端到端链路，并验证强制失败后旧 `complete` 被隔离。

上述检查使用临时合成夹具，`e2e_selftest.py` 使用合成图像 PDF，不代表真实 Office 渲染、跨机字体表现或三个固定案例结果。本提交说明据作者本地记录转述，不声称本次文档编写重新执行过这些测试。当前没有平台固定案例对照、基础 Agent 结果、白板评分、端到端耗时或人工修改页数实测值，因此不能据此宣称质量增益或效率增益；正式效果须由平台在相同案例、模板和软件版本下运行比较。


发布附记（12 月 26 日）：研发阶段的公开情况以上线时为准，现已授权发布，链接见投稿包 GITHUB_URL.txt。随包创作轨迹为该项目一次独立 DeepSeek 作者修订会话，包含自有父稿或相关模块，并非全部研发会话。之后本地复核：失败时隔离旧状态、保留原合同与必填路径，未知值列明缺失；不借用旧运行的证据。仅为本地检查，不代表官方评测。
