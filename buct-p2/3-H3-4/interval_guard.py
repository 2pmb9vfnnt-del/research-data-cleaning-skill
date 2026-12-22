"""Conservative field grammar, not a free-text percentage extractor."""
import re
from decimal import Decimal

_LABEL = r'(?:CI|confidence[ \t-]+(?:interval|level)|置信(?:区间|水平|度))'
_VALUE = r'([0-9]+(?:\.[0-9]+)?)[ \t]*(?:[%％]|percent)'
_BIND = r'\s*(?:[:：=]|of\b|为|是)?\s*'
_FLAGS = re.I | re.ASCII
_DIRECT = re.compile(_LABEL + _BIND + _VALUE, _FLAGS)
_REVERSE = re.compile(_VALUE + r'\s*' + _LABEL, _FLAGS)
_PAREN = re.compile(_LABEL + r'\s*\(\s*' + _VALUE + r'\s*\)', _FLAGS)
_OTHER = re.compile(r'(?:missing(?: rate)?|response rate|dropout rate|缺失率|响应率|脱落率)\s*[:：=]\s*' + _VALUE, _FLAGS)


def confidence(field):
    """Return the first spelling of one explicit CI level; reject unknown clauses."""
    if not isinstance(field, str):
        raise ValueError('expected CI field text')
    text = field.translate(str.maketrans('（）', '()')).replace('\xa0', ' ')
    levels = {}
    for part in re.split(r'[;；,，\n]', text):
        part = part.strip()
        if not part or _OTHER.fullmatch(part):
            continue
        match = (_DIRECT.fullmatch(part) or _REVERSE.fullmatch(part)
                 or _PAREN.fullmatch(part))
        if not match:
            raise ValueError('unrecognized or ambiguous CI field clause')
        number = match[1]
        value = Decimal(number)
        if not 0 < value < 100:
            raise ValueError('confidence level outside (0,100)')
        levels.setdefault(value, number + '%')
    if len(levels) != 1:
        raise ValueError('missing or conflicting CI level')
    return next(iter(levels.values()))
