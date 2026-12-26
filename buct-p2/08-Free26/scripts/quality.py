"""Real Office conversion, physical PDF checks, and prospective QA evidence."""
from __future__ import annotations
import os
import shutil
import tempfile
from pathlib import Path
from core import need, norm, now, run, save, sha
from sources import fitz_module, pdf_meta, pdf_png, pdf_text


def font_probe(inventory):
    # Theme fonts are candidates. Exact on-slide substitutions are not inferred from fc-match.
    fams=sorted({f for t in inventory['themes'] for k in ('major','minor','east_asian') for f in t[k]})
    if not shutil.which('fc-match'):
        return {'status':'unavailable','candidates':fams}
    records=[]
    for f in fams:
        try:
            m=run(['fc-match','-f','%{family}',f],3).decode(errors='replace')
            records.append({'theme':f,'system_match':m,'exact':f.casefold() in {x.strip().casefold() for x in m.split(',')}})
        except Exception as e:
            records.append({'theme':f,'warning':str(e)})
    return {'status':'advisory','matches':records}


def located(lines, text, slot):
    """Unique consecutive PDF lines, literal except whitespace; not ink bounds."""
    target=''.join(text.split()); x,y,r,b=slot
    hits=[]
    for i,ln in enumerate(lines):
        a,t,c,d=ln['box_pt']
        if not (x-2<=a<=r and y-3<=t<=b): continue
        part=''
        for j in range(i,len(lines)):
            part+=''.join(lines[j]['text'].split())
            if not target.startswith(part): break
            if part==target:
                boxes=[line['box_pt'] for line in lines[i:j+1]]
                hits.append([fn(vals) for fn,vals in zip((min,min,max,max),zip(*boxes))])
                break
    return hits[0] if len(hits)==1 else None


def layout_probes(log,lines,extent,paths,issues):
    boxes=log['boxes']; texts={o['role']:o['text'] for o in log['objects'] if o['kind']=='text'}
    collisions=[]; tables=[]
    for pair in log.get('collisions',[]):
        role=pair['role']; z=extent(pair['other_box'])
        hit=located(lines,texts[role],extent(boxes[role])) if role in texts else None
        overlaps=None if not hit else (max(z[0],hit[0])<min(z[2],hit[2]) and max(z[1],hit[1])<min(z[3],hit[3]))
        collisions.append(dict(pair,line_bounds_pt=hit,bounds_intersect_other_slot=overlaps))
    # Only claim a border measurement if the top and the expected number of
    # consecutive full-width horizontal rules can be found. Include native growth.
    media=[o for o in log['objects'] if o['kind'] in ('table','chart','image')]
    for i,o in enumerate(media,1):
        if o['kind']!='table': continue
        name=f'visual {i}'; label=name+' caption'; sh=o['shape']
        x,y,r,b=extent(boxes[name]); cap=extent(boxes[label]); hit=located(lines,texts[label],cap)
        rules=sorted({round(d['rect'].y0,2) for d in paths if d.get('color') is not None and
                      abs(d['rect'].x0-x)<2 and abs(d['rect'].x1-r)<2 and d['rect'].height<.25 and d['rect'].y0>=y-1})
        n=len(o['cells']); bottom=rules[n] if len(rules)>n and abs(rules[0]-y)<1 else None
        gap=round(hit[1]-bottom,2) if hit and bottom is not None else None
        tables.append(dict(shape=sh,bottom_rule_pt=bottom,caption_box_pt=hit,gap_pt=gap,allocated_bottom_pt=round(b,2)))
        if bottom is not None and bottom>b+1:
            issues.append(f'Table {sh}: PDF bottom rule {bottom} pt exceeds allocated area ending at {b:.2f} pt; check native row growth')
        if gap is not None and gap<2:
            issues.append(f'Table {sh}: only {gap} pt from PDF bottom rule to caption; inspect overlap and reflow')
        if hit and (hit[0]<cap[0]-1 or hit[2]>cap[2]+1 or hit[3]>cap[3]+1):
            issues.append(f'Table {sh}: PDF caption extends outside its slot; check wrapping')
        if gap is None and o.get('compact'):
            issues.append(f'Table {sh}: compact table/description clearance unavailable; inspect rendered rows and caption')
    return tables,collisions


def legend_key(ln,paths,chart_left):
    # A repeated category name in the lower band is not proof of a legend.
    x,y,_,b=ln['box_pt']; pt=ln['min_pt']; found=[]
    for d in paths:
        q=d['rect']; fill=d.get('fill')
        if (fill and len(fill)==3 and chart_left-1<=q.x0 and -.5<=x-q.x1<=pt*.6
                and y<=(q.y0+q.y1)/2<=b and .3*pt<=q.width<=pt and abs(q.width-q.height)<1):
            rgb=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in fill]
            found.append(dict(box_pt=[round(v,2) for v in q],rgb=[round(v*255) for v in fill],
                              luminance=round(sum(a*w for a,w in zip(rgb,(.2126,.7152,.0722))),4)))
    return found[0] if len(found)==1 else None


def measure(page, log, sizes, lines, issues):
    # PDF /ActualText may recover the exact sentence even when all printed glyphs are .notdef.
    missing=sum(gid==0 and not chr(cp).isspace() for sp in page.get_texttrace()
                for cp,gid,*_ in sp['chars'] if 0<=cp<=0x10ffff)
    if missing:
        issues.append(f'{missing} non-space glyphs with ID 0 in PDF; check missing glyphs and font fallback')
    images=[[round(v,2) for v in im['bbox']] for im in page.get_image_info()]
    def extent(box):
        x,y,w,h=[v*z for v,z in zip(box,sizes*2)]
        return [x,y,x+w,y+h]
    # Locate contiguous title lines in extraction order; do not infer exact ink bounds.
    title=next((o['text'] for o in log['objects'] if o.get('role')=='title'), '')
    target=norm(title); bbox=None
    for i in range(len(lines)):
        part=''
        for j in range(i,len(lines)):
            part+=norm(lines[j]['text'])
            if not target or not target.startswith(part): break
            if part==target:
                boxes=[ln['box_pt'] for ln in lines[i:j+1]]
                bbox=[fn(v) for fn,v in zip([min,min,max,max],zip(*boxes))]
                break
        if bbox: break
    if bbox:
        x,y,r,b=extent(log['boxes']['title'])
        if max(x-bbox[0],y-bbox[1],bbox[2]-r,bbox[3]-b)>3:
            issues.append(f'Title text outside slot in PDF: {bbox} vs {[round(z,1) for z in (x,y,r,b)]} pt; shorten or change layout')
    else:
        issues.append('Title bounds unavailable from consecutive PDF lines; inspect actual slide')
    legends=[]; paths=[]
    if any(o['kind'] in ('table','chart') for o in log['objects']):
        try: paths=page.get_drawings()
        except Exception as e: issues.append(f'PDF vector probes unavailable: {e}')
    tables,collisions=layout_probes(log,lines,extent,paths,issues)
    for o in log['objects']:
        if o['kind']=='chart' and len(o['cells'][0])>2:
            # A table elsewhere on the page may repeat the series names. Look only near
            # the bottom of this chart, where we place its legend, not in global PDF text.
            x,y,r,b=extent(o['box'])
            band=[ln for ln in lines if ln['box_pt'][0]>=x-2 and ln['box_pt'][2]<=r+2
                  and ln['box_pt'][1]>=b-(b-y)/3 and ln['box_pt'][3]<=b+2]
            compact=lambda s: ''.join(s.split())
            keys=[]
            for label in o['cells'][0][1:]:
                matches=[ln for ln in band if compact(ln['text'])==compact(label)]
                legends.append({'shape':o['shape'],'label':label,'candidate_lines':matches})
                if len(matches)!=1:
                    issues.append(f"Chart {o['shape']}: inspect legend {label!r}; expected one separate line in lower chart band, found {len(matches)}")
                elif matches[0]['min_pt']<11.95:
                    issues.append(f"Chart {o['shape']}: legend {label!r} below 12 pt in PDF; inspect actual readability")
                elif matches[0]['min_pt']<o.get('chart_pt',0)-.1:
                    issues.append(f"Chart {o['shape']}: legend {label!r} smaller than requested {o['chart_pt']} pt in PDF")
                if len(matches)==1 and o.get('chart') in ('bar','column'):
                    key=legend_key(matches[0],paths,x); legends[-1]['key_candidate']=key
                    if key is None:
                        issues.append(f"Chart {o['shape']}: no unique square key beside {label!r}; check actual legend")
                    else:
                        keys.append((label,key['luminance']+.05))
            for j,(name,u) in enumerate(keys):
                for label,v in keys[:j]:
                    ratio=max(u,v)/min(u,v)
                    if ratio<1.5:
                        issues.append(f"Chart {o['shape']}: similar grayscale keys {label!r}/{name!r} ({ratio:.2f}:1); check series identification beyond color")
        if o['kind']=='image' and o.get('box'):
            expected=extent(o['box'])
            if not any(max(abs(a-b) for a,b in zip(expected,box))<=2 for box in images):
                issues.append(f"Image shape {o['shape']}: no PDF image at expected frame; check placement or rasterization")
    from ink import contrast,check_boxes,column_probe
    columns=[column_probe(ob,extent(ob['box']),legends,lines,paths,issues) for ob in log['objects'] if ob.get('chart')=='column']
    try: measured=contrast(page,issues)
    except Exception as e:
        measured=None; issues.append(f'PDF color probe unavailable: {e}')
    return {'column_probes':columns,'contrast_samples':measured,'text_probes':check_boxes(log,lines,extent,located,issues),'glyph_id_zero':missing,'title_box_pt':bbox,'image_boxes_pt':images,'legend_probes':legends,'table_probes':tables,'collision_probes':collisions,'lines':lines}


def mismatch(pdf, n, log):
    f=fitz_module(); issues=[]; sizes=[]; embedded=set(); minsz=None; geometry=None; lines=[]
    if f:
        with f.open(pdf) as d:
            page=d[n-1]; sizes=[round(page.rect.width,2),round(page.rect.height,2)]
            tx=page.get_text(sort=True)
            for font in page.get_fonts(): embedded.add(font[3])
            for block in page.get_text('dict',flags=f.TEXTFLAGS_DICT & ~f.TEXT_PRESERVE_IMAGES)['blocks']:
                for line in block.get('lines',[]):
                    lines.append({'text':''.join(sp['text'] for sp in line['spans']),
                                  'min_pt':round(min((sp['size'] for sp in line['spans'] if sp['text'].strip()),default=0),2),
                                  'box_pt':[round(z,2) for z in line['bbox']]})
                    for sp in line['spans']:
                        if sp['text'].strip():
                            minsz=min(minsz or sp['size'],sp['size'])
                            x,y,r,b=sp['bbox']
                            if x<-1 or y<-1 or r>sizes[0]+1 or b>sizes[1]+1:
                                issues.append(f'Text box crosses PDF page bounds: {sp["text"][:65]}')
            geometry=measure(page,log,sizes,lines,issues)
    else:
        tx=pdf_text(pdf,n)
        if shutil.which('pdffonts'):
            table=run(['pdffonts','-f',n,'-l',n,pdf],10).decode(errors='replace')
            embedded={ln.split()[0] for ln in table.splitlines()[2:] if ln.strip()}
    for phrase in log.get('required_pdf_text',[]):
        if ''.join(phrase.split()) not in ''.join(tx.split()):
            issues.append(f'Required literal not located in PDF: {phrase[:120]!r}; verify actual layout and text')
    norm_p=norm(tx)
    # Use literal localized runs when sort=True interleaves unrelated columns.
    located_ids={z['shape'] for z in (geometry or {}).get('text_probes',[]) if z['pdf_box_pt']}
    localized={part for o in log['objects'] if o['shape'] in located_ids and o['kind']=='text' for part in [o['text'],*o['text'].splitlines()]}
    misses=[]
    for st in dict.fromkeys(log['texts']):
        stn=norm(st)
        if not stn or stn in norm_p or st in localized:
            continue
        # Multicolumn or bi-di extraction sometimes reorders text; do not call it clipped automatically.
        misses.append(st[:115])
    if misses:
        issues.append(f'{len(misses)} planned text run(s) not found by PDF extraction; visually check for clipping, transformation, or extraction order')
    if '\ufffd' in tx:
        issues.append('PDF text contains replacement characters; inspect glyphs and encoding')
    return {'issues':list(dict.fromkeys(issues)), 'unmatched_text':misses[:30], 'pdf_fonts':sorted(embedded),
            'minimum_extracted_span_pt':round(minsz,2) if minsz else None, 'size_pt':sizes or None,'geometry':geometry}


def preview(work, out, report, inventory, args):
    pdf=out/'talk.pdf'; d=out/'previews'; d.mkdir(exist_ok=True)
    record={'generated_at':now(),'status':'failed','pptx_sha256':sha(out/'talk.pptx'),
            'build_sha256':sha(out/'build_report.json'),'template_sha256':report['template_sha256'],
            'pages':[], 'font_probe':font_probe(inventory), 'font_substitutions':None,
            'note':'PDF-reported fonts and theme font probe are advisory; substitutions require actual inspection.'}
    try:
        if args.pdf:
            need(not args.cjk_fallback,'Font fallback requires a new LibreOffice conversion')
            need(args.renderer and args.renderer_version and args.deck_sha==record['pptx_sha256'] and args.trace,
                 'External PDF requires actual renderer name/version, source deck hash and command/trace description')
            ext=Path(args.pdf).resolve()
            need(ext.is_file() and ext!=pdf.resolve(), 'Supply the actual external PDF from work, not the output path')
            shutil.copyfile(ext,pdf)
            record.update(renderer=args.renderer,version=args.renderer_version,command_trace=args.trace,provenance='declared-external-conversion')
        else:
            app=args.soffice or shutil.which('soffice') or shutil.which('libreoffice')
            need(app, 'No Office renderer on PATH; use the environment-declared converter or render externally')
            # Both calls are headless with fresh profiles; no shared desktop instance.
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                root=Path(tmp)
                def office(profile):
                    return [app,'--headless','-env:UserInstallation='+(root/profile).as_uri()]
                version=run(office('probe')+['--version'],15).decode(errors='replace').strip()
                need(version, 'Could not determine actual Office renderer version')
                record.update(renderer=Path(app).name,version=version,provenance='direct-subprocess',
                              command_trace='headless convert-to pdf:impress_pdf_Export; isolated user profile')
                env=None
                if args.cjk_fallback:
                    from xml.sax.saxutils import escape
                    f=fitz_module(); need(f,'CJK fallback needs PyMuPDF')
                    font=f.Font('cjk'); folder=root/'fonts'; folder.mkdir()
                    path=folder/'cjk.ttf'; path.write_bytes(font.buffer)
                    conf=root/'fonts.conf'
                    conf.write_text(f'<fontconfig><dir>{escape(str(folder))}</dir>'
                                    f'<cachedir>{escape(str(root/"cache"))}</cachedir></fontconfig>',encoding='utf-8')
                    env=dict(os.environ,FONTCONFIG_FILE=str(conf))
                    record['fallback_requested']={'provider':'PyMuPDF Font(cjk)','name':font.name,'sha256':sha(path),
                         'scope':'temporary Fontconfig for conversion only; verify all fonts and layout again'}
                env_out=run(office('export')+['--convert-to','pdf:impress_pdf_Export',
                             '--outdir',out.resolve(),(out/'talk.pptx').resolve()],args.timeout,env=env)
            record['converter_stdout']=env_out.decode(errors='replace')[-500:]
        need(pdf.is_file() and pdf.stat().st_size>0, 'Renderer produced no PDF')
        ct, tool=pdf_meta(pdf); record.update(pdf_sha256=sha(pdf), pdf_pages=ct, pdf_check_backend=tool)
        need(ct==len(report['pages']), f'PDF has {ct} pages, expected {len(report["pages"])}')
        for n,l in enumerate(report['pages'],1):
            blob, tool=pdf_png(pdf,n,144); file=d/f'p{n:03}.png'; file.write_bytes(blob)
            a=mismatch(pdf,n,l)
            if a['size_pt'] and any(abs(x-y)>2 for x,y in zip(a['size_pt'],report['size_pt'])):
                a['issues'].append('PDF slide dimensions differ from editable slide size')
            record['pages'].append(dict(a,page=n,file=file.relative_to(out).as_posix(),sha256=sha(file),rasterizer=tool))
        record['status']='rendered'
    except Exception as e:
        record['error']=str(e)
    save(out/'render_record.json',record)
    return record
