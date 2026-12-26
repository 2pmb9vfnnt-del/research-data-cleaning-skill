"""Read-only companion to press.py. Check common contracts, not scientific meaning."""
import argparse
from pathlib import Path
from press import need, read


def typed(value,kind):
    if isinstance(kind,list):
        return any(typed(value,k) for k in kind)
    types={'array':(list,), 'object':(dict,), 'number':(int,float), 'integer':(int,),
           'string':(str,), 'boolean':(bool,), 'null':(type(None),)}
    return kind not in types or type(value) in types[kind]


def schema(v,s,path):
    if not isinstance(s,dict):return
    need(typed(v,s.get('type')),path+': wrong type')
    if 'enum' in s:need(v in s['enum'],path+': enum')
    if isinstance(v,dict):
        for k in s.get('required',[]):need(k in v,path+': missing '+k)
        props=s.get('properties',{})
        if s.get('additionalProperties') is False:
            need(set(v)<=set(props),path+': extra field')
        for k in v.keys() & props.keys():schema(v[k],props[k],path+'.'+k)
    if isinstance(v,list):
        need(s.get('minItems',0)<=len(v)<=s.get('maxItems',len(v)),path+': item count')
        for j,x in enumerate(v):schema(x,s.get('items'),f'{path}[{j}]')


def select(value,path):
    if not path:
        yield value
    elif path[0]=='*':
        need(isinstance(value,list) and value,'expected non-empty array')
        for row in value:yield from select(row,path[1:])
    else:
        need(isinstance(value,dict) and path[0] in value,'missing '+path[0])
        yield from select(value[path[0]],path[1:])


def audit(case,out,fields,paths,exact):
    res=read(out/'result.json')
    need(type(res['case_id']) is type(case['case_id']) and res['case_id']==case['case_id'],'case_id mismatch')
    contract=case['output_contract']
    if isinstance(contract,dict) and isinstance(contract.get('properties'),dict):schema(res,contract,'$')
    groups=[contract] if isinstance(contract,list) else []
    if isinstance(contract,dict):
        groups=[contract.get(k) for k in ('required','required_fields','fields')]
    for group in groups:
        if isinstance(group,(dict,list)):
            for k in group:
                if isinstance(k,dict):
                    if k.get('required') is False:continue
                    k=k.get('name',k.get('field'))
                if isinstance(k,str):need(k in res,'missing '+k)
    for key in fields:
        need(all(v is not None for v in select(res,key.split('.'))),'unfilled '+key)
    referenced={'result.json'}
    for key in paths:
        for name in select(res,key.split('.')):
            need(isinstance(name,str) and name.strip(),'expected path: '+key)
            p=(out/name).resolve()
            need(out.resolve() in p.parents and p.is_file() and p.stat().st_size>0,'missing or outside output: '+name)
            referenced.add(p.relative_to(out.resolve()).as_posix())
    if exact:
        names={p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()}
        need(names==referenced,'unlisted or stale files: '+str(sorted(names ^ referenced)))
    print('checked identity, common required keys and specified paths only;',len(referenced)-1,'referenced files')


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('case',type=Path);ap.add_argument('out',type=Path)
    ap.add_argument('--fields',nargs='+',default=[]);ap.add_argument('--files',nargs='+',default=[])
    ap.add_argument('--exact',action='store_true')
    a=ap.parse_args()
    try:audit(read(a.case),a.out,a.fields,a.files,a.exact)
    except (OSError,KeyError,ValueError,TypeError) as exc:ap.error(str(exc))
