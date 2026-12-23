"""Research flow 1.0. Small tidy tables; one independent record per row."""
import csv, hashlib, json, math, platform, sqlite3, statistics as st, sys
from pathlib import Path
from xml.sax.saxutils import escape


def query(db, sql, params=()):
    con = sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro', uri=True)
    try:
        con.execute('PRAGMA query_only=ON')
        c = con.execute(sql, params)
        keys = [i[0] for i in c.description]
        if len(keys) != len(set(keys)):
            raise ValueError('alias duplicate columns')
        return [dict(zip(keys, row)) for row in c]
    finally:
        con.close()


def read(path, sep=',', encoding='utf-8-sig'):
    with open(path, encoding=encoding, newline='') as f:
        rows = csv.reader(f, delimiter=sep, strict=True)
        names = next(rows, [])
        if not names or len(names)!=len(set(names)) or not all(k.strip() for k in names):
            raise ValueError('header')
        for i, row in enumerate(rows, 1):
            if len(row)!=len(names):
                raise ValueError(f'record {i}: width')
            yield i, dict(zip(names,row))


def write(path, fields, rows):
    with open(path,'w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)


def summarize(pairs):
    groups={}
    for key,x in pairs:
        if not math.isfinite(x): raise ValueError('nonfinite')
        groups.setdefault(key,[]).append(x)
    for k,x in sorted(groups.items()):
        yield dict(group=k,n=len(x),mean=st.mean(x),median=st.median(x),
                   sd=st.stdev(x) if len(x)>1 else None)


def render(stats, label, dest):
    # Shared coordinate transform across groups; dots, not truncated bars.
    height=100+36*len(stats); vals=[r['mean'] for r in stats]
    lo,hi=min(vals),max(vals); span=hi-lo
    if not math.isfinite(span): raise ValueError('rescale units')
    s=[f'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="{height}">',
       '<rect width="100%" height="100%" fill="white"/>',
       f'<text x="12" y="24">Mean: {escape(label)} (points only)</text>',
       f'<path d="M300 46H720" stroke="black"/>']
    for j in range(5 if span else 1):
        t=j/4 if span else .5
        s.append(f'<text x="{300+420*t}" y="65" text-anchor="middle">{lo+span*t:.6g}</text>')
    for j,r in enumerate(stats):
        y=96+36*j; x=300+420*((r['mean']-lo)/span if span else .5)
        s += [f'<text x="8" y="{y}">{escape(r["group"])}</text>',
              f'<circle cx="{x}" cy="{y-5}" r="5" fill="#00648d"/>',
              f'<text x="740" y="{y}">{r["mean"]:.6g} (n={r["n"]})</text>']
    dest.write_text('\n'.join(s+['</svg>']),encoding='utf8')


def run(src, group, value, dest, missing=('',)):
    p=Path(dest); p.mkdir(parents=True,exist_ok=False)
    stage='import'; data=[]; ledger=[]
    meta=dict(source=str(src),group=group,value=value,missing=list(missing),
              python=platform.python_version(),version='1.0',argv=sys.argv)
    try:
        raw=Path(src).read_bytes(); meta['sha256']=hashlib.sha256(raw).hexdigest()
        (p/'snapshot.csv').write_bytes(raw)
        stage='prepare'
        if group==value: raise ValueError('different columns required')
        for i,r in read(p/'snapshot.csv'):
            k,v=r[group],r[value]; action='keep'
            if k in missing or v in missing: action='exclude:missing'
            else:
                x=float(v)
                if not math.isfinite(x): raise ValueError(f'record {i}: nonfinite')
                data.append(dict(rid=i,group=k,value=x))
            ledger.append(dict(rid=i,raw_group=k,raw_value=v,action=action))
        write(p/'ledger.csv',['rid','raw_group','raw_value','action'],ledger)
        write(p/'clean.csv',['rid','group','value'],data)
        stage='summary'; stats=list(summarize((r['group'],r['value']) for r in data))
        if not stats: raise ValueError('no observations')
        write(p/'stats.csv',['group','n','mean','median','sd'],stats)
        stage='plot'; render(stats,value,p/'means.svg')
        stage='report'; lines=[f'# {value} by {group}',f'Included {len(data)} of {len(ledger)} records. Descriptive only. Sample SD undefined for n=1.']
        lines.extend(f"- {r['group']}: mean={r['mean']:.6g}; n={r['n']}" for r in stats)
        (p/'report.md').write_text('\n'.join(lines)+'\n\n![means](means.svg)\n',encoding='utf8')
        meta.update(stage='rendered',included=len(data),total=len(ledger))
    except Exception as e:
        meta.update(stage=stage,error=repr(e),records_processed=len(ledger)); raise
    finally:
        (p/'run.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf8')

if __name__=='__main__': run(*sys.argv[1:5])
