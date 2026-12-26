#!/usr/bin/env python3
"""Single public entry point for inspecting, building, exporting and publishing."""
import argparse
from datetime import datetime, timezone
import importlib.metadata as md
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from core import (Missing, Unverifiable, apply_contract, check, contract_fields,
                  read, require_file, sha, text, write)

VERSION = '3.0.0'
CORE = ('presentation.pptx', 'page_map.json', 'work_order.json', 'build.json')
DELIVERY = (*CORE, 'presentation.pdf', 'render.json', 'pages', 'reviews.json', 'result.json', 'delivery.json', 'handout.md', 'export.log')
REVIEW = ('science', 'figures', 'readability', 'layout', 'fidelity')


def stamp():
    return datetime.now(timezone.utc).isoformat()


def versions():
    result = {'skill': VERSION, 'python': sys.version.split()[0]}
    for p in ('python-pptx', 'PyMuPDF', 'Pillow', 'lxml', 'XlsxWriter'):
        try:
            result[p] = md.version(p)
        except md.PackageNotFoundError:
            result[p] = None
    return result


def get_case(a):
    p = require_file(a.case.parent, a.case.name)
    try:
        c = read(p)
        check(isinstance(c, dict) and 'case_id' in c, 'case.json 缺 case_id')
    except Exception as exc:
        raise Missing(f'实际 case.json 不可读: {exc}') from exc
    return c


def payload(schema, report):
    if (isinstance(schema, dict) and isinstance(schema.get('properties'), dict)
            and schema.get('additionalProperties') is False):
        # Harbor always requires the original identifier. Keep diagnostics separate.
        return {k: v for k, v in report.items() if k == 'case_id' or k in schema['properties']}
    return report


def previous_report(dest):
    return read(dest / ('delivery.json' if (dest / 'delivery.json').is_file() else 'result.json'))


def put(a, result, run=None, files=(), schema=None, projection=None):
    a.dest.mkdir(parents=True, exist_ok=True)
    a.work.mkdir(parents=True, exist_ok=True)
    check(a.dest.resolve() != a.work.resolve() and not a.work.resolve().is_relative_to(a.dest.resolve()), 'work 必须在交付目录之外')
    stage = a.work / ('publish-' + uuid.uuid4().hex[:10])
    stage.mkdir()
    for f in files:
        p = run / f
        if p.is_dir():
            shutil.copytree(p, stage / f)
        else:
            shutil.copy2(p, stage / f)
    data = payload(schema, projection if projection is not None else result)
    # Preserve unprojected diagnostics, including when names collide with the contract.
    write(stage / 'delivery.json', result)
    files = (*files, 'delivery.json')
    write(stage / 'result.json', data)
    previous = a.work / 'previous' / stage.name
    previous.mkdir(parents=True)
    for f in ('result.json', *[n for n in DELIVERY if n != 'result.json']):
        p = a.dest / f
        if p.exists():
            shutil.move(str(p), str(previous / f))
    for f in (*files, 'result.json'):
        shutil.move(str(stage / f), str(a.dest / f))
    stage.rmdir()
    if not list(previous.iterdir()):
        previous.rmdir()
    print(f'{result["status"]}: {a.dest / "result.json"}')
    return {'complete': 0, 'partial': 1, 'failed': 2}[result['status']]


def failure(a, case, kind, reason):
    base = {'case_id': case.get('case_id'), 'status': 'failed', 'classification': kind, 'main_result': {},
            'sources': [], 'uncertainty': [reason], 'issues': [reason], 'changes': [], 'runtime': versions()}
    base['contract_issues'] = apply_contract(case, base, {}, {})
    # A failed later build must not erase a still valid earlier result for the same case.
    if (a.dest / 'result.json').is_file():
        try:
            previous = previous_report(a.dest)
            # Preserve the selected older revision, never attach a new report to its file.
            entries = previous.get('artifacts', {})
            if (previous.get('case_id') == case.get('case_id') and previous.get('input_sha256') == sha(a.case)
                    and 'presentation.pptx' in entries and all((a.dest / f).is_file() and sha(a.dest / f) == h for f,h in entries.items())):
                write(a.work / ('failed-' + uuid.uuid4().hex[:10] + '.json'), base)
                print('保留此前已发布且哈希一致的修订；当前尝试失败。', file=sys.stderr)
                return 2
        except (OSError, ValueError, TypeError):
            pass
    return put(a, base, schema=case.get('output_contract'))


def validate_reviews(r, mapping, binding, render):
    issues = []
    if r.get('binding') != binding:
        return ['复核绑定不是当前 PPTX、PDF、PNG 和页映射']
    if not text(r.get('method')):
        return ['复核未描述实际看图/对照源文件的方法']
    rr = r.get('slides', [])
    if [x.get('id') for x in rr] != [x['id'] for x in mapping['pages']]:
        return ['复核未按当前顺序覆盖所有页']
    for one, audit in zip(rr, render['audit']):
        sid = one['id']
        for k in REVIEW:
            v = one.get(k, {})
            if v.get('status') != 'pass' or not text(v.get('basis')):
                issues.append(f'{sid}: {k} 尚未逐页核对通过或缺依据')
        for finding in audit['issues']:
            if not any(d.get('code') == finding['code'] and d.get('id') == finding['id'] and
                       text(d.get('basis')) and d.get('accepted') is True for d in one.get('deviations', [])):
                issues.append(f'{sid}: {finding["code"]} 对象 {finding["id"]} 待修复或说明实际误报')
        for notice in audit.get('build_notices', []):
            if not any(d.get('code') == notice['code'] and ('object_id' not in notice or d.get('id') == notice['object_id'])
                       and text(d.get('basis')) and d.get('accepted') is True
                       for d in one.get('deviations', [])):
                issues.append(f'{sid}: {notice["code"]} 需记录是否接受及理由')
    return issues


def resolve_values(v, result):
    if isinstance(v, dict):
        if set(v) == {'$result'}:
            out = result
            for k in v['$result'].split('.'):
                if not isinstance(out, dict) or k not in out:
                    return None
                out = out[k]
            return out
        if set(v) == {'$file'}:
            f = v['$file']
            return f if f in result['artifacts'] else None
        return {k: resolve_values(x, result) for k, x in v.items()}
    if isinstance(v, list):
        return [resolve_values(x, result) for x in v]
    return v


def publish(a, case, run, reason=None, kind=None):
    b = read(run / 'build.json')
    m = read(run / 'page_map.json')
    p = read(run / 'work_order.json')
    check(b['case_id'] == m['case_id'] == p['case_id'] == case['case_id'], '运行身份与案例不符')
    verify = {'presentation.pptx': b['pptx_sha256'], 'page_map.json': b['page_map_sha256'], 'work_order.json': b['work_order_sha256']}
    check(all(sha(run/f) == h for f,h in verify.items()), 'PPTX、工单或页映射不属于这次已检查的构建')
    check(b['case_sha256'] == sha(a.case), 'case.json 已变化，须从实际输入重建')
    root = Path(b['source_root'])
    issues = list(b['issues'])
    inputs = b['inputs']
    seen = set()
    for ref in [inputs['template'], inputs.get('start'), *inputs['task_refs'].values(), *inputs['evidence'], *inputs.get('assets', [])]:
        if not ref or (ref['file'], ref['sha256']) in seen:
            continue
        seen.add((ref['file'], ref['sha256']))
        try:
            now_hash = sha(require_file(root, ref['file']))
        except (OSError, Missing):
            now_hash = None
        if now_hash != ref['sha256']:
            issues.append(f'当前输入缺失或已改动：{ref["file"]}')
    if reason:
        issues.append(reason)
    files = list(CORE)
    art = {f: sha(run / f) for f in files}
    main = {'pptx': {'path': 'presentation.pptx', 'sha256': art['presentation.pptx']}, 'page_count': len(m['pages']),
            'evidence_map': 'page_map.json', 'work_order': 'work_order.json', 'build_record': 'build.json'}
    render = binding = review = None
    if (run / 'render.json').is_file():
        try:
            rr = read(run / 'render.json')
            amount = len(m['pages'])
            rows = rr['pages']
            check(rr['pptx_sha256'] == verify['presentation.pptx'] and rr['page_map_sha256'] == verify['page_map.json'] and
                  rr['pdf_sha256'] == sha(run / 'presentation.pdf') and
                  [x['id'] for x in rr['audit']] == [x['id'] for x in m['pages']] and
                  [x['file'] for x in rows] == [f'page-{i:02d}.png' for i in sorted(range(1, amount+1), key=lambda i:f'page-{i:02d}.png')] and
                  len(list((run / 'pages').iterdir())) == amount and all(sha(run / 'pages' / x['file']) == x['sha256'] for x in rows),
                  '预览与当前演示的哈希或页序不符')
            render = rr
            files.extend(['presentation.pdf', 'pages', 'render.json'])
            art.update({'presentation.pdf': rr['pdf_sha256'], 'render.json': sha(run/'render.json'), **{'pages/'+x['file']: x['sha256'] for x in rows}})
            main.update({'pdf': {'path': 'presentation.pdf', 'sha256': rr['pdf_sha256']}, 'page_previews': ['pages/'+x['file'] for x in sorted(rows, key=lambda v: int(Path(v['file']).stem.split('-')[-1]))]})
            binding = {'pptx_sha256': verify['presentation.pptx'], 'page_map_sha256': verify['page_map.json'],
                       'pdf_sha256': rr['pdf_sha256'], 'render_sha256': art['render.json']}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            issues.append(f'预览未发布: {exc}')
    if not render and not reason:
        issues.append('尚无与当前 PPTX 绑定的真实 PDF/PNG 预览')
    if (run / 'export.log').is_file():
        files.append('export.log')
        art['export.log'] = sha(run / 'export.log')
    if render:
        for page in render['audit']:
            page['build_notices'] = [x for x in b['notices'] if x['slide'] == page['id']]
            for item in page['issues']:
                if item['code'] == 'chart_region_below_floor':
                    issues.append(f"{page['id']} 图 {item['id']}: {item['code']} {item['measured_pt']} < {item['floor_pt']} pt")
            flags = [f"{x['code']}:{x.get('id', x.get('object_id', '-'))}" for x in page['issues'] + page['build_notices']]
            if flags:
                print(f"{page['id']} 待核对(render.json/build.json): {', '.join(flags[:8])}" +
                      (f' … 共 {len(flags)} 项' if len(flags) > 8 else ''), file=sys.stderr)
        # Editable scratch only, never publish a template as a review.
        blank = {'binding':binding,'method':'','slides':[]}
        for page in render['audit']:
            todo = [{'code':v['code'],'id':v.get('id',v.get('object_id')),'accepted':False,'basis':''}
                    for v in page['issues']+page['build_notices']]
            blank['slides'].append({'id':page['id'],**{key:{'status':'unknown','basis':''} for key in REVIEW},'deviations':todo})
        write(run / 'review-draft.json',blank)
        review_path = getattr(a, 'reviews', None)
        if review_path is None and (run / 'reviews.json').is_file():
            review_path = run / 'reviews.json'
        if review_path:
            try:
                rev = read(review_path)
                ri = validate_reviews(rev, m, binding, render)
                issues.extend(ri)
                if rev.get('binding') == binding and (not ri or [x.get('id') for x in rev.get('slides', [])] == [x['id'] for x in m['pages']]):
                    if review_path.resolve() != (run / 'reviews.json').resolve():
                        write(run / 'reviews.json', rev)
                    review = rev
                    files.append('reviews.json')
                    art['reviews.json'] = sha(run / 'reviews.json')
                    main['reviews'] = 'reviews.json'
            except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                issues.append(f'逐页复核无法读取: {exc}')
        else:
            issues.append('实际预览已有，逐页科学/视觉复核尚未提交')
            print(issues[-1], file=sys.stderr)
    status = 'partial' if issues else 'complete'
    result = {'case_id': case['case_id'], 'input_sha256': b['case_sha256'], 'status': status, 'classification': kind or ('unverifiable' if issues else status),
              'main_result': main, 'sources': [{'id': x['id'], 'claim': x['claim'], 'sources': x['sources']} for x in m['pages']],
              'uncertainty': {'case': p.get('uncertainty', []), 'pages': {x['id']: x['uncertainty'] for x in m['pages']},
                              'verification_limits': '结构、哈希与抽取检查不是科学质量证明；复核依据为执行者实记。'},
              'issues': issues, 'changes': b['changes'], 'artifacts': art,
              'validation': {'editable_package': 'saved_reopened_verified', 'render': 'bound' if render else 'not_bound',
                             'review_binding': binding, 'opc': b['opc'], 'notices': b['notices']},
              'coverage': {'paper_story': [{'id': x['id'], 'type': x['type'], 'claim': x['claim']} for x in m['pages']],
                           'page_structure': {'file': 'page_map.json', 'expected': p['expected_slides'], 'actual': len(m['pages'])},
                           'figure_refs': [{'id': x['id'], 'embedded_actions': [z['source'] for z in x['changes'] if 'source' in z],
                                            'source_refs': x['sources']} for x in m['pages']],
                           'narrative_logic': {'file': 'page_map.json', 'audience': p['audience'], 'duration_min': p['duration_min'],
                                               'allocated_seconds': {x['id']: x['narration_seconds'] for x in m['pages']}},
                           'template_constraints': {'file': 'build.json', 'verified_package': True},
                           'export_rendering': {'file': 'render.json', 'page_previews': main['page_previews']} if render else None},
              'runtime': b['runtime'], 'run': {'id': run.name, 'published_at': stamp(), 'build_seconds': b.get('build_seconds')}}
    scope={}
    for x in m['pages']:
        for ref in x['sources']:
            if not ref.get('pdf_pages'):
                continue
            row=scope.setdefault(ref['file'],{'total_pages':ref['pdf_pages'],'citations':{}})
            group=row['citations'].setdefault(str(ref['page']),[])
            if x['id'] not in group:
                group.append(x['id'])
    result['coverage']['source_scope']={'cited_pdf_pages':scope,'reading_record':p.get('read_log',[]),
                    'limits':'引用分布不证明全文阅读；阅读记录来自执行者，不自动生成。'}
    from handout import handout
    (run/'handout.md').write_text(handout(result,p,m,b,render,review),encoding='utf-8')
    files.append('handout.md')
    art['handout.md']=sha(run/'handout.md')
    main['rehearsal']='handout.md'
    aliases = {'pptx': 'presentation.pptx', 'pptx_path': 'presentation.pptx', 'presentation_file': 'presentation.pptx',
               'pdf': 'presentation.pdf', 'pdf_path': 'presentation.pdf', 'evidence_map': 'page_map.json',
               'page_map': 'page_map.json', 'render_manifest': 'render.json', 'change_log': 'build.json', 'page_reviews': 'reviews.json'}
    vals = p.get('result_fields', {})
    if getattr(a, 'fields', None):
        vals = vals | read(a.fields)
    schema=case.get('output_contract')
    keys=contract_fields(case)
    def project():
        data=dict(result)
        overlay = {k:resolve_values(v,result) for k,v in vals.items() if k not in ('case_id','status')}
        problems = apply_contract(case, data, overlay, {k: v if v in art else None for k,v in aliases.items()} |
                                 {'slides':m['pages'],'page_evidence':result['sources'], 'previews':main.get('page_previews'),
                                  'page_count':len(m['pages']),'speaker_notes':[x['notes'] for x in m['pages']]})
        if isinstance(schema,dict) and isinstance(schema.get('properties'),dict) and schema.get('additionalProperties') is False and 'case_id' not in schema['properties']:
            problems.append('封闭合同未声明平台强制 case_id')
        return data,problems
    projection,problems=project()
    if problems and result['status']=='complete':
        result['status']='partial'
        result['classification']='unverifiable'
        projection,second=project()
        problems=list(dict.fromkeys(problems+second))
    result['contract_issues']=problems
    if 'contract_issues' not in keys:
        projection['contract_issues']=problems
    if problems:
        result['issues'].extend(problems)
        print('合同待核: '+'; '.join(problems[:8]), file=sys.stderr)
    if render or getattr(a,'build_only',False):
        for line in b['issues'][:10]:
            print('构建待解:',line,file=sys.stderr)
        for n in b['notices'][:10]:
            print(n['slide'],n['code'],n.get('detail','')[:180],file=sys.stderr)
        if render:
            print(f"本轮预览与讲解单：{a.dest}/pages, {a.dest}/handout.md；本轮复核底稿：{run}/review-draft.json",file=sys.stderr)
    print(f'run={run}', file=sys.stderr)
    return put(a, result, run, files, schema, projection)


def inspect(a, case):
    from office import catalog, open_deck
    from core import require_file
    t = require_file(a.template.parent, a.template.name)
    s = require_file(a.start.parent, a.start.name) if a.start else None
    content = catalog(open_deck(t))
    info = {'case_id': case['case_id'], 'output_fields': contract_fields(case), 'template': content | {'sha256': sha(t)},
            'start': (catalog(open_deck(s)) if s != t else content) | {'sha256': sha(s)} if s else None,
            'runtime': versions(), 'soffice': bool(shutil.which('soffice') or shutil.which('libreoffice'))}
    if a.short:
        from recipe import summary
        print('case_id:',case['case_id'],'| output_fields:', ','.join(map(str,info['output_fields'])), '| soffice:', info['soffice'])
        summary(content,info['start'])
    write(a.out, info)
    return 0


def crop(a):
    import pymupdf as pdf
    from render import guard_crop
    a.out.parent.mkdir(parents=True, exist_ok=True)
    check(a.out.suffix.lower() == '.png' and 96 <= a.dpi <= 450, '输出 PNG，DPI 96–450')
    with pdf.open(a.pdf) as doc:
        check(1 <= a.page <= len(doc), '页码越界')
        p = doc[a.page-1]
        rect = pdf.Rect(a.clip)
        guard_crop(p, rect, a.pdf.name)
        p.get_pixmap(clip=rect, dpi=a.dpi, alpha=False).save(a.out)
    write(a.out.with_suffix('.crop.json'), {'source': a.pdf.name, 'source_sha256': sha(a.pdf),
          'page': a.page, 'clip_pt_xyxy': a.clip, 'dpi': a.dpi, 'asset_sha256': sha(a.out)})
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    for cmd in ('inspect', 'run', 'render', 'publish', 'fail'):
        sp = sub.add_parser(cmd)
        sp.add_argument('--case', type=Path, required=True)
        sp.add_argument('--work', type=Path, required=cmd!='inspect')
        sp.add_argument('--dest', type=Path, required=cmd!='inspect')
        if cmd == 'inspect':
            sp.add_argument('--template', type=Path, required=True)
            sp.add_argument('--start', type=Path)
            sp.add_argument('--out', type=Path, required=True)
            sp.add_argument('--short', action='store_true')
        if cmd == 'run':
            sp.add_argument('--plan', type=Path, required=True)
            sp.add_argument('--sources', type=Path, required=True)
            sp.add_argument('--build-only', action='store_true')
        if cmd in ('run', 'render'):
            sp.add_argument('--renderer')
            sp.add_argument('--deadline', type=int, default=105)
        if cmd in ('render', 'publish'):
            sp.add_argument('--run-dir', type=Path)
        if cmd in ('run', 'render', 'publish'):
            sp.add_argument('--fields', type=Path)
        if cmd == 'publish':
            sp.add_argument('--reviews', type=Path)
        if cmd == 'render':
            sp.add_argument('--native-pdf', type=Path)
            sp.add_argument('--native-tool')
            sp.add_argument('--pptx-sha')
        if cmd == 'fail':
            sp.add_argument('--classification', choices=('missing_material', 'unverifiable', 'runtime_failure'), required=True)
            sp.add_argument('--reason', required=True)
    s = sub.add_parser('fit')
    s.add_argument('--template', type=Path)
    s.add_argument('--pdf', type=Path, required=True)
    s.add_argument('--page', type=int, required=True)
    s.add_argument('--clip', nargs=4, type=float)
    s.add_argument('--floor', type=float, default=12)
    s = sub.add_parser('index')
    s.add_argument('--pdf', type=Path, required=True)
    s.add_argument('--out', type=Path, required=True)
    s = sub.add_parser('crop')
    s.add_argument('--pdf', type=Path, required=True)
    s.add_argument('--page', type=int, required=True)
    s.add_argument('--clip', nargs=4, type=float, required=True)
    s.add_argument('--dpi', type=int, default=220)
    s.add_argument('--out', type=Path, required=True)
    a = ap.parse_args()
    case = {}
    try:
        if a.command == 'fit':
            from figures import advise
            return advise(a)
        if a.command == 'index':
            from evidence import index
            return index(a.pdf,a.out)
        if a.command == 'crop':
            return crop(a)
        case = get_case(a)
        if a.command == 'inspect':
            return inspect(a, case)
        if a.command == 'fail':
            return failure(a, case, a.classification, a.reason)
        if a.command == 'run':
            from build import compile_deck
            run = a.work / 'runs' / uuid.uuid4().hex[:12]
            run.mkdir(parents=True)
            start = time.monotonic()
            plan = read(a.plan)
            rev = None
            if (a.dest / 'result.json').is_file():
                previous = previous_report(a.dest)
                if previous.get('case_id') == case['case_id']:
                    rev = {'previous_run': (previous.get('run') or {}).get('id'), 'note': plan.get('revision', '重新编译当前工单')}
            compile_deck(plan, a.sources.resolve(), run, case, rev)
            b = read(run / 'build.json')
            b.update({'case_sha256': sha(a.case), 'source_root': str(a.sources.resolve()), 'built_at': stamp(),
                      'runtime': versions(), 'build_seconds': round(time.monotonic() - start, 3)})
            write(run / 'build.json', b)
            rc = publish(a, case, run)
            if a.build_only:
                return rc
        else:
            run = a.run_dir
            if run is None:
                previous=previous_report(a.dest)
                name=(previous.get('run') or {}).get('id')
                check(name and previous.get('input_sha256')==sha(a.case), '无当前成功构建，请先 run')
                run=a.work/'runs'/name
        if a.command == 'publish':
            return publish(a, case, run)
        try:
            from render import export
            b = read(run/'build.json')
            check(b['case_id'] == case['case_id'] and b['case_sha256'] == sha(a.case) and
                  all(sha(run / file) == b[digest_key] for file,digest_key in (('presentation.pptx','pptx_sha256'),('page_map.json','page_map_sha256'),('work_order.json','work_order_sha256'))),
                  '不可导出过期或不匹配的构建')
            old = [p for p in (run/'presentation.pdf', run/'pages', run/'render.json', run/'export.log', run/'lo-profile', run/'review-draft.json', run/'reviews.json') if p.exists()]
            if old:
                archive = run/'export_attempts'/uuid.uuid4().hex[:10]
                archive.mkdir(parents=True)
                for p in old:
                    shutil.move(str(p), str(archive / p.name))
            export(run.resolve(), renderer=a.renderer, deadline=a.deadline, native=getattr(a,'native_pdf', None),
                   tool=getattr(a,'native_tool', None), native_pptx_sha=getattr(a,'pptx_sha', None))
        except Exception as exc:
            return publish(a, case, run, f'导出未完成：{type(exc).__name__}: {exc}', 'unverifiable' if isinstance(exc, Unverifiable) else 'runtime_failure')
        return publish(a, case, run)
    except Exception as exc:
        category = 'missing_material' if isinstance(exc, Missing) else 'unverifiable' if isinstance(exc, Unverifiable) else 'runtime_failure'
        message = f'{type(exc).__name__}: {exc}'
        print(message, file=sys.stderr)
        if getattr(a, 'dest', None) and getattr(a, 'work', None):
            return failure(a, case, category, message)
        return 2


if __name__ == '__main__':
    sys.exit(main())
