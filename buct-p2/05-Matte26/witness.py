"""Check one class of placements against literal source assignments, not the plan."""
import argparse
import base64
import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from press import NS, LINK, need, svg, read, load_part, local, anchor, sha


def mapping(source, field):
    if field is not None:
        rows = read(source)
        for k in field.split('/') if field else []:
            rows = rows[k]
        need(isinstance(rows, dict), 'need an original state-to-file object')
        pairs = list(rows.items())
    else:
        # Narrow grammar: a complete affirmative clause, not arbitrary prose.
        pairs = []
        for clause in re.split(r'[，,；;。\n]', source.read_text(encoding='utf8')):
            m = re.fullmatch(r'\s*([^\n<>:=]+?)\s+(?:用|使用|→|->|=>)\s+([^\s]+\.(?:png|svg))\s*',clause,re.I)
            if m:
                pairs.append(m.groups())
    need(pairs, 'no explicit bindings; review original wording')
    out = {}
    for label, name in pairs:
        need(isinstance(label,str) and label.strip()==label and label and label not in out,
             'ambiguous or empty source state: '+str(label))
        need(isinstance(name,str) and name and not Path(name).is_absolute(), 'expected relative source asset')
        out[label] = name
    return out


def part(root, name):
    path = (root/name).resolve()
    need(root.resolve() in path.parents, 'asset outside source folder')
    record = {'file':str(path)}
    box = load_part(record,root)
    return record, box


def same_art(group, record):
    # Compare real inline content; never identify a part from data-asset or map.json.
    if len(group)!=1:
        return False
    actual = group[0]
    if 'png64' in record:
        uri = actual.get(LINK+'href','')
        return (actual.tag==NS+'image' and not len(actual) and uri.startswith('data:image/png;base64,')
                and set(actual.attrib)=={'width','height',LINK+'href'}
                and base64.b64decode(uri.split(',',1)[1],validate=True)==base64.b64decode(record['png64']))
    art = ET.fromstring(record['svg'])
    art.tag = NS+'g'
    for key in ('width','height','viewBox','x','y','preserveAspectRatio','version'):
        art.attrib.pop(key,None)
    def tree(e, prefix=''):
        attrs = {}
        for k,v in e.items():
            if prefix:
                if k=='id':v=v.removeprefix(prefix)
                if k in ('href',LINK+'href'):v=v.replace('#'+prefix,'#',1)
                v=v.replace('url(#'+prefix,'url(#')
            attrs[k]=v
        text = lambda s:s if s and s.strip() else ''
        return (e.tag,attrs,text(e.text),[(tree(c,prefix),text(c.tail)) for c in e])
    ids=[e.get('id') for e in actual.iter() if e.get('id')]
    prefix=re.match(r'press\d+_',ids[0]) if ids else None
    return tree(art)==tree(actual,prefix[0] if prefix else '')


def placements(root, args):
    hits={}
    for n in root.iter(NS+'g'):
        if not n.get('id') or not args.nodes.fullmatch(n.get('id')):continue
        labels=[c for c in n if c.tag==NS+'text' and c.get('id') and args.labels.fullmatch(c.get('id',''))]
        need(len(labels)==1 and len(labels[0])==0,n.get('id')+': require one original plain label')
        label=labels[0]; value=(label.text or '').strip()
        slots=[c for c in n if c.get('id') and args.slots.fullmatch(c.get('id','')) and
               (not args.kind or c.tag==NS+args.kind)]
        need(slots,n.get('id')+': no source placements')
        for c in slots:
            need(c.get('id') and c is not label and anchor(c) is not None,'need an original shape ID and center')
            hits[c.get('id')]=(n,label,value,c)
    need(hits and len(hits)==args.count,'source placements: found '+str(len(hits))+', expected '+str(args.count))
    return hits


def chain(root):
    index={}; coords={}
    def add(e,parent,state):
        state=local(e.get('transform',''),state)
        need(e.get('display')!='none' and e.get('visibility') not in ('hidden','collapse') and
             float(e.get('opacity','1').rstrip('%'))>0,'hidden branch')
        if e.get('id'):
            index[e.get('id')]=(parent,e);coords[e]=state
        if 'data-slot' not in e.attrib:
            for child in e:add(child,e,state)
    add(root,None,(0.,0.,1.))
    return index,coords


def run(a):
    rules=mapping(a.task,a.field);base=a.assets or a.task.parent
    raw,_=svg(a.raw.read_bytes());hits=placements(raw,a);_,before=chain(raw)
    masters={v:part(base,v) for v in set(rules.values())}
    report={'task':sha(a.task.read_bytes()),'source':sha(a.raw.read_bytes()),'rules':rules,'selected':[],
            'scope':'selected original slots only; not visual, derived or full scientific approval'}
    if a.final:
        target,_=svg(a.final.read_bytes());index,after=chain(target)
        need(all(raw.get(k)==target.get(k) for k in ('width','height','viewBox')),'different canvas')
        report['final']=sha(a.final.read_bytes())
    errors=[]
    for sid,(node,label,state,src) in hits.items():
        need(state in rules,sid+': no exact rule for '+repr(state))
        asset=rules[state];rec,(x,y,w,h)=masters[asset];line=dict(node=node.get('id'),slot=sid,label=label.get('id'),
                       state=state,source_asset=asset,sha256=rec['sha256']);report['selected'].append(line)
        if not a.final:continue
        try:
            need(sid in index and label.get('id') in index,'missing original position or label')
            parent,g=index[sid];pn,t=index[label.get('id')]
            need(parent is pn and parent.get('id')==node.get('id'),'wrong parent')
            need(t.tag==NS+'text' and not len(t) and t.text==label.text and before[label]==after[t]
                 and all(t.get(k)==label.get(k) for k in ('x','y','dx','dy','text-anchor')),'label or position changed')
            need(g.tag==NS+'g' and g.get('data-slot') and set(g.attrib)<=
                 {'id','data-slot','data-asset','transform','fill','stroke'} and
                 g.get('fill')=='black' and g.get('stroke')=='none','unexpected slot wrapper')
            need(same_art(g,rec),'inline artwork differs from original; check binding or review derivative')
            if 'png64' in rec:need(float(g[0].get('width'))==w and float(g[0].get('height'))==h,'PNG geometry')
            def point(transform,u,v):
                tx,ty,k=transform
                return tx+k*u,ty+k*v
            need(math.dist(point(before[src],*anchor(src)),point(after[g],x+w/2,y+h/2))<1e-4,'slot center changed')
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            errors.append([sid,str(exc)])
    report['problems']=errors
    report['status']='mismatch' if errors else ('selected-originals-match' if a.final else 'source-only')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 2 if errors else 0


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('task',type=Path);cli.add_argument('raw',type=Path)
    cli.add_argument('--final',type=Path);cli.add_argument('--assets',type=Path);cli.add_argument('--field')
    for k in ('nodes','labels','slots'):cli.add_argument('--'+k,required=True,type=re.compile)
    cli.add_argument('--count',type=int,required=True)
    cli.add_argument('--kind',choices=['rect','image','circle','ellipse'])
    try:raise SystemExit(run(cli.parse_args()))
    except (ValueError,TypeError,AttributeError,KeyError,IndexError,OSError,ET.ParseError) as exc:cli.error(str(exc))
