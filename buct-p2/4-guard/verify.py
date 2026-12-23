"""Independent disk audit of flow.run's default projections. Python 3.9+."""
import csv, hashlib, json, math, sys
from decimal import Decimal as D
from pathlib import Path
from xml.etree import ElementTree as ET


def require(test,why):
    if not test: raise ValueError(why)


def audit(src,group,value,dest,missing=('',)):
    p=Path(dest); raw=Path(src).read_bytes()
    meta=json.loads((p/'run.json').read_text(encoding='utf8'))
    require(raw==(p/'snapshot.csv').read_bytes() and hashlib.sha256(raw).hexdigest()==meta['sha256'],'source drift')
    require([group,value,list(missing)]==[meta['group'],meta['value'],meta['missing']],'scope')
    def rows(path):
        with open(path,encoding='utf-8-sig',newline='') as f:
            r=csv.DictReader(f,strict=True); names=r.fieldnames
            require(names and len(set(names))==len(names),'header')
            out=list(r); require(all(None not in t and None not in t.values() for t in out),'shape'); return out
    source=rows(src); log=rows(p/'ledger.csv'); clean=rows(p/'clean.csv')
    require(len(log)==len(source)==meta['total'],'row balance')
    groups={}; n=0
    for i,(r,l) in enumerate(zip(source,log),1):
        k,v=r[group],r[value]; drop=k in missing or v in missing
        require(l==dict(rid=str(i),raw_group=k,raw_value=v,action='exclude:missing' if drop else 'keep'),f'ledger {i}')
        if drop: continue
        x=D(v); c=clean[n]; n+=1
        require(c['rid']==str(i) and c['group']==k and float(x)==float(c['value']),f'clean {i}')
        groups.setdefault(k,[]).append(x)
    require(n==len(clean)==meta['included'] and n>0,'denominator')
    stats=rows(p/'stats.csv'); report=(p/'report.md').read_text(encoding='utf8').splitlines()
    plot=ET.parse(p/'means.svg'); dots=plot.findall('.//{*}circle'); labels=plot.findall('.//{*}text')
    require(len(groups)==len(stats)==len(dots),'group count')
    require(report[1].startswith(f'Included {n} of {len(source)} records.'),'report denominator')
    means=[sum(xs)/len(xs) for k,xs in sorted(groups.items())]; lo=min(means); span=max(means)-lo
    for j,k in enumerate(sorted(groups)):
        xs=sorted(groups[k]); m=len(xs); r=stats[j]; a=means[j]
        require(r['group']==k and int(r['n'])==m,k+' n')
        metrics={'mean':a,'median':(xs[m//2]+xs[(m-1)//2])/2}
        if m>1: metrics['sd']=(sum((x-a)**2 for x in xs)/(m-1)).sqrt()
        else: require(r['sd']=='','singleton SD')
        for field,x in metrics.items():
            require(math.isclose(float(r[field]),float(x),rel_tol=1e-10,abs_tol=1e-12),k+' '+field)
        require(report[2+j]==f'- {k}: mean={float(a):.6g}; n={m}',k+' report')
        x=300+420*float((a-lo)/span) if span else 510
        require(abs(float(dots[j].get('cx'))-x)<0.01 and labels[-2*len(stats)+2*j].text==k,k+' plot')
    return dict(records=len(source),included=n,groups=len(groups),verified='default projection')

if __name__=='__main__': print(json.dumps(audit(*sys.argv[1:5])))
