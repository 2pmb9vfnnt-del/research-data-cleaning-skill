"""File handling and the shared page/claim interface (stdlib)."""
from __future__ import annotations
import hashlib
import json
import re
import subprocess
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

VERSION = '3.1.2'


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def contained(root, name):
    root = Path(root).resolve()
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError(f'Need a relative file name: {name!r}')
    p = (root / name).resolve()
    if root not in p.parents:
        raise ValueError(f'File outside its root: {name!r}')
    return p


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def run(argv, seconds=60, *, env=None):
    p = subprocess.run([str(x) for x in argv], capture_output=True, timeout=seconds, env=env)
    if p.returncode:
        raise RuntimeError(f'{Path(argv[0]).name} exited {p.returncode}: {p.stderr.decode(errors="replace")[-900:]}')
    return p.stdout


def need(ok, message):
    if not ok:
        raise ValueError(message)


def text(v):
    return isinstance(v, str) and bool(v.strip())


def integer(v, minimum=1):
    return type(v) is int and v >= minimum


def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKC', s).casefold() if c.isalnum())


def note_text(p):
    refs = ', '.join(page_refs(p))
    return '\n\n'.join(x for x in [p['notes'], p.get('transition'), p.get('qa'),
                                    f"{p['seconds']} s · {refs}"] if x)


def page_refs(p):
    refs = list(p['title_e'])
    for b in p.get('body', []):
        refs.extend(b['e'])
    refs.extend(p.get('notes_e', []))
    for v in p.get('visuals', []):
        refs.extend(v['e'])
        if v['kind'] in ('table', 'chart'):
            refs.extend(k for row in v['row_e'] for k in row)
    for a in p.get('keep', {}).values():
        refs.extend(a.get('e', []))
    return list(dict.fromkeys(refs))


def check_plan(plan, case, manifest):
    """Fail malformed references; let a scientifically incomplete plan build as partial."""
    flags = []
    need(plan['case_id'] == case['case_id'], 'plan.case_id does not match the input')
    need(text(plan['audience']), 'audience is required')
    need(integer(plan['duration_sec']), 'duration_sec must be a positive integer')
    pages, cl, ev = plan['pages'], plan['slide_constraint'], plan['evidence']
    need(isinstance(pages, list) and pages and isinstance(ev, dict) and ev, 'pages and evidence are required')
    need(cl['mode'] in ('max', 'exact') and integer(cl['count']), 'bad slide_constraint')
    if len(pages) > cl['count'] or (cl['mode'] == 'exact' and len(pages) != cl['count']):
        flags.append('Slide count conflicts with declared limit')
    if sum(p['seconds'] for p in pages) > plan['duration_sec']:
        flags.append('Planned speaking time exceeds the given time')
    u = plan.get('uncertainties', [])
    need(isinstance(u, list) and all(text(x) for x in u), 'uncertainties must be a list of descriptions')
    source_map = {s['file']: s for s in manifest['sources']}
    for k, v in ev.items():
        need(re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,19}', k), f'Invalid evidence ID {k}')
        need(v['source'] in source_map, f'{k}: source not registered')
        need(all(text(v[x]) for x in ('loc', 'quote', 'review')), f'{k}: record location, source excerpt and review observation')
        need(v['kind'] in ('metadata', 'background', 'method', 'data', 'simulation', 'theory', 'schematic', 'limitation', 'other'), f'{k}: invalid evidence kind')
        need(v['ownership'] in ('this_work', 'other', 'unclear', 'not_applicable'), f'{k}: invalid ownership')
        need(v['status'] in ('verified', 'unresolved', 'missing', 'not_checked'), f'{k}: invalid evidence status')
        if source_map[v['source']]['type'] == 'pdf' and v['status'] != 'missing':
            m = source_map[v['source']]
            need(integer(v.get('page')) and (not m.get('pages') or v['page'] <= m['pages']), f'{k}: physical PDF page missing or invalid')

    def ref(ids, context, optional=False):
        need(isinstance(ids, list) and (ids or optional) and all(isinstance(k, str) and k in ev for k in ids), f'{context}: missing evidence references or unknown IDs')

    used, reused, roles = set(), set(), set()
    for i, p in enumerate(pages, 1):
        label = f'Slide {i}'
        need(text(p['role']) and text(p['title']) and text(p['notes']) and integer(p['seconds']), f'{label}: role/title/notes/seconds required')
        roles.add(p['role'])
        ref(p['title_e'], f'{label} title')
        for k in ('transition', 'qa'):
            need(k not in p or text(p[k]), f'{label} {k} must be text')
        # Narration must point somewhere when it goes beyond navigation.
        ref(p.get('notes_e', []), f'{label} notes')
        need('caveat' not in p or text(p['caveat']), f'{label}: caveat must be text')
        for j, b in enumerate(p.get('body', []), 1):
            need(text(b['text']), f'{label} bullet {j} is empty')
            ref(b['e'], f'{label} bullet {j}')
        visible = [p['title']] + [b['text'] for b in p.get('body', [])]
        n = norm(p['notes'])
        if not n or n in {norm(t) for t in visible} or (all(norm(t) in n for t in visible) and len(n) <= 1.15 * sum(len(norm(t)) for t in visible)):
            flags.append(f'{label}: notes repeat slide text')
        if 'preserve' in p:
            need(type(p['preserve']) is bool and 'reuse' in p, f'{label}: preserve requires a boolean and reuse')
        if 'reuse' in p:
            need(integer(p['reuse']) and p['reuse'] not in reused, f'{label}: invalid or duplicate reuse page')
            reused.add(p['reuse'])
        elif p.get('keep'):
            need(False, f'{label}: keep only on a reused slide')
        for a in p.get('keep', {}).values():
            need(text(a['why']), f'{label}: kept object needs a reason')
            ref(a.get('e', []), f'{label} kept object', optional=True)
        for j, v in enumerate(p.get('visuals', []), 1):
            vl = f'{label} visual {j}'
            ref(v['e'], vl)
            need(text(v['caption']), f'{vl}: source caption is required')
            if v['kind'] == 'image':
                need(text(v['asset']), f'{vl}: provide the crop sidecar file')
            elif v['kind'] in ('table', 'chart'):
                rows = v['cells']
                need(isinstance(rows, list) and len(rows) >= 2 and isinstance(rows[0], list) and len(rows[0]) >= 2,
                     f'{vl}: cells include header row and label column')
                need(all(isinstance(row, list) and len(row) == len(rows[0]) and all(text(c) for c in row) for row in rows),
                     f'{vl}: use a rectangular array of exact nonempty source strings')
                need(len(v['row_e']) == len(rows), f'{vl}: each row including headers needs precise source references')
                for rn, ids in enumerate(v['row_e'], 1):
                    ref(ids, f'{vl} row {rn}')
                    # Anchor plain signed data cells to this row, not just anywhere on the page.
                    if rn > 1:
                        quotes = [ev[k]['quote'] for k in ids]
                        # A single literal delimited row can expose a within-row
                        # permutation that independent membership checks miss.
                        values=rows[rn-1][1:]
                        if len(quotes)==1 and len(quotes[0].strip().splitlines())==1 and len(values)>1:
                            fields=[v.strip() for v in re.split(r'[|\t]',quotes[0].strip().strip('|'))]
                            if (len(fields)==len(rows[0]) and sorted(fields[1:])==sorted(values)
                                    and fields[1:]!=values):
                                flags.append(f'{vl} row {rn}: column order differs from row_e {ids}; verify header binding and supply aligned evidence')
                        for col, value in enumerate(rows[rn-1][1:], 2):
                            if re.fullmatch(r'[+−-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[Ee][+−-]?[0-9]+)?', value):
                                pattern = r'(?<![0-9.+−-])' + re.escape(value) + r'(?![0-9]|[.][0-9]|[Ee][+−-]?[0-9])'
                                if not any(re.search(pattern, q) for q in quotes):
                                    flags.append(f'{vl} row {rn} col {col}: {value!r} absent from row_e excerpts {ids}; check source, sign, precision and binding')
                if v['kind'] == 'chart':
                    need(v['chart'] in ('column', 'bar', 'line') and text(v['unit']), f'{vl}: chart type and axis label including unit required')
            else:
                need(False, f'{vl}: unsupported visual kind')
        refs = set(page_refs(p))
        for k in sorted(refs):
            if ev[k]['status'] != 'verified':
                flags.append(f'{label}: {k} is {ev[k]["status"]}')
            if p['role'] in ('result', 'conclusion') and (ev[k]['kind'] == 'schematic' or ev[k]['ownership'] in ('other', 'unclear')) and not text(p.get('caveat')):
                flags.append(f'{label}: explain schematic/external/unclear evidence {k} and its limits')
        used |= refs
    required = plan.get('required_roles', ['cover', 'question', 'method', 'result', 'limitation', 'conclusion'])
    need(isinstance(required, list) and all(text(r) for r in required), 'required_roles must be a list')
    if 'required_roles' in plan:
        need(text(plan.get('role_rationale')), 'Explain why the role requirements differ from defaults')
    if set(required) - roles:
        flags.append('Required narrative roles missing: ' + ', '.join(sorted(set(required) - roles)))

    ctx = plan.get('source_review', {})
    need(isinstance(ctx, dict) and not (ctx.keys() - source_map.keys()), 'source_review contains unregistered sources')
    for src, m in source_map.items():
        a = ctx.get(src, {})
        ids = sorted(k for k in used if ev[k]['source'] == src)
        if not a or a.get('state') not in ('used', 'reviewed_no_use', 'unreadable', 'missing') or not text(a.get('detail')):
            flags.append(f'Source {src}: coverage/review missing')
        elif a['state'] == 'used' and not ids:
            flags.append(f'Source {src}: marked used but not mapped to a slide')
        elif a['state'] != 'used' and ids:
            flags.append(f'Source {src}: mapped but review state is {a["state"]}')
        elif a['state'] in ('missing', 'unreadable') or m['state'] == 'missing':
            flags.append(f'Source {src}: {m["state"] if m["state"] != "ok" else a["state"]}')
    for b in plan.get('requirements', []):
        need(text(b['item']) and text(b['observation']), 'requirements need item and observation')
        ref(b.get('e', []), b['item'], optional=True)
        mapped = b.get('pages', [])
        need(isinstance(mapped, list) and all(integer(x) and x <= len(pages) for x in mapped), f'Bad requirement page for {b["item"]}')
        if b.get('state') != 'met' or any(k not in used or ev[k]['status'] != 'verified' or
                                            (mapped and not any(k in page_refs(pages[x-1]) for x in mapped)) for k in b.get('e', [])):
            flags.append(f'Requirement not resolved: {b["item"]}')
    return list(dict.fromkeys(flags))
