"""Shared JSON, path and result-contract support. No Office dependencies."""
import hashlib
import json
import re
from pathlib import Path


def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def write(p, value):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    tmp.replace(p)


def sha(p):
    with Path(p).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else hashlib.sha256(f.read()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def path(base, name):
    return (Path(base) / name).resolve()


class Missing(ValueError):
    pass


class Unverifiable(ValueError):
    pass


def require_file(root, name):
    if not isinstance(name, str) or not name.strip():
        raise Missing('缺少实际输入文件路径')
    p = path(root, name)
    if not p.is_file() or p.stat().st_size == 0:
        raise Missing(f'材料不存在或为空：{name}')
    return p


def text(value):
    return isinstance(value, str) and bool(value.strip())


def check(ok, message):
    if not ok:
        raise ValueError(message)


def short_type(spec):
    if isinstance(spec, dict):
        return spec.get('type')
    if isinstance(spec, str) and re.fullmatch(r'(string|integer|number|boolean|array|object|null)(?:\s*\([^)]*\))?', spec.strip()):
        return spec.split('(')[0].strip()
    return None


def type_ok(value, kind):
    lookup = {'array': list, 'object': dict, 'integer': int, 'number': (int, float),
              'string': str, 'boolean': bool, 'null': type(None)}
    if isinstance(kind, list):
        return any(type_ok(value, item) for item in kind)
    return not isinstance(kind, str) or kind not in lookup or (
        isinstance(value, lookup[kind]) and not (type(value) is bool and kind in ('number', 'integer')))


def contract_fields(case):
    c = case.get('output_contract')
    if isinstance(c, list):
        return {x if isinstance(x, str) else x.get('name', x.get('field')): x
                for x in c if isinstance(x, str) or isinstance(x, dict)}
    if not isinstance(c, dict):
        return {}
    required = c.get('required') if isinstance(c.get('required'), list) else []
    if isinstance(c.get('properties'), dict):
        return c['properties'] | {k: None for k in required if isinstance(k, str) and k not in c['properties']}
    if isinstance(c.get('fields'), (dict, list)):
        fields = c['fields'] if isinstance(c['fields'], dict) else contract_fields({'output_contract': c['fields']})
        names = c.get('required_fields') if isinstance(c.get('required_fields'), list) else required
        return fields | {k: None for k in names if isinstance(k, str) and k not in fields}
    if isinstance(c.get('required_fields'), list):
        return contract_fields({'output_contract': c['required_fields']}) | {k: v for k, v in c.items() if k not in ('required_fields', 'description')}
    if required and all(isinstance(k, str) for k in required):
        return {k: c.get(k) for k in required} | {k: v for k, v in c.items()
                if k not in ('required', 'type', 'description', 'title', '$schema', 'additionalProperties')}
    return c


def conform(value, spec, loc):
    if not type_ok(value, short_type(spec)):
        return [f'{loc}: 期望类型 {short_type(spec)}']
    if not isinstance(spec, dict):
        return []
    bad = []
    if 'enum' in spec and value not in spec['enum']:
        bad.append(f'{loc}: 不在允许值内')
    if isinstance(value, dict):
        if spec.get('additionalProperties') is False and isinstance(spec.get('properties'), dict):
            bad.extend(f'{loc}.{k}: 额外字段' for k in value.keys() - spec['properties'].keys())
        # A field descriptor may use required: true instead of a property-name list.
        for k in (spec['required'] if isinstance(spec.get('required'), list) else []):
            if k not in value:
                bad.append(f'{loc}.{k}: 缺失')
        for k, s in (spec.get('properties') or {}).items():
            if k in value:
                bad.extend(conform(value[k], s, f'{loc}.{k}'))
    if isinstance(value, list) and 'items' in spec:
        for i, x in enumerate(value):
            bad.extend(conform(x, spec['items'], f'{loc}[{i}]'))
    if isinstance(value, (str, dict, list)):
        minimum = spec.get({str: 'minLength', dict: 'minProperties', list: 'minItems'}[type(value)], 0)
        if len(value) < minimum:
            bad.append(f'{loc}: 长度不足')
    return bad


def apply_contract(case, result, fields, aliases):
    problems = []
    schema = case.get('output_contract')
    for k, spec in contract_fields(case).items():
        if (isinstance(schema, dict) and isinstance(schema.get('properties'), dict)
                and k not in schema.get('required', []) and k not in result
                and k not in fields and aliases.get(k) is None):
            continue
        if not text(k):
            problems.append('output_contract 中有不可解析的字段名')
            continue
        if k in ('case_id', 'status'):
            value = result[k]
        elif k in fields:
            value = fields[k]
        elif k in result:
            value = result[k]
        elif k in aliases:
            value = aliases[k]
        else:
            result[k] = None
            problems.append(f'{k}: 未绑定；按实际案例写结果字段')
            continue
        result[k] = value
        if value is None and short_type(spec) != 'null':
            problems.append(f'{k}: 当前无可交付值')
        else:
            problems.extend(conform(value, spec, k))
    return problems
