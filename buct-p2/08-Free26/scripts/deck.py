#!/usr/bin/env python3
"""paper-evidence-deck: prep, probe/crop, run (build + render), finish."""
from __future__ import annotations
import argparse
import importlib.metadata
import shutil
import sys
import time
from pathlib import Path
from core import VERSION, check_plan, contained, load, need, now, page_refs, save, sha, text
from contract_rules import required_paths
from quality import preview
from desk import desk, qa_sheet
from evidence import expand, excerpt_checks, audit, cues
from slides import assemble, compatible, inspect
from sources import crop, probe, source_record, quote_checks



def picked(root,file):
    if not file:
        return None
    p=contained(root,file)
    return {'file':file,'sha256':sha(p) if p.is_file() else None}


def presentation_input(root, record, work):
    """Make a .pptx view of a genuine non-macro POTX without changing its slide parts."""
    from zipfile import ZipFile
    from lxml import etree
    p=contained(root,record['file'])
    need(p.suffix.lower() in ('.pptx','.potx'),'Use trusted, non-macro PPTX or POTX only')
    with ZipFile(p) as pkg:
        need(not any(n.lower().endswith('vbaproject.bin') for n in pkg.namelist()) and b'macroenabled' not in pkg.read('[Content_Types].xml').lower(),
             'Macro-enabled Office input is outside the supported scope')
    if p.suffix.lower()!='.potx': return p
    q=work/(record['sha256'][:16]+'-template.pptx')
    with ZipFile(p) as z, ZipFile(q,'w') as out:
        c=etree.fromstring(z.read('[Content_Types].xml'))
        conv=0
        for el in c:
            if el.get('ContentType')=='application/vnd.openxmlformats-officedocument.presentationml.template.main+xml':
                el.set('ContentType','application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml'); conv+=1
        need(conv==1,'POTX has no recognized non-macro main template part')
        for f in z.infolist():
            out.writestr(f,etree.tostring(c) if f.filename=='[Content_Types].xml' else z.read(f))
    return q


def getpath(in_path):
    f=Path(in_path)
    return f.expanduser().resolve()


def package_info():
    d={'python':sys.version.split()[0]}
    for name in ('python-pptx','Pillow','PyMuPDF','lxml','XlsxWriter','jsonschema'):
        try: d[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: pass
    return d


def clean(out, names):
    for n in names:
        p=out/n
        if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
        else: p.unlink(missing_ok=True)


def mk_gold(plan,m,b):
    src={s['file']:s for s in m['sources']}
    ledger=plan['evidence']
    pp=[]
    for n,p in enumerate(plan['pages'],1):
        ids=page_refs(p); objects=iter(x for x in b['pages'][n-1]['objects'] if x['kind'] in ('chart','table','image'))
        vv=[]
        for v in p.get('visuals',[]):
            ob=next(objects)
            vv.append({**v, **({'provenance':ob['crop']} if 'crop' in ob else {}), 'shape_id':ob['shape']})
            vv[-1].pop('asset',None)
        pp.append({'page':n,'role':p['role'],'title':p['title'],'title_e':p['title_e'],'claims':p.get('body',[]),'visuals':vv,
                   'notes':p['notes'],'notes_e':p['notes_e'],'transition':p.get('transition'),'qa':p.get('qa'),
                   'evidence_caveat':p.get('caveat'),'planned_seconds':p['seconds'],'refs':ids,
                   'each_source':list(dict.fromkeys(ledger[x]['source'] for x in ids)),
                   'layout':b['pages'][n-1]['layout_name'],'starting_page':p.get('reuse'),'kept':p.get('keep',{})})
        log=b['pages'][n-1]
        if log.get('preservation'):
            pp[-1].update(preservation=log['preservation'],original_notes=log.get('original_notes',log['notes']),
                          kept={str(e['id']):{k:e[k] for k in ('why','e','decorative') if k in e}
                                for e in log['dispositions']})
    coverage={}
    for k,s in src.items():
        linked=[{'page':p['page'],'e':[x for x in p['refs'] if ledger[x]['source']==k]} for p in pp if k in p['each_source']]
        coverage[k]={'sha256':s.get('sha256'),'input_state':s['state'],'review':plan.get('source_review',{}).get(k),'links':linked}
    evidence={k:dict(v,source_sha256=src[v['source']].get('sha256')) for k,v in ledger.items()}
    return {'case_id':plan['case_id'],'audience':plan['audience'],'slide_constraint':plan['slide_constraint'],
            'planned_duration_sec':sum(p['planned_seconds'] for p in pp),'pages':pp,'evidence':evidence,
            'source_coverage':coverage,'requirements':plan.get('requirements',[]),
            'notice':'Page reference map for this run; source comparison is recorded by the executing agent, not independently certified.'}


def find_field(obj,key):
    if key in obj: return obj[key] is not None
    parts=key.split('.')
    for k in parts:
        if not isinstance(obj,dict) or k not in obj: return False
        obj=obj[k]
    return obj is not None


def mark_unknown(answer, paths):
    """Keep the contract shape on interruption, never count unknowns as supplied."""
    for path in sorted(paths, key=lambda p: -p.count('.')):
        obj = answer
        keys = path.split('.')
        for key in keys[:-1]:
            if not isinstance(obj, dict):
                break
            obj = obj.setdefault(key, {})
        if isinstance(obj, dict):
            obj.setdefault(keys[-1], None)


def schema_check(node,value,path='$'):
    """Small conservative structural fallback if jsonschema is absent."""
    if not isinstance(node,dict): return []
    ts={'object':dict,'array':list,'string':str,'number':(float,int),'integer':int,'boolean':bool,'null':type(None)}
    types=node.get('type'); types=types if isinstance(types,list) else [types] if types else []
    if types and not any(t in ts and isinstance(value,ts[t]) and not (t in ('integer','number') and isinstance(value,bool)) for t in types):
        return [f'{path}: expected {types}']
    errors=[]
    if any(k in node for k in ('$ref','anyOf','oneOf','allOf','not','if','contains','dependentRequired','patternProperties','unevaluatedProperties')):
        errors.append(f'{path}: advanced schema needs jsonschema; cannot certify automatically')
    if 'enum' in node and value not in node['enum']: errors.append(f'{path}: outside enum')
    if 'const' in node and value!=node['const']: errors.append(f'{path}: differs from const')
    if isinstance(value,dict):
        props=node.get('properties',{})
        for k in node.get('required',[]):
            if k not in value: errors.append(f'{path}.{k}: missing')
        for k,v in value.items():
            if k in props: errors.extend(schema_check(props[k],v,path+'.'+k))
            elif node.get('additionalProperties') is False: errors.append(f'{path}.{k}: additional property disallowed')
    if isinstance(value,list):
        if len(value)<node.get('minItems',0) or len(value)>node.get('maxItems',float('inf')):
            errors.append(f'{path}: invalid array length')
        for i,v in enumerate(value): errors.extend(schema_check(node.get('items'),v,f'{path}[{i}]'))
    if isinstance(value,str) and (len(value)<node.get('minLength',0) or len(value)>node.get('maxLength',float('inf'))):
        errors.append(f'{path}: invalid string length')
    if isinstance(value,str) and 'pattern' in node:
        import re
        if re.search(node['pattern'],value) is None: errors.append(f'{path}: pattern violation')
    if type(value) in (int,float) and (value<node.get('minimum',float('-inf')) or value>node.get('maximum',float('inf'))):
        errors.append(f'{path}: number outside permitted interval')
    return errors


def payload(schema, report):
    if (isinstance(schema, dict) and isinstance(schema.get('properties'), dict)
            and schema.get('additionalProperties') is False):
        # Harbor always requires the original identifier. Keep diagnostics separate.
        return {k: v for k, v in report.items() if k == 'case_id' or k in schema['properties']}
    return report


def save_result(out, report, diagnostics=None):
    data = payload(report.get('output_contract'), report)
    if diagnostics is not None or data is not report:
        save(out/'delivery.json', diagnostics if diagnostics is not None else report)
    else:
        (out/'delivery.json').unlink(missing_ok=True)
    save(out/'result.json', data)


def schema_audit(contract,result):
    if not isinstance(contract,dict) or not ('properties' in contract or '$schema' in contract or contract.get('type')=='object'):
        return []
    # Check contract payload. Mandatory platform metadata remains available even in a closed case schema.
    projection=payload(contract,result)
    try:
        import jsonschema
    except ImportError:
        return schema_check(contract,projection)
    # Do not resolve network or external schemas from material-provided references.
    from referencing import Registry
    cls=jsonschema.validators.validator_for(contract)
    return [f'{e.json_path}: {e.message}' for e in cls(contract,registry=Registry()).iter_errors(projection)]


def result(case_path,work,out, fields=None,review=None,stage='finish',error=None,quiet=False):
    out.mkdir(parents=True,exist_ok=True)
    blockers=[]
    def rd(p):
        try: return load(p) if p.is_file() else {}
        except Exception as e:
            blockers.append(f'{p.name} unreadable: {e}'); return {}
    case=rd(case_path)
    m=rd(work/'input_manifest.json')
    b=rd(out/'build_report.json'); g=rd(out/'evidence_map.json'); r=rd(out/'render_record.json')
    files=['talk.pptx','talk.pdf','speaker.md','deck_plan.json','evidence_map.json','build_report.json','render_record.json','input_manifest.json','visual_review.json']
    artifacts={f:{'file':f,'sha256':sha(out/f)} for f in files if (out/f).is_file()}
    for x in r.get('pages',[]):
        try:
            p=contained(out,x['file']); need(p.is_file() and sha(p)==x['sha256'],'Preview missing or modified')
            artifacts[x['file']]={'file':x['file'],'sha256':x['sha256']}
        except Exception as e: blockers.append(f"Preview binding failed, slide {x.get('page')}: {e}")
    for pg in g.get('pages',[]):
        for vis in pg['visuals']:
            p=vis.get('provenance')
            if p:
                file=contained(out,p['file'])
                if file.is_file() and sha(file)==p['sha256']:
                    artifacts[p['file']]={'file':p['file'],'sha256':p['sha256']}
                else: blockers.append(f"Missing/changed source crop: {p['file']}")
    required=['talk.pptx','talk.pdf','deck_plan.json','evidence_map.json','build_report.json','render_record.json','input_manifest.json']
    missing=[k for k in required if k not in artifacts]
    if missing: blockers.append('Missing runtime artifacts: '+', '.join(missing))
    source_state={'missing':[],'unresolved':[],'failed':[]}
    # finish cannot repair a rejected build. Keep its actionable reason even
    # on repeated finish; prep/build invalidate the previous result themselves.
    if stage=='finish' and not error and 'talk.pptx' not in artifacts:
        previous=rd(out/'delivery.json') if (out/'delivery.json').is_file() else rd(out/'result.json')
        failed=previous.get('run_state',{}).get('failed',[])
        if previous.get('status')=='failed' and previous.get('case_id')==case.get('case_id') and failed:
            error=failed[0]
    if error: source_state['failed'].append(error); blockers.append(error)
    if r.get('error'): source_state['failed'].append(r['error'])
    if case.get('case_id') is None or case.get('case_id')=='': blockers.append('Missing case_id in original case')
    if case.get('output_contract') is None: blockers.append('Missing output_contract in original case')
    if m and case_path.is_file() and m.get('case_sha256')!=sha(case_path): blockers.append('Original case changed since prep')
    if not m: blockers.append('No current input manifest; run prep')
    if m:
        for q in m.get('sources',[])+[m[k] for k in ('template','starting_deck') if m.get(k)]:
            file=contained(case_path.parent,q['file'])
            if not file.is_file(): source_state['missing'].append(q['file'])
            elif sha(file)!=q.get('sha256'): blockers.append(f"Original input changed: {q['file']}")
        if source_state['missing']: blockers.append('Missing inputs: '+', '.join(source_state['missing']))
    if b:
        blockers+=b.get('structural_issues',[])
        for f,h in b.get('bindings',{}).items():
            if artifacts.get(f,{}).get('sha256')!=h: blockers.append(f'Build binding failed: {f}')
    if r:
        if r.get('status')!='rendered': blockers.append('Render failed: '+r.get('error','no valid render record'))
        if r.get('status')=='rendered' and (not text(r.get('renderer')) or not text(r.get('version')) or r.get('pdf_pages')!=len(g.get('pages',[]))
            or [x.get('page') for x in r.get('pages',[])]!=list(range(1,len(g.get('pages',[]))+1))
            or r.get('pptx_sha256')!=artifacts.get('talk.pptx',{}).get('sha256') or r.get('pdf_sha256')!=artifacts.get('talk.pdf',{}).get('sha256')
            or r.get('template_sha256')!=b.get('template_sha256') or r.get('build_sha256')!=artifacts.get('build_report.json',{}).get('sha256')):
            blockers.append('Render record is not bound to current editable deck, template and PDF')
    qa=rd(review) if review else rd(out/'visual_review.json')
    issues=b.get('static_issues',[])
    if not qa:
        blockers.append('Per-slide visual/reference review not recorded')
        blockers.extend(f"Slide {pg['page']}: {x}" for pg in r.get('pages',[]) for x in pg['issues'])
        blockers.extend(issues)
    else:
        rbhash=artifacts.get('render_record.json',{}).get('sha256')
        if not rbhash or qa.get('render_sha256')!=rbhash:
            blockers.append('Visual review not tied to current render record')
        reviews=qa.get('pages',[]); ns=len(g.get('pages',[]))
        if not isinstance(reviews,list) or [x.get('page') for x in reviews]!=list(range(1,ns+1)):
            blockers.append('Review must cover every slide once in order')
            reviews=[]
        for q in reviews:
            p=q['page']
            if q.get('state')!='ok' or not text(q.get('observation')):
                blockers.append(f'Slide {p}: unresolved visual/reference review')
            expected=set(x for x in issues if x.startswith(f'Slide {p}: '))
            expected.update(x for o in r.get('pages',[]) if o['page']==p for x in o.get('issues',[]))
            resolved={a.get('issue') for a in q.get('resolutions',[]) if text(a.get('observed'))}
            blockers.extend(sorted(expected-resolved))
        blockers.extend(x for x in issues if not x.startswith('Slide '))
        if qa.get('font_state') not in ('checked','unknown') or not isinstance(qa.get('font_substitutions'),list) or not text(qa.get('font_observation')):
            blockers.append('Record actual font inspection and known substitutions, or say unknown')
        elif qa['font_state']=='unknown': blockers.append('Font substitution status unresolved')
        if stage=='finish' and review:
            save(out/'visual_review.json',qa)
            artifacts['visual_review.json']={'file':'visual_review.json','sha256':sha(out/'visual_review.json')}
    plan=rd(out/'deck_plan.json')
    source_state['unresolved']=[*plan.get('uncertainties',[]),
        *(f"{id}: {e['status']} ({e['source']} · {e['loc']})" for id,e in g.get('evidence',{}).items() if e['status'] in ('unresolved','not_checked')),
        *(f"{s}: unavailable in declared review" for s,data in g.get('source_coverage',{}).items() if (data.get('review') or {}).get('state')=='unreadable')]
    source_state['missing'].extend(f"{id}: {e['source']} · {e['loc']}" for id,e in g.get('evidence',{}).items() if e['status']=='missing')
    for req in plan.get('requirements',[]):
        if req.get('state')!='met':
            k='missing' if req.get('state')=='missing' else 'unresolved'
            source_state[k].append(f"{req.get('item')}: {req.get('observation')}")
    if source_state['unresolved']: blockers.append('Unresolved requirements or evidence; see run_state.unresolved')
    if source_state['missing']: blockers.append('Missing inputs or required evidence; see run_state.missing')
    contract=case.get('output_contract')
    inputs={s['file']:{'sha256':s.get('sha256'),'state':s['state']} for s in m.get('sources',[])}
    elapsed=max(0,round(time.time()-m.get('started_epoch',time.time()),2))
    answer={'case_id':case.get('case_id'), 'status':'partial', 'stage':stage,'output_contract':contract,
            'main_result':{'editable_presentation':'talk.pptx' if 'talk.pptx' in artifacts else None,
                           'export':'talk.pdf' if 'talk.pdf' in artifacts else None,'page_count':len(g.get('pages',[])),
                           'evidence_mapping':'evidence_map.json' if g else None},
            'artifacts':artifacts,'inputs':inputs,'sources':g.get('source_coverage',inputs),
            'uncertainties':source_state['unresolved'],'run_state':source_state,
            'changes':{'declared':plan.get('changes',[]),'native_objects':[[{k:v for k,v in ob.items() if k in ('kind','shape','role')} for ob in p['objects']] for p in b.get('pages',[])],
                       'dropped_start_pages':b.get('dropped_start_pages',[]),'starting_page_actions':[{'page':p['page'],'from':p['reuse'],'actions':p['dispositions']} for p in b.get('pages',[]) if p['reuse']]},
            'versions':{'skill':VERSION,'dependencies':package_info(),'runtime':sys.platform,'renderer':r.get('renderer'),
                        'renderer_version':r.get('version'),'template':m.get('template'),'starting_deck':m.get('starting_deck')},
            'generated_at':now(),'observed_wall_time_sec':elapsed if m.get('started_epoch') else None}
    diagnostics=answer.copy()
    if fields:
        if not fields.is_file(): blockers.append('Custom fields file not found')
        val=rd(fields)
        if not isinstance(val,dict): blockers.append('Custom contract fields must be an object')
        else:
            for k,v in val.items():
                if k in ('case_id','status','stage','output_contract','run_state','observed_wall_time_sec','generated_at','completion_blockers','missing_artifacts','missing_contract_fields'):
                    if v!=answer.get(k): blockers.append(f'Custom fields conflict with managed field {k}')
                else: answer[k]=v
    for name,f in [('pptx','talk.pptx'),('pdf','talk.pdf'),('evidence_map','evidence_map.json'),('page_gold','evidence_map.json'),('render_record','render_record.json'),('speaker_notes','speaker.md'),('preview_files','')]:
        if name in required_paths(contract) and name not in answer:
            if f in artifacts: answer[name]=f
            elif name=='preview_files' and r.get('pages'): answer[name]=[p['file'] for p in r['pages'] if p['file'] in artifacts]
    absent=[k for k in required_paths(contract) if not find_field(answer,k) and k not in ('completion_blockers','missing_artifacts','missing_contract_fields')]
    if absent: blockers.append('Contract fields missing: '+', '.join(absent))
    if stage!='finish': blockers.append('Final review/contract check not yet finished')
    answer.update(status='failed' if error and 'talk.pptx' not in artifacts else 'partial' if blockers else 'complete',
                  completion_blockers=list(dict.fromkeys(blockers)),missing_artifacts=missing,missing_contract_fields=absent)
    try: errs=schema_audit(contract,answer)
    except Exception as e: errs=[f'cannot validate full schema offline: {e}']
    if errs:
        answer['completion_blockers'].extend('Contract: '+s for s in errs)
        if answer['status']=='complete': answer['status']='partial'
    mark_unknown(answer,absent)
    for k in ('status','completion_blockers','missing_artifacts','missing_contract_fields'):
        diagnostics[k]=answer[k]
    diagnostics['mapped_fields']=sorted(val) if fields and isinstance(val,dict) else []
    save_result(out,answer,diagnostics)
    if not quiet: print(answer['status']+': '+(' | '.join(answer['completion_blockers'][:8]) or 'artifacts, review and contract recorded'))
    return answer


BUILD_FILES=['speaker.md','talk.pptx','talk.tmp.pptx','evidence_map.json','deck_plan.json','build_report.json','assets']
RENDER_FILES=['talk.pdf','previews','render_record.json','visual_review.json']


def prep(a, root, work, out):
    start=time.time()
    clean(out, BUILD_FILES+RENDER_FILES+['delivery.json','result.json','input_manifest.json'])
    (work/'input_manifest.json').unlink(missing_ok=True)
    for name in ('template_inventory.json','reference_template_inventory.json','desk.md','review_draft.json','check.md'):
        (work/name).unlink(missing_ok=True)
    case=load(a.case)
    user_inputs=sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() and root in p.resolve().parents and work not in p.resolve().parents and out not in p.resolve().parents)
    banned={a.case.relative_to(root).as_posix(),'task.md','environment/resources.yaml',a.template,a.start}
    source_set=[x for x in user_inputs if x not in banned and not any(n.startswith('.') for n in Path(x).parts)]
    # Explicit missing sources are preserved. Non-research files can be marked reviewed_no_use in the plan.
    sources=list(dict.fromkeys(a.source+([] if a.explicit_sources_only else source_set)))
    m={'case_id':case.get('case_id'),'case_sha256':sha(a.case),'started_epoch':start,'created_at':now(),
       'template':picked(root,a.template),'starting_deck':picked(root,a.start),'inputs_found':user_inputs,'sources':[]}
    selected=m['starting_deck'] or m['template']
    # Publish the manifest and honest partial before attempting PDF or Office parsing.
    save(work/'input_manifest.json',m); save(out/'input_manifest.json',m)
    result(a.case,work,out,stage='prep',quiet=True)
    for x in sources:
        m['sources'].append(source_record(root,x,work))
        save(work/'input_manifest.json',m)
    save(out/'input_manifest.json',m)
    if selected and selected['sha256']:
        src=presentation_input(root,selected,work)
        ii=inspect(src)
        if a.start and a.template and m['template']['sha256']:
            tp=presentation_input(root,m['template'],work)
            ii['compared_to_supplied_template']=compatible(tp,src)
            save(work/'reference_template_inventory.json',inspect(tp))
        save(work/'template_inventory.json',ii)
        desk(work,case,m,ii)
        print('Read work/desk.md and the full original sources.')
        print(f"{len(ii['layouts'])} actual layouts; {len(ii['slides'])} input slides; {len(sources)} sources indexed")
    else:
        print('No readable selected template/start; inspect original input (will not silently use a stock template)')
    result(a.case,work,out,stage='prep')


def build(a,root,work,out):
    # Invalidate previous stage products before parsing the new plan; a failed rebuild is not prior success.
    clean(out,BUILD_FILES+RENDER_FILES+['delivery.json','result.json'])
    m=load(work/'input_manifest.json'); c=load(a.case)
    save(out/'input_manifest.json',m)
    plan=expand(load(a.plan)); save(out/'deck_plan.json',plan)
    need(m['case_sha256']==sha(a.case),'Case changed; run prep again')
    flags=check_plan(plan,c,m)
    selected=m['starting_deck'] or m['template']
    need(selected and selected['sha256'],'No actual usable template or starting deck selected')
    src=contained(root,selected['file'])
    need(sha(src)==selected['sha256'],'Input deck changed; run prep again')
    if m['starting_deck'] and not any('reuse' in p for p in plan['pages']): flags.append('Starting file selected but no original slide reused')
    target=None
    if 'remount' in plan:
        need(m['template'] and m['starting_deck'] and m['template']['sha256'], 'remount requires both original and target')
        need(sha(contained(root,m['template']['file']))==m['template']['sha256'],'Target changed since prep')
        target=presentation_input(root,m['template'],work)
    elif m['template'] and m['starting_deck'] and m['template']['sha256']:
        ii=load(work/'template_inventory.json').get('compared_to_supplied_template',{})
        if not ii.get('identical') or not ii.get('same_canvas'):
            aplan=plan.get('template_decision',{})
            if aplan.get('state')!='allowed' or not text(aplan.get('detail')):
                flags.append('Template and starting deck parts differ; state the case-authorized precedence; if both are mandatory keep partial')
    for s in m['sources']:
        f=contained(root,s['file'])
        if s.get('sha256'): need(f.is_file() and sha(f)==s['sha256'],f"Source changed: {s['file']}; run prep again")
    # Assemble from the selected actual file; POTX view changes only the package content type.
    src=presentation_input(root,selected,work)
    b=assemble(plan,m,src,work,out,target=target)
    if target:
        b['remount']=plan['remount']
        selected=m['template']
    if m['starting_deck']:
        original=load(work/'template_inventory.json')['slides']
        for pg,log in zip(plan['pages'],b['pages']):
            log['edit_reason']=pg.get('edit_reason')
            if pg.get('reuse'):
                prior=original[pg['reuse']-1]
                need(prior['slide_id']==log['slide_id'],'Slide lineage mismatch')
                log['prior']={k:prior[k] for k in ('slide','slide_id','layout','title','notes_sha256')}

    flags.extend(b.pop('frame_errors'))
    for req in plan.get('requirements',[]):
        if 'pdf_text' in req:
            need(text(req['pdf_text']) and req.get('pages'),'pdf_text requires a visible string and explicit target pages')
            for n in req['pages']:
                b['pages'][n-1].setdefault('required_pdf_text',[]).append(req['pdf_text'])
    g=mk_gold(plan,m,b)
    checks=quote_checks(work,m,g['evidence'])
    excerpt_checks(root,m,g['evidence'],checks)
    audit(plan,g,b)
    for key,state in checks.items():
        g['evidence'][key]['excerpt_check']=state
    for pg in g['pages']:
        for key in pg['refs']:
            if key in checks and checks[key]!='hit':
                ev=g['evidence'][key]
                b['static_issues'].append(f"Slide {pg['page']}: {key} excerpt {checks[key]} in {ev['source']} ({ev.get('page') or ev['loc']}); recheck original page and locator")
    save(out/'evidence_map.json',g)
    (out/'speaker.md').write_text(cues(g),encoding='utf-8')
    b.update(template_sha256=selected['sha256'],template_file=selected['file'],assembly_input_sha256=sha(src),structural_issues=flags,
             bindings={k:sha(out/k) for k in ['talk.pptx','speaker.md','deck_plan.json','evidence_map.json','input_manifest.json']},
             generated_at=now())
    save(out/'build_report.json',b)
    result(a.case,work,out,stage='build')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--case',default='/input/case.json',type=getpath); p.add_argument('--work',default='/app/work',type=getpath); p.add_argument('--out',default='/app/output',type=getpath)
    s=p.add_subparsers(dest='cmd',required=True)
    i=s.add_parser('prep'); i.add_argument('--template'); i.add_argument('--start'); i.add_argument('--source',action='append',default=[]); i.add_argument('--explicit-sources-only',action='store_true')
    i=s.add_parser('crop'); i.add_argument('--source',required=True); i.add_argument('--page',required=True,type=int); i.add_argument('--box',default='0,0,1,1'); i.add_argument('--name',required=True); i.add_argument('--dpi',type=int,default=220); i.add_argument('--ocr')
    i=s.add_parser('probe'); i.add_argument('--source',required=True); i.add_argument('--page',required=True,type=int); i.add_argument('--json',required=True,help='Relative output path in work')
    i=s.add_parser('build'); i.add_argument('--plan',type=getpath)
    for cmd in ('render','run'):
        i=s.add_parser(cmd)
        if cmd=='run': i.add_argument('--plan',type=getpath)
        i.add_argument('--cjk-fallback',action='store_true',help='Opt in to isolated Fontconfig using PyMuPDF CJK fallback for LibreOffice only'); i.add_argument('--soffice'); i.add_argument('--timeout',type=int,default=90); i.add_argument('--pdf'); i.add_argument('--renderer'); i.add_argument('--renderer-version'); i.add_argument('--trace'); i.add_argument('--deck-sha')
    i=s.add_parser('finish'); i.add_argument('--fields',type=getpath); i.add_argument('--review',type=getpath)
    a=p.parse_args(); work,out=a.work,a.out; root=a.case.parent
    need(work!=out and root not in (work,out) and work not in root.parents and out not in root.parents,'Use distinct work/output paths; do not overwrite input')
    work.mkdir(parents=True,exist_ok=True); out.mkdir(parents=True,exist_ok=True)
    try:
        if a.cmd=='run' and (out/'talk.pptx').is_file():
            # Keep the previous set live throughout a retry. A failure never
            # promotes a partial new set over a working version.
            import tempfile
            out=Path(tempfile.mkdtemp(dir=work,prefix='retry-'))
            print(f'New attempt in {out}; current output remains until successful build and render.',flush=True)
        if a.cmd=='prep': prep(a,root,work,out)
        elif a.cmd=='crop': print(crop(root,work,a))
        elif a.cmd=='probe':
            dst=contained(work,a.json); save(dst,probe(root,work,a.source,a.page)); print(f'Page geometry written to {a.json}')
        elif a.cmd in ('run','build'):
            a.plan=a.plan or work/'plan.json'
            build(a,root,work,out)
        elif a.cmd=='finish': result(a.case,work,out,a.fields,a.review)
        if a.cmd in ('run','render'):
            clean(out,RENDER_FILES)
            for name in ('check.md','review_draft.json'): (work/name).unlink(missing_ok=True)
            b=load(out/'build_report.json'); ii=load(work/'template_inventory.json')
            need(b['bindings']['talk.pptx']==sha(out/'talk.pptx'),'Editable artifact has changed; rebuild and rerender')
            if b.get('remount'): ii=load(work/'reference_template_inventory.json')
            r=preview(work,out,b,ii,a); result(a.case,work,out,stage='render')
            if r['status']!='rendered': return 1
            save(work/'review_draft.json',{'render_sha256':sha(out/'render_record.json'),'font_state':'unknown',
                 'font_substitutions':[],'font_observation':'', 'pages':[{'page':pg['page'],'state':'unreviewed','observation':'',
                 'resolutions':[{'issue':x,'observed':''} for x in pg['issues']+
                  [m for m in b.get('static_issues',[]) if m.startswith(f"Slide {pg['page']}: " )]]} for pg in r['pages']]})
            qa_sheet(work,out,b,r)
            if a.out!=out:
                # Refuse to lose a version with no structural errors.
                if b['structural_issues'] and (a.out/'build_report.json').is_file() and not load(a.out/'build_report.json')['structural_issues']:
                    print(f'Structural regression: old output retained. Inspect trial in {out}; fix and run again.')
                    return 1
                prev=Path(tempfile.mkdtemp(dir=work,prefix='previous-'))
                managed=BUILD_FILES+RENDER_FILES+['input_manifest.json','delivery.json','result.json']
                for name in managed:
                    if (a.out/name).exists(): shutil.move(str(a.out/name),prev/name)
                for name in managed:
                    if (out/name).exists(): shutil.move(str(out/name),a.out/name)
                print(f'Previous managed files archived in {prev}. Redo any custom fields, aliases and review.')
            print('Check work/check.md and actual output/previews. Use a copy of review_draft.json after inspection.')
        return 0
    except Exception as e:
        print(f'{a.cmd}: {e}',file=sys.stderr)
        if a.cmd not in ('crop','probe'):
            try: result(a.case,work,out,stage=a.cmd,error=f'{a.cmd}: {e}')
            except Exception:
                try: case=load(a.case)
                except Exception: case={}
                failed={'case_id':case.get('case_id'),'output_contract':case.get('output_contract'),
                        'status':'failed','stage':a.cmd,'completion_blockers':[str(e)]}
                missing=[k for k in required_paths(failed['output_contract']) if not find_field(failed,k)]
                failed['missing_contract_fields']=missing
                mark_unknown(failed,missing)
                save_result(out,failed)
        return 1


if __name__=='__main__':
    sys.exit(main())
