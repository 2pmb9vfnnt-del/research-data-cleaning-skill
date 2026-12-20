"""Atomic checkpoint for a runtime-specific, agent-authored JSON result."""
import json, os, sys, tempfile
from pathlib import Path


def obj(pairs):
    d = dict(pairs)
    if len(d)!=len(pairs): raise ValueError('duplicate key')
    return d


def read(path):
    return json.loads(Path(path).read_bytes(),object_pairs_hook=obj)


def names(contract):
    if isinstance(contract,dict):
        if isinstance(contract.get('properties'),dict):
            return list(contract['properties'])+contract.get('required',[])
        if set(contract)=={'required'}: return contract['required']
        return list(contract)
    return contract


def publish(case,draft,out,fields=None):
    c,d=read(case),read(draft)
    want=read(fields) if fields else names(c['output_contract'])
    if not isinstance(want,list) or not all(isinstance(k,str) and k for k in want):
        raise ValueError('map actual contract to explicit field list first')
    if 'case_id' not in d or json.dumps(d['case_id'])!=json.dumps(c['case_id']):
        raise ValueError('case_id mismatch')
    missing=set(want)-d.keys()
    if missing: raise ValueError('missing fields: '+str(sorted(missing)))
    payload=json.dumps(d,ensure_ascii=False,allow_nan=False,indent=2)+'\n'
    root=Path(out); root.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=root,delete=False) as f:
        f.write(payload)
    os.replace(f.name,root/'result.json')
    print('published; checked top-level presence only:',sorted(set(want)))


if __name__=='__main__': publish(*sys.argv[1:])
