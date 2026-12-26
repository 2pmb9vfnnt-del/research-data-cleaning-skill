"""PowerPoint adapter. Never address existing slides by slideN.xml."""
import collections.abc
import uuid
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from lxml import etree as ET
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.enum.text import PP_ALIGN, MSO_AUTO_SIZE
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn
from pptx.parts.slide import SlidePart
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from PIL import Image


def digest(b):
    return sha256(b).hexdigest()


def require(ok, why):
    if not ok:
        raise ValueError(why)


def load(file):
    # Use the actual master set, not the default blank presentation.
    if str(file).lower().endswith('.potx'):
        buf = BytesIO()
        with ZipFile(file) as src, ZipFile(buf, 'w', ZIP_DEFLATED) as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == '[Content_Types].xml':
                    data = data.replace(b'presentationml.template.main+xml', b'presentationml.presentation.main+xml')
                dst.writestr(name, data)
        return Presentation(buf)
    return Presentation(str(file))


def pages(prs):
    return [prs.part.related_slide(x.rId) for x in prs._element.get_or_add_sldIdLst()]


def layouts(prs):
    return [l for m in prs.slide_masters for l in m.slide_layouts]


def walk(shapes):
    for s in shapes:
        yield s
        if s.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from walk(s.shapes)


def ph(s):
    return 'p'+str(s.placeholder_format.idx) if s.is_placeholder else None


def shape(sl, key):
    matches = [s for s in walk(sl.shapes) if s.shape_id == key or (key is not None and ph(s) == key)]
    require(len(matches) == 1, f'object {key!r}: {len(matches)} matches; use scan, integer ID or pN')
    return matches[0]


def frame(s, cell=None):
    if cell is not None:
        return s.table.cell(*cell).text_frame
    require(s.has_text_frame, f'{s.name}: no text frame')
    return s.text_frame


def textof(s):
    if s.has_table:
        return '\n'.join(' | '.join(c.text for c in row.cells) for row in s.table.rows)
    if s.has_text_frame:
        # Avoid creating an empty txBody for an AutoShape during inspection.
        if s._element.find(qn('p:txBody')) is not None:
            return s.text
    return ''


def note(sl):
    if sl.has_notes_slide:
        f = sl.notes_slide.notes_text_frame
        return f.text if f is not None else ''
    return ''


def geom(s):
    return [None if v is None else round(v/914400, 4) for v in (s.left,s.top,s.width,s.height)]


def describe(s):
    el = s._element
    d = dict(id=s.shape_id,name=s.name,type=str(s.shape_type),rect=geom(s),text=textof(s))
    nv=next(el.iter(qn('p:cNvPr')),None)
    if nv is not None and nv.get('descr'):
        d['alt']=nv.get('descr')
    if s.has_table:
        d['table_cells']=[[cell.text for cell in row.cells] for row in s.table.rows]
        d['grid_emu']=dict(columns=[c.width for c in s.table.columns],rows=[r.height for r in s.table.rows])
    if s.is_placeholder:
        d.update(slot=ph(s),placeholder=str(s.placeholder_format.type))
    for tag,attr,key in [('a:rPr','sz','sizes100'),('a:latin','typeface','latin'),('a:ea','typeface','eastAsian')]:
        vals = sorted(set(x.get(attr) for x in el.iter(qn(tag)) if x.get(attr)))
        if vals:
            d[key] = vals
    if s.has_chart:
        d['chart_xml_text'] = [x.text for x in s.chart._element.iter(qn('c:v'))]
    pic = el.find(qn('p:blipFill'))
    if pic is not None:
        for b in pic.iter(qn('a:blip')):
            rid = b.get(qn('r:embed'))
            if rid:
                part = s.part.related_part(rid)
                d.update(image=str(part.partname),sha256=digest(part.blob))
    return d


def scan(file):
    prs=load(file)
    ls=layouts(prs)
    data=dict(file=Path(file).name,sha256=digest(Path(file).read_bytes()),
              size=[round(v/914400,5) for v in (prs.slide_width,prs.slide_height)],layouts={},slides=[])
    data['masters']=[]
    for master in prs.slide_masters:
        part=master.part
        info=dict(part=str(part.partname),name=master.name,shapes=[describe(x) for x in walk(master.shapes)])
        styles=master._element.find(qn('p:txStyles'))
        if styles is not None:
            info['styles']={ET.QName(s).localname:[r.get('sz') for r in s.iter(qn('a:defRPr'))] for s in styles}
        for rel in part.rels._rels.values():
            if rel.reltype==RT.THEME and not rel.is_external:
                theme=ET.fromstring(rel.target_part.blob,ET.XMLParser(resolve_entities=False,no_network=True))
                for k in ('majorFont','minorFont'):
                    root=theme.find('.//'+qn('a:'+k))
                    if root is not None:
                        info[k]={r.get('script',ET.QName(r).localname):r.get('typeface') for r in root if r.get('typeface')}
                colors=theme.find('.//'+qn('a:clrScheme'))
                if colors is not None:
                    info['colors']={ET.QName(x).localname:x[0].get('lastClr',x[0].get('val')) for x in colors if len(x)}
        data['masters'].append(info)
    for i,l in enumerate(ls):
        data['layouts']['L'+str(i)] = dict(name=l.name,master=str(l.slide_master.part.partname),
                                             shapes=[describe(s) for s in walk(l.shapes)])
    for n,sl in enumerate(pages(prs),1):
        data['slides'].append(dict(slide=n,id=sl.slide_id,part=str(sl.part.partname),
            layout='L'+str(ls.index(sl.slide_layout)), hidden=sl._element.get('show') in ('0','false'),
            notes=note(sl),shapes=[describe(s) for s in walk(sl.shapes)]))
    return data


def patch(f, old, new, all_hits=False):
    """Match within adjacent runs; fields, breaks and paragraph boundaries are barriers."""
    require(old and '\n' not in new and '\v' not in new,'use put for paragraphs')
    hits=[]
    for p in f.paragraphs:
        runs=[]
        for e in list(p._p)+[None]:
            if e is not None and e.tag==qn('a:r') and e.find(qn('a:t')) is not None:
                runs.append(e.find(qn('a:t')))
                continue
            t=''.join(x.text or '' for x in runs)
            start=t.find(old)
            while start>=0:
                off=0; pieces=[]
                for x in runs:
                    end=off+len(x.text or '')
                    if end>start and off<start+len(old) and end>off:
                        pieces.append((x,max(0,start-off),min(end,start+len(old))-off))
                    off=end
                hits.append(pieces)
                start=t.find(old,start+len(old))
            runs=[]
    require(hits and (all_hits or len(hits)==1),f'{old!r}: {len(hits)} hits; use a unique contiguous anchor')
    for pieces in reversed(hits):
        # Keep per-character formatting across run boundaries for equal-length fixes.
        offset=0
        for i,(x,a,b) in enumerate(pieces):
            replacement=new[offset:offset+b-a] if len(old)==len(new) else (new if not i else '')
            x.text=x.text[:a]+replacement+x.text[b:]
            offset+=b-a


def style(f, opt):
    known={'pt','font','color','bold','align','pad','after','wrap','fixed','level'}
    require(not set(opt)-known, f'unknown typography: {set(opt)-known}')
    if opt.get('fixed'):
        f.auto_size=MSO_AUTO_SIZE.NONE
    if 'wrap' in opt:
        f.word_wrap=opt['wrap']
    if 'pad' in opt:
        f.margin_left=f.margin_right=f.margin_bottom=f.margin_top=Pt(opt['pad'])
    for p in f.paragraphs:
        if 'align' in opt:
            p.alignment=getattr(PP_ALIGN,opt['align'].upper())
        if 'level' in opt:
            p.level=opt['level']
        if 'after' in opt:
            p.space_after=Pt(opt['after'])
        for r in p.runs:
            if 'pt' in opt:
                r.font.size=Pt(opt['pt'])
            if 'bold' in opt:
                r.font.bold=opt['bold']
            if 'color' in opt:
                r.font.color.rgb=RGBColor.from_string(opt['color'].lstrip('#'))
            if 'font' in opt:
                r.font.name=opt['font']
                pr=r._r.get_or_add_rPr()
                ea=pr.find(qn('a:ea'))
                if ea is None:
                    ea=ET.Element(qn('a:ea')); pr.find(qn('a:latin')).addnext(ea)
                ea.set('typeface',opt['font'])


def put(f, text, opt):
    # Preserve pPr and first-run typography per paragraph; do not propagate hyperlinks.
    ps=list(f.paragraphs)
    lines=str(text).split('\n')
    for i,line in enumerate(lines):
        if i>=len(ps):
            f._txBody.append(deepcopy(f.paragraphs[-1]._p))
        p=f.paragraphs[i]
        rpr=deepcopy(p.runs[0]._r.rPr) if p.runs else None
        p.clear()
        p.text=line
        if rpr is not None:
            for x in list(rpr):
                if ET.QName(x).localname.startswith('hlink'):
                    rpr.remove(x)
            for r in p.runs:
                r._r.insert(0,deepcopy(rpr))
    for p in ps[len(lines):]:
        f._txBody.remove(p._p)
    style(f,opt)


def rect(box):
    require(len(box)==4 and min(box[2:])>0, f'bad inch rect {box}')
    return [Inches(x) for x in box]


def contain(file,box):
    x,y,w,h=rect(box)
    with Image.open(file) as im:
        iw,ih=im.size
    k=min(w/iw,h/ih)
    a,b=int(iw*k),int(ih*k)
    return x+(w-a)//2,y+(h-b)//2,a,b


def move(s,vals):
    s.left,s.top,s.width,s.height=vals


def alt(s,text):
    next(s._element.iter(qn('p:cNvPr'))).set('descr',text)


def apply(sl, op, number):
    verb,key,*args=op
    opt=args.pop() if args and isinstance(args[-1],dict) else {}
    slot=None
    if verb in ('image','table','chart') and isinstance(key,(str,int)):
        slot=shape(sl,key)
        require(slot.is_placeholder and not textof(slot).strip() and slot._element.tag==qn('p:sp'),
                'need an empty content placeholder; use swap for existing image')
        key=geom(slot)
    if verb=='field':
        source=shape(sl.slide_layout,key)
        require(source.is_placeholder and str(source.placeholder_format.type).startswith(('SLIDE_NUMBER','FOOTER','DATE')),'not a field slot')
        require(all(ph(x)!=ph(source) for x in walk(sl.shapes)),'field already exists')
        sl.shapes.clone_placeholder(source)
        s=shape(sl,ph(source))
        if args:
            put(frame(s),args[0],opt)
        else:
            tx=deepcopy(source._element.find(qn('p:txBody')))
            require(tx is not None and any(True for _ in tx.iter(qn('a:fld'))),'provide footer text')
            for fld in tx.iter(qn('a:fld')):
                fld.set('id','{'+str(uuid.uuid4()).upper()+'}')
                if fld.get('type')=='slidenum':
                    text=fld.find(qn('a:t'))
                    if text is not None:
                        text.text=str(number)
            s._element.replace(frame(s)._txBody,tx)
    elif verb=='box':
        text,=args
        s=sl.shapes.add_textbox(*rect(key))
        put(frame(s),text,{'fixed':True,'wrap':True,**opt})
    elif verb=='image':
        file,caption=args
        s=sl.shapes.add_picture(str(file),*contain(file,key)); alt(s,caption)
    elif verb=='table':
        rows,=args
        n=len(rows[0]); require(n and all(len(r)==n for r in rows),'ragged table')
        s=sl.shapes.add_table(len(rows),n,*rect(key))
        opt=dict(opt); widths=opt.pop('widths',None)
        if widths is not None:
            require(len(widths)==n and min(widths)>0,'one positive width weight per table column')
            total=s.width; used=0
            for j,col in enumerate(s.table.columns):
                width=round(total*widths[j]/sum(widths)) if j+1<n else total-used
                require(width>0,'zero-width column')
                col.width=width; used+=width
        for i,r in enumerate(rows):
            for j,value in enumerate(r):
                put(frame(s,(i,j)),value,opt)
    elif verb=='chart':
        kind,categories,series=args
        data=CategoryChartData(); data.categories=categories
        for row in series:
            name,values,*fmt=row
            require(len(categories)==len(values),'series length mismatch')
            data.add_series(name,values,*fmt)
        s=sl.shapes.add_chart(getattr(XL_CHART_TYPE,kind),*rect(key),data)
        s.chart.has_legend=len(series)>1
    else:
        s=shape(sl,key)
        if verb=='replace':
            patch(frame(s),*args)
        elif verb=='put':
            text,=args
            put(frame(s),text,opt)
        elif verb=='points':
            pairs,=args
            require(pairs and all(isinstance(t,(list,tuple)) and len(t)==2 and
                    all(isinstance(a,str) and a.strip() and '\n' not in a and '\v' not in a for a in t) for t in pairs),
                    'points expects [(lead, explanation), ...]')
            f=frame(s)
            put(f,'\n'.join(x for x,y in pairs),opt)
            for para,(head,tail) in zip(f.paragraphs,pairs):
                lead=para.runs[0]; rest=deepcopy(lead._r)
                lead._r.addnext(rest); para.runs[1].text=tail
                lead.font.bold=True; para.runs[1].font.bold=False
        elif verb=='cell':
            i,j,text=args; put(frame(s,(i,j)),text,opt)
        elif verb=='format':
            style(frame(s),opt)
        elif verb=='move':
            move(s,rect(*args))
        elif verb=='alt':
            alt(s,*args)
        elif verb=='swap':
            file,caption=args
            b=s._element.find('p:blipFill/a:blip', namespaces={'p':ET.QName(qn('p:pic')).namespace,'a':ET.QName(qn('a:blip')).namespace})
            require(b is not None and b.get(qn('r:embed')) and not list(b), 'swap supports ordinary embedded rasters without effects only')
            rid=sl.part.get_or_add_image_part(str(file))[1]
            b.set(qn('r:embed'),rid)
            if not opt.get('keep_crop'):
                move(s,contain(file,geom(s)))
                s.crop_left=s.crop_top=s.crop_right=s.crop_bottom=0
            alt(s,caption)
        elif verb=='remove':
            require(s.shape_type!=MSO_SHAPE_TYPE.GROUP,'remove members explicitly')
            s._element.getparent().remove(s._element)
        else:
            raise ValueError(f'unknown op {verb}')
    if slot is not None:
        node=s._element
        old=slot._element
        nv=next(node.iter(qn('p:cNvPr')))
        nv.set('id',str(slot.shape_id)); nv.set('name',slot.name)
        # Keep the placeholder identity, id, and stacking order. Explicit xfrm
        # preserves contain rather than silently cropping the source raster.
        next(node.iter(qn('p:nvPr'))).insert(0,deepcopy(next(old.iter(qn('p:ph')))))
        old.getparent().replace(old,node)
    return s.shape_id


def snapshot(pkg):
    out={}
    for p in pkg.iter_parts():
        key=p.partname.lstrip('/')
        require(key not in out,'duplicate part '+key)
        out[key]=digest(p.blob)
        if len(p.rels):
            out[p.partname.rels_uri.lstrip('/')]=digest(p.rels.xml)
    return out


def objects(sl):
    out={}
    for s in walk(sl.shapes):
        e=s._element
        if s.shape_type==MSO_SHAPE_TYPE.GROUP:
            e=deepcopy(e)
            for child in list(e):
                if ET.QName(child).localname not in ('nvGrpSpPr','grpSpPr'):
                    e.remove(child)
        require(s.shape_id not in out,'duplicate shape ID')
        out[s.shape_id]=digest(ET.tostring(e,method='c14n',exclusive=True))
    return out


def append(prs,layout):
    # Bypass Presentation.slides, whose getter renumbers even untouched parts.
    parent=prs.part; pkg=parent.package
    name=pkg.next_partname('/ppt/slides/slide%d.xml')
    part=SlidePart.new(name,pkg,layout.part)
    rid=parent.relate_to(part,RT.SLIDE)
    part.slide.shapes.clone_layout_placeholders(layout)
    return prs._element.get_or_add_sldIdLst().add_sldId(rid),part.slide


def assemble(file, order, specs, dest):
    prs=load(file); pkg=prs.part.package
    before=snapshot(pkg)
    had_master=any(r.reltype==RT.NOTES_MASTER for r in prs.part.rels._rels.values())
    orig=pages(prs); ls=layouts(prs)
    lst=prs._element.get_or_add_sldIdLst(); old=list(lst)
    allowed=set(); chosen=[]; deltas=[]; protected=[]
    unchanged_notes={sl.part.partname:note(sl) for sl in orig}
    for n,src in enumerate(order,1):
        if type(src) is int and 1<=src<=len(orig) and ('notes' in specs.get(n,{}) or 'note_replace' in specs.get(n,{})):
            unchanged_notes.pop(orig[src-1].part.partname,None)
    for n,src in enumerate(order,1):
        spec=specs.get(n,{})
        if type(src) is int:
            require(1<=src<=len(old) and old[src-1] not in chosen,f'bad or duplicate original slide {src}')
            node,sl=old[src-1],orig[src-1]
        else:
            require(str(src).startswith('L') and src[1:].isdigit(),f'bad layout {src}')
            node,sl=append(prs,ls[int(src[1:])])
        chosen.append(node)
        edits=[]; initial=objects(sl)
        for op in spec.get('ops',[]):
            try:
                sid=apply(sl,op,n+int(prs._element.get('firstSlideNum','1'))-1)
            except Exception as exc:
                raise ValueError(f'final slide {n}, op {str(op)[:120]}: {exc}') from exc
            edits.append(dict(action=op[0],id=sid))
        final=objects(sl)
        changed=sorted(k for k in initial.keys()|final.keys() if initial.get(k)!=final.get(k))
        require(set(changed)<={e['id'] for e in edits},f'unlisted object delta on {n}: {changed}')
        key=sl.part.partname
        if edits:
            allowed.update([key,key.rels_uri])
        elif isinstance(src,int):
            protected.append(key.lstrip('/'))
        prior=note(sl)
        if 'notes' in spec or 'note_replace' in spec:
            require(not ('notes' in spec and 'note_replace' in spec),'choose one notes operation')
            notes=sl.notes_slide
            allowed.update([notes.part.partname,notes.part.partname.rels_uri,key.rels_uri])
            f=notes.notes_text_frame
            require(f is not None,'no notes body placeholder')
            if 'notes' in spec:
                put(f,spec['notes'],{})
            else:
                for repl in spec['note_replace']:
                    patch(f,*repl)
        deltas.append(dict(slide=n,base=src,part=key.lstrip('/'),edits=edits,object_delta=changed,
            unchanged_objects=sorted(initial.keys()-set(changed)),notes_changed=prior!=note(sl),notes=note(sl)))
    # python-pptx may create the notes relationship but not its list entry.
    root=prs._element
    if not had_master and root.find(qn('p:notesMasterIdLst')) is None:
        ids=[rel.rId for rel in prs.part.rels._rels.values() if rel.reltype==RT.NOTES_MASTER]
        if ids:
            group=ET.Element(qn('p:notesMasterIdLst'))
            ET.SubElement(group,qn('p:notesMasterId')).set(qn('r:id'),ids[0])
            root.insert(1 if root.find(qn('p:sldMasterIdLst')) is not None else 0,group)
            allowed.add(prs.part.partname)
    if chosen!=old:
        allowed.add(prs.part.partname)
        for node in list(lst):
            lst.remove(node)
        for node in chosen:
            lst.append(node)
        for node in old:
            if node not in chosen:
                prs.part.drop_rel(node.rId)
    allowed.add(prs.part.partname.rels_uri)
    after=snapshot(pkg)
    modified={k for k in before.keys() & after.keys() if before[k]!=after[k]}
    unexpected=modified-{k.lstrip('/') for k in allowed}
    require(not unexpected,f'unexpected shared changes: {unexpected}')
    staged=BytesIO(); prs.save(staged)
    with ZipFile(file) as raw, ZipFile(staged) as made, ZipFile(dest,'w',ZIP_DEFLATED) as dst:
        a,b=set(raw.namelist()),set(made.namelist())
        require(len(b)==len(made.namelist()),'duplicate zip entries')
        require(not any(x.startswith('_xmlsignatures/') for x in a),'signed file; request unsigned copy')
        same_parts=(before.keys()==after.keys() and not str(file).lower().endswith('.potx'))
        names=b | (a-before.keys())
        added=after.keys()-before.keys()
        for name in sorted(names):
            keep=name in a and name not in modified and name not in added
            if name=='[Content_Types].xml' and not same_parts:
                keep=False
            dst.writestr(name,(raw if keep else made).read(name))
    with ZipFile(file) as raw, ZipFile(dest) as out:
        require(out.testzip() is None,'zip CRC error')
        new=set(out.namelist()); changed=sorted(k for k in a & new if raw.read(k)!=out.read(k))
        require(not set(protected)&set(changed),'untouched slide bytes changed')
        report=dict(changed=changed,added=sorted(new-a),removed=sorted(a-new),identical=len(a&new)-len(changed),protected_slides=protected)
    reopened=pages(load(dest))
    require(len(reopened)==len(order),'slide count mismatch')
    for sl,d in zip(reopened,deltas):
        if sl.part.partname in unchanged_notes:
            require(unchanged_notes[sl.part.partname]==note(sl),'unrequested notes change')
        require(sl.part.partname.lstrip('/')==d['part'] and note(sl)==d['notes'],'order/notes readback mismatch')
    return dict(parts=report,pages=deltas)
