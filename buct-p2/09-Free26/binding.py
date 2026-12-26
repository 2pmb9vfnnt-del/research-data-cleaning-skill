"""Join each read-back visual to a specific source, not a page-wide bag of refs."""
import json, re, tempfile, unicodedata
from hashlib import sha256
from pathlib import Path
import proof


def kind(shape):
    for attr,name in [('image','image'),('chart_xml_text','chart'),('table_cells','table')]:
        if attr in shape:
            return name
    # A linked or unsupported picture must not silently disappear from coverage.
    for prefix,name in [('PICTURE','image'),('LINKED_PICTURE','image'),('CHART','chart'),('TABLE','table')]:
        if shape.get('type','').startswith(prefix):
            return name


def payload(shape):
    if kind(shape)=='image':
        return shape.get('sha256')
    data=shape.get('table_cells',shape.get('chart_xml_text'))
    if data:
        return sha256(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def nonempty(t):
    return isinstance(t,str) and bool(t.strip())


# Explicit figure/table identifiers only, not a numeric fact extractor.
LABEL=re.compile(r'(图|表|(?<![a-z])(?:fig(?:ure)?|tab(?:le)?)\.?)\s*(s?\d+(?:[.-]\d+)*[a-z]?(?![a-z]))',re.I)


def labels(t,leading=False):
    text=unicodedata.normalize('NFKC',str(t)).lower().strip()
    return {('fig' if m[1]=='图' or m[1].startswith('f') else 'table',m[2])
            for m in LABEL.finditer(text) if not leading or m.start()==0}


def source_errors(sources):
    errors=[]; hashes={}
    for key,s in sources.items():
        prefix=f'source {key}: '; file=s['file']; p=s.get('page',0)
        if not all(nonempty(s.get(k)) for k in ('locator','supports')):
            errors.append(prefix+'missing locator/supports')
        if file not in hashes:
            hashes[file]=proof.sha(file) if Path(file).is_file() else None
        if not hashes[file] or s.get('sha256')!=hashes[file] or s.get('expected_sha256',hashes[file])!=hashes[file]:
            errors.append(prefix+'missing or changed source / SHA-256 mismatch'); continue
        if file.lower().endswith('.pdf'):
            try:
                if type(p) is not int or p<1 or p not in proof.texts(file):
                    errors.append(prefix+f'invalid physical PDF page {p}')
            except Exception as exc:
                errors.append(prefix+f'cannot verify PDF page: {exc}')
        elif type(p) is not int or p!=0:
            errors.append(prefix+'non-PDF page must be 0 (use slide for PPTX)')
        if s.get('quote') and s.get('quote_text_match') is not True:
            errors.append(prefix+'quote not confirmed on evidence page')
    return errors


def locator_errors(a,srcs):
    claimed=labels(a.get('locator','')); actual=set(); out=[]
    for s in srcs:
        ids=labels(s.get('locator','')); actual.update(ids)
        if claimed and not claimed.intersection(ids):
            out.append('locator not backed by this source identifier')
        if ids and s['file'].lower().endswith('.pdf'):
            try:
                pages=proof.texts(s['file']); page=s.get('page')
                here=pages.get(page,'')
                # A cross-reference in prose is not a caption on that page.
                starts={key for line in here.splitlines() for key in labels(line,True)}
                for key in ids.intersection(claimed or ids)-starts:
                    if starts and key not in labels(here) and not any(k[0]==key[0] and key[1][:-1]==k[1] and key[1][-1].isalpha() for k in starts):
                        out.append(f'{key} not found among extracted labels on evidence page')
                    elif any(key in labels(line,True) for j,t in pages.items() if j!=page for line in t.splitlines()):
                        out.append(f'{key} caption appears on another physical page')
            except Exception:
                out.append('cannot locate source page')
    if claimed-actual or (actual and not claimed):
        out.append('asset/source figure or table identifier mismatch')
    return out


def is_deck(s):
    return s['file'].lower().endswith(('.pptx','.potx'))


def source_object(s,cache):
    import office
    file=s['file']; n=s.get('slide'); oid=s.get('object')
    if type(n) is not int or type(oid) is not int:
        return None
    if file not in cache:
        cache[file]=office.scan(file)
    slides=cache[file]['slides']
    if 1<=n<=len(slides):
        matches=[x for x in slides[n-1]['shapes'] if x['id']==oid]
        if len(matches)==1:
            return matches[0]


def image_error(shape,media,s):
    digest=shape.get('sha256'); file=s['file']
    if len(media)>1:
        return 'multiple media operations for one final object; keep final input only'
    if media:
        m=media[0]
        if m.get('sha256')!=digest or m.get('receipt_error'):
            return 'media or receipt does not match embedded image'
        crop=m.get('crop')
        if crop is not None:
            if (not file.lower().endswith('.pdf') or crop.get('file')!=file or
                    crop.get('source_sha256')!=s.get('sha256') or crop.get('sha256')!=digest or
                    type(crop.get('page')) is not int or crop['page']!=s.get('page') or
                    crop.get('dpi')!=216 or not isinstance(crop.get('box'),list) or
                    ('box' in s and (not isinstance(s['box'],(tuple,list)) or crop['box']!=list(s['box'])))):
                return 'crop/source hash, physical page, box or DPI mismatch'
            try:
                # Never open the sidecar path. Re-extract from the bound plan source.
                with tempfile.TemporaryDirectory(dir='.') as tmp:
                    out=Path(tmp)/'verify.png'
                    proof.raster(file,crop['page'],out,*crop['box'],dpi=216)
                    if proof.sha(out)!=digest:
                        return 're-extracted crop bytes differ from embedded image'
                if 'inside' in s:
                    marks=s['inside']
                    if not isinstance(marks,(list,tuple)) or not marks or not all(nonempty(v) for v in marks):
                        return 'inside requires a list of literal labels from this crop'
                    x,y,r,b=crop['box']
                    lines=next(rows for i,_,rows,_ in proof.readpdf(file) if i==crop['page'])
                    kept=[proof.compact(t) for a,c,d,e,t in lines if a>=x and c>=y and d<=r and e<=b]
                    missing=[t for t in marks if proof.compact(t) not in kept]
                    if missing:
                        return 'source labels not wholly in crop as separate lines: '+str(missing)[:200]
            except Exception as exc:
                return 'crop verification failed: '+str(exc)[:150]
            return
    if is_deck(s):
        return  # checked by source_object for all three visual types
    if not digest or digest!=s.get('sha256'):
        return 'need matching original image bytes or verified PDF clip receipt'


def asset_errors(spec,page,refs,sources,records=None,cache=None):
    if cache is None:
        cache={}
    shapes=page['shapes']; visuals={s['id']:s for s in shapes if kind(s)}
    errors=[]; seen=set(); prefix=f"slide {page['slide']} asset "
    media=spec.get('media',[]); assets=spec.get('assets') or []
    if not isinstance(assets,(list,tuple)):
        return [prefix+'expected a list']
    for m in media:
        obj=visuals.get(m.get('object'),{})
        target=m.get('target')
        if (kind(obj)!='image' or m['slide']!=page['slide'] or m.get('sha256')!=obj.get('sha256') or
                (not isinstance(target,(list,tuple)) and target not in (obj.get('slot'),obj.get('id')))):
            errors.append(prefix+'media target/content mismatch')
    # Two different panels can share PDF digest AND page. A valid receipt
    # alone does not say which of them was intended at this target.
    origins=[(m['crop']['source_sha256'],m['crop']['page']) for m in media if 'crop' in m]
    for i,a in enumerate(assets,1):
        name=prefix+str(i)+': '
        if not isinstance(a,dict) or ('slot' in a)==('object' in a):
            errors.append(name+'specify exactly one slot or object'); continue
        slot=a.get('slot'); oid=a.get('object')
        match=[x for x in shapes if (nonempty(slot) and x.get('slot')==slot) or (type(oid) is int and x['id']==oid)]
        if len(match)!=1 or not kind(match[0]):
            errors.append(name+'target must be a unique picture, native table or chart'); continue
        obj=match[0]; oid=obj['id']; typ=kind(obj); digest=payload(obj)
        if oid in seen:
            errors.append(name+f'duplicate visual ID {oid}')
        seen.add(oid)
        if not digest or a.get('kind',typ)!=typ or a.get('sha256',digest)!=digest:
            errors.append(name+'object type or payload SHA-256 mismatch')
        modes=('original','schematic') if typ=='image' else ('redraw',)
        if a.get('mode') not in modes or not nonempty(a.get('locator')):
            errors.append(name+f'wrong mode or missing locator for {typ}')
        keys=a['ref'].split() if nonempty(a.get('ref')) else []
        if not keys or len(set(keys))!=len(keys) or any(k not in refs or k not in sources for k in keys):
            errors.append(name+'ref must bind to listed page sources'); continue
        srcs=[sources[k] for k in keys]
        if any(not s.get('sha256') for s in srcs):
            errors.append(name+'source missing digest'); continue
        for field,key in [('source_sha256','sha256'),('source_page','page')]:
            if field in a and (len(srcs)!=1 or a[field]!=srcs[0].get(key)):
                errors.append(name+field+' conflicts with cited source')
        errors.extend(name+x for x in locator_errors(a,srcs))
        for s in srcs:
            if is_deck(s):
                try:
                    original=source_object(s,cache)
                    if not original or kind(original)!=typ or payload(original)!=digest:
                        errors.append(name+'source slide/object type or payload mismatch')
                except Exception as exc:
                    errors.append(name+'cannot verify source object: '+str(exc)[:150])
        if any(s.get('payload_sha256',digest)!=digest for s in srcs):
            errors.append(name+'source payload SHA-256 mismatch')
        if records is not None:
            records.append(dict(object=oid,kind=typ,sha256=digest,sources=[dict(ref=k,sha256=sources[k]['sha256'],
                page=sources[k].get('page',0),locator=sources[k].get('locator')) for k in keys]))
        if typ=='image':
            if len(srcs)!=1:
                errors.append(name+'cite exactly one image origin; put context in page refs'); continue
            src=srcs[0]
            if origins.count((src['sha256'],src.get('page')))>1 and not (src.get('payload_sha256') or src.get('box')):
                errors.append(name+'multiple crops of one PDF page: pin source box or payload_sha256')
            why=image_error(obj,[m for m in media if m.get('object')==oid],src)
            if why:
                errors.append(name+why)
        elif sum(kind(x)!='image' for x in visuals.values())>1 and not any(s.get('payload_sha256') or is_deck(s) for s in srcs):
            errors.append(name+'multiple native visuals: pin each source payload_sha256 to reviewed cells/chart cache')
    for oid in sorted(visuals.keys()-seen):
        errors.append(prefix+f'missing {kind(visuals[oid])} ID {oid}')
    return errors
