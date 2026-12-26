"""Real template slots; selective movement without regenerating a chart or flattening a group."""
from copy import deepcopy
from uuid import uuid4

from pptx.oxml.ns import qn
from pptx.util import Pt
from pptx.enum.shapes import PP_PLACEHOLDER as PH
from lxml import etree

from core import check
from office import ph_kind, rect, xfrm, shape_sig


def attach_frame(shape, slot):
    """Equivalent to filling a native graphicFrame on the layout. Keep original slot semantics."""
    check(ph_kind(slot) in (PH.OBJECT, PH.CHART if shape.has_chart else PH.TABLE),
          'chart/table 仅填 OBJECT 或对应的原生图/表槽')
    nv = shape._element.find(qn('p:nvGraphicFramePr')).find(qn('p:nvPr'))
    nv.append(deepcopy(next(slot._element.iter(qn('p:ph')))))
    # Move to the placeholder's z-order. Never reuse a deleted shape ID here.
    slot._element.addprevious(shape._element)
    slot._element.getparent().remove(slot._element)


def slide_number(slot,size=None):
    check(ph_kind(slot)==PH.SLIDE_NUMBER and not slot.text_frame.text.strip(),
          'number 只可启用空页码占位符，已有动态域请 keep')
    p=slot.text_frame.paragraphs[0]._p
    f=etree.Element(qn('a:fld'),id='{'+str(uuid4()).upper()+'}',type='slidenum')
    if size is not None:
        etree.SubElement(f,qn('a:rPr'),sz=str(round(size*100)))
    etree.SubElement(f,qn('a:t')).text='‹#›'
    p.insert(1 if p.find(qn('a:pPr')) is not None else 0, f)


def move(sh, dest):
    check(sh._element.getparent().tag==qn('p:spTree') and not sh.rotation and not sh.is_placeholder,
          'place 仅移动顶层未旋转普通对象；占位符优先 inherit_geometry')
    old = rect(sh)
    check(None not in old and min(old[2:])>0 and xfrm(sh) is not None,'原对象没有有效的显式几何')
    frame = list(dest)
    if sh.has_table:
        check(all(abs(a-b)<.01 for a,b in zip(dest[2:],old[2:])), '表格仅允许平移，不改列宽行高')
        frame[2:]=old[2:]
    if sh._element.tag in (qn('p:pic'),qn('p:grpSp')):
        # No aspect distortion. Keep group chOff/chExt and its descendants intact.
        scale=min(dest[2]/old[2],dest[3]/old[3])
        for i in (0,1):
            frame[2+i]=old[2+i]*scale
            frame[i]+=(dest[i+2]-frame[i+2])/2
    check(sh._element.tag in (qn('p:sp'),qn('p:pic'),qn('p:grpSp')) or sh.has_chart or sh.has_table,
          'place 不改连接符、视频等对象')
    before = shape_sig(sh,{})
    for name, val in zip(('left','top','width','height'),frame):
        if sh.has_table and name in ('width','height'):
            continue
        setattr(sh,name,Pt(val))
    actual=rect(sh)
    check(all(abs(x-y)<.01 for x,y in zip(frame,actual)), '原位几何修改失败')
    return {'original_pt':old,'requested_pt':dest,'placed_pt':actual,'before_sha256':before,'after_sha256':shape_sig(sh,{})}
