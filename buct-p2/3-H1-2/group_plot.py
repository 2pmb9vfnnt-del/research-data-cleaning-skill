"""Small descriptive horizontal group plot. Python 3.9+, standard library."""
from math import fsum, isfinite
from xml.etree import ElementTree as ET
from interval_guard import confidence


def _label(s, limit):
    if not isinstance(s, str) or not s.strip() or not s.isprintable() or s != s.strip() or len(s) > limit:
        raise ValueError('invalid or long label / source ID')
    return s


def _number(x):
    if type(x) not in (int, float) or not isfinite(x):
        raise ValueError('expected finite numeric value')
    return float(x)


def _mean(values):
    return fsum(values) / len(values)


def build(rows, axis, *, by_id=False, detail=False, ci=None):
    """ rows: (source key, group, unit ID or None, value). Returns SVG and audit dict. """
    _label(axis, 36)
    if type(by_id) is not bool or type(detail) is not bool:
        raise ValueError('expected boolean layer switches')
    groups, seen = {}, set()
    for key, group, uid, value in rows:
        _label(key, 128)
        _label(group, 10)
        if key in seen:
            raise ValueError('duplicate row key')
        seen.add(key)
        if by_id:
            _label(uid, 128)
        elif uid is not None:
            raise ValueError('row mode requires None for ID')
        bucket = groups.setdefault(group, {}).setdefault(uid if by_id else key, [])
        bucket.append((key, _number(value)))
    if not 1 <= len(groups) <= 10:
        raise ValueError('expected 1..10 groups')

    level = None
    if ci is not None:
        for field in ('source', 'method', 'field', 'basis', 'bounds'):
            if field not in ci:
                raise ValueError('missing CI metadata: ' + field)
        _label(ci['source'], 180)
        _label(ci['method'], 150)
        if any(token in ci["method"].lower() for token in ("%", "％", "percent ")):
            raise ValueError("give method name only; level belongs in field")
        level = confidence(ci['field'])
        if len(level) > 14:
            raise ValueError("level too long for legend")
        if ci['basis'] != ('id_mean' if by_id else 'row') or set(ci['bounds']) != set(groups):
            raise ValueError('CI basis or group mismatch')

    unit = 'within-group ID means' if by_id else 'observations'
    caption = f'{axis}. Filled squares: group means, equal weight per ' + ('ID after averaging rows within ID' if by_id else 'row') + '.'
    if detail:
        caption += f' Open circles: {unit}; vertical offsets separate marks only.'
    if level:
        caption += f" Horizontal bars: {level} confidence intervals ({ci['method']}; {ci['source']})."
    summary, extent = [], []
    for group, buckets in groups.items():
        units = [{'key': k, 'rows': pairs, 'value': _mean([v for _, v in pairs])}
                 for k, pairs in buckets.items()]
        values = [u['value'] for u in units]
        if detail and len(units) > 12:
            raise ValueError('too many detail marks; facet or request summary only')
        center = _mean(values)
        record = dict(group=group, units=units, mean=center, rows=sum(map(len, buckets.values())))
        caption += f" {group}: {record['rows']} rows" + (f', {len(units)} IDs' if by_id else '') + '.'
        extent.extend(values if detail else [center])
        if level:
            ref, low, high = map(_number, ci['bounds'][group])
            if ref != center:
                raise ValueError('CI center mismatch')
            if not low < center < high:
                raise ValueError('CI bounds must strictly enclose mean')
            record['interval'] = [low, high]
            extent.extend([low, high])
        summary.append(record)

    lo, hi = min(extent), max(extent)
    margin = (hi - lo) / 8 if hi > lo else (abs(lo) or 1) / 4
    lo, hi = lo - margin, hi + margin
    span = hi - lo
    if not isfinite(span) or span <= 0:
        raise ValueError('rescale axis')
    ticks = [format(lo + span * (i / 4), '.5g') for i in range(5)]
    if len(set(ticks)) != 5 or any(abs(float(t) - lo - span * (i / 4)) > span / 1000 for i, t in enumerate(ticks)):
        raise ValueError('tick precision inadequate; change units or offset')

    def x(v):
        return 110 + (v - lo) / span * 340

    step = 32 + (8 * max(len(r['units']) for r in summary) if detail else 0)
    base = 32 + step * len(summary)
    height = base + 44
    svg = ET.Element('svg', xmlns='http://www.w3.org/2000/svg', width='510pt', height=f'{height}pt',
                     viewBox=f'0 0 510 {height}', **{'font-family': 'sans-serif', 'font-size': '9'})
    ET.SubElement(svg, 'desc').text = caption

    def text(a, b, s, anchor='middle'):
        ET.SubElement(svg, 'text', x=str(a), y=str(b), **{'text-anchor': anchor}).text = s

    def line(a, b, c, d, color='#222', **extra):
        ET.SubElement(svg, 'line', x1=str(a), y1=str(b), x2=str(c), y2=str(d), stroke=color, **extra)

    for i, tick in enumerate(ticks):
        pos = 110 + i * 85
        line(pos, 24, pos, base, '#ddd')
        text(pos, base + 14, tick)
    line(110, base, 450, base)
    text(280, base + 32, axis)
    ET.SubElement(svg, "rect", x="26", y="7", width="8", height="8", fill="#00456b")
    text(40, 14, "Group mean", "start")
    if detail:
        ET.SubElement(svg, "circle", cx="142", cy="11", r="2.8", fill="white", stroke="#222")
        text(150, 14, unit, "start")
    if level:
        line(326, 11, 346, 11)
        text(352, 14, level + " CI", "start")
    for i, r in enumerate(summary):
        y = 42 + i * step
        text(99, y + 3, r['group'], 'end')
        if level:
            a, b = map(x, r['interval'])
            if min(x(r["mean"])-a, b-x(r["mean"])) < 6:
                raise ValueError("interval obscured by mark; change scale or layout")
            line(a, y, b, y, id=f'ci-{i}')
            for end in (a, b):
                line(end, y-4, end, y+4)
        ET.SubElement(svg, 'rect', id=f'mean-{i}', x=str(x(r['mean'])-4), y=str(y-4),
                      width='8', height='8', fill='#00456b')
        if detail:
            for j, u in enumerate(r['units']):
                ET.SubElement(svg, 'circle', id=f'unit-{i}-{j}', cx=str(x(u['value'])),
                              cy=str(y+12+j*8), r='2.8', fill='white', stroke='#222')
    audit = dict(groups=summary, axis=axis, domain=[lo, hi], detail=detail, basis=unit,
                 ci=ci, level=level, caption=caption, visual='UNVERIFIED')
    return ET.tostring(svg, encoding='unicode'), audit


def check_export(data, expected):
    """Check read-back bytes against fresh build output, not visual quality."""
    result = {'visual': 'UNVERIFIED', 'structure': 'FAIL', 'status': 'partial'}
    if data is None:
        result['structure'] = 'UNVERIFIED'
        result['reason'] = 'no export read back'
        return result
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError) as error:
        result['reason'] = str(error)
        return result
    if root.tag != '{http://www.w3.org/2000/svg}svg' or data != expected.encode('utf-8'):
        result['reason'] = 'wrong format or changed SVG'
        return result
    result.update(structure='PASS', size=len(data), width=root.get('width'), height=root.get('height'))
    return result
