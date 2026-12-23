#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")

IGNORED = {"metadata", "description", "notes", "version", "comment", "schema"}
ALIASES = {
    "file_name": ("file_name", "filename", "output_name", "output_file"),
    "format": ("format", "file_format", "fmt"),
    "width": ("width", "figure_width", "w"),
    "height": ("height", "figure_height", "h"),
    "unit": ("unit", "units", "size_unit"),
    "width_unit": ("width_unit", "w_unit"),
    "height_unit": ("height_unit", "h_unit"),
    "dpi": ("dpi", "resolution_dpi", "resolution"),
    "color_mode": ("color_mode", "color", "colorspace", "color_space"),
    "compression": ("compression", "tiff_compression"),
    "transparent": ("transparent", "transparency"),
    "line_width_pt": ("line_width_pt", "line_width", "linewidth", "stroke_width"),
    "font_family": ("font_family", "font", "font_name"),
    "font_embedding": ("font_embedding", "embed_fonts", "embed_font"),
    "font_type": ("font_type", "font_format"),
    "editable_text": ("editable_text", "text_editable"),
    "vector": ("vector", "vector_required", "keep_vector"),
    "max_file_size": ("max_file_size", "max_size", "size_limit"),
    "min_file_size": ("min_file_size", "min_size"),
    "tolerances": ("tolerances", "tolerance"),
}
UNIT = {"in": 1.0, "inch": 1.0, "inches": 1.0, "mm": 1 / 25.4, "cm": 1 / 2.54, "pt": 1 / 72}
TIFF_COMP = {1: "none", 5: "lzw", 7: "jpeg", 8: "deflate", 32946: "deflate", 32773: "packbits"}
PIL_COMP = {"lzw": "tiff_lzw", "deflate": "tiff_adobe_deflate", "packbits": "packbits", "jpeg": "jpeg"}
GENERIC = {"serif", "sans-serif", "monospace", "cursive", "fantasy"}
TOL_KEYS = {"length_mm", "length_in", "dpi", "line_width_pt", "image_dpi"}
VISUAL = ("title", "axis_labels", "ticks", "symbols", "legend", "colorbar", "panels", "edges")
BLOCKED = {"visual_review_pending", "render_failed", "unmeasured", "visual_review_failed"}
IMAGE_FRAME = "bottom-left normalized [x0,y0,x1,y1]"


class ConfigError(ValueError):
    pass


def num(v):
    if isinstance(v, bool):
        raise ConfigError("布尔值不能作为数值")
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(v))
    if not m:
        raise ConfigError(f"无法解析数值: {v!r}")
    return float(m.group(0))


def parse_bytes(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r"\s*([0-9.]+)\s*([A-Za-z]*)\s*", str(v))
    if not m:
        raise ConfigError(f"无法解析大小: {v!r}")
    mult = {"": 1, "b": 1, "kb": 1e3, "kib": 1024, "mb": 1e6, "mib": 1024 ** 2,
            "gb": 1e9, "gib": 1024 ** 3}.get(m.group(2).lower())
    if mult is None:
        raise ConfigError(f"未知大小单位: {m.group(2)!r}")
    return float(m.group(1)) * mult


def tri(v):
    if v is None or isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("true", "yes", "required", "1", "embed", "embedded"):
        return True
    if s in ("false", "no", "forbidden", "none", "0"):
        return False
    if s in ("allowed", "optional", "any"):
        return None
    raise ConfigError(f"无法解析布尔要求: {v!r}")


def norm_color(v):
    if v is None or str(v).strip() == "":
        return None
    s = re.sub(r"[\s_\-]+", "", str(v).lower())
    return {"grey": "gray", "greyscale": "gray", "grayscale": "gray", "l": "gray",
            "mono": "gray", "rgba": "rgba", "rgb": "rgb", "cmyk": "cmyk"}.get(s, s)


def norm_comp(v):
    if v is None or str(v).strip() == "":
        return None
    s = str(v).lower().replace("-", "_")
    return {"raw": "none", "uncompressed": "none", "zip": "deflate", "adobe_deflate": "deflate",
            "tiff_adobe_deflate": "deflate", "tiff_lzw": "lzw"}.get(s, s)


def norm_font_type(v):
    if v is None or str(v).strip() == "":
        return None
    s = re.sub(r"[\s_\-]+", "", str(v).lower())
    if s in ("type1", "type1c", "type1font"):
        raise ConfigError("当前 Matplotlib 导出路径不能生成 Type 1 嵌入字体")
    if s == "type3":
        return "type3"
    if s in ("truetype", "type42", "ttf", "otf"):
        return "truetype"
    raise ConfigError(f"不支持的字体类型: {v!r}")


def load_config(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ConfigError("配置根节点必须是 JSON 对象")
    raw = dict(raw)
    if "size" in raw:
        s = raw.pop("size")
        if isinstance(s, dict):
            for k, v in s.items():
                raw.setdefault(k, v)
        elif isinstance(s, (list, tuple)) and len(s) == 2:
            raw.setdefault("width", s[0])
            raw.setdefault("height", s[1])
        else:
            raise ConfigError("size 必须是对象或 [宽, 高]")
    if isinstance(raw.get("font"), dict):
        f = raw.pop("font")
        raw.setdefault("font_family", f.get("family", f.get("name")))
        raw.setdefault("font_embedding", f.get("embedding", f.get("embed")))
        raw.setdefault("font_type", f.get("type"))
    flat, used = {}, set()
    for canon, names in ALIASES.items():
        present = [n for n in names if n in raw]
        if len(present) > 1:
            raise ConfigError("重复或冲突字段: " + ", ".join(present))
        if present:
            flat[canon] = raw[present[0]]
            used.add(present[0])
    unknown = sorted(set(raw) - used - IGNORED)
    if unknown:
        raise ConfigError("未识别的要求字段: " + ", ".join(unknown))
    if not flat.get("file_name"):
        raise ConfigError("缺少 file_name")
    name = Path(str(flat["file_name"]))
    fmt = str(flat.get("format", "")).lower()
    if not fmt:
        fmt = {".tif": "tiff", ".tiff": "tiff", ".pdf": "pdf", ".eps": "eps"}.get(name.suffix.lower(), "")
    if fmt not in ("tiff", "pdf", "eps"):
        raise ConfigError("format 必须是 tiff、pdf 或 eps")
    exts = {"tiff": {".tif", ".tiff"}, "pdf": {".pdf"}, "eps": {".eps"}}[fmt]
    if name.is_absolute() or ".." in name.parts or "\\" in str(name) or name.suffix.lower() not in exts:
        raise ConfigError("file_name 必须是输出目录内、与格式扩展名一致的安全相对路径")
    if flat.get("width") is None or flat.get("height") is None:
        raise ConfigError("缺少物理尺寸 width/height")
    unit = str(flat.get("unit", "in")).lower()
    wu = str(flat.get("width_unit", unit)).lower()
    hu = str(flat.get("height_unit", unit)).lower()
    if wu not in UNIT or hu not in UNIT:
        raise ConfigError("长度单位不受支持")
    w, h = num(flat["width"]), num(flat["height"])
    if w <= 0 or h <= 0:
        raise ConfigError("物理尺寸必须为正")
    c = {"file_name": str(flat["file_name"]), "format": fmt,
         "w_in": w * UNIT[wu], "h_in": h * UNIT[hu]}
    dv = flat.get("dpi")
    if dv is None:
        c["dpi_x"] = c["dpi_y"] = None
    elif isinstance(dv, (list, tuple)):
        if len(dv) != 2:
            raise ConfigError("dpi 应为数值或二元组")
        c["dpi_x"], c["dpi_y"] = num(dv[0]), num(dv[1])
    else:
        c["dpi_x"] = c["dpi_y"] = num(dv)
    if c["dpi_x"] is not None and (c["dpi_x"] <= 0 or c["dpi_y"] <= 0):
        raise ConfigError("DPI 必须为正")
    if fmt == "tiff" and c["dpi_x"] is None:
        raise ConfigError("TIFF 必须给出 DPI")
    if fmt == "tiff" and abs(c["dpi_x"] - c["dpi_y"]) > 1e-9:
        raise ConfigError("本 Skill 不对 TIFF 做非等比 DPI 重采样")
    c["dpi_render"] = c["dpi_x"] or 300.0
    c["color_mode"] = norm_color(flat.get("color_mode"))
    if c["color_mode"] and c["color_mode"] not in {"rgb", "rgba", "gray", "cmyk"}:
        raise ConfigError(f"不支持的颜色模式: {c['color_mode']}")
    c["compression"] = norm_comp(flat.get("compression"))
    if fmt == "tiff" and c["compression"] not in (None, "none", "lzw", "deflate", "packbits", "jpeg"):
        raise ConfigError(f"不支持的 TIFF 压缩: {c['compression']}")
    if fmt == "pdf" and c["compression"] not in (None, "none", "deflate"):
        raise ConfigError("PDF 仅支持 none 或 deflate 压缩")
    if fmt == "eps" and c["compression"] not in (None, "none"):
        raise ConfigError("当前 EPS 导出路径不生成压缩页面，不能设置非 none 压缩")
    t = flat.get("transparent")
    if isinstance(t, dict):
        t = t.get("mode", t.get("required", t.get("background")))
    b = tri(t)
    c["transparency"] = "required" if b is True else ("forbidden" if b is False else None)
    if fmt == "eps" and c["transparency"] == "required":
        raise ConfigError("EPS Level 2 不携带 alpha 透明，当前导出路径不能满足透明要求")
    c["line_width_pt"] = num(flat["line_width_pt"]) if flat.get("line_width_pt") is not None else None
    if c["line_width_pt"] is not None and c["line_width_pt"] <= 0:
        raise ConfigError("line_width 必须为正")
    ff = flat.get("font_family")
    c["fonts"] = [] if ff is None else ([str(x) for x in ff if str(x).strip()]
                                        if isinstance(ff, (list, tuple)) else ([str(ff)] if str(ff).strip() else []))
    c["font_embedding"] = tri(flat.get("font_embedding"))
    c["font_type"] = norm_font_type(flat.get("font_type"))
    c["editable_text"] = tri(flat.get("editable_text"))
    c["vector"] = tri(flat.get("vector"))
    c["max_bytes"] = parse_bytes(flat["max_file_size"]) if flat.get("max_file_size") is not None else None
    c["min_bytes"] = parse_bytes(flat["min_file_size"]) if flat.get("min_file_size") is not None else None
    if c["max_bytes"] is not None and c["min_bytes"] is not None and c["max_bytes"] < c["min_bytes"]:
        raise ConfigError("max_file_size 小于 min_file_size")
    rt = flat.get("tolerances") or {}
    if not isinstance(rt, dict):
        raise ConfigError("tolerances 必须是对象")
    if set(rt) - TOL_KEYS:
        raise ConfigError("未识别的容差字段: " + ", ".join(sorted(set(rt) - TOL_KEYS)))
    c["tol"] = {}
    for key in ("dpi", "line_width_pt", "image_dpi"):
        if key in rt:
            v = num(rt[key])
            if v < 0:
                raise ConfigError(f"容差 {key} 不能为负")
            c["tol"][key] = v
    if "length_mm" in rt and "length_in" in rt:
        raise ConfigError("tolerances 不能同时给出 length_mm 和 length_in")
    if "length_mm" in rt:
        c["tol"]["length_in"] = num(rt["length_mm"]) / 25.4
    if "length_in" in rt:
        c["tol"]["length_in"] = num(rt["length_in"])
    if c["tol"].get("length_in", 0) < 0:
        raise ConfigError("长度容差不能为负")
    if fmt == "tiff":
        if c["vector"] is True or c["font_embedding"] is True or c["font_type"] or c["editable_text"] is True:
            raise ConfigError("TIFF 与 vector/font_embedding/font_type/editable_text 要求冲突")
        if c["transparency"] == "required" and c["color_mode"] in ("rgb", "gray", "cmyk"):
            raise ConfigError("不透明颜色模式不能同时要求透明 TIFF")
        if c["transparency"] == "forbidden" and c["color_mode"] == "rgba":
            raise ConfigError("rgba 与 transparency=false 冲突")
        if c["compression"] == "jpeg" and (c["transparency"] == "required" or c["color_mode"] == "rgba"):
            raise ConfigError("RGBA TIFF 不能使用 JPEG 压缩")
    if fmt in ("pdf", "eps") and c["color_mode"] == "rgba":
        if c["transparency"] == "forbidden":
            raise ConfigError("rgba 与 transparency=false 冲突")
        if c["transparency"] is None:
            c["transparency"] = "required"
    if fmt in ("pdf", "eps") and c["color_mode"] == "cmyk":
        raise ConfigError("当前 Matplotlib PDF/EPS 导出路径不生成原生 CMYK 对象")
    if c["font_type"] == "type3" and c["font_embedding"] is False:
        raise ConfigError("Type 3 字形程序属于嵌入资源，与 font_embedding=false 冲突")
    return c


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def ck(cid, req, measured, passed, method, status="measured", evidence=None, error=None, diagnostic=False):
    out = {"id": cid, "required": req, "measured": measured, "pass": bool(passed),
           "status": status, "method": method, "evidence": evidence or {}, "error": error}
    if diagnostic:
        out["diagnostic"] = True
    return out


def um(cid, req, method, error, evidence=None, diagnostic=False):
    return ck(cid, req, None, False, method, "unmeasured", evidence=evidence, error=error, diagnostic=diagnostic)


def recompute(report):
    gating = [c for c in report.get("checks", []) if not c.get("diagnostic")]
    report["all_pass"] = bool(gating) and not report.get("errors") and all(
        c.get("pass") is True and c.get("status") not in BLOCKED for c in gating)
    return report


def write_result(outdir, report):
    pending = any(c.get("status") == "visual_review_pending" for c in report.get("checks", [])
                  if not c.get("diagnostic"))
    status = "success" if report.get("all_pass") else ("needs_visual_review" if pending else "failed_or_incomplete")
    write_json(Path(outdir) / "result.json", {
        "schema": "artwork-export-local/1", "convention": "local-fallback", "status": status,
        "artifact": report.get("artifact"), "preflight_all_pass": report.get("all_pass"),
        "platform_contract_required": True,
        "message": "No platform result.json contract was supplied; this file is a self-describing fallback."})


def norm_txt(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s)))


def split_texts(src):
    plain, complex_ = [], []
    for item in src:
        (complex_ if re.search(r"[$\\]", item["text"]) else plain).append(item["text"])
    return plain, complex_


def generic(f):
    return str(f).lower() in GENERIC


def font_match(req, actual):
    a = re.sub(r"[^a-z0-9]", "", str(req).lower())
    b = re.sub(r"[^a-z0-9]", "", str(actual).lower())
    return bool(a and b and (a in b or b in a))


def source_texts(fig):
    from matplotlib.text import Text
    out = []
    for t in fig.findobj(Text):
        try:
            if not t.get_visible():
                continue
            s = t.get_text().strip()
            fam = [str(x) for x in t.get_fontfamily()]
        except Exception:
            continue
        if s:
            out.append({"text": s, "families": fam})
    return out


def inventory(fig):
    from matplotlib.collections import Collection
    from matplotlib.image import AxesImage
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from matplotlib.text import Text
    bg = {id(fig.patch)} | {id(ax.patch) for ax in fig.axes}
    vec = imgs = texts = 0
    raster_frac = 0.0
    images = []
    fb = fig.bbox
    fig_area = max(1.0, fb.width * fb.height)
    renderer = fig.canvas.get_renderer()
    for a in fig.findobj():
        try:
            if not a.get_visible():
                continue
        except Exception:
            continue
        if id(a) in bg:
            continue
        if isinstance(a, AxesImage):
            imgs += 1
            try:
                bb = a.get_window_extent(renderer)
                w, h = max(0.0, bb.width), max(0.0, bb.height)
                raster_frac += w * h / fig_area
                arr = a.get_array()
                ph, pw = arr.shape[:2]
                images.append({"pixels": [int(pw), int(ph)],
                               "frame": IMAGE_FRAME + " over figure.bbox",
                               "rect_frac": [(bb.x0 - fb.x0) / fb.width, (bb.y0 - fb.y0) / fb.height,
                                             (bb.x1 - fb.x0) / fb.width, (bb.y1 - fb.y0) / fb.height]})
            except Exception:
                raster_frac = 1.0
                images.append({"pixels": None, "frame": IMAGE_FRAME + " over figure.bbox", "rect_frac": None})
        elif isinstance(a, Text):
            if a.get_text().strip():
                texts += 1
        elif isinstance(a, Line2D):
            try:
                if len(a.get_xdata()) or len(a.get_ydata()):
                    vec += 1
            except Exception:
                vec += 1
        elif isinstance(a, (Patch, Collection)):
            vec += 1
    return {"vector_artists": vec, "texts": texts, "raster_artists": imgs,
            "source_raster_area_fraction_upper": min(1.0, raster_frac), "source_images": images,
            "image_frame": IMAGE_FRAME + " over figure.bbox"}


def build_export(cfg, script, outdir):
    import numpy as np
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib import font_manager, rc_context
    from matplotlib.figure import Figure
    import matplotlib.text as mtext
    import matplotlib.lines as mlines
    import matplotlib.patches as mpatches
    import matplotlib.collections as mcollections
    from PIL import Image
    for fam in cfg["fonts"]:
        if not generic(fam):
            try:
                font_manager.findfont(font_manager.FontProperties(family=fam), fallback_to_default=False)
            except Exception as exc:
                raise RuntimeError(f"要求的字体不可用: {fam}") from exc
    ps_type = 3 if cfg["font_type"] == "type3" else 42
    rc = {"pdf.fonttype": ps_type, "ps.fonttype": ps_type, "savefig.bbox": "standard",
          "figure.dpi": cfg["dpi_render"], "savefig.dpi": cfg["dpi_render"]}
    if cfg["fonts"]:
        rc["font.family"] = cfg["fonts"]
    if cfg["line_width_pt"] is not None:
        rc["lines.linewidth"] = cfg["line_width_pt"]
    if cfg["format"] == "pdf":
        rc["pdf.compression"] = 0 if cfg["compression"] == "none" else 6
    mod_name = "_artwork_" + hashlib.sha1(str(Path(script).resolve()).encode()).hexdigest()[:10]
    spec = importlib.util.spec_from_file_location(mod_name, script)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载作图脚本")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    sdir = str(Path(script).resolve().parent)
    sys.path.insert(0, sdir)
    fig = tmp = None
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with rc_context(rc):
                spec.loader.exec_module(mod)
                if not hasattr(mod, "make_figure"):
                    raise RuntimeError("作图脚本缺少 make_figure()")
                fig = mod.make_figure()
                if not isinstance(fig, Figure):
                    raise RuntimeError("make_figure() 未返回 matplotlib Figure")
                if cfg["format"] == "tiff":
                    tx = max(1, math.floor(cfg["w_in"] * cfg["dpi_x"] + 0.5))
                    ty = max(1, math.floor(cfg["h_in"] * cfg["dpi_y"] + 0.5))
                    fig.set_size_inches(tx / cfg["dpi_x"], ty / cfg["dpi_y"], forward=True)
                else:
                    fig.set_size_inches(cfg["w_in"], cfg["h_in"], forward=True)
                fig.set_dpi(cfg["dpi_render"])
                if cfg["fonts"]:
                    for txt in fig.findobj(mtext.Text):
                        try:
                            txt.set_fontfamily(cfg["fonts"])
                        except Exception:
                            pass
                if cfg["line_width_pt"] is not None:
                    lw = cfg["line_width_pt"]
                    for a in fig.findobj():
                        if isinstance(a, mlines.Line2D):
                            a.set_linewidth(lw)
                            try:
                                a.set_markeredgewidth(lw)
                            except Exception:
                                pass
                        elif isinstance(a, (mpatches.Patch, mcollections.Collection)):
                            try:
                                a.set_linewidth(lw)
                            except Exception:
                                pass
                fig.canvas.draw()
                texts = source_texts(fig)
                inv = inventory(fig)
                fd, tn = tempfile.mkstemp(prefix=".artwork-", suffix="." + cfg["format"], dir=str(outdir))
                os.close(fd)
                tmp = Path(tn)
                if cfg["format"] == "tiff":
                    if cfg["transparency"] == "required":
                        fig.patch.set_alpha(0)
                        for ax in fig.axes:
                            ax.patch.set_alpha(0)
                    fig.canvas.draw()
                    arr = np.asarray(fig.canvas.buffer_rgba(), dtype=np.uint8).copy()
                    im = Image.fromarray(arr)
                    mode = cfg["color_mode"] or ("rgba" if cfg["transparency"] == "required" else "rgb")
                    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                    flat = Image.alpha_composite(bg, im).convert("RGB")
                    out_im = flat if mode == "rgb" else im if mode == "rgba" else (
                        flat.convert("L") if mode == "gray" else flat.convert("CMYK"))
                    comp = cfg["compression"] or "none"
                    kwargs = {"format": "TIFF", "dpi": (cfg["dpi_x"], cfg["dpi_y"])}
                    if comp != "none":
                        kwargs["compression"] = PIL_COMP[comp]
                    out_im.save(tmp, **kwargs)
                else:
                    fig.savefig(tmp, format=cfg["format"], dpi=cfg["dpi_render"],
                                bbox_inches=None, transparent=(cfg["transparency"] == "required"))
                fig.savefig(outdir / "reference.png", format="png", dpi=150, bbox_inches=None,
                            transparent=(cfg["transparency"] == "required"))
        return tmp, [f"{w.category.__name__}: {w.message}" for w in caught], {"texts": texts, "inventory": inv}
    except Exception:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)
        raise
    finally:
        if fig is not None:
            plt.close(fig)
        if sys.path and sys.path[0] == sdir:
            sys.path.pop(0)


def alpha_stats(path):
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(path).convert("RGBA"))[:, :, 3]
    return {"min_alpha": int(a.min()), "transparent_fraction": float((a < 255).mean()), "pixels": int(a.size)}


def transparency_check(cfg, alpha, static_objects, static_unknown, method, why):
    need = cfg["transparency"] == "required"
    req = {"transparent": need}
    if alpha is None:
        return um("transparency", req, method, why or "缺少最终文件 alpha 渲染")
    facts = {"min_alpha": alpha["min_alpha"], "transparent_fraction": alpha["transparent_fraction"],
             "static_transparency_objects": static_objects, "static_scan_unknown": bool(static_unknown)}
    if need:
        ok = alpha["min_alpha"] < 255
        return ck("transparency", req, facts, ok, method,
                  error=None if ok else "最终文件 alpha 渲染未发现透明像素")
    if static_unknown:
        return um("transparency", req, method, "禁止透明时静态扫描存在未知项")
    if static_objects:
        return ck("transparency", req, facts, False, method, error="静态扫描发现透明度对象")
    ok = alpha["min_alpha"] == 255
    return ck("transparency", req, facts, ok, method,
              error=None if ok else "静态扫描未发现对象，但 alpha 渲染存在透明像素")


def color_verdict(reqc, uses, spaces, unknown=False):
    req = "rgb" if reqc == "rgba" else reqc
    total = sum(uses.values()) + len(spaces)
    issues = []
    if unknown:
        issues.append("颜色空间或颜色算子存在未解析对象")
    has_rgb = uses["rgb"] > 0 or any(s == "rgb" for s in spaces)
    if req == "gray":
        if uses["rgb"] or uses["cmyk"] or uses["other"]:
            issues.append("存在非灰度颜色算子")
        if any(s != "gray" for s in spaces):
            issues.append("存在非灰度图像颜色空间")
        ok = not issues and total > 0
    elif req == "rgb":
        if not has_rgb:
            issues.append("未发现实际 RGB 颜色算子或 RGB 图像颜色空间")
        if uses["cmyk"] or uses["other"]:
            issues.append("存在 CMYK 或未识别颜色算子")
        if any(s not in ("rgb", "gray") for s in spaces):
            issues.append("存在非 RGB/灰度图像颜色空间")
        ok = not issues and total > 0
    elif req == "cmyk":
        if uses["rgb"] or uses["gray"] or uses["other"]:
            issues.append("存在非 CMYK 颜色算子")
        if any(s != "cmyk" for s in spaces):
            issues.append("存在非 CMYK 图像颜色空间")
        if not (uses["cmyk"] or "cmyk" in spaces):
            issues.append("未发现 CMYK 颜色对象")
        ok = not issues and total > 0
    else:
        issues.append("不支持的颜色模式")
        ok = False
    if total == 0:
        issues.append("未发现可测颜色对象")
    return ok, issues


def match_images(src_imgs, fin_imgs, tol=0.02):
    src, fin = list(src_imgs or []), list(fin_imgs or [])
    for f in fin:
        rb = f.get("rect_frac")
        if not rb or len(rb) != 4:
            return None, [], "内嵌图像缺少可解析显示矩形", "unmeasured"
    for j, s in enumerate(src):
        if not s.get("rect_frac") or len(s["rect_frac"]) != 4:
            return None, [j], "源位图缺少可解析显示矩形，不能完成逐对象匹配", "unmeasured"
    cand_f = {}
    for i, f in enumerate(fin):
        rb = f["rect_frac"]
        cs = []
        for j, s in enumerate(src):
            sb = s["rect_frac"]
            d = max(abs(rb[k] - sb[k]) for k in range(4))
            if d <= tol:
                cs.append((d, j))
        if not cs:
            return None, [i], "最终文件存在无法归属到源位图的额外内嵌图像", "measured"
        cand_f[i] = cs
    ambiguous = []
    for i, cs in cand_f.items():
        if len(cs) > 1:
            ambiguous.append({"final_index": i, "source_candidates": sorted(j for _, j in cs)})
    for j in range(len(src)):
        fs = [i for i, cs in cand_f.items() if any(sj == j for _, sj in cs)]
        if len(fs) > 1:
            ambiguous.append({"source_index": j, "final_candidates": sorted(fs)})
    if ambiguous:
        return None, ambiguous, "源位图与最终内嵌图像的显示几何对应不唯一，不能逐对象归属", "unmeasured"
    pairs, used = [], set()
    for i, f in enumerate(fin):
        d, j = cand_f[i][0]
        if j in used:
            return None, [], "多个最终内嵌图像对应同一源位图，不能唯一归属", "unmeasured"
        used.add(j)
        pairs.append({"source_index": j, "final_index": i, "max_rect_delta": d,
                      "frame": IMAGE_FRAME,
                      "source_rect_frac": src[j].get("rect_frac"), "final_rect_frac": f.get("rect_frac"),
                      "pixels": f.get("pixels")})
    missing = [j for j in range(len(src)) if j not in used]
    if missing:
        return None, missing, "最终文件缺少与源位图对应的内嵌图像", "measured"
    return pairs, [], None, "measured"


def vector_verdict(inv, image_fraction, image_count, painted, text_objects, image_geom_ok, image_list, image_gap=None):
    inv = inv or {}
    vc, tc = int(inv.get("vector_artists", 0)), int(inv.get("texts", 0))
    sr = int(inv.get("raster_artists", 0))
    sfrac = float(inv.get("source_raster_area_fraction_upper", 0.0))
    src_imgs = inv.get("source_images", [])
    risks = []
    if vc > 0 and painted < vc:
        risks.append("final_painted_paths_below_source_vector_artist_count")
    if image_fraction >= 0.95 and sfrac < 0.95:
        risks.append("full_page_image_area_risk")
    if image_count > sr:
        risks.append("image_count_above_source_risk")
    if sr > 0 and image_fraction > sfrac + 0.05:
        risks.append("image_area_above_source_margin_risk")
    meas = {"source_vector_artists": vc, "source_texts": tc, "source_raster_artists": sr,
            "file_painted_paths": painted, "file_text_objects": text_objects,
            "file_image_count": image_count, "image_area_fraction_sum_upper": image_fraction,
            "source_raster_area_fraction_upper": sfrac, "clipping_paths_excluded": True,
            "image_rect_frame": IMAGE_FRAME + " over page.rect",
            "source_image_frame": inv.get("image_frame"),
            "coordinate_rule": "both source and final image rectangles are normalized to bottom-left origin",
            "proof_level": "aggregate_paths_plus_unique_per_image_geometry_matching",
            "image_parse_gap": image_gap, "risk_flags": risks,
            "not_proven": ["source object to final path one-to-one mapping",
                           "absence of vector pixels overwritten into a geometrically identical source raster"]}
    if image_gap:
        return False, "unmeasured", meas, "内嵌图像解析不完整: " + str(image_gap)
    if not image_geom_ok:
        return False, "unmeasured", meas, "内嵌图像显示几何解析不完整"
    if vc + tc <= 0:
        return False, "measured", meas, "源图没有可保留的矢量图元或文字"
    if image_count > 0 and sr == 0:
        return False, "measured", meas, "源图没有可见位图，最终文件却出现内嵌位图，判为意外栅格化"
    if sr > 0:
        pairs, bad, why, st = match_images(src_imgs, image_list)
        if pairs is None:
            meas["unmatched_or_missing_final_images"] = bad
            return False, st, meas, why
        meas["matched_source_images"] = pairs
    if vc > 0 and painted <= 0:
        return False, "measured", meas, "源图含矢量图元，但最终文件未发现有效绘制路径；文本对象不得替代矢量路径"
    if vc > 0 and painted < vc:
        return False, "unmeasured", meas, "源图可见矢量图元数多于最终有效绘制路径数，无法确认逐图元保留"
    if painted + text_objects <= 0:
        return False, "measured", meas, "最终文件未发现有效绘制路径或文本对象"
    return True, "measured", meas, None


def strip_pdf(data):
    out, i, n = bytearray(), 0, len(data)
    while i < n:
        c = data[i]
        if c == 37:
            j = data.find(b"\n", i)
            i = n if j < 0 else j + 1
        elif c == 40:
            d, i = 1, i + 1
            while i < n and d:
                if data[i] == 92:
                    i += 2
                    continue
                if data[i] == 40:
                    d += 1
                elif data[i] == 41:
                    d -= 1
                i += 1
            out.extend(b" ")
        elif c == 60:
            if i + 1 < n and data[i + 1] == 60:
                out.extend(b"<<")
                i += 2
            else:
                j = data.find(b">", i + 1)
                i = n if j < 0 else j + 1
                out.extend(b" ")
        else:
            out.append(c)
            i += 1
    return bytes(out)


def xkey(doc, xref, key):
    try:
        return doc.xref_get_key(xref, key)
    except Exception:
        return ("null", "null")


def res_xobjects(doc, xref):
    typ, val = xkey(doc, xref, "Resources/XObject")
    if typ == "null":
        return {}
    if typ == "xref":
        try:
            s = doc.xref_object(int(val.split()[0]), compressed=False)
        except Exception:
            return None
    elif typ == "dict":
        s = val
    else:
        return None
    return {m.group(1): int(m.group(2))
            for m in re.finditer(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+0\s+R", s)}


def classify_cs(doc, xref):
    typ, val = xkey(doc, xref, "ColorSpace")
    s = val
    if typ == "xref":
        try:
            s = doc.xref_object(int(val.split()[0]), compressed=False)
        except Exception:
            return "other"
    if not s or s == "null":
        return "other"
    if "DeviceRGB" in s or "/RGB" in s or "CalRGB" in s:
        return "rgb"
    if "DeviceGray" in s or "/G" in s or "CalGray" in s:
        return "gray"
    if "DeviceCMYK" in s or "DeviceCMY" in s:
        return "cmyk"
    if "Indexed" in s or "/I" in s:
        if "DeviceRGB" in s:
            return "rgb"
        if "DeviceCMYK" in s:
            return "cmyk"
        if "DeviceGray" in s:
            return "gray"
    return "other"


def audit_stream(doc, xref, data, active, acc):
    text = strip_pdf(data).decode("latin-1", errors="replace")
    for op in re.findall(r"(?<![/\w])(rg|RG|g|G|k|K)(?![\w])", text):
        acc["uses"][{"rg": "rgb", "RG": "rgb", "g": "gray", "G": "gray",
                     "k": "cmyk", "K": "cmyk"}[op]] += 1
    if re.search(r"(?<![/\w])(cs|CS|sc|scn|SC|SCN|sh|BI)(?![\w])", text):
        acc["unknown"] = True
        acc["uses"]["other"] += 1
        if "未解析颜色算子" not in acc["reasons"]:
            acc["reasons"].append("未解析颜色算子")
    names = re.findall(r"/([^\s/<>\[\]()]+)\s+Do(?![\w])", text)
    ops = len(re.findall(r"(?<![/\w])Do(?![\w])", text))
    if ops != len(names):
        acc["unknown"] = True
        acc["uses"]["other"] += 1
    xobjs = res_xobjects(doc, xref)
    if names and xobjs is None:
        acc["unknown"] = True
        acc["uses"]["other"] += 1
        return
    for name in names:
        ref = (xobjs or {}).get(name)
        if ref is None:
            acc["unknown"] = True
            acc["uses"]["other"] += 1
            continue
        typ, val = xkey(doc, ref, "Subtype")
        sub = val.strip("/") if isinstance(val, str) else ""
        if sub == "Image":
            imask = xkey(doc, ref, "ImageMask")[1]
            if str(imask).lower() == "true":
                continue
            acc["images"] += 1
            kind = classify_cs(doc, ref)
            acc["spaces"].append(kind)
            if kind == "other":
                acc["unknown"] = True
                acc["uses"]["other"] += 1
        elif sub == "Form":
            acc["forms"] += 1
            if ref in active:
                acc["unknown"] = True
                acc["uses"]["other"] += 1
                continue
            try:
                stream = doc.xref_stream(ref)
            except Exception:
                stream = None
            if not stream:
                acc["unknown"] = True
                acc["uses"]["other"] += 1
                continue
            active.add(ref)
            audit_stream(doc, ref, stream, active, acc)
            active.discard(ref)
        else:
            acc["unknown"] = True
            acc["uses"]["other"] += 1


def pdf_colors(doc, page):
    acc = {"uses": {"gray": 0, "rgb": 0, "cmyk": 0, "other": 0}, "spaces": [],
           "unknown": False, "reasons": [], "forms": 0, "images": 0}
    try:
        parts = []
        for x in (page.get_contents() or []):
            d = doc.xref_stream(x)
            if d is None:
                acc["unknown"] = True
                acc["reasons"].append("页面内容流无法读取")
                return acc
            parts.append(d)
        audit_stream(doc, page.xref, b"\n".join(parts), set(), acc)
    except Exception as exc:
        acc["unknown"] = True
        acc["reasons"].append(f"页面颜色审计异常: {type(exc).__name__}: {exc}")
    return acc


def pdf_stream_filters(doc):
    entries = []
    for x in range(1, doc.xref_length()):
        try:
            raw = doc.xref_stream_raw(x)
        except Exception:
            continue
        if raw is None or len(raw) == 0:
            continue
        typ, val = xkey(doc, x, "Filter")
        if typ == "null" or not val:
            entries.append((x, []))
        else:
            names = re.findall(r"/([A-Za-z0-9]+)", val)
            entries.append((x, names if names else None))
    return entries


def pdf_facts(doc, page):
    spans, lines, blocks, extracted, text_error = [], [], [], "", None
    try:
        extracted = page.get_text("text")
    except Exception as exc:
        text_error = f"{type(exc).__name__}: {exc}"
    try:
        for b in page.get_text("dict").get("blocks", []):
            if b.get("type") == 0:
                bt = []
                for line in b.get("lines", []):
                    lt = []
                    for sp in line.get("spans", []):
                        if sp.get("text", "").strip():
                            spans.append({"text": sp.get("text", ""), "font": str(sp.get("font", ""))})
                            lt.append(sp.get("text", ""))
                    if lt:
                        lines.append("".join(lt))
                        bt.append("".join(lt))
                if bt:
                    blocks.append("".join(bt))
    except Exception as exc:
        if text_error is None:
            text_error = f"{type(exc).__name__}: {exc}"
        spans, lines, blocks, extracted = [], [], [], ""
    drawings, draw_error = [], False
    try:
        drawings = page.get_drawings()
    except Exception:
        draw_error = True
    widths = []
    for d in drawings:
        if "s" in str(d.get("type", "")):
            try:
                widths.append(float(d["width"]))
            except Exception:
                draw_error = True
    painted = sum(1 for d in drawings if any(k in str(d.get("type", "")) for k in ("s", "f")))
    imgs, img_info, geom_ok = [], [], True
    gap_reasons = []
    page_area = max(1.0, page.rect.width * page.rect.height)
    fraction = 0.0
    rotation = int(getattr(page, "rotation", 0) or 0) % 360
    try:
        imgs = page.get_images(full=True)
    except Exception as exc:
        imgs, geom_ok = [], False
        gap_reasons.append(f"内嵌图像枚举失败: {type(exc).__name__}: {exc}")
    if rotation and imgs:
        geom_ok = False
        gap_reasons.append(f"页面旋转 {rotation} 度，内嵌图像显示矩形与未旋转源图不能直接比较")
    expected_rects = 0
    for e in imgs:
        xref, smask, pw, ph = e[0], e[1], e[2], e[3]
        cs = e[5] if len(e) > 5 else ""
        try:
            rects = page.get_image_rects(xref)
        except Exception as exc:
            rects = []
            geom_ok = False
            gap_reasons.append(f"图像 xref {xref} 显示矩形解析失败: {type(exc).__name__}: {exc}")
        expected_rects += len(rects)
        if not rects:
            geom_ok = False
            gap_reasons.append(f"图像 xref {xref} 未解析到显示矩形")
            continue
        for r in rects:
            if r.width <= 0 or r.height <= 0:
                geom_ok = False
                gap_reasons.append(f"图像 xref {xref} 显示矩形非正")
                continue
            dx, dy = pw / (r.width / 72.0), ph / (r.height / 72.0)
            img_info.append({"xref": xref, "pixels": [pw, ph], "display_pt": [r.width, r.height],
                             "frame": IMAGE_FRAME + " over page.rect",
                             "rect_frac": [(r.x0 - page.rect.x0) / page.rect.width,
                                           (page.rect.y1 - r.y1) / page.rect.height,
                                           (r.x1 - page.rect.x0) / page.rect.width,
                                           (page.rect.y1 - r.y0) / page.rect.height],
                             "effective_dpi": [dx, dy], "colorspace": str(cs), "smask": bool(smask)})
            fraction += r.width * r.height / page_area
    if len(img_info) != expected_rects:
        geom_ok = False
        gap_reasons.append(f"图像显示实例计数不一致: 解析到 {expected_rects} 个矩形，记录 {len(img_info)} 个")
    if imgs and not img_info:
        geom_ok = False
        gap_reasons.append("原始图像非空但未得到任何有效显示矩形")
    image_gap = "; ".join(dict.fromkeys(gap_reasons)) or None
    if image_gap:
        geom_ok = False
    return {"spans": spans, "text_levels": [spans, lines, blocks], "extracted": extracted,
            "text_error": text_error, "drawings": drawings, "draw_error": draw_error,
            "widths": widths, "painted": painted, "images": img_info,
            "image_count": len(img_info), "image_fraction": min(1.0, fraction),
            "image_geom_ok": geom_ok, "image_gap": image_gap, "image_frame": IMAGE_FRAME + " over page.rect",
            "page_rotation": rotation, "has_smask": any(e[1] for e in imgs), "raw_images": imgs}


def extraction_state(facts):
    if facts.get("text_error"):
        return "error"
    levels = facts.get("text_levels") or []
    if any(lv for lv in levels):
        return "measured"
    if (facts.get("extracted") or "").strip():
        return "no_usable_level"
    return "empty"


def occurrence_report(src, facts):
    plain, complex_ = split_texts(src)
    req = Counter(norm_txt(s) for s in plain)
    levels = []
    for lv in facts.get("text_levels", []):
        if lv and isinstance(lv[0], dict):
            levels.append(Counter(norm_txt(x.get("text", "")) for x in lv if norm_txt(x.get("text", ""))))
        else:
            levels.append(Counter(norm_txt(x) for x in lv if norm_txt(x)))
    originals = {}
    for s in plain:
        originals.setdefault(norm_txt(s), s)
    counts, missing = [], []
    for key, need in req.items():
        got, basis = 0, "no_matching_level"
        for idx, lv in enumerate(levels[:3]):
            if lv.get(key, 0):
                got, basis = lv[key], ("span", "line", "block")[idx]
                break
        counts.append({"text": originals.get(key, key), "required_count": need,
                       "measured_count": got, "basis": basis})
        if got < need:
            missing.append(originals.get(key, key))
    return {"plain": plain, "complex": complex_, "counts": counts, "missing": missing}


def text_check(src, facts, method, cid="editable_text", diagnostic=False):
    plain, complex_ = split_texts(src)
    req = {"source_plain_occurrences": len(plain)}
    state = extraction_state(facts)
    if state == "error":
        c = um(cid, req, method, "最终文件文本提取失败: " + str(facts["text_error"]), diagnostic=diagnostic)
    elif state in ("empty", "no_usable_level"):
        why = "最终文件未提取到任何文本" if state == "empty" else "最终文件有文本但缺少可用的 span/line/block 层级"
        c = um(cid, req, method, why, evidence={"extraction_state": state,
                                                "extracted_chars": len(facts.get("extracted") or "")},
               diagnostic=diagnostic)
    else:
        rep = occurrence_report(src, facts)
        c = ck(cid, req, {"counts": rep["counts"], "complex_unmapped": rep["complex"][:20],
                          "extraction_state": state},
               not rep["missing"], method,
               error=None if not rep["missing"] else "最终文件缺少源图纯文本的完整出现次数",
               diagnostic=diagnostic)
    if diagnostic:
        c["id"] = "text_mapping_diagnostic"
    return c


def common_checks(facts, cfg, src, checks, na, prefix, text_method):
    if cfg["line_width_pt"] is not None:
        target = cfg["line_width_pt"]
        if facts["draw_error"]:
            checks.append(um("line_width", {"width_pt": target}, prefix + " paths",
                             "路径有效描边宽度解析不完整"))
        elif not facts["widths"]:
            checks.append(um("line_width", {"width_pt": target}, prefix + " paths",
                             "未发现可读取的有效描边宽度"))
        else:
            if "line_width_pt" in cfg["tol"]:
                tol = cfg["tol"]["line_width_pt"]
                ok = all(abs(x - target) <= tol + 1e-9 for x in facts["widths"])
                criterion = f"within configured tolerance {tol} pt"
            else:
                ok = all(x == target for x in facts["widths"])
                criterion = "exact numeric equality; no tolerance configured"
            checks.append(ck("line_width", {"width_pt": target},
                             {"stroke_count": len(facts["widths"]),
                              "min_width_pt": min(facts["widths"]), "max_width_pt": max(facts["widths"]),
                              "all_equal_required": all(x == target for x in facts["widths"]),
                              "criterion": criterion},
                             ok, prefix + " effective path stroke widths; " + criterion,
                             error=None if ok else "实际有效描边宽度与要求不符"))
    if cfg["dpi_x"] is not None:
        if not facts["images"] and not facts["raw_images"]:
            if facts.get("image_gap") or not facts["image_geom_ok"]:
                checks.append(um("embedded_image_dpi", {"min_dpi": min(cfg["dpi_x"], cfg["dpi_y"])},
                                 prefix + " image display geometry",
                                 facts.get("image_gap") or "内嵌图像枚举或显示几何解析不完整"))
            else:
                na.append({"id": "embedded_image_dpi", "reason": "文件没有内嵌位图"})
        elif not facts["image_geom_ok"] or not facts["images"]:
            checks.append(um("embedded_image_dpi", {"min_dpi": min(cfg["dpi_x"], cfg["dpi_y"])},
                             prefix + " image display geometry",
                             facts.get("image_gap") or "存在无法解析显示几何的内嵌图像"))
        else:
            tol = cfg["tol"].get("image_dpi", 1e-6)
            mind = min(min(x["effective_dpi"]) for x in facts["images"])
            need = min(cfg["dpi_x"], cfg["dpi_y"])
            checks.append(ck("embedded_image_dpi", {"min_dpi": need},
                             {"min_effective_dpi": mind, "images": facts["images"],
                              "image_frame": facts.get("image_frame")},
                             mind >= need - tol - 1e-9, prefix + " image pixels divided by displayed inches"))
    if cfg["vector"] is True:
        if facts["draw_error"]:
            checks.append(um("vector_retention", {"vector": True}, prefix + " vector objects",
                             "页面绘图对象解析失败"))
        else:
            ok, st, meas, why = vector_verdict(
                src.get("inventory"), facts["image_fraction"], facts["image_count"],
                facts["painted"], len(facts["spans"]), facts["image_geom_ok"], facts["images"],
                facts.get("image_gap"))
            meas["all_drawing_objects"] = len(facts["drawings"])
            checks.append(ck("vector_retention", {"vector": True}, meas, ok,
                             prefix + " aggregate painted paths and unique per-image geometry matching",
                             status=st, error=why))
    plain, complex_ = split_texts(src.get("texts", []))
    if cfg["editable_text"] is True:
        if not src.get("texts") or complex_:
            checks.append(um("editable_text", {"editable_text": True}, text_method,
                             "源图无可核对纯文本，或存在 mathtext/反斜杠文本"))
        else:
            checks.append(text_check(src.get("texts", []), facts, text_method, "editable_text"))
    elif plain:
        checks.append(text_check(src.get("texts", []), facts, text_method,
                                 "text_mapping_diagnostic", True))


def estimate_tiff_lw(im, dpi):
    if not dpi:
        return None
    import numpy as np
    from PIL import Image
    rgba = im.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    arr = np.asarray(Image.alpha_composite(bg, rgba).convert("L"), dtype=float)
    widths = []
    for mat in (arr, arr.T):
        h, w = mat.shape
        dark = mat < 200
        for r in np.where(dark.sum(axis=1) > 0.45 * w)[0][:250]:
            cols = np.where(dark[r])[0]
            if cols.size < 0.4 * w:
                continue
            c = int(cols[len(cols) // 2])
            y0, y1 = max(0, int(r) - 10), min(h, int(r) + 11)
            prof = mat[y0:y1, c]
            peak = float(prof.min())
            if peak > 190:
                continue
            idx = int(np.argmin(prof))
            below = prof < ((255.0 + peak) / 2.0)
            l = idx
            while l > 0 and below[l - 1]:
                l -= 1
            rr = idx
            while rr + 1 < len(prof) and below[rr + 1]:
                rr += 1
            widths.append(rr - l + 1)
    if not widths:
        return None
    px = float(np.median(widths))
    return {"width_pt": px * 72.0 / dpi, "pixel_width": px, "samples": len(widths),
            "method": "median dark-profile width across long straight segments; estimation only"}


def measure_tiff(path, cfg, outdir):
    import PIL
    from PIL import Image
    import numpy as np
    checks, na = [], []
    try:
        im = Image.open(path)
        im.load()
    except Exception as exc:
        checks.append(ck("format_and_name", {"file_name": cfg["file_name"], "format": "tiff"},
                         {"decoded_format": None, "file_name": path.name}, False,
                         "Pillow decode", error=str(exc)))
        checks.append(ck("readability", {"decodable": True}, {"loaded": False, "error": str(exc)}, False,
                         "Pillow full load", status="render_failed", error=str(exc)))
        return checks, na, False, None
    fmt = str(im.format or "").upper()
    checks.append(ck("format_and_name", {"file_name": cfg["file_name"], "format": "tiff"},
                     {"decoded_format": fmt, "file_name": path.name},
                     fmt == "TIFF" and path.name == Path(cfg["file_name"]).name,
                     "Pillow decode and actual format"))
    checks.append(ck("readability", {"decodable": True},
                     {"pixel_size": list(im.size), "loaded": True, "renderer": f"Pillow {PIL.__version__}"},
                     True, "Pillow full image load"))
    render_ok = False
    try:
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        Image.alpha_composite(bg, rgba).convert("RGB").save(outdir / "render.png", format="PNG")
        render_ok = True
    except Exception:
        render_ok = False
    tags = getattr(im, "tag_v2", {})
    xr, yr, unit = tags.get(282), tags.get(283), tags.get(296, 2)
    dpi = None
    if xr is not None and yr is not None and unit in (2, 3):
        f = 1.0 if unit == 2 else 2.54
        dpi = (float(xr) * f, float(yr) * f)
    req = (cfg["dpi_x"], cfg["dpi_y"])
    dtol = cfg["tol"].get("dpi", 1e-9)
    if dpi is None:
        checks.append(um("dpi", {"dpi": list(req)}, "TIFF resolution tags", "无法读取分辨率标签"))
        checks.append(um("physical_size", {"width_in": cfg["w_in"], "height_in": cfg["h_in"]},
                         "pixels/DPI", "缺少 DPI，不能求物理尺寸"))
    else:
        checks.append(ck("dpi", {"dpi": list(req)}, {"dpi": list(dpi), "resolution_unit": unit},
                         abs(dpi[0] - req[0]) <= dtol + 1e-9 and abs(dpi[1] - req[1]) <= dtol + 1e-9,
                         "IFD XResolution/YResolution and ResolutionUnit"))
        wpx, hpx = im.size
        tx = math.floor(cfg["w_in"] * req[0] + 0.5)
        ty = math.floor(cfg["h_in"] * req[1] + 0.5)
        meas_in = [wpx / dpi[0], hpx / dpi[1]]
        if "length_in" in cfg["tol"]:
            ok = abs(meas_in[0] - cfg["w_in"]) <= cfg["tol"]["length_in"] and \
                abs(meas_in[1] - cfg["h_in"]) <= cfg["tol"]["length_in"]
            rule = "configured length tolerance"
        else:
            ok, rule = wpx == tx and hpx == ty, "floor(L_in*DPI+0.5)"
        checks.append(ck("physical_size", {"width_in": cfg["w_in"], "height_in": cfg["h_in"],
                                           "target_pixels": [tx, ty], "rule": rule},
                         {"pixels": [wpx, hpx], "measured_in": meas_in}, ok,
                         "integer pixel quantization at actual DPI"))
    mode = {"L": "gray", "1": "gray", "RGB": "rgb", "RGBA": "rgba", "LA": "rgba",
            "CMYK": "cmyk", "P": "indexed"}.get(im.mode, im.mode.lower())
    if cfg["color_mode"]:
        checks.append(ck("color_mode", {"mode": cfg["color_mode"]},
                         {"mode": mode, "channels": len(im.getbands()),
                          "icc_profile": bool(im.info.get("icc_profile"))},
                         mode == cfg["color_mode"], "Pillow decoded mode and channel count"))
    ctag = int(tags.get(259, 1))
    comp = TIFF_COMP.get(ctag, f"tag:{ctag}")
    if cfg["compression"]:
        checks.append(ck("compression", {"compression": cfg["compression"]},
                         {"compression": comp, "tag": ctag}, comp == cfg["compression"],
                         "TIFF Compression tag 259"))
    if cfg["transparency"] in ("required", "forbidden"):
        if "A" in im.getbands():
            a = np.asarray(im.convert("RGBA"))[:, :, 3]
            has, amin = bool(a.min() < 255), int(a.min())
        elif im.mode == "P" and "transparency" in im.info:
            has, amin = True, 0
        else:
            has, amin = False, None
        need = cfg["transparency"] == "required"
        checks.append(ck("transparency", {"transparent": need},
                         {"has_transparency": has, "alpha_min": amin},
                         has == need, "decoded alpha pixels or palette transparency"))
    if cfg["line_width_pt"] is not None:
        est = estimate_tiff_lw(im, dpi[0] if dpi else None)
        if est is None:
            checks.append(um("line_width", {"width_pt": cfg["line_width_pt"]}, "raster line profile",
                             "无法可靠隔离直线段，不能估计线宽"))
        else:
            target = cfg["line_width_pt"]
            if "line_width_pt" in cfg["tol"]:
                tol = cfg["tol"]["line_width_pt"]
                ok = abs(est["width_pt"] - target) <= tol
                criterion = f"within configured tolerance {tol} pt"
            else:
                target_px = target * dpi[0] / 72.0
                q_target = math.floor(target_px + 0.5)
                q_est = math.floor(est["pixel_width"] + 0.5)
                est["target_width_px"] = target_px
                est["quantized_target_pixel_width"] = q_target
                est["quantized_estimated_pixel_width"] = q_est
                ok = q_est == q_target
                criterion = "compare floor(pixel_width+0.5) for target point width and measured profile; no point tolerance"
            est["criterion"] = criterion
            checks.append(ck("line_width", {"width_pt": target}, est, ok,
                             "TIFF raster profile estimate; " + criterion, status="estimated",
                             error=None if ok else "TIFF 线宽像素量化结果与要求不符"))
    size = path.stat().st_size
    if cfg["max_bytes"] is not None or cfg["min_bytes"] is not None:
        ok = (cfg["max_bytes"] is None or size <= cfg["max_bytes"]) and \
            (cfg["min_bytes"] is None or size >= cfg["min_bytes"])
        checks.append(ck("file_size", {"max_bytes": cfg["max_bytes"], "min_bytes": cfg["min_bytes"]},
                         {"bytes": size, "unit": "byte"}, ok, "final file byte count"))
    na.append({"id": "vector_retention", "reason": "TIFF 是栅格容器；配置未要求矢量"})
    na.append({"id": "font_resources", "reason": "TIFF 不携带字体资源；字体外观由最终渲染核对"})
    return checks, na, render_ok, None


def font_kind(t):
    s = str(t or "").lower()
    if "type3" in s:
        return "type3"
    if "type1" in s:
        return "type1"
    if "truetype" in s or "type42" in s:
        return "truetype"
    if "type0" in s:
        return "composite"
    return "other"


def measure_pdf(path, cfg, outdir, src):
    import fitz
    checks, na = [], []
    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        checks.append(ck("format_and_name", {"file_name": cfg["file_name"], "format": "pdf"},
                         {"decoded_format": None, "file_name": path.name}, False,
                         "PyMuPDF PDF parser", error=str(exc)))
        checks.append(ck("readability", {"renderable": True}, {"rendered": False, "error": str(exc)}, False,
                         "PyMuPDF render", status="render_failed", error=str(exc)))
        return checks, na, False, None, "PyMuPDF"
    try:
        if doc.page_count < 1:
            raise RuntimeError("PDF 没有页面")
        if doc.page_count != 1:
            checks.append(um("page_scope", {"single_page": True}, "PDF page count",
                             "本 Skill 仅检查单页图稿；多页不在测量范围"))
        page = doc[0]
        facts = pdf_facts(doc, page)
        version = getattr(fitz, "VersionBind", None)
        renderer = f"PyMuPDF {version}" if version else "PyMuPDF"
        render_ok, render_err = False, None
        try:
            page.get_pixmap(matrix=fitz.Matrix(150 / 72.0, 150 / 72.0), alpha=False).save(str(outdir / "render.png"))
            render_ok = True
        except Exception as exc:
            render_err = str(exc)
        alpha = None
        if render_ok:
            try:
                page.get_pixmap(matrix=fitz.Matrix(150 / 72.0, 150 / 72.0), alpha=True).save(
                    str(outdir / "render_alpha.png"))
                alpha = alpha_stats(outdir / "render_alpha.png")
            except Exception:
                alpha = None
        checks.append(ck("format_and_name", {"file_name": cfg["file_name"], "format": "pdf"},
                         {"decoded_format": "pdf", "file_name": path.name, "pages": doc.page_count},
                         path.name == Path(cfg["file_name"]).name and doc.is_pdf, "PyMuPDF parser"))
        checks.append(ck("readability", {"renderable": True},
                         {"rendered": render_ok, "renderer": renderer, "error": render_err}, render_ok,
                         "PyMuPDF page render at 150 dpi",
                         status="measured" if render_ok else "render_failed", error=render_err))
        uu = 1.0
        try:
            k = doc.xref_get_key(page.xref, "UserUnit")
            if k and k[0] != "null":
                uu = float(k[1])
        except Exception:
            pass
        ew, eh = page.rect.width * uu / 72.0, page.rect.height * uu / 72.0
        tol = cfg["tol"].get("length_in", 1e-9)
        checks.append(ck("physical_size", {"width_in": cfg["w_in"], "height_in": cfg["h_in"]},
                         {"effective_in": [ew, eh], "mediabox": list(page.mediabox),
                          "cropbox": list(page.cropbox), "rotation": page.rotation, "UserUnit": uu},
                         abs(ew - cfg["w_in"]) <= tol + 1e-9 and abs(eh - cfg["h_in"]) <= tol + 1e-9,
                         "effective page box in points / 72 with rotation and UserUnit"))
        if cfg["color_mode"]:
            c = pdf_colors(doc, page)
            if c["unknown"]:
                checks.append(um("color_mode", {"mode": cfg["color_mode"]},
                                 "recursive PDF page and Form XObject content/resource audit",
                                 "; ".join(c.get("reasons", [])[:5]) or "存在未解析的 PDF 颜色对象"))
            else:
                ok, issues = color_verdict(cfg["color_mode"], c["uses"], c["spaces"])
                checks.append(ck("color_mode", {"mode": cfg["color_mode"]},
                                 {"color_uses": c["uses"], "image_colorspaces": c["spaces"],
                                  "forms_scanned": c.get("forms", 0), "images_scanned": c.get("images", 0)},
                                 ok, "recursive PDF page and Form XObject content/resource audit",
                                 error=None if ok else "; ".join(issues)))
        data = b""
        try:
            parts = []
            for x in (page.get_contents() or []):
                d = doc.xref_stream(x)
                if d:
                    parts.append(d)
            data = b"\n".join(parts)
        except Exception:
            pass
        clean = strip_pdf(data)
        gs_unknown = bool(re.search(rb"/[A-Za-z0-9]+\s+gs", clean))
        trans, stat_unknown = [], gs_unknown
        if facts["has_smask"]:
            trans.append("image smask")
        for d in facts["drawings"]:
            try:
                if float(d.get("fill_opacity", 1.0)) < 0.999 or float(d.get("stroke_opacity", 1.0)) < 0.999:
                    trans.append("path opacity")
                    break
            except Exception:
                stat_unknown = True
        if re.search(rb"/(?:ca|CA)\s+0?\.\d", clean):
            trans.append("content alpha operator")
        if b"/SMask" in clean:
            trans.append("content SMask")
        if cfg["transparency"] in ("required", "forbidden"):
            checks.append(transparency_check(cfg, alpha, sorted(set(trans)), stat_unknown,
                                             "final PDF alpha render at 150 dpi plus static object scan",
                                             "PDF 透明度扫描存在未解析 ExtGState 或 alpha 渲染失败"))
        if cfg["compression"]:
            entries = pdf_stream_filters(doc)
            t = cfg["compression"]
            if not entries:
                checks.append(um("compression", {"compression": t}, "all non-empty PDF streams",
                                 "未发现可读取的非空流，无法判断整体压缩"))
            elif any(e[1] is None for e in entries):
                checks.append(um("compression", {"compression": t}, "all non-empty PDF streams",
                                 "存在无法读取 Filter 的流"))
            else:
                if t == "none":
                    bad = [e for e in entries if e[1]]
                    ok = not bad
                else:
                    bad = [e for e in entries if e[1] != ["FlateDecode"]]
                    ok = not bad
                checks.append(ck("compression", {"compression": t},
                                 {"stream_count": len(entries), "nonmatching_streams": len(bad),
                                  "stream_filters": sorted({",".join(e[1]) or "none" for e in entries})},
                                 ok, "Filter of every non-empty stream in the final PDF",
                                 error=None if ok else "存在未按要求整体编码或解压的流"))
        fonts = []
        for e in page.get_fonts(full=True):
            xref, ftype, base = e[0], e[2], e[3]
            try:
                info = doc.extract_font(xref)
                buf = info[3] if info else None
            except Exception:
                buf = None
            kind = font_kind(ftype)
            fonts.append({"name": str(base), "type": str(ftype), "kind": kind,
                          "embedded": bool(buf) or kind == "type3"})
        if cfg["fonts"] or cfg["font_embedding"] is not None or cfg["font_type"]:
            issues = []
            for reqf in cfg["fonts"]:
                if not generic(reqf) and not any(font_match(reqf, f["name"]) for f in fonts):
                    issues.append("未发现要求字体族: " + reqf)
            if cfg["font_embedding"] is True and (not fonts or not all(f["embedded"] for f in fonts)):
                issues.append("存在未嵌入字体或未发现字体")
            if cfg["font_embedding"] is False and any(f["embedded"] for f in fonts):
                issues.append("检测到不应存在的嵌入字体")
            if cfg["font_type"] and (not fonts or any(f["kind"] != cfg["font_type"] for f in fonts)):
                issues.append("字体类型不全为要求类型: " + cfg["font_type"])
            checks.append(ck("fonts", {"families": cfg["fonts"], "embedding": cfg["font_embedding"],
                                       "type": cfg["font_type"]}, {"fonts": fonts}, not issues,
                             "PDF page font resources, per-font type and extract_font program presence",
                             error=None if not issues else "; ".join(issues)))
        common_checks(facts, cfg, src, checks, na, "PDF", "PyMuPDF text extraction")
        size = path.stat().st_size
        if cfg["max_bytes"] is not None or cfg["min_bytes"] is not None:
            ok = (cfg["max_bytes"] is None or size <= cfg["max_bytes"]) and \
                (cfg["min_bytes"] is None or size >= cfg["min_bytes"])
            checks.append(ck("file_size", {"max_bytes": cfg["max_bytes"], "min_bytes": cfg["min_bytes"]},
                             {"bytes": size, "unit": "byte"}, ok, "final file byte count"))
        na.append({"id": "page_dpi", "reason": "矢量页面没有单一固有 DPI；内嵌位图另测有效 DPI"})
        return checks, na, render_ok, (None if facts["text_error"] else facts["extracted"]), renderer
    finally:
        doc.close()


def ps_strip(text):
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "%":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c == "(":
            d, i = 1, i + 1
            while i < n and d:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "(":
                    d += 1
                elif text[i] == ")":
                    d -= 1
                i += 1
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def ps_page(code):
    start = 0
    for marker in ("%%EndProlog", "%%Page:"):
        idx = code.find(marker)
        if idx >= 0:
            start = max(start, idx)
    body = code[start:]
    end = body.find("%%Trailer")
    return body[:end] if end >= 0 else body


def ps_fonts(code):
    clean = ps_strip(code)
    scopes, stack = [], []
    for m in re.finditer(r"<<|>>", clean):
        if m.group() == "<<":
            stack.append(m.start())
        elif stack:
            s = stack.pop()
            scopes.append((s, m.end()))
    stack = []
    for m in re.finditer(r"(?<![A-Za-z0-9_])(begin|end)(?![A-Za-z0-9_])", clean):
        if m.group(1) == "begin":
            stack.append(m.start())
        elif stack:
            s = stack.pop()
            scopes.append((s, m.end()))
    out = []
    for m in re.finditer(r"/FontName\s*/([^\s/<>\[\]()]+)", clean):
        pos = m.start()
        cands = [iv for iv in scopes if iv[0] <= pos < iv[1]]
        if not cands:
            out.append({"name": m.group(1), "type": None, "kind": None, "embedded": False,
                        "embedding_evidence": [], "incomplete": True})
            continue
        with_type = [iv for iv in cands if re.search(r"/FontType\s+\d+", clean[iv[0]:iv[1]])]
        if with_type:
            s, e = min(with_type, key=lambda iv: iv[1] - iv[0])
        else:
            s, e = min(cands, key=lambda iv: iv[1] - iv[0])
        block = clean[s:e]
        ft = re.search(r"/FontType\s+(\d+)", block)
        typ = int(ft.group(1)) if ft else None
        evidence = []
        if re.search(r"/FontFile[23]?\b", block):
            evidence.append("FontFile")
        if typ == 42 and re.search(r"/sfnts\b", block):
            evidence.append("sfnts")
        if typ == 3 and re.search(r"/CharProcs\b", block):
            evidence.append("CharProcs")
        embedded = typ == 3 or any(x in ("FontFile", "sfnts") for x in evidence)
        out.append({"name": m.group(1), "type": typ,
                    "kind": {1: "type1", 3: "type3", 42: "truetype"}.get(typ, "other" if typ else None),
                    "embedded": bool(embedded), "embedding_evidence": evidence,
                    "incomplete": typ is None})
    return out


def eps_color(body):
    uses = {"gray": 0, "rgb": 0, "cmyk": 0, "other": 0}
    unknown = False
    uses["gray"] += len(re.findall(r"\bsetgray\b", body))
    uses["rgb"] += len(re.findall(r"\bsetrgbcolor\b", body))
    uses["cmyk"] += len(re.findall(r"\bsetcmykcolor\b", body))
    if re.search(r"\b(setcolorspace|setcolor|setpattern|setcolorname|shfill|colorimage|image|imagemask)\b", body):
        unknown = True
        uses["other"] += 1
    return uses, unknown


def run_gs(args, timeout=90):
    gs = shutil.which("gs") or shutil.which("gswin64c") or shutil.which("gswin32c")
    if not gs:
        return None, "未找到 Ghostscript"
    try:
        p = subprocess.run([gs] + args, capture_output=True, text=True, timeout=timeout)
        return p, None
    except Exception as exc:
        return None, str(exc)


def measure_eps(path, cfg, outdir, src):
    import fitz
    checks, na = [], []
    raw = path.read_bytes()
    code = raw.decode("latin-1", errors="replace")
    header = "%!PS-Adobe" in code[:512] and "EPSF" in code[:1024]
    checks.append(ck("format_and_name", {"file_name": cfg["file_name"], "format": "eps"},
                     {"decoded_format": "eps" if header else "unknown", "file_name": path.name},
                     header and path.name == Path(cfg["file_name"]).name,
                     "EPSF header and DSC structure"))
    hres = re.search(r"%%HiResBoundingBox:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", code)
    intbox = re.search(r"%%BoundingBox:\s*(-?\d+)\s*(-?\d+)\s*(-?\d+)\s*(-?\d+)", code)
    req_size = {"width_in": cfg["w_in"], "height_in": cfg["h_in"],
                "length_tolerance_in": cfg["tol"].get("length_in")}
    if hres:
        x0, y0, x1, y1 = map(float, hres.groups())
        ew, eh = (x1 - x0) / 72.0, (y1 - y0) / 72.0
        baseline = {"effective_in": [ew, eh], "bbox": [x0, y0, x1, y1], "bbox_source": "HiResBoundingBox"}
        if "length_in" in cfg["tol"]:
            tol = cfg["tol"]["length_in"]
            ok = abs(ew - cfg["w_in"]) <= tol and abs(eh - cfg["h_in"]) <= tol
            rule = f"within configured length tolerance {tol} in"
        else:
            ok = ew == cfg["w_in"] and eh == cfg["h_in"]
            rule = "exact numeric equality; no length tolerance configured"
        baseline["criterion"] = rule
        checks.append(ck("physical_size", req_size, baseline, ok,
                         "DSC HiResBoundingBox / 72; " + rule))
    elif intbox:
        x0, y0, x1, y1 = map(int, intbox.groups())
        ew, eh = (x1 - x0) / 72.0, (y1 - y0) / 72.0
        baseline = {"bbox": [x0, y0, x1, y1], "bbox_source": "BoundingBox"}
        if "length_in" in cfg["tol"]:
            tol = cfg["tol"]["length_in"]
            meas = dict(baseline, effective_in=[ew, eh],
                        criterion=f"within configured length tolerance {tol} in")
            checks.append(ck("physical_size", req_size, meas,
                             abs(ew - cfg["w_in"]) <= tol and abs(eh - cfg["h_in"]) <= tol,
                             "DSC integer BoundingBox / 72; configured length tolerance"))
        else:
            checks.append(um(
                "physical_size", req_size, "DSC integer BoundingBox / 72",
                "仅存在整数 BoundingBox 且未配置长度容差；1/72 in 量化精度不足以严格判定",
                evidence=dict(baseline, effective_in=[ew, eh])))
    else:
        checks.append(um("physical_size", req_size, "DSC BoundingBox",
                         "未发现 HiResBoundingBox 或整数 BoundingBox"))
    gs = shutil.which("gs") or shutil.which("gswin64c") or shutil.which("gswin32c")
    renderer, render_ok, rerr, alpha = "Ghostscript", False, None, None
    if gs:
        try:
            v = subprocess.run([gs, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
            renderer = f"Ghostscript {v}"
        except Exception:
            pass
        p, err = run_gs(["-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop", "-sDEVICE=png16m", "-r150",
                         f"-sOutputFile={outdir / 'render.png'}", str(path)])
        render_ok = bool(p and p.returncode == 0 and (outdir / "render.png").exists())
        if not render_ok:
            rerr = err or (p.stderr or p.stdout if p else "Ghostscript render failed").strip()[-500:]
        if render_ok:
            p2, _ = run_gs(["-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop", "-sDEVICE=pngalpha", "-r150",
                            f"-sOutputFile={outdir / 'render_alpha.png'}", str(path)])
            if p2 and p2.returncode == 0 and (outdir / "render_alpha.png").exists():
                alpha = alpha_stats(outdir / "render_alpha.png")
    else:
        rerr = "未找到 Ghostscript"
    checks.append(ck("readability", {"renderable": True},
                     {"rendered": render_ok, "renderer": renderer, "error": rerr},
                     render_ok, "EPS parse plus Ghostscript PNG render",
                     status="measured" if render_ok else "render_failed", error=rerr))
    body = ps_strip(ps_page(code))
    filters = re.findall(r"/([A-Za-z0-9]*Decode)\s+filter\b", body)
    if re.search(r"\bfilter\b", body) and not filters:
        filters.append("unknown")
    comp = [f for f in filters if f.lower() not in ("ascii85decode", "asciihexdecode")]
    if cfg["color_mode"]:
        uses, cunknown = eps_color(body)
        if cunknown:
            checks.append(um("color_mode", {"mode": cfg["color_mode"]},
                             "final EPS page body color operators",
                             "EPS 页面存在命名颜色空间、图案或图像颜色算子"))
        else:
            ok, issues = color_verdict(cfg["color_mode"], uses, [])
            checks.append(ck("color_mode", {"mode": cfg["color_mode"]},
                             {"path_color_uses": uses}, ok,
                             "final EPS page body setgray/setrgbcolor/setcmykcolor operators",
                             error=None if ok else "; ".join(issues)))
    if cfg["transparency"] in ("required", "forbidden"):
        alpha_ops = sorted(set(re.findall(
            r"\b(setopacityalpha|setshapealpha|setalpha|begintransparencygroup|setblendmode)\b", body)))
        checks.append(transparency_check(
            cfg, alpha, alpha_ops, bool(comp),
            "final EPS Ghostscript pngalpha render at 150 dpi plus page-body transparency scan",
            "EPS alpha 渲染失败或压缩流遮挡页面扫描"))
    if cfg["compression"]:
        t = cfg["compression"]
        ok = (not comp) if t == "none" else False
        checks.append(ck("compression", {"compression": t},
                         {"page_body_filters": filters, "compressed_filters": sorted(set(comp))}, ok,
                         "final EPS page body filter operators after removing comments and strings",
                         error=None if ok else "未发现与要求一致的 EPS 流编码"))
    fonts = ps_fonts(code)
    if cfg["fonts"] or cfg["font_embedding"] is not None or cfg["font_type"]:
        issues, incomplete = [], any(f.get("incomplete") for f in fonts)
        for reqf in cfg["fonts"]:
            if not generic(reqf) and not any(font_match(reqf, f["name"]) for f in fonts):
                issues.append("未发现要求字体族: " + reqf)
        if cfg["font_embedding"] is True:
            if not fonts:
                issues.append("未发现字体资源")
            elif any(f.get("incomplete") for f in fonts):
                incomplete = True
            elif not all(f["embedded"] for f in fonts):
                issues.append("存在未嵌入字体或未发现嵌入字体程序")
        if cfg["font_embedding"] is False:
            if any(f["embedded"] for f in fonts):
                issues.append("检测到不应存在的嵌入字体")
            if any(f.get("incomplete") for f in fonts):
                incomplete = True
        if cfg["font_type"]:
            if not fonts:
                issues.append("未发现字体资源")
            elif any(f.get("incomplete") for f in fonts):
                incomplete = True
            elif any(f["kind"] != cfg["font_type"] for f in fonts):
                issues.append("字体类型不全为要求类型: " + cfg["font_type"])
        req = {"families": cfg["fonts"], "embedding": cfg["font_embedding"], "type": cfg["font_type"]}
        method = "final EPS font dictionaries: FontType, FontFile/FontFile2/FontFile3, sfnts and Type 3 resources"
        if issues:
            checks.append(ck("fonts", req, {"font_resources": fonts}, False, method,
                             error="; ".join(issues)))
        elif incomplete:
            checks.append(um("fonts", req, method,
                             "存在无法确认 FontType 或嵌入证据的字体字典",
                             evidence={"font_resources": fonts}))
        else:
            checks.append(ck("fonts", req, {"font_resources": fonts}, True, method))
    extracted, facts, text_failed = "", None, False
    tmp_pdf = Path(outdir) / ".eps-interpreted.pdf"
    if render_ok and gs:
        p, _ = run_gs(["-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop", "-sDEVICE=pdfwrite",
                       "-o", str(tmp_pdf), str(path)])
        if p and p.returncode == 0 and tmp_pdf.exists():
            try:
                doc = fitz.open(str(tmp_pdf))
                if doc.page_count:
                    facts = pdf_facts(doc, doc[0])
                    eps_has_image = bool(re.search(
                        r"(?<![/A-Za-z0-9_])(image|imagemask|colorimage)(?![/A-Za-z0-9_])", body))
                    if eps_has_image and not facts.get("raw_images"):
                        msg = "EPS 页面正文存在图像算子，但解释结果未枚举到原始图像"
                        facts["image_gap"] = "; ".join(x for x in (facts.get("image_gap"), msg) if x)
                        facts["image_geom_ok"] = False
                    if eps_has_image and not facts.get("images"):
                        msg = "EPS 页面正文存在图像算子，但解释结果未得到有效显示几何"
                        if msg not in (facts.get("image_gap") or ""):
                            facts["image_gap"] = "; ".join(x for x in (facts.get("image_gap"), msg) if x)
                        facts["image_geom_ok"] = False
                    text_failed = bool(facts.get("text_error"))
                    if not text_failed and not (facts.get("extracted") or "").strip():
                        p3, _ = run_gs(["-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dEPSCrop", "-sDEVICE=txtwrite",
                                        f"-sOutputFile={outdir / 'eps_text.txt'}", str(path)])
                        if p3 and p3.returncode == 0 and (outdir / "eps_text.txt").exists():
                            txt = (outdir / "eps_text.txt").read_text(encoding="utf-8", errors="replace")
                            facts["text_levels"] = [txt.splitlines()]
                            facts["extracted"] = txt
                    common_checks(facts, cfg, src, checks, na, "Ghostscript EPS interpretation",
                                  "Ghostscript EPS text extraction")
                    if not text_failed:
                        extracted = facts["extracted"]
                doc.close()
            except Exception as exc:
                checks.append(um("eps_interpretation", {"interpretable": True},
                                 "Ghostscript pdfwrite interpretation of final EPS", str(exc)))
        else:
            checks.append(um("eps_interpretation", {"interpretable": True},
                             "Ghostscript pdfwrite interpretation of final EPS",
                             "Ghostscript 未能将最终 EPS 解释为可用的几何证据"))
    tmp_pdf.unlink(missing_ok=True)
    size = path.stat().st_size
    if cfg["max_bytes"] is not None or cfg["min_bytes"] is not None:
        ok = (cfg["max_bytes"] is None or size <= cfg["max_bytes"]) and \
            (cfg["min_bytes"] is None or size >= cfg["min_bytes"])
        checks.append(ck("file_size", {"max_bytes": cfg["max_bytes"], "min_bytes": cfg["min_bytes"]},
                         {"bytes": size, "unit": "byte"}, ok, "final file byte count"))
    na.append({"id": "page_dpi", "reason": "矢量页面没有单一固有 DPI；内嵌位图另测有效 DPI"})
    return checks, na, render_ok, (None if text_failed else extracted), renderer


def render_metrics(outdir, renderer, render_ok, src, extracted):
    req = {"render_readable": True, "review_items": list(VISUAL)}
    rp = Path(outdir) / "render.png"
    if not render_ok or not rp.exists():
        return ck("visual_integrity", req, {"render_path": None, "renderer": renderer}, False,
                  "final-file rasterization and structured visual inspection",
                  status="render_failed", error="最终文件未能渲染")
    import numpy as np
    from PIL import Image
    try:
        im = Image.open(rp).convert("RGB")
        arr = np.asarray(im)
        gray = arr.mean(axis=2)
        mask = gray < 220
        edge = np.concatenate([mask[0, :], mask[-1, :], mask[:, 0], mask[:, -1]])
        metrics = {"render_size": [im.width, im.height], "renderer": renderer,
                   "edge_ink_fraction": float(edge.mean()) if edge.size else None,
                   "source_text_count": len(src.get("texts", [])), "missing_source_text_sample": []}
        refp = Path(outdir) / "reference.png"
        if refp.exists():
            ref = Image.open(refp).convert("RGB")
            if ref.size != im.size:
                ref = ref.resize(im.size, Image.Resampling.LANCZOS)
            metrics["diff_vs_reference_mean_abs"] = float(
                np.abs(arr.astype(float) - np.asarray(ref).astype(float)).mean() / 255.0)
        if extracted and extracted.strip():
            facts = {"text_levels": [extracted.splitlines()], "extracted": extracted, "text_error": None}
            rep = occurrence_report(src.get("texts", []), facts)
            metrics["missing_source_text_sample"] = rep["missing"][:20]
    except Exception as exc:
        return ck("visual_integrity", req, {"renderer": renderer, "error": str(exc)}, False,
                  "final-file rasterization and structured visual inspection",
                  status="render_failed", error="渲染图读取失败: " + str(exc))
    return ck("visual_integrity", req, metrics, False,
              "actual final-file render plus structured visual review; pixel metrics are diagnostic only",
              status="visual_review_pending",
              evidence={"render": "render.png", "render_sha256": sha(rp),
                        "source_texts": [x["text"] for x in src.get("texts", [])][:50]})


def expected_ids(cfg, src=None):
    ids = ["format_and_name", "readability", "physical_size", "visual_integrity"]
    if cfg["color_mode"]:
        ids.append("color_mode")
    if cfg["compression"]:
        ids.append("compression")
    if cfg["transparency"] in ("required", "forbidden"):
        ids.append("transparency")
    if cfg["line_width_pt"] is not None:
        ids.append("line_width")
    if cfg["vector"] is True:
        ids.append("vector_retention")
    if cfg["editable_text"] is True and cfg["format"] in ("pdf", "eps"):
        ids.append("editable_text")
    if cfg["format"] in ("pdf", "eps"):
        if cfg["dpi_x"] is not None:
            ids.append("embedded_image_dpi")
        if cfg["fonts"] or cfg["font_embedding"] is not None or cfg["font_type"]:
            ids.append("fonts")
    if cfg["max_bytes"] is not None or cfg["min_bytes"] is not None:
        ids.append("file_size")
    return ids


def required_for(cid, cfg):
    return {
        "format_and_name": {"file_name": cfg["file_name"], "format": cfg["format"]},
        "readability": {"decodable_or_renderable": True},
        "physical_size": {"width_in": cfg["w_in"], "height_in": cfg["h_in"]},
        "color_mode": {"mode": cfg["color_mode"]},
        "compression": {"compression": cfg["compression"]},
        "transparency": {"transparent": cfg["transparency"] == "required"},
        "line_width": {"width_pt": cfg["line_width_pt"]},
        "vector_retention": {"vector": True},
        "editable_text": {"editable_text": True},
        "embedded_image_dpi": {"min_dpi": min(cfg["dpi_x"], cfg["dpi_y"]) if cfg["dpi_x"] else None},
        "fonts": {"families": cfg["fonts"], "embedding": cfg["font_embedding"], "type": cfg["font_type"]},
        "file_size": {"max_bytes": cfg["max_bytes"], "min_bytes": cfg["min_bytes"]},
        "visual_integrity": {"render_readable": True, "review_items": list(VISUAL)},
    }.get(cid, {})


def ensure_required(report, cfg, src, reason):
    have = {c.get("id") for c in report["checks"]} | {x.get("id") for x in report["not_applicable"]}
    for cid in expected_ids(cfg, src):
        if cid not in have:
            report["checks"].append(um(cid, required_for(cid, cfg),
                                       "format measurement dispatch", reason))


def blocking(outdir, cfg, msg):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    report = {"schema": "artwork-preflight/1",
              "artifact": {"file_name": cfg.get("file_name") if cfg else None, "sha256": None, "size_bytes": None},
              "checks": [], "not_applicable": [], "errors": [str(msg)], "all_pass": False}
    if cfg:
        for cid in expected_ids(cfg, None):
            report["checks"].append(um(cid, required_for(cid, cfg), "not executed",
                                       "配置已知但构建或导出失败，未执行实测"))
    write_json(out / "preflight.json", report)
    write_result(out, report)


def parse_checklist(v):
    p = Path(str(v))
    try:
        data = json.loads(p.read_text(encoding="utf-8") if p.is_file() else str(v))
    except Exception as exc:
        raise RuntimeError(f"无法读取视觉复核清单 JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise RuntimeError("视觉复核清单必须包含 items 对象")
    out = {}
    for k in VISUAL:
        if k not in data["items"]:
            raise RuntimeError(f"视觉复核缺少逐项记录: {k}")
        it = data["items"][k]
        if not isinstance(it, dict) or it.get("status") not in ("ok", "not_present", "issue"):
            raise RuntimeError(f"视觉复核项 {k} 的 status 必须是 ok/not_present/issue")
        if it.get("status") == "issue":
            raise RuntimeError(f"视觉复核项 {k} 标记为 issue，不能确认")
        out[k] = {"status": it["status"], "note": str(it.get("note", ""))}
    return {"items": out, "note": str(data.get("note", ""))}


def run_export(cfg, script, outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    target = outdir / cfg["file_name"]
    target.parent.mkdir(parents=True, exist_ok=True)
    for s in (target, outdir / "render.png", outdir / "render_alpha.png", outdir / "reference.png",
              outdir / "eps_text.txt", outdir / ".eps-interpreted.pdf"):
        try:
            Path(s).unlink(missing_ok=True)
        except Exception:
            pass
    import matplotlib
    tmp, warns, src = build_export(cfg, script, outdir)
    os.replace(tmp, target)
    h0, s0 = sha(target), target.stat().st_size
    checks, na, errors = [], [], []
    renderer, render_ok, extracted = "unknown", False, None
    try:
        if cfg["format"] == "tiff":
            checks, na, render_ok, extracted = measure_tiff(target, cfg, outdir)
            renderer = "Pillow final TIFF pixels"
        elif cfg["format"] == "pdf":
            checks, na, render_ok, extracted, renderer = measure_pdf(target, cfg, outdir, src)
        else:
            checks, na, render_ok, extracted, renderer = measure_eps(target, cfg, outdir, src)
    except Exception as exc:
        msg = f"实测流程异常: {type(exc).__name__}: {exc}"
        checks.append(um("measurement_pipeline", {"measurement_completed": True},
                         "format measurement dispatch", msg))
        errors.append(msg)
    checks.append(render_metrics(outdir, renderer, render_ok, src, extracted))
    glyph = [w for w in warns if "glyph" in w.lower() and "missing" in w.lower()]
    if glyph:
        checks.append(ck("glyph_warnings", {"no_missing_glyphs": True}, {"warnings": glyph}, False,
                         "matplotlib export warning capture", error="导出时出现缺字告警"))
    h1, s1 = sha(target), target.stat().st_size
    if h1 != h0 or s1 != s0:
        checks.append(ck("artifact_stability", {"unchanged_during_checks": True},
                         {"hash_before": h0, "hash_after": h1,
                          "size_before": s0, "size_after": s1}, False,
                         "SHA-256 and byte count before and after checks",
                         error="最终文件在检查期间发生变化"))
        errors.append("最终文件在检查期间发生变化，报告失效")
    report = {"schema": "artwork-preflight/1",
              "artifact": {"file_name": cfg["file_name"], "sha256": h1, "size_bytes": s1},
              "context": {"format": cfg["format"], "backend": matplotlib.get_backend(),
                          "matplotlib_version": matplotlib.__version__, "export_warnings": warns,
                          "source_texts": src.get("texts", []),
                          "source_inventory": src.get("inventory", {})},
              "checks": checks, "not_applicable": na, "errors": errors, "all_pass": False}
    ensure_required(report, cfg, src, "格式检查因渲染失败、解释失败或解析异常未执行；该项未测量")
    recompute(report)
    write_json(outdir / "preflight.json", report)
    write_result(outdir, report)
    return 0 if report["all_pass"] else 2


def review_export(outdir, confirm, reject):
    out = Path(outdir)
    rp = out / "preflight.json"
    if not rp.exists():
        raise RuntimeError("找不到 preflight.json")
    report = json.loads(rp.read_text(encoding="utf-8"))
    art = report.get("artifact", {})
    rel = Path(str(art.get("file_name", "")))
    if not str(rel) or rel.is_absolute() or ".." in rel.parts:
        raise RuntimeError("报告中的文件名不安全")
    target = out / rel
    if not target.is_file() or sha(target) != art.get("sha256"):
        raise RuntimeError("最终文件不存在或 SHA-256 与报告不一致")
    if target.stat().st_size != art.get("size_bytes"):
        raise RuntimeError("最终文件字节数与报告不一致")
    chk = next((c for c in report.get("checks", []) if c.get("id") == "visual_integrity"), None)
    if chk is None or chk.get("status") != "visual_review_pending":
        raise RuntimeError("视觉检查不是待复核状态，旧证据不能再次确认")
    read = next((c for c in report.get("checks", []) if c.get("id") == "readability"), None)
    if read is None or read.get("pass") is not True:
        raise RuntimeError("最终文件未能渲染，不能确认视觉完整性")
    ev = chk.get("evidence") or {}
    rpng = out / "render.png"
    if not rpng.is_file() or sha(rpng) != ev.get("render_sha256"):
        raise RuntimeError("render.png 不存在或哈希与报告不一致")
    if confirm is not None and reject is None:
        checklist = parse_checklist(confirm)
        chk["pass"], chk["status"], chk["error"] = True, "visual_review_confirmed", None
    elif reject is not None and confirm is None and str(reject).strip():
        checklist = None
        chk["pass"], chk["status"], chk["error"] = False, "visual_review_failed", str(reject)
        report.setdefault("errors", []).append("visual review failed: " + str(reject))
    else:
        raise RuntimeError("复核必须且只能给出确认清单或拒绝原因")
    chk.setdefault("measured", {})["review"] = {
        "time_utc": datetime.now(timezone.utc).isoformat(), "checklist": checklist,
        "note": checklist.get("note") if checklist else str(reject),
        "artifact_sha256_rechecked": art.get("sha256"),
        "render_sha256_rechecked": ev.get("render_sha256")}
    recompute(report)
    write_json(rp, report)
    write_result(out, report)
    return 0 if report["all_pass"] else 2


def main(argv=None):
    p = argparse.ArgumentParser(description="Export and inspect a Matplotlib artwork")
    p.add_argument("config", nargs="?")
    p.add_argument("script", nargs="?")
    p.add_argument("outdir", nargs="?")
    p.add_argument("--review", metavar="OUTDIR")
    p.add_argument("--confirm-visual", metavar="CHECKLIST_JSON")
    p.add_argument("--reject-visual", metavar="REASON")
    a = p.parse_args(argv)
    if a.review:
        if (a.confirm_visual is None) == (a.reject_visual is None):
            p.error("复核必须且只能给出 --confirm-visual 或 --reject-visual")
        try:
            return review_export(a.review, a.confirm_visual, a.reject_visual)
        except Exception as exc:
            print(f"复核失败: {exc}", file=sys.stderr)
            return 1
    if not (a.config and a.script and a.outdir):
        p.error("需要 config、script、outdir 三个位置参数")
    cfg = None
    try:
        cfg = load_config(a.config)
        return run_export(cfg, a.script, Path(a.outdir))
    except Exception as exc:
        try:
            blocking(a.outdir, cfg, exc)
        except Exception:
            pass
        print(f"导出失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
