"""Local, synthetic regression. Not called on platform cases; no file or network inputs."""
import os,sys,tempfile,json,subprocess
from pathlib import Path
from zipfile import ZipFile
from pptx import Presentation
from pptx.util import Inches
from PIL import Image
import office,proof

SCRIPT=Path(__file__).resolve().with_name('run.py')


def fixture():
    # Two pages deliberately share one image; physical slide order differs from part names.
    Image.new('RGB',(160,80),'navy').save('a.png')
    Image.new('RGB',(80,150),'yellow').save('b.png')
    p=Presentation()
    for i,title in enumerate(['Start','Rate','End']):
        sl=p.slides.add_slide(p.slide_layouts[1]); sl.shapes.title.text=title
        if i==1:
            par=sl.shapes.title.text_frame.paragraphs[0]
            par.runs[0].font.italic=True
            for part in [' 18.','30',' %']:
                r=par.add_run(); r.text=part; r.font.bold=True
        sl.placeholders[1].text='same\nsame'
        sl.shapes.add_picture('a.png',Inches(1),Inches(4),Inches(2),Inches(1))
        sl.notes_slide.notes_text_frame.text='Original '+title
    lst=p._element.sldIdLst; lst.insert(0,lst[-1]); p.save('start.pptx')
    Path('values.txt').write_text('rate = 18.40 % (fixture only)',encoding='utf-8')
    Path('case.json').write_text(json.dumps(dict(case_id='synthetic',output_contract={'fields':['file','evidence']})))
    Path('plan.py').write_text('''mode='edit'
base='start.pptx'
allow={3:['p0']}
constraints=dict(count=3)
authorization='Correct rate on page 3 only'
sources={'v':('values.txt',0,'line 1','18.40 %'), 'd':(base,0,'slide order','original labels')}
p={1:dict(role='label',claim='End',refs='d'),2:dict(role='label',claim='Start',refs='d'),
   3:dict(role='data',claim='18.40 %',refs='v',why='transcription',ticket='T',ops=[('replace','p0','18.30','18.40')])}
for n in p:
    k='pic'+str(n)
    sources[k]=dict(file=base,page=0,slide=n,object=4,locator='shared decoration',supports='original picture')
    p[n]['refs']+=' '+k
    p[n]['assets']=[dict(object=4,mode='original',ref=k,locator='shared decoration')]
''',encoding='utf-8')
    Path('answer.py').write_text("answers=dict(file=A['deck'],evidence=S)\nlimits=['synthetic fixture: no visual sign-off']\n")


def invoke(*args,error=None):
    cmd=[sys.executable,'-B',str(SCRIPT),*args]
    env=dict(os.environ,CASE='case.json',OUT='out')
    p=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,encoding='utf-8')
    if error:
        assert p.returncode and error in p.stdout,p.stdout
    else:
        assert p.returncode==0,p.stdout


def read(name):
    return json.loads((Path('out')/name).read_text(encoding='utf-8'))


def delta(file):
    with ZipFile('start.pptx') as before,ZipFile(file) as after:
        a,b=set(before.namelist()),set(after.namelist())
        return sorted((a^b) | {k for k in a&b if before.read(k)!=after.read(k)})


def compare():
    p=Presentation('start.pptx'); s=p.slides[2].shapes.title
    s.text=s.text.replace('18.30','18.40'); p.save('ordinary.pptx')
    invoke('init'); invoke('build'); invoke('finish'); invoke('check')
    assert read('result.json')['status']=='partial' and read('result.json')['case_id']=='synthetic'
    assert not read('evidence_map.json')['review_queue']
    assert read('page_diff.json')['pages'][2]['object_delta']==[2]
    assert delta('out/deck.pptx')==['ppt/slides/slide2.xml']
    for file in ('ordinary.pptx','out/deck.pptx'):
        sl=office.pages(office.load(file))[2]; f=sl.shapes.title.text_frame
        assert f.text=='Rate 18.40 %'
        print(file,'changed ZIP members:',len(delta(file)), 'title runs:',len(f.paragraphs[0].runs),'italic first run:',f.paragraphs[0].runs[0].font.italic)
    assert f.paragraphs[0].runs[0].font.italic and f.paragraphs[0].runs[-1].font.bold
    assert [r.text for r in f.paragraphs[0].runs]==['Rate',' 18.','40',' %']
    prior=proof.sha('out/deck.pptx')
    Path('bad.py').write_text(Path('plan.py').read_text()+"\nallow={3:[5]}\n")
    invoke('build','bad.py',error='outside allow')
    assert proof.sha('out/deck.pptx')==prior
    invoke('build'); assert proof.sha('out/history/v001/deck.pptx')==prior
    print('OK: contract partial, object whitelist, transactional build, history')


def edits():
    fn='start.pptx'; scan=office.scan(fn)['slides']; pic=scan[1]['shapes'][-1]['id']
    ops=[('swap',pic,'b.png','updated'),('replace','p1','same','both',True)]
    d=office.assemble(fn,[1,2,3],{2:dict(ops=ops,note_replace=[('Original','Revised')])},'swap.pptx')
    now=office.scan('swap.pptx')['slides']
    assert now[0]==scan[0] and now[2]==scan[2] and now[1]['notes']=='Revised Start'
    assert now[1]['shapes'][-1]['sha256']==proof.sha('b.png')
    assert now[1]['shapes'][1]['text']=='both\nboth'
    assert not [x for x in d['parts']['changed'] if 'Master' in x or 'theme' in x or 'media' in x]
    try:
        office.assemble(fn,[1,2,3],{1:dict(ops=[('replace','p1','same','oops')])},'bad.pptx')
    except ValueError as e:
        assert '2 hits' in str(e)
    else:
        raise AssertionError('ambiguous match accepted')
    print('OK: protected pages, ambiguous match rejection, shared image isolation, notes')
    layout=['L3','L1']
    s={1:dict(ops=[('image','p1','a.png','navy'),('table','p2',[['key','value'],['a','9']])],notes='fixture'),
       2:dict(ops=[('chart','p1','COLUMN_CLUSTERED',['x','y'],[('y',[1,2])])],notes='fixture')}
    office.assemble(fn,layout,s,'new.pptx')
    office.assemble('new.pptx',[2,1],{2:dict(ops=[('cell','p2',1,1,'10')])},'moved.pptx')
    first,last=office.pages(office.load('moved.pptx'))
    assert list(first.placeholders[1].chart.series[0].values)==[1,2]
    assert last.placeholders[2].table.cell(1,1).text=='10'
    assert last.placeholders[1].image.size==(160,80)
    with ZipFile('moved.pptx') as z:
        assert any(k.endswith('.xlsx') for k in z.namelist())
    print('OK: layout placeholders, chart workbook, editable table, picture, reorder')


def synthetic_pdf():
    if not proof.pdf:
        print('SKIP: no PyMuPDF for synthetic PDF fixture'); return
    with proof.pdf.open() as doc:
        pg=doc.new_page(width=720,height=540)
        pg.insert_text((40,60),'Value 18.40 %',fontsize=22)
        doc.save('source.pdf')
    proof.index('source.pdf','source')
    proof.clip('source.pdf',1,'crop.png',10,10,210,110)
    with Image.open('crop.png') as im:
        assert im.size==(600,300)
    warnings=[]
    s=proof.bind({'s':('source.pdf',1,'top','value',None,'18.40 %')},warnings)
    assert not warnings and s['s']['quote_text_match']
    info=proof.inspect_pdf('source.pdf',dict(slides=[],size=(10,7.5)),'raster')
    assert '18.40' in info[0]['pdf_text'] and info[0]['fonts']
    print('OK: independent PDF source indexing, quote lookup, crop, raster and font extraction (not PPT export)')


if __name__=='__main__':
    root=Path.cwd()
    with tempfile.TemporaryDirectory(dir='.') as d:
        try:
            os.chdir(d); fixture(); compare(); edits(); synthetic_pdf()
        finally:
            os.chdir(root)
