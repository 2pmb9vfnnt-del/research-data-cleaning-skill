"""Recover protected pixels after a real image edit. Only for registered flat material surfaces."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile
import shutil


def require(ok, error):
    if not ok:
        raise ValueError(error)


def run(a):
    import numpy as np
    from PIL import Image, ImageFilter
    pins = {}
    def load(path, key, binary=False):
        pins[key] = sha256(path.read_bytes()).hexdigest()
        with Image.open(path) as im:
            require(im.format=='PNG' and not im.is_animated and im.width*im.height<=12000000,
                    key+': use one PNG up to 12MP')
            require(not im.info.get('icc_profile') and im.getexif().get(274,1)==1,
                    key+': normalize orientation and color space first')
            if binary:
                require(im.mode in ('L','1') and 'transparency' not in im.info and im.size==src.size,
                        key+': expected full-size grayscale binary mask')
                v=np.asarray(im.convert('L'));require(((v==0)|(v==255)).all(),key+': ambiguous mask')
                return v==255
            require(im.mode in ('RGB','RGBA') and 'transparency' not in im.info,
                    key+': use 8-bit RGB or RGBA')
            require(path.read_bytes()[24]==8,key+': require 8 bits per channel')
            return im.convert('RGBA')
    src=load(a.source,'source');gen=load(a.returned,'returned');initial=gen.size
    if gen.size!=src.size:
        require(a.fit and abs((gen.width*src.height)/(src.width*gen.height)-1)<=.003,
                'align to source dimensions first; never stretch a different composition')
        gen=gen.resize(src.size, Image.Resampling.LANCZOS)
    zone=load(a.mask,'editable',True)
    if a.protect:
        zone &= ~load(a.protect,'protected',True)
    require(0<zone.sum()<zone.size,'empty mask or no protection; white = editable')
    require(0<=a.inset<=12 and 1<=a.tolerance<=80,'invalid inset or tolerance')
    orig=np.asarray(src);candidate=np.asarray(gen);res=orig.copy()
    require((orig[:,:,3][zone]==255).all(),'exclude transparent and antialiased source pixels')
    core=zone.copy()
    if a.inset:
        core=np.array(Image.fromarray(zone.astype('uint8')*255).filter(ImageFilter.MinFilter(1+2*a.inset)))==255
    require(core.sum()>=16,'not enough interior; use layered editing')
    require((candidate[:,:,3][core]==255).all(),'edited interior contains transparency')
    def middle(v):return np.rint(np.median(v,axis=0)).astype('int16')
    surface=candidate[:,:,:3][core].astype('int16');sample=middle(surface)
    target=middle(orig[:,:,:3][zone]) if a.target=='source' else np.array(list(bytes.fromhex(a.target[1:])),dtype='int16')
    # Only low-contrast appearance from one approved non-data face. No new outlines.
    residual=surface-sample
    ok=(np.abs(residual).max(axis=1)<=a.tolerance)
    require(ok.mean()>=.95,'interior heterogeneous or misregistered; inspect, do not raise tolerance to hide it')
    keep=core.copy();keep[core]=ok
    corrected=target+residual[ok]
    require(((corrected>=0)&(corrected<=255)).all(),'correction would clip RGB; inspect')
    # Rim and excluded candidates inside the authorized matte fill use its base color.
    rgb=res[:,:,:3];rgb[zone]=target;rgb[keep]=corrected.astype('uint8')
    require((res[~zone]==orig[~zone]).all() and (res[:,:,3]==orig[:,:,3]).all(),'protected pixel changed')
    changed=int((res!=orig).any(2).sum());require(changed,'no change; use original and report it')
    report=dict(inputs=pins,source_size=src.size,return_size=initial,target=a.target,
                inset=a.inset,tolerance=a.tolerance,source_median=middle(orig[:,:,:3][zone]).tolist(),
                return_median=sample.tolist(),output_median=middle(rgb[zone]).tolist(),
                protected=int((~zone).sum()),protected_changed=0,changed=changed,
                candidate_samples=int(keep.sum()),target_fill=int(zone.sum()-keep.sum()),
                nonflat_samples=int((residual[ok]!=0).any(1).sum()),
                scope='pixel check only; confirm authorization, alignment, identity, seams and actual adoption separately')
    if a.verify:
        dest=a.dest;require(dest.is_dir(),'expected existing result')
    else:
        require(not a.dest.exists(),'use an unused destination');a.dest.parent.mkdir(parents=True,exist_ok=True)
        dest=Path(tempfile.mkdtemp(dir=a.dest.parent))
    try:
        out=dest/'surface.png';log=dest/'audit.json'
        if not a.verify:Image.fromarray(res).save(out)
        with Image.open(out) as image:
            require(image.format=='PNG' and image.mode=='RGBA' and not image.is_animated and
                    np.array_equal(np.asarray(image),res),'final pixels differ')
        report['output_sha256']=sha256(out.read_bytes()).hexdigest()
        text=json.dumps(report,ensure_ascii=False,indent=2)+'\n'
        if a.verify:require(log.read_bytes()==text.encode(),'record differs')
        else:
            log.write_bytes(text.encode());dest.rename(a.dest)
        print('verified' if a.verify else 'built',changed,'changed; protected unchanged',report['protected'],
              'return / output median',report['return_median'],report['output_median'])
    finally:
        if not a.verify and dest.exists():shutil.rmtree(dest)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('source','returned','mask','dest'):p.add_argument(k,type=Path)
    p.add_argument('--protect',type=Path);p.add_argument('--target',required=True,help='source or #RRGGBB')
    p.add_argument('--inset',type=int,default=2);p.add_argument('--tolerance',type=int,default=16)
    p.add_argument('--fit',action='store_true');p.add_argument('--verify',action='store_true')
    a=p.parse_args()
    if not re.fullmatch(r'source|#[a-fA-F0-9]{6}',a.target):p.error('expected source or #RRGGBB')
    try:run(a)
    except (ImportError,ValueError,OSError,IndexError) as ex:p.error(str(ex))
