"""Independent replay of scoped metric authorizations, whole-scalar revisions and exact QC.

Standard library only. See SKILL.md for the tuple schema and interpretation.
"""
from fractions import Fraction
import json
import re
import sys

VERSION = '2.1'

_DECIMAL = re.compile(
    r'([+-]?)(?:([0-9]+)(?:\.([0-9]*))?|\.([0-9]+))(?:[eE]([+-]?[0-9]{1,3}))?'
)


def text(s):
    return isinstance(s, str) and bool(s.strip())


def number(s):
    """Parse finite decimal or scientific text exactly, without float conversion."""
    if not isinstance(s, str) or len(s) > 128:
        raise ValueError('expected finite decimal text')
    match = _DECIMAL.fullmatch(s)
    if match is None:
        raise ValueError('expected finite decimal text')
    sign, whole, fraction, leading, exponent = match.groups()
    if whole is None:
        whole, fraction = '0', leading
    else:
        fraction = fraction or ''
    digits = (whole + fraction).lstrip('0') or '0'
    value = Fraction(int(digits), 10 ** len(fraction))
    if exponent:
        value *= Fraction(10) ** int(exponent)
    return -value if sign == '-' else value


def coefficient(s):
    if isinstance(s, str) and s.count('/') == 1:
        numerator, denominator = map(number, s.split('/'))
        if denominator == 0:
            raise ValueError('zero denominator')
        return numerator / denominator
    return number(s)


def show(x, places, ties='even'):
    """Format a Fraction without decimal context or intermediate rounding."""
    if type(places) is not int or not 0 <= places <= 100 or ties not in ('even', 'away'):
        raise ValueError('unsupported display policy')
    if not isinstance(x, Fraction):
        raise TypeError('expected Fraction')
    q, r = divmod(abs(x.numerator) * 10 ** places, x.denominator)
    if 2 * r > x.denominator or (2 * r == x.denominator and (ties == 'away' or q % 2)):
        q += 1
    digits = str(q).zfill(places + 1)
    if places == 0:
        body = digits
    else:
        body = digits[:-places] + '.' + digits[-places:]
    return ('-' if x < 0 and q else '') + body


def index(items, n):
    out = {}
    for item in items:
        out.setdefault(item[:n], []).append(item[n:])
    return out


def _shape(items, n, name):
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, (list, tuple)) or len(item) != n:
            raise ValueError('%s[%d] must have %d fields' % (name, i, n))
        out.append(tuple(item))
    return out


def revisions(ids, edges):
    # Only a completely evidenced simple chain can withdraw records.
    adj = {i: set() for i in ids}
    successor, parents, bad, refs = {}, set(), set(), {}
    for old, new, ref in edges:
        if old not in ids or new not in ids:
            raise ValueError('unknown revision endpoint: %r' % ((old, new),))
        adj[old].add(new)
        adj[new].add(old)
        if old in successor or new in parents or not text(ref):
            bad.add(old)
        successor[old] = new
        parents.add(new)
        refs[old] = ref
    unseen = set(ids)
    while unseen:
        root = unseen.pop()
        group, stack = {root}, [root]
        while stack:
            fresh = adj[stack.pop()] & unseen
            unseen.difference_update(fresh)
            group.update(fresh)
            stack.extend(fresh)
        if group & bad or all(i in successor for i in group):
            bad.update(group)
    return successor, refs, bad


def replay(rows, links, rules, edges=()):
    """Return one verdict per immutable source ID. See SKILL.md for tuple schemas."""
    rows = _shape(rows, 6, 'rows')
    links = _shape(links, 4, 'links')
    rules = _shape(rules, 10, 'rules')
    edges = _shape(edges, 3, 'edges')
    ids = set()
    for row in rows:
        rid = row[0]
        if not text(rid) or rid in ids:
            raise ValueError('missing or duplicate source ID')
        ids.add(rid)
    nxt, refs, blocked = revisions(ids, edges)
    mapping, qc = index(links, 2), index(rules, 3)
    result = {}
    for rid, table, key, unit, role, raw in rows:
        d = result[rid] = {'status': 'hold'}
        if rid in blocked:
            d['reason'] = 'revision conflict or missing evidence'
            continue
        if rid in nxt:
            d.update(status='replaced', successor=nxt[rid], revision_ref=refs[rid])
            continue
        if not (text(table) and text(key)):
            d['reason'] = 'scope/key'
            continue
        matches = mapping.get((table, key), [])
        if len(matches) != 1:
            d.update(reason='scope/key', candidates=len(matches))
            continue
        metric, ref = matches[0]
        if not (text(metric) and text(ref)):
            d['reason'] = 'unproven mapping'
            continue
        d['metric'] = metric
        if not text(unit) or role not in ('point', 'width'):
            d['reason'] = 'unit/role/rule'
            continue
        matches = qc.get((metric, unit, role), [])
        if len(matches) != 1:
            d.update(reason='unit/role/rule', candidates=len(matches))
            continue
        target, scale, offset, low, high, closure, proof = matches[0]
        if not text(target) or not text(proof):
            d['reason'] = 'unproven conversion or QC'
            continue
        d['rule_ref'] = proof
        try:
            a, b = coefficient(scale), coefficient(offset)
            lo = None if low is None else number(low)
            hi = None if high is None else number(high)
            if not a or closure not in ('[]', '[)', '(]', '()') or (
                    lo is not None and hi is not None and
                    (lo > hi or (lo == hi and closure != '[]'))):
                raise ValueError('inconsistent rule')
        except ValueError:
            d['reason'] = 'bad rule'
            continue
        if raw is None:
            d['status'] = 'missing'
            continue
        try:
            x = number(raw)
        except ValueError:
            d['reason'] = 'unparsed value'
            continue
        if role == 'width' and x < 0:
            d['reason'] = 'negative half-width'
            continue
        y = abs(a) * x if role == 'width' else a * x + b
        below = lo is not None and (y < lo or (y == lo and closure[0] == '('))
        above = hi is not None and (y > hi or (y == hi and closure[1] == ')'))
        d.update(target=target, exact=str(y), status='invalid' if below or above else 'ok')
        if below or above:
            d['reason'] = 'lower' if below else 'upper'
    return result


def compare(verdicts, observations, places, ties='even'):
    """Compare a reopened, one-per-source audit projection; emit all differences."""
    if not isinstance(verdicts, dict):
        raise ValueError('verdicts must be a mapping')
    actual = index(_shape(observations, 5, 'observations'), 1)
    errors = {}
    for rid in sorted(verdicts):
        d = verdicts[rid]
        valid = d['status'] == 'ok'
        value = show(Fraction(d['exact']), places, ties) if valid else None
        expected = (d['status'], d.get('metric'), d.get('target') if valid else None, value)
        seen = actual.pop((rid,), [])
        if seen != [expected]:
            errors[rid] = (expected, seen)
    for (rid,), seen in sorted(actual.items()):
        errors[rid] = (None, seen)
    return errors


_USAGE = 'usage: recheck.py BUNDLE.json [-o AUDIT.json]'


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv in (['-h'], ['--help']):
        print(_USAGE)
        return 0
    if len(argv) not in (1, 3) or (len(argv) == 3 and argv[1] not in ('-o', '--out')):
        print(_USAGE, file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding='utf-8-sig') as f:
            bundle = json.load(f)
        if not isinstance(bundle, dict):
            raise ValueError('bundle root must be an object')
        for key in ('rows', 'links', 'rules'):
            if key not in bundle:
                raise ValueError('bundle is missing %s' % key)
        verdicts = replay(
            bundle['rows'], bundle['links'], bundle['rules'], bundle.get('edges', [])
        )
        counts = {}
        for d in verdicts.values():
            counts[d['status']] = counts.get(d['status'], 0) + 1
        report = {'version': VERSION, 'counts': counts, 'verdicts': verdicts}
        if 'observations' in bundle:
            if type(bundle.get('places')) is not int:
                raise ValueError('observations require integer places')
            differences = compare(
                verdicts, bundle['observations'], bundle['places'], bundle.get('ties', 'even')
            )
            report['differences'] = differences
            report['difference_count'] = len(differences)
        payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n'
        if len(argv) == 3:
            with open(argv[2], 'w', encoding='utf-8', newline='\n') as f:
                f.write(payload)
        else:
            sys.stdout.write(payload)
        return 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        sys.stderr.write('recheck error: %s\n' % exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
