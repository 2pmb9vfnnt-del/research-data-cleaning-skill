"""Export-side visibility diagnostics. Evidence about raster, not certification."""
from __future__ import annotations
from core import need


def style_text(sh,role,options):
    from pptx.enum.dml import MSO_THEME_COLOR as Theme
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.oxml.ns import qn
    spec=options.get(role,{})
    allowed={'theme','latin','east_asian','bold'}
    need(isinstance(spec,dict) and not set(spec)-allowed,f'Unknown text style for {role}; choose {sorted(allowed)}')
    for para in sh.text_frame.paragraphs:
        for r in para.runs:
            if 'theme' in spec:
                name=spec['theme']
                need(name in ('LIGHT_1','LIGHT_2','DARK_1','DARK_2','TEXT_1','TEXT_2',*(f'ACCENT_{i}' for i in range(1,7))), 'Use an actual Office theme slot')
                r.font.color.theme_color=Theme[name]
            if 'bold' in spec:
                need(type(spec['bold']) is bool, 'bold must be boolean'); r.font.bold=spec['bold']
            if 'latin' in spec: r.font.name=spec['latin']
            if 'east_asian' in spec:
                pr=r._r.get_or_add_rPr(); ea=pr.find(qn('a:ea'))
                if ea is None:
                    ea=OxmlElement('a:ea'); pr.insert_element_before(ea,'a:cs','a:sym','a:hlinkClick','a:hlinkMouseOver','a:rtl','a:extLst')
                ea.set('typeface',spec['east_asian'])


def luminance(color):
    def linear(c):
        v=c/255
        return v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4
    return sum(w*linear(c) for c,w in zip(color,(.2126,.7152,.0722)))+.05


def contrast(page,issues):
    from PIL import Image
    pix=page.get_pixmap(dpi=108,alpha=False)
    im=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
    records=[]; weak=[]
    # Use PDF drawing colors against the most frequent real RGB under a span.
    # Only a flat modal region gives a useful estimate. No image OCR here.
    for sp in page.get_texttrace():
        if sp['type']!=0 or sp.get('opacity',1)<.99 or not sp.get('chars'): continue
        st=''.join(chr(c[0]) for c in sp['chars'] if 0<=c[0]<=0x10ffff).strip()
        fg=sp.get('color'); box=sp.get('bbox')
        if not st or not box or not isinstance(fg,(tuple,list)) or len(fg)!=3: continue
        x,y,r,b=[round(k*1.5) for k in box]
        if min(x,y)<0 or r>im.width or b>im.height or (b-y)*(r-x)<180 or r<=x: continue
        sample=im.crop((x,y,r,b)); hist=sample.getcolors(8192)
        if not hist: continue
        count,bg=max(hist); share=count/((b-y)*(r-x))
        if share<.48: continue
        ink=[round(v*255) for v in fg]
        a,c=luminance(ink),luminance(bg); ratio=round(max(a,c)/min(a,c),2)
        records.append(dict(text=st[:100],box_pt=[round(v,2) for v in box],font=sp['font'],pt=round(sp['size'],2),
                            fg_rgb=ink,modal_rgb=bg,modal_share=round(share,2),ratio=ratio))
        if ratio<2.9: weak.append((ratio,st[:44]))
    if weak: issues.append(f'Low flat-background contrast candidates ({len(weak)} spans, minimum {min(weak)[0]}:1 near {min(weak)[1]!r}); inspect visibility and authorized theme colors')
    return records


def check_boxes(log,lines,extent,locate,issues):
    # Cover and preserved text can use nonstandard roles or group geometry.
    boxes=log['boxes']; rec=[]
    for ob in log['objects']:
        if ob['kind']!='text': continue
        role=ob['role']; key=role if role in boxes else role+' '+str(ob['shape'])
        if not boxes.get(key): continue
        slot=extent(boxes[key]); actual=locate(lines,ob['text'],slot)
        over=round(max(0,slot[0]-actual[0],slot[1]-actual[1],actual[2]-slot[2],actual[3]-slot[3]),2) if actual else None
        rec.append(dict(role=key,shape=ob['shape'],slot_pt=[round(v,2) for v in slot],pdf_box_pt=actual,overrun_pt=over))
        if over is not None and over>3 and role!='title':
            issues.append(f'{key}: PDF text envelope exceeds its assigned slot by {over} pt; check overflow or font metrics')
        elif actual is None and role!='title':
            issues.append(f'{key}: no unique literal PDF envelope; inspect clipping, extraction and signs')
    return rec


def column_probe(ob,slot,legends,lines,paths,issues):
    """Cross-check clustered positive columns using actual PDF keys and ticks.
    Estimate only if all series, category order and linear scale are identifiable.
    """
    import re
    import math
    tag=ob['shape']; record={'shape':tag,'state':'not_measured'}
    def skip(reason): return dict(record,reason=reason)
    rows=ob['cells']; categories=[row[0] for row in rows[1:]]
    keys=[l.get('key_candidate') for l in legends if l['shape']==tag]
    if not keys or not all(keys) or len(keys)!=len(rows[0])-1: return skip('unresolved legend keys')
    colors=[k['rgb'] for k in keys]
    if len(set(tuple(c) for c in colors))!=len(keys): return skip('ambiguous series colors')
    numbers=[[float(x.replace('−','-')) for x in row[1:]] for row in rows[1:]]
    if min(min(row) for row in numbers)<=0: return skip('only strictly positive columns supported')
    x,y,r,b=slot; legend_top=min(k['box_pt'][1] for k in keys)
    bars=[]
    for d in paths:
        q=d['rect']; fill=d.get('fill')
        if fill and len(fill)==3 and q.width>=3 and q.height>=1 and x<=q.x0<q.x1<=r and y<=q.y0<q.y1<legend_top-1:
            rgb=[round(v*255) for v in fill]
            if rgb in colors: bars.append((q,colors.index(rgb)))
    bars.sort(key=lambda item:item[0].x0)
    if len(bars)!=len(numbers)*len(keys): return skip('bar count unresolved')
    base=bars[0][0].y1
    if any(abs(q.y1-base)>1 for q,_ in bars): return skip('no common baseline')
    ticks=[]; labels=[]
    for ln in lines:
        a,t,c,d=ln['box_pt']; s=ln['text'].strip()
        if not (x-2<=a<c<=r+2 and y-2<=t<d<legend_top): continue
        if c<bars[0][0].x0 and re.fullmatch(r'\d+(?:\.\d+)?',s): ticks.append((float(s),(t+d)/2))
        elif t>=base-2 and s in categories: labels.append(((a+c)/2,s))
    if [s for _,s in sorted(labels)]!=categories: return skip('category labels unresolved')
    ticks.sort()
    if len(ticks)<3 or ticks[0][0]!=0 or ticks[-1][0]<=0 or abs(ticks[0][1]-base)>3: return skip('scale unresolved')
    factor=(ticks[0][1]-ticks[-1][1])/ticks[-1][0]
    if factor<=0 or not math.isfinite(factor) or any(abs(ticks[0][1]-factor*v-pos)>1 for v,pos in ticks):
        return skip('nonlinear or ambiguous ticks')
    samples=[]
    for index,(q,k) in enumerate(bars):
        row,col=divmod(index,len(keys)); val=numbers[row][col]
        samples.append(dict(category=categories[row],expected_series=rows[0][col+1],series_by_key=rows[0][k+1],
                            value=rows[row+1][col+1],height_pt=round(q.height,3),residual_pt=round(q.height-val*factor,3)))
    if any(s['expected_series']!=s['series_by_key'] or abs(s['residual_pt'])>1.5 for s in samples):
        issues.append(f'Chart {tag}: export column order or height differs from expected data by color/tick probe; inspect series, scale and values')
    return dict(shape=tag,state='measured',pt_per_unit=round(factor,5),samples=samples)
