"""Searchable PDF map; surface disagreements, not verdicts, across the actual deck and its sources."""
import re
import unicodedata
from collections import defaultdict

import pymupdf as pdf

from core import check, require_file, sha, write


def pdf_blocks(page):
    for x,y,r,b,s,n,t,*_ in page.get_text('blocks'):
        if t == 0 and s.strip():
            rect = pdf.Rect(x,y,r,b) * page.rotation_matrix
            yield {'block':n,'xyxy':[round(z,1) for z in rect],'text':s.strip()}


def index(src, out):
    """Emit searchable text, displayed coordinates and a short navigation index; never ignore back matter."""
    out.mkdir(parents=True, exist_ok=True)
    summary = []
    refs = []
    with pdf.open(src) as doc, (out/'full.txt').open('w', encoding='utf-8') as f:
        check(not doc.needs_pass and len(doc), '请提供可读 PDF')
        for i,p in enumerate(doc,1):
            blocks = list(pdf_blocks(p))
            imgs = [[round(k,1) for k in (pdf.Rect(info['bbox']) * p.rotation_matrix)] for info in p.get_image_info()]
            f.write(f'\n=== PDF p.{i}  {p.rect.width:.1f} × {p.rect.height:.1f} pt ===\n')
            for row in blocks:
                f.write(f"p{i}b{row['block']} {row['xyxy']}\n{row['text']}\n")
            chars = sum(len(b['text']) for b in blocks)
            head = ' '.join(' '.join(b['text'] for b in blocks).split())[:68]
            labels = list(dict.fromkeys(m[0] for row in blocks for m in LABEL.finditer(' '.join(row['text'].split()))))
            summary.append({'page':i,'chars':chars,'image_boxes':imgs,'rotation':p.rotation,'labels_mentioned':labels,
                            'size_pt':[p.rect.width,p.rect.height]})
            if len(doc) <= 50 or i <= 6 or i > len(doc)-3:
                print(f"p{i} {chars}c {len(imgs)}img {head} {' '.join(labels[:6])}" + (' [检查图像/抽取]' if chars<80 else ''))
            else:
                refs.append(i)
    if refs:
        print(f'中间 {len(refs)} 页亦已提取；请查 index.json 和 full.txt')
    write(out/'index.json', {'file':src.name,'sha256':sha(src),'pages':summary})


LABEL = re.compile(r'(?<![a-z])(?P<kind>fig(?:ure)?|table|tbl|图|表)\.?\s*(?P<num>[sS]?\d+(?:[.\-]\d+)*)(?:\s*\((?P<parent>[A-Za-z])\)|(?P<panel>[a-zA-Z]?))(?![a-zA-Z])', re.I)
NUM = re.compile(r'(?<![\d.])[-+−]?\d+(?:[,.]\d+)*(?:[Ee][+-]?\d+)?(?:[ \u00a0]?[%‰])?')


# Keep attached SI-like units literal. Do not convert scales or infer missing units.
UNIT = re.compile(r'\s*(?:°[CF]|K|[kMGTμnmcp]?(?:Hz|Pa|V|W|J|mol|m|s|g|L|l)|eV|dB|min|rpm|ppm|wt%)(?![A-Za-zμ])')


def norm(s):
    return unicodedata.normalize('NFKC', s).replace('−','-').replace('\xad','')


def tokens(s):
    s = norm(s)
    hits = set()
    for m in LABEL.finditer(s):
        kind = 'Fig' if m['kind'].lower().startswith('f') or m['kind']=='图' else 'Table'
        hits.add(kind+' '+m['num'].upper()+(m['panel'] or m['parent'] or '').lower())
    remaining=LABEL.sub(' ', s)
    for m in NUM.finditer(remaining):
        number=''.join(m.group().split())
        hits.add(number)
        unit=UNIT.match(remaining,m.end())
        if unit:
            hits.add(number+' '+unit.group().strip())
    return hits


def compact(s):
    return ''.join(norm(s).split())


def sample(s, anchor, width=104):
    display=' '.join(norm(s).split())
    at=display.find(anchor) if anchor else 0
    start=max(0,at-30)
    return display[start:start+width]


def read_regions(file, page, store):
    k = (str(file),page)
    if k not in store:
        ext = file.suffix.lower()
        if ext=='.pdf' and page:
            with pdf.open(file) as doc:
                store[k] = list(pdf_blocks(doc[page-1]))
        elif ext in ('.md','.txt','.csv','.tsv','.json'):
            store[k] = [{'block':n,'text':s} for n,s in enumerate(file.read_text(encoding='utf-8-sig').splitlines(),1) if s.strip()]
        else:
            store[k] = []
    return store[k]


def page_probe(page, root, store, task_files):
    """Source matches are page-level leads. Do not treat a value found in the wrong row as support."""
    wanted = defaultdict(set)
    def include(role,value):
        for k in tokens(value):
            wanted[k].add(role)
    include('claim',page['claim'])
    include('notes',page['notes'])
    for obj in page['objects']:
        if obj.get('ph_type','') and obj['ph_type'].split()[0] in ('FOOTER','SLIDE_NUMBER','DATE','HEADER'):
            continue
        role = 'id:'+str(obj['id'])
        if obj['kind']=='picture':
            include(role+':alt', obj.get('alt') or '')
        include(role,obj.get('text',''))
        for r,row in enumerate(obj.get('cells',[])):
            for c,v in enumerate(row):
                include(f'{role}:r{r}c{c}',v)
        for z in obj.get('chart_cache',[]):
            for p in z['values']:
                include(f"{role}:cache:{z['series']}[{p['idx']}]",p['v'])
    leads = defaultdict(list)
    records = []
    alerts = []
    for i,ref in enumerate(page['sources']):
        src = require_file(root, ref['file'])
        regions = read_regions(src,ref.get('page'),store)
        quote = ref.get('quote')
        task = str(src) in task_files
        row = {'source_index':i,'extracted_regions':len(regions),'task_file':task}
        if quote:
            check(isinstance(quote,str) and compact(quote), 'quote 须为一段可回查的短原文')
            hits = [r for r in regions if compact(quote) in compact(r['text'])]
            row['anchor'] = [{k:v for k,v in b.items() if k!='text'} for b in hits[:5]]
            row['matches'] = len(hits)
            if len(hits)!=1:
                alerts.append({'code':'anchor_missing_or_ambiguous','object_id':'source:'+str(i),
                               'detail':f'{quote[:65]}: 在该页/文件独立文本块中匹配 {len(hits)} 块。核对页号、原文及图像。'})
        if not task:
            for b in regions:
                for tok in sorted(tokens(b['text']) & wanted.keys()):
                    if len(leads[tok])<4:
                        leads[tok].append({'source_index':i, 'block':b['block'], 'xyxy':b.get('xyxy'),
                                           'context':sample(b['text'], tok if tok[0] not in 'FT' else '')})
        records.append(row)
    misses = sorted(set(wanted) - leads.keys())
    if misses:
        alerts.append({'code':'verify_source_literals','object_id':'source', 'detail':'逐项查单位、转写、派生或原图；未在引用页/文本找到同形数字、单位组合或图表号：'+', '.join(misses)})
    return {'locators':records,'literal_trace':[{'token':t,'appears_in':sorted(wanted[t]),'leads':leads[t]} for t in sorted(wanted)],
            'unmatched':misses}, alerts


def link_facts(page, pins):
    """Bind a literal fragment to reopened objects, then back to source rows. Notes are not visible objects."""
    records = []
    for pin in pins:
        phrase,*indices = pin
        check(isinstance(phrase,str) and compact(phrase) and indices and all(type(k) is int and 0<=k<len(page['sources']) for k in indices),
              f'pins: 应为 [页上原话,0起始来源序号,…]，收到 {pin}')
        found = []
        for o in page['objects']:
            t = compact(o.get('text',''))
            if t and compact(phrase) in t:
                found.append({'id':o['id']})
            for r,row in enumerate(o.get('cells',[])):
                for c,v in enumerate(row):
                    if compact(phrase) in compact(v):
                        found.append({'id':o['id'],'row':r,'col':c})
        records.append({'phrase':phrase,'sources':indices,'hits':found,'also_in_notes':compact(phrase) in compact(page['notes'])})
    return records


def verify_pairs(page,pairs):
    """Named row × metric rather than an unordered bag of numbers; compare OOXML saved values."""
    records=[]
    for entry in pairs:
        check(isinstance(entry,list) and len(entry)==4,'pairs: [行名或系列名,列名或类别名,预期值字符串,来源序号]')
        row,col,want,idx=entry
        check(all(isinstance(s,str) and s.strip() for s in (row,col,want)) and type(idx) is int and 0<=idx<len(page['sources']), 'pairs: 检查行列、预期字符串或 0 起始来源序号')
        matches=[]
        for o in page['objects']:
            cells=o.get('cells')
            if cells:
                for i,r in enumerate(cells[1:],1):
                    if compact(r[0])==compact(row):
                        for j,c in enumerate(cells[0]):
                            if compact(c)==compact(col):
                                matches.append({'id':o['id'],'row':i,'col':j,'value':r[j]})
            for series in o.get('chart_cache',[]):
                if not any(compact(p['v'])==compact(row) for p in series['label']):
                    continue
                for cat in series['categories']:
                    if compact(cat['v'])==compact(col):
                        matches.extend({'id':o['id'],'series':series['series'],'idx':cat['idx'],'value':v['v']}
                                       for v in series['values'] if v['idx']==cat['idx'])
        confirmed=len(matches)==1 and compact(want)==compact(matches[0]['value'])
        records.append({'key':[row,col],'expected':want,'source':idx,'matches':matches,'same_literal':confirmed})
    return records
