"""Explicit, whole-deck re-templating. Keep presentation, slide IDs and notes lineage.

The objects from target form a read-only subgraph during save; the resulting
package is reopened and checked against target. Never transplant a sample slide.
"""
from copy import deepcopy
from pathlib import PurePosixPath
from core import need, text


def kind(rel):
    return rel.reltype.rsplit('/',1)[-1]


def mount(prs, target, plan):
    from pptx.opc.packuri import PackURI
    from pptx.oxml.ns import qn
    need(text(plan['remount']), 'remount must state authorization and reason for replacing the entire design')
    edits=[p for p in plan['pages'] if p.get('reuse')]
    need(edits and all(p.get('preserve') is False and type(p.get('layout')) is int and text(p.get('edit_reason')) for p in edits),
         'remount: reuse requires preserve:false, target layout ID and edit_reason on each adapted page; never combine with a frozen page')
    size_changed=(prs.slide_width,prs.slide_height)!=(target.slide_width,target.slide_height)
    need(not size_changed or not any(p.get('keep') for p in edits), 'remount: no unscaled kept shapes when the canvas changes')
    need(not target._element.xpath('./p:embeddedFontLst'), 'Embedded target fonts not supported by remount')
    # Reject links to sample pages, external dependencies or active content.
    roots={'slideMaster','theme','tableStyles'}
    deps=set()
    def visit(rel):
        need(not rel.is_external and kind(rel) in roots|{'slideLayout','image','themeOverride'},
             f'Unsupported target design dependency: {kind(rel)}')
        part=rel.target_part
        if part in deps: return
        deps.add(part)
        for child in part.rels.values(): visit(child)
    for rel in target.part.rels.values():
        if kind(rel) in roots: visit(rel)
    dest=prs._element.get_or_add_sldMasterIdLst()
    for el in list(dest): dest.remove(el)
    for key,rel in list(prs.part.rels.items()):
        if kind(rel) in roots: prs.part.drop_rel(key)
    for el in target._element.get_or_add_sldMasterIdLst():
        rel=target.part.rels[el.rId]; new=deepcopy(el)
        new.set(qn('r:id'),prs.part.relate_to(rel.target_part,rel.reltype)); dest.append(new)
    for rel in target.part.rels.values():
        if kind(rel) in {'theme','tableStyles'}: prs.part.relate_to(rel.target_part,rel.reltype)
    for name in ('sldSz','defaultTextStyle'):
        a=prs._element.find(qn('p:'+name)); b=target._element.find(qn('p:'+name))
        if a is not None and b is not None: prs._element.replace(a,deepcopy(b))
        elif b is not None: prs._element.insert_element_before(deepcopy(b),'p:modifyVerifier','p:extLst')
        elif a is not None: prs._element.remove(a)
    # Detach all former layouts before looking for media name conflicts. Pages
    # not in the plan are dropped in assemble(). Layout connections are implicit.
    for sl in prs.slides:
        for k,rel in list(sl.part.rels.items()):
            if kind(rel) in ('slideLayout','themeOverride'): sl.part.drop_rel(k)
    prior=set(prs.part.package.iter_parts())-deps
    taken={str(x.partname).casefold() for x in prior}
    names=taken|{str(x.partname).casefold() for x in deps}
    for x in sorted(deps,key=lambda x:x.partname):
        if str(x.partname).casefold() in taken:
            path=PurePosixPath(x.partname); i=1
            while True:
                name=str(path.with_name(f'mounted{i}_{path.name}'))
                if name.casefold() not in names: break
                i+=1
            x.partname=PackURI(name); names.add(name.casefold())


def reset_slide(sl,layout,keep):
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    need(not any(sh.is_placeholder for sh in keep),'remount: do not carry old design placeholders into a new layout')
    need(not sl._element.xpath('./p:timing|./p:transition'), 'remount: existing animation/transition not supported')
    need(sl._element.get('show') not in ('0','false'), 'remount: hidden start page requires separate review')
    for sh in list(sl.shapes):
        if sh not in keep: sh._element.getparent().remove(sh._element)
    for xp in ('./p:cSld/p:bg','./p:clrMapOvr'):
        for el in sl._element.xpath(xp): el.getparent().remove(el)
    sl._element.attrib.pop('showMasterSp',None)
    sl.part.relate_to(layout.part,RT.SLIDE_LAYOUT)
    sl.shapes.clone_layout_placeholders(layout)
