"""Index the actual input, extract physical pages, and crop a pinned visual."""
from __future__ import annotations
import io
import math
import re
import shutil
import unicodedata
from pathlib import Path
from core import contained, integer, load, need, run, save, sha, text


def fitz_module():
    try:
        import pymupdf as f
    except ImportError:
        try:
            import fitz as f
            if not hasattr(f, 'Pixmap'):
                return None
        except ImportError:
            return None
    return f


def pdf_meta(path):
    f = fitz_module()
    if f:
        with f.open(path) as d:
            need(not d.needs_pass, 'PDF requires authorized unlocked input')
            return len(d), 'PyMuPDF'
    need(shutil.which('pdfinfo'), 'No PyMuPDF or pdfinfo')
    data = run(['pdfinfo', path]).decode(errors='replace')
    n = re.search(r'^Pages:\s+(\d+)', data, re.M)
    need(n, 'Physical page count not found in pdfinfo output')
    return int(n[1]), 'Poppler'


def pdf_text(path, page):
    f = fitz_module()
    if f:
        with f.open(path) as d:
            need(not d.needs_pass, 'PDF requires authorized unlocked input')
            return d[page-1].get_text(sort=True)
    need(shutil.which('pdftotext'), 'No PyMuPDF or pdftotext')
    return run(['pdftotext', '-f', page, '-l', page, '-layout', path, '-'], 20).decode(errors='replace')


def pdf_png(path, page, dpi):
    f = fitz_module()
    if f:
        with f.open(path) as d:
            need(not d.needs_pass, 'PDF requires authorized unlocked input')
            return d[page-1].get_pixmap(dpi=dpi, alpha=False).tobytes('png'), 'PyMuPDF'
    need(shutil.which('pdftoppm'), 'No PyMuPDF or pdftoppm')
    blob = run(['pdftoppm', '-png', '-singlefile', '-f', page, '-l', page, '-r', dpi, path], 35)
    need(blob.startswith(b'\x89PNG'), 'pdftoppm did not return a PNG')
    return blob, 'pdftoppm'


def source_record(root, name, work):
    p = contained(root, name)
    ext = p.suffix.lower()
    t = 'pdf' if ext == '.pdf' else 'image' if ext in ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.webp') else 'other'
    a = {'file': name, 'type': t}
    if not p.is_file():
        return dict(a, state='missing')
    a.update(state='ok', sha256=sha(p))
    if t == 'pdf':
        try:
            a['pages'], a['backend'] = pdf_meta(p)
            d = work / 'sources' / a['sha256'][:16]
            d.mkdir(parents=True, exist_ok=True)
            warnings, candidates, image_pages = [], [], []
            # Reuse the open document where possible, and preserve the physical page boundary.
            f = fitz_module()
            if f:
                with f.open(p) as doc:
                    pages = [(x.number+1, x.get_text(sort=True)) for x in doc]
            else:
                need(shutil.which('pdftotext'), 'No PDF text extractor')
                txt = run(['pdftotext', '-layout', p, '-'], 75).decode(errors='replace').split('\f')
                need(len(txt) >= a['pages'], 'PDF page text boundaries unresolved')
                pages = list(enumerate(txt[:a['pages']], 1))
            for i, s in pages:
                (d / f'p{i:04}.txt').write_text(s, encoding='utf-8')
                if len(s.strip()) < 40:
                    image_pages.append(i)
                for ln in s.splitlines():
                    if re.match(r'(?i)^\s*(fig(?:ure)?\.?\s*[SＡ-ＺA-Z]?\d|tab(?:le)?\.?\s*[SA-Z]?\d|[图表]\s*[S]?\d)', ln):
                        candidates.append({'page': i, 'lead': ln.strip()[:220]})
            a.update(text_dir=str(d.relative_to(work)), sparse_text_pages=image_pages, caption_candidates=candidates[:180],
                     caption_candidates_truncated=len(candidates) > 180)
            if image_pages:
                a['warning'] = 'Sparse text: visually read page or OCR and confirm against image.'
        except Exception as e:
            a.update(state='limited', warning=str(e))
    return a


def quote_checks(work, manifest, evidence):
    """Literal anchors only. Keep signs, case, decimals and units significant."""
    def compact(s):
        return ''.join(unicodedata.normalize('NFC', s).split())
    sources = {r['file']: r for r in manifest['sources']}
    pages, checks = {}, {}
    for key, ev in evidence.items():
        src = sources[ev['source']]
        if src['type'] != 'pdf' or ev['status'] != 'verified':
            continue
        checks[key] = 'unavailable'
        if not src.get('text_dir'):
            continue
        path = contained(work, src['text_dir']) / f"p{ev['page']:04}.txt"
        try:
            if path not in pages:
                pages[path] = compact(path.read_text(encoding='utf-8'))
            if pages[path]:
                checks[key] = 'hit' if compact(ev['quote']) in pages[path] else 'not_found'
        except (OSError, UnicodeError):
            continue
    return checks


def crop(root, work, args):
    from PIL import Image, ImageOps
    manifest = load(work/'input_manifest.json')
    r = next((s for s in manifest['sources'] if s['file'] == args.source), None)
    p = contained(root, args.source)
    need(r and p.is_file() and r.get('sha256') == sha(p), 'Source is unregistered, missing, or changed since prep')
    need(bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,64}', args.name)), 'Crop name may only contain letters/digits/_/-')
    need(80 <= args.dpi <= 400, 'DPI must be 80–400')
    need(0 < args.page and (not r.get('pages') or args.page <= r['pages']), 'Invalid physical page')
    if r['type'] == 'pdf':
        image_bytes, tool = pdf_png(p, args.page, args.dpi)
    else:
        need(r['type'] == 'image' and args.page == 1, 'Input is not a single supported image or a PDF')
        image_bytes, tool = p.read_bytes(), 'Pillow (EXIF-oriented image)'
    with Image.open(io.BytesIO(image_bytes)) as raw:
        im = ImageOps.exif_transpose(raw).convert('RGB')
        d = work / 'crops'
        d.mkdir(exist_ok=True)
        box = [float(x) for x in args.box.split(',')]
        need(len(box) == 4 and all(math.isfinite(x) and 0 <= x <= 1 for x in box) and box[2]>box[0] and box[3]>box[1],
             'Crop coordinates x0,y0,x1,y1 must be normalized, with y from visible page top')
        dims = [im.width, im.height] * 2
        xy = [int(v*s) if j < 2 else math.ceil(v*s) for j,(v,s) in enumerate(zip(box,dims))]
        if args.ocr:
            need(shutil.which('tesseract'), 'No tesseract: read inspected page or use an available OCR tool')
        output = d / (args.name+'.png')
        im.crop(xy).save(output)
        r2 = {'file': output.name, 'source': args.source, 'source_sha256': r['sha256'], 'page': args.page,
              'region_norm': box, 'source_pixels': [im.width, im.height], 'region_pixels': xy, 'method': tool,
              'dpi_requested': args.dpi if r['type']=='pdf' else None, 'sha256': sha(output)}
        # Infer label size only for extractable PDF text; never guess raster text from PPI.
        if tool == 'PyMuPDF':
            f=fitz_module()
            with f.open(p) as doc:
                pg=doc[args.page-1]; w,h=pg.rect.width,pg.rect.height
                clip=f.Rect(*(z*v/u for z,v,u in zip(xy,(w,h,w,h),dims)))
                sizes=[]; interior=[]; crossing=[]
                for block in pg.get_text('dict',flags=0)['blocks']:
                    for line in block.get('lines',[]):
                        for sp in line['spans']:
                            r=f.Rect(sp['bbox'])*pg.rotation_matrix
                            if sp['text'].strip() and clip.intersects(r):
                                sizes.append(sp['size'])
                                (interior if clip.contains(r) else crossing).append(sp['text'])
                r2['label_probe']={'crop_pt':[clip.width,clip.height], 'min_pt':min(sizes,default=None),
                                   'interior':' '.join(interior)[:3000],'edge_spans':crossing[:15]}
        save(d/(args.name+'.json'), r2)
        if args.ocr:
            output.with_suffix('.ocr.txt').write_bytes(run(['tesseract', output, 'stdout', '-l', args.ocr], 30))
        return r2


def probe(root, work, name, page):
    """Find inspectable physical geometry; candidates are not certified table rows."""
    f=fitz_module()
    need(f is not None, 'Geometry/table probe needs PyMuPDF; use crop for page image')
    m=load(work/'input_manifest.json')
    s=next((s for s in m['sources'] if s['file']==name and s['type']=='pdf'),None)
    path=contained(root,name)
    need(s and path.is_file() and sha(path)==s.get('sha256'), 'PDF source not registered, missing or changed')
    need(integer(page) and (not s.get('pages') or page<=s['pages']), 'Invalid physical page')
    with f.open(path) as d:
        need(not d.needs_pass and page<=len(d), 'PDF locked or invalid physical page')
        p=d[page-1]; w,h=p.rect.width,p.rect.height
        def region(q):
            q=(f.Rect(q)*p.rotation_matrix)&p.rect
            if q.is_empty: return None
            return [round(k/z,5) for k,z in zip(q,(w,h,w,h))]
        blocks=[]
        for x0,y0,x1,y1,txt,idx,kind in p.get_text('blocks',flags=f.TEXTFLAGS_BLOCKS | f.TEXT_PRESERVE_IMAGES):
            if kind==0 and txt.strip():
                blocks.append({'type':'text','box':region((x0,y0,x1,y1)),'text':txt.strip()[:750]})
            elif kind==1:
                blocks.append({'type':'embedded_image','box':region((x0,y0,x1,y1))})
        a={'source':name,'source_sha256':s['sha256'],'page':page,'rotation':p.rotation,
           'coordinate_system':'Visible page x0,y0,x1,y1 normalized from top-left','blocks':blocks[:250],
           'blocks_truncated':len(blocks)>250,'tables':[],
           'notice':'Layout/table candidates only. Recheck merged cells, panel boundaries, signs, units and caption against the rendered physical page.'}
        try:
            fn=getattr(p,'find_tables',None)
            if fn:
                for t in fn().tables[:12]:
                    a['tables'].append({'box':region(t.bbox),'rows':t.row_count,'cols':t.col_count,
                                        'candidate_cells':[row[:30] for row in t.extract()[:40]]})
            else:
                a['table_warning']='This PyMuPDF version has no find_tables(); read table via page render.'
        except Exception as e:
            a['table_warning']=str(e)
    return a
