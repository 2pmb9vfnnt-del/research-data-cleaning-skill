"""OPC checks, immutable dependency fingerprints, layout and element operations."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
import posixpath
from urllib.parse import unquote
from zipfile import ZipFile

from lxml import etree
from PIL import Image
from pptx.api import Package
from pptx.opc.constants import CONTENT_TYPE as CT
from pptx.parts.presentation import PresentationPart
from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import PartFactory, _Relationship
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn
from pptx.util import Pt

from core import Missing, check, digest, sha, text

R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
CHROME = {PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.HEADER}
TITLES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}
BODIES = {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.VERTICAL_BODY, PP_PLACEHOLDER.VERTICAL_OBJECT, PP_PLACEHOLDER.SUBTITLE}


def lname(e):
    return etree.QName(e).localname


def parse(blob):
    return etree.fromstring(blob, parser=etree.XMLParser(resolve_entities=False, no_network=True))


def xmlsig(el, omit=()):
    # Use expanded QNames, ignore namespace declarations and formatting indentation.
    def walk(node):
        return (node.tag, sorted((k, v) for k, v in node.attrib.items() if k not in omit),
                node.text if node.text and (node.text.strip() or lname(node) == 't') else None,
                [walk(c) for c in node if isinstance(c.tag, str)])
    return digest(walk(el))


def refs(el):
    return {v for e in el.iter() for k, v in e.attrib.items() if k.startswith(R) and v}


def opc_check(p):
    """Check ZIP CRC, unique entries, internal destinations and XML r:* references."""
    with ZipFile(p) as z:
        names = set(z.namelist())
        check(len(names) == len(z.namelist()) and not z.testzip(), 'PPTX ZIP 有重复部件或 CRC 错误')
        check({'[Content_Types].xml', '_rels/.rels'} <= names, 'PPTX 缺 OPC 根部件')
        rels = {}
        for n in sorted(names):
            if not n.endswith('.rels'):
                continue
            parent, _, tail = n.rpartition('_rels/')
            owner = parent + tail[:-5] if tail != '.rels' else ''
            check(not owner or owner in names, f'关系缺所属部件: {n}')
            ids = set()
            for rel in parse(z.read(n)):
                rid = rel.get('Id')
                check(rid and rid not in ids, f'重复或缺关系 ID: {n}')
                ids.add(rid)
                if rel.get('TargetMode') != 'External':
                    target = unquote(rel.get('Target', '').split('#')[0])
                    pth = posixpath.normpath(posixpath.join(parent, target)).lstrip('/')
                    check(pth in names, f'关系目标缺失: {n} {rid} -> {target}')
            rels[owner] = ids
        for n in sorted(names):
            if n.endswith(('.xml', '.vml')):
                missing = refs(parse(z.read(n))) - rels.get(n, set())
                check(not missing, f'XML 引用缺关系: {n} {sorted(missing)}')
    return {'parts': len(names), 'relationship_parts': len(rels)}


def open_deck(p):
    try:
        opc_check(p)
        part = Package.open(str(p)).main_document_part
        if part.content_type == CT.PML_TEMPLATE_MAIN and not isinstance(part, PresentationPart):
            part = PresentationPart.load(part.partname, CT.PML_PRESENTATION_MAIN, part.package, part.blob)
            pkg_rels = part.package._rels
            for rid, rel in list(pkg_rels.items()):
                if rel.reltype == RT.OFFICE_DOCUMENT:
                    old = rel.target_part
                    part.rels._rels.update(old.rels._rels)
                    pkg_rels._rels[rid] = _Relationship('/', rid, rel.reltype, 'Internal', part)
        check(isinstance(part, PresentationPart), '不支持此文档类型')
        part._content_type = CT.PML_PRESENTATION_MAIN
        part.__dict__.pop('content_type', None)
        deck = part.presentation
        check(deck.slide_width and deck.slide_height and len(deck.slide_masters), '缺页面尺寸或母版')
        return deck
    except Exception as exc:
        raise Missing(f'文件无法按可编辑 PPTX/POTX 打开 ({p.name}): {exc}') from exc


def part_sig(part, memo=None, active=None):
    """Fingerprint exact binary content or canonical XML + dependency closure.

    Do not recurse back up the template chain or into other slide bodies via links.
    Drawing attachment hashes remain valid across part renames/imports.
    """
    memo = {} if memo is None else memo
    active = set() if active is None else active
    if part in memo:
        return memo[part]
    if part in active:
        return ['cycle', part.content_type]
    active.add(part)
    data = part.blob
    if part.content_type.endswith('+xml') or str(part.partname).endswith(('.xml', '.vml')):
        root = parse(data)
        for e in root.iter(qn('p:sldLayoutId')):
            e.attrib.pop('id', None)  # harmless reassignment during template graft
        content = xmlsig(root)
    else:
        content = sha256(data).hexdigest()
    edges = [[rid, rel.reltype, rel_sig(rel, memo, active)] for rid, rel in sorted(part.rels.items())]
    active.remove(part)
    memo[part] = digest([part.content_type, content, edges])
    return memo[part]


def rel_sig(rel, memo, active):
    if rel.is_external:
        return ['external', rel.target_ref]
    p = rel.target_part
    if rel.reltype == RT.SLIDE_MASTER:
        return ['master-backlink']
    if rel.reltype == RT.SLIDE:
        return ['slide', p.slide_id]
    return part_sig(p, memo, active)


def lineage(layout, memo=None):
    master = layout.slide_master
    theme = master.part.part_related_by(RT.THEME)
    check(any(l.part is layout.part for l in master.slide_layouts), '版式不在母版版式列表中')
    return {'layout': part_sig(layout.part, memo), 'master': part_sig(master.part, memo),
            'theme': part_sig(theme, memo)}


def import_masters(target, src):
    """Graft the actual template masters/layouts/themes and their OPC dependencies.

    The starting presentation remains host, so slide/notes/chart identities and package-level
    slide data are not recreated. Preserve dependency rIds; only allocate new part names.
    """
    package = target.part.package
    used = {str(part.partname).lower() for part in package.iter_parts()}
    memo = {}

    def clone(part):
        if part in memo:
            return memo[part]
        orig = PurePosixPath(str(part.partname))
        i = 1
        name = str(orig)
        while name.lower() in used:
            # Keep recognizable standard part patterns for Office and python-pptx.
            stem = orig.stem.rstrip('0123456789')
            name = str(orig.with_name(f'{stem}{i}{orig.suffix}'))
            i += 1
        used.add(name.lower())
        copied = PartFactory(PackURI(name), part.content_type, package, part.blob)
        memo[part] = copied
        for rid, rel in part.rels.items():
            check(rel.reltype not in (RT.SLIDE, RT.NOTES_SLIDE), '模板母版依赖具体示例页；不能安全独立导入')
            value = rel.target_ref if rel.is_external else clone(rel.target_part)
            copied.rels._rels[rid] = _Relationship(copied.partname.baseURI, rid, rel.reltype,
                                                   'External' if rel.is_external else 'Internal', value)
        return copied

    lst = target._element.get_or_add_sldMasterIdLst()
    # PowerPoint treats master and layout IDs as unique in this range.
    used_ids = {int(e.get('id')) for m in target.slide_masters
                for e in m._element.iter(qn('p:sldLayoutId')) if e.get('id')}
    used_ids.update(int(e.get('id')) for e in lst)
    next_id = 2147483648

    def allocate(preferred=None):
        nonlocal next_id
        if preferred is not None and preferred not in used_ids:
            used_ids.add(preferred)
            return str(preferred)
        while next_id in used_ids:
            next_id += 1
        used_ids.add(next_id)
        return str(next_id)

    added = []
    for elm, mst in zip(src._element.get_or_add_sldMasterIdLst(), src.slide_masters):
        copied = clone(mst.part)
        # Remap numeric layout IDs only if needed. These are list identifiers; rIds stay intact.
        for e in copied._element.iter(qn('p:sldLayoutId')):
            e.set('id', allocate(int(e.get('id'))))
        e = etree.SubElement(lst, qn('p:sldMasterId'))
        e.set('id', allocate(int(elm.get('id'))))
        e.set(qn('r:id'), target.part.relate_to(copied, RT.SLIDE_MASTER))
        added.append(copied.slide_master)
    return added


def retarget(slide, layout):
    old = [r for r in slide.part.rels.values() if r.reltype == RT.SLIDE_LAYOUT]
    check(len(old) == 1 and not old[0].is_external, '起始页版式关系异常')
    r = old[0]
    slide.part.rels._rels[r.rId] = _Relationship(slide.part.partname.baseURI, r.rId, r.reltype, 'Internal', layout.part)
    slide.__dict__.pop('slide_layout', None)


def walk(shapes, parent=None):
    for s in shapes:
        yield s, parent
        if hasattr(s, 'shapes'):
            yield from walk(s.shapes, s.shape_id)


def ph_kind(s):
    return s.placeholder_format.type if s.is_placeholder else None


def ph_id(s):
    return s.placeholder_format.idx if s.is_placeholder else None


def rect(s):
    return [round(x / 12700, 3) if x is not None else None for x in (s.left, s.top, s.width, s.height)]


def shape_sig(s, memo=None):
    el = s._element
    if hasattr(s, 'shapes'):
        el = deepcopy(el)
        for c in list(el):
            if lname(c) not in ('nvGrpSpPr', 'grpSpPr', 'extLst'):
                el.remove(c)
    linked = [[rid, s.part.rels[rid].reltype, rel_sig(s.part.rels[rid], memo, set())] for rid in sorted(refs(el))]
    return digest([xmlsig(el), linked])


def xfrm(s):
    for n in ('p:spPr', 'p:grpSpPr'):
        e = s._element.find(qn(n))
        if e is not None and e.find(qn('a:xfrm')) is not None:
            return e.find(qn('a:xfrm'))
    return s._element.find(qn('p:xfrm'))


def prop_geometry(s):
    x = xfrm(s)
    attrs = ('left', 'top', 'width', 'height')
    if not s.is_placeholder:
        return dict.fromkeys(attrs, 'shape')
    # PowerPoint can store only offset or only extent on the slide.
    base = getattr(s, '_base_placeholder', None)
    alignment = ((x is not None and x.find(qn('a:off')) is not None),
                 (x is not None and x.find(qn('a:ext')) is not None))
    return {a: ('shape' if alignment[i // 2] else 'layout_or_master' if base is not None else 'unresolved') for i, a in enumerate(attrs)}


def kind(s):
    if s.has_chart:
        return 'chart'
    if s.has_table:
        return 'table'
    if hasattr(s, 'image'):
        return 'picture'
    if hasattr(s, 'shapes'):
        return 'group'
    return 'text' if s.has_text_frame else str(s.shape_type)


def uses_local_colors(slide):
    cm = slide._element.find(qn('p:clrMapOvr'))
    # The default a:masterClrMapping is an inheritance instruction, not a deviation.
    return cm is not None and not (len(cm) == 1 and cm[0].tag == qn('a:masterClrMapping'))


def has_text_body(sh):
    return sh.has_text_frame and sh._element.find(qn('p:txBody')) is not None


def obj(s, parent=None):
    row = {'id': s.shape_id, 'name': s.name, 'parent_id': parent, 'kind': kind(s),
           'ph': ph_id(s), 'ph_type': str(ph_kind(s)) if s.is_placeholder else None,
           'ph_code': int(ph_kind(s)) if s.is_placeholder else None,
           'box_pt': rect(s), 'geometry': prop_geometry(s),
           'rotation': getattr(s, 'rotation', 0)}
    if has_text_body(s):
        tf = s.text_frame
        # Run.font creates a:rPr on access. Cataloguing must not change the input XML.
        props = [r._r.find(qn('a:rPr')) for p in tf.paragraphs for r in p.runs]
        sizes = {int(pr.get('sz')) / 100 for pr in props if pr is not None and pr.get('sz')}
        faces = {f.get('typeface') for pr in props if pr is not None for f in pr
                 if f.tag in (qn('a:latin'), qn('a:ea'), qn('a:cs')) and f.get('typeface')}
        row |= {'text': tf.text, 'margin_pt': [round(v.pt, 2) for v in (tf.margin_left, tf.margin_top, tf.margin_right, tf.margin_bottom)],
                'explicit_font_pt': sorted(sizes), 'explicit_faces': sorted(faces)}
    if row['kind'] == 'picture':
        row['image_sha256']=sha256(s.image.blob).hexdigest()
        row['alt'] = s._element.nvPicPr.cNvPr.get('descr')
        row['crop'] = [s.crop_left, s.crop_top, s.crop_right, s.crop_bottom]
    if row['kind'] == 'chart':
        row['chart_cache'] = cache_series(s)
    if row['kind'] == 'table':
        t=s.table
        row['cells'] = [[c.text for c in r.cells] for r in t.rows]
        if parent is None and not row['rotation'] and None not in row['box_pt']:
            widths=[col.width.pt for col in t.columns]
            heights=[r.height.pt for r in t.rows]
            x,y,w,h=row['box_pt']
            if abs(sum(widths)-w)<.5 and abs(sum(heights)-h)<.5:
                row['cell_frames_pt']=[[[x+sum(widths[:j]), y+sum(heights[:i]), sum(widths[j:j+c.span_width]),
                                         sum(heights[i:i+c.span_height])] for j,c in enumerate(r.cells)] for i,r in enumerate(t.rows)]
    return row


def theme_values(master):
    e = parse(master.part.part_related_by(RT.THEME).blob)
    f = next(e.iter(qn('a:fontScheme')), None)
    c = next(e.iter(qn('a:clrScheme')), None)
    return {
        'fonts': {lname(t): {lname(n): n.get('typeface') for n in t if lname(n) in ('latin', 'ea', 'cs')} for t in f} if f is not None else {},
        'colors': {lname(n): n[0].get('lastClr') or n[0].get('val') for n in c if len(n)} if c is not None else {}}


def starting_obj(sh, parent):
    row = obj(sh, parent)
    if has_text_body(sh) and len(sh.text_frame.text) < 4000:
        row['runs'] = [[r.text for r in p.runs] for p in sh.text_frame.paragraphs]
    return row


def catalog(deck):
    memo = {}
    layouts = []
    for m in deck.slide_masters:
        theme = theme_values(m)
        for l in m.slide_layouts:
            shapes = [obj(s, parent) for s, parent in walk(l.shapes)]
            titles = [ph_id(s) for s in l.placeholders if ph_kind(s) in TITLES]
            bodies = sorted((s for s in l.placeholders if ph_kind(s) in BODIES and s.has_text_frame),
                            key=lambda s: (s.width or 0) * (s.height or 0), reverse=True)
            pics = [ph_id(s) for s in l.placeholders if ph_kind(s) == PP_PLACEHOLDER.PICTURE]
            layouts.append({'key': str(l.part.partname).lstrip('/'), 'name': l.name,
                            'type': l._element.get('type'), 'theme': theme,
                            'master_objects': [obj(sh, parent) for sh, parent in walk(m.shapes)],
                            'template_parts': lineage(l, memo), 'slots': {'title': titles,
                            'body': [ph_id(s) for s in bodies], 'picture': pics}, 'objects': shapes})
    slides = []
    for idx, s in enumerate(deck.slides, 1):
        slides.append({'index': idx, 'slide_id': s.slide_id, 'layout': str(s.slide_layout.part.partname).lstrip('/'),
                       'show_master_shapes': s._element.get('showMasterSp', '1'),
                       'hidden': s._element.get('show', '1') in ('0', 'false'),
                       'local_background': s._element.cSld.find(qn('p:bg')) is not None,
                       'local_color_mapping': uses_local_colors(s),
                       'has_notes': s.has_notes_slide,
                       'notes': s.notes_slide.notes_text_frame.text if s.has_notes_slide and s.notes_slide.notes_text_frame is not None else None,
                       'objects': [starting_obj(sh, parent) for sh, parent in walk(s.shapes)]})
    return {'size_pt': [deck.slide_width.pt, deck.slide_height.pt], 'layouts': layouts, 'slides': slides}


def set_text(sh, value, defaults, keep_style=False):
    label = getattr(sh, 'name', 'table cell')
    check(hasattr(sh, 'text_frame'), f'{label}: 不是文本对象')
    tf = sh.text_frame
    items = value if isinstance(value, list) else [value]
    check(items, f'{label}: 文本为空')
    # Preserve paragraph and first-run styles from the old object, without moving its text or links.
    styles = []
    if keep_style:
        for p in tf.paragraphs:
            pr = p._p.find(qn('a:pPr'))
            run = next((r for r in p.runs if r.text.strip()), None)
            rp = run._r.find(qn('a:rPr')) if run is not None else None
            styles.append((deepcopy(pr), deepcopy(rp)))
    tf.clear()
    if not keep_style:
        tf.word_wrap = True
        tf.auto_size = MSO_AUTO_SIZE.NONE
    for i, item in enumerate(items):
        d = {'text': item} if isinstance(item, str) else item
        check(text(d.get('text')), f'{label}: 段落为空')
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        if styles:
            pr, _ = styles[min(i, len(styles)-1)]
            if pr is not None:
                current = p._p.find(qn('a:pPr'))
                if current is not None:
                    p._p.remove(current)
                p._p.insert(0, deepcopy(pr))
        p.text = d['text']
        if 'after_pt' in d:
            check(type(d['after_pt']) in (float,int) and 0<=d['after_pt']<=90, 'after_pt 范围 0..90')
            p.space_after=Pt(d['after_pt'])
        if 'align' in d:
            p.alignment={'center':PP_ALIGN.CENTER,'left':PP_ALIGN.LEFT,'right':PP_ALIGN.RIGHT}[d['align']]
        if 'level' in d:
            p.level = int(d['level'])
        for r in p.runs:
            if styles:
                _, rp = styles[min(i, len(styles)-1)]
                if rp is not None:
                    clone = deepcopy(rp)
                    for link in list(clone):
                        if lname(link) in ('hlinkClick', 'hlinkMouseOver'):
                            clone.remove(link)
                    r._r.insert(0, clone)
            size = d.get('size_pt', defaults.get('size_pt'))
            if size is not None:
                check(defaults['min_font_pt'] <= float(size) <= 120, f'{label}: 显式字号低于下限或超范围')
                r.font.size = Pt(float(size))
            if 'bold' in d:
                r.font.bold = bool(d['bold'])
            if 'accent' in d:
                check(type(d['accent']) is int and 1<=d['accent']<=6, 'accent 选择主题强调色 1..6')
                r.font.color.theme_color=getattr(MSO_THEME_COLOR,'ACCENT_'+str(d['accent']))
            if 'face' in d:
                check(text(d['face']), 'face 须为可用字体名称')
                r.font.name=d['face']
            if 'ea_face' in d:
                check(text(d['ea_face']), 'ea_face 须为可用东亚字体名称')
                rp=r._r.get_or_add_rPr()
                east=rp.find(qn('a:ea'))
                if east is None:
                    east=etree.Element(qn('a:ea'))
                    rp.insert_element_before(east, 'a:cs','a:sym','a:hlinkClick','a:hlinkMouseOver','a:extLst')
                east.set('typeface',d['ea_face'])


def remove(s):
    s._element.getparent().remove(s._element)


def place_picture(slide, data, box, ph, caption):
    with Image.open(BytesIO(data)) as img:
        img.verify()
    with Image.open(BytesIO(data)) as img:
        w, h = img.size
        check(img.format in ('PNG', 'JPEG'), '新增图表支持 PNG/JPEG；先从材料生成受控裁图')
        check(img.getexif().get(274, 1) == 1, '图像带 EXIF 旋转：先无失真转正并记录转换')
    x, y, aw, ah = box
    ratio = min(aw / w, ah / h)
    result = [x + (aw-w*ratio)/2, y + (ah-h*ratio)/2, w*ratio, h*ratio]
    # insert_picture first establishes an actual p:ph. Then undo its default center crop.
    if ph is not None and ph_kind(ph) == PP_PLACEHOLDER.PICTURE:
        if hasattr(ph, 'insert_picture'):
            pic = ph.insert_picture(BytesIO(data))
        else:
            # Already filled: replace only the image fill; preserve p:ph, ID, and z-order.
            check(ph._element.tag == qn('p:pic'), '该图片占位符不是可替换的图片')
            pic = ph
            fill = pic._element.find(qn('p:blipFill'))
            old_refs = refs(fill)
            _, rid = slide.part.get_or_add_image_part(BytesIO(data))
            fill.clear()
            etree.SubElement(fill, qn('a:blip')).set(qn('r:embed'), rid)
            etree.SubElement(etree.SubElement(fill, qn('a:stretch')), qn('a:fillRect'))
            for old in old_refs - refs(slide._element):
                if slide.part.rels[old].reltype == RT.IMAGE:
                    slide.part.drop_rel(old)
        for attr, value in zip(('left', 'top', 'width', 'height'), result):
            setattr(pic, attr, Pt(value))
        for k in ('crop_left', 'crop_right', 'crop_top', 'crop_bottom'):
            setattr(pic, k, 0)
        mode = 'true_picture_placeholder_contain_geometry_override'
    else:
        pic = slide.shapes.add_picture(BytesIO(data), *(Pt(v) for v in result))
        if ph is not None:
            if ph_kind(ph)==PP_PLACEHOLDER.OBJECT and ph._element.tag==qn('p:sp'):
                nv=pic._element.find(qn('p:nvPicPr')).find(qn('p:nvPr'))
                nv.append(deepcopy(next(ph._element.iter(qn('p:ph')))))
            ph._element.addprevious(pic._element)
            remove(ph)
        mode = 'object_placeholder_contain' if pic.is_placeholder else ('contain_in_slot_without_picture_placeholder' if ph is not None else 'contain_in_box')
    pic.name = caption
    pic._element.nvPicPr.cNvPr.set('descr', caption)
    return pic, result, [w, h], mode


def cache_series(shape):
    # Values printed in the OOXML cache, not guaranteed equal to workbook or rendered labels.
    result = []
    for n,ser in enumerate(shape.chart.part._element.iter(qn('c:ser'))):
        def pts(part):
            node = ser.find(qn('c:'+part))
            if node is None:
                return []
            return [{'idx':p.get('idx'),'v':p.findtext(qn('c:v')) or ''} for p in node.iter(qn('c:pt'))]
        result.append({'series':n,'label':pts('tx'),'categories':pts('cat') or pts('xVal'),
                       'values':pts('val') or pts('yVal')})
    return result
