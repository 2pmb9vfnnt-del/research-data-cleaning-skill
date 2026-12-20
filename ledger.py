"""Aggregate ledger 1.0 — no inferred types, no imputation."""
import csv, hashlib, io, json, re, sys
from collections import Counter, defaultdict
from decimal import Decimal, localcontext, Inexact
from pathlib import Path


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def unique(items):
    d = dict(items)
    require(len(d) == len(items), 'duplicate JSON key')
    return d


def loads(s):
    return json.loads(s, object_pairs_hook=unique)


def dump(x):
    return json.dumps(x, ensure_ascii=False, allow_nan=False, sort_keys=True)


def save(p, x):
    p.write_text(json.dumps(x, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)+'\n', encoding='utf8')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def number(s):
    require(isinstance(s, str) and len(s) <= 200 and re.fullmatch(
        r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', s), 'invalid decimal string')
    x = Decimal(s)
    require(abs(x.as_tuple().exponent) <= 500, 'unsupported exponent')
    return x


def table(data, encoding='utf-8-sig', sep=','):
    text = data.decode(encoding, errors='strict')
    require('\0' not in text and '\ufffd' not in text, 'NUL/replacement character: inspect encoding')
    rows = csv.reader(io.StringIO(text, newline=''), delimiter=sep, strict=True)
    h = next(rows, [])
    require(h and all(h) and len(set(h)) == len(h), 'empty/duplicate header')
    last = rows.line_num
    out = []
    for row in rows:
        require(len(row) == len(h), 'bad width at line '+str(rows.line_num))
        out.append(([last+1, rows.line_num], dict(zip(h, row))))
        last = rows.line_num
    return h, out


def validate(c, h):
    needed = {'source','basis','key','metric','value','unit','metrics','duplicates'}
    require(needed <= c.keys() <= needed | {'encoding','sep','trim','aliases','key_missing','archive'}, 'check plan keys')
    require(c['basis'] and c['source'] and c['metrics'], 'cite source and work order')
    require(c['duplicates'] in ('collapse_equal','hold','keep'), 'duplicates policy')
    k, m, v, u = c['key'], c['metric'], c['value'], c['unit']
    require(isinstance(k,list) and m in k and len(set(k+[v,u])) == len(k)+2, 'key must include metric, exclude value/unit')
    require(set(k+[v,u]) <= set(h) and not set(k)&{'audit_id','clean_value','clean_unit','qc'}, 'header/key mismatch')
    require(set(c.get('trim',[])) <= set(k+[v,u]) and set(c.get('aliases',{})) <= set(k), 'bad normalization field')
    require(set(h)-set(k+[v,u])==set(c.get('archive',[])), 'classify extra columns explicitly: key or archive')
    require(set(c.get('key_missing',{}))<=set(k), 'key_missing fields')
    for f,tokens in c.get('key_missing',{}).items():
        require(isinstance(tokens,list) and not set(tokens)&set(c.get('aliases',{}).get(f,{})), 'key missing/alias overlap')
    for name,r in c['metrics'].items():
        core = {'target','units','missing','basis'}
        require(core <= r.keys() <= core | {'repair','translate','min','max','outside'}, 'metric fields: '+name)
        require(name and r['basis'] and r['target'] and r['units'], 'missing rule basis/unit')
        for f in r['units'].values():
            require(number(f)>0, 'nonpositive factor')
        require(isinstance(r['target'],str) and isinstance(r['units'],dict), 'unit types')
        if r['target'] in r['units']: require(number(r['units'][r['target']])==1, 'target factor must be one')
        for a,b in r.get('translate',{}).items():
            require(len(a)==1 and a not in '0123456789+-.eE' and isinstance(b,str) and len(b)==1 and b in '0123456789+-.eE', 'translate only single noncanonical glyphs')
        for a,b in r.get('repair',{}).items():
            require(a.strip() and a not in r['missing'], 'ambiguous repair')
            number(b)
        require(isinstance(r['missing'],dict) and all(isinstance(t,str) and t for t in r['missing'].values()), 'missing types')
        if 'min' in r or 'max' in r:
            require(r.get('outside') in ('flag','invalid'), 'QC action missing')
            lo = number(r['min']) if 'min' in r else Decimal('-Infinity')
            hi = number(r['max']) if 'max' in r else Decimal('Infinity')
            require(lo<=hi,'QC bounds reversed')


def classify(i, lines, raw, c):
    k,m,v,u = c['key'], c['metric'], c['value'], c['unit']
    a = dict(id=str(i), lines=lines, raw=raw, events=[], review=[], value='', unit='', state='unresolved')
    def note(field, code, why, review=False):
        a['events'].append([field,code,why])
        if review:
            a['review'].append(code)
    row = dict(raw)
    for f in c.get('trim',[]):
        row[f] = row[f].strip()
        if row[f] != raw[f]: note(f,'trim',row[f])
    for f, mapping in c.get('aliases',{}).items():
        if row[f] in mapping:
            require(row[f].strip() and isinstance(mapping[row[f]],str), 'unsafe alias')
            row[f] = mapping[row[f]]
            note(f,'alias',row[f])
    a['key'] = [row[f] for f in k]
    a['metric'] = row[m]
    for f in k:
        if not row[f].strip() or row[f] in c.get('key_missing',{}).get(f,[]): note(f,'missing_key','cannot group',True)
    rule = c['metrics'].get(row[m])
    if not rule:
        note(m,'unknown_metric','no applicable rule',True)
        return a
    a['unit'] = rule['target']
    s,unit = row[v], row[u]
    factor = rule['units'].get(unit)
    if factor is None:
        note(u,'unknown_unit','no authorized factor',True)
    if s in rule['missing']:
        a['state']='missing'
        note(v,'missing',rule['missing'][s])
        return a
    if s in rule.get('repair',{}):
        s = rule['repair'][s]
        note(v,'repair',s)
    elif rule.get('translate'):
        mapped = s.translate(str.maketrans(rule['translate']))
        if mapped != s:
            s = mapped
            note(v,'translate',s)
    if s in rule['missing']:
        note(v,'sentinel_collision','normalized token resembles missing code',True)
        return a
    try:
        x = number(s)
    except (ValueError, ArithmeticError):
        note(v,'unparsed','not a supported decimal',True)
        return a
    if factor is None: return a
    with localcontext() as ctx:
        ctx.prec = 410
        ctx.traps[Inexact] = True
        y = x * number(factor)
    a['candidate'] = format(y,'f')
    if unit != a['unit'] or number(factor)!=1:
        note(u,'convert',unit+' × '+factor+' → '+a['unit'])
    if format(x,'f') != s: note(v,'format',format(x,'f'))
    a['state']='ok'
    if ('min' in rule and y<number(rule['min'])) or ('max' in rule and y>number(rule['max'])):
        a['state']=rule['outside']
        note(v,'outside',a['state'],a['state']=='flag')
    if a['state']!='invalid': a['value']=a['candidate']
    return a


def decide(records,c):
    groups = defaultdict(list)
    for a in records:
        a.update(group=a['id'], duplicate='single', route='emit')
        if 'missing_key' in a['review'] or 'unknown_metric' in a['review']:
            a.update(route='hold',duplicate='unkeyed')
        else: groups[tuple(a['key'])].append(a)
    for g in groups.values():
        if len(g)==1: continue
        signatures = {(a['state'],Decimal(a['value'])) for a in g if a['value']}
        equal = len(signatures)==1 and all(a['value'] for a in g)
        kind = 'equal' if equal else ('conflict' if len(signatures)>1 else 'incomplete')
        for j,a in enumerate(g):
            a.update(group=g[0]['id'],duplicate=kind)
            if c['duplicates']=='collapse_equal' and equal:
                if j: a['route']='merge'
            elif c['duplicates']!='keep': a['route']='hold'
            if a['route']=='hold' or not equal: a['review'].append('duplicate_'+kind)


def projected(a,c):
    return dict(zip(c['key'],a['key']),audit_id=a['id'],clean_value=a['value'],clean_unit=a['unit'],qc=a['state'])


def write_tables(out,c,records):
    with (out/'audit.jsonl').open('w',encoding='utf8') as log, (out/'clean.csv').open('w',encoding='utf8',newline='') as f:
        w = csv.DictWriter(f,c['key']+['audit_id','clean_value','clean_unit','qc'])
        w.writeheader()
        for a in records:
            log.write(dump(a)+'\n')
            if a['route']=='emit': w.writerow(projected(a,c))


def summarize(out,c,h):
    audit = [loads(s) for s in (out/'audit.jsonl').read_text(encoding='utf8').split('\n') if s]
    header,rows = table((out/'clean.csv').read_bytes())
    require(header==c['key']+['audit_id','clean_value','clean_unit','qc'],'clean header drift')
    clean = [r for _,r in rows]
    expected = [projected(a,c) for a in audit if a['route']=='emit']
    if clean!=expected:
        got = {r['audit_id']:r for r in clean}
        bad = [r['audit_id'] for r in expected if got.get(r['audit_id'])!=r]
        raise ValueError('clean/audit mismatch (also check order, extras); ids '+str(bad[:10]))
    buckets, final = defaultdict(list), defaultdict(list)
    for r in clean: final[r[c['metric']]].append(r)
    for a in audit: buckets[a['metric']].append(a)
    def stats(group,results):
        fields = {f:Counter() for f in h}
        affected = defaultdict(set)
        dup = {}
        for a in group:
            for f,code,_ in a['events']:
                fields[f][code]+=1
                affected[f].add(a['id'])
            if a['duplicate'] not in ('single','unkeyed'): dup[a['group']]=a['duplicate']
        n=len(group)
        miss=sum(a['state']=='missing' for a in group)
        blanks=sum(not r['clean_value'] for r in results)
        return dict(input=n, states=Counter(a['state'] for a in group), missing_fraction=[miss,n],
                    routes=Counter(a['route'] for a in group), duplicate_groups=Counter(dup.values()),
                    duplicate_members=sum(a['group'] in dup for a in group),
                    affected_rows=sum(bool(a['events']) or a['duplicate']!='single' for a in group),
                    review_ids=[a['id'] for a in group if a['review']],
                    fields={f:dict(events=fields[f],rows=len(affected[f]),raw_blank=sum(not a['raw'][f].strip() for a in group)) for f in h},
                    output=len(results), nonempty=len(results)-blanks, output_blank_fraction=[blanks,len(results)])
    totals=stats(audit,clean)
    return dict(status='empty' if not audit else ('review' if totals['review_ids'] else 'processed'),
                overall=totals, metrics={m:stats(buckets[m],final[m]) for m in set(buckets)|set(c['metrics'])})


def process(out,verify=False):
    data=(out/'source.bin').read_bytes()
    c=loads((out/'plan.json').read_bytes())
    h,rows=table(data,c.get('encoding','utf-8-sig'),c.get('sep',','))
    validate(c,h)
    audit=[classify(i,l,r,c) for i,(l,r) in enumerate(rows,1)]
    decide(audit,c)
    if verify:
        with (out/'audit.jsonl').open(encoding='utf8') as f:
            for a in audit:
                require(loads(next(f))==a,'audit drift id '+a['id'])
            require(not f.read(),'extra audit data')
    else: write_tables(out,c,audit)
    report=summarize(out,c,h)
    p=out/'quality.json'
    if verify: require(loads(p.read_bytes())==report,'quality drift: recompute report')
    else: save(p,report)
    return report['status']


def run(args):
    if len(args)==2 and args[0]=='check':
        out=Path(args[1]); status=process(out,True)
        log=loads((out/'run.json').read_bytes())
        require(log['status']==status,'status mismatch')
        for name in files:
            require(sha((out/name).read_bytes())==log['sha256'][name],'changed '+name)
        print('verified',status); return
    require(len(args)==3,'SOURCE PLAN NEW_DIR | check DIR')
    src,plan,out=map(Path,args)
    out.mkdir(parents=True,exist_ok=False)
    log=dict(version='1.0',python=sys.version,source=src.name,plan=plan.name,replay='python3 ledger.py source.bin plan.json NEW_DIR')
    try:
        for f in (src,plan): f.stat()
        for f,name in zip((src,plan,Path(__file__)),files[:3]): (out/name).write_bytes(f.read_bytes())
        log['status']=process(out)
        log['sha256']={name:sha((out/name).read_bytes()) for name in files}
    except Exception as e:
        log.update(status='missing_material' if isinstance(e,FileNotFoundError) and e.filename in (str(src),str(plan)) else 'failed',error=repr(e))
        raise
    finally: save(out/'run.json',log)
    print(log['status'])


files=['source.bin','plan.json','ledger.py','audit.jsonl','clean.csv','quality.json']
if __name__=='__main__':
    try: run(sys.argv[1:])
    except Exception as e:
        print(type(e).__name__,str(e),file=sys.stderr); sys.exit(1)
