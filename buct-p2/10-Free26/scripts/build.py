"""Compile the work ticket without changing original materials."""
from math import isfinite

import pymupdf as pdf
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR
from pptx.enum.chart import XL_CHART_TYPE
from pptx.chart.data import CategoryChartData
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Pt

from core import Missing, Unverifiable, check, read, require_file, sha, text, write
from office import (CHROME, catalog, has_text_body, uses_local_colors, import_masters, lineage, lname, obj, open_deck,
                    opc_check, ph_id, ph_kind, place_picture, rect, refs, remove, retarget,
                    set_text, shape_sig, walk, xfrm, xmlsig)
from render import guard_crop
from recipe import resolve
from evidence import page_probe, link_facts, verify_pairs
from geometry import attach_frame, slide_number, move
from chart_fonts import label_hints, require_private_chart, size_chart


def origin(ref, root, cache):
    check(isinstance(ref, dict) and text(ref.get('locator')), '证据必须有 file 与实际 locator')
    p = require_file(root, ref.get('file'))
    i = ref.get('page')
    if i is not None:
        check(type(i) is int and i > 0, 'page 采用文件 1 起始页码')
    if p not in cache:
        entry = {'sha256': sha(p)}
        try:
            if p.suffix.lower() == '.pdf':
                with pdf.open(p) as doc:
                    if doc.needs_pass or not len(doc):
                        raise ValueError('PDF 未解锁或无页')
                    entry['pdf_pages'] = len(doc)
            elif p.suffix.lower() in ('.txt', '.md', '.csv', '.json', '.tsv'):
                check(p.read_text(encoding='utf-8-sig').strip(), '空文本')
        except Exception as exc:
            raise Missing(f'源不可读 ({ref["file"]}): {exc}') from exc
        cache[p] = entry
    n = cache[p].get('pdf_pages')
    if n is not None:
        check(i is not None and i <= n, f'PDF 定位缺实际页码或超范围 (1–{n}): {ref}')
    return dict(ref, **cache[p])


def layout_map(masters):
    return {str(l.part.partname).lstrip('/'): l for m in masters for l in m.slide_layouts}


def bounding(box, dims, label):
    check(isinstance(box, list) and len(box) == 4 and all(type(v) in (int, float) for v in box),
          f'{label}: 须给版心内 [x,y,w,h] pt')
    x, y, w, h = box
    check(w > 0 and h > 0 and x >= -0.05 and y >= -0.05 and x+w <= dims[0]+0.05 and y+h <= dims[1]+0.05,
          f'{label}: 新增/改写元素越界：{box}, 画布 {dims}')
    return box


def norms(slide):
    bg = slide._element.cSld.find(qn('p:bg'))
    cm = slide._element.find(qn('p:clrMapOvr'))
    return {'showMasterSp': slide._element.get('showMasterSp', '1'),
            'show': slide._element.get('show', '1'),
            'background': xmlsig(bg) if bg is not None else None,
            'color_map': xmlsig(cm) if uses_local_colors(slide) else None}


def relevant(s):
    return not s.is_placeholder or (ph_kind(s) not in CHROME and
           ((has_text_body(s) and text(s.text_frame.text)) or s.has_table or s.has_chart or hasattr(s, 'image')))


def slot_shape(slide, selector, layout_row):
    if selector == 'number':
        ids = [o['ph'] for o in layout_row['objects'] if o.get('ph_code')==int(PP_PLACEHOLDER.SLIDE_NUMBER)]
        check(len(ids)==1, '缺唯一真实页码占位符；勿假设母版必有页码')
        selector=ids[0]
    if selector in ('title', 'body', 'picture'):
        ids = layout_row['slots'][selector]
        check(ids, f'此真实版式缺 {selector} 占位符，请指定 ph 或显式 box_pt')
        selector = ids[0]
    matches = [s for s in slide.placeholders if str(ph_id(s)) == str(selector)]
    if not matches:
        # An adapted slide may omit a declared placeholder. Restore it from real layout.
        templates = [s for s in slide.slide_layout.placeholders if str(ph_id(s)) == str(selector)]
        if len(templates) == 1:
            slide.shapes.clone_placeholder(templates[0])
            matches = [s for s in slide.placeholders if str(ph_id(s)) == str(selector)]
    check(len(matches) == 1, f'找不到唯一真实占位符 {selector}')
    return matches[0]


def remove_slides(deck, original, chosen, remap, source_mode, changes):
    lst = deck.slides._sldIdLst
    by_id = {int(e.get('id')): e for e in lst}
    removed = [s for s in original if s.part not in {x.part for x in chosen}]
    removed_parts = {s.part for s in removed}
    old_ids = {s.slide_id for s in removed}
    wanted = [by_id[s.slide_id] for s in chosen]
    old_rids = {by_id[s.slide_id].get(qn('r:id')) for s in removed}
    for e in list(lst):
        lst.remove(e)
    for e in wanted:
        lst.append(e)
    # Remove entries pointing to removed default/demo slides, not target data.
    for e in list(deck._element.iter()):
        if e.getparent() is None:
            continue
        if lname(e) == 'sld' and e.get(qn('r:id')) in old_rids:
            e.getparent().remove(e)  # custom show entry
        if lname(e) == 'sldId' and e.get('id') in {str(x) for x in old_ids}:
            e.getparent().remove(e)  # section reference
    for rid in old_rids:
        check(rid not in refs(deck._element), f'起始演示扩展仍引用被弃页关系 {rid}')
        deck.part.rels.pop(rid)
    for s in chosen:
        for part in [s.part] + ([s.notes_slide.part] if s.has_notes_slide else []):
            for rid, rel in list(part.rels.items()):
                if not rel.is_external and rel.target_part in removed_parts:
                    # A visible internal link can be retargeted only by explicit mapping.
                    n = next(i for i, x in enumerate(original, 1) if x.part is rel.target_part)
                    if rid in refs(part._element):
                        target = remap.get(str(n))
                        check(target, f'保留页对象跳转到弃页 {n}；保留该页或显式 link_redirect')
                        from pptx.opc.package import _Relationship
                        part.rels._rels[rid] = _Relationship(part.partname.baseURI, rid, rel.reltype, 'Internal', target.part)
                        changes.append({'op': 'redirect_slide_link', 'from_old_index': n, 'to_slide_id': target.slide_id})
                    else:
                        part.rels.pop(rid)
    if removed:
        changes.append({'op': 'discard_demo_slides' if source_mode == 'template' else 'drop_authorized_slides',
                        'starting_slide_ids': sorted(old_ids)})


def update_existing(slide, cfg, next_layout, changes):
    inv = {s.shape_id: (s, parent) for s, parent in walk(slide.shapes)}
    keep, delete = set(cfg.get('keep', [])), set(cfg.get('delete', []))
    edited = {a['id'] for a in cfg.get('actions', []) if 'id' in a}
    check(not ((keep & delete) or (keep & edited) or (delete & edited)), '对象的 keep/delete/改写互斥')
    check((keep | delete | edited) <= inv.keys(), '存在未知对象 id；读 inspect.start.slides')
    preserve_children = keep | {a['id'] for a in cfg.get('actions', []) if a.get('op')=='place' and 'id' in a}
    def ancestor(sid, selected):
        parent = inv[sid][1]
        while parent is not None:
            if parent in selected:
                return parent
            parent = inv[parent][1]
        return None
    for sid, (s, _) in inv.items():
        if ancestor(sid, delete) is not None:
            check(sid not in keep | delete | edited, f'对象 {sid} 在已删除组内，勿另行处置')
        elif sid not in keep | delete | edited and ancestor(sid, preserve_children) is None:
            check(not relevant(s), f'旧对象 {sid}「{s.name}」无 keep/delete/id 工单')
    for sid in delete:
        remove(inv[sid][0])
        changes.append({'op': 'delete', 'id': sid, 'name': inv[sid][0].name})
    for sid, (s, _) in inv.items():
        if sid not in keep | delete | edited and ancestor(sid, preserve_children | delete) is None and s.is_placeholder and ph_kind(s) not in CHROME:
            remove(s)  # empty placeholder, can be cloned when a new action needs it
    if slide.slide_layout.part is not next_layout.part:
        new_ph = {ph_id(s): s for s in next_layout.placeholders}
        used = set()
        requested = {int(k): v for k, v in cfg.get('ph_map', {}).items()}
        check(set(requested) <= {s.shape_id for s in slide.placeholders}, 'ph_map 只能映射剩余的占位符 id')
        for s in list(slide.placeholders):
            sid, old_index, typ = s.shape_id, ph_id(s), ph_kind(s)
            if sid in requested:
                index = requested[sid]
            elif old_index in new_ph and ph_kind(new_ph[old_index]) == typ:
                index = old_index
            else:
                same = [k for k, v in new_ph.items() if ph_kind(v) == typ and k not in used]
                if not same and typ in CHROME:
                    remove(s)
                    changes.append({'op': 'remove_unmapped_chrome', 'id': sid, 'old_ph': old_index})
                    continue
                check(len(same) == 1, f'旧占位符对象 {sid} 无唯一同型目标；ph_map 或删后新建')
                index = same[0]
            # Cross-role remapping is opt-in and only for compatible text PH pairs.
            if sid in requested and index in new_ph and typ!=ph_kind(new_ph[index]):
                phpair={typ,ph_kind(new_ph[index])}
                check(sid in edited and has_text_body(s) and phpair in (
                      {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE},
                      {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}),
                      '跨类型 ph_map 只允许显式编辑的标题对或正文/内容对')
                old_ph=next(s._element.iter(qn('p:ph')))
                new_slot=next(new_ph[index]._element.iter(qn('p:ph')))
                old_ph.set('type',new_slot.get('type','obj'))
                changes.append({'op':'retype_text_placeholder','id':sid,'from':str(typ),'to':str(ph_kind(new_ph[index]))})
                typ=ph_kind(new_ph[index])
            check(index in new_ph and ph_kind(new_ph[index]) == typ and index not in used,
                  f'占位符 {sid} 映射冲突/异型 {index}')
            used.add(index)
            if index != old_index:
                ph = next(s._element.iter(qn('p:ph')))
                ph.set('idx', str(index))
                changes.append({'op': 'remap_placeholder_idx', 'id': sid, 'old_ph': old_index, 'new_ph': index})
                check(sid not in keep, f'旧占位符 {sid} idx 变化；用显式 id 文本改写，勿声明不变 keep')
        retarget(slide, next_layout)
        changes.append({'op': 'relink_layout', 'layout': str(next_layout.part.partname)})
    clear = cfg.get('inherit_template', False)
    if clear:
        for parent, tag in ((slide._element.cSld, 'p:bg'), (slide._element, 'p:clrMapOvr')):
            if tag == 'p:clrMapOvr' and not uses_local_colors(slide):
                continue
            node = parent.find(qn(tag))
            if node is not None:
                parent.remove(node)
                changes.append({'op': 'clear_local_override', 'key': tag})
        for key in ('showMasterSp', 'show'):
            if key in slide._element.attrib:
                del slide._element.attrib[key]
                changes.append({'op': 'clear_local_override', 'key': key})
    return sorted(sid for sid, (s, _) in inv.items() if sid not in delete | edited and ancestor(sid, delete) is None and (sid in keep or ancestor(sid, preserve_children) is not None))


def crop_text_scale(src, sheet, geometry, pixels):
    # Estimate only for a PDF crop at the recorded resolution. Raster-only
    # labels and vector outlines have no extractable point size.
    if src.suffix.lower() != '.pdf':
        return None
    clip = pdf.Rect(sheet['clip_pt_xyxy'])
    dpi = float(sheet['dpi'])
    with pdf.open(src) as doc:
        page = doc[sheet['page']-1]
        guard_crop(page, clip, src.name)  # recheck even for an older, hash-bound PNG
        if any(abs(n * dpi / 72 - px) > 2 for n, px in zip((clip.width, clip.height), pixels)):
            return None
        from figures import edges
        split,spans=edges(page,clip)
    if spans:
        size,example=spans[0]
        return {'example':example,'source_pt':round(size,2),'possible_cut_lines':split[:20],
                'estimated_min_pt':round(size*geometry[2]*dpi/(pixels[0]*72),2)}


def apply_action(slide, a, row, root, cache, dims, minimum, lookup):
    typ = a.get('op', 'text')
    check(sum(k in a for k in ('id', 'ph', 'box_pt')) == 1, '每项只选 id / ph / box_pt 之一')
    sh = lookup.get(a['id']) if 'id' in a else slot_shape(slide, a['ph'], row) if 'ph' in a else None
    check('id' not in a or sh is not None, f'未找到原对象 {a.get("id")}')
    if typ == 'chart_font':
        require_private_chart(sh, a)
    if a.get('inherit_geometry'):
        check(sh is not None and sh.is_placeholder and 'id' in a, 'inherit_geometry 只用于原占位符改写')
        x = xfrm(sh)
        if x is not None:
            x.getparent().remove(x)
    if sh is not None and 'id' not in a:
        check(not relevant(sh), f'ph {ph_id(sh)} 已有内容；先显式用 id 处置旧对象')
    box = a.get('box_pt') if sh is None else rect(sh)
    # For edited group children the coordinates are group-local, not slide space.
    group_child = sh is not None and sh._element.getparent().tag == qn('p:grpSp')
    override=a.get('frame_pt')
    prior=box
    if override is not None:
        check(sh is not None and sh.is_placeholder and not group_child and typ in ('image','text','table','chart','number')
              and not a.get('inherit_geometry') and 'fit_width_pt' not in a,
              'frame_pt 仅在顶层槽位动作上单独使用，不与其他几何开关叠加')
        box=bounding(override,dims,'frame_pt')
    if not group_child and typ!='place':
        bounding(box, dims, a.get('id', a.get('ph', typ)))
    change = {'op': typ, 'previous_id': sh.shape_id if sh is not None else None,
              'slot': ph_id(sh) if sh is not None else None}
    if override is not None:
        change.update(original_slot_pt=prior,frame_pt=box,authorization=origin(a.get('authorization'),root,cache))
        if typ in ('text','number'):
            sh.left,sh.top,sh.width,sh.height=(Pt(v) for v in box)
    if 'fit_width_pt' in a:
        check(typ == 'image' and sh is not None and not group_child and ph_kind(sh) == PP_PLACEHOLDER.PICTURE,
              'fit_width_pt 仅允许真实顶层图片占位符')
        width = a['fit_width_pt']
        check(type(width) in (int, float) and width > box[2], 'fit_width_pt 必须是授权放宽后的容器总宽度')
        change['original_container_pt'] = box
        box = bounding([box[0] - (width - box[2])/2, box[1], width, box[3]], dims, a.get('alt'))
    target_slot=None
    if typ in ('table','chart') and sh is not None:
        check('ph' in a and sh.is_placeholder and sh._element.tag==qn('p:sp'),'新表图用空 ph 或 box_pt')
        target_slot,sh=sh,None
    if typ=='place':
        check('id' in a and set(a)=={'op','id','to_pt','authorization'},'place: 需原 id、to_pt 和 authorization')
        change['authorization']=origin(a['authorization'],root,cache)
        change.update(move(sh,bounding(a['to_pt'],dims,a['id'])))
    elif typ=='number':
        check(a.get('ph')=='number','number 仅用 ph:number')
        size=a.get('size_pt')
        check(size is None or (type(size) in (float,int) and minimum<=size<=120),'页码字号无效')
        slide_number(sh,size)
    elif typ == 'text':
        if sh is None:
            sh = slide.shapes.add_textbox(*(Pt(v) for v in box))
        fallback = 'box_pt' in a
        size = a.get('size_pt', max(minimum, 26 if a.get('role') == 'title' else 18) if fallback else None)
        if 'id' in a and a.get('reset_style'):
            tf = sh.text_frame
            # Paragraph reset alone leaves old per-level defaults ahead of the new layout.
            if sh.is_placeholder:
                local = tf._txBody.find(qn('a:lstStyle'))
                if local is not None:
                    local.clear()
            for p in tf.paragraphs:
                for tag in ('a:pPr', 'a:endParaRPr'):
                    prop = p._p.find(qn(tag))
                    if prop is not None:
                        p._p.remove(prop)
            change['reset_style'] = True
        set_text(sh, a['text'], {'size_pt': size, 'min_font_pt': minimum}, 'id' in a and not a.get('reset_style'))
    elif typ == 'edit_runs':
        check('id' in a and sh.has_text_frame, 'edit_runs 只接受原生文本 id')
        seen = set()
        for edit in a['edits']:
            pi, ri = edit['paragraph'], edit['run']
            check(type(pi) is int and type(ri) is int and min(pi,ri) >= 0 and (pi,ri) not in seen, 'run 坐标必须是唯一的 0 起始索引')
            seen.add((pi,ri))
            run = sh.text_frame.paragraphs[pi].runs[ri]
            check(run.text == edit['before'] and isinstance(edit['after'], str), 'run 原文不匹配，须按实际文件改写')
            run.text = edit['after']
        change['runs_changed'] = len(seen)
    elif typ == 'edit_cells':
        check('id' in a and sh.has_table, 'edit_cells 只接受原生表格 id')
        seen = set()
        for edit in a['edits']:
            r, c = edit['row'], edit['col']
            check(type(r) is int and type(c) is int and min(r,c) >= 0 and (r,c) not in seen, '单元格须为唯一的 0 起始坐标')
            seen.add((r,c))
            cell = sh.table.cell(r,c)
            check(not cell.is_spanned and cell.text == edit['before'] and text(edit['after']), '单元格合并/原值不符，勿盲写')
            set_text(cell, edit['after'], {'min_font_pt': minimum}, True)
        change['source'] = origin(a.get('source'), root, cache)
        change['cells_changed'] = len(seen)
    elif typ == 'image':
        check(not group_child and text(a.get('alt')), '新图必须在顶层并提供实际图名/alt')
        src = require_file(root, a.get('file'))
        data = src.read_bytes()
        if sh is not None and 'id' in a and not sh.is_placeholder:
            old = sh
            sh, geometry, pixels, fit = place_picture(slide, data, box, None, a['alt'])
            old._element.addprevious(sh._element)
            remove(old)
        else:
            sh, geometry, pixels, fit = place_picture(slide, data, box, sh, a['alt'])
        check(sh.image.blob == data and not any((sh.crop_left, sh.crop_top, sh.crop_right, sh.crop_bottom)), '图嵌入后内容或裁切异常')
        change |= {'source': origin(a.get('source'), root, cache), 'input_asset': a['file'], 'asset_sha256': sha(src),
                   'pixels': pixels, 'fit': fit, 'container_pt': box, 'placed_pt': geometry,
                   'effective_ppi': round(min(pixels[0] * 72 / geometry[2], pixels[1] * 72 / geometry[3]), 1)}
        if a.get('crop_meta'):
            meta = require_file(root, a['crop_meta'])
            sheet = read(meta)
            check(sheet['asset_sha256'] == change['asset_sha256'] and sheet['source_sha256'] == change['source']['sha256'] and
                  sheet['page'] == change['source'].get('page'), '裁图工单、图片与实际来源 PDF 未绑定')
            change['crop_text_scale'] = crop_text_scale(require_file(root, change['source']['file']), sheet, geometry, pixels)
            change['crop_record'] = {'file': a['crop_meta'], 'sha256': sha(meta), 'clip_pt_xyxy': sheet['clip_pt_xyxy'], 'dpi': sheet['dpi']}
    elif typ == 'table':
        check(sh is None, '新增原生表请给 box_pt；保留旧表用 keep')
        cells = a['cells']
        check(isinstance(cells, list) and cells and cells[0] and all(isinstance(r, list) and len(r) == len(cells[0]) and all(isinstance(x, str) for x in r) for r in cells), '表格必须是等列二维文本数组')
        sh = slide.shapes.add_table(len(cells), len(cells[0]), *(Pt(v) for v in box))
        if 'columns' in a:
            widths=a['columns']
            check(len(widths)==len(cells[0]) and all(type(v) in (int,float) and v>0 for v in widths),'columns: 每列一个正比例权重')
            for col,weight in zip(sh.table.columns,widths):
                col.width=Pt(box[2]*weight/sum(widths))
        for i, r in enumerate(cells):
            for j, val in enumerate(r):
                if a.get('middle'):
                    sh.table.cell(i,j).vertical_anchor=MSO_ANCHOR.MIDDLE
                if val.strip():
                    set_text(sh.table.cell(i, j), val, {'size_pt': a.get('size_pt', max(14, minimum)), 'min_font_pt': minimum})
        change['source'] = origin(a.get('source'), root, cache)
    elif typ == 'chart_font':
        change['authorization'] = origin(a.get('authorization'), root, cache)
        change.update(size_chart(sh, a, minimum))
    elif typ == 'chart':
        check(sh is None, '新增原生图请给 box_pt；保留旧图用 keep')
        ct = {'column': XL_CHART_TYPE.COLUMN_CLUSTERED, 'line': XL_CHART_TYPE.LINE_MARKERS, 'bar': XL_CHART_TYPE.BAR_CLUSTERED}
        cats, series = a['categories'], a['series']
        check(a.get('chart_type') in ct and cats and series and all(isinstance(x, str) for x in cats), 'chart 需类别、系列和明确类型 column/line/bar')
        chart_data = CategoryChartData()
        chart_data.categories = cats
        for entry in series:
            vs = entry['values']
            check(text(entry.get('name')) and len(vs) == len(cats) and all(v is None or (type(v) in (int, float) and isfinite(v)) for v in vs), '系列数据/类别不匹配；缺测用 null 而非 0')
            chart_data.add_series(entry['name'], vs)
        sh = slide.shapes.add_chart(ct[a['chart_type']], *(Pt(v) for v in box), chart_data)
        sh.chart.has_legend = len(series) > 1
        if text(a.get('units')):
            sh.chart.value_axis.has_title = True
            sh.chart.value_axis.axis_title.text_frame.text = a['units']
        change.update(size_chart(sh, a, minimum, new=True))
        change['source'] = origin(a.get('source'), root, cache)
    else:
        raise ValueError(f'未知动作 {typ}')
    if target_slot is not None:
        attach_frame(sh,target_slot)
        change['native_slot_pt']=box
    if a.get('inherit_geometry'):
        change['inherit_geometry']=True
    change['object_id'] = sh.shape_id
    return change


def protect_footer(slide, changes, height):
    # Do not touch an unchanged page. On rebind even a kept picture gets a new backdrop.
    rebound = any(c['op'] == 'relink_layout' or c.get('key') == 'showMasterSp' for c in changes)
    inserted = {c['object_id'] for c in changes if c['op'] in ('image','place')}
    pictures = [(s.shape_id, rect(s)) for s in slide.shapes if s._element.tag == qn('p:pic')
                and (rebound or s.shape_id in inserted)]
    if not pictures:
        return
    # A second image can cover the source legend without changing either image's
    # embedded bytes. Compare actual top-level picture positions in paint order.
    seen = []
    for pic in slide.shapes:
        if pic._element.tag != qn('p:pic') or None in rect(pic):
            continue
        x, y, w, h = rect(pic)
        for pid, (a, b, c, d) in seen:
            if (pid in inserted or pic.shape_id in inserted) and x < a+c and a < x+w and y < b+d and b < y+h:
                raise Unverifiable(f'source_image_conflict: 上层图 {pic.shape_id} {rect(pic)} '
                                   f'与下层图 {pid} {[a,b,c,d]} 相交，先核实遮挡并另选获准位置')
        seen.append((pic.shape_id, rect(pic)))
    # Protect populated slide chrome, not dormant master placeholders. Inherited
    # fixed text in the bottom fifth is reserved, even when its box is wider than its ink.
    layout = slide.slide_layout
    layers = [slide]
    if slide._element.get('showMasterSp', '1') not in ('0', 'false'):
        layers.append(layout)
        if layout._element.get('showMasterSp', '1') not in ('0', 'false'):
            layers.append(layout.slide_master)
    for layer in layers:
        for sh in layer.shapes:
            if layer is slide and ph_kind(sh) not in CHROME:
                continue
            if layer is not slide and sh.is_placeholder:
                continue
            if not has_text_body(sh) or not text(sh.text_frame.text):
                continue
            box = rect(sh)
            if None in box or (layer is not slide and box[1] < .8 * height):
                continue
            a, b, c, d = box
            for pid, placed in pictures:
                if None in placed:
                    continue  # unresolved geometry: rely on actual export review
                x, y, w, h = placed
                if x < a+c and a < x+w and y < b+d and b < y+h:
                    raise Unverifiable(f'footer_image_conflict: 图 {pid} placed_pt={placed} 与 {layer.part.partname} '
                                       f'文字 {sh.shape_id} box_pt={box} 相交；改用获准的净空图位，勿改模板。')


def render_text_rows(shapes, number):
    rows = []
    for sh, parent in walk(shapes):
        row = obj(sh, parent)
        if sh.has_chart:
            row['chart_labels'] = label_hints(sh)
        if parent is None and ph_kind(sh) == PP_PLACEHOLDER.SLIDE_NUMBER and not row['rotation']:
            fields = list(sh._element.iter(qn('a:fld')))
            if len(fields) == 1 and fields[0].get('type') == 'slidenum' and not list(sh._element.iter(qn('a:r'))) and row.get('text'):
                row['expected_slide_number'] = str(number)
        rows.append(row)
    return rows


def compile_deck(plan, root, run, case, revision=None):
    original = plan
    plan = resolve(plan,root,run)
    cid = case['case_id']
    check(type(plan.get('case_id')) is type(cid) and plan.get('case_id') == cid and plan.get('schema_version') == 2, '工单 schema_version=2 且 case_id 必须与输入原值一致')
    configs = plan.get('slides')
    count = plan.get('expected_slides')
    check(isinstance(configs, list) and configs, '至少要有一页真实内容')
    check(type(count) is int and count > 0 and len(configs) <= count, '超过案例固定页数或 expected_slides 无效')
    check(plan.get('mode') in ('template', 'adapt'), '明确 mode=template 或 adapt')
    check(len({s['id'] for s in configs}) == len(configs) and all(text(s['id']) for s in configs), '页 id 须唯一且非空')
    check(text(plan.get('audience')) and type(plan.get('duration_min')) in (float, int) and plan['duration_min'] > 0, '填写实际受众和时长')
    min_font = float(plan.get('min_font_pt', 12))
    check(6 <= min_font <= 40, 'min_font_pt 不在合理范围')
    cache = {}
    task = {k: origin(plan.get('task_refs', {}).get(k), root, cache) for k in ('audience', 'duration_min', 'expected_slides')}
    tp = plan.get('template')
    start = plan.get('start')
    adap = plan['mode'] == 'adapt'
    check(adap or not start, '给定起始 deck 的任务须用 adapt，不得换成重建')
    if adap:
        require_file(root, start)
    template_path = require_file(root, tp or start)
    start_path = require_file(root, start) if adap else template_path
    source = open_deck(template_path)
    deck = source if start_path == template_path else open_deck(start_path)
    source_map = layout_map(source.slide_masters)
    template_rows = {r['key']: r for r in catalog(source)['layouts']}
    dims = [deck.slide_width.pt, deck.slide_height.pt]
    resize=None
    if dims != [source.slide_width.pt, source.slide_height.pt]:
        check(plan.get('canvas_authorization'), '画布不同；仅任务明确许可时提供 canvas_authorization 来源，并按目标尺寸排原对象')
        task['canvas']=origin(plan['canvas_authorization'],root,cache)
        resize={'op':'change_canvas_without_scaling_objects','from_pt':dims,'authorization':task['canvas']}
        deck.slide_width,deck.slide_height=source.slide_width,source.slide_height
        dims=[deck.slide_width.pt,deck.slide_height.pt]
        resize['to_pt']=dims
    starting = list(deck.slides)
    old_fingerprints = {s.part: {sh.shape_id: shape_sig(sh, {}) for sh, _ in walk(s.shapes)} for s in starting} if adap else {}
    if source is deck:
        target_map = source_map
    else:
        maps = layout_map(deck.slide_masters)
        # Compare the unchanged host once. Never reuse this cache after grafting/editing.
        snapshot = {}
        host = [(l, lineage(l, snapshot)) for l in maps.values()]
        rebound = {key: [l for l, sig in host if sig == v['template_parts']] for key, v in template_rows.items()}
        if all(len(hits) == 1 for hits in rebound.values()):
            target_map = {key: hits[0] for key, hits in rebound.items()}
        else:
            graft = import_masters(deck, source)
            target_map = dict(zip(source_map, layout_map(graft).values()))
    used = [c['existing'] for c in configs if 'existing' in c]
    check(not used or adap, 'template 模式不会编辑示例页')
    check(len(set(used)) == len(used) and all(type(n) is int and 1 <= n <= len(starting) for n in used), 'existing 应为唯一实际起始页号')
    dropped = sorted(set(range(1, len(starting)+1)) - set(used))
    if adap:
        check(bool(used), 'adapt 至少须编辑实际起始页')
        check(dropped == sorted(plan.get('drop_slides', [])), f'丢弃须显式授权，未绑定起始页：{dropped}')
    pages, chosen, changes, notices = [], [], [], []
    if resize:
        changes.append(resize)
    if revision:
        changes.append({'op': 'revision', **revision})
    proof = {}
    for c in configs:
        sid = c['id']
        try:
            check(all(text(c.get(k)) for k in ('type', 'claim', 'notes')), '每页必须有页型、主张、讲稿')
            check('uncertainty' in c and isinstance(c['uncertainty'], list), '每页须明确 uncertainty 列表')
            sources = [origin(r, root, cache) for r in c.get('sources', [])]
            check(c.get('structural') or sources, '内容页需实际来源定位')
            ed = []
            existing = c.get('existing')
            slide = starting[existing-1] if existing else None
            key = c.get('layout')
            if not key and slide is not None:
                hits = [k for k, v in target_map.items() if v.part is slide.slide_layout.part]
                key = hits[0] if len(hits) == 1 else None
            check(key in target_map, '指定 inspect.template.layouts 的实际 key（不是版式显示名）')
            l = target_map[key]
            expected = template_rows[key]['template_parts']
            check(lineage(l) == expected, '目标版式依赖与实物模板不符')
            if slide is None:
                slide = deck.slides.add_slide(l)
                retained = []
                ed.append({'op': 'new_from_layout', 'key': key})
            else:
                slide.shapes.turbo_add_enabled = True
                retained = update_existing(slide, c, l, ed)
            lookup = {s.shape_id: s for s, _ in walk(slide.shapes)}
            touched = set()
            for a in c.get('actions', []):
                if a.get('op') == 'chart_font':
                    check(existing and type(a.get('id')) is int, 'chart_font: 仅接受起始页原生图 id')
                if 'id' in a:
                    check(a['id'] not in touched, '同一对象重复改写')
                    touched.add(a['id'])
                ed.append(apply_action(slide, a, template_rows[key], root, cache, dims, min_font, lookup))
            for s in list(slide.placeholders):
                if ph_kind(s) not in CHROME and not relevant(s) and s.shape_id not in retained:
                    remove(s)
            protect_footer(slide, ed, dims[1])
            before = xmlsig(slide.notes_slide._element) if slide.has_notes_slide else None
            notes = slide.notes_slide.notes_text_frame
            check(notes is not None, '起始页备注无正文占位符')
            # TextFrame.text replaces paragraphs, fields and runs even on a no-op.
            if notes.text != c['notes']:
                notes.text = c['notes']
                ed.append({'op': 'replace_notes' if before else 'create_notes'})
                expected_notes = xmlsig(slide.notes_slide._element)
            else:
                expected_notes = before
            chosen.append(slide)
            actual = {s.shape_id: (s, par) for s, par in walk(slide.shapes)}
            check(any(relevant(s) for s, _ in actual.values()), '不发布空白内容页')
            kept = {sid2: old_fingerprints[slide.part][sid2] for sid2 in retained}
            check(all(k in actual and shape_sig(actual[k][0], {}) == fp for k, fp in kept.items()), '保留元素被无意改写')
            page = {'id': sid, 'type': c['type'], 'claim': c['claim'], 'notes': c['notes'], 'sources': sources,
                    'uncertainty': c['uncertainty'], 'narration_seconds': c.get('seconds'),
                    'layout_key': key, 'template_parts': expected, 'existing': existing,
                    'slide_id': slide.slide_id, 'local_overrides': norms(slide), 'changes': ed,
                    'retained': [{'id': x, 'original_sha256': v} for x, v in kept.items()]}
            page['pairs']=c.get('pairs',[])
            page['pins']=c.get('pins',[])
            if c.get('accept_deviations'):
                page['planned_deviations'] = c['accept_deviations']
            for change in ed:
                if change.get('authorization') and change['authorization'] not in sources:
                    sources.append(change['authorization'])
                if 'frame_pt' in change:
                    notices.append({'slide':sid,'code':'local_slot_override','object_id':change['object_id'],
                        'detail':f"局部获准框 {change['original_slot_pt']} → {change['frame_pt']}；复核边界和模板"})
                if change.get('original_container_pt'):
                    notices.append({'slide': sid, 'code': 'picture_slot_width_override', 'object_id': change['object_id'],
                                    'detail': '按工单横向扩图；须核对授权、保护区和相邻内容',
                                    'before_pt': change['original_container_pt'], 'after_pt': change['container_pt']})
                scale = change.get('crop_text_scale')
                if change['op'] == 'image' and not scale:
                    notices.append({'slide': sid, 'code': 'image_glyphs_unverified', 'object_id': change['object_id'],
                                    'detail': '无可估字的绑定 PDF 裁区；逐字核对原图和预览，缺失不可猜补。'})
                if scale and scale['possible_cut_lines']:
                    notices.append({'slide':sid,'code':'crop_edge_text','object_id':change['object_id'],
                                    'detail':'疑似切断源文字行：'+str(scale['possible_cut_lines'][:3])})
                if scale and scale['estimated_min_pt'] < min_font:
                    notices.append({'slide': sid, 'code': 'estimated_crop_text_below_floor', 'object_id': change['object_id'],
                                    'detail': '根据裁区内可抽取文字估算，非实际位图识别。优先增大图槽；单提 DPI 不增大字。',
                                    'floor_pt': min_font, **scale})
                if change.get('source') and change['source'] not in sources:
                    sources.append(change['source'])
            if any(page['local_overrides'][k] is not None for k in ('background', 'color_map')) or page['local_overrides']['showMasterSp'] in ('0', 'false'):
                notices.append({'slide': sid, 'code': 'local_template_override', 'detail': '仍有页级背景/色映射/母版可见性覆盖；逐页核对原因'})
            check(page['local_overrides']['show'] not in ('0', 'false'), '页面仍隐藏；如任务要求可见，请 inherit_template')
            pages.append(page)
            page['notes_xml'] = {'original_sha256': before}
            proof[slide.slide_id] = {'notes_xml': expected_notes, 'layout': expected, 'norms': norms(slide)}
        except Exception as exc:
            error = type(exc) if isinstance(exc, (Missing, Unverifiable)) else ValueError
            raise error(f'页 {sid}: {exc}') from exc
    redirects = {str(k): chosen[[p['id'] for p in pages].index(v)] for k, v in plan.get('link_redirect', {}).items()}
    remove_slides(deck, starting, chosen, redirects, plan['mode'], changes)
    expected_items = []
    for slide, page in zip(chosen, pages):
        memo = {}
        shapes = [(s.shape_id, parent, shape_sig(s, memo)) for s, parent in walk(slide.shapes)]
        expected_items.append(shapes)
        after = {sid: h for sid, _, h in shapes}
        if any(after[r['id']] != r['original_sha256'] for r in page['retained']):
            notices.append({'slide': page['id'], 'code': 'retained_link_redirected', 'detail': '原对象的授权内部跳转已更新'})
    dst = run / 'presentation.pptx'
    deck.save(str(dst))
    opc = opc_check(dst)
    reopened = open_deck(dst)
    check([s.slide_id for s in reopened.slides] == [s.slide_id for s in chosen], '重开页顺序或身份不符')
    store={}
    tasks={str(require_file(root,x['file'])) for x in task.values()}
    first_number = int(reopened._element.get('firstSlideNum', '1'))
    for number, (slide, page, shapes) in enumerate(zip(reopened.slides, pages, expected_items), first_number):
        memo = {}
        actual_items = [(s.shape_id, parent, shape_sig(s, memo)) for s, parent in walk(slide.shapes)]
        check(shapes == actual_items, f'{page["id"]}: 实际元素的形状树、层次或依赖不符')
        want = proof[slide.slide_id]
        check(lineage(slide.slide_layout, memo) == want['layout'] and norms(slide) == want['norms'], f'{page["id"]}: 文件级母版/版式/主题或页级覆盖不符')
        check(slide.has_notes_slide and slide.notes_slide.notes_text_frame.text == page['notes'], f'{page["id"]}: 备注未与该页绑定')
        saved_notes = xmlsig(slide.notes_slide._element)
        check(saved_notes == want['notes_xml'], f'{page["id"]}: 备注 XML 重开不符')
        page['notes_xml']['saved_sha256'] = saved_notes
        page['objects'] = render_text_rows(slide.shapes, number)
        page['pairs']=verify_pairs(page,page['pairs'])
        page['pins']=link_facts(page,page['pins'])
        page['probe'], found = page_probe(page,root,store,tasks)
        notices.extend({'slide':page['id'],**z} for z in found)
        for objrow in page['objects']:
            box=objrow['box_pt']
            if objrow.get('parent_id') is not None or objrow['rotation']:
                continue
            if None in box or box[0]<-.5 or box[1]<-.5 or box[0]+box[2]>dims[0]+.5 or box[1]+box[3]>dims[1]+.5:
                notices.append({'slide':page['id'],'code':'object_bounds','object_id':objrow['id'],
                                'detail':f'顶层框 {box} 在画布 {dims} 外或不明，查实导；装饰可能故意出血。'})
        final_sigs = {k: h for k, _, h in actual_items}
        for r in page['retained']:
            r['saved_sha256'] = final_sigs[r['id']]
            r['fidelity'] = 'identical' if r['saved_sha256'] == r['original_sha256'] else 'authorized_link_change'
        page['binding'] = {'layout_part': str(slide.slide_layout.part.partname), 'master_part': str(slide.slide_layout.slide_master.part.partname),
                           'theme_part': str(slide.slide_layout.slide_master.part.part_related_by(RT.THEME).partname)}
    # Preserve the editable draft and preview for diagnosis, but an accepted
    # deviation cannot turn a known sub-floor crop into a complete delivery.
    issues = [f"{n['slide']} 图 {n['object_id']}: {n['code']} {n['estimated_min_pt']} < {n['floor_pt']} pt"
              for n in notices if n['code'] == 'estimated_crop_text_below_floor']
    if len(pages) != count:
        issues.append(f'计划仅有 {len(pages)}/{count} 页')
    required = plan.get('required_types', ['cover', 'conclusion'])
    types = [p['type'] for p in pages]
    if not set(required) <= set(types) or ('cover' in required and types[0] != 'cover') or ('conclusion' in required and types[-1] != 'conclusion'):
        issues.append('必需页型缺失，或封面/结论顺序不符')
    times = [p['narration_seconds'] for p in pages]
    if not all(type(x) in (int, float) and x > 0 for x in times) or sum(x for x in times if type(x) in (int, float)) > plan['duration_min']*60+0.001:
        issues.append('讲稿未分配有效逐页时间，或总时长超过任务上限')
    changes.extend({'page': p['id'], **x} for p in pages for x in p['changes'])
    for p in pages:
        for z in p['pairs']:
            if not z['same_literal']:
                issues.append(f"{p['id']}: pairs {z['key']} 期望 {z['expected']}，实得 {z['matches']}")
        for pin in p['pins']:
            if not pin['hits']:
                issues.append(f"{p['id']}: 可见证据 pins 未在重开文字/表格找到：{pin['phrase']}")
    write(run / 'work_order.json', original)
    write(run / 'page_map.json', {'case_id': cid, 'pptx_sha256': sha(dst), 'size_pt': dims, 'pages': pages})
    write(run / 'build.json', {'case_id': cid, 'pptx_sha256': sha(dst), 'work_order_sha256': sha(run / 'work_order.json'),
          'page_map_sha256': sha(run / 'page_map.json'), 'inputs': {'template': {'file': tp or start, 'sha256': sha(template_path)},
          'start': {'file': start, 'sha256': sha(start_path)} if adap else None, 'task_refs': task,
          'evidence': [r for p in pages for r in p['sources']],
          'assets': ([{'file': x['input_asset'], 'sha256': x['asset_sha256']} for p in pages for x in p['changes'] if x.get('input_asset')] +
                     [x['crop_record'] for p in pages for x in p['changes'] if x.get('crop_record')])}, 'opc': opc, 'issues': issues, 'notices': notices, 'changes': changes})
