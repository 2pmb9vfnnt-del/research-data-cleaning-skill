#!/usr/bin/env python3
"""Post-render layout audit: raw character boxes and PDF/page_map binding."""
import argparse
import hashlib
import json
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pagemap_digest import geometry_digest


def load(path, default=None):
    p = Path(path)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default
    except Exception:
        return default


def dump(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_text(value):
    s = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(ch.lower() for ch in s if ch.isalnum())


def page_chars(page):
    """Return normalized characters with real per-character PDF boxes."""
    chars = []
    for block in page.get_text("rawdict").get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    bb = ch.get("bbox")
                    if not bb:
                        continue
                    bbox = tuple(float(x) for x in bb)
                    for n in norm_text(ch.get("c", "")):
                        chars.append((n, bbox))
    return chars


def locate(chars, target, geo):
    text = "".join(c for c, _ in chars)
    pos = text.find(target)
    if pos < 0:
        return None
    best = None
    while pos >= 0:
        boxes = [chars[i][1] for i in range(pos, pos + len(target))]
        x0 = min(b[0] for b in boxes)
        y0 = min(b[1] for b in boxes)
        x1 = max(b[2] for b in boxes)
        y1 = max(b[3] for b in boxes)
        if isinstance(geo, list) and len(geo) == 4 and all(
                isinstance(v, (int, float)) for v in geo):
            cx = float(geo[0]) + float(geo[2]) / 2.0
            cy = float(geo[1]) + float(geo[3]) / 2.0
            dist = (cx - (x0 + x1) / 2.0) ** 2 + (cy - (y0 + y1) / 2.0) ** 2
        else:
            dist = 0.0
        if best is None or dist < best[0]:
            best = (dist, (x0, y0, x1, y1))
        pos = text.find(target, pos + 1)
    return best[1] if best else None


def update_manifests(run, rm, report, invalidate):
    if not isinstance(rm, dict):
        return
    rm = dict(rm)
    rm["layout_audit"] = report["status"]
    rm["layout_audit_report"] = "layout_audit.json"
    if report["status"] == "pass":
        rm["layout_audit_pdf_sha256"] = report.get("pdf_sha256")
        rm["layout_audit_page_map_sha256"] = report.get("page_map_audit_sha256")
    else:
        rm.pop("layout_audit_pdf_sha256", None)
        rm.pop("layout_audit_page_map_sha256", None)
    if report["status"] == "fail" and invalidate:
        rm["status"] = "fail"
        rm["error"] = "layout audit failed: %s" % (
            report.get("error") or "%d issue(s)" % len(report.get("issues", [])))
        rm.pop("pages_sha256", None)
        rm.pop("pdf_sha256", None)
    dump(run / "render_manifest.json", rm)
    rid = rm.get("run_id")
    if rid:
        rd = run / "runs" / str(rid)
        if rd.is_dir():
            dump(rd / "render_manifest.json", rm)
    if report["status"] == "fail" and invalidate:
        val = load(run / "validation.json", {}) or {}
        if isinstance(val, dict) and isinstance(val.get("render"), dict):
            val["render"]["status"] = "fail"
            val["render"]["error"] = rm.get("error")
            val["render"]["layout_audit"] = "layout_audit.json"
            dump(run / "validation.json", val)


def check(run, invalidate):
    run = Path(run)
    pm = load(run / "page_map.json", {}) or {}
    rm = load(run / "render_manifest.json", {}) or {}
    pdf = run / "presentation.pdf"
    report = {
        "status": "fail",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": ["object_text_in_pdf", "raw_character_bbox_within_shape_3pt",
                   "current_pdf_and_page_map_digest_binding"],
        "threshold_pt": 3.0,
        "match": "rawdict character bboxes; normalized continuous sequence covers multi-line, multi-span and reflowed text",
        "review_required": "PNG visual overlap, clipping, font substitution and scientific facts remain manual",
        "pdf_sha256": sha_file(pdf) if pdf.is_file() else "",
        "page_map_audit_sha256": geometry_digest(pm),
        "issues": [],
        "pages": [],
    }

    def abort(error, code=2):
        report["status"] = "fail"
        report["error"] = error
        dump(run / "layout_audit.json", report)
        update_manifests(run, rm, report, invalidate)
        print(error, file=sys.stderr)
        return code

    try:
        import fitz
    except Exception as exc:
        return abort("PyMuPDF missing: %s" % exc)
    slides = pm.get("slides") if isinstance(pm.get("slides"), list) else []
    if not pdf.is_file() or not slides:
        return abort("presentation.pdf or page_map.json missing")
    try:
        doc = fitz.open(str(pdf))
    except Exception as exc:
        return abort("PDF unreadable: %s" % exc)
    try:
        if len(doc) != len(slides):
            report["issues"].append({
                "code": "page_count_mismatch",
                "detail": "PDF %d pages vs page_map %d" % (len(doc), len(slides)),
            })
        tol = float(report["threshold_pt"])
        for i, slide in enumerate(slides, 1):
            if i > len(doc):
                break
            page = doc.load_page(i - 1)
            try:
                chars = page_chars(page)
            except Exception as exc:
                chars = []
                report["pages"].append({
                    "page": i, "slide": slide.get("slide"),
                    "issues": [{"code": "character_extraction_failed",
                                "detail": "%s: %s" % (type(exc).__name__, exc)}],
                })
                report["issues"].append({
                    "page": i, "code": "character_extraction_failed",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                })
                continue
            page_issues = []
            for obj in slide.get("objects") or []:
                if not isinstance(obj, dict):
                    continue
                text = str(obj.get("text", "")).strip()
                target = norm_text(text)
                if not target:
                    continue
                name = str(obj.get("name", "object"))
                geo = obj.get("geometry_pt")
                bbox = locate(chars, target, geo)
                if bbox is None:
                    page_issues.append({
                        "code": "text_not_found_in_pdf",
                        "object": name,
                        "text": text[:80],
                    })
                    continue
                if isinstance(geo, list) and len(geo) == 4 and all(
                        isinstance(v, (int, float)) for v in geo):
                    gx, gy, gw, gh = [float(v) for v in geo]
                    x0, y0, x1, y1 = bbox
                    if x0 < gx - tol or y0 < gy - tol or x1 > gx + gw + tol or y1 > gy + gh + tol:
                        page_issues.append({
                            "code": "text_outside_shape",
                            "object": name,
                            "bbox_pt": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                            "shape_pt": [round(gx, 2), round(gy, 2), round(gw, 2), round(gh, 2)],
                            "text": text[:80],
                        })
            report["pages"].append({
                "page": i,
                "slide": slide.get("slide"),
                "issues": page_issues,
            })
            for item in page_issues:
                report["issues"].append({"page": i, **item})
    finally:
        doc.close()
    report["status"] = "pass" if not report["issues"] else "fail"
    dump(run / "layout_audit.json", report)
    update_manifests(run, rm, report, invalidate)
    print("audit status=%s issues=%d" % (report["status"], len(report["issues"])))
    for item in report["issues"][:20]:
        print("  p%s %s %s" % (item.get("page"), item.get("code"), item.get("object", "")),
              file=sys.stderr)
    return 0 if report["status"] == "pass" else 1


def main():
    ap = argparse.ArgumentParser(description="Layout audit for academic-slide-deck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--invalidate", action="store_true")
    args = ap.parse_args()
    return check(args.run_dir, args.invalidate)


if __name__ == "__main__":
    sys.exit(main())
