"""Figure planning and export checks. Never replace a preview with a reconstruction."""
from hashlib import sha256
from io import BytesIO

import pymupdf as pdf
from PIL import Image, ImageChops, ImageStat
from core import check


def edges(p, clip):
    # Detect a boundary splitting a line of text. Font ascent boxes can over-report.
    full=clip*p.derotation_matrix
    hits=[]
    spans=[]
    for b in p.get_text('dict',flags=0)['blocks']:
        for line in b.get('lines',[]):
            bb=pdf.Rect(line['bbox'])
            if not bb.intersects(full):
                continue
            parts=[s for s in line['spans'] if s['text'].strip()]
            spans.extend((s['size'],s['text'][:36]) for s in parts if pdf.Rect(s['bbox']).intersects(full))
            if not (bb in (full+(-.5,-.5,.5,.5))) and parts:
                hits.append({'line':''.join(s['text'] for s in parts)[:66],
                             'xyxy':[round(x,1) for x in bb*p.rotation_matrix]})
    return hits,sorted(spans)


def advise(args):
    from office import catalog,open_deck
    from render import guard_crop
    with pdf.open(args.pdf) as doc:
        check(1<=args.page<=len(doc),'文件页码越界')
        p=doc[args.page-1]
        rect=pdf.Rect(args.clip) if args.clip else p.rect
        guard_crop(p,rect,args.pdf.name)
        hits,spans=edges(p,rect)
        # Show vector extents instead of interpreting the graph or guessing a caption boundary.
        paints=p.get_bboxlog()
        print('显示坐标 pt；clip',list(rect),'旋转',p.rotation)
        for tag in ('fill-image','fill-path','stroke-path'):
            boxes=[pdf.Rect(b)*p.rotation_matrix for k,b in paints if k==tag and rect.intersects(pdf.Rect(b)*p.rotation_matrix)]
            if boxes:
                print(tag,len(boxes),'前4框',[[round(x,1) for x in b] for b in boxes[:4]])
        print('疑切行',hits[:10],'最小源字',[(round(n,1),s) for n,s in spans[:6]])
    if spans:
        factor=args.floor/spans[0][0] if spans[0][0]>0 else None
        if factor:
            print('达到下限所需最小净宽高约',round(rect.width*factor,1),round(rect.height*factor,1),'pt，取整应留余量')
    if args.template:
        opts=[]
        for i,l in enumerate(catalog(open_deck(args.template))['layouts'],1):
            for o in l['objects']:
                if o['ph'] is None or (o.get('ph_type') or '').split(' ')[0] not in ('PICTURE','OBJECT'):
                    continue
                x,y,w,h=o['box_pt']
                if None in (x,y,w,h) or min(w,h)<=0:
                    continue
                factor=min(w/rect.width,h/rect.height)
                low=round(factor*spans[0][0],2) if spans else None
                opts.append((factor, f"L{i} ph={o['ph']} {l['name']} {w}×{h} → 最小约 {low} pt"))
        print('纯几何降序（非授权或视觉结论；位图/转曲字无法判字号）')
        for _,s in sorted(opts,reverse=True)[:16]:
            print(s)


def raster_witness(page, px, image, placed, pdf_images, overlap):
    """For an opaque, uncropped input: compare the decoded image and actual final page paint separately."""
    with Image.open(BytesIO(image)) as im:
        if im.mode not in ('RGB','L') or 'transparency' in im.info or im.width*im.height>18000000:
            return {'state':'skip_alpha_color_or_size'}
        if min(im.size)<12:
            return {'state':'skip_icon'}
        ref=im.convert('RGB')
    info=max(pdf_images,key=lambda z:overlap(placed,z['bbox']),default=None)
    if not info or overlap(placed,info['bbox'])<.72:
        return {'state':'no_image_box'}
    xref=info.get('xref')
    out={'state':'sampled','xref':xref,'decoded_rgb_equal':None,
         'source_rgb_sha256':sha256(ref.tobytes()).hexdigest(),'source_wh':list(ref.size)}
    if xref and info['colorspace'] in (1,3) and info['width']*info['height']<=18000000:
        raw=pdf.Pixmap(page.parent,xref)
        if not raw.alpha and raw.n in (1,3):
            rgb=raw.samples if raw.n==3 else Image.frombytes('L',(raw.width,raw.height),raw.samples).convert('RGB').tobytes()
            out['pdf_rgb_sha256']=sha256(rgb).hexdigest()
            out['pdf_wh']=[raw.width,raw.height]
            out['decoded_rgb_equal']=(out['pdf_rgb_sha256']==out['source_rgb_sha256'] and out['source_wh']==out['pdf_wh'])
    # The preview may show an opaque annotation even though every embedded byte survived.
    x,y,r,b=info['bbox']
    sx,sy=px.width/page.rect.width,px.height/page.rect.height
    region=(round(x*sx),round(y*sy),round(r*sx),round(b*sy))
    w,h=region[2]-region[0],region[3]-region[1]
    if min(w,h)<60 or min(region)<0 or region[2]>px.width or region[3]>px.height:
        out['state']='skip_preview_extent'
        return out
    page_image=Image.frombytes('RGB',(px.width,px.height),px.samples)
    sample=page_image.crop(region)
    dims=(min(240,w//2),min(240,h//2))
    delta=ImageChops.difference(ref.resize(dims,Image.Resampling.BILINEAR),sample.resize(dims,Image.Resampling.BILINEAR))
    scores=[]
    for j in range(6):
        for i in range(6):
            bounds=(i*dims[0]//6,j*dims[1]//6,(i+1)*dims[0]//6,(j+1)*dims[1]//6)
            scores.append((sum(ImageStat.Stat(delta.crop(bounds)).mean)/3,[i,j]))
    # A tiny patch can hide one sign without moving a 6x6 average. Also
    # sample later paint intersections, only where we can locate the image draw.
    paints=page.get_bboxlog()
    first=next((n for n,(k,bb) in enumerate(paints) if k=='fill-image' and overlap(bb,info['bbox'])>.99),None)
    local=[]
    if first is not None:
        for n,(kind,bb) in enumerate(paints[first+1:],first+1):
            box=pdf.Rect(bb) & pdf.Rect(info['bbox'])
            if kind not in ('fill-path','fill-image','fill-text') or box.width<4 or box.height<4:
                continue
            bounds=tuple(round((c-origin)*length/span) for c,origin,length,span in
                         zip(box,(x,y,x,y),dims+dims,(r-x,b-y,r-x,b-y)))
            if min(bounds[2]-bounds[0],bounds[3]-bounds[1])<3:
                continue
            diff=sum(ImageStat.Stat(delta.crop(bounds)).mean)/3
            if diff>34:
                local.append({'paint':n,'type':kind,'xyxy':[round(c,1) for c in box],'mae':round(diff,2)})
                if len(local)>=6:
                    break
    out['later_paint_deltas']=local
    high,tile=max(scores)
    out.update(preview_region_px=region,mean_abs_rgb=round(sum(ImageStat.Stat(delta).mean)/3,2),
               max_tile_mae=round(high,2),tile_xy=tile)
    return out
