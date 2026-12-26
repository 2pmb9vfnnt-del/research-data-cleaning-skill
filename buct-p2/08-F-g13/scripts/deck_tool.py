#!/usr/bin/env python3
"""Template inspection, plan validation, editable deck build, audit and strict finalize.

Dependencies: python-pptx>=0.6.21; Pillow>=9; pypdf>=3.
PDF extraction and office rendering are delegated to environment tools.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from importlib.metadata import version as pkg_version
from pathlib import Path
from zipfile import ZipFile

try:
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER, MSO_SHAPE_TYPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt
except ImportError:
    Presentation = None
    PP_PLACEHOLDER = MSO_SHAPE_TYPE = PP_ALIGN = None
    Inches = Pt = None

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

VERSION = "2.4.0"
EMU = 914400
DEFAULT_ROLES = ("title", "question", "method", "result", "limitation", "conclusion")
VALID_KIND = {"experiment", "simulation", "theory", "background", "schematic", "metadata"}
VALID_OWNER = {"this_work", "other", "unclear"}
VALID_CONF = {"high", "medium", "low"}
CONTRACT_META = {"description", "note", "notes", "schema", "version", "_comment"}
PROMPT_RE = re.compile(r"click to (?:add|edit)|单击此处|单击添加|单击以添加|点击添加|lorem ipsum", re.I)
TITLE_TYPES = None
CONTENT_TYPES = None


def _die(message):
    raise SystemExit(f"ERROR: {message}")


def _require_pptx():
    if Presentation is None:
        _die("缺少 python-pptx。请安装：python3 -m pip install 'python-pptx>=0.6.21' Pillow")


def _init_types():
    global TITLE_TYPES, CONTENT_TYPES
    TITLE_TYPES = (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
    CONTENT_TYPES = (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.PICTURE)


def _load(path):
    p = Path(path)
    if not p.is_file():
        _die(f"文件不存在：{p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        _die(f"JSON 读取失败：{p}: {exc}")


def _dump(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy(src, dst):
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copy2(src, dst)
    return dst.resolve()


def _inches(v):
    return None if v is None else round(int(v) / EMU, 3)


def _int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _pkgv(name):
    try:
        return pkg_version(name)
    except Exception:
        return "unknown"


def _dedup(items):
    out, seen = [], set()
    for item in items:
        key = str(item)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _present(v):
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, tuple, dict)):
        return bool(v)
    return True


def _lookup(obj, key):
    cur = obj
    for part in str(key).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _contract_fields(contract):
    out = []

    def add(v):
        if isinstance(v, str) and v.strip():
            v = v.strip()
            if v not in out:
                out.append(v)

    def collect(obj):
        if isinstance(obj, str):
            add(obj)
        elif isinstance(obj, list):
            for item in obj:
                collect(item)
        elif isinstance(obj, dict):
            if "name" in obj:
                add(obj["name"])
            if "field" in obj:
                add(obj["field"])
            explicit = any(k in obj for k in ("required", "required_fields", "fields"))
            if explicit:
                for key in ("required", "required_fields", "fields"):
                    if key in obj:
                        collect(obj[key])
            elif "name" not in obj and "field" not in obj:
                for key in obj:
                    if key not in CONTRACT_META:
                        add(key)

    if isinstance(contract, dict) and any(k in contract for k in ("required", "required_fields", "fields")):
        collect(contract)
    else:
        collect(contract)
    return out


def _items(body):
    if isinstance(body, str):
        return [{"text": body, "level": 0}]
    if isinstance(body, dict):
        body = [body]
    out = []
    for item in body or []:
        if isinstance(item, str):
            out.append({"text": item, "level": 0})
        elif isinstance(item, dict):
            out.append({"text": str(item.get("text", "")), "level": _int(item.get("level", 0))})
    return out


def _asset(raw, plan_path):
    p = Path(str(raw))
    if not p.is_absolute():
        p = (Path(plan_path or ".").resolve().parent / p).resolve()
    return p


def _norm(text):
    return re.sub(r"\s+", "", str(text or ""))


def validate_plan(plan, ledger, plan_path=None):
    errors, warnings = [], []
    if not isinstance(plan, dict):
        return {"ok": False, "errors": ["plan 顶层必须是对象"], "warnings": []}
    if not isinstance(ledger, dict) or not isinstance(ledger.get("evidence"), list):
        return {"ok": False, "errors": ["证据账本必须是含 evidence 数组的对象"], "warnings": []}
    records = ledger["evidence"]
    by_id = {}
    for ev in records:
        if not isinstance(ev, dict):
            errors.append("证据条目必须是对象")
            continue
        eid = ev.get("id")
        if not eid:
            errors.append("证据条目缺少 id")
            continue
        eid = str(eid)
        if eid in by_id:
            errors.append(f"证据编号重复：{eid}")
        by_id[eid] = ev
        for key in ("source_file", "locator", "quote", "kind", "ownership", "confidence"):
            if not _present(ev.get(key)):
                errors.append(f"证据 {eid} 缺少字段 {key}")
        if ev.get("kind") not in VALID_KIND:
            errors.append(f"证据 {eid} 的 kind 不合法：{ev.get('kind')}")
        if ev.get("ownership") not in VALID_OWNER:
            errors.append(f"证据 {eid} 的 ownership 不合法：{ev.get('ownership')}")
        if ev.get("confidence") not in VALID_CONF:
            errors.append(f"证据 {eid} 的 confidence 不合法：{ev.get('confidence')}")

    case_id = str(plan.get("case_id") or "").strip()
    if not case_id:
        errors.append("plan 缺少 case_id")
    if case_id and ledger.get("case_id") and case_id != str(ledger.get("case_id")):
        errors.append("plan 与 evidence ledger 的 case_id 不一致")
    if not str(plan.get("audience") or "").strip():
        errors.append("plan 缺少 audience；受众必须显式记录")
    duration = _int(plan.get("duration_sec"), 0)
    if duration <= 0:
        errors.append("duration_sec 必须为正整数")

    mode, count = "", 0
    sc = plan.get("slide_constraint")
    if not isinstance(sc, dict):
        errors.append("slide_constraint 必须是 {mode, count} 对象")
    else:
        mode = str(sc.get("mode") or "")
        count = _int(sc.get("count"), 0)
        if mode not in {"exact", "max"}:
            errors.append(f"slide_constraint.mode 必须是 exact 或 max：{mode!r}")
        if count <= 0:
            errors.append("slide_constraint.count 必须为正整数")

    pages = plan.get("pages")
    if not isinstance(pages, list) or not pages:
        return {"ok": False, "errors": errors + ["pages 必须是非空数组"], "warnings": warnings}
    if count > 0:
        if mode == "exact" and len(pages) != count:
            errors.append(f"固定页数要求 {count} 页，实际计划 {len(pages)} 页")
        if mode == "max" and len(pages) > count:
            errors.append(f"计划 {len(pages)} 页超过上限 {count} 页")

    total, seen_existing, roles = 0, set(), set()
    for i, page in enumerate(pages):
        if not isinstance(page, dict):
            errors.append(f"第 {i + 1} 页不是对象")
            continue
        label = f"第 {i + 1} 页"
        if page.get("page") != i + 1:
            errors.append(f"{label} page 字段应为 {i + 1}")
        for key in ("title", "claim", "notes", "role"):
            if not str(page.get(key, "")).strip():
                errors.append(f"{label} 缺少 {key}")
        role = str(page.get("role", "")).strip()
        if role:
            roles.add(role)
        title = str(page.get("title", "")).strip()
        claim = str(page.get("claim", "")).strip()
        notes = str(page.get("notes", "")).strip()
        if len(title) > 60:
            warnings.append(f"{label} 标题较长（{len(title)} 字符），需确认不溢出")
        if len(claim) > 160:
            warnings.append(f"{label} claim 较长，建议压缩")
        if notes and len(notes) < 12:
            warnings.append(f"{label} 备注偏短，可能不足以提示讲解")

        refs = page.get("evidence", [])
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list):
            errors.append(f"{label} evidence 必须是数组")
            refs = []
        if not refs:
            errors.append(f"{label} 没有证据引用；封面也须关联题名页或书目记录")
        page_refs = {str(x) for x in refs}
        caveat = False
        for ref in refs:
            ref = str(ref)
            if ref not in by_id:
                errors.append(f"{label} 引用了不存在的证据 {ref}")
                continue
            ev = by_id[ref]
            if role in {"result", "conclusion"} and (ev.get("kind") == "schematic" or ev.get("ownership") == "other"):
                caveat = True
        if caveat and not str(page.get("evidence_caveat", "")).strip():
            errors.append(f"{label} 用示意图或他人证据支撑结果/结论，必须填写 evidence_caveat")

        sec = _int(page.get("planned_sec"), 0)
        if sec <= 0:
            errors.append(f"{label} planned_sec 必须为正整数")
        total += max(0, sec)

        body = _items(page.get("body", []))
        if len(body) > 8:
            errors.append(f"{label} 正文要点超过 8 条")
        elif len(body) > 6:
            warnings.append(f"{label} 正文要点超过 6 条，检查是否应拆页")
        for item in body:
            text = item["text"].strip()
            if not text:
                errors.append(f"{label} 含空要点")
            if len(text) > 180:
                errors.append(f"{label} 单条要点超过 180 字符")
            elif len(text) > 120:
                warnings.append(f"{label} 单条要点超过 120 字符")
            if item["level"] < 0 or item["level"] > 4:
                errors.append(f"{label} 要点 level 超出 0-4")

        if not page.get("layout") and page.get("existing_slide") is None:
            warnings.append(f"{label} 未指定 layout，将按 role 回退")
        if page.get("existing_slide") is not None:
            old = _int(page["existing_slide"], 0)
            if old <= 0:
                errors.append(f"{label} existing_slide 应为 1 起始正整数")
            elif old in seen_existing:
                errors.append(f"{label} 重复引用 existing_slide={old}")
            seen_existing.add(old)

        body_text = " ".join(x["text"] for x in body)
        if notes and (notes == title or notes == claim or _norm(notes) == _norm(body_text)):
            warnings.append(f"{label} 备注与标题/主张/正文重复，应写解释、过渡或补充证据")

        checks = page.get("fact_checks")
        if checks is None:
            checks = []
        if not isinstance(checks, list):
            errors.append(f"{label} fact_checks 必须是数组")
            checks = []
        for j, check in enumerate(checks, 1):
            if not isinstance(check, dict):
                errors.append(f"{label} 第 {j} 条 fact_checks 不是对象")
                continue
            for key in ("text", "evidence", "locator", "check"):
                if not str(check.get(key, "")).strip():
                    errors.append(f"{label} 第 {j} 条 fact_checks 缺少 {key}")
            ev_refs = check.get("evidence")
            if isinstance(ev_refs, str):
                ev_refs = [ev_refs]
            if not isinstance(ev_refs, list) or not ev_refs:
                errors.append(f"{label} 第 {j} 条 fact_checks 必须给出非空证据引用")
                ev_refs = []
            for ref in ev_refs:
                ref = str(ref)
                if ref not in by_id:
                    errors.append(f"{label} 第 {j} 条 fact_checks 引用不存在的证据 {ref}")
                elif ref not in page_refs:
                    errors.append(f"{label} 第 {j} 条 fact_checks 的证据 {ref} 未纳入本页 evidence")
        needs = role in {"result", "conclusion"} or (
            role != "title" and bool(re.search(r"\d|%|图\s*\d|表\s*\d|Fig\.?|Table", title + " " + claim + " " + body_text, re.I))
        )
        if needs and not checks:
            errors.append(f"{label} 结果/结论或含数字、单位、图号的页面缺少 fact_checks")

        image = page.get("image")
        if image is not None:
            if not isinstance(image, dict) or not image.get("path"):
                errors.append(f"{label} image 必须是含 path 的对象")
            else:
                asset = _asset(image["path"], plan_path)
                if not asset.is_file():
                    errors.append(f"{label} 图像不存在：{asset}")
            caption = str((image or {}).get("caption", "")).strip()
            if not caption:
                errors.append(f"{label} 图像缺少 caption；需保留编号、来源和说明")
            elif len(caption) > 180:
                warnings.append(f"{label} 图注超过 180 字符，检查版面")

    required = plan.get("required_roles")
    if required is None:
        required = list(DEFAULT_ROLES)
    if not isinstance(required, list) or not required:
        errors.append("required_roles 必须是非空数组")
    else:
        missing = [str(r) for r in required if str(r) not in roles]
        if missing:
            errors.append("主线必需角色缺失：" + ", ".join(missing))

    if duration > 0:
        tol = max(15, int(duration * 0.05))
        if abs(total - duration) > tol:
            errors.append(f"计划时长合计 {total}s 与目标 {duration}s 相差超过 {tol}s")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "pages": len(pages), "audience": plan.get("audience"), "planned_sec": total,
            "target_sec": duration, "evidence_records": len(records),
            "required_roles": required,
        },
    }


def _theme_fonts(path):
    names = set()
    try:
        with ZipFile(path) as zf:
            for name in zf.namelist():
                if name.startswith("ppt/theme/") and name.endswith(".xml"):
                    text = zf.read(name).decode("utf-8", "ignore")
                    names.update(re.findall(r'typeface="([^"]+)"', text))
    except Exception:
        pass
    return sorted(x for x in names if x)


def _ph_record(ph):
    pf = ph.placeholder_format
    return {
        "idx": pf.idx, "type": str(pf.type), "name": ph.name,
        "left_in": _inches(ph.left), "top_in": _inches(ph.top),
        "width_in": _inches(ph.width), "height_in": _inches(ph.height),
    }


def cmd_inspect(a):
    _require_pptx()
    prs = Presentation(str(a.pptx))
    out = {
        "file": str(a.pptx), "slide_width_in": _inches(prs.slide_width),
        "slide_height_in": _inches(prs.slide_height), "theme_fonts": _theme_fonts(a.pptx),
        "layouts": [], "slides": [],
    }
    for i, layout in enumerate(prs.slide_layouts):
        out["layouts"].append({"index": i, "name": layout.name, "placeholders": [_ph_record(ph) for ph in layout.placeholders]})
    for i, slide in enumerate(prs.slides, 1):
        shapes = []
        for sh in slide.shapes:
            rec = {
                "name": sh.name, "type": str(sh.shape_type),
                "left_in": _inches(sh.left), "top_in": _inches(sh.top),
                "width_in": _inches(sh.width), "height_in": _inches(sh.height),
            }
            if sh.is_placeholder:
                rec["placeholder_idx"] = sh.placeholder_format.idx
                rec["placeholder_type"] = str(sh.placeholder_format.type)
            if sh.has_text_frame:
                rec["text"] = sh.text_frame.text[:240]
            shapes.append(rec)
        out["slides"].append({"page": i, "shapes": shapes})
    _dump(a.out, out)
    print(json.dumps({"ok": True, "out": str(a.out), "layouts": len(out["layouts"])}, ensure_ascii=False))
    return 0


def _ph_type(sh):
    if not getattr(sh, "is_placeholder", False):
        return None
    try:
        return sh.placeholder_format.type
    except Exception:
        return None


def _is_title(sh):
    return _ph_type(sh) in TITLE_TYPES


def _is_content(sh):
    return _ph_type(sh) in CONTENT_TYPES


def _body_nonempty(page):
    return any(x["text"].strip() for x in _items(page.get("body", [])))


def _has_title(layout):
    return any(_is_title(ph) for ph in layout.placeholders)


def _content_count(layout):
    return sum(1 for ph in layout.placeholders if ph.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT))


def _pick_layout(prs, ref, page):
    layouts = list(prs.slide_layouts)
    if not layouts:
        _die("模板没有可用版式")
    requested = ref not in (None, "")
    if isinstance(ref, int):
        if 0 <= ref < len(layouts):
            return layouts[ref], None
        return layouts[0], f"版式索引 {ref} 越界，回退到 {layouts[0].name}"
    if ref is not None and str(ref).strip().isdigit():
        idx = int(str(ref))
        if 0 <= idx < len(layouts):
            return layouts[idx], None
    if requested:
        wanted = str(ref).strip()
        for lay in layouts:
            if lay.name == wanted:
                return lay, None
        low = wanted.lower()
        for lay in layouts:
            if low in lay.name.lower() or lay.name.lower() in low:
                return lay, None
    role = str(page.get("role", ""))
    msg = f"未找到版式 {ref!r}，按 role={role!r} 回退" if requested else None
    if role in {"title", "cover"}:
        cands = [l for l in layouts if _has_title(l) and _content_count(l) <= 2]
        if cands:
            return cands[0], msg
    cands = [l for l in layouts if _has_title(l) and _content_count(l) >= 1]
    if cands:
        return max(cands, key=_content_count), msg
    return layouts[0], msg


def _bounds(shape, prs):
    width, height = int(prs.slide_width), int(prs.slide_height)
    if shape is None:
        return (int(width * 0.07), int(height * 0.22), int(width * 0.86), int(height * 0.68))
    left = int(shape.left) if shape.left is not None else int(width * 0.07)
    top = int(shape.top) if shape.top is not None else int(height * 0.22)
    w = int(shape.width) if shape.width is not None else int(width * 0.86)
    h = int(shape.height) if shape.height is not None else int(height * 0.68)
    return (left, top, w, h)


def _set_text(shape, text, size=None):
    tf = shape.text_frame
    tf.clear()
    para = tf.paragraphs[0]
    para.text = str(text)
    if size:
        for run in para.runs:
            run.font.size = Pt(size)


def _write_items(tf, items, prefix=False):
    tf.clear()
    for i, item in enumerate(items):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        level = max(0, min(4, int(item.get("level", 0))))
        para.level = level
        text = str(item.get("text", ""))
        if prefix and text:
            text = ("• " if level == 0 else "– ") + text
        para.text = text


def _drop(shape):
    element = shape._element
    element.getparent().remove(element)


def _add_picture(slide, path, box):
    try:
        from PIL import Image
    except ImportError:
        _die("插入图片需要 Pillow。请安装：python3 -m pip install Pillow")
    left, top, width, height = [int(x) for x in box]
    if width <= 0 or height <= 0:
        _die("图像区域尺寸无效")
    with Image.open(path) as im:
        iw, ih = im.size
    if iw <= 0 or ih <= 0:
        _die(f"图像尺寸无效：{path}")
    ratio = iw / ih
    if width / height > ratio:
        out_h, out_w = height, int(height * ratio)
    else:
        out_w, out_h = width, int(width / ratio)
    out_left = left + (width - out_w) // 2
    out_top = top + (height - out_h) // 2
    pic = slide.shapes.add_picture(str(path), out_left, out_top, width=out_w, height=out_h)
    return pic, (out_left, out_top, out_w, out_h)


def _add_caption(slide, prs, text, box):
    left, top, width, height = box
    cap_top = min(top + height + int(Inches(0.03)), int(prs.slide_height) - int(Inches(0.34)))
    cap_top = max(cap_top, top)
    box = slide.shapes.add_textbox(left, cap_top, width, int(Inches(0.30)))
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.text = str(text)
    for para in tf.paragraphs:
        para.alignment = PP_ALIGN.CENTER
        for run in para.runs:
            run.font.size = Pt(11)


def _notes_text(page):
    parts = []
    if page.get("notes"):
        parts.append(str(page["notes"]).strip())
    if page.get("transition"):
        parts.append("过渡：" + str(page["transition"]).strip())
    qa = page.get("qa")
    if isinstance(qa, list):
        qa = "；".join(str(x) for x in qa)
    if qa:
        parts.append("问答备用：" + str(qa).strip())
    refs = page.get("evidence", [])
    if isinstance(refs, str):
        refs = [refs]
    parts.append(f"[计划 {_int(page.get('planned_sec'), 0)}s；证据 {', '.join(str(x) for x in refs)}]")
    return "\n\n".join(x for x in parts if x)


def _fill_slide(slide, page, prs, plan_path, warnings):
    title = str(page.get("title", "") or "")
    tsh = slide.shapes.title
    if tsh is not None:
        _set_text(tsh, title)
    elif title:
        left, top, width, _ = _bounds(None, prs)
        box = slide.shapes.add_textbox(left, top, width, int(Inches(0.90)))
        box.name = "Title Fallback"
        _set_text(box, title, 28)
        warnings.append(f"第 {page.get('page')} 页缺少标题占位符，已添加原生标题文本框")

    content = [
        ph for ph in slide.placeholders
        if not _is_title(ph) and ph.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.PICTURE)
    ]
    text_phs = [ph for ph in content if ph.placeholder_format.type != PP_PLACEHOLDER.PICTURE]
    body_ph = text_phs[0] if text_phs else None
    items = _items(page.get("body", []))
    if body_ph is not None:
        if items:
            _write_items(body_ph.text_frame, items)
        else:
            _drop(body_ph)
            body_ph = None
    elif items:
        left, top, width, height = _bounds(None, prs)
        box = slide.shapes.add_textbox(left, top, width, height)
        box.name = "Body Fallback"
        tf = box.text_frame
        tf.word_wrap = True
        _write_items(tf, items, True)
        for para in tf.paragraphs:
            for run in para.runs:
                run.font.size = Pt(18)
        warnings.append(f"第 {page.get('page')} 页缺少正文占位符，已添加原生文本框")

    image = page.get("image")
    if image:
        image_path = _asset(image.get("path", ""), plan_path)
        pic_ph = next((ph for ph in content if ph.placeholder_format.type == PP_PLACEHOLDER.PICTURE), None)
        image_box = None
        if pic_ph is not None:
            image_box = _bounds(pic_ph, prs)
            _drop(pic_ph)
        elif len(text_phs) > 1:
            target = text_phs[1]
            image_box = _bounds(target, prs)
            _drop(target)
        elif body_ph is not None:
            left, top, width, height = _bounds(body_ph, prs)
            body_ph.left = left
            body_ph.width = int(width * 0.47)
            image_box = (left + int(width * 0.53), top, int(width * 0.47), height)
        else:
            left, top, width, height = _bounds(None, prs)
            image_box = (left, top, width, int(height * 0.90))
        _, actual = _add_picture(slide, image_path, image_box)
        caption = str(image.get("caption", "")).strip()
        if caption:
            _add_caption(slide, prs, caption, actual)
        else:
            warnings.append(f"第 {page.get('page')} 页图像没有图注")
    slide.notes_slide.notes_text_frame.text = _notes_text(page)


def _remove_unused(prs, keep_ids):
    lst = prs.slides._sldIdLst
    for sld_id in list(lst):
        if int(sld_id.get("id")) not in keep_ids:
            lst.remove(sld_id)


def _reorder(prs, ordered):
    lst = prs.slides._sldIdLst
    by_id = {int(s.get("id")): s for s in list(lst)}
    new_order = [by_id[slide.slide_id] for slide in ordered]
    if len(new_order)!=len(by_id) or len(set(new_order))!=len(by_id):
        raise ValueError("invalid slide permutation")
    for item in new_order:
        lst.append(item)


def _audit_static(prs, plan=None, min_font=10.0):
    _init_types()
    errors, warnings = [], []
    slides = list(prs.slides)
    pages = plan.get("pages", []) if isinstance(plan, dict) else []
    if plan and len(slides) != len(pages):
        errors.append(f"演示页数 {len(slides)} 与计划 {len(pages)} 不一致")
    width, height = int(prs.slide_width), int(prs.slide_height)
    for idx, slide in enumerate(slides, 1):
        notes = ""
        if slide.has_notes_slide:
            tf = slide.notes_slide.notes_text_frame
            notes = tf.text if tf is not None else ""
        if not notes.strip():
            errors.append(f"第 {idx} 页缺少讲解备注")
        if plan and idx <= len(pages):
            page = pages[idx - 1]
            expected = str(page.get("title", "")).strip()
            tsh = slide.shapes.title
            if tsh is None:
                tsh = next((sh for sh in slide.shapes if sh.name == "Title Fallback"), None)
            actual = tsh.text_frame.text.strip() if tsh is not None and getattr(tsh, "has_text_frame", False) else ""
            if expected and actual != expected:
                errors.append(f"第 {idx} 页标题与计划不一致")
            all_text = "\n".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)
            for item in _items(page.get("body", [])):
                if item["text"] and item["text"] not in all_text:
                    errors.append(f"第 {idx} 页未找到计划要点：{item['text'][:30]}")
            if page.get("image") and not any(sh.shape_type == MSO_SHAPE_TYPE.PICTURE for sh in slide.shapes):
                errors.append(f"第 {idx} 页计划含图像但演示页未找到图片")
        for shape in slide.shapes:
            coords = (shape.left, shape.top, shape.width, shape.height)
            if all(v is not None for v in coords):
                if shape.left < -Inches(0.05) or shape.top < -Inches(0.05):
                    warnings.append(f"第 {idx} 页对象 {shape.name} 越出上/左边界")
                if shape.left + shape.width > width + Inches(0.05):
                    warnings.append(f"第 {idx} 页对象 {shape.name} 越出右边界")
                if shape.top + shape.height > height + Inches(0.05):
                    warnings.append(f"第 {idx} 页对象 {shape.name} 越出下边界")
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    for run in para.runs:
                        if run.font.size is not None and run.font.size.pt < min_font:
                            warnings.append(f"第 {idx} 页 {shape.name} 直接字号 {run.font.size.pt}pt 小于 {min_font}pt")
        searchable = "\n".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame) + "\n" + notes
        if PROMPT_RE.search(searchable) or any(m in searchable for m in ("TODO", "TBD")):
            errors.append(f"第 {idx} 页残留模板提示或未完成标记")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "slide_count": len(slides)}


def _shape_map(slide):
    return {int(sh.shape_id): sh for sh in slide.shapes}


def _image_sha(shape):
    try:
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            return hashlib.sha256(shape.image.blob).hexdigest()
    except Exception:
        return None
    return None


def _signature(shape):
    out = {
        "type": str(shape.shape_type),
        "box": [int(shape.left or 0), int(shape.top or 0), int(shape.width or 0), int(shape.height or 0)],
    }
    if getattr(shape, "has_text_frame", False):
        out["text"] = shape.text_frame.text
    if getattr(shape, "has_table", False):
        try:
            out["table"] = [[cell.text for cell in row.cells] for row in shape.table.rows]
        except Exception:
            pass
    sha = _image_sha(shape)
    if sha:
        out["image_sha256"] = sha
    return out


def _excerpt(shape, limit=80):
    try:
        if shape.has_text_frame:
            return re.sub(r"\s+", " ", shape.text_frame.text).strip()[:limit]
    except Exception:
        pass
    return ""


def _auto_ids(slide, page, removed):
    remaining = [sh for sh in slide.shapes if int(sh.shape_id) not in removed]
    auto = set()
    title = next((sh for sh in remaining if _is_title(sh)), None)
    if title is not None:
        auto.add(int(title.shape_id))
    content = [sh for sh in remaining if _is_content(sh)]
    text_phs = [sh for sh in content if _ph_type(sh) != PP_PLACEHOLDER.PICTURE]
    if _body_nonempty(page) and text_phs:
        auto.add(int(text_phs[0].shape_id))
    if page.get("image"):
        pic_ph = next((sh for sh in content if _ph_type(sh) == PP_PLACEHOLDER.PICTURE), None)
        if pic_ph is not None:
            auto.add(int(pic_ph.shape_id))
        elif len(text_phs) > 1:
            auto.add(int(text_phs[1].shape_id))
    return auto, text_phs


def _check_reuse(page, slide, ledger_ids, errors, label):
    existing = page.get("existing_slide")
    raw = page.get("residual_objects", [])
    info = {"removed": [], "kept": [], "auto": [], "evidence": []}
    if existing is None:
        if raw:
            errors.append(f"{label} 未复用起始页却填写了 residual_objects")
        return info
    if not isinstance(raw, list):
        errors.append(f"{label} residual_objects 必须是数组")
        return info
    orig = _shape_map(slide)
    title = next((sh for sh in slide.shapes if _is_title(sh)), None)
    title_id = int(title.shape_id) if title is not None else None
    page_evidence = page.get("evidence", [])
    if isinstance(page_evidence, str):
        page_evidence = [page_evidence]
    page_evidence = {str(x) for x in page_evidence or []}
    by_id, seen = {}, set()
    for idx, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            errors.append(f"{label} residual_objects 第 {idx} 项不是对象")
            continue
        sid = _int(item.get("shape_id"), -1)
        action = str(item.get("action", "")).strip()
        if sid <= 0:
            errors.append(f"{label} residual_objects 第 {idx} 项 shape_id 无效")
            continue
        if sid in seen:
            errors.append(f"{label} residual_objects 重复处理 shape_id={sid}")
            continue
        seen.add(sid)
        if sid not in orig:
            errors.append(f"{label} residual_objects 引用不存在的 shape_id={sid}")
            continue
        if sid == title_id:
            errors.append(f"{label} 不得处置标题占位符 shape_id={sid}，它由 build 覆盖")
            continue
        if action not in {"remove", "keep", "evidence"}:
            errors.append(f"{label} shape_id={sid} action 必须是 remove/keep/evidence")
            continue
        if action in {"keep", "evidence"} and not str(item.get("reason", "")).strip():
            errors.append(f"{label} shape_id={sid} 使用 {action} 必须写 reason")
        if action == "evidence":
            refs = item.get("evidence", [])
            if isinstance(refs, str):
                refs = [refs]
            if not isinstance(refs, list) or not refs:
                errors.append(f"{label} shape_id={sid} 的 evidence 动作必须给出证据编号")
            else:
                for ref in refs:
                    if str(ref) not in ledger_ids:
                        errors.append(f"{label} shape_id={sid} 引用账本不存在的证据 {ref}")
                    if str(ref) not in page_evidence:
                        errors.append(f"{label} shape_id={sid} 的证据 {ref} 未纳入本页 evidence")
        by_id[sid] = item

    removed = {sid for sid, item in by_id.items() if item.get("action") == "remove"}
    kept = {sid for sid, item in by_id.items() if item.get("action") in {"keep", "evidence"}}
    evidence_ids = {sid for sid, item in by_id.items() if item.get("action") == "evidence"}
    auto, text_phs = _auto_ids(slide, page, removed)
    if not _body_nonempty(page) and text_phs:
        errors.append(f"{label} 正文为空时起始页仍保留正文占位符；请全部移除")
    for sh in slide.shapes:
        sid = int(sh.shape_id)
        if sid in removed:
            continue
        if sid in kept:
            if sid in auto:
                errors.append(f"{label} shape_id={sid} 被标记保留但会被 build 自动覆盖")
            continue
        if sid in auto:
            continue
        errors.append(
            f"{label} 起始页对象未处置：shape_id={sid} name={sh.name} 文本={_excerpt(sh)!r}；"
            "请选择 remove、keep 或 evidence"
        )
    return {
        "removed": sorted(removed), "kept": sorted(kept),
        "auto": sorted(auto), "evidence": sorted(evidence_ids),
    }


def _residual_audit(base_path, pptx_path, plan, ledger, plan_path, ledger_path):
    _init_types()
    errors = []
    base = Presentation(str(base_path))
    final = Presentation(str(pptx_path))
    ledger_ids = {str(ev.get("id")) for ev in ledger.get("evidence", []) if isinstance(ev, dict) and ev.get("id")}
    pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
    checked = 0
    for pos, page in enumerate(pages, 1):
        if not isinstance(page, dict) or page.get("existing_slide") is None:
            continue
        label = f"第 {pos} 页"
        idx = _int(page.get("existing_slide"), 0)
        if idx <= 0 or idx > len(base.slides):
            errors.append(f"{label} existing_slide 超出起始演示文件页数")
            continue
        orig = base.slides[idx - 1]
        info = _check_reuse(page, orig, ledger_ids, errors, label)
        if pos > len(final.slides):
            errors.append(f"{label} 成品缺少复用页")
            continue
        fin = final.slides[pos - 1]
        orig_map, fin_map = _shape_map(orig), _shape_map(fin)
        checked += 1
        for sid in info["removed"]:
            if sid in fin_map:
                errors.append(f"{label} 应删除对象仍残留：shape_id={sid} name={fin_map[sid].name}")
        for sid in info["kept"]:
            if sid not in fin_map:
                errors.append(f"{label} 应保留对象在成品中缺失：shape_id={sid}")
            elif _signature(orig_map[sid]) != _signature(fin_map[sid]):
                errors.append(f"{label} 保留对象被改写：shape_id={sid} name={fin_map[sid].name}")
        kept = set(info["kept"])
        for ph in fin.placeholders:
            sid = int(ph.shape_id)
            if _is_title(ph):
                if not (ph.has_text_frame and ph.text_frame.text.strip()):
                    errors.append(f"{label} 标题占位符为空：shape_id={sid}")
                continue
            text = ph.text_frame.text if getattr(ph, "has_text_frame", False) else ""
            if not text.strip() and not _image_sha(ph) and sid not in kept:
                errors.append(f"{label} 存在未处置的空占位符：shape_id={sid} name={ph.name}")
        for sh in fin.shapes:
            text = sh.text_frame.text if getattr(sh, "has_text_frame", False) else ""
            if text and PROMPT_RE.search(text):
                errors.append(f"{label} 存在模板占位提示文本：shape_id={sh.shape_id}")
    return {
        "ok": not errors,
        "errors": errors,
        "base_deck_sha256": _sha(base_path),
        "pptx_sha256": _sha(pptx_path),
        "plan_sha256": _sha(plan_path) if plan_path else None,
        "ledger_sha256": _sha(ledger_path) if ledger_path else None,
        "checked_reused_slides": checked,
    }


def cmd_validate(a):
    res = validate_plan(_load(a.plan), _load(a.ledger), a.plan)
    if a.out:
        _dump(a.out, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def cmd_inventory(a):
    _require_pptx()
    _init_types()
    prs = Presentation(str(a.base_deck))
    out = {
        "schema": "paper-evidence-deck.base_inventory.v1",
        "base_deck": str(Path(a.base_deck).resolve()),
        "base_deck_sha256": _sha(a.base_deck),
        "slides": [],
    }
    for pos, slide in enumerate(prs.slides, 1):
        shapes = []
        for sh in slide.shapes:
            rec = {
                "shape_id": int(sh.shape_id), "name": sh.name,
                "shape_type": str(sh.shape_type), "is_placeholder": bool(sh.is_placeholder),
            }
            t = _ph_type(sh)
            if t is not None:
                rec["placeholder_type"] = str(t)
            if getattr(sh, "has_text_frame", False):
                rec["text"] = sh.text_frame.text[:240]
            sha = _image_sha(sh)
            if sha:
                rec["image_sha256"] = sha
            shapes.append(rec)
        out["slides"].append({"slide": pos, "shapes": shapes})
    _dump(a.out, out)
    print(json.dumps({"ok": True, "out": str(Path(a.out).resolve()), "slides": len(out["slides"])}, ensure_ascii=False))
    return 0


def cmd_prepare(a):
    _require_pptx()
    _init_types()
    base_path = Path(a.base_deck)
    prs = Presentation(str(base_path))
    plan, ledger = _load(a.plan), _load(a.ledger)
    ledger_ids = {str(ev.get("id")) for ev in ledger.get("evidence", []) if isinstance(ev, dict) and ev.get("id")}
    pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
    errors, report_slides, to_remove = [], [], []
    seen = set()
    for pos, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            errors.append(f"第 {pos} 页不是对象")
            continue
        label = f"第 {pos} 页"
        existing = page.get("existing_slide")
        if existing is None:
            _check_reuse(page, None, ledger_ids, errors, label)
            continue
        idx = _int(existing, 0)
        if idx <= 0 or idx > len(prs.slides):
            errors.append(f"{label} existing_slide={existing} 超出起始演示文件页数")
            continue
        if idx in seen:
            errors.append(f"{label} 重复引用 existing_slide={idx}")
            continue
        seen.add(idx)
        slide = prs.slides[idx - 1]
        info = _check_reuse(page, slide, ledger_ids, errors, label)
        info.update({"page": page.get("page"), "existing_slide": idx})
        report_slides.append(info)
        to_remove.append((slide, set(info["removed"])))
    report = {
        "schema": "paper-evidence-deck.residual_prepare.v1",
        "base_deck": str(base_path.resolve()), "base_deck_sha256": _sha(base_path),
        "plan_sha256": _sha(a.plan), "ledger_sha256": _sha(a.ledger),
        "ok": not errors, "errors": errors, "warnings": [],
        "slides": report_slides, "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if errors:
        if a.report:
            _dump(a.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    out = Path(a.out_deck)
    if base_path.resolve() == out.resolve():
        _die("--out-deck 不得与 --base-deck 相同")
    for slide, ids in to_remove:
        for shape in list(slide.shapes):
            if int(shape.shape_id) in ids:
                _drop(shape)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    report["output_deck"] = str(out.resolve())
    report["output_deck_sha256"] = _sha(out)
    if a.report:
        _dump(a.report, report)
    print(json.dumps({"ok": True, "out": str(out.resolve()), "slides": len(report_slides)}, ensure_ascii=False))
    return 0


def cmd_build(a):
    _require_pptx()
    _init_types()
    source = a.base_deck or a.template
    if not source:
        _die("build 需要 --template 或 --base-deck")
    plan, ledger = _load(a.plan), _load(a.ledger)
    validation = validate_plan(plan, ledger, a.plan)
    report = {
        "template": str(a.template) if a.template else None,
        "base_deck": str(a.base_deck) if a.base_deck else None,
        "software": {"python": platform.python_version(), "python_pptx": _pkgv("python-pptx"), "Pillow": _pkgv("Pillow")},
        "plan": str(a.plan), "ledger": str(a.ledger),
        "input_hashes": {"plan": _sha(a.plan), "ledger": _sha(a.ledger)},
        "validation_warnings": validation.get("warnings", []),
        "layout_fallbacks": [], "warnings": [], "slides": [],
    }
    if not validation["ok"]:
        report["validation_errors"] = validation["errors"]
        if a.report:
            _dump(a.report, report)
        print(json.dumps(validation, ensure_ascii=False, indent=2))
        return 1
    prs = Presentation(str(source))
    original = list(prs.slides)
    ordered = []
    for page in plan["pages"]:
        reused = page.get("existing_slide")
        if reused is not None:
            idx = _int(reused, 0) - 1
            if idx < 0 or idx >= len(original):
                _die(f"existing_slide={reused} 超出起始演示文件页数 {len(original)}")
            slide = original[idx]
            reused_flag = True
        else:
            layout, fallback = _pick_layout(prs, page.get("layout"), page)
            slide = prs.slides.add_slide(layout)
            reused_flag = False
            if fallback:
                report["layout_fallbacks"].append({
                    "page": page.get("page"), "requested": page.get("layout"),
                    "used": layout.name, "reason": fallback,
                })
        _fill_slide(slide, page, prs, a.plan, report["warnings"])
        ordered.append(slide)
        report["slides"].append({"page": page.get("page"), "layout_used": slide.slide_layout.name, "reused_existing": reused_flag})
    keep = {s.slide_id for s in ordered}
    _remove_unused(prs, keep)
    _reorder(prs, ordered)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out))
    report["outputs"] = {"pptx": str(out.resolve()), "pptx_sha256": _sha(out)}
    for src, name, key in ((a.plan, "deck_plan.json", "deck_plan"), (a.ledger, "evidence_ledger.json", "evidence_ledger")):
        try:
            report["outputs"][key] = str(_copy(src, out.parent / name))
        except OSError as exc:
            report["warnings"].append(f"复制 {name} 失败：{exc}")
    report["audit"] = _audit_static(prs, plan, 10.0)
    if a.report:
        _dump(a.report, report)
    print(json.dumps({
        "ok": True, "out": str(out.resolve()), "slides": len(ordered),
        "audit_ok": report["audit"]["ok"], "audit_errors": len(report["audit"]["errors"]),
        "pptx_sha256": report["outputs"]["pptx_sha256"],
    }, ensure_ascii=False))
    return 0


def cmd_audit(a):
    _require_pptx()
    plan = _load(a.plan)
    prs = Presentation(str(a.pptx))
    res = _audit_static(prs, plan, a.min_font)
    res["pptx"] = str(a.pptx)
    res["pptx_sha256"] = _sha(a.pptx)
    res["plan_sha256"] = _sha(a.plan)
    res["ledger_sha256"] = _sha(a.ledger) if a.ledger else None
    if a.base_deck:
        if not a.ledger:
            res["errors"].append("残留审计需要 --ledger")
            res["ok"] = False
        else:
            ledger = _load(a.ledger)
            residual = _residual_audit(a.base_deck, a.pptx, plan, ledger, a.plan, a.ledger)
            res["residual"] = residual
            if not residual["ok"]:
                res["ok"] = False
    if a.out:
        _dump(a.out, res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def _pdf_pages(path):
    if PdfReader is None:
        return None
    return len(PdfReader(str(path)).pages)


def cmd_finalize(a):
    _require_pptx()
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    art, missing, blockers = {}, [], []

    def block(msg):
        if msg not in blockers:
            blockers.append(msg)

    def stage(src, name, key):
        src = Path(src)
        if src.is_file():
            dst = _copy(src, out / name)
            art[key] = str(dst)
            return _load(dst), dst
        missing.append(str(src))
        block(f"缺少 {name}")
        return {}, None

    plan, plan_dst = stage(a.plan or out / "deck_plan.json", "deck_plan.json", "deck_plan")
    ledger, ledger_dst = stage(a.ledger or out / "evidence_ledger.json", "evidence_ledger.json", "evidence_ledger")
    case_p = Path(a.case_json)
    case = _load(case_p) if case_p.is_file() else {}
    if not case:
        block("缺少输入 case.json")
    contract = case.get("output_contract")
    if contract is None:
        block("case.json 缺少 output_contract")
    case_id = str(case.get("case_id") or plan.get("case_id") or ledger.get("case_id") or "").strip()
    if not case_id:
        case_id = "unknown"
        block("缺少 case_id")
    if plan.get("case_id") and str(plan["case_id"]) != case_id:
        block("plan.case_id 与输入案例不一致")
    if ledger.get("case_id") and str(ledger["case_id"]) != case_id:
        block("ledger.case_id 与输入案例不一致")
    pages = plan.get("pages") if isinstance(plan.get("pages"), list) else []
    n_pages = len(pages)
    if not pages:
        block("计划没有 pages，不能完成")
    evidence = ledger.get("evidence") if isinstance(ledger.get("evidence"), list) else []
    if not evidence:
        block("证据账本为空，不能完成")

    pptx_p = Path(a.pptx) if a.pptx else out / "talk.pptx"
    pptx_sha = _sha(pptx_p) if pptx_p.is_file() else None
    if pptx_sha:
        art["pptx"] = str(pptx_p.resolve())
    else:
        missing.append(str(pptx_p))
        block("缺少 PPTX 源文件")
    pdf_p = Path(a.pdf) if a.pdf else out / "talk.pdf"
    pdf_sha = _sha(pdf_p) if pdf_p.is_file() else None
    if pdf_sha:
        art["pdf"] = str(pdf_p.resolve())
    else:
        missing.append(str(pdf_p))
        block("缺少导出 PDF")

    build_p = Path(a.build_report) if a.build_report else out / "build_report.json"
    build = _load(build_p) if build_p.is_file() else {}
    if build:
        art["build_report"] = str(build_p.resolve())
    else:
        missing.append(str(build_p))
        block("缺少 build_report.json")
    if build.get("validation_errors"):
        block("构建报告含校验错误")
    if pptx_sha and build.get("outputs", {}).get("pptx_sha256") != pptx_sha:
        block("构建报告的 PPTX 哈希与当前 PPTX 不一致")
    if plan_dst and build.get("input_hashes", {}).get("plan") != _sha(plan_dst):
        block("构建使用的计划与当前计划不一致")
    if ledger_dst and build.get("input_hashes", {}).get("ledger") != _sha(ledger_dst):
        block("构建使用的账本与当前账本不一致")

    audit_p = Path(a.audit_report) if a.audit_report else out / "audit_report.json"
    audit_r = _load(audit_p) if audit_p.is_file() else {}
    if audit_r:
        art["audit_report"] = str(audit_p.resolve())
    else:
        missing.append(str(audit_p))
        block("缺少 audit_report.json")
    if not (audit_r.get("ok") is True and not audit_r.get("errors")):
        block("审计未通过或审计报告无效")
    if pptx_sha and audit_r.get("pptx_sha256") != pptx_sha:
        block("审计报告的 PPTX 哈希与当前 PPTX 不一致")
    if plan_dst and audit_r.get("plan_sha256") != _sha(plan_dst):
        block("审计使用的计划与当前计划不一致")
    if ledger_dst and audit_r.get("ledger_sha256") != _sha(ledger_dst):
        block("审计使用的账本与当前账本不一致")
    reused = [p for p in pages if isinstance(p, dict) and p.get("existing_slide") is not None]
    residual = audit_r.get("residual") if isinstance(audit_r, dict) else None
    if reused:
        if not isinstance(residual, dict):
            block("使用起始演示文件但审计报告缺少残留审计")
        else:
            if residual.get("ok") is not True or residual.get("errors"):
                block("起始演示残留审计未通过")
            if _int(residual.get("checked_reused_slides"), 0) != len(reused):
                block("残留审计未覆盖全部复用页")
            if residual.get("base_deck_sha256") in (None, ""):
                block("残留审计缺少起始演示文件哈希")
            if plan_dst and residual.get("plan_sha256") != _sha(plan_dst):
                block("残留审计的计划哈希不匹配")
            if ledger_dst and residual.get("ledger_sha256") != _sha(ledger_dst):
                block("残留审计的账本哈希不匹配")
            if pptx_sha and residual.get("pptx_sha256") != pptx_sha:
                block("残留审计的 PPTX 哈希不匹配")

    pages_pdf = None
    if pdf_sha:
        if PdfReader is None:
            block("缺少 pypdf，无法核验 PDF 实际页数")
        else:
            try:
                pages_pdf = _pdf_pages(pdf_p)
            except Exception as exc:
                block(f"PDF 页数读取失败：{exc}")
    if pages_pdf is not None and pages_pdf != n_pages:
        block(f"PDF 实际页数 {pages_pdf} 与计划页数 {n_pages} 不一致")

    render_p = Path(a.render_record) if a.render_record else out / "render_record.json"
    render = _load(render_p) if render_p.is_file() else {}
    if render:
        art["render_record"] = str(render_p.resolve())
    else:
        missing.append(str(render_p))
        block("缺少 render_record.json")
    if render:
        if render.get("status") != "ok":
            block("渲染记录状态不是 ok")
        if render.get("issues"):
            block("渲染记录仍有 issues")
        if _int(render.get("checked_slides"), -1) != n_pages:
            block("渲染记录 checked_slides 与计划页数不一致")
        if pages_pdf is not None and _int(render.get("pdf_page_count"), -1) != pages_pdf:
            block("渲染记录 pdf_page_count 与实际 PDF 页数不一致")
        if render.get("source_sha256") != pptx_sha:
            block("渲染记录 source_sha256 与当前 PPTX 不一致")
        if render.get("pdf_sha256") != pdf_sha:
            block("渲染记录 pdf_sha256 与当前 PDF 不一致")
        previews = render.get("previews")
        seen_previews, preview_ok = {}, True
        if not isinstance(previews, list) or not previews:
            block("渲染记录缺少逐页 previews 数组")
            preview_ok = False
        else:
            for item in previews:
                if not isinstance(item, dict):
                    block("previews 条目不是对象")
                    preview_ok = False
                    continue
                page = _int(item.get("page"), 0)
                raw = item.get("file")
                if not raw:
                    block(f"previews 第 {page} 页缺少 file")
                    preview_ok = False
                    continue
                cand = Path(str(raw))
                if not cand.is_absolute():
                    c1, c2 = out / cand, render_p.parent / cand
                    cand = c1 if c1.is_file() else c2
                if not cand.is_file():
                    block(f"previews 第 {page} 页文件不存在：{raw}")
                    preview_ok = False
                    continue
                if not item.get("sha256") or _sha(cand) != item.get("sha256"):
                    block(f"previews 第 {page} 页哈希缺失或不匹配")
                    preview_ok = False
                seen_previews[page] = str(cand.resolve())
        if preview_ok and set(seen_previews) != set(range(1, n_pages + 1)):
            block("previews 未逐页覆盖全部计划页面")
        if seen_previews:
            art["previews"] = sorted(seen_previews.values())
        elif a.preview_dir:
            pdir = Path(a.preview_dir)
            fallback = sorted(str(p.resolve()) for p in pdir.glob("*.png")) if pdir.is_dir() else []
            if fallback:
                art["previews"] = fallback
            else:
                missing.append(str(pdir / "*.png"))
                block("缺少逐页 PNG 预览")
        else:
            missing.append(str(out / "previews" / "*.png"))
            block("缺少逐页 PNG 预览")

    metrics_p = Path(a.metrics) if a.metrics else out / "metrics.json"
    metrics = _load(metrics_p) if metrics_p.is_file() else None
    if metrics is not None:
        if isinstance(metrics, dict):
            art["metrics"] = str(metrics_p.resolve())
        else:
            metrics = None
            block("metrics.json 顶层必须是对象")

    extra = _load(a.extra) if a.extra else None
    if extra is not None and not isinstance(extra, dict):
        _die("--extra 文件顶层必须是对象")
    constraints = {
        "audience": plan.get("audience"), "duration_sec": plan.get("duration_sec"),
        "planned_sec": sum(_int(p.get("planned_sec"), 0) for p in pages if isinstance(p, dict)),
        "slide_constraint": plan.get("slide_constraint"),
        "required_roles": plan.get("required_roles") or list(DEFAULT_ROLES),
        "page_count": n_pages,
    } if plan else None
    sources = [
        {"id": ev.get("id"), "source_file": ev.get("source_file"),
         "locator": ev.get("locator"), "kind": ev.get("kind")}
        for ev in evidence if isinstance(ev, dict) and ev.get("id")
    ]
    changes = [str(x) for x in plan.get("changes", []) if str(x).strip()] if isinstance(plan.get("changes"), list) else []
    if build.get("slides"):
        changes.append(f"按计划装配 {len(build['slides'])} 页并保存演示源文件")
    for fb in build.get("layout_fallbacks", []) if isinstance(build.get("layout_fallbacks"), list) else []:
        if isinstance(fb, dict):
            changes.append(f"第 {fb.get('page')} 页版式回退：{fb.get('requested')} -> {fb.get('used')}")
    uncertainties = [str(x) for x in plan.get("uncertainties", []) if str(x).strip()] if isinstance(plan.get("uncertainties"), list) else []
    for ev in evidence:
        if isinstance(ev, dict) and (ev.get("confidence") == "low" or ev.get("ownership") == "unclear"):
            uncertainties.append(f"证据 {ev.get('id')} 存在低置信度或归属未定：{ev.get('locator')}")
    if not metrics:
        uncertainties.append("未记录端到端耗时或人工修改页数，不能据此宣称效率增益")
    if not render:
        uncertainties.append("缺少渲染记录，尚未验证导出和版面")
    issues = render.get("issues") if render else None
    if isinstance(issues, list):
        uncertainties.extend(str(x) for x in issues)
    elif issues:
        uncertainties.append(str(issues))
    uncertainties.extend("未生成或未找到：" + x for x in missing)
    render_meta = None
    if render:
        render_meta = {
            k: render.get(k) for k in (
                "renderer", "version", "office_version", "os", "status",
                "checked_slides", "font_substitutions", "issues", "generated_at"
            ) if k in render
        }
    result = {
        "schema": "paper-evidence-deck.result.v4",
        "skill": {"name": "paper-evidence-deck", "version": VERSION},
        "case_id": case_id,
        "status": "partial",
        "output_contract": contract,
        "artifacts": art,
        "missing_artifacts": _dedup(missing),
        "constraints": constraints,
        "sources": sources,
        "uncertainties": _dedup(uncertainties),
        "changes": _dedup(changes),
        "render": render_meta,
        "metrics": metrics,
        "hashes": {
            "pptx": pptx_sha, "pdf": pdf_sha,
            "plan": _sha(plan_dst) if plan_dst else None,
            "ledger": _sha(ledger_dst) if ledger_dst else None,
        },
        "pdf_page_count": pages_pdf,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if residual:
        result["residual_audit"] = {
            "ok": residual.get("ok"), "errors": residual.get("errors", []),
            "checked_reused_slides": residual.get("checked_reused_slides"),
            "base_deck_sha256": residual.get("base_deck_sha256"),
        }
    if extra:
        conflicts, applied = [], []
        for key, value in extra.items():
            if key in result:
                if result[key] != value:
                    conflicts.append(key)
            else:
                result[key] = value
                applied.append(key)
        if applied:
            result["extra_fields"] = _dedup(applied)
        if conflicts:
            result["contract_conflicts"] = conflicts
            block("合同字段冲突：" + ", ".join(conflicts))
    required_fields = _contract_fields(contract) if contract is not None else []
    missing_fields = [key for key in required_fields if not _present(_lookup(result, key))]
    if missing_fields:
        block("合同字段缺失或为空：" + ", ".join(missing_fields))
    result["contract_required_fields"] = required_fields
    result["contract_missing_fields"] = missing_fields
    if "pptx" not in art:
        result["status"] = "failed"
    elif blockers:
        result["status"] = "partial"
    else:
        result["status"] = "complete"
    result["completion_blockers"] = _dedup(blockers)
    result["uncertainties"] = _dedup(result["uncertainties"] + blockers)
    target = Path(a.out) if a.out else out / "result.json"
    _dump(target, result)
    print(json.dumps({
        "ok": True, "out": str(target.resolve()), "status": result["status"],
        "missing": len(result["missing_artifacts"]), "blockers": len(result["completion_blockers"]),
    }, ensure_ascii=False))
    return 0


def _run(tool, args, expect_ok=True):
    p = subprocess.run([sys.executable, str(tool)] + args, capture_output=True, text=True)
    if expect_ok and p.returncode != 0:
        _die(f"命令失败：{' '.join(args)}\n{p.stdout}\n{p.stderr}")
    if not expect_ok and p.returncode == 0:
        _die(f"命令应失败但成功：{' '.join(args)}\n{p.stdout}")
    return p


def cmd_selftest(_a):
    _require_pptx()
    _init_types()
    if PdfReader is None:
        _die("selftest 需要 pypdf")
    try:
        from PIL import Image
    except ImportError:
        _die("selftest 需要 Pillow")
    tool = Path(__file__).resolve()
    skill_md = tool.parent.parent / "SKILL.md"
    if skill_md.is_file():
        m = re.search(r"版本\s*([0-9]+\.[0-9]+\.[0-9]+)", skill_md.read_text(encoding="utf-8"))
        if not m or m.group(1) != VERSION:
            _die(f"版本不一致：SKILL.md={m.group(1) if m else None} script={VERSION}")
    with tempfile.TemporaryDirectory(prefix="ped-selftest-") as tmp:
        td = Path(tmp)
        base = td / "starting.pptx"
        old_img = td / "old.png"
        Image.new("RGB", (64, 48), (90, 120, 150)).save(old_img)
        prs = Presentation()
        layout = None
        for cand in prs.slide_layouts:
            phs = list(cand.placeholders)
            if any(_is_title(ph) for ph in phs) and sum(1 for ph in phs if _is_content(ph)) >= 2:
                layout = cand
                break
        if layout is None:
            _die("默认模板缺少标题加双内容版式")
        s = prs.slides.add_slide(layout)
        if s.shapes.title is not None:
            s.shapes.title.text = "Fixture title"
        box = s.shapes.add_textbox(Inches(1), Inches(4.5), Inches(3), Inches(0.4))
        box.text_frame.text = "OLD RESIDUAL TEXT"
        s.shapes.add_picture(str(old_img), Inches(6), Inches(4), width=Inches(1.2))
        prs.save(str(base))
        p2 = Presentation(str(base))
        s2 = p2.slides[0]
        content = [ph for ph in s2.placeholders if _is_content(ph)]
        extra = content[1]
        old_text = next(sh for sh in s2.shapes if getattr(sh, "has_text_frame", False) and sh.text_frame.text == "OLD RESIDUAL TEXT")
        old_pic = next(sh for sh in s2.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE)
        ledger = {
            "case_id": "selftest-not-eval",
            "evidence": [
                {"id": "E0", "source_file": "fixture.pptx", "locator": "p.1 title", "quote": "fixture title", "kind": "metadata", "ownership": "this_work", "confidence": "high"},
                {"id": "E1", "source_file": "fixture.pptx", "locator": "p.1 old picture", "quote": "fixture old picture", "kind": "schematic", "ownership": "this_work", "confidence": "high"},
            ],
        }
        plan = {
            "case_id": "selftest-not-eval", "audience": "fixture", "duration_sec": 10,
            "slide_constraint": {"mode": "exact", "count": 1},
            "required_roles": ["title"],
            "pages": [{
                "page": 1, "role": "title", "title": "Fixture title",
                "claim": "Fixture claim", "body": ["Fixture body"],
                "evidence": ["E0", "E1"], "planned_sec": 10,
                "layout": layout.name, "notes": "自测备注只用于接口检查，不是正式案例讲解。",
                "existing_slide": 1,
                "residual_objects": [
                    {"shape_id": int(extra.shape_id), "action": "remove"},
                    {"shape_id": int(old_text.shape_id), "action": "remove"},
                    {"shape_id": int(old_pic.shape_id), "action": "evidence", "evidence": ["E1"], "reason": "自测保留旧图并纳入证据映射"},
                ],
            }],
        }
        plan_p, ledger_p = td / "plan.json", td / "ledger.json"
        _dump(plan_p, plan)
        _dump(ledger_p, ledger)

        bad_plan = json.loads(json.dumps(plan))
        bad_plan["required_roles"] = ["result"]
        pg = bad_plan["pages"][0]
        pg["role"] = "result"
        pg["evidence_caveat"] = "自测示意图不作定量证据"
        pg["fact_checks"] = [{"text": "Fixture claim", "evidence": [], "locator": "p.1", "check": "自测空证据应被拒绝"}]
        bad_plan_p = td / "bad_plan.json"
        _dump(bad_plan_p, bad_plan)
        _run(tool, ["validate", "--plan", str(bad_plan_p), "--ledger", str(ledger_p)], False)

        bad = td / "bad.pptx"
        _run(tool, ["build", "--base-deck", str(base), "--plan", str(plan_p), "--ledger", str(ledger_p), "--out", str(bad), "--report", str(td / "bad_build.json")])
        _run(tool, ["audit", "--pptx", str(bad), "--plan", str(plan_p), "--base-deck", str(base), "--ledger", str(ledger_p), "--out", str(td / "bad_audit.json")], False)

        clean = td / "clean.pptx"
        _run(tool, ["prepare", "--base-deck", str(base), "--plan", str(plan_p), "--ledger", str(ledger_p), "--out-deck", str(clean), "--report", str(td / "prepare.json")])
        good = td / "good.pptx"
        _run(tool, ["build", "--base-deck", str(clean), "--plan", str(plan_p), "--ledger", str(ledger_p), "--out", str(good), "--report", str(td / "build_report.json")])
        audit_p = td / "audit_report.json"
        _run(tool, ["audit", "--pptx", str(good), "--plan", str(plan_p), "--base-deck", str(base), "--ledger", str(ledger_p), "--out", str(audit_p)])

        preview = td / "previews" / "slide-01.png"
        preview.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (320, 180), (255, 255, 255))
        img.save(preview)
        pdf = td / "talk.pdf"
        img.save(pdf, "PDF", resolution=72.0)
        render = {
            "status": "ok", "renderer": "selftest", "version": VERSION,
            "office_version": "synthetic", "os": platform.platform(),
            "source_sha256": _sha(good), "pdf_sha256": _sha(pdf),
            "pdf_page_count": 1, "checked_slides": 1,
            "previews": [{"page": 1, "file": "previews/slide-01.png", "sha256": _sha(preview)}],
            "font_substitutions": [], "issues": [],
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        render_p = td / "render_record.json"
        _dump(render_p, render)
        case_p = td / "case.json"
        _dump(case_p, {"case_id": "selftest-not-eval", "output_contract": {"required": ["status"]}})
        out1 = td / "out1"
        _run(tool, [
            "finalize", "--case", str(case_p), "--out-dir", str(out1),
            "--plan", str(plan_p), "--ledger", str(ledger_p), "--pptx", str(good),
            "--build-report", str(td / "build_report.json"), "--audit-report", str(audit_p),
            "--pdf", str(pdf), "--preview-dir", str(td / "previews"),
            "--render-record", str(render_p),
        ])
        r1 = _load(out1 / "result.json")
        if r1.get("status") != "complete":
            _die(f"selftest 完整路径未得到 complete：{r1.get('completion_blockers')}")
        tampered = td / "plan_tampered.json"
        tampered.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n\n", encoding="utf-8")
        out2 = td / "out2"
        _run(tool, [
            "finalize", "--case", str(case_p), "--out-dir", str(out2),
            "--plan", str(tampered), "--ledger", str(ledger_p), "--pptx", str(good),
            "--build-report", str(td / "build_report.json"), "--audit-report", str(audit_p),
            "--pdf", str(pdf), "--preview-dir", str(td / "previews"),
            "--render-record", str(render_p),
        ])
        r2 = _load(out2 / "result.json")
        if r2.get("status") != "partial":
            _die("selftest 篡改计划未被降级")
        tampered_ledger = td / "ledger_tampered.json"
        tampered_ledger.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n\n", encoding="utf-8")
        out3 = td / "out3"
        _run(tool, [
            "finalize", "--case", str(case_p), "--out-dir", str(out3),
            "--plan", str(plan_p), "--ledger", str(tampered_ledger), "--pptx", str(good),
            "--build-report", str(td / "build_report.json"), "--audit-report", str(audit_p),
            "--pdf", str(pdf), "--preview-dir", str(td / "previews"),
            "--render-record", str(render_p),
        ])
        r3 = _load(out3 / "result.json")
        if r3.get("status") != "partial":
            _die("selftest 篡改账本未被降级")
        print(json.dumps({
            "ok": True, "fixture": "temporary synthetic deck; not an official case",
            "empty_fact_evidence_rejected": True, "unclean_audit_rejected": True,
            "clean_finalize_status": r1.get("status"),
            "tampered_plan_status": r2.get("status"),
            "tampered_ledger_status": r3.get("status"),
            "version": VERSION,
        }, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description="paper-evidence-deck toolkit")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inspect")
    p.add_argument("--pptx", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_inspect)
    p = sub.add_parser("validate")
    p.add_argument("--plan", required=True)
    p.add_argument("--ledger", required=True)
    p.add_argument("--out")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("inventory")
    p.add_argument("--base-deck", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_inventory)
    p = sub.add_parser("prepare")
    p.add_argument("--base-deck", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--ledger", required=True)
    p.add_argument("--out-deck", required=True)
    p.add_argument("--report")
    p.set_defaults(func=cmd_prepare)
    p = sub.add_parser("build")
    p.add_argument("--template")
    p.add_argument("--base-deck")
    p.add_argument("--plan", required=True)
    p.add_argument("--ledger", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--report")
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("audit")
    p.add_argument("--pptx", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--min-font", type=float, default=10.0)
    p.add_argument("--base-deck")
    p.add_argument("--ledger")
    p.add_argument("--out")
    p.set_defaults(func=cmd_audit)
    p = sub.add_parser("finalize")
    p.add_argument("--case", dest="case_json", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--plan")
    p.add_argument("--ledger")
    p.add_argument("--pptx")
    p.add_argument("--build-report")
    p.add_argument("--audit-report")
    p.add_argument("--pdf")
    p.add_argument("--preview-dir")
    p.add_argument("--render-record")
    p.add_argument("--metrics")
    p.add_argument("--extra")
    p.add_argument("--out")
    p.set_defaults(func=cmd_finalize)
    p = sub.add_parser("selftest")
    p.set_defaults(func=cmd_selftest)
    a = parser.parse_args()
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
