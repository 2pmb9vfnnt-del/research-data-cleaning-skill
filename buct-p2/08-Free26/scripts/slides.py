"""Template-native assembly. All geometry calculations use EMU."""
from __future__ import annotations
from collections import Counter
from decimal import Decimal
from zipfile import ZipFile
import math
import re
import shutil
import unicodedata

from core import contained, integer, load, need, note_text, page_refs, sha, text

TITLE = {'TITLE', 'CENTER_TITLE', 'VERTICAL_TITLE'}
BODY = {'BODY', 'OBJECT', 'SUBTITLE'}
MEDIA = {'PICTURE', 'CHART', 'TABLE', 'BITMAP', 'MEDIA_CLIP'}
FOOT = {'DATE', 'SLIDE_NUMBER', 'FOOTER', 'HEADER'}


def rect(sh):
    q = tuple(getattr(sh, a, None) for a in ('left', 'top', 'width', 'height'))
    return tuple(map(int, q)) if all(x is not None for x in q) and min(q[2:]) > 0 else None


def ph(sh):
    return sh.placeholder_format.type.name if sh.is_placeholder else None


def gx(q):
    return q[0] + q[2]


def gy(q):
    return q[1] + q[3]


def intersection(a, b):
    x,y = max(a[0],b[0]), max(a[1],b[1]); r,s = min(gx(a),gx(b)), min(gy(a),gy(b))
    return (x,y,r-x,s-y) if r>x and s>y else None


def inside(q,w,h):
    return q and q[0] >= 0 and q[1] >= 0 and gx(q)<=w and gy(q)<=h


def bounds(q,w,h):
    return [round(v/z,5) for v,z in zip(q,(w,h,w,h))] if q else None


def box(q,w,h):
    need(isinstance(q,list) and len(q)==4 and all(type(v) in (int,float) and math.isfinite(v) for v in q), 'Box must be [x,y,w,h] normalized')
    q = tuple(round(v*z) for v,z in zip(q,(w,h,w,h)))
    need(inside(q,w,h) and min(q[2:])>0, f'Box outside slide or empty: {q}')
    return q


def record(sh,w,h):
    d = {'id':sh.shape_id, 'name':sh.name, 'type':sh.shape_type.name, 'box':bounds(rect(sh),w,h)}
    if sh.is_placeholder:
        d.update(idx=sh.placeholder_format.idx, placeholder=ph(sh))
    if sh.has_text_frame and sh.text.strip():
        d['text'] = sh.text[:240]
    return d


def flat(prs):
    return [(mi, li, lay) for mi,m in enumerate(prs.slide_masters) for li,lay in enumerate(m.slide_layouts)]


def inspect(path):
    from pptx import Presentation
    from lxml import etree
    p = Presentation(path)
    w,h = p.slide_width,p.slide_height
    lays = flat(p)
    def rec(it):
        return [record(s,w,h) for s in it.shapes]
    artifact = {'aspect':round(w/h,4), 'size_pt':[round(w/12700,1),round(h/12700,1)], 'masters':[], 'layouts':[], 'slides':[], 'themes':[]}
    artifact['masters'] = [{'master':i, 'shapes':rec(m)} for i,m in enumerate(p.slide_masters)]
    artifact['layouts'] = [{'id':i, 'master':mi, 'local':li, 'name':l.name, 'shapes':rec(l)} for i,(mi,li,l) in enumerate(lays)]
    layout_ids = {str(l.part.partname):i for i,(_,_,l) in enumerate(lays)}
    artifact['slides'] = [{'slide':i,'slide_id':s.slide_id,'layout':layout_ids[str(s.slide_layout.part.partname)],'shapes':rec(s)} for i,s in enumerate(p.slides,1)]
    from hashlib import sha256
    for d,sl in zip(artifact['slides'],p.slides):
        d['title']=sl.shapes.title.text if sl.shapes.title is not None and sl.shapes.title.has_text_frame else None
        d['notes']=existing_notes(sl)
        d['notes_sha256']=sha256(d['notes'].encode()).hexdigest() if d['notes'] is not None else None
        for row,sh in zip(d['shapes'],sl.shapes):
            if sh.has_text_frame: row['text']=sh.text
            if sh.has_table: row['cells']=[[c.text for c in r.cells] for r in sh.table.rows]
            if sh.has_chart:
                try: row['chart']=[{'name':s.name,'values':list(s.values)} for s in sh.chart.series]
                except Exception: row['chart']='inspect original'
    with ZipFile(path) as z:
        for n in z.namelist():
            if re.fullmatch(r'ppt/theme/theme\d+\.xml',n):
                r = etree.fromstring(z.read(n))
                from pptx.oxml.ns import nsmap
                ns=nsmap('a')
                major=r.xpath('.//a:majorFont/a:latin/@typeface',namespaces=ns)
                minor=r.xpath('.//a:minorFont/a:latin/@typeface',namespaces=ns)
                east=r.xpath('.//a:majorFont/a:ea/@typeface | .//a:minorFont/a:ea/@typeface | .//a:font[@script="Hans" or @script="Hant"]/@typeface',namespaces=ns)
                artifact['themes'].append({'part':n, 'major':major, 'minor':minor, 'east_asian':list(dict.fromkeys(f for f in east if f))})
    return artifact


def compatible(template,start):
    """Fingerprint real parts; not a verdict on visual equivalence."""
    from lxml import etree
    from pptx import Presentation
    from hashlib import sha256
    def sigs(path):
        p=Presentation(path)
        parser=etree.XMLParser(remove_blank_text=True, resolve_entities=False, no_network=True)
        def digest(blob, xml):
            if xml: blob=etree.tostring(etree.fromstring(blob,parser),method='c14n')
            return sha256(blob).hexdigest()
        c=Counter()
        for master in p.slide_masters:
            for owner in [master,*master.slide_layouts]:
                part=owner.part
                links=[]
                for key,rel in part.rels.items():
                    typ=rel.reltype.rsplit('/',1)[-1]
                    if rel.is_external: sig=rel.target_ref
                    elif typ in ('slideLayout','slideMaster'): sig=typ
                    else:
                        target=rel.target_part
                        sig=digest(target.blob,str(target.partname).endswith('.xml'))
                    links.append((key,typ,sig))
                c[(type(owner).__name__,digest(part.blob,True),tuple(sorted(links)))]+=1
        return c
    a,b=sigs(template),sigs(start)
    def size(path):
        p=Presentation(path); return [p.slide_width,p.slide_height]
    return {'same_canvas':size(template)==size(start),'template_parts':sum(a.values()),'deck_parts':sum(b.values()),'matching_parts':sum((a&b).values()),'identical':a==b}


def uwidth(s):
    n=0.0
    for c in s:
        if unicodedata.combining(c):
            continue
        if c in 'MW@%×±': n+=0.91
        elif c in 'ilI1.,:;|\' ': n+=0.32
        elif unicodedata.east_asian_width(c) in 'WF': n+=1.04
        elif c.isupper(): n+=0.73
        else: n+=0.62
    return n


def estimated(s, pts, width):
    """Conservative line wrapping. A renderer, not this heuristic, decides real fit."""
    lim = max(0.01,width/12700/pts * 0.94)
    long_token = False
    lines = 0
    for ln in s.splitlines() or ['']:
        used=0; lines+=1
        for token in re.findall(r'[A-Za-z0-9][A-Za-z0-9_.,/:+%\-]*|\s+|.',ln):
            d=uwidth(token)
            long_token |= d>=lim
            if used and used+d>lim:
                lines+=1; used=0
            used+=d
    return lines, long_token


def write_text(sh,s,pts,multi=False):
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
    from pptx.util import Pt
    from pptx.oxml.xmlchemy import OxmlElement
    tf=sh.text_frame
    tf.clear()
    tf.word_wrap=True
    tf.auto_size=MSO_AUTO_SIZE.NONE
    tf.margin_left=tf.margin_right=Pt(3)
    tf.margin_top=tf.margin_bottom=Pt(2)
    tf.vertical_anchor=MSO_ANCHOR.TOP
    for j,seg in enumerate(s):
        p=tf.paragraphs[0] if j==0 else tf.add_paragraph()
        p.text=seg
        p.level=0
        p.space_before=Pt(0)
        p.space_after=Pt(5 if multi else 0)
        p.line_spacing=1.12
        # Using deliberate text and spacing, not inherited phantom bullets.
        pPr=p._p.get_or_add_pPr()
        for el in list(pPr):
            if el.tag.split('}')[-1] in {'buNone','buAutoNum','buChar','buBlip'}:
                pPr.remove(el)
        pPr.insert_element_before(OxmlElement('a:buNone'), 'a:tabLst','a:defRPr','a:extLst')
        pPr.set('marL','0'); pPr.set('indent','0')
        for run in p.runs:
            run.font.size=Pt(pts)


def font_config(plan,p):
    args={'title':30,'body':22,'caption':14,'table':16,'chart':14,'source':13}
    limits={'title':24,'body':18,'caption':12,'table':14,'chart':12,'source':11}
    for cfg in (plan.get('font_pt',{}), p.get('font_pt',{})):
        for k,v in cfg.items():
            need(k in args and integer(v) and 8<=v<=72, f'Invalid font setting {k}: {v}')
            args[k]=v
    return args,[f'{k} font {v} pt below default readability floor {limits[k]} pt; confirm case exception' for k,v in args.items() if v<limits[k]]


def fixed_boxes(slide,w,h,kept):
    zones=[]
    for owner in (slide.slide_layout.slide_master, slide.slide_layout):
        for sh in owner.shapes:
            q=rect(sh)
            if not q or (ph(sh) and ph(sh) not in FOOT):
                continue
            # Background plates and edge design are checked in render, not treated as tiny obstacles.
            if q[2]*q[3] >= .55*w*h:
                continue
            zones.append((q,sh.name))
    return zones+[(rect(sh),sh.name) for sh in kept if rect(sh)]


def rel_namespace():
    from pptx.oxml.ns import nsmap
    return '{'+nsmap('r')['r']+'}'


def part_hashes(sh,slide):
    """Content and linked blob digest for explicitly kept shapes."""
    from hashlib import sha256
    vals=[]
    for el in sh._element.iter():
        for k,v in el.attrib.items():
            if k.startswith(rel_namespace()) and v in slide.part.rels:
                r = slide.part.rels[v]
                vals.append(r.target_ref if r.is_external else sha256(r.target_part.blob).hexdigest())
    return sha256(sh._element.xml.encode()).hexdigest(), vals


def layouts_score(lay, p,w,h):
    s=0; candidates=[]
    for sh in lay.placeholders:
        q=rect(sh)
        if ph(sh) in TITLE and inside(q,w,h):
            s+=4
        if ph(sh) in BODY|MEDIA and inside(q,w,h) and q[3]>.1*h:
            candidates.append(q)
    n=len(p.get('visuals',[]))+(bool(p.get('body')))
    if candidates:
        s+=4*min(len(candidates),max(1,n)) + 4*max(q[2]*q[3] for q in candidates)/(w*h)
    if len(candidates)>max(n,1):
        s-=0.7
    if p['role']=='cover' and any(ph(sh)=='CENTER_TITLE' for sh in lay.placeholders):
        s+=5
    if p['role']!='cover' and any(ph(sh)=='CENTER_TITLE' for sh in lay.placeholders):
        s-=4
    return s


def grid(q,n,with_body):
    x,y,w,h=q; gap=round(w*.025)
    if with_body and n:
        bw=round(w*(.36 if n==1 else .32))
        b=(x,y,bw,h)
        first=x+bw+gap
        w=w-bw-gap
    else:
        b=q if with_body else None
        first=x
    if not n:
        return b,[]
    vw=(w-(n-1)*gap)//n
    return b,[(first+i*(vw+gap),y,vw,h) for i in range(n)]


def remove_shape(sh):
    el=sh._element
    el.getparent().remove(el)


def get_slots(slide,p,w,h,kept,spec,font):
    form={s.placeholder_format.idx:(s,rect(s)) for s in slide.placeholders if inside(rect(s),w,h) and s.shape_id not in {v.shape_id for v in kept}}
    title_opts=[q for q in form.values() if ph(q[0]) in TITLE]
    t=title_opts[0] if title_opts else (None,box([.055,.052,.89,.14],w,h))
    n=len(p.get('visuals',[])); has_body=bool(p.get('body'))
    taken=set()
    def lookup(k,default):
        if k not in spec:
            r=default
        elif type(spec[k]) is int:
            need(spec[k] in form, f'{k}: no usable placeholder idx {spec[k]} on this slide')
            r=form[spec[k]]
            kinds=TITLE|BODY if k=='title' else BODY if k=='body' else BODY|MEDIA
            need(ph(r[0]) in kinds, f'{k}: incompatible placeholder {ph(r[0])}')
        else:
            r=(None,box(spec[k],w,h))
        if r and r[0] is not None:
            need(r[0].shape_id not in taken, f'{k}: the placeholder has already been used')
            taken.add(r[0].shape_id)
        return r
    t=lookup('title',t)
    zones=fixed_boxes(slide,w,h,kept)+[(box(q,w,h),'explicit reserve') for q in p.get('reserve',[])]
    floor=max(round(h*.20),gy(t[1])+round(h*.025))
    ceiling=round(h*.91)
    for q,name in zones:
        if q[1]>=round(.72*h) and q[2]>.26*w:
            ceiling=min(ceiling,q[1]-round(h*.02))
    # A centered cover layout or side header can have the actual subtitle above this convenience floor.
    field=[v for v in form.values() if ph(v[0]) in BODY|MEDIA and not intersection(v[1],t[1]) and v[1][3]>.085*h and v[0].shape_id not in taken]
    field.sort(key=lambda v:(v[1][0],v[1][1]))
    def viable(q):
        return not any(intersection(q,z) and intersection(q,z)[2]*intersection(q,z)[3]>.045*q[2]*q[3] for z,_ in zones)
    field=[v for v in field if viable(v[1])]
    fallback=(round(.055*w),floor,round(.89*w),max(0,ceiling-floor))
    need(n<=3, 'Too many visuals on one page; use at most three')
    content=max(field,key=lambda v:v[1][2]*v[1][3],default=(None,fallback))
    if n+has_body<=1:
        body=next((v for v in sorted(field,key=lambda v:-v[1][2]*v[1][3]) if ph(v[0]) in BODY),(None,content[1])) if has_body else None
        media=[content] if n else []
    else:
        # Consume distinct, non-overlapping template slots if they suffice.
        body=next((v for v in field if ph(v[0]) in BODY),None) if has_body else None
        prior=[body[1]] if body else []
        media=[]
        for v in field:
            if not any(intersection(v[1],q) for q in prior):
                media.append(v); prior.append(v[1])
        if (not body and has_body) or len(media)<n:
            # Subdivide actual fields; never bridge a template gutter just to get a wider canvas.
            if media and (body or not has_body):
                last=media.pop()[1]
                _,vv=grid(last,n-len(media),False)
                media.extend((None,q) for q in vv)
            else:
                b, vv=grid(content[1],n,has_body)
                body=((content[0] if content[0] is not None and ph(content[0]) in BODY else None),b) if b else None
                media=[(None,q) for q in vv]
    # Avoid an overflowing table or a cramped chart in an auto-split pair.
    # Never reinterpret pinned boxes, cross a column gutter, or reduce font sizes.
    if (body and n==2 and not (set(spec)-{'title'}) and len(field)==2
            and [v['kind'] for v in p['visuals']]==['table','chart']
            and all(sh is None for sh,_ in media)):
        left=body[1]; right=field[1][1]
        if left==field[0][1] and gx(left)<=right[0]:
            alt=stack_table(p,font,left,right,media[0][1],ceiling,zones)
            if alt:
                b,tbl,plot=alt
                body=(body[0],b); media=[(None,tbl),(None,plot)]
    # Do not auto-allocate a placeholder reserved explicitly for another slot.
    pinned={v for k,v in spec.items() if k!='title' and type(v) is int}
    def for_key(k,v):
        if k not in spec and v and v[0] is not None and v[0].placeholder_format.idx in pinned:
            return (None,v[1])
        return v
    body=lookup('body',for_key('body',body)) if has_body else None
    media=[lookup(f'v{i+1}',for_key(f'v{i+1}',v)) for i,v in enumerate(media[:n])]
    need(not (spec.keys()-({'title'}|({'body'} if has_body else set())|{f'v{i+1}' for i in range(n)})), 'slots has unused keys')
    return t,body,media,zones,ceiling


def chart(slide,v,q,pts):
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Pt
    rows=v['cells']; d=CategoryChartData(); d.categories=[r[0] for r in rows[1:]]
    need(len(rows)<=13 and len(rows[0])<=5, 'Split the chart: at most 12 categories and 4 series')
    need(len({r[0] for r in rows[1:]})==len(rows)-1, 'Chart category labels must be distinct')
    for k,h in enumerate(rows[0][1:],1):
        values=[]
        for row in rows[1:]:
            s=row[k]
            need(re.fullmatch(r'[+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?',s), f'Not an exact plain decimal chart value: {s!r}; use a native table or preserve original figure')
            dec=Decimal(s.replace('−','-')); num=float(dec)
            need(math.isfinite(num) and Decimal(str(num))==dec, f'Chart would lose decimal precision for {s!r}; use table')
            values.append(num)
        d.add_series(h,values)
    sh=slide.shapes.add_chart({'column':XL_CHART_TYPE.COLUMN_CLUSTERED,'bar':XL_CHART_TYPE.BAR_CLUSTERED,'line':XL_CHART_TYPE.LINE_MARKERS}[v['chart']],*q,d)
    c=sh.chart
    if 'series_theme' in v:
        from pptx.enum.dml import MSO_THEME_COLOR
        names=v['series_theme']
        need(v['chart'] in ('column','bar') and len(names)==len(c.series) and len(set(names))==len(names),
             'series_theme wants one distinct theme name per column/bar series')
        for series,color in zip(c.series,names):
            need(color in ('DARK_1','DARK_2',*(f'ACCENT_{j}' for j in range(1,7))), 'Use Office theme slots for series')
            fill=series.format.fill; fill.solid(); fill.fore_color.theme_color=MSO_THEME_COLOR[color]
    c.has_legend=len(rows[0])>2
    if c.has_legend:
        c.legend.position=XL_LEGEND_POSITION.BOTTOM; c.legend.include_in_layout=False
        c.legend.font.size=Pt(pts)
    for ax in [c.category_axis,c.value_axis]:
        ax.tick_labels.font.size=Pt(pts)
    c.value_axis.has_title=True
    c.value_axis.axis_title.text_frame.text=v['unit']
    for p in c.value_axis.axis_title.text_frame.paragraphs:
        for r in p.runs: r.font.size=Pt(pts)
    if v['chart'] in ('bar','column'):
        vals=[float(Decimal(row[k].replace('−','-'))) for row in rows[1:] for k in range(1,len(row))]
        if min(vals)>=0: c.value_axis.minimum_scale=0
        if max(vals)<=0: c.value_axis.maximum_scale=0
    return sh


def caption_height(v,width,pts):
    cap=v['caption']+'  ['+', '.join(v['e'])+']'
    n,_=estimated(cap,pts,width-6*12700)
    if v['kind']=='table' and n>1:
        return cap,round((n*pts*1.55+6)*12700)
    return cap,round((n*pts*1.20+5)*12700)


def chart_width_pt(v,pts):
    # Single-row keys, plus a category band with some room for tick marks and axis title.
    labels=v['cells'][0][1:]
    keys=sum(uwidth(s)+1.6 for s in labels) if len(labels)>1 else 0
    ticks=0 if v['chart']=='bar' else 4+sum(uwidth(r[0])+.6 for r in v['cells'][1:])
    return max(keys,ticks)*pts


def stack_table(page,font,left,right,narrow,ceiling,zones):
    tab,chart_spec=page['visuals']; pt=12700
    def allowance(v,w): return caption_height(v,w,font['caption'])[1]+3*pt
    def required(w):
        warnings=[]
        _,rows=table_dims(tab['cells'],w,font['table'],warnings.append)
        return sum(rows)+allowance(tab,w),warnings
    if required(narrow[2])[0]<=narrow[3] and chart_width_pt(chart_spec,font['chart'])*pt<=narrow[2]: return None
    x,y,w,h=left; rx,ry,rw,rh=right
    th,warnings=required(w)
    if warnings or min(w,rw)<100*pt: return None
    lines=[estimated(b['text'],font['body'],w-6*pt) for b in page['body']]
    if any(long for _,long in lines): return None
    bh=round((sum(n for n,_ in lines)*font['body']*1.4+len(lines)*5+8)*pt)
    th+=7*pt  # clearance for native row growth
    rh=min(ry+rh,ceiling)-ry
    if bh+12*pt+th>min(y+h,ceiling)-y or rh<130*pt+allowance(chart_spec,rw): return None
    boxes=((x,y,w,bh),(x,y+bh+12*pt,w,th),(rx,ry,rw,rh))
    if any(intersection(q,z) for q in boxes for z,_ in zones): return None
    return boxes


def table_dims(cells,w,pts,issue,compact=False):
    n,m=len(cells),len(cells[0])
    need(n<=15 and m<=9, 'Split the table or use a crop: too many cells for one slide')
    z=[max(2.3, min(19,max(uwidth(r[j]) for r in cells))) for j in range(m)]
    widths=[int(w*(x/sum(z))) for x in z]; widths[-1]+=w-sum(widths)
    # Compact retry: same type size, smaller cell padding. Respect indivisible
    # tokens first; distribute any deficit over the other columns' spare width.
    pad=4 if compact else 8
    if compact:
        lower=[math.ceil((pad+pts*max(uwidth(tok) for t in col for tok in
                 re.findall(r'[A-Za-z0-9][A-Za-z0-9_.,/:+%\-]*|\s+|.',t))/.94)*12700)+1
               for col in zip(*cells)]
        if sum(lower)<=w:
            spare=[max(0,a-b) for a,b in zip(widths,lower)]
            widths=[lo+extra*(w-sum(lower))//max(1,sum(spare)) for lo,extra in zip(lower,spare)]
            widths[spare.index(max(spare))]+=w-sum(widths)
    heights=[]
    for i,row in enumerate(cells):
        ns=[estimated(t,pts,cw-pad*12700) for t,cw in zip(row,widths)]
        if any(a[1] for a in ns): issue(f'table row {i+1} has a token wider than its cell')
        lines=max(a[0] for a in ns)
        heights.append(round(12700*(lines*pts*1.30+5 if compact else lines*pts*1.21+9)))
    return widths,heights


def fit_table(v,slot,pts,caption_pt,slide_w,slide_h,label,pinned):
    """Plan once before creating any table. A slot bounds rows AND caption."""
    pt=12700; w,h=slot[2:]; cells=v['cells']
    def trial(width):
        cap,ch=caption_height(v,width,caption_pt)
        _,long=estimated(cap,caption_pt,width-6*pt)
        allowance=ch+3*pt
        for compact in (False,True):
            warnings=['caption has a token wider than its slot'] if long else []
            cols,rows=table_dims(cells,width,pts,warnings.append,compact)
            # Multiline native rows can grow in Office, even without changing font.
            growth=sum(max(0,round((r-9*pt)*.12)-3*pt) for r in rows) if pinned and not compact else 0
            required=sum(rows)+max(7*pt,growth)+allowance
            if not warnings and required<=h:
                return (cols,rows,compact,required-allowance),None,required
        return None,(warnings[0] if warnings else None),required
    fit,warning,required=trial(w)
    if fit: return fit
    # Offer a one-dimension repair for approval, never apply it. Recompute
    # wrapping (including caption) at the proposed normalized width.
    advice=(warning if warning else f'compact layout needs {required/pt:.2f} pt including caption and clearance')+'; '
    want=math.ceil(required/slide_h*100000)/100000
    if not warning and slot[1]+round(want*slide_h)<=slide_h:
        advice+=f'if authorized and clear, request height {want:.5f} normalized at this width; '
    else:
        for step in range(1,1+min(400,(slide_w-slot[0]-w)//pt)):
            want=math.ceil((w+step*pt)/slide_w*100000)/100000
            width=round(want*slide_w)
            if slot[0]+width<=slide_w and trial(width)[0]:
                advice+=f'if authorized and clear, request width {want:.5f} normalized at this height; '
                break
    axis='columns, repeating the label column' if warning else 'data rows, repeating the header'
    advice+=f'otherwise request a split by {axis} and matching row_e on each page'
    raise ValueError(f'{label}: table cannot safely fit {w/pt:.2f} x {h/pt:.2f} pt at {pts} pt; {advice}. '
                     'Keep locked slots, fonts, facts and slide limits unchanged without approval.')


def table(slide,v,q,pts,widths,heights,compact):
    from pptx.util import Pt
    cells=v['cells']; n,m=len(cells),len(cells[0]); w,h=q[2:]
    need(sum(heights)<=h and sum(widths)==w, 'Table outside planned area')
    sh=slide.shapes.add_table(n,m,q[0],q[1],w,h)
    tb=sh.table
    for j,wd in enumerate(widths): tb.columns[j].width=wd
    for i,hh in enumerate(heights): tb.rows[i].height=hh
    for i,row in enumerate(cells):
        for j,t in enumerate(row):
            cell=tb.cell(i,j)
            write_text(cell,[t],pts)
            cell.margin_left=cell.margin_right=Pt(4); cell.margin_top=cell.margin_bottom=Pt(3)
            if compact:
                cell.margin_left=cell.margin_right=cell.margin_top=cell.margin_bottom=Pt(2)
                for para in cell.text_frame.paragraphs: para.line_spacing=1.08
            if i==0:
                for r in cell.text_frame.paragraphs[0].runs: r.font.bold=True
    return sh


def existing_notes(slide):
    # Accessing notes_slide unconditionally creates a new part on a slide without notes.
    nf=slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
    return nf.text if nf is not None else None


def unchanged_page(sl,page,plan,w,h,i,issue):
    """Explicit freeze or a strict text-only no-op. Never infer permissions from prose."""
    mode=page.get('preserve')
    if mode is False: return None
    if any('idx' in b for b in page.get('body',[])):
        need(not mode,'Explicit body idx is an edit; do not use on frozen slides')
        return None
    editing=any(page.get(k) for k in ('slots','visuals','font_pt','style','transition','qa','footer','number'))
    if mode is None:
        if editing or plan.get('number') or plan.get('footer') or plan.get('style') or plan.get('font_pt') or page.get('source_strip') is not False or page.get('caveat') or page.get('reserve'):
            return None
        if any(not sh.has_text_frame or ph(sh) not in TITLE|BODY for sh in sl.shapes): return None
    else:
        need(not editing and not page.get('source_strip'), f'Slide {i}: preserve conflicts with edits or source strip')
    notes=existing_notes(sl)
    shapes=[sh for sh in sl.shapes if sh.has_text_frame and sh.text.strip()]
    title=next((sh for sh in shapes if ph(sh) in TITLE),None)
    if title is None and mode:
        title=next((sh for sh in shapes if sh.text==page['title']),None)
    actions=dict(page.get('keep',{}))
    body=[sh for sh in shapes if sh!=title and ph(sh) not in FOOT]
    expected='\n'.join(b['text'] for b in page.get('body',[]))
    if mode and '\n'.join(sh.text for sh in body)!=expected:
        body=[sh for sh in body if str(sh.shape_id) not in actions]
    if (title is None or not rect(title) or title.text!=page['title'] or
            '\n'.join(sh.text for sh in body)!=expected or notes!=page['notes'] and not (mode and not notes)):
        need(not mode, f'Slide {i}: preserve requires exact original title, body and existing notes; map extra objects via keep')
        return None
    if not notes: issue('preserved page has no notes text; speaking cue is in the evidence map only')
    objects=[]; boxes={}
    for sh in shapes:
        role='title' if sh==title else 'body' if sh in body else 'kept'
        objects.append({'shape':sh.shape_id,'kind':'text','text':sh.text,'role':role})
        boxes[role if role=='title' else f'{role} {sh.shape_id}']=bounds(rect(sh),w,h)
        if role!='kept':
            refs=page['title_e'] if role=='title' else list(dict.fromkeys(k for b in page['body'] for k in b['e']))
            actions.setdefault(str(sh.shape_id),{'why':'preserved page text','e':refs})
    for sh in sl.shapes:
        actions.setdefault(str(sh.shape_id),{'why':'preserved original object'})
    return actions,dict(preservation='explicit' if mode else 'exact_text',objects=objects,boxes=boxes,
                        texts=[sh.text for sh in shapes],notes=notes)


def note_body(plan,page):
    loc=[]
    for k in page_refs(page):
        e=plan['evidence'][k]
        physical=f" · p.{e['page']}" if e.get('page') else ''
        loc.append(f"{k} · {e['source']}{physical} · {e['loc']}")
    return '\n\n'.join(x for x in [note_text(page),page.get('caveat'),'\n'.join(loc)] if x)


def assemble(plan, manifest, src, work, out, target=None):
    from PIL import Image
    from pptx import Presentation
    p=Presentation(src)
    if target:
        from mount import mount,reset_slide
        mount(p,Presentation(target),plan)
    lays=flat(p); w,h=p.slide_width,p.slide_height
    # python-pptx may renumber part names on first access to p.slides.
    source_names={rel.target_part:rel.target_part.partname for rel in p.part.rels.values()
                  if not rel.is_external and rel.reltype.endswith('/slide')}
    frozen=[]
    original=list(p.slides); ordered=[]; issues=[]; frame_errors=[]; page_log=[]; pinned={s['file']:s for s in manifest['sources']}
    for i,page in enumerate(plan['pages'],1):
        def issue(reason): issues.append(f'Slide {i}: {reason}')
        font, missing=font_config(plan,page)
        for x in missing: issue(x)
        reuse=page.get('reuse'); lay=page.get('layout'); note_edit=page.get('notes_only',False)
        need(type(note_edit) is bool and (not note_edit or reuse and not target and 'preserve' not in page and text(page.get('edit_reason'))),
             f'Slide {i}: notes_only:true requires reuse and edit_reason; incompatible with preserve or remount')
        need(lay is None or (integer(lay,0) and lay<len(lays)), f'Slide {i}: layout index not in inventory')
        keep=[]; events=[]; unchanged=None
        if reuse:
            need(manifest.get('starting_deck') and reuse<=len(original), f'Slide {i}: reuse must reference an existing starting-deck page')
            sl=original[reuse-1]
            actual_layout=lay if target else next(j for j,(_,_,l) in enumerate(lays) if sl.slide_layout.part.partname==l.part.partname)
            need(lay is None or actual_layout==lay, f'Slide {i}: reused slide retains its original layout ({actual_layout})')
            actions=page.get('keep',{})
            need(set(actions)<=set(str(s.shape_id) for s in sl.shapes), f'Slide {i}: unknown keep ID')
            if note_edit:
                prior_notes=existing_notes(sl); had_notes=sl.has_notes_slide
                old=dict(page,preserve=True,notes=prior_notes or page['notes'],transition=None,qa=None)
                unchanged=unchanged_page(sl,old,plan,w,h,i,lambda m:None)
            else: unchanged=unchanged_page(sl,page,plan,w,h,i,issue)
            if unchanged: actions,original_log=unchanged
            keep=[s for s in sl.shapes if str(s.shape_id) in actions]
            for s in sl.shapes:
                k=str(s.shape_id)
                if k in actions:
                    if ((s.has_text_frame and s.text.strip() and ph(s) not in FOOT) or s.has_chart or s.has_table or s.shape_type.name in ('PICTURE','GROUP')) and not actions[k].get('e') and actions[k].get('decorative') is not True:
                        issue(f'kept object {k} has no evidence and is not classified as decorative')
                    if s.is_placeholder and s.has_text_frame and not s.text.strip():
                        issue(f'kept placeholder {k} is empty')
                    events.append({**actions[k],'id':s.shape_id,'name':s.name,'action':'kept','signature':part_hashes(s,sl)})
                else:
                    events.append({'id':s.shape_id,'name':s.name,'action':'removed_or_replaced','signature':part_hashes(s,sl)})
            if target:
                reset_slide(sl,lays[actual_layout][2],keep)
        else:
            need(lays, 'Provided template has no layouts')
            actual_layout=lay if lay is not None else max(range(len(lays)),key=lambda j:layouts_score(lays[j][2],page,w,h))
            sl=p.slides.add_slide(lays[actual_layout][2])
        ordered.append(sl)
        if unchanged:
            page_log.append(dict(original_log,page=i,slide_id=sl.slide_id,layout=actual_layout,
                                 layout_name=sl.slide_layout.name,reuse=reuse,dispositions=events,refs=page_refs(page)))
            parts=[(source_names[sl.part],sl.part.partname)]
            if note_edit:
                nf=sl.notes_slide.notes_text_frame
                need(nf is not None, f'Slide {i}: missing notes body placeholder')
                nf.text=note_body(plan,page)
                page_log[-1].update(notes=nf.text,original_notes=prior_notes,preservation='notes_only',notes_added=not had_notes)
            elif sl.has_notes_slide:
                name=sl.notes_slide.part.partname
                parts.append((name,name))
            frozen.append((page_log[-1],parts))
            continue
        grouped={}; floating=[]
        for claim in page.get('body',[]):
            if 'idx' not in claim: floating.append(claim); continue
            need(integer(claim['idx'],0), f'Slide {i}: body idx must be an integer')
            grouped.setdefault(claim['idx'],[]).append(claim)
        panels=[]
        for idx in grouped:
            slot=next((s for s in sl.placeholders if s.placeholder_format.idx==idx),None)
            need(slot is not None and ph(slot) in BODY and slot.has_text_frame and inside(rect(slot),w,h) and slot not in keep,
                 f'Slide {i}: idx {idx} needs an available BODY/OBJECT/SUBTITLE text placeholder')
            panels.append(slot)
        if panels:
            need(not floating and 'body' not in page.get('slots',{}), f'Slide {i}: choose either explicit idx on ALL body items, or ordinary flow')
        title,body,media,zones,ceiling=get_slots(sl,dict(page,body=floating),w,h,keep+panels,page.get('slots',{}),font)
        if panels: zones=zones[:-len(panels)]
        # A used OBJECT slot can be a table, chart or picture, not a text frame.
        # Keep its geometry, but replace the old graphic instead of writing into it.
        def writable(dest):
            if dest and dest[0] is not None and not dest[0].has_text_frame:
                return None, dest[1]
            return dest
        title,body=writable(title),writable(body)
        retained={x.shape_id for x in keep+panels}
        for assigned in [title,body]:
            if assigned and assigned[0] is not None: retained.add(assigned[0].shape_id)
        media_names=[v[0].name if v[0] is not None else None for v in media]
        for s in list(sl.shapes):
            if s.shape_id not in retained: remove_shape(s)
        final=[]; statements=[]; objects=[]; collisions=[]
        def occupy(q,name):
            if not inside(q,w,h) or min(q[2:])<1: issue(f'{name} is outside the page or empty')
            for z,zn in zones+final:
                it=intersection(q,z)
                if it and it[2]*it[3]>min(z[2]*z[3],q[2]*q[3])*.045 and min(it[2],it[3])>12700*2:
                    issue(f'{name} may collide with {zn}')
                    collisions.append(dict(role=name,other=zn,other_box=bounds(z,w,h)))
            final.append((q,name))
        styles={**plan.get('style',{}),**page.get('style',{})}
        need(set(styles)<={'title','body','caption','source'}, 'style accepts title/body/caption/source')
        def txt(dest,ls,role,label=None):
            sh,q=dest; name=label or role
            occupy(q,name)
            pts=font[role]
            est=[estimated(s,pts,q[2]-6*12700) for s in ls]
            if any(x[1] for x in est) or sum(x[0] for x in est)*pts*1.17 + (len(ls)*5 if role=='body' else 0)+4 > q[3]/12700:
                issue(f'{name} likely overflows at {pts} pt; shorten, resize or change layout')
            if sh is None:
                sh=sl.shapes.add_textbox(*q)
                sh.name='Evidence '+name
            elif rect(sh)!=q:
                sh.left,sh.top,sh.width,sh.height=q
            if reuse:
                for e in events:
                    if e['id']==sh.shape_id and e['action']!='kept':
                        # Identity only applies to an actual original placeholder in the slot.
                        if not target and dest[0] is not None: e['action']='replaced_in_placeholder'
            write_text(sh,ls,pts,role=='body')
            if styles:
                from ink import style_text
                style_text(sh,role,styles)
            statements.extend(ls)
            objects.append({'shape':sh.shape_id,'kind':'text','text':'\n'.join(ls),'role':name})
        txt(title,[page['title']],'title')
        if body: txt(body,[b['text'] for b in floating],'body')
        for slot in panels:
            idx=slot.placeholder_format.idx
            txt((slot,rect(slot)),[b['text'] for b in grouped[idx]],'body',f'body idx{idx}')
        for vi,(v,(_,q)) in enumerate(zip(page.get('visuals',[]),media),1):
            name=f'visual {vi}'
            cap,ch=caption_height(v,q[2],font['caption'])
            key=f'v{vi}'; pinned_slot=key in page.get('slots',{})
            label=f'Slide {i} slots.{key}'
            if v['kind']=='table':
                widths,rows,compact,ah=fit_table(v,q,font['table'],font['caption'],w,h,label,pinned_slot)
                area=(*q[:3],ah)
            else:
                area=(*q[:3],q[3]-ch-3*12700)
            need(min(area[2:])>0, f'{label}: no room after caption; shorten caption or request larger slot')
            occupy(area,name)
            if area[2]<100*12700 or area[3]<75*12700:
                issue(f'{name} too small for detailed labels')
            dest=(None,(q[0],gy(area)+3*12700,q[2],ch)); entry={'kind':v['kind'],'slot_placeholder':media_names[vi-1]}
            if v['kind']=='table':
                sh=table(sl,v,area,font['table'],widths,rows,compact)
                entry.update(slot=bounds(q,w,h),compact=compact,table_pt=font['table'],
                             column_pt=[round(z/12700,3) for z in widths],row_pt=[round(z/12700,3) for z in rows])
                statements.extend(c for row in v['cells'] for c in row)
                entry['cells']=v['cells']
            elif v['kind']=='chart':
                sh=chart(sl,v,area,font['chart'])
                if chart_width_pt(v,font['chart'])*12700>area[2]:
                    issue(f'{name} chart categories or legend may be crowded; inspect labels or widen slot')
                if area[3]<130*12700: issue(f'{name} plot too short for native chart labels; inspect render')
                entry['cells']=v['cells']; entry['unit']=v['unit']; entry['chart']=v['chart']; entry['chart_pt']=font['chart']
            else:
                a=contained(work/'crops',v['asset']); b=load(a)
                pix=contained(a.parent,b['file'])
                need(pix.is_file() and sha(pix)==b['sha256'], f'Slide {i} asset content changed')
                linked=[plan['evidence'][k] for k in v['e']]
                bb=b['region_norm']
                need(isinstance(bb,list) and len(bb)==4 and 0<=bb[0]<bb[2]<=1 and 0<=bb[1]<bb[3]<=1 and text(b['method']),
                     f'Slide {i}: crop provenance has invalid region or method')
                need(b['source'] in pinned and pinned[b['source']].get('sha256')==b['source_sha256'] and
                     any(e['source']==b['source'] and e.get('page',1)==b['page'] for e in linked),
                     f'Slide {i}: image must bind an evidence item from the same physical page/source')
                with Image.open(pix) as im: iw,ih=im.size
                scale=min(area[2]/iw,area[3]/ih); dw,dh=round(iw*scale),round(ih*scale)
                sh=sl.shapes.add_picture(str(pix),area[0]+(area[2]-dw)//2,area[1]+(area[3]-dh)//2,width=dw,height=dh)
                if min(iw/(dw/914400),ih/(dh/914400))<135:
                    issue(f'{name} <135 effective ppi; re-crop or inspect small labels')
                assets=out/'assets'; assets.mkdir(exist_ok=True)
                asset_file=assets/f'p{i:02}-v{vi}.png'; shutil.copyfile(pix,asset_file)
                entry['crop']=dict(b,file=asset_file.relative_to(out).as_posix())
                probe=b.get('label_probe') or {}
                if probe.get('min_pt'):
                    pt=probe['min_pt']*min(a/z for a,z in zip((dw,dh),probe['crop_pt']))/12700
                    entry['estimated_min_label_pt']=round(pt,2)
                    if pt<12: issue(f'{name} PDF label estimate {pt:.1f} pt <12 pt; re-crop, enlarge or provide editable reading cues')
                else:
                    issue(f'{name} label size unknown; inspect original and rendered figure at presentation scale')
            entry['box']=bounds(rect(sh),w,h)
            if intersection(area,rect(sh))!=rect(sh):
                frame_errors.append(f'Slide {i}: {name} frame exceeds its allocated slot; change layout before delivery')
            entry['shape']=sh.shape_id; objects.append(entry)
            txt(dest,[cap],'caption',f'{name} caption')
        ref='['+', '.join(page_refs(page))+']'
        if page.get('source_strip',False):
            bottom=max(gy(q) for q,_ in final); sh=round(12700*(font['source']*1.20+5)); y=max(bottom+12700*2,ceiling-sh)
            if y+sh<=round(h*.94) and not any(intersection((round(.055*w),y,round(.89*w),sh),q) for q,_ in zones):
                txt((None,(round(.055*w),y,round(.89*w),sh)),[ref],'source')
            else: issue('requested ID strip cannot fit; identifiers kept in notes only')
        # Explicitly requested latent placeholders only. Never draw an imitation
        # text box or modify a master. Copy the layout's native page number field.
        for key,typ in [('footer','FOOTER'),('number','SLIDE_NUMBER')]:
            value=page.get(key,plan.get(key))
            if not value: continue
            if key=='number': need(value is True, 'number is a boolean')
            else: need(text(value), 'footer must be authorized literal text')
            opts=[s for s in sl.slide_layout.placeholders if ph(s)==typ]
            need(len(opts)==1 and not any(ph(s)==typ for s in sl.placeholders),
                 f'Slide {i}: need one unoccupied native layout {typ} placeholder')
            ph0=opts[0]; idx=ph0.placeholder_format.idx
            sl.shapes.clone_placeholder(ph0); obj=sl.placeholders[idx]
            need(ph(obj)==typ and inside(rect(obj),w,h), f'Slide {i}: unusable {key} slot')
            obj.text=value if key=='footer' else str(i)
            if key=='number':
                from copy import deepcopy
                from pptx.oxml.ns import qn
                bodyxml=deepcopy(ph0._element.txBody)
                fields=bodyxml.xpath('.//a:fld[@type="slidenum"]') if bodyxml is not None else []
                need(len(fields)==1 and fields[0].find(qn('a:t')) is not None,'Layout lacks a single page-number field')
                fields[0].find(qn('a:t')).text=str(i)
                obj._element.replace(obj._element.txBody,bodyxml)
            final.append((rect(obj),key)); statements.append(obj.text)
            objects.append({'shape':obj.shape_id,'kind':'text','role':key,'text':obj.text})
        nf=sl.notes_slide.notes_text_frame
        need(nf is not None, f'Slide {i}: notes body placeholder is missing from notes master')
        nf.text=note_body(plan,page)
        # Prune references of erased slide-local content to avoid exporting stale embedded material.
        rid=set()
        for el in sl._element.iter():
            for key,val in el.attrib.items():
                if key.startswith(rel_namespace()):
                    rid.add(val)
        for k,r in list(sl.part.rels.items()):
            if k not in rid and r.reltype.rsplit('/',1)[-1] not in ('slideLayout','notesSlide'):
                sl.part.drop_rel(k)
        page_log.append({'page':i,'slide_id':sl.slide_id,'layout':actual_layout,'layout_name':sl.slide_layout.name,
                         'reuse':reuse,'dispositions':events,'objects':objects,'texts':statements,'notes':nf.text,
                         'collisions':collisions,'boxes':{name:bounds(q,w,h) for q,name in final},'refs':page_refs(page)})
    lst=p.slides._sldIdLst
    old={int(el.get('id')):el for el in lst}; ids={s.slide_id for s in ordered}
    for sid,el in old.items():
        if sid not in ids:
            # Removed pages must not survive as unreferenced slide parts in the package.
            rid=el.rId
            lst.remove(el); p.part.drop_rel(rid)
    for sl in ordered: lst.append(old[sl.slide_id])
    tmp=out/'talk.tmp.pptx'; p.save(tmp)
    with ZipFile(tmp) as z:
        need(len(set(z.namelist()))==len(z.namelist()),'Duplicate part names after save')
    reopen=Presentation(tmp)
    lids={l.part:j for j,(_,_,l) in enumerate(flat(reopen))}
    need(len(reopen.slides)==len(page_log), 'Reopened PPTX page count mismatch')
    for sl,l in zip(reopen.slides,page_log):
        need(sl.slide_id==l['slide_id'] and existing_notes(sl)==l['notes'], f"Slide {l['page']}: identity/notes mismatch")
        need(lids.get(sl.slide_layout.part)==l['layout'], f"Slide {l['page']}: not connected to requested layout after save")
        l['master']=lays[l['layout']][0]
        l['layout_part']=str(sl.slide_layout.part.partname)
        l['master_part']=str(sl.slide_layout.slide_master.part.partname)
        sm={s.shape_id:s for s in sl.shapes}
        need(len(sm)==len(sl.shapes),'Duplicate slide-local object IDs')
        for e in l['dispositions']:
            if e['action']=='kept': need(part_hashes(sm[e['id']],sl)==e['signature'], f"Slide {l['page']}: kept object changed")
        for rec in l['objects']:
            sh=sm[rec['shape']]; k=rec['kind']
            if sh.is_placeholder: rec['placeholder_idx']=sh.placeholder_format.idx
            if k=='text': need(sh.has_text_frame and sh.text==rec['text'], 'Text is not editable or changed')
            elif k=='table': need(sh.has_table and [[c.text for c in row.cells] for row in sh.table.rows]==rec['cells'], 'Editable table mismatch')
            elif k=='chart':
                need(sh.has_chart and sh.chart.part.chart_workbook.xlsx_part is not None, 'Native chart has no editable workbook')
                expected=[[float(Decimal(r[j].replace('−','-'))) for r in rec['cells'][1:]] for j in range(1,len(rec['cells'][0]))]
                need([list(s.values) for s in sh.chart.series]==expected and [s.name for s in sh.chart.series]==rec['cells'][0][1:]
                     and [c.label for c in sh.chart.plots[0].categories]==[r[0] for r in rec['cells'][1:]], 'Native chart labels or data changed')
            elif k=='image':
                from hashlib import sha256
                need(sh.shape_type.name=='PICTURE' and sha256(sh.image.blob).hexdigest()==rec['crop']['sha256'], 'Embedded picture differs from the bound source crop')
    with ZipFile(tmp) as z, ZipFile(src) as original_zip:
        for log,parts in frozen:
            checks={}
            for old,new in parts:
                for a,b in ((old,new),(old.rels_uri,new.rels_uri)):
                    if log.get('notes_added') and a==old.rels_uri: continue
                    checks[str(a)]=original_zip.read(str(a)[1:])==z.read(str(b)[1:])
            log['unchanged_parts']=checks
            if not all(checks.values()):
                frame_errors.append(f"Slide {log['page']}: preserved page or notes parts differ after save; compare original XML and relationships")
        need(z.testzip() is None, 'PPTX CRC check failed')
        hidden=[n for n in z.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)]
        if len(hidden)!=len(page_log): issues.append('Non-presented slide part(s) remain linked from the deck')
    comp=compatible(target or src,tmp)
    if target: need(comp['identical'] and comp['same_canvas'],'Reopened master/layout/theme or canvas differs from target')
    if not comp['identical']: issues.append('Master/layout/theme XML part comparison differs after save; investigate')
    tmp.replace(out/'talk.pptx')
    return {'frame_errors':frame_errors,'static_issues':list(dict.fromkeys(issues)), 'pages':page_log, 'template_parts':comp,
            'dropped_start_pages':[j for j in range(1,len(original)+1) if manifest.get('starting_deck') and j not in {pg['reuse'] for pg in page_log}], 'size_pt':[w/12700,h/12700]}
