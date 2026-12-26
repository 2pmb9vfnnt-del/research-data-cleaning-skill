"""Size only selected chart text. Do not round-trip series or title strings."""
from hashlib import sha256
from pptx.oxml.ns import qn
from core import check, text
from office import xmlsig


FIELDS = {'axis_pt', 'legend_pt', 'axis_title_pt'}


def require_private_chart(sh, action):
    check(set(action) <= FIELDS | {'id', 'op', 'authorize_style', 'authorization'} and
          action.get('authorize_style') is True and FIELDS.intersection(action),
          'chart_font: 须逐图 authorize_style:true 并仅指定获准字号')
    check(type(action.get('id')) is int and sh is not None and sh.has_chart and
          sh._element.getparent().tag == qn('p:spTree') and not sh.rotation,
          'chart_font: 仅支持未旋转的顶层原生图 id')
    part = sh.chart.part
    # Distinct relations can point to one part, or one rId can be reused on a slide.
    edges = [r for r in sh.part.package.iter_rels() if not r.is_external and r.target_part is part]
    check(len(edges) == 1 and sum(n.get(qn('r:id')) == edges[0].rId for n in sh.part._element.iter()) == 1,
          'chart_font: 拒改共享图表部件')
    check(not any(r.is_external for r in part.rels.values()), 'chart_font: 不修改依赖外链的图表')


def size_chart(sh, action, minimum, *, new=False):
    part = sh.chart.part
    space = part._element
    before = xmlsig(space)
    chart = space.find(qn('c:chart'))
    legend = chart.find(qn('c:legend'))
    axes = [ax for ax in chart.find(qn('c:plotArea')) if ax.tag in (qn('c:catAx'), qn('c:dateAx'), qn('c:valAx'))]
    titles = [node for ax in axes for node in ax.findall(qn('c:title'))]
    requested = {k: action[k] for k in sorted(FIELDS) if k in action}
    if new:
        # Keep a little room for export quantization at the exact floor.
        requested.setdefault('axis_pt', max(16, minimum + .25))
        if legend is not None:
            requested.setdefault('legend_pt', max(18, minimum + .25))
        if titles:
            requested.setdefault('axis_title_pt', max(18, minimum + .25))
    changes = []
    for field, targets in [('axis_pt', axes), ('legend_pt', [] if legend is None else [legend]),
                           ('axis_title_pt', titles)]:
        if field not in requested:
            continue
        value = requested[field]
        check(targets and type(value) in (float, int) and minimum <= value <= 400 and round(value, 2) == value,
              f'{field}: 对象不存在或字号无效；须 ≥ {minimum} pt，最多两位小数')
        for node in targets:
            if field == 'axis_title_pt':
                # Accessing axis_title.text_frame can delete c:strRef. Never do so on a source chart.
                bodies = node.findall(qn('c:tx') + '/' + qn('c:rich')) + node.findall(qn('c:txPr'))
                check(bodies, 'chart_font: 无本地文字样式的链接轴标题不改')
            else:
                bodies = [node.get_or_add_txPr()]
                if field == 'legend_pt':
                    bodies += node.findall(qn('c:legendEntry') + '/' + qn('c:txPr'))
            for body in bodies:
                # Supply a default, and lift smaller explicit run/paragraph overrides in place.
                default = body.defRPr
                for pr in body.iter(qn('a:defRPr'), qn('a:rPr'), qn('a:endParaRPr')):
                    prev = pr.get('sz')
                    if prev is None and pr is not default:
                        continue
                    if prev is None or int(prev) < round(value * 100):
                        pr.set('sz', str(round(value * 100)))
                        changes.append({'role': field, 'element': space.getroottree().getpath(pr),
                                        'from_pt': int(prev)/100 if prev else None, 'to_pt': value})
    return {'font_targets_pt': requested, 'font_changes': changes, 'chart_xml_before': before,
            'chart_xml_after': xmlsig(space), 'embedded_sha256': {
                rid: sha256(rel.target_part.blob).hexdigest() for rid, rel in part.rels.items()
                if not rel.is_external and rel.reltype.endswith('/package')}}


def label_hints(sh):
    """Read-only expectations for basic bar/line charts, not reconstructed tick values."""
    chart = sh.chart.part._element.find(qn('c:chart'))
    area = chart.find(qn('c:plotArea'))
    series = [ser for plot in area if plot.tag in (qn('c:barChart'), qn('c:lineChart'))
              for ser in plot.findall(qn('c:ser'))]
    hints = []
    if series:
        def add(role, nodes):
            hints.extend({'role': role, 'text': n.text} for n in nodes if text(n.text))
        if chart.find(qn('c:legend')) is not None:
            for ser in series:
                add('legend', ser.xpath('./c:tx//c:v'))
        add('category', series[0].xpath('./c:cat/c:strRef/c:strCache/c:pt/c:v | ./c:cat/c:strLit/c:pt/c:v'))
        for ax in area:
            if ax.tag in (qn('c:catAx'), qn('c:valAx')):
                for title in ax.findall(qn('c:title')):
                    value = ''.join(t.text or '' for t in title.iter(qn('a:t')))
                    if text(value):
                        hints.append({'role': 'axis_title', 'text': value})
    return hints
