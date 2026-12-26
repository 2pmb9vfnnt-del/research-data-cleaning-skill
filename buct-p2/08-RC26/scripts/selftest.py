#!/usr/bin/env python3
"""Synthetic, local fixtures. No official inputs, no simulated successful Office render."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from core import load, save, sha
from sources import fitz_module


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('empty_directory',type=Path)
    ap.add_argument('--soffice',help='Optional real LibreOffice executable for native render check')
    a=ap.parse_args(); r=a.empty_directory.resolve(); r.mkdir(parents=True,exist_ok=True)
    assert not list(r.iterdir()),'Expected a new directory'
    inp=r/'input'; w=r/'work'; out=r/'out'; inp.mkdir()
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE
    f=fitz_module(); assert f is not None,'Fixture generation needs PyMuPDF'
    d=f.open(); p=d.new_page(width=420,height=340)
    p.insert_text((30,35),'A fabricated paper for an engineering test')
    p.insert_text((30,63),'Methods: compare three rows under one synthetic condition.')
    p.insert_text((30,278),'Figure 1. A fabricated schematic, not an experiment.')
    p.draw_rect(f.Rect(80,100,320,250),color=(0,0,0.4)); p.draw_line((120,180),(275,165),color=(0,0.45,0.2),width=7)
    p=d.new_page(width=420,height=340)
    for i,s in enumerate(['Table 1. Synthetic readings in mm','Run | Readout (mm)','A | 2.5','B | 4.0','C | 5.25']):p.insert_text((30,45+i*21),s)
    d.save(inp/'paper.pdf'); d.close()
    (inp/'support.tsv').write_text('limitation\tone synthetic condition, no external validity\n',encoding='utf-8')
    p=Presentation(); p.slide_width=Inches(13.333); p.slide_height=Inches(7.5)
    layout=p.slide_layouts[5]  # Title Only in this synthesized fixture
    from copy import deepcopy
    art=Presentation().slides.add_slide(layout).shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE,Inches(11.6),Inches(6.97),Inches(1.4),Inches(.30))
    art.text='LAB'; art.text_frame.paragraphs[0].runs[0].font.size=Pt(13)
    clone=deepcopy(art._element); clone.nvSpPr.cNvPr.id=101; layout.shapes._spTree.insert_element_before(clone,'p:extLst')
    p.save(inp/'template.pptx')
    original=p.slides.add_slide(layout); original.shapes.title.text='DELETE OLD TITLE'
    n=original.shapes.add_textbox(Inches(11.7), Inches(.06), Inches(1.4), Inches(.28)); n.text='Brand mark'; keep=str(n.shape_id)
    old=original.shapes.add_textbox(Inches(.9), Inches(2), Inches(2), Inches(1)); old.text='DELETE OLD CONTENT'
    orphan=p.slides.add_slide(layout); orphan.shapes.title.text='DELETE ORPHAN PAGE'; p.save(inp/'start.pptx')
    case={'case_id':'synthetic-test', 'output_contract':{'type':'object','properties':{
        'case_id':{'type':'string'},'status':{'type':'string'},'pptx':{'type':'string'},
        'slides_meta':{'type':'object','properties':{'count':{'type':'integer'},'optional_note':{'type':'string'}},'required':['count']}},
        'required':['case_id','status','pptx','slides_meta']}}
    save(inp/'case.json',case)
    cli=[sys.executable,'-B',str(Path(__file__).with_name('deck.py')),'--case',str(inp/'case.json'),'--work',str(w),'--out',str(out)]
    def call(*args,rc=0):
        p=subprocess.run(cli+list(map(str,args)),capture_output=True,text=True)
        assert p.returncode==rc,(args,p.stdout,p.stderr)
        print(f'{args[0]}: {p.returncode} {p.stdout[:145].strip() or p.stderr[:150].strip()}')
        return p
    call('prep','--template','template.pptx','--start','start.pptx')
    m=load(w/'input_manifest.json'); assert {s['file'] for s in m['sources']}=={'paper.pdf','support.tsv'}
    assert 'Methods' in (w/m['sources'][0]['text_dir']/'p0001.txt').read_text(encoding='utf-8')
    assert load(w/'template_inventory.json')['compared_to_supplied_template']['identical']
    call('probe','--source','paper.pdf','--page',1,'--json','geometry.json')
    assert any('Figure 1' in b.get('text','') for b in load(w/'geometry.json')['blocks'])
    call('crop','--source','paper.pdf','--page',1,'--box','.17,.27,.78,.75','--name','schematic','--dpi',320)
    assert load(w/'crops/schematic.json')['source_sha256']==sha(inp/'paper.pdf')
    call('crop','--source','paper.pdf','--page',3,'--name','bad',rc=1)
    def evidence(src,loc,quote,kind,page=None):
        return dict(source=src,loc=loc,quote=quote,kind=kind,ownership='not_applicable',status='verified',review='Fixture text visually specified in this test generator.',**({'page':page} if page else {}))
    def put(role,title,e,**extras):
        return dict(role=role,title=title,title_e=[e],seconds=25,notes='Point to the relevant source before moving on.',notes_e=[e],**extras)
    tab={'kind':'table','caption':'Table 1 · Synthetic readings', 'e':['T1'], 'cells':[['Run','Readout (mm)'],['A','2.5'],['B','4.0'],['C','5.25']],
         'row_e':[['T1'],['T1'],['T1'],['T1']]}
    plan={'case_id':case['case_id'],'audience':'fixture audience','duration_sec':100,'slide_constraint':{'mode':'exact','count':4},
          'required_roles':['cover','method','result','limitation'],'role_rationale':'This engineering fixture uses exactly four pages.',
          'source_review':{'paper.pdf':{'state':'used','detail':'Read both physical pages.'},'support.tsv':{'state':'used','detail':'Mapped row to limitations.'}},
          'evidence':{
              'E0':evidence('paper.pdf','Title','A fabricated paper for an engineering test','metadata',1),
              'E1':evidence('paper.pdf','Figure 1','Figure 1. A fabricated schematic, not an experiment.','schematic',1),
              'T1':evidence('paper.pdf','Table 1','Run | Readout (mm)\nA | 2.5\nB | 4.0\nC | 5.25','data',2),
              'S1':evidence('support.tsv','row 1','one synthetic condition, no external validity','limitation')},
          'requirements':[{'item':'Supplementary limitation','state':'met','observation':'On the last slide.','e':['S1'],'pages':[4]}],
          'pages':[
              put('cover','Engineering fixture','E0',layout=5,reuse=1,keep={keep:{'why':'Original template badge for the synthetic lab','decorative':True}}),
              put('method','One schematic explains the workflow','E1',layout=5,visuals=[{'kind':'image','caption':'Figure 1 · Schematic only', 'asset':'schematic.json','e':['E1']}]),
              put('result','Three fixture readings in millimetres','T1',layout=5,visuals=[tab,dict(tab,kind='chart',chart='column',unit='Readout (mm)',caption='Table 1 · Native plot of supplied values')]),
              put('limitation','No claim beyond this condition','S1',layout=5,body=[{'text':'The supplement excludes external validity.','e':['S1']}])]}
    pf=w/'plan.json'; save(pf,plan)
    call('build','--plan',pf)
    b=load(out/'build_report.json')
    assert b['template_parts']['identical'] and not b['structural_issues'],b
    assert 2 in b['dropped_start_pages']
    first=Presentation(out/'talk.pptx').slides[0]
    assert any(sh.has_text_frame and sh.text=='Brand mark' for sh in first.shapes)
    assert not any(sh.has_text_frame and 'DELETE' in sh.text for sh in first.shapes)
    assert load(out/'evidence_map.json')['source_coverage']['support.tsv']['links']==[{'page':4,'e':['S1']}]
    if a.soffice:
        call('render','--soffice',a.soffice)
        rr=load(out/'render_record.json')
        assert rr['pdf_pages']==4 and all(pg['geometry']['lines'] for pg in rr['pages'])
        assert rr['pages'][1]['geometry']['image_boxes_pt']
    else:
        call('render','--soffice','synthetic-command-which-does-not-exist',rc=1)
        assert load(out/'render_record.json')['status']=='failed' and not (out/'talk.pdf').exists()
    call('finish')
    s=load(out/'result.json'); assert s['status']=='partial' and 'slides_meta.count' in s['missing_contract_fields'] and s['output_contract']==case['output_contract']
    fields=w/'fields.json'; save(fields,{'slides_meta':{'count':4}})
    call('finish','--fields',fields)
    s=load(out/'result.json'); assert s['pptx']=='talk.pptx' and not s['missing_contract_fields'] and s['status']=='partial'
    # Correct page and caption but corrupted decimal: row binding must still fail.
    tab['cells'][1][1]='25'
    save(pf,plan); call('build','--plan',pf)
    assert any('row 2 col 2' in x for x in load(out/'build_report.json')['structural_issues'])
    tab['cells'][1][1]='2.5'
    # An oversized title must be identified, but the run keeps an honest editable partial.
    plan['pages'][0]['title']='A needlessly repeated long synthetic title ' * 28
    plan['source_review'].pop('support.tsv')
    save(pf,plan); call('build','--plan',pf)
    b=load(out/'build_report.json'); assert any('overflows' in x for x in b['static_issues']) and any('support.tsv' in x for x in b['structural_issues'])
    # Corrupting the crop cannot quietly build a second apparently successful deck.
    crop=w/'crops/schematic.png'; crop.write_bytes(crop.read_bytes()+b'changed')
    call('build','--plan',pf,rc=1)
    assert not (out/'talk.pptx').exists() and load(out/'result.json')['status']=='failed'
    print('SYNTHETIC PASS (native Office render tested only when --soffice supplied)')


if __name__=='__main__': main()
