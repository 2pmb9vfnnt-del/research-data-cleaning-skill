"""One work directory per case. Only execute plans and answers YOU wrote."""
import sys, os, traceback, subprocess, runpy, json, shutil, tempfile, time, platform
from importlib import metadata
from pathlib import Path
from hashlib import sha256

from binding import asset_errors, source_errors, kind

VERSION='3.0.0'
ROOT=Path(os.environ.get('OUT','../output'))
CASE=Path(os.environ.get('CASE','../../input/case.json'))
RESULT='result.json'; LOG='run_log.json'; MAP='evidence_map.json'; MAN='render_manifest.json'
DIFF='page_diff.json'; INV='inventory.json'; VERS='versions.json'; TRACK='page_lineage.json'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def get(name):
    return read(ROOT/name)


def dump(path,data):
    path=Path(path); temp=path.with_suffix(path.suffix+'.new')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,default=str)+'\n',encoding='utf-8')
    temp.replace(path)


def save(name,data):
    dump(ROOT/name,data)


def need(ok,why):
    if not ok:
        raise ValueError(why)


def sha(path):
    h=sha256()
    with open(path,'rb') as f:
        for b in iter(lambda:f.read(2**20),b''):
            h.update(b)
    return h.hexdigest()


def fields(c):
    # Starter only. Keep all explicit declaration groups, not just the first.
    if isinstance(c,dict):
        if isinstance(c.get('properties'),dict):
            return sorted((set(c['properties']) & {'case_id','status'}) | set(c.get('required',[])))
        groups=[k for k in ('fields','output_fields','required_fields','outputs','required')
                if isinstance(c.get(k),(dict,list))]
        if groups:
            names=[]
            for k in groups:
                value=c[k]
                names.extend(value if isinstance(value,dict) else fields(value))
            # A flat map can itself have an 'outputs' or 'required' member.
            if not set(groups).intersection(('fields','output_fields','required_fields')):
                other=[k for k in c if k not in groups and not k.startswith('$') and
                       k not in ('type','description','title','additionalProperties','instructions')]
                if other:
                    names.extend(k for k in c if not k.startswith('$'))
            return list(dict.fromkeys(names))
        return [k for k in c if not k.startswith('$')]
    if isinstance(c,list):
        names=[]
        for item in c:
            if isinstance(item,dict):
                key=next((item[k] for k in ('name','key','field','field_name') if isinstance(item.get(k),str)),None)
                if key is None and len(item)==1:
                    key=next(iter(item))
            else:
                key=item
            if isinstance(key,str):
                names.append(key)
        return list(dict.fromkeys(names))
    return []


def contract_keys(case,override):
    c=case.get('output_contract'); keys=fields(c)
    if override:
        if isinstance(c,dict) and any(isinstance(c.get(k),(dict,list)) for k in
                                      ('properties','fields','required_fields','output_fields')):
            need(set(keys)<=set(override),'override omits declared contract keys: '+str(set(keys)-set(override)))
        return list(override)
    return keys


def required_errors(schema,value,path='$'):
    # Structural minimum even without jsonschema. Does not dereference external schemas.
    if not isinstance(schema,dict):
        return []
    missing=[]
    # Offline floor for common schema constructs; not JSON Schema conformance.
    types=schema.get('type')
    allowed=types if isinstance(types,list) else [types]
    kinds={'object':isinstance(value,dict),'array':isinstance(value,list),'string':isinstance(value,str),
           'null':value is None,'boolean':type(value) is bool,'number':type(value) in (int,float),
           'integer':type(value) is int or type(value) is float and value.is_integer()}
    if types and not any(kinds.get(k,True) for k in allowed):
        missing.append(f'contract type at {path}: expected {types}')
    if isinstance(schema.get('enum'),list) and value not in schema['enum']:
        missing.append(f'contract enum at {path}')
    if isinstance(value,list):
        if len(value)<schema.get('minItems',0) or len(value)>schema.get('maxItems',len(value)):
            missing.append('contract array length: '+path)
    if isinstance(value,dict) and (isinstance(schema.get('properties'),dict) or schema.get('type')=='object'):
        if schema.get('additionalProperties') is False and 'patternProperties' not in schema:
            extra=set(value)-set(schema.get('properties',{}))
            if extra:
                missing.append(f'closed schema at {path}: '+str(sorted(extra)))
        for key in schema.get('required',[]):
            if key not in value:
                missing.append(f'missing contract field: {path}.{key}')
        for key,sub in schema.get('properties',{}).items():
            if key in value:
                missing.extend(required_errors(sub,value[key],path+'.'+key))
    if isinstance(value,list) and isinstance(schema.get('items'),dict):
        for j,v in enumerate(value):
            missing.extend(required_errors(schema['items'],v,f'{path}[{j}]'))
    return missing


def tools():
    versions={'python':platform.python_version(),'skill':VERSION}
    for name in ('python-pptx','lxml','Pillow','PyMuPDF','XlsxWriter','jsonschema'):
        try:
            versions[name]=metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name]=None
    for exe,flag in [('soffice','--version'),('libreoffice','--version'),('pdftotext','-v'),('pdftoppm','-v'),('fc-match','-V')]:
        versions[exe]=None
        if shutil.which(exe):
            try:
                with tempfile.TemporaryDirectory(dir='.') as tmp:
                    args=[exe,flag]
                    if exe in ('soffice','libreoffice'):
                        args[1:1]=['-env:UserInstallation='+(Path(tmp).resolve()/'user').as_uri(),'--headless']
                    out=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=6,check=True)
                versions[exe]=out.stdout.decode(errors='replace').splitlines()[0]
            except Exception:
                versions[exe]='present; version unknown'
    return versions


def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())


def event(stage,detail,**data):
    log=get(LOG); log['events'].append(dict(time=stamp(),stage=stage,detail=detail,**data))
    save(LOG,log)


def state():
    log=get(LOG)
    need(log['case_sha256']==sha(CASE),'case changed: isolate output per input')
    return log


def result(status,limits,answers=None):
    log=state(); case=read(CASE)
    missing=dict.fromkeys(log['fields'])
    if answers is None and log.get('version') and (ROOT/RESULT).exists():
        old=get(RESULT)
        if get('delivery.json').get('version')==log['version'] and status!='failed':
            answers={k:old.get(k) for k in missing if k not in ('case_id','status','delivery')}
    res={**missing,**(answers or {}),'case_id':case['case_id']}
    contract=case.get('output_contract',{})
    strict=isinstance(contract,dict) and contract.get('additionalProperties') is False
    if strict and isinstance(contract.get('properties'),dict):
        res={k:v for k,v in res.items() if k=='case_id' or k in contract['properties']}
    if not strict or 'status' in missing:
        res['status']=status
    files={k:v for k,v in log.get('artifacts',{}).items() if (ROOT/v).exists()}
    meta=dict(status=status,case_id=case['case_id'],mode=log.get('mode'),version=log.get('version'),
              artifacts=files,limits=limits,unfilled=[k for k in missing if res.get(k) is None])
    if not strict and 'delivery' not in res and not (isinstance(contract,dict) and 'delivery' in (contract.get('properties') or {})):
        res['delivery']=meta
    save(RESULT,res); save('delivery.json',meta)
    log['delivery_sha256']={name:sha(ROOT/name) for name in [RESULT,'delivery.json',
        *(files[k] for k in ('review','answer') if k in files)]}
    log['status']=status; save(LOG,log)
    print(status,'| unfilled:',meta['unfilled'],'| limits:',limits)


def init(*override):
    case=read(CASE); ROOT.mkdir(parents=True,exist_ok=True)
    if (ROOT/LOG).exists():
        log=state()
        if override:
            need(not log.get('version'),'override fields at init before building')
            log['fields']=contract_keys(case,override); save(LOG,log); result('partial',['awaiting deck'])
        print('resume:',get('delivery.json')); return
    need(not (ROOT/RESULT).exists(),'existing result without log; use fresh OUT')
    keys=contract_keys(case,override)
    log=dict(case_id=case['case_id'],case_sha256=sha(CASE),fields=keys,events=[],artifacts={'log':LOG})
    save(LOG,log); result('partial',['awaiting deck'])
    log=get(LOG); log['tools']=tools(); save(LOG,log)
    event('init','case loaded')
    print(log['tools'],'\nContract keys (verify against case):',keys)


def fail(category,why):
    log=state(); need(not log.get('version'),'deck exists: finish as partial, not failed')
    need(category in ('missing_material','undetermined','execution_failure'),'bad category')
    save('failure_record.json',dict(case_id=log['case_id'],category=category,reason=why,artifact_level='none'))
    log['artifacts']['failure']='failure_record.json'; save(LOG,log)
    event('failed',why,category=category); result('failed',[category+': '+why])


def scan(file,target='scan.json'):
    import office
    inv=office.scan(file); dump(target,inv)
    print(inv['file'],inv['size'],'inches; full details:',target)
    for master in inv['masters']:
        print(master['part'],'master sizes ×100:',master.get('styles'),'non-slot objects:',[(x['name'],x['rect']) for x in master['shapes'] if not x.get('slot')])
    for k,l in inv['layouts'].items():
        print(k,l['name'],' '.join(f"{s['slot']}:{s['placeholder'].split()[0]}{s['rect']}" for s in l['shapes'] if s.get('slot') and not s['placeholder'].startswith('DATE')))
    for p in inv['slides']:
        print(p['slide'],p['layout'],f"notes={len(p['notes'])}",'; '.join(f"{s['id']} {s.get('slot','')}: {s['text'][:50] or s['type']}" for s in p['shapes']))


def refkeys(spec):
    r=spec.get('refs',[])
    return r.split() if isinstance(r,str) else list(r)


def lineage(baseline,original,order,specs,deleted):
    groups={}; uses={k:[] for k in range(1,len(original['slides'])+1)}
    for n,item in enumerate(order,1):
        origins=specs.get(n,{}).get('origin',[item] if type(item) is int and baseline else [])
        if type(origins) is int:
            origins=[origins]
        need(len(set(origins))==len(origins),f'page {n} repeated origin')
        if type(item) is int and baseline:
            need(item in origins,f'page {n} must record its physical base {item}')
        for k in origins:
            uses[k].append(n)
        groups[n]=origins
    links=[]
    for n,srcs in groups.items():
        spec=specs.get(n,{})
        for k in srcs or [None]:
            if k is None:
                op='add'
            elif len(srcs)>1:
                op='merge'
            elif len(uses[k])>1:
                op='split'
            elif k!=order[n-1] or any(x in spec for x in ('ops','notes','note_replace')):
                op='rewrite'
            else:
                op='keep' if n==k else 'move'
            links.append(dict(before=k,after=n,change=op,moved=k is not None and n!=k,reason=spec.get('why'),evidence=refkeys(spec)))
    for k,dest in uses.items():
        if not dest:
            links.append(dict(before=k,after=None,change='delete',reason=deleted.get(k)))
    return links


def capture_media(folder,specs,delta,sources):
    # Join by operation ID, even for an inch rectangle that had no slot.
    rows=[]; dest=folder/'media'; dest.mkdir()
    for n,s in specs.items():
        for op,edit in zip(s.get('ops',[]),delta['pages'][n-1]['edits']):
            if op[0] not in ('swap','image'):
                continue
            file=Path(op[2]); h=sha(file); path=dest/(h+file.suffix)
            if not path.exists():
                shutil.copyfile(file,path)
            need(sha(path)==h,'changed image while archiving')
            row=dict(slide=n,target=op[1],object=edit['id'],file=str(file),copy='media/'+path.name,sha256=h)
            receipt=Path(str(file)+'.json')
            if receipt.is_file():
                row['receipt_sha256']=sha(receipt)
                try:
                    data=read(receipt)
                    # A relocated receipt's path is neither authoritative nor safe to open.
                    match=[sources[k]['file'] for k in refkeys(s) if k in sources and
                           sources[k].get('sha256')==data['source_sha256'] and sources[k].get('page')==data['page']]
                    if data['sha256']!=h or not match:
                        raise ValueError('unmatched receipt')
                    row['crop']={k:data[k] for k in ('source_sha256','page','box','dpi','sha256')}
                    row['crop']['file']=match[0]
                except (ValueError,TypeError,KeyError):
                    row['receipt_error']='invalid or stale image sidecar'
            rows.append(row)
    dump(dest/'index.json',rows)
    return rows


def changed_evidence(entry,ref):
    issues=[]
    for name,h in entry['build_sha256'].items():
        if not (ROOT/name).is_file() or sha(ROOT/name)!=h:
            issues.append('missing or changed '+name)
    for name,h in entry['input_sha256'].items():
        if not Path(name).is_file() or sha(name)!=h:
            issues.append('missing or changed input '+name)
    for s in ref['slides']:
        for m in s['media']:
            copy=ROOT/m['copy']
            if not copy.is_file() or sha(copy)!=m['sha256']:
                issues.append('missing or changed '+m['copy'])
    return issues


def speaker_text(slides):
    return '\n\n'.join('## '+str(s['slide'])+' · '+str(s.get('role',''))+'\n\n'+s['notes']+'\n\n'+
                       ', '.join(map(str,s['evidence'])) for s in slides)+'\n'


def prepare(plan,folder,vid,log):
    import office, proof
    # plan.py is authored in the work directory; never execute input files as plans.
    cfg=runpy.run_path(plan)
    mode=cfg['mode']; base=cfg['base']; specs=cfg['p']; warnings=[]
    need(mode in ('new','edit','adapt'),'mode: new/edit/adapt')
    original=cfg.get('original',base if mode!='new' else None)
    same=original and Path(base).samefile(original)
    start=office.scan(base); dump(folder/'base.json',start)
    old=start if same else office.scan(original) if original else dict(slides=[])
    prior_order=list(range(1,len(start['slides'])+1))
    order=cfg.get('order',prior_order)
    need(order and set(specs).issubset(set(range(1,len(order)+1))),'empty order or invalid final page keys')
    if mode=='edit':
        need(same and order==prior_order,'edit must keep original deck and order')
        allow=set(cfg['allow']); need(allow<=set(prior_order),'allow contains invalid page')
        for k,s in specs.items():
            if any(j in s for j in ('ops','notes','note_replace')):
                need(k in allow,f'page {k} outside allow')
            if isinstance(cfg['allow'],dict):
                keys=cfg['allow'].get(k,[])
                need(isinstance(keys,(list,tuple)),f'page {k}: allow must list exact object keys')
                if 'notes' in s or 'note_replace' in s:
                    need('notes' in keys,f'page {k}: notes not authorized')
                for op in s.get('ops',[]):
                    if op[0]=='field':
                        need(isinstance(op[1],str),f'page {k}: field requires layout slot pN, not a slide object ID')
                    obj='add' if isinstance(op[1],(list,tuple)) else op[1]
                    need(obj in keys,f'page {k}: {obj!r} outside allow')
            need('origin' not in s,'edit does not remap origins')
    if mode=='new' and 'order' not in cfg:
        raise ValueError('new requires explicit order; never implicitly submit sample slides')
    import weave
    sources=proof.bind(cfg.get('sources',{}),warnings)
    warnings.extend(source_errors(sources))
    weave.expand(cfg,start,order,sources)
    links=lineage(same,old,order,specs,cfg.get('deleted',{}))
    constraints=cfg.get('constraints',{})
    for k,fail in [('count',lambda v:v!=len(order)),('min',lambda v:v>len(order)),('max',lambda v:v<len(order))]:
        if constraints.get(k) is not None and fail(constraints[k]):
            warnings.append(f'count {len(order)} violates {k}={constraints[k]}')
    if not constraints:
        warnings.append('record task constraints')
    for link in links:
        if link['change']!='keep' and not link['reason']:
            warnings.append(f"{link['before']}->{link['after']}: missing reason")
    name=cfg.get('name','deck.pptx')
    need(Path(name).name==name and name.lower().endswith('.pptx'),'simple .pptx name required')
    delta=office.assemble(base,order,specs,folder/name)
    inv=office.scan(folder/name); dump(folder/INV,inv)
    media=capture_media(folder,specs,delta,sources)
    cache={}
    slide_map=[]; revisions=[]
    prev=get(INV)['slides'] if (ROOT/INV).exists() else []
    for page,d in zip(inv['slides'],delta['pages']):
        n=page['slide']; s=specs.get(n,{}); refs=refkeys(s)
        delta_notes=d.pop('notes'); need(delta_notes==page['notes'],'notes mismatch')
        if prev and (n>len(prev) or prev[n-1]!=page):
            revisions.append(n)
        if not s.get('role') or not s.get('claim') or not refs:
            warnings.append(f'{n}: missing role, claim or references')
        if not page['notes'].strip():
            warnings.append(f'{n}: no embedded notes')
        if page['hidden']:
            warnings.append(f'{n}: hidden slide')
        unknown=[k for k in refs if k not in sources]
        if unknown:
            warnings.append(f'{n}: unknown refs {unknown}')
        visuals=[x['id'] for x in page['shapes'] if kind(x)]
        hints=proof.number_hints(page,refs,sources)
        flags=proof.geometry(inv,page)
        row={k:v for k,v in s.items() if k not in ('ops','note_replace','notes','refs')}
        row.update(media=[x for x in media if x['slide']==n],slide=n,layout=page['layout'],part=page['part'],evidence=refs,notes=page['notes'],visual_ids=visuals,
                   visible_text=[x['text'] for x in page['shapes'] if x['text']],
                   numbers_to_verify=hints,geometry_flags=flags)
        row['fact_errors']=weave.readback(row,s,page,d)
        if any(weave.TOKEN.search(v) for v in [*row['visible_text'],row['notes'],str(row.get('claim'))]):
            row['fact_errors'].append(f'page {n}: unexpanded fact token; define facts')
        warnings.extend(row['fact_errors'])
        if cfg.get('carry') and type(d['base']) is int:
            weave.inherit(row,page,start['slides'][d['base']-1],base,sources,refs,d['edits'])
        row['asset_bindings']=[]
        row['asset_errors']=asset_errors(row,page,refs,sources,row['asset_bindings'],cache)
        warnings.extend(row['asset_errors'])
        slide_map.append(row)
        if type(d['base']) is int:
            b=start['slides'][d['base']-1]
            before={item['id']:item for item in b['shapes']}
            after={item['id']:item for item in page['shapes']}
            d['changes']=[dict(id=k,before=before.get(k),after=after.get(k)) for k in d['object_delta']]
            if d['notes_changed']:
                d.update(notes_before=b['notes'],notes_after=page['notes'])
        d.update(reason=s.get('why'),ticket=s.get('ticket'),evidence=refs)
        if hints or flags:
            print(n,'check numbers',hints,'geometry',flags)
    if len(prev)>len(order):
        revisions.extend(range(len(order)+1,len(prev)+1))
    seconds=[x.get('seconds') for x in slide_map]
    total=sum(seconds) if all(type(x) in (int,float) for x in seconds) else None
    if total is not None and constraints.get('minutes') and total>60*constraints['minutes']:
        warnings.append(f'planned speaking time {total} seconds exceeds budget')
    cid=log['case_id']
    mapping=dict(case_id=cid,mode=mode,planned_seconds=total,constraints=constraints,authorization=cfg.get('authorization'),allow=cfg.get('allow'),sources=sources,slides=slide_map,
                 review_queue=warnings,uncertainty=cfg.get('uncertainty',[]))
    dump(folder/MAP,mapping); dump(folder/TRACK,dict(case_id=cid,original=old.get('file'),sha256=old.get('sha256'),
        original_slide_count=len(old['slides']),final_slide_count=len(order),links=links))
    delta.update(base=str(base),base_sha256=start['sha256'],version=vid,deck_sha256=inv['sha256'],
                 revision_from=log.get('version'),inventory_changed_vs_previous=revisions if prev else None)
    dump(folder/DIFF,delta)
    (folder/'notes.md').write_text(speaker_text(slide_map),encoding='utf-8')
    shutil.copyfile(plan,folder/'plan.py')
    print('Review queue:',warnings)
    inputs={str(base):start['sha256']}
    if original:
        inputs[str(original)]=old['sha256']
    inputs.update({s['file']:s['sha256'] for s in sources.values() if s.get('sha256') and Path(s['file']).is_file()})
    inputs.update({m['file']:m['sha256'] for m in media})
    inputs.update({m['file']+'.json':m['receipt_sha256'] for m in media if 'receipt_sha256' in m})
    hashes={k:sha(folder/k) for k in (MAP,TRACK,DIFF,'base.json','media/index.json','plan.py')}
    return dict(id=vid,build_sha256=hashes,input_sha256=inputs,base=str(base),base_sha256=start['sha256'],deck=name,sha256=inv['sha256'],count=len(order),
                mode=mode,inventory_changed_vs_previous=revisions if prev else None,plan_sha256=sha(plan),time=stamp())


def build(plan='plan.py'):
    log=state(); versions=get(VERS) if (ROOT/VERS).exists() else {'versions':[]}
    vid='v%03d'%(len(versions['versions'])+1)
    event('build_start',str(plan),version=vid)
    with tempfile.TemporaryDirectory(dir='.') as temp:
        folder=Path(temp); entry=prepare(plan,folder,vid,log)
        log=get(LOG); prev=log.get('version')
        if prev:
            archive=ROOT/'history'/prev; archive.mkdir(parents=True,exist_ok=False)
            for file in [*log['artifacts'].values(),RESULT,'delivery.json']:
                path=ROOT/file
                if not path.exists():
                    continue
                if file in (LOG,VERS,RESULT,'delivery.json'):
                    shutil.copyfile(path,archive/file)
                else:
                    shutil.move(str(path),str(archive/file))
            versions['versions'][-1]['directory']='history/'+prev
        for path in folder.iterdir():
            shutil.move(str(path),str(ROOT/path.name))
    versions['versions'].append(entry); versions['current']=vid; save(VERS,versions)
    log.pop('manifest_sha256',None)
    log.update(version=vid,mode=entry['mode'],artifacts=dict(deck=entry['deck'],evidence=MAP,inventory=INV,
        baseline='base.json',media='media',notes='notes.md',plan='plan.py',diff=DIFF,lineage=TRACK,versions=VERS,log=LOG))
    save(LOG,log)
    if (ROOT/'failure_record.json').exists():
        (ROOT/'failure_record.json').unlink()
    event('build','deck reopened; object and part deltas saved',version=vid)
    result('partial',['render, review and contractual answers pending'])
    print(entry['deck'],vid,entry['count'],'slides')


def current():
    log=state(); entry=get(VERS)['versions'][-1]; path=ROOT/entry['deck']
    need(log['version']==entry['id'] and sha(path)==entry['sha256'],'unexpected deck change; rebuild from plan')
    return log,entry,path


def publish_render(man):
    log=get(LOG); files=log['artifacts']; files['render']=MAN
    if man.get('pdf'):
        files['pdf']=man['pdf']
    if man.get('pages'):
        files['previews']='preview'
    if man.get('baseline_pdf'):
        files['before']='before'
    save(MAN,man); log['manifest_sha256']=sha(ROOT/MAN); save(LOG,log)


def render(*args):
    import proof
    log,entry,deck=current(); vid=entry['id']
    need(not (ROOT/MAN).exists() or not get(MAN).get('pages'),'render already inspected; repair in next version')
    target=deck.with_suffix('.pdf'); m=dict(version=vid,deck_sha256=entry['sha256'],pages=[],pdf=None,renderer=None)
    compare=entry['mode']=='edit' or 'compare' in args
    m.update(compare=compare,dpi=120)
    event('export_attempt',deck.name,version=vid)
    try:
        renderer=proof.office_pdf(deck,target)
        m.update(renderer=renderer,version_at_init=log.get('tools',{}).get(renderer),pdf=target.name,pdf_sha256=sha(target)); publish_render(m)
        event('pdf_ready',renderer,version=vid)
        before=None
        if compare:
            try:
                need(sha(entry['base'])==entry['base_sha256'],'baseline changed')
                folder=ROOT/'before'; folder.mkdir(exist_ok=True)
                path=folder/'original.pdf'
                proof.office_pdf(entry['base'],path)
                m.update(baseline_pdf='before/original.pdf',baseline_pdf_sha256=sha(path),baseline_sha256=entry['base_sha256'])
                before=proof.inspect_pdf(path,get('base.json'),folder)
                m.update(baseline_pages=before,baseline_pixels=[x['pixel_hash'] for x in before])
                need(len(before)==entry['count'] and all(x['slide'] for x in before),'baseline not aligned')
                m['baseline_overview_sha256']=sha(folder/'overview.png')
            except Exception as exc:
                before=None; m['baseline_error']=str(exc); print('baseline:',exc)
        pages=proof.inspect_pdf(target,get(INV),ROOT/'preview',before,get(MAP))
        m.update(pages=pages,page_count=len(pages),count_ok=len(pages)==entry['count'])
        if pages:
            m['overview_sha256']=sha(ROOT/'preview/overview.png')
        if entry['mode']=='edit' and before and m['count_ok']:
            for p,b,d in zip(pages,before,get(DIFF)['pages']):
                proof.scope_pixels(p,b,ROOT,d)
            m['unexpected_pixel_changes']=[x['slide'] for x,d in zip(pages,get(DIFF)['pages'])
                                           if not d['object_delta'] and not x['same_pixels_as_original']]
        for page in pages:
            flags={k:page[k] for k in ('gid0','render_flags','geometry_flags','unmatched_text','text_outside_box','page_edge_text') if page[k]}
            print(page['slide'],'fonts',page['fonts'],'same pixels:',page.get('same_pixels_as_original'),'changed:',page.get('changed_pixels'),page.get('change_bbox_px'),str(flags)[:400])
        publish_render(m); event('inspect_pdf',f"{len(pages)} pages rasterized",version=vid)
        need(m['count_ok'],'actual page count differs; check hidden slides')
        need('baseline_error' not in m,'comparison failed: '+m.get('baseline_error',''))
        if m.get('unexpected_pixel_changes'):
            print('Investigate changes without object edits:',m['unexpected_pixel_changes'])
    except Exception as exc:
        m['error']=str(exc); publish_render(m); result('partial',['execution_failure: '+str(exc)])
        raise
    result('partial',['review and contractual answers pending'])


def check():
    log=state(); meta=get('delivery.json'); res=get(RESULT); issues=[]
    stamps=dict(log['delivery_sha256'])
    if 'manifest_sha256' in log:
        stamps[MAN]=log['manifest_sha256']
    for name,h in stamps.items():
        if not (ROOT/name).is_file() or sha(ROOT/name)!=h:
            issues.append('missing or changed '+name)
    if res['case_id']!=read(CASE)['case_id'] or set(log['fields'])-res.keys():
        issues.append('identifier/contract key mismatch')
    status=meta['status']
    absent=[k for k in log['fields'] if res.get(k) is None]
    if absent!=meta['unfilled']:
        issues.append('contract unfilled list mismatch')
    if status=='complete':
        issues.extend(required_errors(read(CASE).get('output_contract'),res))
    if (status not in ('complete','partial','failed') or log['status']!=status or
            res.get('status',status)!=status or meta['case_id']!=log['case_id'] or
            meta['version']!=log.get('version')):
        issues.append('delivery status, case or version mismatch')
    if (status=='failed')!=(ROOT/'failure_record.json').is_file():
        issues.append('failure record/status mismatch')
    if status=='complete' and (not log.get('version') or meta['limits'] or meta['unfilled'] or not (ROOT/MAN).is_file()):
        issues.append('incomplete delivery marked complete')
    for file in meta['artifacts'].values():
        if not (ROOT/file).exists():
            issues.append('missing '+file)
    if log.get('version'):
        import office
        _,entry,path=current(); inv=office.scan(path); ref=get(MAP); n=len(inv['slides'])
        issues.extend(changed_evidence(entry,ref))
        if status=='complete':
            issues.extend(source_errors(ref['sources']))
        if inv!=get(INV) or n!=entry['count'] or n!=len(ref['slides']):
            issues.append('inventory/count mismatch')
        if (ROOT/'notes.md').read_text(encoding='utf-8')!=speaker_text(ref['slides']):
            issues.append('notes.md does not match page evidence')
        cache={}
        for p,s in zip(inv['slides'],ref['slides']):
            if (p['slide']!=s['slide'] or p['notes']!=s['notes'] or
                    [x['text'] for x in p['shapes'] if x['text']]!=s['visible_text']):
                issues.append(f"slide {p['slide']} text/notes/order mismatch")
            if status=='complete':
                records=[]
                issues.extend(s.get('fact_errors',[]))
                issues.extend(asset_errors(s,p,s['evidence'],ref['sources'],records,cache))
                if records!=s['asset_bindings'] or s['asset_errors']:
                    issues.append('asset binding mismatch')
        if (ROOT/MAN).exists():
            m=get(MAN)
            if m['version']!=entry['id'] or m['deck_sha256']!=entry['sha256']:
                issues.append('render/slide version mismatch')
            if status=='complete' and not render_ready(m,n,entry['mode']):
                issues.append('complete without matching PDF/PNG render')
            if m.get('pdf') and sha(ROOT/m['pdf'])!=m['pdf_sha256']:
                issues.append('PDF changed')
            for page in m['pages']+m.get('baseline_pages',[]):
                png=ROOT/page['png']
                if not png.is_file() or sha(png)!=page.get('png_sha256'):
                    issues.append('missing or changed '+page['png'])
            for key,file in [('overview_sha256','preview/overview.png'),('baseline_overview_sha256','before/overview.png'),
                             ('baseline_pdf_sha256',m.get('baseline_pdf'))]:
                if key in m and (not file or not (ROOT/file).is_file() or sha(ROOT/file)!=m[key]):
                    issues.append('missing or changed '+key)
            if m.get('baseline_pdf') and m.get('baseline_sha256')!=entry['base_sha256']:
                issues.append('original deck version mismatch')
    print('delivery:',meta)
    need(not issues,issues)
    return True


def metrics():
    log=state(); entries=get(VERS)['versions']; events=log['events']
    runs=[x for x in events if x['stage']=='inspect_pdf']
    first=runs[0]['version'] if runs else None
    changed={n for e in entries if first and e['id']>first for n in (e.get('inventory_changed_vs_previous') or [])}
    return dict(versions=len(entries),export_attempts=sum(x['stage']=='export_attempt' for x in events),
                pdf_raster_rounds=len(runs),distinct_inventory_positions_changed_after_first_raster=sorted(changed) if first else None,
                scope='This script only; excludes baseline export. Inventory compares page positions, not human effort. No raster = null.')


def render_ready(m,n,mode=None):
    order=list(range(1,n+1))
    if any(p.get('gid0') for p in m['pages']):
        return False
    if mode=='edit' or m.get('compare'):
        if (not m.get('baseline_pdf_sha256') or not m.get('baseline_overview_sha256') or
                [p['slide'] for p in m.get('baseline_pages',[])]!=order or
                any('same_pixels_as_original' not in p for p in m['pages'])):
            return False
    return bool(m.get('pdf') and m.get('overview_sha256') and m.get('count_ok') and not m.get('error') and
                not m.get('baseline_error') and not m.get('unexpected_pixel_changes') and
                m.get('page_count')==n and [x['slide'] for x in m['pages']]==order)


def finish(file='answer.py'):
    log,entry,deck=current(); m=get(MAN) if (ROOT/MAN).exists() else {'pages':[]}
    e=get(MAP); n=entry['count']; c=read(CASE)
    ctx=dict(stats=metrics(),C=c,E=e,S=e['slides'],M=m,D=get(DIFF),L=get(TRACK),V=get(VERS),I=get(INV),A=log['artifacts'],O=ROOT)
    cfg=runpy.run_path(file,init_globals=ctx); answers=cfg['answers']; checked=cfg.get('checked',{})
    limits=list(cfg.get('limits',[])); blockers=[]
    blockers.extend(changed_evidence(entry,e))

    if log.get('manifest_sha256') and (not (ROOT/MAN).is_file() or sha(ROOT/MAN)!=log['manifest_sha256']):
        blockers.append('changed render manifest')
    if not log['fields'] and not (isinstance(c.get('output_contract'),dict) and isinstance(c['output_contract'].get('properties'),dict)):
        blockers.append('contract not parsed')
    for key in log['fields']:
        if key not in ('case_id','status') and answers.get(key) is None:
            blockers.append(f'unfilled: {key}')
    if not render_ready(m,n,entry['mode']):
        bad=[p['pdf_page'] for p in m['pages'] if p.get('gid0')]
        if bad:
            blockers.append(f'non-whitespace GID 0 on PDF pages {bad}; inspect glyphs and re-export')
        if not bad or m.get('error') or m.get('unexpected_pixel_changes'):
            blockers.append('incomplete PDF/PNG render or comparison: '+str(m.get('error') or m.get('unexpected_pixel_changes') or 'check manifest'))
    resolution=cfg.get('resolution')
    for page in m['pages']:
        if page.get('render_flags') and not (isinstance(resolution,dict) and resolution.get(page['slide'])):
            blockers.append(f"PDF page {page['pdf_page']}: address render_flags in resolution: {page['render_flags']}")
    if any(not checked.get(i) for i in range(1,n+1)):
        blockers.append('page review incomplete')
    if not cfg.get('verified'):
        blockers.append('facts, scope, layout, notes or contract not signed off')
    cache={}
    for s,page in zip(e['slides'],ctx['I']['slides']):
        records=[]
        blockers.extend(s.get('fact_errors',[]))
        blockers.extend(asset_errors(s,page,s['evidence'],e['sources'],records,cache))
        if records!=s['asset_bindings']:
            blockers.append(f"slide {s['slide']} asset binding changed")
        if not s.get('role') or not s.get('claim') or not any(not e['sources'].get(k,{}).get('origin_only') for k in s['evidence']) or any(k not in e['sources'] for k in s['evidence']):
            blockers.append(f"slide {s['slide']} missing role, claim or source")
    blockers.extend(source_errors(e['sources']))
    if e['review_queue'] and not cfg.get('resolution'):
        blockers.append('explain review_queue in resolution')
    if any(w.startswith('count ') for w in e['review_queue']):
        blockers.append('page constraint violation')
    if not blockers and not limits:
        check()
    status='partial' if limits or blockers else 'complete'
    schema=c.get('output_contract',{})
    if isinstance(schema,dict) and isinstance(schema.get('properties'),dict):
        test={**dict.fromkeys(log['fields']),**answers,'case_id':c['case_id']}
        if 'status' in test or schema.get('additionalProperties') is not False:
            test['status']=status
        test=json.loads(json.dumps(test,allow_nan=False,default=str))
        blockers.extend(required_errors(schema,test))
        try:
            import jsonschema
            if '$ref' not in json.dumps(schema):
                jsonschema.validate(test,schema)
        except ImportError:
            print('jsonschema unavailable; manually verify types')
        except Exception as exc:
            blockers.append('schema: '+str(exc)[:300]); status='partial'
    if blockers or limits:
        status='partial'
    review=dict(efficiency=metrics(),version=entry['id'],checked=checked,verified=bool(cfg.get('verified')),resolution=cfg.get('resolution'),
                uncertainty=e['uncertainty'],limits=limits+blockers)
    save('review.json',review); log=state(); log['artifacts']['review']='review.json'
    if not Path(file).resolve()==(ROOT/'answer.py').resolve():
        shutil.copyfile(file,ROOT/'answer.py')
    log['artifacts']['answer']='answer.py'; save(LOG,log)
    event('finish',status,version=entry['id'],pages_reviewed=len(checked))
    result(status,limits+blockers,answers); check()



def brief(*ids):
    """Single read-only projection for final review. Never records a sign-off."""
    log,entry,deck=current(); e=get(MAP); inv=get(INV); d=get(DIFF); ids=set(map(int,ids))
    m=get(MAN) if (ROOT/MAN).is_file() else {}
    bynum={p['slide']:p for p in m.get('pages',[]) if p.get('slide')}
    print('---',deck,'|',entry['mode'],entry['id'],'|',entry['count'],'pages;',e['planned_seconds'],'s planned')
    print('contract:',log['fields'],'| artifacts:',log['artifacts'])
    print('task:',e['constraints'],'| uncertainty:',e['uncertainty'])
    print('review_queue:',e['review_queue'])
    used=set(k for s in e['slides'] for k in s['evidence'])
    for k,src in e['sources'].items():
        if not src.get('origin_only'):
            print('+' if k in used else 'UNUSED',k,Path(src['file']).name,src.get('page') or '',src['locator'],':',src['supports'])
    for s,slide,delta in zip(e['slides'],inv['slides'],d['pages']):
        n=s['slide']
        if ids and n not in ids:
            continue
        print(f"\n#{n} {s['layout']} {s.get('seconds','?')}s {s.get('role')}: {s.get('claim')} ← {' '.join(s['evidence'])}")
        print('  base',delta['base'],'Δ',delta['object_delta'],'notesΔ',delta['notes_changed'],delta.get('ticket') or '',delta.get('reason') or '')
        print('  screen:', ' / '.join(t.replace('\n','; ') for t in s['visible_text']))
        print('  notes:',s['notes'].replace('\n',' / '))
        if s.get('fact_uses'):
            print('  literals:',[(f['value'],f['ref'],f.get('quote') or [f['row_key'],f['column']],len(f['targets'])) for f in s['fact_uses']])
        if s.get('asset_bindings'):
            print('  assets:',[(b['object'],b['kind'],[v['ref'] for v in b['sources']]) for b in s['asset_bindings']])
        if s['numbers_to_verify'] is None or s['numbers_to_verify']:
            print('  number hints (incl. page/ref IDs):',s['numbers_to_verify'])
        r=bynum.get(n)
        if not r:
            print('  NO ALIGNED RENDER'); continue
        ink=r.get('ink_probe',{})
        print('  PDF:',r['png'],r['fonts'],'pt samples:',ink.get('point_size_examples','?'))
        if 'changed_pixels' in r:
            print('  pixels changed:',r['changed_pixels'],r['change_bbox_px'],'scope:',r.get('scope_probe',{}).get('outside_pixels'))
        for item in r.get('figure_review',[]):
            if item['min_pt'] is not None:
                print('  figure',item['object'],'min pt',item['min_pt'],'frame inches for ~16pt',item.get('estimated_inches_for_16pt','-'))
        for key in ('gid0','geometry_flags','page_edge_text','unmatched_text','spill','render_flags'):
            if r.get(key):
                print('  !',key,str(r[key])[:480])
        if ink.get('missing_color_samples'):
            print('  ! color:',ink['missing_color_samples'][0])
        if ink.get('flat_samples'):
            print('  ! sample:',ink['flat_samples'][0])
    print('Check sources, screen vs PDF, notes, figures, changed parts and contract; finish with answer.py.')


def make(plan='plan.py'):
    build(plan)
    render()
    brief()


def main(action,*args):
    if action in ('index','clip','zones'):
        import proof
        if action=='zones':
            proof.zones(*args)
        elif action=='index':
            proof.index(*args)
        else:
            info=proof.clip(*args); dump(args[2]+'.json',info); print(info)
        return
    funcs=dict(init=init,scan=scan,build=build,make=make,brief=brief,render=render,finish=finish,check=check,fail=fail)
    need(action in funcs,'commands: init scan index zones clip build make render brief finish check fail')
    funcs[action](*args)


if __name__=='__main__':
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        if len(sys.argv)>1 and sys.argv[1] in ('build','make','render','finish') and (ROOT/LOG).exists():
            try:
                state(); event('execution_failure',str(exc)[:800],command=sys.argv[1])
            except Exception:
                pass
        traceback.print_exc(); sys.exit(1)
