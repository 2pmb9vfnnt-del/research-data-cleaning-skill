"""v2: reconcile whole observations before grouping. Python 3.9+, stdlib."""
from collections import Counter
from math import isfinite


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(x):
    return type(x) is str and bool(x.strip()) and x == x.strip()


def label(x):
    return text(x) or type(x) is int


def effective(rows, amendments, *, identity, evidence, group, receipts, excluded, duplicates):
    """Use canonical flat dict records, with source indices external to the payload.
    receipts: [(amendment index, expected identity tuple, citation)].
    excluded: same format, for documented non-effective candidates.
    duplicates: [(extra original index, keeper index, citation)].
    Returns (fresh rows in keeper order, audit); ambiguity aborts atomically.
    """
    require(type(rows) is list and rows and type(amendments) is list, 'need original list and amendment list')
    require(type(identity) is tuple and identity and all(map(text, identity)) and
            len(set(identity)) == len(identity) and text(evidence), 'need documented identity')
    require(text(group) and group not in identity, 'group cannot define identity')
    require(type(rows[0]) is dict and all(map(text, rows[0])) and
            set(identity + (group,)) <= rows[0].keys(), 'missing fields')
    schema = rows[0].keys()

    def check(row, where):
        require(type(row) is dict and row.keys() == schema, f'{where}: schema')
        require(all(v is None or type(v) in (str, int, bool) or
                    (type(v) is float and isfinite(v)) for v in row.values()), f'{where}: scalar or null required')
        key = tuple(row[c] for c in identity)
        require(all(map(label, key)), f'{where}: invalid identity')
        return key

    def links(items, limit, name):
        require(type(items) is list, f'{name}: need list')
        seen = set()
        for item in items:
            require(type(item) in (list, tuple) and len(item) == 3, f'{name}: bad link')
            i, target, ref = item
            require(type(i) is int and 0 <= i < limit and i not in seen and text(ref), f'{name}: invalid or repeated index or missing citation')
            seen.add(i)
            yield i, target, ref

    ids = [check(r, f'original {i}') for i, r in enumerate(rows)]
    changes = [check(r, f'amendment {i}') for i, r in enumerate(amendments)]
    removed = set()
    for i, j, ref in links(duplicates, len(rows), 'duplicate'):
        require(type(j) is int and 0 <= j < len(rows) and i != j and
                all(type(v) is type(rows[j][c]) and v == rows[j][c] for c, v in rows[i].items()),
                f'original {i}: not an exact copy')
        removed.add(i)
    require(not any(j in removed for _, j, _ in duplicates), 'duplicate chain or cycle')
    keep = {}
    for i, k in enumerate(ids):
        if i not in removed:
            require(k not in keep, f'original {i}: unresolved repeated identity (first {keep.get(k)})')
            keep[k] = i

    signed = {}
    for i, k, ref in links(receipts, len(changes), 'receipt'):
        require(type(k) is tuple and all(map(label, k)) and k == changes[i] and k in keep,
                f'amendment {i}: receipt or original mismatch')
        require(k not in signed, f'amendment {i}: multiple signed versions')
        signed[k] = (i, ref)

    accepted = {i for i, _ in signed.values()}
    rejected = {}
    for i, k, ref in links(excluded, len(changes), "excluded"):
        require(i not in accepted and type(k) is tuple and all(map(label, k)) and k == changes[i],
                f"amendment {i}: conflicting disposition or identity mismatch")
        rejected[i] = ref
    pending = set(range(len(changes))) - accepted - rejected.keys()
    require(not pending, f"missing disposition: {sorted(pending)}")

    out, lineage = [], []
    for k, j in keep.items():
        i, ref = signed.get(k, (None, None))
        chosen = rows[j] if i is None else amendments[i]
        require(label(chosen[group]), f'original {j}: unresolved final group')
        out.append(chosen.copy())
        lineage.append(dict(id=k, original=j, amendment=i, receipt=ref,
                            old_group=rows[j][group], final_group=chosen[group]))
    counts = Counter(r[group] for r in out)
    return out, dict(identity=identity, evidence=evidence, lineage=lineage, duplicates=duplicates,
                     excluded=excluded,
                     groups=list(counts.items()))


def paired(rows, *, pair, arm, levels, value):
    """Form second-minus-first differences; no implicit averaging or zero fill."""
    require(all(map(text, (pair, arm, value))) and len({pair, arm, value}) == 3 and
            type(levels) is tuple and len(levels) == 2 and all(map(label, levels)) and
            levels[0] != levels[1], 'need distinct fields and two ordered levels')
    cells = {}
    for i, r in enumerate(rows):
        require(type(r) is dict and {pair, arm, value} <= r.keys(), f'row {i}: missing fields')
        p, a, x = r[pair], r[arm], r[value]
        require(label(p) and label(a) and a in levels, f'row {i}: unknown pair or arm')
        require(x is None or type(x) is int or (type(x) is float and isfinite(x)), f'row {i}: invalid measurement')
        cell = cells.setdefault(p, {})
        require(a not in cell, f'row {i}: repeated pair-arm')
        cell[a] = x
    complete, incomplete = [], []
    for p, cell in cells.items():
        missing = [(a, 'null' if a in cell else 'absent') for a in levels if cell.get(a) is None]
        if missing:
            incomplete.append((p, missing))
        else:
            x, y = (cell[a] for a in levels)
            d = y - x
            require(type(d) is int or isfinite(d), 'difference overflow')
            complete.append((p, x, y, d))
    return complete, incomplete
