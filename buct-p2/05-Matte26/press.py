"""Register: assemble annotated, static SVGs from one edition. Python 3.9+ stdlib."""
import argparse
import base64
import hashlib
import json
import math
import re
import struct
import tempfile
import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

NS = '{http://www.w3.org/2000/svg}'
LINK = '{http://www.w3.org/1999/xlink}'
ET.register_namespace('', NS[1:-1])
ET.register_namespace('xlink', LINK[1:-1])
LENGTH = {'stroke-width', 'font-size', 'letter-spacing', 'rx', 'ry'}
PAINT = {'fill', 'stroke', 'font-family', 'font-weight', 'font-style',
         'stroke-linecap', 'stroke-linejoin', 'stroke-dasharray'} | LENGTH


def need(ok, why):
    if not ok:
        raise ValueError(why)


def unique(pairs):
    d = dict(pairs)
    need(len(d) == len(pairs), 'duplicate JSON key')
    return d


def read(p):
    return json.loads(p.read_text(encoding='utf8'), object_pairs_hook=unique)


def encode(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pos(n):
    need(math.isfinite(n) and n > 0, 'expected positive length')
    return n


def fmt(n):
    return f'{n:.10g}'


def svg(data):
    # Input here is a prepared work copy, not arbitrary web SVG.
    text = data.decode('utf8')
    need(not re.search(r'<!DOCTYPE|<\?xml-stylesheet', text, re.I), 'flatten SVG first')
    root = ET.fromstring(text)
    need(root.tag == NS+'svg', 'use SVG namespace')
    ids = set()
    for e in root.iter():
        tag = e.tag.split('}')[-1]
        need(tag not in ('script','foreignObject','style','animate','set','animateTransform')
             and 'style' not in e.attrib, 'use static presentation attributes, not CSS')
        if 'id' in e.attrib:
            need(e.get('id') not in ids, 'duplicate SVG id')
            ids.add(e.get('id'))
        for k,v in e.items():
            need(not k.lower().startswith('on'), 'event attribute')
            if k in ('href', LINK+'href'):
                need(v.startswith(('#','data:image/png;base64,','data:image/jpeg;base64,')), 'external link')
            need(not re.search(r'url\((?!#)', v, re.I), 'use url(#id) only')
    x,y,w,h = map(float, root.attrib['viewBox'].replace(',', ' ').split())
    return root, (x,y,pos(w),pos(h))


def load_part(p, folder):
    if folder is not None:
        data = (folder / p.pop('file')).read_bytes()
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            p['png64'] = base64.b64encode(data).decode()
        else:
            p['svg'] = data.decode('utf8')
        need(p.get('sha256',sha(data))==sha(data), 'unexpected component bytes')
        p['sha256'] = sha(data)
    need(('svg' in p) != ('png64' in p), 'exactly one component source')
    if 'svg' in p:
        data = p['svg'].encode()
        tree, box = svg(data)
        need('transform' not in tree.attrib, 'flatten component root transform')
    else:
        data = base64.b64decode(p['png64'], validate=True)
        need(data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR', 'expected PNG')
        need(len(data)>44 and data[-12:]==bytes.fromhex('0000000049454e44ae426082'), 'missing PNG end')
        w,h = struct.unpack('>II', data[16:24])
        box = 0,0,pos(w),pos(h)
    need(sha(data) == p['sha256'], 'component digest mismatch')
    return box


def mount(parent, p, prefix):
    if 'png64' in p:
        _,_,w,h = p['box']
        ET.SubElement(parent, NS+'image', {'width':str(w),'height':str(h),
                      LINK+'href':'data:image/png;base64,'+p['png64']})
        return
    # Expand each instance so an editor can select paths directly.
    art = ET.fromstring(p['svg'])
    art.tag = NS+'g'
    for k in ('width','height','viewBox','x','y','preserveAspectRatio','version'):
        art.attrib.pop(k, None)
    for e in art.iter():
        if 'id' in e.attrib:
            e.set('id', prefix + e.get('id'))
        for k,v in e.items():
            if k in ('href',LINK+'href') and v.startswith('#'):
                e.set(k, '#' + prefix + v[1:])
            elif 'url(#' in v:
                e.set(k, v.replace('url(#','url(#'+prefix))
    parent.append(art)


def local(t, state):
    x,y,k = state
    rest = t.replace(',', ' ').strip()
    while rest:
        m = re.match(r'(translate|scale)\s*\(([^)]*)\)', rest)
        need(m, 'flatten transform in targeted branch: '+t)
        a = list(map(float, m[2].split()))
        need(len(a) in (1,2), t)
        if m[1] == 'translate':
            x += k*a[0]
            y += k*(a[1] if len(a)>1 else 0)
        else:
            need(a[0] == a[-1], 'non-uniform scale')
            k *= pos(a[0])
        rest = rest[m.end():].strip()
    return x,y,k


def paint(e, role, k):
    for key, val in role.items():
        need(key in PAINT and 'url(' not in str(val).lower(), 'unsupported paint '+key)
        if key in LENGTH:
            val = fmt(val/k)
        if key == 'stroke-dasharray' and val != 'none':
            val = ' '.join(fmt(d/k) for d in val)
        if key in ('font-size','stroke-width'):
            pos(float(val))
        e.set(key, str(val))


def plan(fid, job, source, palette, library, queue):
    root,(x,y,w,h) = svg(source)
    width = pos(float(root.attrib['width'].removesuffix('px')))
    height = pos(float(root.attrib['height'].removesuffix('px')))
    need(math.isclose(width/w,height/h,rel_tol=1e-5), fid+': canvas mismatch')
    k = pos(job.get('at',width))/w
    nodes = job['nodes']
    found, slots = {}, []
    meta = dict(layout=job['layout'], nodes=nodes, slots=slots, source_sha256=sha(source),
                display=[w*k,h*k], roles={})
    wanted = {'data-node','data-slot','data-paint'}

    def visit(e, node, state):
        need(e.get('display')!='none' and e.get('visibility') not in ('hidden','collapse')
             and float(e.get('opacity','1').rstrip('%'))>0,fid+': hidden target or ancestor')
        state = local(e.get('transform',''), state)
        tx,ty,z = state
        need(e is root or e.tag!=NS+'svg', 'flatten nested viewport')
        if 'data-node' in e.attrib:
            need(e.tag == NS+'g', 'node needs group')
            key = e.get('data-node')
            need(node is None and key in nodes and key not in found, fid+': node '+key)
            node = key
            found[node] = Counter()
            e.set('data-stage',nodes[node][0])
        if 'data-paint' in e.attrib:
            role = e.get('data-paint')
            need(not len(e) and 'data-slot' not in e.attrib and 'vector-effect' not in e.attrib, 'paint leaf only')
            paint(e, palette[role], z)
            meta['roles'][role] = meta['roles'].get(role,0)+1
        if 'data-slot' in e.attrib:
            need(node is not None and e.tag == NS+'rect' and len(e)==0, 'slot needs node + empty rect')
            key = e.get('data-slot')
            stage = nodes[node][0]
            part = library['routes'][stage][key]
            p = library['parts'][part]
            found[node][key] += 1
            a,b = pos(float(e.get('width'))),pos(float(e.get('height')))
            u,v = float(e.get('x','0'))+a/2,float(e.get('y','0'))+b/2
            _,_,pw,ph = p['box']
            cap = min(a/pw,b/ph)*max(pw,ph)*z
            item = dict(node=node, stage=stage, object=key, asset=part, slot=e.get('id'),center=[tx+z*u,ty+z*v])
            need(tx+z*u >= 0 and ty+z*v >= 0, fid+': negative slot center')
            slots.append(item)
            queue.append((item,e,u,v,z,p,len(slots),cap))
        for sub in e:
            if sub in active:
                visit(sub,node,state)

    active = set()
    for e in reversed(list(root.iter())):
        if wanted.intersection(e.attrib) or any(c in active for c in e):
            need(e.tag not in {NS+t for t in ('defs','mask','clipPath','symbol','marker','pattern')},
                 'target real instances')
            active.add(e)
    visit(root,None,(-x*k,-y*k,k))
    need(set(nodes)==set(found), fid+': node set mismatch')
    for n,(_,counts) in nodes.items():
        need(all(type(i) is int and i>=0 for i in counts.values()) and dict(+Counter(counts))==dict(found[n]),
             f'{fid}/{n}: ordered {counts}, slots {dict(found[n])}')
    return root,meta


def anchor(e):
    if e.tag in (NS+'circle', NS+'ellipse'):
        return float(e.get('cx','0')), float(e.get('cy','0'))
    if e.tag in (NS+'rect', NS+'image'):
        return tuple(float(e.get(a,'0'))+pos(float(e.attrib[b]))/2
                     for a,b in [('x','width'),('y','height')])
    return None


def direct(proof, base, job):
    """Use original coordinates directly. Do not rewrite any path or label."""
    raw=(base/proof['raw']).read_bytes()
    root,_=svg(raw)
    byid={e.get('id'):e for e in root.iter() if e.get('id')}
    need(not any(k in e.attrib for e in root.iter() for k in ('data-slot','data-paint','data-node')),
         'rename reserved work attributes in an audited source copy')
    nodes={}
    for name,(stage,slots) in proof['use'].items():
        byid[name].set('data-node',name)
        counts=Counter()
        for sid,(role,asset,*loc) in slots.items():
            e=byid[sid]; center=anchor(e)
            if center is None:
                need(len(loc)==1 and len(loc[0])==2,sid+': specify local center')
                center=loc[0]
            w,h=job['boxes'][sid]
            pos(w);pos(h); counts[role]+=1
            need(e.get('display')!='none' and e.get('visibility') not in ('hidden','collapse')
                 and float(e.get('opacity','1').rstrip('%'))>0,'hidden slot: '+sid)
            transform=e.get('transform')
            del e[:];e.tag=NS+'rect';e.text=None
            e.attrib={'id':sid,'data-slot':role,'x':fmt(center[0]-w/2),'y':fmt(center[1]-h/2),
                      'width':fmt(w),'height':fmt(h)}
            if transform:e.set('transform',transform)
        nodes[name]=[stage,dict(counts)]
    need(set(job.get('boxes',{}))=={s for _,slots in proof['use'].values() for s in slots},'slot box list mismatch')
    for target,role in job.get('paint',{}).items():
        need(len(byid[target])==0,'apply role to leaf only: '+target)
        byid[target].set('data-paint',role)
    for k,v in [('layout',proof['layout']),('nodes',nodes)]:
        need(job.setdefault(k,v)==v, 'conflicting '+k)
    return ET.tostring(root,encoding='utf-8')


def locked(fid, proof, base, source, job, lib):
    # Trust the independently read work order, never infer identity from the route being tested.
    raw = (base/proof['raw']).read_bytes()
    orig, _ = svg(raw)
    work, _ = svg(source)
    ids, seen = set(), set()
    uses = proof['use']
    need(proof['layout']==job['layout'] and set(uses)==set(job['nodes']), fid+': layout/node mismatch')
    for node,(stage,slots) in uses.items():
        need(isinstance(slots,dict) and job['nodes'][node][0]==stage, fid+': stage '+node)
        need(not ids.intersection(slots), fid+': repeated source slot')
        ids.update(slots)
    def check(before,after,owner=None):
        ident=before.get('id')
        label=f'{fid}/{ident or before.tag.split("}")[-1]}'
        need(before.get('id')==after.get('id'),label+': changed ID or order')
        if 'data-node' in after.attrib:
            owner=after.get('data-node')
            need(owner==ident and owner in uses, label+': anchor node by original ID')
        if 'data-slot' in after.attrib:
            need(owner in uses and ident in uses[owner][1],label+': unexpected instance')
            role,asset,*center=uses[owner][1][ident]; stage=uses[owner][0]
            need(role==after.get('data-slot') and lib['routes'][stage][role]==asset,
                 label+': wrong object or first routing')
            need(before.get('transform')==after.get('transform'),label+': shifted slot')
            need(before.tag not in (NS+'text',NS+'tspan') and not any(before.iter(NS+'text')),
                 label+': keep text outside slot')
            expected=anchor(before)
            if expected is None:
                need(len(center)==1 and len(center[0])==2,label+': supply original local center')
                expected=center[0]
            need(all(math.isclose(a,b,abs_tol=1e-6) for a,b in zip(expected,anchor(after))),
                     label+': moved slot center')
            seen.add(ident)
            return
        clean={k:v for k,v in after.items() if k not in ('data-node','data-paint')}
        def text(x):return x if x and x.strip() else ''
        need(before.tag==after.tag and before.attrib==clean,label+': protected geometry/attribute changed')
        need(text(before.text)==text(after.text),label+': protected text changed')
        need(len(before)==len(after),label+': structure changed')
        for a,b in zip(before,after):
            need(text(a.tail)==text(b.tail),label+': protected tail changed')
            check(a,b,owner)
    check(orig,work)
    need(seen==ids,fid+': source slot missing '+str(sorted(ids-seen)))
    return dict(raw_sha256=sha(raw), expected=uses)


def render(data, scale, meta):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    with fitz.open(stream=data,filetype='svg') as doc:
        page=doc[0]
        need(page.rect.get_area()*scale*scale <= 50000000,'preview too large')
        matrix=fitz.Matrix(scale,scale)
        # A covered or blank instance may exist in XML yet contribute no visible pixels.
        if meta['slots']:
            tree,_=svg(data)
            slots={n.get('id'):n for n in tree.iter() if 'data-slot' in n.attrib}
            need(len(slots)==len(meta['slots']),'unexpected nested slot')
            ratio=page.rect.width/meta['display'][0]
            for item in meta['slots']:
                node=slots[item['slot']]
                x,y=item['center']; w,h=item['size']
                rect=fitz.Rect((x-w/2)*ratio,(y-h/2)*ratio,(x+w/2)*ratio,(y+h/2)*ratio)
                children=list(node);del node[:]
                without=ET.tostring(tree,encoding='utf-8');node.extend(children)
                def region(p):
                    pix=p.get_pixmap(matrix=matrix,clip=rect,alpha=True)
                    return pix.samples
                with fitz.open(stream=without,filetype='svg') as alt:
                    need(region(page)!=region(alt[0]),item['slot']+': no visible contribution; inspect occlusion')
        return page.get_pixmap(matrix=matrix,alpha=True).tobytes('png')


def assemble(seed, batch, dest, proof_file, png, verify):
    need(dest.is_dir() if verify else not dest.exists(), 'verify existing directory or build in a fresh one')
    facts=read(proof_file)
    base=proof_file.parent
    jobs = read(batch)
    docs, queue, files = {}, [], {}
    first = seed.is_file()
    need(jobs and set(jobs)==set(facts['figures']), 'proof must cover exactly the batch')
    if first:
        lib = read(seed)
        style = lib.pop('style')
        lib['figures'] = {}
    else:
        style,lib = read(seed/'style.json'),read(seed/'map.json')
        need(sha(encode(style))==lib['style_sha256'], 'edition mismatch')
    parts,figs = lib['parts'],lib['figures']
    for p in parts.values():
        p['box'] = load_part(p, seed.parent if first else None)
    if first:
        need(set(parts)==set(facts['masters']), 'independent master list incomplete')
        for name,item in parts.items():
            pin=facts['masters'][name]
            expected=pin[7:] if pin.startswith('sha256:') else sha((base/pin).read_bytes())
            need(expected==item['sha256'], name+': master differs from approved bytes')
            need(item.get('mode') in ('original','redraw','generate'),name+': part mode')
            if item['mode']!='original':
                record=item['model']
                need(all(isinstance(record.get(k),str) and record[k].strip() for k in ('tool','request','adoption')),
                     name+': record generation and adoption')
                returned=(seed.parent/record.pop('returned')).read_bytes()
                need(returned, name+': empty model return')
                record['return_sha256']=sha(returned)
    def signature():
        return sha(encode([lib['routes'],parts]))

    if not first:
        need(signature()==style['library_sha256'], 'edition routing or part changed')
        need(lib.pop('record_sha256',None)==sha(encode(lib)), 'previous record changed')
    names=set(figs)|set(jobs)
    need(len(names)==len({k.casefold() for k in names}),'case-insensitive ID collision')
    for fid in sorted(names):
        need(re.fullmatch('[A-Za-z0-9_.-]+',fid), 'use short work IDs')
        if fid not in jobs:
            data = (seed/(fid+'.svg')).read_bytes()
            need(sha(data)==figs[fid]['sha256'], fid+': previous file changed')
            files[fid] = data
    for fid,job in jobs.items():
        need(job['op']==('replace' if fid in figs else 'add'), fid+': op conflict')
        if 'source' in job:
            need(not set(job).intersection(('boxes','paint')),'use source or boxes/paint, not both')
            src = (batch.parent/job['source']).read_bytes()
        else:
            src = direct(facts['figures'][fid],base,job)
        docs[fid],figs[fid] = plan(fid,job,src,style['paint'],lib,queue)
        figs[fid]['proof']=locked(fid,facts['figures'][fid],base,src,job,lib)
    if first:
        for name,p in parts.items():
            if 'span' not in p:
                lo,hi = p['range']
                p['span'] = min([hi]+[q[-1] for q in queue if q[5] is p])
                need(p['span']>=pos(lo), name+': below minimum')
        style['library_sha256'] = signature()
        lib['style_sha256'] = sha(encode(style))
    for item,e,u,v,z,p,num,cap in queue:
        span = pos(p['span'])
        need(span <= cap+1e-7, item['asset']+': slot too small for edition')
        x,y,w,h = p['box']
        s = span/max(w,h)
        item['size'] = [w*s,h*s]
        group = {'data-slot':item['object'], 'data-asset':item['asset'], 'fill':'black', 'stroke':'none'}
        if 'id' in e.attrib:
            group['id'] = e.get('id')
        group['transform'] = (e.get('transform','')+f' translate({fmt(u)} {fmt(v)}) scale({fmt(s/z)}) '
                              f'translate({fmt(-x-w/2)} {fmt(-y-h/2)})').strip()
        e.tag, e.attrib = NS+'g',group
        mount(e,p,f'press{num}_')
    for fid,root in docs.items():
        locations=set()
        for slot in figs[fid]['slots']:
            point=tuple(round(c,6) for c in slot['center'])
            need(point not in locations,fid+': stacked objects; check anchors or use separate layers')
            locations.add(point)
            need(all(t/2-1e-6<=c<=limit-t/2+1e-6 for c,t,limit in
                     zip(slot['center'],slot['size'],figs[fid]['display'])),fid+': asset outside canvas')
        data = ET.tostring(root,encoding='utf-8')
        svg(data)  # catch instance id collisions
        files[fid],figs[fid]['sha256'] = data,sha(data)
    lib['record_sha256']=sha(encode(lib))
    payload={'style.json':encode(style),'map.json':encode(lib)}
    for fid,data in files.items():
        payload[fid+'.svg']=data
        if png is not None:
            payload[fid+'.png']=render(data,pos(png),figs[fid])
    if verify:
        for file,data in payload.items():
            need((dest/file).read_bytes()==data, 'read-back mismatch: '+file)
    else:
        dest.parent.mkdir(parents=True,exist_ok=True)
        tmp=Path(tempfile.mkdtemp(dir=dest.parent))
        try:
            for file,data in payload.items():
                (tmp/file).write_bytes(data)
            tmp.rename(dest)
        finally:
            if tmp.exists():shutil.rmtree(tmp)
    used={slot['asset'] for f in figs.values() for slot in f['slots']}
    models=sorted(name for name in used if parts[name]['mode']!='original')
    print('verified' if verify else 'built', len(docs),'changed,',len(queue),'placements,',
          len(files)-len(docs),'carried; model records in use:',models or 'NONE; assembly only')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('seed','batch','dest'):
        parser.add_argument(arg,type=Path)
    parser.add_argument('--proof',type=Path,required=True,help='independent source & approved slot bindings')
    parser.add_argument('--png',type=float,metavar='SCALE',help='also render with PyMuPDF')
    parser.add_argument('--verify',action='store_true',help='rebuild in memory and compare every expected file')
    args = parser.parse_args()
    try:
        assemble(args.seed,args.batch,args.dest,args.proof,args.png,args.verify)
    except (ValueError, TypeError, KeyError, OSError, ImportError, ET.ParseError) as exc:
        parser.error(str(exc))
