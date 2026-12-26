"""Evidence extraction and actual PDF inspection. No PPT imitation renderer."""
from pathlib import Path
from hashlib import sha256
import json, re, shutil, subprocess, tempfile, unicodedata
from functools import lru_cache
from xml.etree import ElementTree as ET

try:
    import pymupdf as pdf
except ImportError:
    try:
        import fitz as pdf
    except ImportError:
        pdf=None


def cmd(args, timeout=60):
    p=subprocess.run(list(map(str,args)),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                     timeout=timeout,encoding='utf-8',errors='replace')
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or str(p.returncode))[-1200:])
    return p.stdout


def sha(path):
    h=sha256()
    with open(path,'rb') as f:
        for b in iter(lambda:f.read(2**20),b''):
            h.update(b)
    return h.hexdigest()


def readpdf(file):
    """Yield physical page, dimensions, text blocks in PDF points and actual fonts."""
    if pdf:
        with pdf.open(str(file)) as doc:
            for i,p in enumerate(doc,1):
                blocks=[]; fonts=set()
                for block in p.get_text('dict',flags=0)['blocks']:
                    for line in block.get('lines',[]):
                        tx=''.join(s['text'] for s in line['spans'])
                        if tx.strip():
                            blocks.append([*[round(x,2) for x in line['bbox']],tx])
                            fonts.update(s['font'] for s in line['spans'])
                yield i,[p.rect.width,p.rect.height],blocks,sorted(fonts)
    else:
        data=cmd(['pdftotext','-bbox-layout',Path(file).resolve(),'-'])
        for i,p in enumerate(ET.fromstring(data).iterfind('.//{*}page'),1):
            blocks=[]
            for line in p.iterfind('.//{*}line'):
                words=[w.text or '' for w in line.findall('{*}word')]
                blocks.append([*[float(line.get(k)) for k in ('xMin','yMin','xMax','yMax')],' '.join(words)])
            fonts=None
            if shutil.which('pdffonts'):
                fontdata=cmd(['pdffonts','-f',i,'-l',i,Path(file).resolve()])
                fonts=[r.split()[0] for r in fontdata.splitlines()[2:] if r.strip()]
            yield i,[float(p.get('width')),float(p.get('height'))],blocks,fonts


def index(file, stem):
    total=0
    with open(str(stem)+'.txt','w',encoding='utf-8') as t,open(str(stem)+'.jsonl','w',encoding='utf-8') as j:
        for i,size,lines,fonts in readpdf(file):
            t.write(f'\n=== PDF {i} ===\n'+'\n'.join(x[-1] for x in lines)+'\n')
            j.write(json.dumps(dict(page=i,size=size,lines=lines),ensure_ascii=False)+'\n'); total=i
    print(total,'physical pages; inspect text, coordinates, multi-column order and scanned pages')


def raster(file,page,out,*coords,dpi=216):
    i=int(page); dpi=int(dpi)
    box=list(map(float,coords))
    if box and (len(box)!=4 or not (0<=box[0]<box[2] and 0<=box[1]<box[3])):
        raise ValueError('expected x0 y0 x1 y1 in PDF points')
    if i<1 or not str(out).lower().endswith('.png'):
        raise ValueError('1-based page and PNG destination required')
    if pdf:
        with pdf.open(str(file)) as doc:
            page=doc[i-1]
            if box and not page.rect.contains(pdf.Rect(*box)):
                raise ValueError('crop beyond page')
            page.get_pixmap(dpi=dpi,clip=pdf.Rect(*box) if box else None,alpha=False).save(str(out))
    else:
        crop=[]
        if box:
            x,y,r,b=[round(v*dpi/72) for v in box]
            crop=['-x',x,'-y',y,'-W',r-x,'-H',b-y]
        cmd(['pdftoppm','-png','-singlefile','-f',i,'-l',i,'-r',dpi,*crop,Path(file).resolve(),Path(out).resolve().with_suffix('')])
    return box


def clip(file,page,out,*coords,dpi=216):
    box=raster(file,page,out,*coords,dpi=dpi)
    return dict(file=str(file),page=int(page),box=box,dpi=int(dpi),source_sha256=sha(file),sha256=sha(out))


def compact(s):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',s)).replace('\u00ad','')


@lru_cache(maxsize=4)
def texts(file):
    if str(file).lower().endswith('.pdf'):
        return {i:'\n'.join(r[-1] for r in rows) for i,_,rows,_ in readpdf(file)}
    if Path(file).suffix.lower() in ('.txt','.md','.csv','.tsv','.json','.tex'):
        return {0:Path(file).read_text(encoding='utf-8-sig')}
    return {}


def bind(sources,warnings):
    out={}; sums={}
    for key,s in sources.items():
        if isinstance(s,dict):
            obj=dict(s)
        else:
            file,page,locator,supports,*rest=s
            obj=dict(file=str(file),page=page,locator=locator,supports=supports,
                     uncertainty=rest[0] if rest else None)
            if len(rest)>1:
                obj['quote']=rest[1]
        file=str(obj['file']); obj['file']=file
        if not obj.get('locator') or not obj.get('supports'):
            warnings.append(f'{key}: incomplete source locator/supports')
        if not Path(file).is_file():
            warnings.append(f'{key}: missing source {file}')
        else:
            if file not in sums:
                sums[file]=sha(file)
            if 'sha256' in obj:
                obj['expected_sha256']=obj['sha256']
            obj['sha256']=sums[file]
            try:
                data=texts(file); page=obj.get('page',0)
                if file.lower().endswith('.pdf') and page not in data:
                    warnings.append(f'{key}: verify physical PDF page {page}')
                if obj.get('quote'):
                    obj['quote_text_match']=compact(obj['quote']) in compact(data.get(page,''))
                    if not obj['quote_text_match']:
                        warnings.append(f'{key}: quote not found by text extraction; check page image')
            except Exception as exc:
                warnings.append(f'{key}: source extraction unavailable {exc}')
        out[key]=obj
    return out


def number_hints(page, refs, bound):
    # Retain separators between physical lines, cells, shapes and sources.
    # This is a locator hint, not evidence of the correct row, unit or meaning.
    pattern = re.compile(r'(?<!\d)[+−-]?\d+(?:[.,]\d+)?(?:[eE][+−-]?\d+)?%?')
    def tokens(value):
        value = unicodedata.normalize('NFKC', value).replace('−', '-')
        return set(pattern.findall(re.sub(r'(?<=\d)[ \t]+%', '%', value)))
    found=set()
    has_text=False
    for k in refs:
        src=bound.get(k)
        if not src:
            continue
        try:
            raw=texts(src['file']).get(src.get('page',0),'')
        except Exception:
            continue
        if raw.strip():
            has_text=True
            found.update(tokens(raw))
    if not has_text:
        return None
    tx=' '.join(s['text']+' '+' '.join(str(x) for x in s.get('chart_xml_text',[])) for s in page['shapes'])+' '+page['notes']
    return sorted(tokens(tx)-found)


def content(s):
    return bool(s['text'].strip() or 'image' in s or 'chart_xml_text' in s)


def geometry(inv, slide):
    W,H=inv['size']; flags=[]; rects=[]
    for s in slide['shapes']:
        if not content(s) or None in s['rect']:
            continue
        x,y,w,h=s['rect']; k=s['id']
        if min(x,y,W-x-w,H-y-h)<-0.025:
            flags.append(f'{k} beyond slide')
        for j,a,b,c,d in rects:
            iw=min(x+w,a+c)-max(x,a); ih=min(y+h,b+d)-max(y,b)
            if iw>0.04 and ih>0.04 and iw*ih>0.04*min(w*h,c*d):
                flags.append(f'{j}/{k} intersect')
        rects.append((k,x,y,w,h))
    return flags


def office_pdf(pptx, target, timeout=105):
    exe=shutil.which('soffice') or shutil.which('libreoffice')
    if not exe:
        raise FileNotFoundError('soffice/libreoffice unavailable')
    with tempfile.TemporaryDirectory(dir='.') as d:
        root=Path(d).resolve()
        msg=cmd([exe,'-env:UserInstallation='+(root/'user').as_uri(),'--headless','--norestore','--convert-to','pdf:impress_pdf_Export',
                 '--outdir',root,Path(pptx).resolve()],timeout=timeout)
        made=root/(Path(pptx).stem+'.pdf')
        if not made.is_file() or made.read_bytes()[:5]!=b'%PDF-':
            raise RuntimeError('no new PDF: '+msg[-600:])
        shutil.copyfile(made,target)
    return Path(exe).name


def line_bounds(lines, text):
    # A unique whole-line sequence only. Don't assign repeated labels to a box.
    spans=[]
    for i,line in enumerate(lines):
        part=compact(line[-1]); j=i
        if not text.startswith(part) and part[:1] in ('•','●','▪','◦','‣','◆','➢','\uf0b7'):
            part=part[1:]
        while part and len(part)<len(text) and text.startswith(part) and j+1<len(lines):
            j+=1; part+=compact(lines[j][-1])
        if part==text:
            spans.append(lines[i:j+1])
    if len(spans)==1:
        x,y,r,b,_=zip(*spans[0])
        return min(x),min(y),max(r),max(b)


def compare_pixels(item, prior, root):
    from PIL import Image, ImageChops
    same_size=item['pixels']==prior['pixels'] and item['size_pt']==prior['size_pt']
    same=same_size and item['pixel_hash']==prior['pixel_hash']
    item.update(same_pixels_as_original=same,changed_pixels=0 if same else None,change_bbox_px=None)
    if not same and same_size:
        with Image.open(root/item['png']) as now, Image.open(root/prior['png']) as old:
            r,g,b=ImageChops.difference(now.convert('RGB'),old.convert('RGB')).split()
            mask=ImageChops.lighter(ImageChops.lighter(r,g),b)
            item.update(changed_pixels=sum(mask.histogram()[1:]),change_bbox_px=mask.getbbox())


def visible_spans(page):
    # Text layer extraction alone can recover the intended Unicode for .notdef.
    return [s for s in page.get_texttrace() if s['type']!=3 and s.get('opacity',1)>0]


def crop_labels(page, shape, rect, row, sources):
    # Never open a path supplied by an image sidecar. Match actual PPTX media,
    # a unique exported image box and a bound source PDF before estimating.
    images=[pdf.Rect(im['bbox']) for im in page.get_image_info()
            if max(abs(a-b) for a,b in zip(rect,im['bbox']))<=1]
    if row.get('asset_errors'):
        raise ValueError('unresolved asset binding')
    crops=[m['crop'] for m in row.get('media',[]) if m.get('object')==shape['id'] and
           m['sha256']==shape['sha256'] and 'crop' in m]
    if len(images)!=1 or len(crops)!=1:
        raise ValueError('no unique PDF image / crop receipt')
    crop=crops[0]; dest=images[0]
    bound=[s['ref'] for b in row.get('asset_bindings',[]) if b['object']==shape['id'] for s in b['sources']]
    src=next((sources[k]['file'] for k in bound if k in sources and
              sources[k].get('sha256')==crop['source_sha256'] and sources[k].get('page')==crop['page']),None)
    if not src or not src.lower().endswith('.pdf') or sha(src)!=crop['source_sha256']:
        raise ValueError('unconfirmed source PDF / page')
    with pdf.open(src) as doc:
        pg=doc[crop['page']-1]; box=pdf.Rect(crop['box']) if crop['box'] else pg.rect
        if pg.rotation or not pg.rect.contains(box) or box.is_empty:
            raise ValueError('check rotation / crop bounds')
        sx,sy=dest.width/box.width,dest.height/box.height
        if min(sx,sy)<=0 or max(sx,sy)>1.02*min(sx,sy):
            raise ValueError('check aspect ratio')
        labels=visible_spans(pg)
        if any(g==0 and not chr(u).isspace() and box.intersects(b)
               for s in labels for u,g,_,b in s['chars']):
            raise ValueError('GID 0 in source crop; inspect original glyphs')
        return labels,box,min(sx,sy),dest


def page_probe(page, slide, evidence):
    flags=[]; figures=[]; bad=[]; spans=[]; trace='unavailable'
    if page is not None:
        try:
            spans=visible_spans(page)
            trace='no_visible_text'
            for s in spans:
                for u,g,_,box in s['chars']:
                    if chr(u).isspace():
                        continue
                    trace='available'
                    if g==0:
                        bad.append(dict(char=chr(u),codepoint=f'U+{u:04X}',font=s['font'],
                                        bbox_pt=[round(v,2) for v in box]))
        except Exception as exc:
            trace='unavailable: '+str(exc)[:120]
    if trace!='available':
        flags.append('glyphs unverified: '+trace)
    for shape in slide.get('shapes',[]):
        image='image' in shape
        if not image and 'chart_xml_text' not in shape:
            continue
        item=dict(object=shape['id'],method='crop estimate' if image else 'chart region',min_pt=None)
        figures.append(item); issue=None
        try:
            if page is None or None in shape['rect']:
                raise ValueError('no PDF trace / frame')
            x,y,w,h=[v*72 for v in shape['rect']]
            box=dest=pdf.Rect(x,y,x+w,y+h); labels=spans; scale=1
            if image:
                if not evidence:
                    raise ValueError('no original crop evidence')
                row=evidence['slides'][slide['slide']-1]
                labels,box,scale,dest=crop_labels(page,shape,box,row,evidence['sources'])
            item.update(bbox_pt=[round(v,2) for v in dest],scale=round(scale,5))
            samples=[]; edge=False
            for s in labels:
                text=''.join(chr(c[0]) for c in s['chars']).strip()
                if text and box.intersects(s['bbox']):
                    samples.append([text[:48],round(s['size']*scale,2)])
                    edge |= not box.contains(s['bbox'])
            if not samples:
                raise ValueError('no measurable label text')
            item.update(min_pt=min(v for _,v in samples),labels_pt=samples[:40],edge_text=edge)
            if image and 0<item['min_pt']<16:
                item['estimated_inches_for_16pt']=[round(d/72*16/item['min_pt'],2) for d in (dest.width,dest.height)]
            if item['min_pt']<16 or edge:
                issue=f"min {item['min_pt']} pt, edge text={edge}"
        except Exception as exc:
            issue='unverified: '+str(exc)[:120]
        if issue:
            item['review']=issue
            flags.append(f"object {shape['id']} check legend/axes: {issue}")
    return dict(glyph_trace=trace,gid0=bad,figure_review=figures,render_flags=flags)


def inspect_pdf(path, inv, dest, baseline=None, evidence=None):
    from PIL import Image, ImageDraw
    dest=Path(dest); dest.mkdir(exist_ok=True)
    info=[]; thumbs=[]
    records=list(readpdf(path))
    aligned=len(records)==len(inv['slides'])
    if pdf:
        with pdf.open(str(path)) as doc:
            probes=[page_probe(pg,inv['slides'][i] if aligned else {},evidence) for i,pg in enumerate(doc)]
    else:
        probes=[page_probe(None,inv['slides'][i] if aligned else {},evidence) for i in range(len(records))]
    for i,size,lines,fonts in records:
        png=dest/f'{i:02}.png'
        raster(path,i,png,dpi=120)
        with Image.open(png) as im:
            dimensions=im.size
            pixels=sha256(im.convert('RGB').tobytes()).hexdigest()
            im.thumbnail((400,240)); thumbs.append(im.convert('RGB'))
        if pdf:
            probe=probes[i-1]
            try:
                with pdf.open(str(path)) as doc:
                    ink=probe['ink_probe']=ink_probe(doc[i-1],png)
                if ink['missing_color_count']:
                    probe['render_flags'].append(f"no near-fill pixel at {ink['missing_color_count']} glyph(s); inspect ink_probe for occlusion")
                if ink['flat_count']:
                    probe['render_flags'].append(f"flat pixels at {ink['flat_count']} glyph(s); check ink_probe (contrast, mask, clipping)")
            except Exception as exc:
                probe['render_flags'].append('ink probe unavailable: '+str(exc)[:90])
        w,h=size; text='\n'.join(x[-1] for x in lines)
        missing=[]; moved=[]; geom=[]; spill=[]
        if aligned:
            slide=inv['slides'][i-1]; geom=geometry(inv,slide)
            total=compact(text)
            for s in slide['shapes']:
                for t in re.split(r'[\n\v]| \| ',s['text']):
                    t=compact(t)
                    if not t:
                        continue
                    if t not in total:
                        missing.append([s['id'],t[:72]])
                    elif len(t)>3 and None not in s['rect']:
                        x,y,a,b=[u*72 for u in s['rect']]
                        bounds=line_bounds(lines,t)
                        if bounds:
                            l,top,r,bot=bounds
                            if min(l-x,top-y,x+a-r,y+b-bot)<-5:
                                moved.append([s['id'],t[:45]])
                                spill.append(dict(object=s['id'],text=t[:45],extra_pt_LTRB=[round(max(0,z),2) for z in (x-l,y-top,r-x-a,bot-y-b)]))
        item=dict(**probes[i-1],slide=i if aligned else None,pdf_page=i,lines_pt=lines,pixels=dimensions,png_sha256=sha(png),
                  png=dest.name+'/'+png.name,pixel_hash=pixels,fonts=fonts,size_pt=size,
                  geometry_flags=geom,spill=spill,unmatched_text=missing,text_outside_box=moved,
                  page_edge_text=[t[:48] for a,b,c,d,t in lines if min(a,b,w-c,h-d)<0],pdf_text=text)
        for tag in ('page_edge_text','unmatched_text','text_outside_box'):
            if item[tag]:
                item['render_flags'].append(f'{tag}: {len(item[tag])}, review exported lines against original objects')
        if aligned and baseline and len(baseline)==len(records) and baseline[i-1]['slide']==i:
            compare_pixels(item,baseline[i-1],dest.parent)
        info.append(item)
    if thumbs:
        cols=min(3,len(thumbs)); sheet=Image.new('RGB',(cols*410,((len(thumbs)+cols-1)//cols)*268),'#dddddd')
        draw=ImageDraw.Draw(sheet)
        for k,im in enumerate(thumbs):
            x=k%cols*410+5; y=k//cols*268+4
            draw.text((x,y),str(k+1),fill='black'); sheet.paste(im,(x,y+18))
        sheet.save(dest/'overview.png')
    return info


def ink_probe(page, png):
    """Find glyphs whose apparent bounding box has virtually no contrast on real slide pixels.
    No synthetic redraw. This is NOT an OCR or visibility certificate.
    """
    from PIL import Image
    seen=set(); tested=0; skipped=0; findings=[]; sizes={}; no_color=[]; checked_color=0
    if page.rotation:
        raise ValueError('rotated PDF page')
    with Image.open(png) as im:
        rgb=im.convert('RGB'); w,h=rgb.size
        for run in visible_spans(page):
            raw=''.join(chr(c[0]) for c in run['chars'])
            if raw.strip():
                sizes.setdefault(str(round(run['size'],1)),raw.strip()[:28])
            for u,g,origin,b in run['chars']:
                char=chr(u)
                if not (char.isalnum() or char in '+-−±=%‰<>≤≥≈°μ'):
                    continue
                box=tuple(round(v*120/72) for v in b)
                if (box,u) in seen:
                    continue
                seen.add((box,u)); x,y,r,t=box
                if x<0 or y<0 or r>w or t>h or r-x<3 or t-y<5:
                    skipped+=1; continue
                tested+=1
                patch=rgb.crop(box)
                spread=max(hi-lo for lo,hi in patch.getextrema())
                if spread<24:
                    findings.append(dict(char=char,context=raw.strip()[:48],bbox_px=box,rgb_range=spread))
                else:
                    color=run.get('color')
                    if (isinstance(color,(list,tuple)) and len(color)==3 and run['type']==0 and
                            run.get('opacity',1)>=.999 and run['size']>=10 and char.isalnum()):
                        checked_color+=1
                        # A full-opacity fill is expected to leave some near-ink pixels on a busy background.
                        from PIL import ImageChops
                        expected=tuple(round(c*255) for c in color)
                        a,c,d=ImageChops.difference(patch,Image.new('RGB',patch.size,expected)).split()
                        gap=ImageChops.lighter(ImageChops.lighter(a,c),d).getextrema()[0]
                        if gap>62:
                            no_color.append(dict(char=char,context=raw.strip()[:48],bbox_px=box,ink=expected,min_max_channel_error=gap))
    return dict(color_trials=checked_color,missing_color_count=len(no_color),missing_color_samples=no_color[:24],
                sampled=tested,skipped_bounds_or_small=skipped,flat_count=len(findings),
                flat_samples=findings[:24],point_size_examples=sizes)


def scope_pixels(item, prior, root, delta):
    """Changed pixels beyond pre/post edited shape envelopes. Table = entire object, not cell."""
    from PIL import Image,ImageChops,ImageDraw
    import math
    if not item.get('changed_pixels'):
        return
    boxes=[]
    for d in delta.get('changes',[]):
        for s in (d['before'],d['after']):
            if s:
                if None in s['rect']:
                    item['render_flags'].append('pixel scope unknown: unresolved coordinates'); return
                x,y,w,h=s['rect']
                boxes.append([math.floor(x*120)-3,math.floor(y*120)-3,math.ceil((x+w)*120)+3,math.ceil((y+h)*120)+3])
    with Image.open(root/item['png']) as now, Image.open(root/prior['png']) as old:
        r,g,b=ImageChops.difference(now.convert('RGB'),old.convert('RGB')).split()
        mask=ImageChops.lighter(ImageChops.lighter(r,g),b); draw=ImageDraw.Draw(mask)
        for box in boxes:
            draw.rectangle(box,fill=0)
        count=sum(mask.histogram()[1:])
        item['scope_probe']=dict(envelopes_px=boxes,outside_pixels=count,outside_bbox_px=mask.getbbox())
        if count:
            item['render_flags'].append(f'{count} pixels changed outside edited object boxes; inspect scope_probe')


def zones(file,*pages):
    """Geometry leads only. A panel may combine many bitmaps, paths and external labels."""
    if not pages:
        raise ValueError('zones: give one or more 1-based physical PDF page numbers')
    if not pdf:
        raise RuntimeError('zones needs PyMuPDF; use index + clip to inspect actual pages')
    def coords(r):
        return [round(v,2) for v in r]
    with pdf.open(str(file)) as doc:
        for n in map(int,pages):
            if n<1 or n>len(doc):
                raise ValueError(f'physical page {n} outside document')
            pg=doc[n-1]; print('PDF',n,'bounds (pt)',coords(pg.rect),'rotation',pg.rotation)
            if pg.rotation:
                print('rotated: check actual page image; no coordinate suggestion'); continue
            boxes=[coords(im['bbox']) for im in pg.get_image_info()]
            print('raster boxes:',len(boxes),boxes[:24])
            try:
                drawings=pg.get_drawings()
                if len(drawings)>2500:
                    print('dense drawing, inspect full page'); continue
                clusters=pg.cluster_drawings(drawings=drawings)
                big=sorted([x for x in clusters if x.width>16 and x.height>16],key=lambda r:-r.get_area())
                print('vector clusters >16 pt:',len(big),[coords(r) for r in big[:24]])
            except Exception as exc:
                print('vector hints unavailable:',str(exc)[:120])
    print('Not crop boxes: check surrounding labels, panel IDs, axes, notes and scale against original.')
