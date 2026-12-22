"""Independent replay of scoped authorizations, whole-record revisions and QC."""
from fractions import Fraction
import re

VERSION = '2.0'


def text(s):
    return isinstance(s, str) and bool(s.strip())


def number(s):
    if not isinstance(s, str) or not re.fullmatch(
            r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?', s) or len(s) > 128:
        raise ValueError('expected finite decimal text')
    return Fraction(s)


def coefficient(s):
    if isinstance(s, str) and s.count("/") == 1:
        p, q = map(number, s.split("/"))
        if not q:
            raise ValueError("zero denominator")
        return p / q
    return number(s)


def show(x, places, ties='even'):
    """Format a Fraction without decimal context or intermediate rounding."""
    if type(places) is not int or not 0 <= places <= 100 or ties not in ('even', 'away'):
        raise ValueError('unsupported display policy')
    if not isinstance(x, Fraction):
        raise TypeError('expected Fraction')
    q, r = divmod(abs(x.numerator) * 10**places, x.denominator)
    if 2*r > x.denominator or (2*r == x.denominator and (ties == 'away' or q % 2)):
        q += 1
    digits = str(q).zfill(places + 1)
    return ('-' if x < 0 and q else '') + (digits[:-places]+'.'+digits[-places:] if places else digits)


def index(items, n):
    out = {}
    for item in items:
        out.setdefault(tuple(item[:n]), []).append(tuple(item[n:]))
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
    rows = list(rows)
    ids = {r[0] for r in rows}
    if len(ids) != len(rows) or not all(map(text, ids)):
        raise ValueError('missing or duplicate source ID')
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
        matches = mapping.get((table, key), [])
        if not all(map(text, (table, key))) or len(matches) != 1:
            d.update(reason='scope/key', candidates=len(matches))
            continue
        metric, ref = matches[0]
        if not text(metric) or not text(ref):
            d['reason'] = 'unproven mapping'
            continue
        d.update(metric=metric, map_ref=ref)
        matches = qc.get((metric, unit, role), [])
        if not text(unit) or role not in ('point', 'width') or len(matches) != 1:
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
        y = abs(a)*x if role == 'width' else a*x+b
        below = lo is not None and (y < lo or (y == lo and closure[0] == '('))
        above = hi is not None and (y > hi or (y == hi and closure[1] == ')'))
        d.update(target=target, exact=str(y), status='invalid' if below or above else 'ok')
        if below or above:
            d['reason'] = 'lower' if below else 'upper'
    return result


def compare(verdicts, observations, places, ties='even'):
    """Compare a reopened, one-per-source audit projection; emit all differences."""
    actual = index(observations, 1)
    errors = {}
    for rid, d in verdicts.items():
        valid = d['status'] == 'ok'
        value = show(Fraction(d['exact']), places, ties) if valid else None
        expected = (d['status'], d.get('metric'), d.get('target') if valid else None, value)
        seen = actual.pop((rid,), [])
        if seen != [expected]:
            errors[rid] = (expected, seen)
    for (rid,), seen in actual.items():
        errors[rid] = (None, seen)
    return errors
