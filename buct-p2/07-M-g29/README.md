# 依赖与运行

Python 3.10+。必需：`matplotlib`、`numpy`、`Pillow`、`PyMuPDF`。EPS 渲染、文字提取和几何解释还需要本地 `gs`（Ghostscript）。脚本不联网安装，不声明对未运行软件的兼容性。

```bash
python export_artwork.py requirements.json figure.py out
```

初次导出通常返回 `2`，因为视觉检查待复核。打开 `out/render.png` 填写八项 `review.json`，再执行：

```bash
python export_artwork.py --review out --confirm-visual review.json
python export_artwork.py --review out --reject-visual "底部 x 轴标签被裁切"
```

## 输出

- `out/<file_name>`：目标 TIFF、PDF 或 EPS；
- `out/preflight.json`：逐项 `required`、`measured`、`pass`、状态、方法和证据；
- `out/result.json`：带 `convention: "local-fallback"` 的本地结果，不冒充未公开的平台规范；若环境提供约定，应替换 `write_result()`；
- `out/render.png`、`out/render_alpha.png`、`out/reference.png`：运行时证据，不属于提交包。

## 配置映射

`ALIASES` 支持 `file_name`、`format`、`width`、`height`、`unit`、`width_unit`、`height_unit`、`dpi`、`color_mode`、`compression`、`transparent`、`line_width_pt`、`font_family`、`font_embedding`、`font_type`、`editable_text`、`vector`、`max_file_size`、`min_file_size`、`tolerances`。未识别字段使配置失败。容差只接受 `length_mm`、`length_in`、`dpi`、`line_width_pt`、`image_dpi`。

TIFF 必须给出 DPI。PDF 压缩支持 `none`、`deflate`；TIFF 支持 `none`、`lzw`、`deflate`、`packbits`、`jpeg`；EPS 当前导出路径不压缩，非 `none` 要求在配置阶段阻塞。Type 1 字体、PDF/EPS 的 CMYK、EPS 的 alpha 透明在配置阶段阻塞。TIFF 要求矢量或字体属性也阻塞。

## 线宽检查口径

配置含 `tolerances.line_width_pt` 时，PDF、EPS 和 TIFF 按该点值容差比较。未含该容差时：PDF 要求每条实际有效描边宽度与要求值严格数值相等；EPS 由 Ghostscript 解释为临时 PDF 后同样严格比较；TIFF 将目标点宽和实测像素宽分别以 `floor(N+0.5)` 量化后比较，状态为 `estimated`。报告记录样本数、目标像素和估计方法。无容差严格相等可能拒绝仅有序列化末位差异的文件。TIFF 量化只证明像素化结果与目标相符，不证明原生点宽；无法隔离线段或解析宽度时仍为未测量。

## EPS 检查口径

EPS 的字典、过程、字体和图形状态由 Ghostscript 解释：最终 EPS 由 `png16m` 渲染，另由 `pngalpha` 渲染透明度证据，并由 `pdfwrite` 生成临时 PDF 测量实际有效路径宽度、矢量对象、内嵌图像显示几何和有效 DPI。临时 PDF 不作为交付物，解释器名称与版本写入报告。颜色、压缩过滤器从最终 EPS 页面正文静态扫描。

字体资源按 PostScript `begin/end` 作用域解析字体字典，识别 `/FontType`、Type 1/42 的 `/FontFile`、`/FontFile2`、`/FontFile3`、Type 42 的 `/sfnts` TrueType 数据以及 Type 3 字形程序。未闭合作用域、缺少 `/FontType` 或无法确认嵌入证据时记为未测量。命名颜色空间、图案、内联图像颜色空间或压缩流遮挡颜色扫描时记为未测量。

物理尺寸优先读取 `%%HiResBoundingBox`：配置给出长度容差时按配置值比较，无配置长度容差时要求归一化英寸严格数值相等。仅存在整数 `%%BoundingBox` 时，配置给出长度容差的可按该容差比较；未配置长度容差时，1/72 in 的整数量化精度不足以支持严格判定，物理尺寸记未测量并阻断，不把 1/72 in 当作默认容差。

## 文本与矢量检查

可编辑文本要求时，保留重复的源文字条目，统计每个归一化源文字的出现次数，并与最终文件的 span、line、block 三级文本逐级完整等值匹配；某一级存在时使用该级计数。命中次数少于源出现次数即失败，无法形成对应层级时未测量。提取调用异常或存在 mathtext 时，可编辑文本检查未测量，不把空提取结果判作缺字。该做法能拦截相同文字中仅一份保留为文本的情况，但相邻文字被提取器合并成不同层级时可能保守失败。

未要求可编辑文本时，文本提取与源文字匹配仅输出带 `diagnostic: true` 的诊断项，不参与 `all_pass`；视觉完整的转曲文字不会因提取为空而阻断，缺字仍由最终渲染和八项视觉复核判断。

要求矢量时，源图无可见位图而最终出现位图判失败。源图已有位图时，先计算每个最终内嵌图像与源位图显示矩形的容差内候选（归一化矩形误差阈值 0.02），仅当源侧和最终侧均唯一对应时才配对；缺失图像、额外图像、几何不可用、源或最终侧多候选分别判失败或未测量。全部匹配后检查最终路径和文本是否存在。源图可见矢量图元数大于零时，若最终有效绘制路径数为零则失败；若路径数少于源图可见矢量图元数，属于数量缺口，`vector_retention` 记未测量并阻断，不以非零路径放行。源图仅有文字而无矢量图元时，文本保留可作为依据。记录路径数风险，但该检查不能证明逐路径对应，也不能排除矢量像素被覆盖写入几何相同的源位图；面积求和可能因重叠而高估，报告标明为上界估计。

## 失败报告与边界

配置已知而构建或导出失败时，报告仍为全部必需检查项生成 `unmeasured` 条目，`measured` 为 `null`、`pass` 为 `false`，并保留错误信息。格式流程提前中止后，配置要求的其余检查也逐项补为未测量。未知配置字段时无法确定必需集合，报告保留空检查列表和配置错误。

PDF 颜色扫描按页面与 Form XObject 内容流中的 `Do` 资源类型区分图像和 Form：图像检查实际颜色空间，Form 递归展开；资源缺失、循环引用、无法展开的 Form、图案内部、渐变网格、命名颜色空间或内联图像按未测量并阻断。EPS 静态颜色扫描不能识别隐藏在其他过程或压缩流中的对象。不声明与未运行软件兼容，不恢复原生图像细节，不把自动预检表述为出版合规认证。
