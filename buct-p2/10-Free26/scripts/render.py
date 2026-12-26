"""Real PPTX export; object-local PDF checks independent of the renderer."""
import math
import shutil
import subprocess
import tempfile
import unicodedata as ud
from pathlib import Path

import pymupdf as pdf

from core import Unverifiable, check, read, sha, text, write
from office import open_deck, theme_values


def normalized(s):
    return ''.join(c for c in ud.normalize('NFKC', s) if not c.isspace() and c not in '\u00ad\u200b\ufeff')


def streams(page):
    # Separate columns won't interleave if characters in the shape's local rectangle
    # are considered first. Fall back to the complete PDF block stream for diagnosis.
    rows = []
    for b in page.get_text('rawdict', flags=pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES)['blocks']:
        for line in b.get('lines', []):
            chars = []
            for s in line['spans']:
                for c in s.get('chars', []):
                    chars.extend((x, c['bbox'], s['size'], s['font']) for x in normalized(c['c']))
            if chars:
                rows.append(chars)
    return rows


def union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def within(inner, outer, slack):
    return all((inner[i]-outer[i])*(1 if i < 2 else -1) >= -slack for i in range(4))


def rect_pt(box):
    return [box[0], box[1], box[0]+box[2], box[1]+box[3]] if box and None not in box else None


def locate(value, rows, box, claimed, bullet_fallback=False):
    if not value:
        return None
    indexed_rows = [[((i, j), c) for j, c in enumerate(row)] for i, row in enumerate(rows) if row]
    if bullet_fallback:
        indexed_rows = [line[1:] if line[0][1][0] in '•●▪◦' and line[0][1][0] not in value else line
                        for line in indexed_rows]
        indexed_rows = [line for line in indexed_rows if line]
    ordered = sorted(indexed_rows, key=lambda line: (round(min(c[1][1] for _,c in line)/4), min(c[1][0] for _,c in line)))
    local = [[(k, c) for k,c in line if not box or within(c[1], box, 4.5)] for line in ordered]
    matches = []
    for order in (local, indexed_rows, ordered):
        joined = [c for line in order for c in line]
        plain = ''.join(c[0] for _, c in joined)
        start = plain.find(value)
        while start >= 0:
            segment = joined[start:start+len(value)]
            keys = {k for k,_ in segment}
            # Repeated labels must match distinct occurrences. Parent tables and groups
            # use their cell labels rather than duplicate aggregate text.
            if not keys.intersection(claimed):
                bb = union([c[1] for _, c in segment])
                penalty = 0 if box is None else sum(max(0, (box[i]-bb[i])*(1 if i < 2 else -1)) for i in range(4))
                dist = 0 if box is None else math.hypot((bb[0]+bb[2]-box[0]-box[2])/2, (bb[1]+bb[3]-box[1]-box[3])/2)
                matches.append((penalty, dist, bb, segment, keys))
            start = plain.find(value, start+1)
        if matches and min(m[0] for m in matches) <= 4.5:
            break
    if not matches:
        return None
    _, _, bb, seg, ids = min(matches, key=lambda m: m[:2])
    claimed.update(ids)
    return {'pdf_box_pt': [round(x, 2) for x in bb], 'fonts': sorted({c[3] for _, c in seg}),
            'min_pdf_font_pt': round(min(c[2] for _, c in seg), 2)}


def overlap(a, b):
    if a is None or b is None:
        return 0
    inter = max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))
    den = max(0, a[2]-a[0]) * max(0, a[3]-a[1]) + max(0, b[2]-b[0]) * max(0, b[3]-b[1]) - inter
    return inter / den if den else 0


def zero_glyphs(page, clip=None):
    # Trace boxes are in unrotated page coordinates. Never infer lost text from u.
    missing = {}
    for span in page.get_texttrace():
        for u, gid, _, rect in span['chars']:
            if gid != 0 or (0 <= u <= 0x10ffff and (chr(u).isspace() or ud.category(chr(u)) == 'Cf')):
                continue
            if clip is None or clip.intersects(pdf.Rect(rect)):
                missing.setdefault(span['font'], []).append(rect)
    return missing


def guard_crop(page, clip, source):
    check(clip in page.rect and not clip.is_empty, '裁图必须在实际页矩形内')
    area = clip * page.derotation_matrix
    missing = zero_glyphs(page, area)
    if missing:
        evidence = {face: {'count': len(boxes), 'sample_boxes_unrotated_pt':
                    [[round(v, 2) for v in b] for b in boxes[:5]]} for face, boxes in missing.items()}
        raise Unverifiable(f'source_crop_glyph_zero: {source} p.{page.number+1} clip_pt_xyxy={list(clip)} '
                           f'{evidence}；裁区疑有缺字，停止使用。请核对原图或取得可靠源件，不猜补文字。')
    return area


def line_checks(page, rows, finding):
    # Include unassigned PDF text, e.g. inherited chrome and chart labels. Do not
    # infer collisions just from intersecting placeholder rectangles or whitespace.
    def crosses(a, b):
        return all(min(a[k+2], b[k+2]) - max(a[k], b[k]) >
                   max(.6, .25 * min(a[k+2]-a[k], b[k+2]-b[k])) for k in (0, 1))

    lines = [(union([c[1] for c in row]), i, row) for i, row in enumerate(rows, 1)]
    active = []
    for box, idx, row in sorted(lines, key=lambda x: x[0][1]):
        active = [item for item in active if item[0][3] > box[1]]
        for other, j, prev in active:
            if other[2] <= box[0] or box[2] <= other[0]:
                continue
            if any(crosses(a[1], b[1]) for a in row if a[1][3] > other[1] and a[1][1] < other[3] for b in prev):
                finding('pdf_line_overlap', {'id': f'lines:{j}+{idx}', 'name': 'PDF'},
                        lines=[{'excerpt': ''.join(c[0] for c in r)[:80], 'pdf_box_pt': [round(v, 2) for v in rect]}
                               for rect, r in ((other, prev), (box, row))])
        active.append((box, idx, row))

    # ActualText/ToUnicode can yield correct extracted words over .notdef glyphs.
    for face, boxes in zero_glyphs(page).items():
        finding('pdf_glyph_zero', {'id': 'font:' + face, 'name': face}, count=len(boxes),
                sample_boxes_pt=[[round(v, 2) for v in b] for b in boxes[:5]])
    # A whole text paint (including master text) may still extract *under* an image.
    # The reverse order is common for backgrounds and is not evidence of occlusion.
    paints = page.get_bboxlog()
    images = [(i, box) for i, (kind, box) in enumerate(paints) if kind == 'fill-image']
    for j, (kind, box) in enumerate(paints):
        if kind not in ('fill-text', 'stroke-text'):
            continue
        for i, image in images:
            if i > j and within(box, image, 0):
                finding('pdf_text_under_image', {'id': f'paint:{j}+{i}', 'name': 'PDF'},
                        text_box_pt=list(box), image_box_pt=list(image))
    return lines


def region_checks(ob, box, lines, minimum, finding, report):
    labels = []
    for bb, idx, row in lines:
        if within(bb, box, 2):
            if ob['kind'] == 'chart':
                labels.append({'text': ''.join(c[0] for c in row)[:80], 'pdf_box_pt': [round(v, 2) for v in bb],
                               'min_pt': round(min(c[2] for c in row), 2)})
        elif any(within(c[1], box, 0) for c in row):
            finding('pdf_line_crosses_object', ob, line=idx, excerpt=''.join(c[0] for c in row)[:80],
                    pdf_box_pt=[round(v, 2) for v in bb], object_box_pt=box)
    if ob['kind'] == 'chart':
        # Even a chart with entirely legible extracted lines can have silently
        # dropped a category to fit. Require separate occurrences, not substrings.
        available = [normalized(line['text']) for line in labels]
        absent = []
        for hint in ob.get('chart_labels', []):
            value = normalized(hint['text'])
            if value in available:
                available.remove(value)
            else:
                absent.append(hint)
        if absent or not labels:
            finding('chart_labels_unverified', ob, missing=absent, extracted_lines=len(labels))
    if labels:
        report.setdefault('chart_region_text', []).append({'id': ob['id'], 'lines': labels})
        low = min(x['min_pt'] for x in labels)
        if low < minimum:
            finding('chart_region_below_floor', ob, measured_pt=low, floor_pt=minimum)


def compare(pdf_path, mapping, minimum, png_dir=None, model=None):
    check(mapping['pages'], '无映射页面')
    pdf.TOOLS.set_small_glyph_heights(True)
    report = []
    with pdf.open(pdf_path) as doc:
        check(len(doc) == len(mapping['pages']), f'实际导出 {len(doc)} 页，不等于 PPTX {len(mapping["pages"])} 页')
        for i, (page, m) in enumerate(zip(doc, mapping['pages']), 1):
            w, h = mapping['size_pt']
            actual = page.rect
            check(abs(actual.width/w-1) <= .015 and abs(actual.height/h-1) <= .015 and not page.rotation,
                  f'导出第 {i} 页尺寸、方向不符，可能不是对应的幻灯片')
            px = page.get_pixmap(matrix=pdf.Matrix(min(2, 1440/w), min(2, 1440/w)), alpha=False)
            check(px.color_topusage()[0] < .9999,
                  f'导出第 {i} 页视觉为空或纯色')
            if png_dir is not None:
                px.save(str(png_dir / f'page-{i:02d}.png'))
            rows = streams(page)
            pdf_images = [list(x['bbox']) for x in page.get_image_info()]
            images={}
            if model is not None:
                added={c['object_id'] for c in m['changes'] if c['op']=='image'}
                images={s.shape_id:s for s in model.slides[i-1].shapes if s.shape_id in added}
            claimed = set()
            r = {'id': m['id'], 'page': i, 'objects': [], 'issues': [], 'observations': [],
                 'pdf_fonts': list(dict.fromkeys(x[3] for x in page.get_fonts(full=True))), 'pdf_image_rects': pdf_images}
            def finding(code, ob, **kw):
                r['issues'].append({'code': code, 'id': ob['id'], 'name': ob['name'], **({'cell':ob['cell']} if 'cell' in ob else {}), **kw})
            lines = line_checks(page, rows, finding)
            work = []
            pixinfo=None
            for ob in m['objects']:
                if ob['kind'] in ('table', 'chart', 'picture') and ob['parent_id'] is None and not ob.get('rotation'):
                    box = rect_pt(ob['box_pt'])
                    if box:
                        scaled = [v * (actual.width/w if k % 2 == 0 else actual.height/h) for k, v in enumerate(box)]
                        region_checks(ob, scaled, lines, minimum, finding, r)
                if text(ob.get('text')):
                    work.append((ob, ob['text']))
                if ob.get('cells'):
                    for row_num,row in enumerate(ob['cells']):
                        for col_num,v in enumerate(row):
                            if text(v):
                                cell = ob | {'cell':[row_num,col_num]}
                                if ob.get('cell_frames_pt'):
                                    cell['box_pt']=ob['cell_frames_pt'][row_num][col_num]
                                work.append((cell,v))
                picture_box = rect_pt(ob['box_pt']) if ob['kind'] == 'picture' else None
                if picture_box and ob['id'] in images and not ob.get('rotation'):
                    from figures import raster_witness
                    try:
                        if pixinfo is None:
                            pixinfo=page.get_image_info(hashes=True,xrefs=True)
                        res=raster_witness(page,px,images[ob['id']].image.blob,scaled,pixinfo,overlap)
                    except Exception as exc:
                        res={'state':'unavailable','detail':str(exc)}
                    r.setdefault('raster_checks',[]).append({'id':ob['id'],**res})
                    if res['state']!='sampled' or res['decoded_rgb_equal'] is False:
                        finding('check_raster_transfer',ob,state=res['state'],rgb_equal=res['decoded_rgb_equal'] if 'decoded_rgb_equal' in res else None)
                    if res.get('max_tile_mae',0)>24 or res.get('mean_abs_rgb',0)>8 or res.get('later_paint_deltas'):
                        finding('check_visible_figure',ob,max_tile_mae=res['max_tile_mae'],tile_xy=res['tile_xy'])
                if picture_box and ob['parent_id'] is None and not ob.get('rotation') and max((overlap([picture_box[0]*actual.width/w, picture_box[1]*actual.height/h, picture_box[2]*actual.width/w, picture_box[3]*actual.height/h], b) for b in pdf_images), default=0) < .72:
                    finding('picture_without_matching_pdf_image_box', ob, box_pt=ob['box_pt'])
            for ob, value in sorted(work, key=lambda x: -len(normalized(x[1]))):
                box = rect_pt(ob['box_pt']) if ob['parent_id'] is None and not ob.get('rotation') else None
                if box:
                    box = [box[0]*actual.width/w, box[1]*actual.height/h,
                           box[2]*actual.width/w, box[3]*actual.height/h]
                if 'expected_slide_number' in ob:
                    # A dynamic field cache is not the PDF text. No page-wide fallback:
                    # require exactly one whole, unused numeric line inside the placeholder.
                    value = ob['expected_slide_number']
                    hits = [(j, row) for j, row in enumerate(rows) if box and
                            within(union([c[1] for c in row]), box, 0) and ''.join(c[0] for c in row) == value]
                    if len(hits) != 1 or any((hits[0][0], k) in claimed for k in range(len(value))):
                        finding('slide_number_mismatch', ob, cached=ob['text'], expected=value, box_pt=box)
                        continue
                    j, row = hits[0]
                    claimed.update((j, k) for k in range(len(row)))
                    hit = locate(value, [row], box, set())
                    hit['cached_field'] = ob['text']
                else:
                    hit = locate(normalized(value), rows, box, claimed)
                    if not hit and '\n' in value and 'cell' not in ob:
                        # LO emits bullets as their own row or first glyph of a CJK row.
                        hit = locate(normalized(value),rows,box,claimed,bullet_fallback=True)
                        if hit:
                            hit['mode']='omit_leading_automatic_bullets'
                if hit and 'cell' in ob:
                    hit['cell']=ob['cell']
                if not hit:
                    finding('text_not_located', ob, text_excerpt=value[:120])
                    continue
                r['objects'].append({'id': ob['id'], 'text_excerpt': value[:120], **hit})
                if box and not within(hit['pdf_box_pt'], box, 4.5):
                    finding('text_outside_own_box', ob, expected=box, actual=hit['pdf_box_pt'])
                if hit['min_pdf_font_pt']+0.8 < minimum:
                    finding('pdf_font_below_floor', ob, measured_pt=hit['min_pdf_font_pt'], floor_pt=minimum)
            r['observations'].append('行间相交、跨框、图区字号与零字形仅为复核线索；不保证无遮挡、无替换、图像像素、组合内部版式或科学含义正确')
            report.append(r)
    return report


def export(run, *, renderer=None, deadline=120, native=None, tool=None, native_pptx_sha=None):
    deck = run / 'presentation.pptx'
    spec = read(run / 'work_order.json')
    mapping = read(run / 'page_map.json')
    deck_sha = sha(deck)
    pdf_path = run / 'presentation.pdf'
    folder = run / 'pages'
    check(not pdf_path.exists() and not folder.exists(), '导出须在新运行中，拒绝混用旧 PDF/PNG')
    if native:
        check(text(tool) and native_pptx_sha == deck_sha, '外部导出须给引擎名称/版本和导出时输入 PPTX 的 SHA-256')
        check(native.is_file() and native.stat().st_size > 0, '外部实际 PDF 不存在')
        shutil.copy2(native, pdf_path)
        engine = {'name_version': tool, 'provenance': 'operator_reported_native_export', 'source_pdf_sha256': sha(native)}
    else:
        exe = renderer or shutil.which('soffice') or shutil.which('libreoffice')
        if not exe:
            raise Unverifiable('无可用 PPTX→PDF 导出器，已保留 PPTX；环境若提供原生导出，可用 native 入口接入')
        profile = run / 'lo-profile'
        profile.mkdir()
        profile_arg = f'-env:UserInstallation={profile.resolve().as_uri()}'
        # Avoid JPEG recompression of scientific line art and downsampling small labels.
        pdf_filter = ('pdf:impress_pdf_Export:{"UseLosslessCompression":{"type":"boolean","value":"true"},'
                      '"ReduceImageResolution":{"type":"boolean","value":"false"}}')
        proc = subprocess.run([exe, profile_arg, '--headless', '--convert-to', pdf_filter, '--outdir', str(run), str(deck)],
                              capture_output=True, text=True, timeout=deadline)
        (run / 'export.log').write_text(f'exit={proc.returncode}\n{proc.stdout}\n{proc.stderr}', encoding='utf-8')
        check(proc.returncode == 0 and pdf_path.is_file(), 'LibreOffice 未实际生成 PDF；见 export.log')
        try:
            with tempfile.TemporaryDirectory(dir=run) as tmp:
                version_profile = f'-env:UserInstallation={Path(tmp).as_uri()}'
                ver = subprocess.run([exe, version_profile, '--headless', '--version'],
                                     capture_output=True, text=True, timeout=7).stdout.strip()
        except subprocess.SubprocessError:
            ver = 'version unavailable'
        engine = {'name_version': ver or Path(exe).name, 'provenance': 'local LibreOffice conversion',
                  'requested_filter': pdf_filter}
    folder.mkdir()
    deck_model = open_deck(deck)
    rows = compare(pdf_path, mapping, float(spec.get('min_font_pt', 12)), folder,deck_model)
    for row, slide, mapped in zip(rows, deck_model.slides, mapping['pages']):
        f = theme_values(slide.slide_layout.slide_master)['fonts']
        requested = {v for family in f.values() for v in family.values() if v}
        requested.update(face for o in mapped['objects'] for face in o.get('explicit_faces', []) if face and not face.startswith('+'))
        row['font_candidates'] = sorted(requested)
        row['observations'].append('font_candidates 含主题定义与直接写入字体；不是每个字形实际使用字体，不能由候选/导出家族不等直接判替换')
    write(run / 'render.json', {'pptx_sha256': deck_sha, 'page_map_sha256': sha(run / 'page_map.json'),
          'pdf_sha256': sha(pdf_path), 'pages': [{'file': p.name, 'sha256': sha(p)} for p in sorted(folder.glob('*.png'))],
          'engine': engine, 'pdf_parser': pdf.__version__, 'audit': rows})
