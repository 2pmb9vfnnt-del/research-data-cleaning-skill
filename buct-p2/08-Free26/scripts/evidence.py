"""Short input form, literal checks at claim scope and oral cue export.
No semantic equivalence, direction, unit conversion or attribution is inferred.
"""
import re
import unicodedata
from core import contained, need, text


def ids(s):
    return s.split() if isinstance(s,str) else s


def expand(plan):
    for key,ev in plan['evidence'].items():
        if isinstance(ev,list):
            names=['source','page','loc','quote','kind','ownership','status','review']
            need(len(ev)==len(names), f'{key} expects {names}')
            plan['evidence'][key]={k:v for k,v in zip(names,ev) if k!='page' or v is not None}
    for item in plan.get('requirements',[]):
        if 'e' in item: item['e']=ids(item['e'])
    for i,p in enumerate(plan['pages'],1):
        for attr in ('title','notes'):
            k=attr+'_e'
            if isinstance(p.get(attr),list):
                need(k not in p and len(p[attr])==2, f'Slide {i}: use [{attr},refs] OR {attr} and {k}')
                p[attr],p[k]=p[attr]
            p[k]=ids(p.get(k))
        for j,b in enumerate(p.get('body',[])):
            if isinstance(b,list):
                need(len(b)==2, f'Slide {i} body: expected [text,refs]')
                p['body'][j]=dict(text=b[0],e=ids(b[1]))
            else: b['e']=ids(b['e'])
        for it in p.get('keep',{}).values():
            if 'e' in it: it['e']=ids(it['e'])
        for v in p.get('visuals',[]):
            v['e']=ids(v['e'])
            if 'row_e' in v: v['row_e']=[ids(x) for x in v['row_e']]
            if 'from_rows' in v: row_cells(v,plan['evidence'])
        if 'source_strip' in plan and 'source_strip' not in p and not p.get('preserve'):
            p['source_strip']=plan['source_strip']
    return plan


def compact(s):
    return ''.join(unicodedata.normalize('NFC',s).split())


def excerpt_checks(root, manifest, ledger, checks):
    sources={s['file']:s for s in manifest['sources']}
    texts={}
    for k,ev in ledger.items():
        name=ev['source']; src=sources[name]
        if ev['status']!='verified' or src['type']!='other': continue
        path=contained(root,name)
        if path.suffix.lower() not in ('.md','.txt','.tsv','.csv','.json','.tex'): continue
        if name not in texts:
            try: texts[name]=compact(path.read_text(encoding='utf-8-sig')) if path.stat().st_size<=12_000_000 else ''
            except (OSError,UnicodeError): texts[name]=''
        s=texts[name]
        checks[k]=('hit' if compact(ev['quote']) in s else 'not_found') if s else 'unavailable'


# A number is not supported by a filename, locator, or by another bullet.
# Exclude figure numbers from the numeric channel; match those separately.
CALL=re.compile(r'(?<![a-zA-Z])(?P<kind>fig(?:ure)?\.?|图|tab(?:le)?\.?|表|eq(?:uation)?\.?|式)\s*[（(]?\s*(?P<id>S?\d+(?:[.-]\d+)*)(?:\s*[（(]?(?P<panel>[a-z])(?![a-z]))?',re.I)
NUMBER=re.compile(r'(?<![A-Za-z_\d.])(?P<value>[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)\s*(?P<unit>[%‰℃]|°\s*C|(?:[kmunµμM]?g/(?:[kmunµμ]?L|mL|kg)|[nµμmkM]?mol/L|[kMG]?Hz|[mμµn]?s|min|h|[nmµμck]?m|[nmkµμ]?g|[nmµμ]?L|[kM]?Pa|dB|K|mV|V)(?![a-zA-Z/]))?')


def tokens(s):
    calls=set()
    def call(m):
        t=m['kind'].lower()
        typ='Fig' if t.startswith(('f','图')) else 'Table' if t.startswith(('t','表')) else 'Eq'
        calls.add((typ,m['id'].upper(),(m['panel'] or '').lower()))
        return ' '
    other=CALL.sub(call,s)
    values=set()
    for m in NUMBER.finditer(other):
        u=compact(m['unit'] or '').replace('℃','°C').replace('µ','μ')
        values.add((m['value'].replace('−','-'),u))
    return calls, values


def table_unit(ledger,refs,n,u):
    """Allow same-table caption/header + unitless cell, marked as indirect.
    Never relax a cell with an explicit different unit. Not a column proof."""
    def tables(ev):
        return {(ev['source'],ev.get('page'),no) for t,no,_ in tokens(ev['loc']+' '+ev['quote'])[0] if t=='Table'}
    for x in refs:
        row=ledger[x]
        if (n,'') not in tokens(row['quote'])[1]: continue
        for y in refs:
            head=ledger[y]
            if tables(row)&tables(head) and re.search(r'[（(]\s*'+re.escape(u)+r'\s*[）)]',head['quote']):
                return {'value':n,'unit':u,'row':x,'context':y}


def claims(page):
    yield 'title',page['title'],page['title_e']
    for i,b in enumerate(page.get('body',[]),1): yield f'body {i}',b['text'],b['e']
    for attr in ('notes','qa','transition','caveat'):
        if page.get(attr): yield attr,page[attr],page['notes_e']
    for i,v in enumerate(page.get('visuals',[]),1):
        yield f'caption {i}',v['caption'],v['e']
        if 'cells' in v:
            if 'unit' in v: yield f'axis {i}',v['unit'],v['row_e'][0]
            for j,(cells,refs) in enumerate(zip(v['cells'],v['row_e']),1):
                yield f'visual {i} row {j}',' | '.join(cells),refs


def audit(plan,g,b):
    ledger=g['evidence']
    for page,entry,log in zip(plan['pages'],g['pages'],b['pages']):
        entry.update(bindings=[],fact_checks=[],edit_reason=page.get('edit_reason'),layout_part=log['layout_part'],
                     master_part=log['master_part'],slide_id=log['slide_id'])
        for o in log['objects']:
            entry['bindings'].append({k:o[k] for k in ('kind','shape','role','placeholder_idx','slot_placeholder') if k in o})
        def warn(msg): b['static_issues'].append(f"Slide {entry['page']}: {msg}")
        for vi,v in enumerate(page.get('visuals',[]),1):
            if 'cells' in v: column_check(v,page,entry['visuals'][vi-1],warn)
        for channel,st,refs in claims(page):
            if not channel.startswith('visual '):
                for concern in (role_warning(ledger,refs,st),arrow_warning(entry,refs,st)):
                    if concern: warn(f'{channel}: check {concern} ({",".join(refs)})')
            found,vals=tokens(st)
            quote='\n'.join(ledger[x]['quote'] for x in refs)
            valid,_=tokens(quote+'\n'+'\n'.join(ledger[x]['loc'] for x in refs))
            _,numbers=tokens(quote)
            unmatched=[]; contextual=[]
            for kind,n,panel in sorted(found):
                if not any(t==kind and a==n and (not panel or panel==p) for t,a,p in valid):
                    unmatched.append(kind+' '+n+panel)
            for n,u in sorted(vals):
                if not any(n==v and (not u or u==unit) for v,unit in numbers):
                    link=table_unit(ledger,refs,n,u) if u else None
                    if link: contextual.append(link)
                    else: unmatched.append(n+u)
            entry['fact_checks'].append(dict(channel=channel,e=refs,text=st,
                    table_context=contextual,numeric_tokens=sorted(n+u for n,u in vals),callouts=sorted(t+' '+n+p for t,n,p in found),unmatched=unmatched))
            if unmatched: warn(f"{channel}: {', '.join(unmatched)} not anchored in {','.join(refs)}; verify literal, unit or figure/panel")
        for vi,v in enumerate(page.get('visuals',[]),1):
            if v['kind']=='image':
                obj=entry['visuals'][vi-1]
                sample=obj['provenance'].get('label_probe') or {}
                label=v.get('crop_text')
                if label:
                    need(text(label),'crop_text should be a literal printed inside this crop')
                    if compact(label) not in compact(sample.get('interior','')):
                        warn(f'visual {vi}: label {label!r} not found fully within crop; check panel, OCR or crop edges')
                obj['internal_editability']='raster, separate picture only'
            if 'cells' not in v: continue
            for j,(cells,refs) in enumerate(zip(v['cells'],v['row_e']),1):
                if len(refs)!=1: continue
                anchor=ledger[refs[0]]['quote'].strip().strip('|')
                if len(anchor.splitlines())!=1: continue
                cols=[a.strip() for a in re.split('[|\t]',anchor)]
                if len(cols)==len(cells) and cols!=cells:
                    changed=[i for i,(x,y) in enumerate(zip(cols,cells),1) if x!=y]
                    warn(f'visual {vi} row {j}: columns {changed} differ from literal {refs[0]}; check group/header, order, uncertainty and units')
        if not log.get('preservation'):
            # Coarse oral workload cue only, independent of the technical notes footer.
            narration=page['notes']+' '+page.get('transition','')
            tokens_spoken=len(re.findall(r'[\u3400-\u9fff]',narration))+2*len(re.findall(r'[A-Za-z0-9]+',narration))
            entry['speaking_load_proxy']=round(tokens_spoken/page['seconds'],2)
            if tokens_spoken>6*page['seconds']: warn('dense spoken cue; rehearse timing or move secondary detail to Q&A')


def cues(g):
    out=[f"# {g['case_id']} · {g['audience']} · {g['planned_duration_sec']} s (plan)"]
    elapsed=0
    for pg in g['pages']:
        end=elapsed+pg['planned_seconds']
        out.extend(['',f"## {pg['page']}. {pg['title']}  ({elapsed}–{end} s · {pg['role']})",''])
        elapsed=end
        for item in pg['claims']: out.append('- '+item['text']+'  ['+', '.join(item['e'])+']')
        for item in pg['visuals']: out.append('- '+item['caption']+'  ['+', '.join(item['e'])+']')
        for k in ('notes','evidence_caveat','transition','qa'):
            if pg[k]: out.extend(['',f'**{k}**  '+pg[k]])
        out.append('')
        for ref in pg['refs']:
            e=g['evidence'][ref]; page=' p.'+str(e['page']) if e.get('page') else ''
            out.append(f"- {ref} · {e['source']}{page} · {e['loc']} · {e['kind']}/{e['ownership']}/{e['status']}")
    return '\n'.join(out)+'\n'


def row_cells(v,ledger):
    sep=v['from_rows']
    need(sep in ('|','\t',',') and 'cells' not in v, 'from_rows wants |, comma or tab and replaces cells')
    rows=[]
    for keys in v['row_e']:
        need(len(keys)==1 and keys[0] in ledger,'from_rows requires one precise evidence ID per row')
        ev=ledger[keys[0]]; anchor=ev['quote'].strip()
        need(len(anchor.splitlines())==1 and ev['status']=='verified','from_rows requires a verified single line per ID')
        if sep=='|': anchor=anchor.strip('|')
        if sep==',':
            import csv
            row=next(csv.reader([anchor],strict=True))
        else: row=anchor.split(sep)
        rows.append([s.strip() for s in row])
    v['cells']=rows
    del v['from_rows']  # deck_plan.json is executable in expanded form


def column_check(v,page,record,warn):
    """Read only paired columns; never infer a scientific finding or significance."""
    from decimal import Decimal
    headers=v['cells'][0][1:]
    pair=v.get('compare_columns')
    if pair is None:
        if headers not in (['Before','After'],['前','后'],['校准前','校准后'],['干预前','干预后']): return
        pair=headers
    need(isinstance(pair,list) and len(pair)==2 and pair[0]!=pair[1] and all(headers.count(k)==1 for k in pair),
         'compare_columns: provide two distinct unambiguous header labels in reference, comparison order')
    cols=[headers.index(k)+1 for k in pair]
    pairs=[]
    for row in v['cells'][1:]:
        x,y=[row[i] for i in cols]
        if not all(re.fullmatch(r'[+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+\-]?\d+)?',s) for s in (x,y)):
            record['pair_probe']={'columns':pair,'state':'non-plain cell, not compared'}
            return
        a,b=[Decimal(s.replace('−','-')) for s in (x,y)]
        pairs.append({'row':row[0],'reference':x,'comparison':y,'direction':'up' if b>a else 'down' if b<a else 'equal'})
    observed={p['direction'] for p in pairs}
    title=page['title']
    pattern={'up':r'上升|增加|升高|提高|增长|\b(?:increase[ds]?|higher|rose|rises?)\b',
             'down':r'下降|降低|减少|减小|更低|\b(?:decrease[ds]?|lower|fell|falls?)\b'}
    words=[k for k,q in pattern.items() if re.search(q,title,re.I)]
    record['pair_probe']={'columns':pair,'rows':pairs,'title_cues':words,'state':'descriptive only; check comparator, negation, uncertainty and semantics'}
    if len(words)==1 and words[0] not in observed:
        warn(f'Title direction cue {words[0]} vs {pair} ({sorted(observed)}); confirm measure, order and wording')


def role_warning(ledger,refs,s):
    """Conservative prompt for possible changes of evidence class, not an entailment test."""
    kinds={ledger[x]['kind'] for x in refs}
    owners={ledger[x]['ownership'] for x in refs}
    flags=[]
    if kinds and kinds<={'simulation','schematic','theory'}:
        flags.append((r'实测|实验数据|实验验证|观测数据|\b(?:measured|experimental data|empirically verified|observed data)\b','measurement vs model/schematic'))
    if owners=={'other'}:
        flags.append((r'本文|本研究|我们(?:发现|测得|观测)|\b(?:we found|our (?:measurements|data|study|results))\b','this work vs cited work'))
    for pattern,msg in flags:
        for hit in re.finditer(pattern,s,re.I):
            lead=s[max(0,hit.start()-24):hit.start()]
            if not re.search(r'(?:非|未|不|无|并非|而非|缺少)[^。；，,]{0,7}$|\b(?:not|no|without|rather than|unlike)\b[^.,;]{0,14}$',lead,re.I): return msg


def arrow_warning(entry,refs,st):
    """Look for a unique directed pair, not just membership in a bag of numbers."""
    if not re.search(r'→|->|⇒',st): return
    def canonical(x):return x.replace('−','-')
    for v in entry['visuals']:
        probe=v.get('pair_probe',{})
        for pair,keys in zip(probe.get('rows',[]),v.get('row_e',[])[1:]):
            if not set(refs).intersection(keys): continue
            x,y=map(canonical,(pair['reference'],pair['comparison']))
            if x==y: continue
            # Allow one simple intervening unit, not arbitrary intervening text.
            exp=r'(?<![\d.\-+])'+re.escape(y)+r'\s*(?:[a-zA-Z%μµ℃]{1,6}\s*)?(?:→|->|⇒)\s*'+re.escape(x)+r'(?!\d|\.\d)'
            if re.search(exp,canonical(st)):
                return f"pair {pair['row']} reversed vs {probe['columns']}; confirm comparator direction"
