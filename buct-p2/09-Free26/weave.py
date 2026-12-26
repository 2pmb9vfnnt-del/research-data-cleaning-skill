"""Plan expansion. Only writes plan-local copies and reproducible figure clips.
Physical placements are still executed and read back by office.py.
"""
from pathlib import Path
import csv, re, json, math, unicodedata
from hashlib import sha256
import binding, proof


def require(test, message):
    if not test:
        raise ValueError(message)


def table(file):
    with open(file, encoding='utf-8-sig', newline='') as f:
        rows=list(csv.reader(f, delimiter='\t' if Path(file).suffix.lower()=='.tsv' else ','))
    require(len(rows)>=2 and rows[0] and all(len(x)==len(rows[0]) for x in rows), 'need rectangular CSV/TSV with headers')
    return rows


def norm(x):
    return re.sub(r'\s+', ' ', x).strip()


NUMBER=re.compile(r'(?<!\d)[+−-]?\d+(?:[.,]\d+)?(?:[eE][+−-]?\d+)?%?')
TOKEN=re.compile(r'\{#([\w.-]+)\}')


def source_fact(name, spec, sources):
    key, a, b=spec
    src=sources[key]; file=src['file']; page=src.get('page',0)
    info=dict(fact=name,ref=key,page=page,locator=src['locator'])
    if Path(file).suffix.lower() in ('.csv','.tsv'):
        rows=table(file); labels=[row[0] for row in rows[1:]]
        require(labels.count(a)==1 and rows[0].count(b)==1, f'{name}: missing/ambiguous row {a} or column {b}')
        i=1+labels.index(a); j=rows[0].index(b); value=rows[i][j]
        require(value.strip() and value==value.strip(),f'{name}: empty or padded cell; check source')
        info.update(row_key=a,column=b,record=i+1,column_index=j+1)
    else:
        value=a; quote=norm(b); text=norm(proof.texts(file).get(page,''))
        pos=text.find(quote)
        require(quote and pos>=0 and text.find(quote,pos+1)<0,
                f'{name}: need a unique, literal context on physical page {page} (whitespace folded)')
        require(isinstance(value,str) and value.strip() and value in quote, f'{name}: missing literal {value!r} in context')
        # Do not certify a prefix, changed sign or rounded number as literal.
        if NUMBER.fullmatch(value):
            hits=[m for m in NUMBER.finditer(text) if m[0]==value and m.start()>=pos and m.end()<=pos+len(quote)]
            require(len(hits)==1, f'{name}: {value!r} is not one complete numeric token in the selected context')
        info.update(quote=quote,offset_normalized=pos)
    return dict(**info,value=value)


def refs(s):
    k=s.get('refs',[])
    return k.split() if isinstance(k,str) else list(k)


def mention(s,key):
    if key not in s['refs']:
        s['refs'].append(key)


def fill(s, facts, sources, cache, cross):
    uses={}
    def expand(v,path):
        if isinstance(v,(list,tuple)):
            return type(v)(expand(x,path+[i]) for i,x in enumerate(v))
        if not isinstance(v,str):
            return v
        def subst(m):
            k=m[1]
            if k not in cache:
                cache[k]=source_fact(k,facts[k],sources)
                if k in cross:
                    other,context=cross[k]
                    require(context.count('{v}')==1, f'cross {k}: need one {{v}} in literal context')
                    target=context.replace('{v}',cache[k]['value'])
                    rec=cache[k]['corroboration']=dict(ref=other,expected=target,matched=False)
                    try:
                        require(Path(sources[other]['file']).suffix.lower() not in ('.csv','.tsv'),'cross target must be text or PDF')
                        source_fact(k,(other,cache[k]['value'],target),sources)
                        rec['matched']=True
                    except Exception as exc:
                        rec['issue']=str(exc)
            if k in cross:
                mention(s,cross[k][0])
            uses.setdefault(k,dict(**cache[k],targets=[]))['targets'].append(path)
            mention(s,cache[k]['ref'])
            return cache[k]['value']
        return TOKEN.sub(subst,v)
    for k in ('ops','notes','note_replace','claim'):
        if k in s:
            s[k]=expand(s[k],[k])
    if uses:
        s['fact_uses']=list(uses.values())


def fit_caption(text,width,style):
    # Advisory typography estimate. Always check actual PDF lines afterwards.
    ems=[sum(1 if unicodedata.east_asian_width(c) in 'WF' else .55 for c in line) for line in text.split('\n')]
    pt=style.get('pt',16)
    lines=sum(max(1,math.ceil(v*pt/max(width*72-14,1))) for v in ems)
    return round((lines*pt*1.38+2*style.get('pad',2)+3)/72,3)


def figure(src):
    file=src['file']
    if Path(file).suffix.lower()!='.pdf':
        return file
    box=src.get('box')
    require(box and len(box)==4,'image from PDF: set box=[x0,y0,x1,y1] in source, not a full slide screenshot')
    page=src['page']
    out='clip_'+sha256(json.dumps([proof.sha(file),page,box]).encode()).hexdigest()[:24]+'.png'
    receipt=proof.clip(file,page,out,*box)
    Path(out+'.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    return out


def compose(s,layout,design,sources):
    ph={x['slot']:x for x in layout['shapes'] if x.get('slot')}
    slots={**design.get('slots',{}),**s.pop('slots',{})}
    styles={k:{**design.get(k,{}),**s.get('style',{}).get(k,{})} for k in ('title','body','caption','table')}
    s.pop('style',None)
    def role(key):
        return ph[key]['placeholder'].split()[0]
    def pick(label,types,used=()):
        if label in slots:
            key=slots[label]
        else:
            choices=[k for k in ph if role(k) in types and k not in used]
            require(len(choices)==1,f'choose {label} via slots: candidates {choices}; inspect scan for {layout["name"]}')
            key=choices[0]
        require(key in ph and key not in used,f'{label}: missing/reused layout slot {key}')
        return key
    ops=[]
    if 'title' in s:
        title=s.pop('title'); s.setdefault('claim',title)
        ops.append(('put',pick('title',('TITLE','CENTER_TITLE')),title,styles['title']))
    if 'show' not in s and 'body' in s:
        dest=pick('body',('BODY','OBJECT','SUBTITLE'))
        ops.append(('points' if isinstance(s['body'],list) else 'put',dest,s.pop('body'),styles['body']))
    if 'show' in s:
        typ,ref,caption,*extra=s.pop('show'); src=sources[ref]; mention(s,ref)
        require(typ in ('image','table') and caption.strip(),'show: image/table and a visible caption required')
        dest=pick('show',('OBJECT','PICTURE' if typ=='image' else 'TABLE'),[slots.get('body')])
        x,y,w,h=ph[dest]['rect']; require(None not in (x,y,w,h),'unresolved layout geometry, use ops')
        if 'body' in s:
            body=pick('body',('BODY','OBJECT','SUBTITLE'),[dest])
            ops.append(('points' if isinstance(s['body'],list) else 'put',body,s.pop('body'),styles['body']))
        cap={'pt':16,'pad':2,'align':'center',**styles['caption']}
        if 'caption' not in slots:
            height=s.pop('caption_h',None) or fit_caption(caption,w,cap)
            require(height>0 and h-height>.55,'insufficient slot height: shorten caption / use wider layout')
            frame=(x,y,w,round(h-height-.06,4))
            ops.extend([('move',dest,frame), ('box',(x,round(y+h-height,4),w,height),caption,cap)])
        else:
            require(slots['caption'] in ph and slots['caption'] not in [o[1] for o in ops]+[dest],'need a separate caption placeholder')
            ops.append(('put',slots['caption'],caption,cap))
        if typ=='image':
            require(len(extra)<=1,'image takes optional alt text')
            ops.append(('image',dest,figure(src),extra[0] if extra else caption))
        else:
            require(len(extra)<=1,'table takes optional rows')
            if not extra:
                require(Path(src['file']).suffix.lower() in ('.csv','.tsv'),'provide table rows or a CSV/TSV source')
            rows=extra[0] if extra else table(src['file'])
            if not extra:
                src.setdefault('payload_sha256',binding.payload(dict(table_cells=rows)))
                src['matrix_read']=dict(records=len(rows),columns=len(rows[0]),includes_header=True)
            ops.append(('table',dest,rows,{'pt':18,'pad':4,**styles['table']}))
        s.setdefault('assets',[]).append(dict(slot=dest,mode='original' if typ=='image' else 'redraw',ref=ref,locator=src['locator'],caption_op=len(ops)-2))
    s['ops']=ops+list(s.get('ops',[]))+list(design.get('fields',[]))


def expand(cfg,start,order,sources):
    # Apply the concise interface only to NEW slides. Never invent a role, talk or scientific citation.
    cache={}; design=cfg.get('design',{}); errors=[]
    for n,s in cfg['p'].items():
        try:
            s['refs']=refs(s)
            if 'assets' in s:
                s['assets']=list(s['assets'])
            if any(k in s for k in ('title','body','show')):
                key=order[n-1]
                require(isinstance(key,str),'title/body/show for fresh layouts only; use ops on original slides')
                compose(s,start['layouts'][key],design,sources)
            if cfg.get('facts') is not None:
                fill(s,cfg['facts'],sources,cache,cfg.get('cross',{}))
            if s.pop('cite',design.get('cite',False)) and s.get('notes'):
                parts=[]
                for k in s['refs']:
                    src=sources[k]; label=Path(src['file']).name
                    if src.get('page'):
                        label+=' p.'+str(src['page'])
                    parts.append(f"[{k}] {label} · {src['locator']}")
                if parts:
                    s['notes']+='\n'+'; '.join(parts)
        except Exception as exc:
            errors.append(f'page {n} plan: {exc}')
    if errors:
        raise ValueError('\n'.join(errors))


def inherit(row,page,base_slide,base,sources,refs,edits):
    # Only unchanged physical objects; their bytes are NOT paper evidence.
    for obj in page['shapes']:
        kind=binding.kind(obj); oid=obj['id']
        if not kind or any(e['id']==oid and e['action'] not in ('move','alt') for e in edits):
            continue
        if any(a.get('object')==oid or ('slot' in a and a['slot']==obj.get('slot')) for a in row.get('assets',[])):
            continue
        old=next((x for x in base_slide['shapes'] if x['id']==oid),None)
        if not old or binding.kind(old)!=kind or not binding.payload(old) or binding.payload(old)!=binding.payload(obj):
            continue
        name=f"_kept_{base_slide['slide']}_{oid}"
        require(name not in sources, 'reserved _kept_ source id')
        loc=f"slide {base_slide['slide']} / object {oid}"
        sources[name]=dict(file=str(base),sha256=proof.sha(base),page=0,slide=base_slide['slide'],object=oid,
                           locator=loc,supports='Origin of unchanged asset only; not scientific validation.',origin_only=True)
        refs.append(name)
        row.setdefault('assets',[]).append(dict(object=oid,mode='original' if kind=='image' else 'redraw',ref=name,locator=loc))


def readback(row,spec,page,delta):
    # Link each fact substitution to its target object/notes, not to a bag of page-wide numbers.
    issues=[]; byid={s['id']:s for s in page['shapes']}
    for asset in row.get('assets',[]):
        if 'caption_op' not in asset:
            continue
        j=asset.pop('caption_op'); oid=delta['edits'][j]['id']
        tx=byid.get(oid,{}).get('text','')
        asset.update(caption=tx,caption_object=oid)
        if tx!=spec['ops'][j][2] or not tx:
            issues.append(f"page {page['slide']} caption changed after placement")
        ids=binding.labels(tx,True)
        if ids and not ids.issubset(binding.labels(asset['locator'])):
            issues.append(f"page {page['slide']} caption {sorted(ids)} conflicts with {asset['locator']}")
    for f in row.get('fact_uses',[]):
        if 'corroboration' in f and not f['corroboration']['matched']:
            c=f['corroboration']
            issues.append(f"page {page['slide']} {f['fact']}: check alternate source {c['ref']}, expected {c['expected']!r}: {c.get('issue')}")
        seen=[]
        for path in f['targets']:
            label=path[0]; tx=None; rec=dict(target=path)
            if label=='claim':
                tx=row['claim']
            elif label=='notes' or (label=='note_replace' and path[-1]==1):
                tx=page['notes']
            elif label=='ops':
                j=path[1]; op=spec['ops'][j]; oid=delta['edits'][j]['id']; obj=byid.get(oid,{})
                rec['object']=oid
                if op[0]=='table' and len(path)==5:
                    r,c=path[3:]; tx=obj['table_cells'][r][c]
                elif op[0]=='cell' and path[2]==4:
                    tx=obj['table_cells'][op[2]][op[3]]
                elif op[0] in ('image','swap','alt'):
                    tx=obj.get('alt')
                elif op[0] in ('put','points','box','field','replace') and path[2]==(3 if op[0]=='replace' else 2):
                    tx=obj.get('text')
            v=f['value']
            ok=tx is not None and (any(x[0]==v for x in NUMBER.finditer(tx)) if NUMBER.fullmatch(v) else v in tx)
            rec['found']=ok; seen.append(rec)
            if not ok:
                issues.append(f"page {page['slide']} {f['fact']}: literal not found intact at {path}")
        f['readback']=seen
    return issues
