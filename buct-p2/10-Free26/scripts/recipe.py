"""Short authoring layer over the same object-level compiler. No paper inference here."""
from copy import deepcopy
from pathlib import Path

import pymupdf as pdf
from core import check, require_file, text, sha, write
from office import catalog, open_deck
from render import guard_crop


def summary(c, start):
    def box(o):
        return ','.join('?' if v is None else str(round(v,1)) for v in o['box_pt'])
    print('模板 pt', c['size_pt'], ' | L序号=工单整数 layout，类型#ph@x,y,w,h，·为固定图形')
    for i,r in enumerate(c['layouts'],1):
        slots = ' '.join((o['ph_type'].split()[0]+'#'+str(o['ph']) if o['ph'] is not None else '·'+o['kind'])+'@'+box(o)
                         for o in r['objects'] if not (o.get('ph_type') or '').startswith(('DATE ','FOOTER ','HEADER ')))
        print(f"L{i} {r['name']}  {slots}")
    if start:
        print('起始 pt',start['size_pt'],'| 页: layout，id:类型#ph@x,y,w,h=文本')
        for s in start['slides']:
            print(f"{s['index']}: {s['layout']} "+' '.join(f"{o['id']}:{o['kind']}#{o['ph']}@{box(o)}="+repr((o.get('text') or o['name'])[:30]) for o in s['objects']))


def assets(source, idx, dpi, run):
    check(type(dpi) is int and 96<=dpi<=450,'dpi: 96–450')
    check(source.suffix.lower()=='.pdf','clip 需要 PDF')
    asset = run/'crops'/f'{idx}.png'
    asset.parent.mkdir(exist_ok=True)
    meta = asset.with_suffix('.crop.json')
    return asset,meta


def crop(src,page,xyxy,dpi,asset,meta):
    with pdf.open(src) as doc:
        check(type(page) is int and 1<=page<=len(doc), 'clip 对应的 source.page 必须是真实源页码')
        p = doc[page-1]
        rect = pdf.Rect(xyxy)
        guard_crop(p,rect,src.name)
        p.get_pixmap(clip=rect,dpi=dpi,alpha=False).save(asset)
    write(meta,{'source':src.name,'source_sha256':sha(src),'page':page,'clip_pt_xyxy':xyxy,'dpi':dpi,'asset_sha256':sha(asset)})


def resolve(original, root, run):
    plan = deepcopy(original)
    if plan.get('schema_version')!=3:
        return plan
    plan['schema_version']=2
    if 'task_ref' in plan:
        check('task_refs' not in plan,'task_ref 与 task_refs 选一')
        plan['task_refs']={k:plan['task_ref'] for k in ('audience','duration_min','expected_slides')}
    start = plan.get('start')
    plan.setdefault('mode','adapt' if start else 'template')
    tpl = require_file(root,plan.get('template') or start)
    layouts = catalog(open_deck(tpl))['layouts']
    existing = catalog(open_deck(require_file(root,start)))['slides'] if start else []
    for i,s in enumerate(plan['slides'],1):
        s.setdefault('id',f'S{i}')
        s.setdefault('claim',s.get('title'))
        old = s.get('existing')
        if old is not None:
            check(type(old) is int and 1<=old<=len(existing),f'页 {i}: existing 越界')
            if s.get('notes')=='@keep':
                s['notes']=existing[old-1]['notes']
        else:
            check(s.get('notes')!='@keep','@keep 只用于保留起始页真实备注')
        layout = s.get('layout')
        if type(layout) is int:
            check(1<=layout<=len(layouts),f'页 {i}: layout 越界（L1 写 1）')
            s['layout']=layouts[layout-1]['key']
        sources=[]
        for ref in s.get('sources',[]):
            if isinstance(ref,list):
                check(2<=len(ref)<=3 and plan.get('paper'),f'页 {i}: 短来源需 paper 及 [page,locator,可选quote]')
                ref={'file':plan['paper'],'page':ref[0],'locator':ref[1],**({'quote':ref[2]} if len(ref)>2 else {})}
            sources.append(ref)
        s['sources']=sources
        actions=[]
        for k in ('title','body'):
            if k in s:
                a={'ph':k,'text':s[k]}
                pt=s.get(k+'_pt',plan.get(k+'_pt'))
                if pt is not None:
                    a['size_pt']=pt
                actions.append(a)
        for j,a in enumerate(s.get('actions',[])):
            if type(a.get('source')) is int:
                idx=a['source']
                check(0<=idx<len(sources),f'页 {i}: source 是 0 起始来源序号')
                a['source']=sources[idx]
            if 'clip' in a:
                check(a.get('op')=='image' and isinstance(a.get('source'),dict) and not ('file' in a or 'crop_meta' in a),f'页 {i}: clip 需要 image 和 source；不另传 file/crop_meta')
                ref=a['source']
                src=require_file(root,ref['file'])
                dpi=a.get('dpi',220)
                asset,meta=assets(src,f'{i}-{j}',dpi,run)
                crop(src,ref.get('page'),a['clip'],dpi,asset,meta)
                a.update(file=str(asset.resolve()),crop_meta=str(meta.resolve()))
            actions.append(a)
        if s.get('number',plan.get('number',False)):
            act={'op':'number','ph':'number'}
            if 'number_pt' in plan:
                act['size_pt']=plan['number_pt']
            actions.append(act)
        s['actions']=actions
        if s.get('keep')=='rest':
            check(old,'keep:rest 只用于 existing 页')
            skip=set(s.get('delete',[]))|{a['id'] for a in actions if 'id' in a}
            # Group coverage is handled by update_existing. Empty slots must remain recyclable.
            s['keep']=[o['id'] for o in existing[old-1]['objects'] if o['parent_id'] is None and o['id'] not in skip
                       and (o['ph'] is None or o['kind']!='text' or text(o.get('text')))]
    return plan
