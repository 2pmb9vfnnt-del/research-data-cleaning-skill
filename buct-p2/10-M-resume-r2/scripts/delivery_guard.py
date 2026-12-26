#!/usr/bin/env python3
"""Read-only delivery guard for academic-slide-template-adapter v0.8.0.

Adds token-level semantic verification, recursive figure coverage, plan role
and six-element coverage, retained-content binding, placeholder fallbacks,
whole-deck consistency, font parity and rendering terminal-state checks.
It never edits PowerPoint files.
"""

import argparse
import hashlib
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import audit_deck  # noqa: E402
import final_guard  # noqa: E402

SEM_SCHEMA = "academic-slide-template-adapter/semantic-review-v2"
FW = str.maketrans("０１２３４５６７８９．％", "0123456789.%")
STOP = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "has", "have", "in", "is", "it", "its", "no", "not", "of", "on", "or",
    "per", "than", "that", "the", "this", "to", "vs", "was", "were", "with",
    "also", "only", "over", "under", "both", "all", "any", "each", "can",
    "may", "will", "had",
}
NUM_RE = re.compile(
    r"(?<![0-9A-Za-z_.])([+\-−±]?\d+(?:[.,]\d+)?(?:[eE][+\-−]?\d+)?)(\s?[%‰])?"
)
UNIT_RE = re.compile(
    r" ?([A-Za-zµμ°Ω][A-Za-z0-9µμ/·^\-]{0,5}(?![A-Za-z0-9µμ/·^\-])"
    r"|(?:小时|分钟|毫米|厘米|千米|毫升|千克|人|例|项|次|倍|天|周|月|年|秒|米|克|升|度|页|张))"
)
FIG_RE = re.compile(
    r"(?:图|表)\s*(S?\d+[A-Za-z]?(?:[.\-]\d+)?)"
    r"|(?:Fig(?:ure)?\.?|Table|Tab\.)\s*(S?\d+[A-Za-z]?(?:[.\-]\d+)?)",
    re.I,
)
ROLE_MAP = {
    "cover": "cover", "title": "cover",
    "background": "background", "problem": "background", "question": "background",
    "motivation": "background", "intro": "background", "introduction": "background",
    "method": "method", "methods": "method", "approach": "method",
    "result": "results", "results": "results", "finding": "results", "findings": "results",
    "limitation": "limitations", "limitations": "limitations", "limit": "limitations", "limits": "limitations",
    "conclusion": "conclusion", "conclusions": "conclusion", "summary": "conclusion", "takeaway": "conclusion",
}
EXTRA_ROLES = {"other", "references", "outline", "acknowledgements", "acknowledgment"}
REQUIRED_ROLES = ("cover", "background", "method", "results", "limitations", "conclusion")
ELEMENT_KEYS = (
    "paper_thread", "slide_structure", "figure_citation",
    "narration_logic", "template_constraints", "export_rendering",
)


def norm(value):
    return re.sub(r"\s+", "", str(value)).translate(FW)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _ascii_word(ch):
    return bool(ch) and ch.isascii() and (ch.isalnum() or ch in "._")


def token_in(text, token):
    if not token:
        return False
    n = len(token)
    start = 0
    while True:
        i = text.find(token, start)
        if i < 0:
            return False
        before = text[i - 1] if i else ""
        after = text[i + n] if i + n < len(text) else ""
        first, last = token[0], token[-1]
        left_ok = True
        if first.isascii() and (first.isalnum() or first in "._"):
            left_ok = not _ascii_word(before)
        right_ok = True
        if (last.isascii() and last.isalnum()) or last in "%‰":
            right_ok = not (after and after.isascii() and (after.isalnum() or after in ".%‰_"))
        if left_ok and right_ok:
            return True
        start = i + 1


def number_tokens(text):
    out = []
    for m in NUM_RE.finditer(text):
        base = norm(m.group(1))
        pct = norm(m.group(2) or "")
        unit = pct
        if not pct:
            um = UNIT_RE.match(text, m.end())
            if um:
                cand = um.group(1)
                if cand.lower() not in STOP:
                    unit = cand
        out.append(base + unit)
    return out


def item_token(item):
    base = norm(item.get("text") or item.get("value") or "")
    unit = norm(item.get("unit") or "")
    if unit and not base.endswith(unit):
        base += unit
    return base


def strip_figs(text):
    return FIG_RE.sub(" ", text)


def extract_figs(text):
    out = []
    for m in FIG_RE.finditer(text):
        num = norm(m.group(1) or m.group(2) or "").lower()
        raw = m.group(0)
        low = raw.lower()
        kind = "table" if ("表" in raw or "tab" in low) else "figure"
        out.append({"kind": kind, "num": num, "raw": raw})
    return out


def fig_num(label):
    s = norm(str(label)).lower()
    m = re.search(r"(?:图|表|fig(?:ure)?\.?|table|tab\.)?(s?\d+[a-z]?(?:[.\-]\d+)?)", s)
    return m.group(1) if m else ""


def fig_kind(label):
    s = str(label).lower()
    return "table" if ("表" in s or "table" in s or "tab." in s or s.strip().startswith("tab")) else "figure"


def source_fig_in_quote(source_label, kind, quote):
    n = fig_num(source_label)
    if not n:
        return False
    q = norm(quote).lower()
    marker = r"(?:表|table|tab\.)" if kind == "table" else r"(?:图|fig(?:ure)?\.?)"
    pat = re.compile(marker + re.escape(n) + r"(?![0-9a-z])(?![.\-]\d)")
    return bool(pat.search(q))


def canonical_slide_hash(z, part):
    root = audit_deck.read_xml(z, part)
    if root is None:
        return None
    xml = ET.canonicalize(ET.tostring(root, encoding="unicode"))
    rels = audit_deck.rels_for(z, part)
    rel_items = []
    for rid, rel in sorted(rels.items()):
        if rel.get("external"):
            continue
        rel_items.append([rid, rel.get("target", ""), rel.get("type", "")])
        if str(rel.get("type", "")).endswith(("/image", "/chart", "/chartEx", "/notesSlide")):
            try:
                rel_items.append(["part_sha", hashlib.sha256(z.read(rel["target"])).hexdigest()])
            except KeyError:
                rel_items.append(["part_sha", "missing"])
    notes, _ = audit_deck.notes_body(z, part)
    h = hashlib.sha256()
    h.update(xml.encode("utf-8"))
    h.update(json.dumps(rel_items, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    h.update((notes or "").encode("utf-8"))
    return h.hexdigest()


def deck_slide_map(z):
    _, parts, sids, _, _ = audit_deck.deck_core(z)
    out = {}
    for i, part in enumerate(parts):
        sid = str(sids[i].get("slide_id")) if i < len(sids) else None
        if sid is None:
            continue
        out[sid] = {"slide_index": i + 1, "part": part, "content_sha256": canonical_slide_hash(z, part)}
    return out


def slide_text(z, part):
    root = audit_deck.read_xml(z, part)
    if root is None:
        return ""
    chunks = []
    for el in root.findall(".//p:sp", audit_deck.NS):
        ph = audit_deck.ph_of(el) or {}
        if ph.get("type") in ("sldNum", "dt", "ftr"):
            continue
        text = audit_deck.text_of(el)
        if text and text.strip():
            chunks.append(text)
    # Read cells separately so adjacent numbers cannot fuse.
    for cell in root.findall('.//a:tc', audit_deck.NS):
        chunks.append(audit_deck.text_of(cell))
    for rel in audit_deck.rels_for(z, part).values():
        kind = rel['type'].rsplit('/', 1)[-1]
        if kind not in ('chart', 'chartEx', 'notesSlide'):
            continue
        if rel['external']:
            raise ValueError('external semantic dependency: ' + kind)
        doc = audit_deck.read_xml(z, rel['target'])
        if doc is None:
            raise ValueError('unreadable semantic dependency: ' + kind)
        if kind == 'notesSlide':
            for el in doc.findall('.//p:sp', audit_deck.NS):
                if (audit_deck.ph_of(el) or {}).get('type') not in ('sldNum','dt','ftr','hdr','sldImg'):
                    chunks.append(audit_deck.text_of(el))
            for cell in doc.findall('.//a:tc', audit_deck.NS):
                chunks.append(audit_deck.text_of(cell))
        else:
            vals = [el.text.strip() for el in doc.iter() if el.tag.split('}')[-1] in ('v','t') and el.text and el.text.strip()]
            if not vals or any(el.tag.endswith('}f') for el in doc.iter()) and not any(el.tag.endswith('}v') for el in doc.iter()):
                raise ValueError('chart lacks verifiable cached values')
            chunks.extend(vals)
    return re.sub(r"\s+", " ", " ".join(chunks)).strip()


def slide_pictures(z, part):
    root = audit_deck.read_xml(z, part)
    if root is None:
        return []
    rels = audit_deck.rels_for(z, part)
    out = []
    for el in root.findall(".//p:pic", audit_deck.NS):
        blip = el.find(".//a:blip", audit_deck.NS)
        rid = blip.get(audit_deck.R_EMBED) if blip is not None else None
        if not rid or rid not in rels or rels[rid].get("external"):
            continue
        media = rels[rid]["target"]
        try:
            data = z.read(media)
        except KeyError:
            continue
        out.append((audit_deck.shape_name(el), media, hashlib.sha256(data).hexdigest()))
    return out


def source_text(path, page):
    p = Path(str(path))
    if not p.exists():
        return None, "source file missing: %s" % path
    suffix = p.suffix.lower()
    page_no = None
    if page is not None and str(page).strip():
        try:
            page_no = int(page)
        except (TypeError, ValueError):
            return None, "invalid page: %s" % page
    if suffix == ".pdf":
        try:
            import fitz  # type: ignore
        except Exception:
            fitz = None
        if fitz is not None:
            try:
                doc = fitz.open(str(p))
                if page_no is None:
                    text = "\n".join(pg.get_text() for pg in doc)
                else:
                    if page_no < 1 or page_no > doc.page_count:
                        doc.close()
                        return None, "page out of range: %s" % page_no
                    text = doc[page_no - 1].get_text()
                doc.close()
                return text, None
            except Exception as exc:
                return None, "pdf read failed: %s" % exc
        try:
            from pypdf import PdfReader  # type: ignore
        except Exception:
            return None, "no PDF parser available"
        try:
            reader = PdfReader(str(p))
            if page_no is None:
                text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
            else:
                if page_no < 1 or page_no > len(reader.pages):
                    return None, "page out of range: %s" % page_no
                text = reader.pages[page_no - 1].extract_text() or ""
            return text, None
        except Exception as exc:
            return None, "pdf read failed: %s" % exc
    if suffix in (".txt", ".md", ".csv", ".json", ".tex", ".xml", ".html", ".htm"):
        try:
            return p.read_text(encoding="utf-8", errors="replace"), None
        except Exception as exc:
            return None, "text read failed: %s" % exc
    if suffix == ".docx":
        try:
            with zipfile.ZipFile(p) as z:
                raw = z.read("word/document.xml")
            root = ET.fromstring(raw)
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            text = " ".join(t.text or "" for t in root.findall(".//" + ns + "t"))
            return text, None
        except Exception as exc:
            return None, "docx read failed: %s" % exc
    return None, "unsupported source format: %s" % suffix


def verify_quote(item):
    source_file = item.get("source_file")
    quote = item.get("source_quote")
    if not source_file or not quote:
        return False, "missing source_file or source_quote"
    if len(norm(quote)) < 6:
        return False, "source_quote too short"
    text, err = source_text(source_file, item.get("page"))
    if text is None:
        return False, err or "source unavailable"
    if norm(quote) in norm(text):
        return True, None
    return False, "quote not found in source text/page"


def semantic_issues(review, deck_path, deck_sha):
    if not isinstance(review, dict):
        return ["semantic review must be an object"]
    issues = []
    if review.get("schema") != SEM_SCHEMA:
        issues.append("semantic review schema mismatch")
    if review.get("deck_sha256") != deck_sha:
        issues.append("semantic review deck_sha256 does not match final deck")
    if not str(review.get("reviewer", "")).strip():
        issues.append("semantic review reviewer is missing")
    items = review.get("slides")
    if not isinstance(items, list):
        return issues + ["semantic review slides must be a list"]
    by_slide = {}
    for pos, item in enumerate(items, 1):
        if not isinstance(item, dict):
            issues.append("semantic review entry %d is not an object" % pos)
            continue
        try:
            idx = int(item.get("slide_index"))
        except (TypeError, ValueError):
            issues.append("semantic review entry %d has invalid slide_index" % pos)
            continue
        if idx in by_slide:
            issues.append("semantic review duplicate slide_index %s" % idx)
        by_slide[idx] = item
    try:
        with zipfile.ZipFile(deck_path) as z:
            _, parts, _, _, _ = audit_deck.deck_core(z)
            missing = sorted(set(range(1, len(parts) + 1)) - set(by_slide))
            extra = sorted(set(by_slide) - set(range(1, len(parts) + 1)))
            if missing:
                issues.append("semantic review misses slides: %s" % missing)
            if extra:
                issues.append("semantic review has extra slides: %s" % extra)
            for i, part in enumerate(parts, 1):
                entry = by_slide.get(i)
                if entry is None:
                    continue
                text = slide_text(z, part)
                nt = norm(text)
                claims = entry.get("claims")
                if not isinstance(claims, list) or not claims:
                    issues.append("slide %d: claims must be non-empty" % i)
                else:
                    for c in claims:
                        if not isinstance(c, dict):
                            issues.append("slide %d: claim is not an object" % i)
                            continue
                        if c.get("verdict") != "pass":
                            issues.append("slide %d: claim verdict is not pass" % i)
                        st = c.get("slide_text")
                        if not str(st or "").strip() or norm(st) not in nt:
                            issues.append("slide %d: claim slide_text not found on slide" % i)
                        ok, err = verify_quote(c)
                        if not ok:
                            issues.append("slide %d: claim quote %s" % (i, err))

                num_items = entry.get("numbers") if isinstance(entry.get("numbers"), list) else []
                for tok in number_tokens(strip_figs(text)):
                    good = False
                    for x in num_items:
                        if not isinstance(x, dict) or item_token(x) != tok or x.get("verdict") != "pass":
                            continue
                        if not token_in(norm(x.get("source_quote", "")), tok):
                            continue
                        ok, _ = verify_quote(x)
                        if ok:
                            good = True
                            break
                    if not good:
                        issues.append("slide %d: number token %s lacks verified source quote" % (i, tok))

                fig_items = entry.get("figures") if isinstance(entry.get("figures"), list) else []
                for ref in extract_figs(text):
                    good = False
                    for x in fig_items:
                        if not isinstance(x, dict):
                            continue
                        if fig_num(x.get("display")) != ref["num"] or fig_kind(x.get("display")) != ref["kind"]:
                            continue
                        if x.get("verdict") != "pass" or not str(x.get("source", "")).strip():
                            continue
                        if fig_kind(x.get("source")) != ref["kind"]:
                            continue
                        if not source_fig_in_quote(x.get("source"), ref["kind"], x.get("source_quote", "")):
                            continue
                        ok, _ = verify_quote(x)
                        if ok:
                            good = True
                            break
                    if not good:
                        issues.append("slide %d: figure/table %s lacks display/source/quote mapping" % (i, ref["raw"]))
                for x in fig_items:
                    if not isinstance(x, dict):
                        continue
                    disp, src = x.get("display"), x.get("source")
                    if not str(disp or "").strip() or not str(src or "").strip():
                        issues.append("slide %d: figure item missing display or source" % i)
                        continue
                    if fig_kind(disp) != fig_kind(src):
                        issues.append("slide %d: figure %s maps to different kind %s" % (i, disp, src))
                    if not source_fig_in_quote(src, fig_kind(src), x.get("source_quote", "")):
                        issues.append("slide %d: source figure %s not found in source_quote" % (i, src))
                    ok, err = verify_quote(x)
                    if not ok:
                        issues.append("slide %d: figure quote %s" % (i, err))

                pics = slide_pictures(z, part)
                pic_shas = {sha.lower() for _name, _media, sha in pics if sha}
                fas = entry.get("figure_assets") if isinstance(entry.get("figure_assets"), list) else []
                fa_shas = set()
                for fa in fas:
                    if not isinstance(fa, dict):
                        issues.append("slide %d: figure_assets item is not an object" % i)
                        continue
                    sha = str(fa.get("media_sha256", "")).lower()
                    if not sha:
                        issues.append("slide %d: figure_assets item lacks media_sha256" % i)
                    else:
                        fa_shas.add(sha)
                        if sha not in pic_shas:
                            issues.append("slide %d: figure_assets media_sha256 does not match an embedded picture" % i)
                    for key in ("figure_id", "source_file", "source_locator"):
                        if not str(fa.get(key, "")).strip():
                            issues.append("slide %d: figure_assets needs %s" % (i, key))
                    if fa.get("inventory_complete") is not True:
                        issues.append("slide %d: picture inventory_complete must be true" % i)
                    nums = fa.get("numbers")
                    if not isinstance(nums, list):
                        issues.append("slide %d: picture inventory numbers must be a list" % i)
                        continue
                    for n in nums:
                        if not isinstance(n, dict):
                            issues.append("slide %d: picture inventory item is not an object" % i)
                            continue
                        if n.get("verdict") != "pass":
                            issues.append("slide %d: picture number %s verdict is not pass" % (i, item_token(n)))
                        tok = item_token(n)
                        if not tok:
                            issues.append("slide %d: picture number has empty token" % i)
                            continue
                        if not token_in(norm(n.get("source_quote", "")), tok):
                            issues.append("slide %d: picture number %s not in source_quote" % (i, tok))
                        ok, err = verify_quote(n)
                        if not ok:
                            issues.append("slide %d: picture number quote %s" % (i, err))
                for shape_name, media, sha in pics:
                    if sha.lower() not in fa_shas:
                        issues.append("slide %d: picture %s (%s) lacks figure_assets inventory" % (i, shape_name, media))
    except Exception as exc:
        issues.append("semantic review could not read deck: %s" % exc)
    return issues


def plan_coverage_issues(plan, slide_count):
    role_issues, element_issues = [], []
    if not isinstance(plan, dict):
        return ["deck plan is missing or not an object"], ["deck plan is missing or not an object"]
    slides = plan.get("slides")
    if not isinstance(slides, list) or not slides:
        role_issues.append("plan.slides must be a non-empty list")
        slides = []
    seen_roles = set()
    for pos, item in enumerate(slides, 1):
        if not isinstance(item, dict):
            role_issues.append("plan slide %d is not an object" % pos)
            continue
        raw = str(item.get("role") or item.get("page_role") or item.get("slide_role") or "").strip().lower()
        if not raw:
            role_issues.append("plan slide %d has no role" % pos)
            continue
        canonical = ROLE_MAP.get(raw)
        if canonical is None and raw not in EXTRA_ROLES:
            role_issues.append("plan slide %d has unknown role %s" % (pos, raw))
            continue
        if canonical:
            seen_roles.add(canonical)
    if slide_count <= 0:
        role_issues.append("deck slide count is unavailable")
    for role in REQUIRED_ROLES:
        if role not in seen_roles:
            role_issues.append("plan misses required page role: %s" % role)

    elements = plan.get("elements")
    if not isinstance(elements, dict):
        return role_issues, ["plan.elements must be an object with six required keys"]
    for key in ELEMENT_KEYS:
        val = elements.get(key)
        if val is None:
            element_issues.append("plan.elements misses %s" % key)
            continue
        if isinstance(val, dict):
            idxs = val.get("slide_indexes")
            if idxs is None:
                idxs = val.get("slides")
        elif isinstance(val, list):
            idxs = val
        else:
            idxs = None
        if not isinstance(idxs, list) or not idxs:
            element_issues.append("plan.elements.%s needs non-empty slide_indexes" % key)
            continue
        for raw_idx in idxs:
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                element_issues.append("plan.elements.%s has invalid slide index %s" % (key, raw_idx))
                continue
            if slide_count > 0 and (idx < 1 or idx > slide_count):
                element_issues.append("plan.elements.%s references out-of-range slide %s" % (key, idx))
    return role_issues, element_issues


def retained_issues(start_path, final_path, run_record):
    if not start_path:
        return [], "no starting deck"
    try:
        with zipfile.ZipFile(start_path) as z:
            start = deck_slide_map(z)
        with zipfile.ZipFile(final_path) as z:
            final = deck_slide_map(z)
    except Exception as exc:
        return ["cannot read starting or final deck: %s" % exc], None
    if not isinstance(run_record, dict):
        return ["run-record must be an object"], None
    block = run_record.get("starting_deck")
    items = block.get("slides") if isinstance(block, dict) else None
    if not isinstance(items, list):
        return ["run-record.starting_deck.slides must be a list"], None
    issues = []
    for pos, item in enumerate(items, 1):
        if not isinstance(item, dict):
            issues.append("starting_deck.slides[%d] is not an object" % (pos - 1))
            continue
        if item.get("disposition") != "retained":
            continue
        sid = item.get("starting_slide_id")
        if sid is None:
            issues.append("slide %d: retained entry needs starting_slide_id" % pos)
            continue
        sid = str(sid)
        before = start.get(sid)
        after = final.get(sid)
        if not before or not after:
            issues.append("slide %d: retained starting slide is missing" % pos)
            continue
        if before["content_sha256"] != after["content_sha256"]:
            issues.append("slide %d: retained page content changed; mark it edited" % pos)
        elif item.get("content_sha256") != after["content_sha256"]:
            issues.append("slide %d: retained content_sha256 is missing or does not match" % pos)
    return issues, None


def native_placeholder_issues(template_path, report, run_record):
    try:
        with zipfile.ZipFile(template_path) as tz:
            tinfo = audit_deck.package_info(tz)
    except Exception as exc:
        return ["template cannot be read: %s" % exc], None
    tpl_has_ph = any(lay.get("placeholders") for lay in tinfo.get("layouts", {}).values())
    if not tpl_has_ph:
        return [], "template has no layout placeholders"
    slides = report.get("slides")
    if not isinstance(slides, list) or not slides:
        return ["validation report has no per-slide records"], None
    total_inherited = 0
    need = []
    for s in slides:
        if not isinstance(s, dict):
            continue
        try:
            inh = int(s.get("inherited_placeholder_count") or 0)
        except (TypeError, ValueError):
            inh = 0
        total_inherited += inh
        if inh == 0:
            try:
                need.append(int(s.get("slide_index")))
            except (TypeError, ValueError):
                need.append(None)
    if total_inherited > 0:
        return [], None
    fallbacks = run_record.get("placeholder_fallbacks") if isinstance(run_record, dict) else None
    if not isinstance(fallbacks, list) or not fallbacks:
        return ["template has usable placeholders but deck has zero inheritance and no placeholder_fallbacks"], None
    by_slide = {}
    for item in fallbacks:
        if not isinstance(item, dict):
            continue
        try:
            by_slide[int(item.get("slide_index"))] = item
        except (TypeError, ValueError):
            continue
    issues = []
    for i in need:
        item = by_slide.get(i)
        if item is None:
            issues.append("slide %s: missing placeholder fallback record" % i)
        elif not str(item.get("reason", "")).strip():
            issues.append("slide %s: placeholder fallback needs a reason" % i)
    return issues, None


def close_result_contract(report):
    for c in report.get("checks", []):
        if isinstance(c, dict) and c.get("id") == "result_contract" and c.get("status") == "warn":
            c["prior_notes"] = c.get("notes", [])
            c["status"] = "not_run"
            c["message"] = "output_contract or case_id could not be verified; complete is blocked"


def deck_consistency_issues(deck_path, run_record):
    raw = []
    try:
        with zipfile.ZipFile(deck_path) as z:
            info = audit_deck.package_info(z)
            per = []
            for page, part in enumerate(info["slides"], 1):
                chain = audit_deck.slide_chain(z, part, info)
                lmeta = info["layouts"].get(chain["layout_part"]) if chain["layout_part"] else None
                mmeta = info["masters"].get(chain["master_part"]) if chain["master_part"] else None
                lphs = lmeta["placeholders"] if lmeta else []
                mphs = mmeta["placeholders"] if mmeta else []
                sroot = audit_deck.read_xml(z, part)
                title_rect, has_num = None, False
                for sh in audit_deck.parse_shapes(sroot):
                    ph = sh.get("ph")
                    if ph is None:
                        continue
                    t = audit_deck.ptype(ph["type"])
                    if t == "title" and title_rect is None:
                        rect = sh.get("rect")
                        if rect is None:
                            rect, _ = audit_deck.effective_rect(ph, lphs, mphs)
                        title_rect = rect
                    if t == "sldNum":
                        has_num = True
                per.append({"page": page, "layout": chain["layout_part"], "title": title_rect, "num": has_num})
    except Exception as exc:
        return ["consistency inspection failed: %s" % exc]
    groups = {}
    for s in per:
        groups.setdefault(s["layout"], []).append(s)
    for items in groups.values():
        if len(items) < 2:
            continue
        base = items[0]
        for other in items[1:]:
            t0, t1 = base["title"], other["title"]
            if (t0 is None) != (t1 is None):
                raw.append({"aspect": "title_geometry", "pages": [base["page"], other["page"]], "detail": "title placeholder presence differs"})
            elif t0 and t1 and any(abs(t0[k] - t1[k]) > 12700 for k in ("x", "y", "cx", "cy")):
                raw.append({"aspect": "title_geometry", "pages": [base["page"], other["page"]], "detail": "title rectangle differs by more than 1 pt"})
            if base["num"] != other["num"]:
                raw.append({"aspect": "page_number_presence", "pages": [base["page"], other["page"]], "detail": "slide-number placeholder presence differs"})
    block = run_record.get("consistency") if isinstance(run_record, dict) else None
    issues = []
    if not isinstance(block, dict):
        issues.append("run-record.consistency record is missing")
        block = {}
    if block.get("status") != "pass":
        issues.append("consistency.status must be pass")
    if not str(block.get("reviewer", "")).strip():
        issues.append("consistency.reviewer is missing")
    if not str(block.get("method", "")).strip():
        issues.append("consistency.method is missing")
    if not isinstance(block.get("findings"), list):
        issues.append("consistency.findings must be a list")
    exceptions = block.get("exceptions") if isinstance(block.get("exceptions"), list) else []
    covered = {}
    for ex in exceptions:
        if not isinstance(ex, dict) or not str(ex.get("reason", "")).strip():
            continue
        try:
            page = int(ex.get("slide_index"))
        except (TypeError, ValueError):
            continue
        covered.setdefault(ex.get("aspect"), set()).add(page)
    for issue in raw:
        pages = issue["pages"]
        if all(p in covered.get(issue["aspect"], set()) for p in pages):
            continue
        issues.append("unresolved %s on pages %s: %s" % (issue["aspect"], pages, issue["detail"]))
    return issues


def norm_font(name):
    return re.sub(r"[^a-z0-9]", "", str(name).split("+")[-1].lower())


def font_match(req, pdf_name):
    rn, pn = norm_font(req), norm_font(pdf_name)
    if not rn or not pn:
        return False
    if pn == rn:
        return True
    for suf in ("mt", "psmt", "regular", "roman", "bold", "boldmt", "italic", "italicmt", "bolditalic", "bolditalicmt"):
        if pn == rn + suf:
            return True
    return False


def resolved_map(block):
    out = {}
    r = block.get("resolved") if isinstance(block, dict) else None
    items = []
    if isinstance(r, dict):
        items = list(r.items())
    elif isinstance(r, list):
        items = [((x.get("requested") or x.get("font")), x.get("resolved") or x.get("to")) for x in r if isinstance(x, dict)]
    for k, v in items:
        if not k:
            continue
        if isinstance(v, dict):
            res = v.get("resolved") or v.get("to") or ""
            rev = bool(v.get("reviewed", False))
        else:
            res = v or ""
            rev = True
        if str(res).strip():
            out[norm_font(k)] = {"requested": str(k), "resolved": str(res), "reviewed": rev}
    return out


def subs_map(block):
    out = {}
    s = block.get("substitutions") if isinstance(block, dict) else None
    if isinstance(s, list):
        for x in s:
            if isinstance(x, dict) and x.get("requested"):
                out[norm_font(x["requested"])] = x
    return out


def pdf_font_list(report):
    info = report.get("pdf") if isinstance(report, dict) else None
    if isinstance(info, dict) and info.get("fonts"):
        return [str(x) for x in info["fonts"]], info.get("engine")
    path = (((report.get("inputs") or {}).get("pdf") or {}).get("path"))
    if not path or not Path(path).exists():
        return [], None
    try:
        import fitz  # type: ignore
        doc = fitz.open(path)
        fonts = set()
        for pg in doc:
            for item in pg.get_fonts(full=True):
                if len(item) > 3 and item[3]:
                    fonts.add(str(item[3]))
        doc.close()
        return sorted(fonts), "PyMuPDF"
    except Exception:
        pass
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(path)
        fonts = set()
        for pg in reader.pages:
            res = pg.get("/Resources")
            if hasattr(res, "get_object"):
                res = res.get_object()
            if not isinstance(res, dict):
                continue
            fdict = res.get("/Font")
            if hasattr(fdict, "get_object"):
                fdict = fdict.get_object()
            if isinstance(fdict, dict):
                for f in fdict.values():
                    fo = f.get_object() if hasattr(f, "get_object") else f
                    base = fo.get("/BaseFont") if isinstance(fo, dict) else None
                    if base:
                        fonts.add(str(base))
        return sorted(fonts), "pypdf"
    except Exception:
        return [], None


def font_checks(report, run_record):
    fonts = run_record.get("fonts") if isinstance(run_record, dict) else None
    if not isinstance(fonts, dict):
        return ["run-record.fonts missing"], ["run-record.fonts missing"]
    fr, pf = [], []
    env = fonts.get("environment")
    if not isinstance(env, list) or not env:
        fr.append("fonts.environment must be a non-empty list")
    requested = [str(x) for x in (report.get("requested_fonts") or [])]
    rmap, smap = resolved_map(fonts), subs_map(fonts)
    for req in requested:
        key = norm_font(req)
        ent = rmap.get(key) or smap.get(key)
        if ent is None:
            fr.append("requested font %s has no resolved entry" % req)
        elif not str(ent.get("resolved", "")).strip():
            fr.append("requested font %s has empty resolved name" % req)
    pfonts, _ = pdf_font_list(report)
    if requested:
        if not pfonts:
            pf.append("PDF font list unavailable; font parity cannot be verified")
        else:
            for req in requested:
                if any(font_match(req, p) for p in pfonts):
                    continue
                sub = smap.get(norm_font(req))
                if sub is None:
                    pf.append("font %s absent from PDF and no substitution record" % req)
                elif sub.get("reviewed") is not True:
                    pf.append("font %s substitution not reviewed" % req)
                elif not str(sub.get("resolved", "")).strip():
                    pf.append("font %s substitution missing resolved font" % req)
    elif not pfonts:
        pf.append("PDF font list unavailable")
    return fr, pf


def render_parity_issues(run_record):
    r = run_record.get("rendering") if isinstance(run_record, dict) else None
    if not isinstance(r, dict):
        return ["run-record.rendering missing"]
    issues = []
    if not str(r.get("export_chain", "")).strip():
        issues.append("rendering.export_chain missing")
    vp = r.get("visual_parity")
    if vp not in ("pass", "not_run"):
        issues.append("rendering.visual_parity must be pass or not_run")
    if not isinstance(r.get("limitations"), list):
        issues.append("rendering.limitations must be a list")
    if vp == "not_run" and not r.get("limitations"):
        issues.append("single-chain visual_parity=not_run needs documented limitations")
    if vp == "pass" and r.get("independent_pptx_render") is not True:
        issues.append("visual_parity=pass requires independent_pptx_render=true")
    devs = r.get("deviations")
    if not isinstance(devs, list):
        issues.append("rendering.deviations must be a list")
    else:
        for d in devs:
            if not isinstance(d, dict) or not str(d.get("note", "")).strip():
                issues.append("rendering deviation needs note")
                continue
            if d.get("status") not in ("resolved", "accepted", "not_applicable"):
                issues.append("rendering deviation unresolved: %s" % d.get("status"))
    return issues


def deck_slide_count(path):
    with zipfile.ZipFile(path) as z:
        _, parts, _, _, _ = audit_deck.deck_core(z)
        return len(parts)


def selftest():
    assert fig_num("Fig. 2b") == "2b"
    assert extract_figs("如图2所示，Fig. 3")[0]["num"] == "2"
    assert "42%" in number_tokens("accuracy 42% (n = 120 patients)")
    assert "3.2mm" in number_tokens("shift 3.2 mm")
    assert not token_in("142%", "42%")
    assert token_in("p<0.05", "0.05")
    assert source_fig_in_quote("Fig. 3", "figure", "shown in Figure 3")
    assert not source_fig_in_quote("Fig. 3", "figure", "shown in Fig. 3b")
    fixture = {
        "slides": [{"role": r} for r in REQUIRED_ROLES],
        "elements": {k: {"slide_indexes": [1]} for k in ELEMENT_KEYS},
    }
    assert plan_coverage_issues(fixture, 6) == ([], [])
    bad = {"slides": [{"role": "cover"}], "elements": {k: [1] for k in ELEMENT_KEYS[:5]}}
    r_issues, e_issues = plan_coverage_issues(bad, 6)
    assert r_issues and e_issues
    print("selftest ok")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Read-only delivery guard for academic slide decks")
    ap.add_argument("--template", required=True)
    ap.add_argument("--starting-deck")
    ap.add_argument("--deck", required=True)
    ap.add_argument("--run-record", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--semantic-review", default="/app/output/semantic-review.json")
    ap.add_argument("--plan", default="/app/work/deck-plan.json")
    ap.add_argument("--report", required=True)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()

    try:
        report = load_json(args.report)
        run_record = load_json(args.run_record)
        result = load_json(args.result)
    except Exception as exc:
        print("guard input cannot be parsed: %s" % exc, file=sys.stderr)
        return 2
    if not isinstance(report, dict):
        print("validation report must be an object", file=sys.stderr)
        return 2
    try:
        deck_sha = final_guard.sha256_file(args.deck)
        slide_count = deck_slide_count(args.deck)
    except Exception as exc:
        print("deck cannot be read: %s" % exc, file=sys.stderr)
        return 2

    plan = None
    if args.plan and Path(args.plan).exists():
        try:
            plan = load_json(args.plan)
        except Exception:
            plan = None
    role_issues, element_issues = plan_coverage_issues(plan, slide_count)
    final_guard.replace_check(
        report, "plan_role_coverage", "fail" if role_issues else "pass",
        "deck-plan.json must give every slide an explicit role and cover cover/background/method/results/limitations/conclusion",
        issues=role_issues[:30],
    )
    final_guard.replace_check(
        report, "plan_element_coverage", "fail" if element_issues else "pass",
        "deck-plan.json elements must explicitly map paper_thread, slide_structure, figure_citation, narration_logic, template_constraints and export_rendering to valid slides",
        issues=element_issues[:30],
    )

    if Path(args.semantic_review).exists():
        try:
            review = load_json(args.semantic_review)
        except Exception as exc:
            sem_issues = ["semantic review cannot be parsed: %s" % exc]
        else:
            sem_issues = semantic_issues(review, args.deck, deck_sha)
    else:
        sem_issues = ["semantic review file is missing: %s" % args.semantic_review]
    final_guard.replace_check(
        report, "semantic_verification", "fail" if sem_issues else "pass",
        "page claims, visible numbers, figure display/source/quote mappings and all embedded-figure number inventories, including groups, must be verified against source text",
        issues=sem_issues[:50],
    )

    ret_issues, _ = retained_issues(args.starting_deck, args.deck, run_record)
    final_guard.replace_check(
        report, "retained_content_binding", "fail" if ret_issues else "pass",
        "retained starting pages must keep identical canonical slide XML, relationships, image bytes and notes, recorded by content_sha256",
        issues=ret_issues[:30],
    )

    ph_issues, _ = native_placeholder_issues(args.template, report, run_record)
    final_guard.replace_check(
        report, "native_placeholder_use", "fail" if ph_issues else "pass",
        "zero inherited placeholders in a template with usable placeholders require per-slide placeholder_fallbacks records",
        issues=ph_issues[:30],
    )

    close_result_contract(report)

    cons = deck_consistency_issues(args.deck, run_record)
    final_guard.replace_check(
        report, "whole_deck_consistency", "fail" if cons else "pass",
        "title geometry and slide-number presence must be consistent within each layout; run-record.consistency must record a passing whole-deck review and exceptions",
        issues=cons[:30],
    )

    fr, pf = font_checks(report, run_record)
    final_guard.replace_check(
        report, "font_resolution", "fail" if fr else "pass",
        "run-record.fonts must record a non-empty environment and a resolved font for every requested slide font",
        issues=fr[:30],
    )
    final_guard.replace_check(
        report, "pdf_font_parity", "fail" if pf else "pass",
        "requested slide fonts must appear in the PDF font list or have reviewed substitution records",
        issues=pf[:30],
    )

    report["checks"] = [c for c in report.get("checks", []) if c.get("id") != "visual_parity"]
    rp_issues = render_parity_issues(run_record)
    final_guard.replace_check(
        report, "render_parity_state", "fail" if rp_issues else "pass",
        "run-record.rendering must document the export chain, visual parity status, limitations and resolved/accepted deviations",
        issues=rp_issues[:30],
    )

    has_starting = bool(args.starting_deck)
    comp = final_guard.check_completion(report, result, has_starting)
    final_guard.replace_check(
        report, "completion_consistency", "fail" if comp else "pass",
        "complete requires semantic verification, retained binding, placeholder fallbacks, consistency, font parity, rendering terminal state, plan coverage and all prior checks to pass",
        result_status=result.get("status") if isinstance(result, dict) else None,
        issues=comp[:30],
    )
    return final_guard.finalize(report, args.report)


if __name__ == "__main__":
    sys.exit(main())
