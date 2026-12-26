"""Human-readable rehearsal sheet, joined from the *same* saved revision and export."""
import re
from collections import Counter, defaultdict


def pacing(text, sec):
    # A gross sanity indicator, not a measured speech rate. Includes cues.
    han = len(re.findall('[\u3400-\u9fff]',text))
    words = len(re.findall(r'[a-zA-Z]+(?:[-\'][a-zA-Z]+)*|\d+(?:\.\d+)?',text))
    if not isinstance(sec,(int,float)) or sec<=0:
        return '时长未定'
    lo = 60*(han/260 + words/150)
    hi = 60*(han/170 + words/95)
    return f'粗读 {round(lo)}–{round(hi)} 秒'+('，留意超时' if lo>sec else '，核对看图停顿/是否缺讲解' if hi<sec*.45 else '')


def repeated_slots(mapping,render):
    groups=defaultdict(lambda:defaultdict(list))
    for p,r in zip(mapping['pages'],render['audit']):
        ink={a['id']:a for a in r['objects']}
        for o in p['objects']:
            if o['kind']!='text' or o['ph'] is None or o['parent_id'] is not None:
                continue
            hit=ink.get(o['id'],{})
            key=(p['layout_key'].split('/')[-1],o['ph'],o['ph_type'].split()[0])
            style=(tuple(o['box_pt']),hit.get('min_pdf_font_pt','?'),','.join(hit.get('fonts',[])))
            groups[key][style].append(p['id'])
    for (layout,idx,role),records in groups.items():
        if sum(map(len,records.values()))<2:
            continue
        yield f'- {layout} #{idx} {role}：'+('对照差异：' if len(records)>1 else '')+'；'.join(
            f"{','.join(pages)} 框{box} 最小{size}pt {faces}" for (box,size,faces),pages in records.items())


def handout(result,plan,mapping,build,render,review):
    lines = [f"# {result['case_id']} · 逐页讲解与复查",'',
             f"{plan['audience']} · {len(mapping['pages'])}/{plan['expected_slides']} 页 · 上限 {plan['duration_min']} 分钟 · 版本 {result['run']['id']}",
             '', '讲速提示按每分钟 170–260 汉字、95–150 英文词/数串粗算，含提示语，不计看图/问答；实际须排练。',
             '证据序号从 0 开始，p 为文件页。数字命中不是结论认证：还要逐项核方向、条件、分母、单位与不确定性。',
             '模板与素材摘要见 build.json；占位符、图表缓存、字面线索和图源区域见 page_map.json；实导详情见 render.json（如有）。',
             '']
    lines.extend('- 构建待解：'+str(v) for v in build['issues'])
    if render:
        lines += ['导出：'+render['engine']['name_version'],'', '同版同槽文字复用（pt，字体取实际命中；差异并非必错）：',*repeated_slots(mapping,render),'']
    if review:
        lines += ['本轮复核方法：'+str(review.get('method','未说明')),'']
    total=0
    for i,page in enumerate(mapping['pages'],1):
        secs = page['narration_seconds']
        if isinstance(secs,(float,int)):
            total+=secs
        lines += [f"## {i:02d} · {page['id']} · {page['type']} · {secs} 秒（累计 {total}）",'',
                  page['claim'],'',page['notes'],'','- '+pacing(page['notes'],secs)]
        for j,r in enumerate(page['sources']):
            loc = r['file']+(' p.'+str(r['page']) if r.get('page') else '')
            lines.append(f"- [{j}] {loc} · {r['locator']}"+(' · 原文锚点：'+r['quote'] if r.get('quote') else ''))
        for pin in page.get('pins',[]):
            lines.append(f"- {pin['phrase']} → 对象 {pin['hits']} → 证据 {pin['sources']}")
        for pair in page.get('pairs',[]):
            lines.append(f"- 行列核验 {pair['key']} · 证据 [{pair['source']}] 期望 {pair['expected']} → {pair['matches']}")
        for v in page['uncertainty']:
            lines.append('- 边界：'+str(v))
        lines += [f"- 模板：{page['layout_key']} → "+' → '.join(page['binding'].values()),
                  '- 页对象 id/槽：'+', '.join(f"{o['id']}:{o['kind']}"+('#'+str(o['ph']) if o['ph']!=None else '') for o in page['objects']),
                  '- 变更：'+str(dict(Counter(c['op'] for c in page['changes'])))]
        for notice in build['notices']:
            if notice['slide']==page['id']:
                lines.append(f"- 待核 {notice['code']} {notice.get('object_id','')}：{notice.get('detail','')}")
        if render:
            r=render['audit'][i-1]
            lines.append('- 实导：pages/page-%02d.png · 字体 '%i+', '.join(r['pdf_fonts']))
            lines.append('- 实导抽检 id:最小 pt：'+', '.join(f"{o['id']}:{o['min_pdf_font_pt']}" for o in r['objects']))
            for issue in r['issues']:
                lines.append(f"- 渲染待核 {issue['code']} · {issue['id']} · {issue['name']}")
        if review:
            row=review['slides'][i-1]
            for k,record in row.items():
                if isinstance(record,dict) and 'status' in record:
                    lines.append(f"- {k}: {record['status']} · {record.get('basis','')}")
            for d in row.get('deviations',[]):
                lines.append('- 偏差：'+str(d))
        else:
            lines.append('- 未绑定逐页复核。')
        lines.append('')
    return '\n'.join(lines)+'\n'
