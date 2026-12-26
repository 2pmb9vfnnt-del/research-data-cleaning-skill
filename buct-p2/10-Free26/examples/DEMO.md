# 离线接口示例，不是正式案例、答案或实测结果

仅在本地练习时，用以下命令在**空的练习目录**生成虚构便笺、仿例题面和一个有真实占位符的练习模板。正式运行绝不生成或替换输入。先按 WORK_ORDER.md 准备环境，把 `SKILL` 设为技能包绝对路径。

```bash
mkdir input work output
python -B - <<'PY'
from pathlib import Path
from pptx import Presentation
import pymupdf as pdf
p = Path('input')
(p/'case.json').write_text('{"case_id":"DEMO-LAB","output_contract":["pptx_path","pdf_path","page_evidence"]}',encoding='utf8')
(p/'task.md').write_text('Lab students, 1.5 minutes, 3 slides. Make an editable column chart and number all slides.',encoding='utf8')
Presentation().save(p/'template.pptx')
d = pdf.open(); page = d.new_page()
for i,line in enumerate(('Lamp check', 'One observation per lamp.', 'Table 1. A: 42 lux; B: 48 lux.', 'No replicate readings.')):
    page.insert_text((50,80+30*i),line,fontsize=16)
d.save(p/'note.pdf'); d.close()
PY
K="$SKILL/scripts/slidekit.py"
python -B "$K" index --pdf input/note.pdf --out work/reading
python -B "$K" inspect --case input/case.json --template input/template.pptx --out work/inventory.json --short
# 对照便笺、题面及清单：L1 标题页、L2 标题与内容、内容槽 1，均有页码槽。
python -B "$K" run --case input/case.json --work work --dest output --sources input --plan "$SKILL/examples/example.json"
```

**示意输出节选**（有实导、尚未复核，退出码 1）：

```json
{"case_id":"DEMO-LAB","status":"partial","pptx_path":"presentation.pptx","pdf_path":"presentation.pdf","main_result":{"page_count":3}}
```

打开 output 下的 PPTX 检查图表可编辑、数值和讲稿，查看 PDF 与 pages，读 handout.md、核对 page_map.json。实际对源和目视后复制 stderr 所指的 review-draft.json 为 work/reviews.json，照 WORK_ORDER.md 填复核，再执行：

```bash
python -B "$K" publish --case input/case.json --work work --dest output --reviews work/reviews.json
```

没有复核就保留部分状态。字体、模板版本、导出器、投影环境可能影响显示，不把示意片段作验收依据。
