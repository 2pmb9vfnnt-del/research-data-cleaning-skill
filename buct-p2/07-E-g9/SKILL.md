---
name: scientific-artwork-export-preflight
description: 按期刊 JSON 要求调用 Matplotlib 的 make_figure() 脚本，导出单页 TIFF、PDF 或 EPS，并重读实际成品生成 preflight.json、result.json；用于规范导出、预检判读和失败定位。
---

# 规范导出与文件检查

## 调用与产物

1. 确认要求 JSON 为 12 字段且作图脚本可信；`make_figure()` 无参返回 `matplotlib.figure.Figure`。脚本在自身目录导入执行，不是沙箱；勿运行未审阅或依赖外网、外部程序的代码。应使用新建空输出目录，以免旧文件干扰。
2. 在提交包根目录运行：

   ```sh
   python -X utf8 export_artwork.py requirements.json figure.py output
   ```

   三个参数依次为要求 JSON、作图脚本和输出目录。入口包含全部逻辑，离线运行，单例限 120 秒；仅使用标准库和预装 Matplotlib、NumPy、Pillow、PyMuPDF（`fitz`）、pypdf，不调用外部转换器、PostScript 解释器或 TeX，也不在运行时补写脚本。
3. 产物位于输出目录：`<file_name 的基名>`、`preflight.json`、`result.json`。源码以 `Path(file_name).name` 命名成品，故 `file_name` 须为单一文件名；`preflight.json.file` 仍写要求原值，两者应一致。目录不存在时会创建，但不会清理旧文件。
4. 退出码 0 只表示导出与量测流程完成，不代表 `all_pass` 为真。参数个数错误返回 2；其他非零多因 JSON 缺项、`make_figure()` 导入或执行失败、超时，可能没有新报告，不可沿用旧文件。`result.json` 只是 `success/all_pass/checks` 摘要，不是独立实测。

## 判读预检

- 必有 `format`、`width_mm`、`height_mm`、`file_size_mb`、`content_integrity`。TIFF 加 `dpi`、`color_mode`，要求 LZW 时加 `compression`；PDF/EPS 加 `fonts`、`min_line_width_pt`，含位图时加 `dpi`；禁止透明时加 `transparency`。源字形覆盖不足时另有 `glyph_coverage`，白底拼合异常写入 `content_integrity.measured`。
- `all_pass` 是 `checks` 所有 `pass` 的合取，包含上述附加项；只核题面列出的键不够。逐项读 `required`、`measured`、`pass`；失败时保留原值，说明键名、要求、实测与不确定性，不改数、不放宽门槛或擅改科研内容。
- 空文本源在 embed 下可报 `none (source has no text)` 并通过，不代表存在可嵌或已转曲文字。`min_line_width_pt` 的 `measured:null` 仅在源绘制亦无正描边时可通过；源有描边而未测得应失败。`dpi` 只为 TIFF 或确实含位图的 PDF/EPS 生成，无位图时不能推断。

## 输入与导出边界

- `journal` 仅备注；`format` 为 TIFF/PDF/EPS；`dpi` 为 300–1200；文件大小上限按 1,048,576 字节/MB 计。TIFF 用 `color_mode`（RGB/CMYK/Grayscale）和 `compression`（LZW 或 null），`fonts`、`min_line_width_pt` 为 null；PDF/EPS 需要 `fonts` 和 `min_line_width_pt`，不以 TIFF 颜色或压缩字段判定。
- 按宽度与限高等比缩放、居中留边，纳入 Figure/Axes 直接拥有且可见的非布局元素，尊重元素裁剪。`width_mm` 容差 ±0.5 mm，输入 `max_height_mm` 为高度上限，报告以 `height_mm` 记录实测高度。`transparency_allowed` 为布尔值，禁止透明时逐对象按 `c_out=alpha*c+(1-alpha)` 拼到白底；TIFF 和 EPS 始终不透明，仅允许透明的 PDF 可保留透明度。逐对象拼合不等同对任意多层叠色的视觉复原。
- **TIFF**：以目标 dpi 为基准真实渲染到目标像素画布，不放大已有栅格；按指定模式无损写入并写两轴 dpi 标签。`compression:null` 先用原始无损编码，超限才依次试 LZW、Deflate，仅在解码像素、模式和尺寸一致且更小时替换；指定 LZW 不换编码，超限仍失败。读回帧数、尺寸、dpi、模式、Alpha、边界与像素哈希，并核对最终绘制标签和描边计数；非 OCR。
- **PDF/EPS 共用**：禁用显式栅格化，保留矢量并补偿缩放后的线宽。`fonts:embed` 须嵌入可编辑的非 Type 3 字体且文字可提取；`outline` 须全部转为字形路径且无字体、无可提取文字。对绕开导出采样的原样位图，仅在不足轴最近邻重采样并保留仿射放置；`dpi` 按各次放置的两轴 `72×像素数/轴长(pt)` 最小值核验。这是输出采样密度，不恢复原生细节。
- **PDF**：以 100 dpi 渲染查空白与边缘，核对字体资源、文本字符多重集（含符号及数学字形）、可见文字轨迹、描边、图像放置和透明状态；非均匀变换的描边不能可靠折算时判未确认；禁止透明时不合并图像。**EPS**：不渲染整页，只查 DSC 边界框、页面变换与裁剪、图形状态栈、标记与纹理描边、Type 42 字体数据/校验和/`CharStrings`/`glyphshow` 反查及转曲填充路径；位图分开并核对矩阵与 RGB 字节。`structure_ok_no_renderer` 只表示结构通过。

## 失败定位与复核

- `format` 报 `PDF/<页数>`、`EPS/<页数>` 或 `unknown`，多指多页、文件头/边界框/解析异常，不能只看扩展名。宽高失败查 PDF 成品页框、EPS 边界框；TIFF 按两轴像素数与对应 dpi 换算毫米。
- `content_integrity.pass` 为假时按 `measured` 定位：`blank`、`too_small`、`edge_touch` 指空白、过小或边缘触线/裁边风险；TIFF 的 `pixels_or_pages_changed`、`drawn_text_mismatch`、`drawn_stroke_mismatch` 指成品与绘制记录不符；其余如 `replacement_glyph`、`text_missing`、`visible_glyphs_*`、`draw_parse`、`stroke_width_transform_unverified`、`structure`、`parse`、`no_drawing`、`empty_bbox`、`page_transform`、`outline_paths_unverified`、`text_in_outline` 等，应按原因修图或修正条件后重导。若为 `unverified: ...`（白底拼合失败）或出现 `glyph_coverage`，表示拼合或字体覆盖未确认，不能靠改报告通过。
- `fonts` 失败按 `Type3`、`unembedded`、`none`、`text_missing`、`glyphs_missing_or_unverified`、`visible_glyphs_*`、`text_in_outline` 查字体类型与嵌入、漏绘或提取不到、可见字形未核实、转曲后仍有文字或 EPS 路径未对上；先查源字体覆盖与数学字形。轮廓路径不等于可检索文字。
- `min_line_width_pt` 失败查低于下限、非均匀变换无法核验或源有描边而成品无描边；`null` 不是 0 pt。`transparency` 失败查 Alpha、软蒙版、透明绘制状态或无法判定；允许透明时无此键，但 TIFF/EPS 仍拼合。`file_size_mb` 不得改门槛：TIFF 按规则尝试无损编码；PDF/EPS 仅 EPS Level 3 位图可试 Flate，回解一致且更小才采用；若仍超限则报告失败，不擅自删减内容或降低分辨率。
- 复核时换新空目录重跑，确认三文件确由本次生成、报告 `file` 与目标名一致、`all_pass` 与所有 `pass` 的合取一致、`result.json` 与报告一致；必要时用 Pillow/PyMuPDF 独立重开核对页数、尺寸、字体/文本、透明与渲染。EPS 只有结构核验，不得声称外部软件兼容或视觉完整。预检只覆盖本脚本和当前 Matplotlib 后端，不是任意 PDF/EPS 的通用解析器；特殊字体、自动刻度、显式裁掉的文字、局部裁切、内部重叠、白底白字、极小字号，以及大幅面、高熵图的超时、内存或体积限制，仍需复核；未运行的软件和未验证的编辑能力不得声称已验证。
