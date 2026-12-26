#!/usr/bin/env python3
"""Export a matplotlib Figure to TIFF/PDF/EPS and measure the real output."""
from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from pathlib import Path as FsPath

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends import backend_pdf, backend_ps
from matplotlib.collections import Collection
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.image import AxesImage
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.spines import Spine
from matplotlib.text import Text
from matplotlib.transforms import Affine2D
import numpy as np
from PIL import Image
import fitz
from pypdf import PdfReader, PdfWriter, Transformation

Image.MAX_IMAGE_PIXELS = None


def setup_rc() -> None:
    matplotlib.rcParams.update({
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "pdf.use14corefonts": False,
        "ps.useafm": False,
        "text.usetex": False,
        "figure.facecolor": "white",
        "figure.edgecolor": "none",
        "savefig.facecolor": "white",
        "savefig.edgecolor": "none",
        "savefig.transparent": False,
        "mathtext.fontset": "dejavusans",
    })


def load_figure(script_path: str) -> Figure:
    script = FsPath(script_path).resolve()
    old = os.getcwd()
    sys.path.insert(0, str(script.parent))
    os.chdir(script.parent)
    try:
        spec = importlib.util.spec_from_file_location("artwork_under_test", str(script))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {script}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fig = mod.make_figure()
    finally:
        os.chdir(old)
        try:
            sys.path.remove(str(script.parent))
        except ValueError:
            pass
    if not isinstance(fig, Figure):
        raise TypeError("make_figure() must return a matplotlib Figure")
    return fig


def _as_rgba(c):
    if isinstance(c, np.ndarray):
        a = np.asarray(c, dtype=float).ravel()
        if a.size == 4:
            return tuple(float(x) for x in a)
        if a.size == 3:
            return (float(a[0]), float(a[1]), float(a[2]), 1.0)
    return to_rgba(c)


def _eff_alpha(c, alpha=None):
    if isinstance(c, str) and c.lower() == "none":
        return 0.0
    try:
        rgba = _as_rgba(c)
        g = 1.0 if alpha is None else float(alpha)
        return max(0.0, min(1.0, rgba[3] if alpha is None else g))
    except Exception:
        return 1.0


def _flat_color(c, alpha=None):
    if c is None or (isinstance(c, str) and c.lower() == "none"):
        return "none"
    try:
        rgba = _as_rgba(c)
    except Exception:
        try:
            rgba = to_rgba(c)
        except Exception:
            return c
    a = _eff_alpha(rgba, alpha)
    if a <= 1e-12:
        return "none"
    return (rgba[0] * a + 1.0 - a, rgba[1] * a + 1.0 - a,
            rgba[2] * a + 1.0 - a, 1.0)


def _effective_rows(colors, artist_alpha):
    # Patch and Collection resolve artist alpha into their RGBA getters. An
    # explicit artist alpha overrides the colour alpha; it NEVER multiplies
    # that channel again. Preserve transparent "none" and masked entries.
    rows = np.array(colors, dtype=float, copy=True).reshape(-1, 4)
    if rows.size and artist_alpha is not None:
        opacity = np.asarray(artist_alpha, dtype=float).reshape(-1)
        if len(rows) == 1 and len(opacity) > 1:
            rows = np.repeat(rows, len(opacity), axis=0)
        rows[:, 3] = np.where(rows[:, 3] == 0, 0., np.broadcast_to(opacity, (len(rows),)))
    return rows


def _composite_artist(artist):
    coll = isinstance(artist, Collection)
    if coll:
        artist.update_scalarmappable()
    al = artist.get_alpha()
    src = [_effective_rows(getter(), al) for getter in
           (artist.get_facecolor, artist.get_edgecolor)]
    if al is None and not any(np.any((v[:,3]>0) & (v[:,3]<1)) for v in src):
        return
    if coll and artist.get_array() is not None:
        # Freeze evaluated colours before clearing alpha, or the next draw
        # will re-map numeric data and discard the white composites.
        artist.set_array(None)
    try:
        artist.set_alpha(None)
    except ValueError:
        if not coll or np.ndim(al)==0:
            raise
        # Matplotlib 3.11 compares None != array in Artist.set_alpha.
        # Reset only the alpha array first: Collection.set_alpha would also
        # try to match the singleton to the old multi-colour palette.
        from matplotlib.artist import Artist
        Artist._set_alpha_for_array(artist, np.ones(1))
        artist.set_alpha(None)
    for setter, rgba in zip((artist.set_facecolor,artist.set_edgecolor), src):
        if not len(rgba) or not np.any(rgba[:,3]):
            setter("none")
            continue
        values = rgba.copy()
        opacity = rgba[:,3:4]
        values[:,:3] = rgba[:,:3]*opacity + (1.-opacity)
        values[:,3] = 1.
        setter(values if coll else tuple(values[0]))
    if coll:
        artist.update_scalarmappable()
    for getter, rgba in zip((artist.get_facecolor,artist.get_edgecolor), src):
        measured = np.asarray(getter(), dtype=float).reshape(-1, 4)
        if not len(rgba) or not np.any(rgba[:,3]):
            if np.any(measured[:,3]):
                raise ValueError("unexpected paint")
            continue
        reference = 1.-(1.-rgba[:,:3])*rgba[:,3:4]
        if (measured.shape!=rgba.shape or not np.allclose(measured[:,:3],reference,atol=1e-7)
                or not np.allclose(measured[:,3],1.)):
            raise ValueError("white compositing mismatch")


def _clear_image_alpha(im):
    try:
        im.set_alpha(None)
    except ValueError:
        if np.ndim(im.get_alpha()) != 2:
            raise
        # Matplotlib may compare a whole array to None during reset.
        im.set_alpha(np.ones((1, 1)))
        im.set_alpha(None)


def _flatten_image(im: AxesImage) -> None:
    arr = im.get_array()
    al = im.get_alpha()
    if arr is None:
        raise ValueError('missing image')
    if arr.ndim == 2:
        # Freeze the original norm/cmap for this image only, retaining colorbar metadata.
        rgba = im.to_rgba(arr, bytes=False)
    elif arr.ndim == 3 and arr.shape[-1] in (3, 4):
        rgba = np.asarray(arr, dtype=float)
        if np.issubdtype(arr.dtype, np.integer):
            rgba /= 255.
    else:
        raise ValueError('invalid image shape')
    alpha = np.ones(arr.shape[:2], dtype=float)
    if rgba.shape[-1] == 4:
        alpha *= rgba[..., 3]
    if al is not None:
        opacity = np.asarray(al, dtype=float)
        if opacity.ndim and opacity.shape != alpha.shape:
            raise ValueError('invalid opacity shape')
        alpha *= opacity
    if not np.isfinite(alpha).all() or np.any((alpha < 0) | (alpha > 1)):
        raise ValueError('invalid opacity')
    if arr.ndim == 2 and np.all(alpha == 1):
        _clear_image_alpha(im)
        return
    out = 1. - (1. - rgba[..., :3]) * alpha[..., None]
    if not np.isfinite(out).all():
        raise ValueError('invalid image values')
    im.set_data(np.rint(np.clip(out, 0., 1.) * 255.).astype(np.uint8))
    _clear_image_alpha(im)
    if im.get_alpha() is not None or not np.allclose(im.get_array()/255., out, atol=.5/255.):
        raise ValueError('image compositing mismatch')


def _flatten_line(line: Line2D) -> None:
    # Resolve all inherited colours before changing the line or its markers.
    al = line.get_alpha()
    parts = ["color", "markerfacecolor", "markeredgecolor", "markerfacecoloralt"]
    if hasattr(line, "get_gapcolor") and line.get_gapcolor() is not None:
        parts.append("gapcolor")
    src = {k: getattr(line, "get_" + k)() for k in parts}
    rgba = {k: to_rgba(v, al) for k, v in src.items()}
    # Line2D.draw: auto edges use line RGB but inherit non-absent face opacity.
    edge = getattr(line, "_markeredgecolor", None)
    face = src["markerfacecolor"]
    if (isinstance(edge, str) and edge == "auto" and
            not (isinstance(face, str) and face.lower() == "none")):
        rgba["markeredgecolor"] = (*rgba["markeredgecolor"][:3], rgba["markerfacecolor"][3])
    line.set_alpha(None)
    for key, value in rgba.items():
        getattr(line, "set_" + key)(_flat_color(value))
    for key, value in rgba.items():
        actual = to_rgba(getattr(line, "get_" + key)())
        expected = tuple(1. - (1. - v) * value[3] for v in value[:3])
        if value[3] <= 1e-12:
            if actual[3] != 0.:
                raise ValueError("unexpected line paint")
        elif actual[3] != 1. or max(abs(x-y) for x,y in zip(expected,actual)) > 1e-7:
            raise ValueError("line compositing mismatch: " + key)


def flatten_transparency(fig: Figure) -> None:
    fig._composition_errors = []
    fig.patch.set_facecolor("white")
    fig.patch.set_alpha(1.0)
    for a in list(fig.findobj()):
        try:
            if isinstance(a, AxesImage):
                _flatten_image(a)
            elif isinstance(a, Line2D):
                _flatten_line(a)
            elif isinstance(a, (Collection, Patch)):
                _composite_artist(a)
            elif isinstance(a, Text):
                al = a.get_alpha()
                a.set_color(_flat_color(a.get_color(), al))
                a.set_alpha(None)
        except Exception as exc:
            fig._composition_errors.append(type(a).__name__+":"+type(exc).__name__)


def _collect_baseline(fig: Figure) -> dict:
    # Record actual draw calls rather than inspecting inactive ticks, hidden axes
    # or the TeX-like source of a math label. Keep the test canvas small.
    from matplotlib.backends.backend_agg import RendererAgg
    from matplotlib.mathtext import MathTextParser
    math_parser = MathTextParser("path")
    from matplotlib import font_manager
    info = {"texts": [], "has_strokes": False, "labels": [], "paths": 0,
            "missing": [], "glyph_runs": []}
    dpi = fig.dpi
    try:
        fig.set_dpi(72)
        renderer = RendererAgg(*map(lambda x: max(1, int(x)), fig.bbox.size), 72)
        def text(gc, x, y, s, prop, angle, ismath=False, mtext=None, **kwargs):
            if gc.get_alpha() == 0 or not str(s).strip():
                return
            info["labels"].append(str(s))
            if ismath:
                glyphs = math_parser.parse(s, dpi=72, prop=prop)[3]
                s = "".join(chr(int(g[2])) for g in glyphs)
                chars = [(g[0], int(g[2])) for g in glyphs]
            else:
                font = font_manager.get_font(font_manager.findfont(prop))
                chars = [(font, ord(ch)) for ch in s]
            run = []
            for font, cp in chars:
                if chr(cp).isspace():
                    continue
                idx = font.get_char_index(cp)
                if not idx:
                    info["missing"].append(cp)
                try:
                    run.append(font.get_glyph_name(idx))
                except (ValueError, RuntimeError):
                    run.append(None)
            if run:
                info["glyph_runs"].append(run)
            if s.strip():
                info["texts"].append(s)
        def path(gc, path, transform, rgbFace=None, **kwargs):
            color = gc.get_rgb()
            if gc.get_linewidth() > 0 and color is not None and to_rgba(color)[3] > 0 and gc.get_alpha() != 0:
                info["has_strokes"] = True
                info["paths"] += 1
        renderer.draw_text = text
        renderer.draw_path = path
        fig.draw(renderer)
    finally:
        fig.set_dpi(dpi)
    return info


def enforce_min_lw(fig: Figure, minimum: float) -> None:
    for a in list(fig.findobj()):
        try:
            if isinstance(a, Collection):
                lws = np.asarray(a.get_linewidths(), dtype=float)
                if lws.size:
                    a.set_linewidths(np.where(lws > 0, np.maximum(lws, minimum), lws))
            elif hasattr(a, "get_linewidth") and hasattr(a, "set_linewidth"):
                lw = np.asarray(a.get_linewidth(), dtype=float)
                if lw.size == 1:
                    v = float(lw.ravel()[0])
                    if 0.0 < v < minimum:
                        a.set_linewidth(minimum)
            if isinstance(a, Line2D):
                mew = a.get_markeredgewidth()
                if mew is not None and 0.0 < float(mew) < minimum:
                    a.set_markeredgewidth(minimum)
        except Exception:
            pass


def _draw_text_as_vector(self, gc, x, y, s, prop, angle, ismath=False, mtext=None):
    if s is None:
        return
    s = str(s)
    if not s.strip():
        return
    import inspect
    render = self._draw_text_as_path
    kwargs = {"mtext": mtext} if "mtext" in inspect.signature(render).parameters else {}
    return render(gc, x, y, s, prop, angle, ismath, **kwargs)


def install_text_path_patch(kind: str, force_all: bool) -> None:
    if not force_all:
        return
    cls = backend_pdf.RendererPdf if kind == "pdf" else backend_ps.RendererPS

    def draw_text(self, gc, x, y, s, prop, angle, ismath=False, mtext=None):
        return _draw_text_as_vector(self, gc, x, y, s, prop, angle,
                                    ismath, mtext)

    def draw_mathtext(self, gc, x, y, s, prop, angle):
        return _draw_text_as_vector(self, gc, x, y, s, prop, angle, True, None)

    cls.draw_text = draw_text
    cls.draw_mathtext = draw_mathtext


def prepare_figure(fig: Figure, req: dict) -> dict:
    fmt = str(req["format"]).upper()
    dpi = float(req["dpi"])
    w_mm = float(req["width_mm"])
    hmax_mm = float(req["max_height_mm"])
    w = w_mm / 25.4
    hmax = hmax_mm / 25.4
    w0, h0 = fig.get_size_inches()
    sw, sh = w / float(w0), hmax / float(h0)
    s = min(sw, sh)
    capped = sh < sw
    fw, fh = float(w0) * s, float(h0) * s
    fig.set_size_inches(fw, fh, forward=True)
    for t in fig.findobj(Text):
        try:
            if hasattr(t, "set_usetex"):
                t.set_usetex(False)
            if abs(s - 1.0) > 1e-6 and t.get_visible():
                fs = float(t.get_fontsize())
                if fs > 0:
                    t.set_fontsize(fs * s)
        except Exception:
            pass
    fig.patch.set_facecolor("white")
    fig.patch.set_alpha(1.0)
    fig.set_dpi(dpi)
    page_h_mm = hmax_mm if capped else fh * 25.4
    return {"page_w_mm": w_mm, "page_h_mm": page_h_mm,
            "content_w_mm": fw * 25.4, "content_h_mm": fh * 25.4,
            "capped": capped, "scale": s}


def _pixel_record(im):
    import hashlib
    h = hashlib.sha256()
    for y in range(0, im.height, 256):
        h.update(im.crop((0, y, im.width, min(im.height, y+256))).tobytes())
    return im.size, im.mode, h.digest()


def _record_tiff(fig, baseline):
    # The last draw is the real tight-bbox pass (not the initial layout pass).
    draw = fig.draw
    def trace(renderer, *args, **kwargs):
        labels = []
        count = 0
        draw_text, draw_path = renderer.draw_text, renderer.draw_path
        def text(gc, x, y, s, *a, **kw):
            result = draw_text(gc, x, y, s, *a, **kw)
            if gc.get_alpha()!=0 and str(s).strip():
                labels.append(str(s))
            return result
        def path(gc, *a, **kw):
            nonlocal count
            result = draw_path(gc, *a, **kw)
            color = gc.get_rgb()
            if gc.get_linewidth()>0 and color is not None and to_rgba(color)[3]>0 and gc.get_alpha()!=0:
                count += 1
            return result
        renderer.draw_text, renderer.draw_path = text, path
        try:
            draw(renderer, *args, **kwargs)
            baseline["painted"] = labels, count
        finally:
            renderer.draw_text, renderer.draw_path = draw_text, draw_path
    fig.draw = trace


def save_tiff(fig: Figure, req: dict, layout: dict, outpath: str, baseline) -> None:
    _record_tiff(fig, baseline)
    dpi = float(req["dpi"])
    flatten_transparency(fig)
    wpx = max(1, int(round(float(req["width_mm"]) / 25.4 * dpi)))
    hpx = max(1, int(math.floor(float(layout["page_h_mm"]) / 25.4 * dpi + 1e-8)))
    tmpdir = tempfile.mkdtemp(prefix="s06_tiff_")
    try:
        tmp = os.path.join(tmpdir, "render.png")
        fig.set_dpi(dpi)
        fig.savefig(tmp, format="png", dpi=dpi, bbox_inches="tight",
                    pad_inches=0.04, facecolor="white", transparent=False,
                    edgecolor="none")
        im = Image.open(tmp).convert("RGB")
        im.load()
        scale = min(wpx / float(im.width), hpx / float(im.height))
        if scale > 1.0:
            rd = min(max(dpi, dpi * min(scale * 1.02, 1.4)), 1800.0)
            if rd > dpi * 1.01:
                fig.set_dpi(rd)
                tmp2 = os.path.join(tmpdir, "render_hi.png")
                fig.savefig(tmp2, format="png", dpi=rd, bbox_inches="tight",
                            pad_inches=0.04, facecolor="white", transparent=False,
                            edgecolor="none")
                im.close()
                im = Image.open(tmp2).convert("RGB")
                im.load()
                scale = min(wpx / float(im.width), hpx / float(im.height))
        scale = min(1.0, scale)  # never upsample a rendered canvas
        canvas = Image.new("RGB", (wpx, hpx), "white")
        nw = max(1, int(round(im.width * scale)))
        nh = max(1, int(round(im.height * scale)))
        if (nw, nh) != im.size:
            im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        canvas.paste(im, ((wpx - nw) // 2, (hpx - nh) // 2))
        mode = str(req["color_mode"])
        if mode == "CMYK":
            canvas = canvas.convert("CMYK")
        elif mode == "Grayscale":
            canvas = canvas.convert("L")
        else:
            canvas = canvas.convert("RGB")
        kwargs = {"format": "TIFF", "dpi": (dpi, dpi)}
        if str(req.get("compression") or "") == "LZW":
            kwargs["compression"] = "tiff_lzw"
        baseline["pixels"] = _pixel_record(canvas)
        canvas.save(outpath, **kwargs)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _pdf_inspect(tmp: str, layout: dict, req_lw: float):
    sr = PdfReader(tmp)
    sp = sr.pages[0]
    sw = float(sp.mediabox.width)
    sh = float(sp.mediabox.height)
    fdoc = fitz.open(tmp)
    try:
        has_img = bool(fdoc[0].get_images(full=True))
    finally:
        fdoc.close()
    tw = float(layout["page_w_mm"]) / 25.4 * 72.0
    th = float(layout["page_h_mm"]) / 25.4 * 72.0
    need_s = min(tw / max(sw, 1e-6), th / max(sh, 1e-6))
    if has_img:
        need_s = min(need_s, 1.0)
    need_s = max(need_s, 1e-6)
    needed = req_lw / need_s * 1.01 if need_s < 1.0 else req_lw * 1.005
    return sw, sh, need_s, needed


def _pdf_loop(fig, req, layout, outpath):
    dpi = float(req["dpi"])
    tw = float(layout["page_w_mm"]) / 25.4 * 72.0
    th = float(layout["page_h_mm"]) / 25.4 * 72.0
    req_lw = float(req["min_line_width_pt"])
    current = req_lw * 1.005
    if not bool(req["transparency_allowed"]):
        flatten_transparency(fig)
    install_text_path_patch("pdf", str(req["fonts"]).lower() == "outline")
    tmpdir = tempfile.mkdtemp(prefix="s06_pdf_")
    tmp = os.path.join(tmpdir, "source.pdf")

    def render(cur):
        enforce_min_lw(fig, cur)
        fig.set_dpi(dpi)
        fig.savefig(tmp, format="pdf", dpi=math.ceil(dpi * 1.02), bbox_inches="tight",
                    pad_inches=0.04, facecolor="white", edgecolor="none")

    try:
        for attempt in range(7):
            render(current)
            sw, sh, need_s, needed = _pdf_inspect(tmp, layout, req_lw)
            if needed <= current + 1e-4:
                break
            current = max(current, needed)
        else:
            render(current)
            sw, sh, need_s, needed = _pdf_inspect(tmp, layout, req_lw)
        sr = PdfReader(tmp)
        sp = sr.pages[0]
        writer = PdfWriter()
        newp = writer.add_blank_page(width=tw, height=th)
        tx = (tw - sw * need_s) / 2.0
        ty = (th - sh * need_s) / 2.0
        newp.merge_transformed_page(sp, Transformation().scale(need_s).translate(tx, ty))
        with open(outpath, "wb") as f:
            writer.write(f)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _pdf_painted_alpha(page, images, check_text=True):
    for im in images:
        if len(im) > 1 and im[1]:
            return True
    try:
        drawings = page.get_drawings(extended=True)
    except Exception:
        return None
    fill_types = {"f", "f*", "fs"}
    stroke_types = {"s", "s*", "fs"}
    for d in drawings:
        typ = str(d.get("type", ""))
        if typ in fill_types:
            v = d.get("fill_opacity")
            if v is not None and float(v) < 0.999:
                return True
        if typ in stroke_types:
            v = d.get("stroke_opacity")
            if v is not None and float(v) < 0.999:
                return True
    if check_text:
        if not hasattr(page, "get_texttrace"):
            return None
        try:
            for t in page.get_texttrace():
                v = t.get("opacity")
                if v is not None and float(v) < 0.999:
                    return True
        except Exception:
            return None
    return False


def _normalize_pdf_unused_alpha(path: str) -> str:
    # Matplotlib uses /CA 0 for fill-only paths. Do not rewrite any painted
    # transparency. Inline ExtGState dictionaries need the resource tree.
    from pypdf.generic import NameObject, NumberObject
    with fitz.open(path) as doc:
        page = doc[0]
        if _pdf_painted_alpha(page, page.get_images(full=True)) is not False:
            return path
        before = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=True).samples
    reader = PdfReader(path)
    page = reader.pages[0]
    states = page["/Resources"].get("/ExtGState")
    if states is None:
        return path
    changed = False
    for ref in states.get_object().values():
        state = ref.get_object()
        if state.get("/CA") == 0 and state.get("/ca", 1) == 1 and "/SMask" not in state:
            state[NameObject("/CA")] = NumberObject(1)
            changed = True
    if not changed:
        return path
    writer = PdfWriter()
    writer.add_page(page)
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(path)),
                                     suffix=".pdf", delete=False) as output:
        writer.write(output)
    with fitz.open(output.name) as final:
        after = final[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=True).samples
    if before == after:
        return output.name
    os.remove(output.name)
    return path


def save_pdf(fig: Figure, req: dict, layout: dict, outpath: str) -> None:
    if not req["transparency_allowed"]:
        matplotlib.rcParams["image.composite_image"] = False
        fig.suppressComposite = True
    _pdf_loop(fig, req, layout, outpath)
    if not bool(req["transparency_allowed"]):
        norm = _normalize_pdf_unused_alpha(outpath)
        if norm != outpath:
            os.replace(norm, outpath)


def _eps_bbox(data: bytes):
    pats = (
        rb"(?m)^%%HiResBoundingBox:\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)",
        rb"(?m)^%%BoundingBox:\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)",
    )
    for pat in pats:
        m = re.search(pat, data)
        if m:
            return tuple(float(v) for v in m.groups())
    return None


def _eps_body(data: bytes) -> bytes:
    pos = data.find(b"%%Page:")
    if pos < 0:
        pos = data.find(b"%%EndProlog")
    body = data[pos:] if pos >= 0 else data
    return b"\n".join(line for line in body.splitlines() if not line.lstrip().startswith(b"%"))


def _eps_scale(data: bytes) -> float:
    m = re.search(rb"(?m)^%%S06PageTransform:\s*([-+0-9.eE]+)", data)
    if m:
        try:
            return float(m.group(1))
        except Exception:
            return 1.0
    return 1.0


def _eps_font_info(data: bytes):
    blocks = re.findall(rb"%%BeginResource:\s*font[^\n]*\n(.*?)%%EndResource", data, re.S)
    types, flags = [], []
    emb_re = re.compile(rb"/FontFile[23]?\b|/sfnts\b|PS-TrueTypeFont")
    if blocks:
        for b in blocks:
            types.extend(t.decode("ascii", "ignore") for t in re.findall(rb"/FontType\s+(\d+)", b))
            flags.append(bool(emb_re.search(b)))
    else:
        types = [t.decode("ascii", "ignore") for t in re.findall(rb"/FontType\s+(\d+)", data)]
        if types:
            flags = [bool(emb_re.search(data))]
    return types, flags, bool(blocks or types or b"/FontName" in data)


def _ps_tokens(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n\f":
            i += 1
            continue
        if c == "%":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "(":
            depth, i = 1, i + 1
            while i < n and depth:
                ch = text[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                i += 1
            yield ("str", "")
            continue
        if c == "<":
            if text.startswith("<<", i):
                i += 2
                yield ("op", "<<")
                continue
            j = text.find(">", i + 1)
            i = n if j < 0 else j + 1
            yield ("str", "")
            continue
        if c == ">" and text.startswith(">>", i):
            i += 2
            yield ("op", ">>")
            continue
        if c in "[]":
            yield ("op", c)
            i += 1
            continue
        if c == "{":
            depth, i = 1, i + 1
            while i < n and depth:
                ch = text[i]
                if ch == "%":
                    j = text.find("\n", i)
                    i = n if j < 0 else j + 1
                    continue
                if ch == "(":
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
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                i += 1
            yield ("proc", "")
            continue
        if c == "/":
            j = i + 1
            while j < n and text[j] not in " \t\r\n\f%()<>[]{}/":
                j += 1
            yield ("name", text[i + 1:j])
            i = j
            continue
        if c in "()<>[]{}/%":
            i += 1
            continue
        j = i
        while j < n and text[j] not in " \t\r\n\f%()<>[]{}/":
            j += 1
        if j == i:
            i += 1
            continue
        tok = text[i:j]
        i = j
        try:
            float(tok)
            yield ("num", tok)
        except ValueError:
            yield ("op", tok)


def _mat_mul(m1, m2):
    a, b, c, d = m1
    e, f, g, h = m2
    return (a * e + c * f, b * e + d * f,
            a * g + c * h, b * g + d * h)


def _mat_min_scale(m):
    a, b, c, d = m
    t = a * a + b * b + c * c + d * d
    det = a * d - b * c
    disc = max(0.0, t * t - 4.0 * det * det)
    lam = (t - math.sqrt(disc)) / 2.0
    return math.sqrt(max(0.0, lam))


_DRAW_OPS = {
    "moveto", "lineto", "curveto", "closepath", "stroke", "fill", "eofill",
    "image", "colorimage", "show", "glyphshow", "m", "l", "c", "cl", "f", "S", "s",
}


def _eps_parse_body(text: str) -> dict:
    stack, arr = [], None
    ctm = (1.0, 0.0, 0.0, 1.0)
    gstack, widths = [], []
    lw = 1.0
    alpha = has_show = has_drawing = False
    # PS backend emits stroke inside the /o marker procedure. Parse its
    # graphics state once per definition that is actually invoked.
    def marker(m):
        return m[1] if re.search(r'(?m)\s+o\s*$', text[m.end():].split('/o {',1)[0]) else ''
    text = re.sub(r'(?ms)^/o\s*\{(.*?)^\}\s*bind\s+def', marker, text)
    for kind, val in _ps_tokens(text):
        if kind == "num":
            v = float(val)
            if arr is not None:
                arr.append(v)
            else:
                stack.append(v)
            continue
        if kind == "str":
            stack.append("")
            continue
        if kind == "name":
            stack.append("/" + val)
            continue
        if kind == "proc":
            continue
        op = val
        if op in _DRAW_OPS:
            has_drawing = True
        if op == "[":
            arr = []
            continue
        if op == "]":
            stack.append(tuple(arr or []))
            arr = None
            continue
        if op == "gsave":
            gstack.append((ctm, lw))
            stack.clear()
            continue
        if op == "grestore":
            if gstack:
                ctm, lw = gstack.pop()
            stack.clear()
            continue
        if op == "scale":
            if len(stack) >= 2:
                sy = float(stack.pop())
                sx = float(stack.pop())
                ctm = _mat_mul(ctm, (sx, 0.0, 0.0, sy))
            stack.clear()
            continue
        if op == "translate":
            stack.clear()
            continue
        if op == "rotate":
            if stack:
                ang = math.radians(float(stack.pop()))
                c, s = math.cos(ang), math.sin(ang)
                ctm = _mat_mul(ctm, (c, s, -s, c))
            stack.clear()
            continue
        if op == "concat":
            m = None
            if stack and isinstance(stack[-1], tuple):
                m = stack[-1]
            elif len(stack) >= 6:
                m = tuple(float(x) for x in stack[-6:])
            if m is not None and len(m) >= 4:
                ctm = _mat_mul(ctm, tuple(float(x) for x in m[:4]))
            stack.clear()
            continue
        if op in ("setlinewidth", "w"):
            if stack:
                try:
                    lw = float(stack[-1])
                except Exception:
                    pass
            stack.clear()
            continue
        if op in ("stroke", "S", "s"):
            widths.append(max(0.0, lw) * _mat_min_scale(ctm))
            stack.clear()
            continue
        if op in ("setopacityalpha", "setshapealpha"):
            if stack:
                try:
                    if float(stack[-1]) < 0.999:
                        alpha = True
                except Exception:
                    pass
            stack.clear()
            continue
        if op == "setalphaisshape":
            if stack:
                try:
                    if float(stack[-1]) > 0.5:
                        alpha = True
                except Exception:
                    pass
            stack.clear()
            continue
        if op in ("show", "glyphshow", "ashow", "widthshow", "awidthshow",
                  "kshow", "xshow", "yshow", "Tj", "TJ"):
            has_show = True
            stack.clear()
            continue
        if op in ("selectfont", "setfont", "Tf"):
            stack.clear()
            continue
        if op in ("image", "colorimage"):
            stack.clear()
            continue
        stack.clear()
    return {"widths": widths, "alpha": alpha, "has_show": has_show,
            "has_drawing": has_drawing}


def _eps_rewrite(data: bytes, page_w_pt: float, page_h_pt: float,
                 scale: float, dx: float, dy: float, tx: float, ty: float,
                 outpath: str) -> None:
    text = data.decode("latin-1")
    ints = (0, 0, int(math.ceil(page_w_pt)), int(math.ceil(page_h_pt)))
    bb = f"%%BoundingBox: {ints[0]} {ints[1]} {ints[2]} {ints[3]}"
    hires = f"%%HiResBoundingBox: 0.000000 0.000000 {page_w_pt:.6f} {page_h_pt:.6f}"
    if re.search(r"(?m)^%%BoundingBox:", text):
        text = re.sub(r"(?m)^%%BoundingBox:.*$", bb, text, count=1)
    else:
        text = text.replace("%%EndComments", bb + "\n%%EndComments", 1)
    if re.search(r"(?m)^%%HiResBoundingBox:", text):
        text = re.sub(r"(?m)^%%HiResBoundingBox:.*$", hires, text, count=1)
    else:
        text = re.sub(r"(?m)^(%%BoundingBox:.*)$", lambda m: m.group(1) + "\n" + hires, text, count=1)
    if re.search(r"(?m)^%%PageBoundingBox:", text):
        pbb = f"%%PageBoundingBox: {ints[0]} {ints[1]} {ints[2]} {ints[3]}"
        text = re.sub(r"(?m)^%%PageBoundingBox:.*$", pbb, text, count=1)
    marker = f"%%S06PageTransform: {scale:.9f} {dx:.6f} {dy:.6f}\n"
    insert = (marker + "gsave\n" + f"{tx:.6f} {ty:.6f} translate\n"
              + f"{scale:.9f} {scale:.9f} scale\n")
    m = re.search(r"(?m)^%%Page:.*\n", text)
    if m:
        pos = m.end()
    else:
        m = re.search(r"(?m)^%%EndProlog.*\n", text)
        if m:
            pos = m.end()
        else:
            m = re.search(r"(?m)^%%EndComments.*\n", text)
            pos = m.end() if m else len(text)
    text = text[:pos] + insert + text[pos:]
    rest = text[pos + len(insert):]
    m = re.search(r"(?m)^\s*showpage\b", rest)
    if m:
        at = pos + len(insert) + m.start()
        text = text[:at] + "grestore\n" + text[at:]
    FsPath(outpath).write_text(text, encoding="latin-1")


def _eps_inspect(data: bytes, layout: dict, req_lw: float):
    bbox = _eps_bbox(data)
    if bbox is None:
        raise RuntimeError("EPS output has no BoundingBox")
    x0, y0, x1, y1 = bbox
    sw, sh = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
    page_w_pt = float(layout["page_w_mm"]) / 25.4 * 72.0
    page_h_pt = float(layout["page_h_mm"]) / 25.4 * 72.0
    scale = min(page_w_pt / sw, page_h_pt / sh)
    body = _eps_body(data)
    if re.search(rb"(?<![A-Za-z])(?:image|colorimage)(?![A-Za-z])", body):
        scale = min(scale, 1.0)
    needed = req_lw / scale * 1.01 if scale < 1.0 else req_lw * 1.005
    return bbox, scale, needed


def save_eps(fig: Figure, req: dict, layout: dict, outpath: str) -> None:
    dpi = float(req["dpi"])
    req_lw = float(req["min_line_width_pt"])
    page_w_pt = float(layout["page_w_mm"]) / 25.4 * 72.0
    page_h_pt = float(layout["page_h_mm"]) / 25.4 * 72.0
    flatten_transparency(fig)  # PS has no portable partial opacity
    install_text_path_patch("ps", str(req["fonts"]).lower() == "outline")
    current = req_lw * 1.005
    tmpdir = tempfile.mkdtemp(prefix="s06_eps_")
    tmp = os.path.join(tmpdir, "source.eps")

    def render(cur):
        enforce_min_lw(fig, cur)
        fig.set_dpi(dpi)
        fig.savefig(tmp, format="eps", dpi=math.ceil(dpi * 1.02), bbox_inches="tight",
                    pad_inches=0.04, facecolor="white", edgecolor="none")
        data = FsPath(tmp).read_bytes()
        bbox, scale, needed = _eps_inspect(data, layout, req_lw)
        return data, bbox, scale, needed

    try:
        for attempt in range(7):
            data, bbox, scale, needed = render(current)
            if needed <= current + 1e-4:
                break
            current = max(current, needed)
        else:
            data, bbox, scale, needed = render(current)
        x0, y0, x1, y1 = bbox
        sw, sh = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
        dx = (page_w_pt - sw * scale) / 2.0
        dy = (page_h_pt - sh * scale) / 2.0
        tx = dx - x0 * scale
        ty = dy - y0 * scale
        _eps_rewrite(data, page_w_pt, page_h_pt, scale, dx, dy, tx, ty, outpath)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _check(required, measured, ok: bool) -> dict:
    return {"required": required, "measured": measured, "pass": bool(ok)}


def _file_mb(path: str) -> float:
    return os.path.getsize(path) / (1024.0 * 1024.0)


def _render_quality(arr) -> str:
    if arr is None or getattr(arr, "size", 0) == 0:
        return "blank"
    if bool(np.all(arr >= 250)):
        return "blank"
    h, w = arr.shape[:2]
    if h < 3 or w < 3:
        return "too_small"
    border = np.concatenate([arr[0, :].ravel(), arr[-1, :].ravel(),
                             arr[:, 0].ravel(), arr[:, -1].ravel()])
    if float(border.min()) < 245:
        return "edge_touch"
    return "ok"


def measure_tiff(path: str, req: dict, baseline) -> dict:
    with Image.open(path) as im:
        im.load()
        fmt = "TIFF" if im.format == "TIFF" else str(im.format or "unknown").upper()
        dpi_info = im.info.get("dpi", (0, 0))
        dx, dy = (float(dpi_info[0]), float(dpi_info[1])) if len(dpi_info) >= 2 else (0.0, 0.0)
        wpx, hpx = im.size
        mode = im.mode
        comp = str(im.info.get("compression", "raw"))
        bands = im.getbands()
        has_alpha = any(b in bands for b in ("A", "a")) or ("transparency" in im.info)
        gray = np.asarray(im.convert("L"))
        exact = _pixel_record(im) == baseline.get("pixels") and im.n_frames == 1
    wmm = wpx / dx * 25.4 if dx > 0 else 0.0
    hmm = hpx / dy * 25.4 if dy > 0 else 0.0
    color = {"L": "Grayscale", "RGB": "RGB", "CMYK": "CMYK"}.get(mode, mode)
    compm = "LZW" if "lzw" in comp.lower() else ("none" if comp.lower() in ("raw", "none", "") else comp)
    checks = {}
    checks["format"] = _check(str(req["format"]).upper(), fmt, fmt == str(req["format"]).upper())
    checks["width_mm"] = _check(req["width_mm"], round(wmm, 2), abs(wmm - float(req["width_mm"])) <= 0.5)
    checks["height_mm"] = _check(f"<= {float(req['max_height_mm']):g}", round(hmm, 2), hmm <= float(req["max_height_mm"]) + 1e-4)
    checks["dpi"] = _check(req["dpi"], round(dx, 2), abs(dx - float(req["dpi"])) <= 0.5 and abs(dy - float(req["dpi"])) <= 0.5)
    checks["color_mode"] = _check(req["color_mode"], color, color == req["color_mode"])
    if str(req.get("compression") or "") == "LZW":
        checks["compression"] = _check("LZW", compm, compm.upper() == "LZW")
    if not bool(req["transparency_allowed"]):
        checks["transparency"] = _check("none", "alpha" if has_alpha else "none", not has_alpha)
    q = _render_quality(gray)
    from collections import Counter
    labels, count = baseline.get("painted", ([], -1))
    issues = [] if q == "ok" else [q]
    if not exact:
        issues.append("pixels_or_pages_changed")
    if Counter(baseline["labels"]) != Counter(labels):
        issues.append("drawn_text_mismatch")
    if count != baseline["paths"]:
        issues.append("drawn_stroke_mismatch")
    checks["content_integrity"] = _check("source draws, pixels, bounds", ",".join(issues) or "ok", not issues)
    size_mb = _file_mb(path)
    checks["file_size_mb"] = _check(f"<= {float(req['max_file_size_mb']):g}", round(size_mb, 4), size_mb <= float(req["max_file_size_mb"]) + 1e-9)
    return checks


def _font_label(types) -> str:
    labs = set()
    for t in types:
        s = str(t).lower()
        if "type3" in s:
            labs.add("Type3")
        elif "truetype" in s:
            labs.add("TrueType")
        elif "type0" in s:
            labs.add("Type0")
        elif "type1" in s:
            labs.add("Type1")
        else:
            labs.add(str(t))
    return ", ".join(sorted(labs)) if labs else "none"


def _norm_font(name) -> str:
    s = re.sub(r"^[A-Z]{6}\+", "", str(name or "").strip())
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _pdf_span_fonts(page) -> list:
    out = []
    d = page.get_text("dict")
    for b in d.get("blocks", []):
        if b.get("type", 0) != 0:
            continue
        for line in b.get("lines", []):
            for sp in line.get("spans", []):
                if str(sp.get("text", "")).strip():
                    out.append(str(sp.get("font", "")))
    return out


def _norm_text(s) -> str:
    s = unicodedata.normalize("NFKC", str(s))
    s = s.replace("$", "")
    s = re.sub(r"\\[A-Za-z]+", "", s)
    s = re.sub(r"[{}_^]", "", s)
    return "".join(ch.lower() for ch in s if ch.isalnum())


def _missing_texts(source_texts, final_text) -> list:
    from collections import Counter
    # Math superscripts and rotated labels can change extraction order.
    expected = Counter(_norm_text("".join(source_texts)))
    actual = Counter(_norm_text(final_text))
    return list((expected - actual).elements())


def _pdf_font_check(fonts, span_fonts, req_fonts: str, source_texts, final_text: str) -> dict:
    ftypes = [str(f[2]) for f in fonts]
    recs = {}
    for f in fonts:
        base = str(f[3]) if len(f) > 3 else ""
        k = _norm_font(base)
        xref = int(f[0]) if f and f[0] is not None else 0
        ext = str(f[1]) if len(f) > 1 else "n/a"
        typ = str(f[2]) if len(f) > 2 else ""
        if k:
            recs[k] = {"type": typ, "embedded": xref != 0 and ext.lower() not in ("n/a", "", "none"), "base": base}
    no_type3 = all("type3" not in r["type"].lower() and "type3" not in _norm_font(r["base"]) for r in recs.values())
    all_emb = all(r["embedded"] for r in recs.values())
    if req_fonts == "outline":
        if not fonts and not span_fonts and not final_text.strip():
            return _check("outline", "outline", True)
        meas = "Type3" if not no_type3 else (_font_label(ftypes) if fonts else "text")
        return _check("outline", meas, False)
    missing = _missing_texts(source_texts, final_text) if source_texts else []
    if source_texts and not final_text.strip():
        return _check("embed", "text_missing", False)
    if not fonts and not span_fonts and not final_text.strip():
        if source_texts:
            return _check("embed", "text_missing", False)
        return _check("embed", "none (source has no text)", True)
    span_ok = True
    for sf in span_fonts:
        k = _norm_font(sf)
        rec = recs.get(k)
        if rec is None:
            for rk, rv in recs.items():
                if k and (k in rk or rk in k):
                    rec = rv
                    break
        if rec is None or not rec["embedded"] or "type3" in rec["type"].lower():
            span_ok = False
            break
    if final_text.strip() and not span_fonts:
        span_ok = False
    ok = bool(fonts) and no_type3 and all_emb and span_ok and not missing
    if missing:
        meas = "text_missing"
    elif not fonts:
        meas = "none"
    elif not no_type3:
        meas = "Type3"
    elif not all_emb:
        meas = _font_label(ftypes)
    elif not span_ok:
        meas = _font_label(ftypes) + ", span_unembedded"
    else:
        meas = _font_label(ftypes)
    return _check("embed", meas, ok)


def _pdf_image_dpi(page, images):
    vals = []
    for im in images:
        try:
            xref, iw, ih = int(im[0]), int(im[2]), int(im[3])
        except Exception:
            continue
        try:
            rects = page.get_image_rects(xref, transform=True)
            for rect, mat in rects:
                a, b, c, d = float(mat[0]), float(mat[1]), float(mat[2]), float(mat[3])
                sx, sy = math.hypot(a, b), math.hypot(c, d)
                if sx > 0 and sy > 0:
                    vals.append(min(iw * 72.0 / sx, ih * 72.0 / sy))
        except Exception:
            try:
                for r in page.get_image_rects(xref):
                    if r.width > 0 and r.height > 0:
                        vals.append(min(iw * 72.0 / r.width, ih * 72.0 / r.height))
            except Exception:
                pass
    return min(vals) if vals else None


def measure_pdf(path: str, req: dict, baseline: dict) -> dict:
    doc = fitz.open(path)
    try:
        pages = len(doc)
        page = doc[0]
        wpt, hpt = float(page.rect.width), float(page.rect.height)
        images = page.get_images(full=True)
        fonts = page.get_fonts(full=True)
        text_all = page.get_text("text")
        span_fonts = _pdf_span_fonts(page)
        draw_ok = True
        try:
            drawings = page.get_drawings(extended=True)
        except Exception:
            drawings = []
            draw_ok = False
        ws = []
        for d in drawings:
            typ = str(d.get("type", ""))
            if typ in ("s", "fs", "s*"):
                w = d.get("width")
                if w is not None:
                    try:
                        ws.append(float(w))
                    except Exception:
                        pass
        minw = min(ws) if ws else None
        imgdpi = _pdf_image_dpi(page, images)
        alpha_state = _pdf_painted_alpha(page, images, bool(text_all.strip()))
        pix = page.get_pixmap(matrix=fitz.Matrix(100.0 / 72.0, 100.0 / 72.0), alpha=False)
        raw = np.frombuffer(pix.samples, dtype=np.uint8)
        if pix.n == 1:
            gray = raw.reshape(pix.height, pix.width)
        else:
            gray = raw.reshape(pix.height, pix.width, pix.n)[..., :3].mean(axis=2).astype(np.uint8)
        with open(path, "rb") as f:
            magic = f.read(5)
    finally:
        doc.close()
    fmt = "PDF" if magic.startswith(b"%PDF") else "unknown"
    if fmt == "PDF" and pages != 1:
        fmt = f"PDF/{pages}pages"
    wmm, hmm = wpt / 72.0 * 25.4, hpt / 72.0 * 25.4
    source_texts = baseline.get("texts", [])
    source_has_strokes = bool(baseline.get("has_strokes", False))
    checks = {}
    checks["format"] = _check(str(req["format"]).upper(), fmt, fmt == "PDF" and pages == 1)
    checks["width_mm"] = _check(req["width_mm"], round(wmm, 2), abs(wmm - float(req["width_mm"])) <= 0.5)
    checks["height_mm"] = _check(f"<= {float(req['max_height_mm']):g}", round(hmm, 2), hmm <= float(req["max_height_mm"]) + 1e-4)
    if images:
        if imgdpi is None:
            checks["dpi"] = _check(req["dpi"], None, False)
        else:
            checks["dpi"] = _check(req["dpi"], round(imgdpi, 1), imgdpi >= float(req["dpi"]) - 0.01)
    req_fonts = str(req["fonts"]).lower()
    checks["fonts"] = _pdf_font_check(fonts, span_fonts, req_fonts, source_texts, text_all)
    if not draw_ok:
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", None, False)
    elif minw is None:
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", None, not source_has_strokes)
    else:
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", round(minw, 3), minw >= float(req["min_line_width_pt"]) - 1e-6)
    if not bool(req["transparency_allowed"]):
        if alpha_state is None:
            checks["transparency"] = _check("none", "unknown", False)
        else:
            checks["transparency"] = _check("none", "alpha" if alpha_state else "none", not alpha_state)
    issues = []
    q = _render_quality(gray)
    if q != "ok":
        issues.append(q)
    if "\ufffd" in text_all:
        issues.append("replacement_glyph")
    if not draw_ok:
        issues.append("draw_parse")
    if req_fonts == "outline":
        if text_all.strip() or fonts or span_fonts:
            issues.append("text_in_outline")
    else:
        if source_texts and not text_all.strip():
            issues.append("text_missing")
        elif source_texts and _missing_texts(source_texts, text_all):
            issues.append("text_missing")
    if source_has_strokes and minw is None:
        issues.append("strokes_missing")
    checks["content_integrity"] = _check("complete", ",".join(issues) if issues else "ok", not issues)
    size_mb = _file_mb(path)
    checks["file_size_mb"] = _check(f"<= {float(req['max_file_size_mb']):g}", round(size_mb, 4), size_mb <= float(req["max_file_size_mb"]) + 1e-9)
    return checks


def _eps_font_label(ftypes) -> str:
    if not ftypes:
        return "none"
    out = []
    for x in sorted(set(ftypes), key=lambda v: int(v) if str(v).isdigit() else 999):
        if str(x) == "42":
            out.append("TrueType")
        elif str(x) == "3":
            out.append("Type3")
        else:
            out.append(f"Type{x}")
    return ", ".join(dict.fromkeys(out))


def _eps_font_check(has_font, ftypes, fflags, has_show, req_fonts, source_has_text) -> dict:
    type3 = any(str(x) == "3" for x in ftypes)
    embedded_all = bool(fflags) and all(fflags)
    if req_fonts == "outline":
        if not has_font and not has_show:
            return _check("outline", "outline", True)
        meas = "Type3" if type3 else (_eps_font_label(ftypes) if has_font else "text")
        return _check("outline", meas, False)
    if source_has_text and not has_show:
        return _check("embed", "text_missing", False)
    if not has_font and not has_show:
        if source_has_text:
            return _check("embed", "text_missing", False)
        return _check("embed", "none (source has no text)", True)
    if not has_font:
        return _check("embed", "none", False)
    if type3:
        return _check("embed", "Type3", False)
    if not embedded_all:
        return _check("embed", _eps_font_label(ftypes) + ", unembedded", False)
    if not has_show:
        return _check("embed", _eps_font_label(ftypes) + ", no-text", False)
    return _check("embed", _eps_font_label(ftypes), True)


def _ps_glyphs(data, body, runs):
    # Matplotlib Type42 subsets: check every reference against its active
    # resource, including glyphs in math runs that switch font mid-label.
    fonts = {}
    for block in re.findall(rb'/FontType\s+\d+\b.*?\bdefinefont\b', data, re.S):
        name = re.search(rb'/FontName\s+/([^\s]+)', block)
        if not name or not re.search(rb'/FontType\s+42\b', block) or b'/sfnts' not in block:
            return False
        fonts[name[1]] = set(re.findall(rb'/([^/\s]+)\s+\d+\s+def\b', block))
    active, hits = None, []
    for name, glyph in re.findall(rb'/([^/\s]+)\s+[.\d]+\s+selectfont|/([^/\s]+)\s+glyphshow', body):
        if name:
            active = name
        else:
            if glyph==b'.notdef' or glyph not in fonts.get(active, set()):
                return False
            if glyph != b'space':
                hits.append(glyph.decode("latin1"))
    # Discharge each source run once. A single show or repeated label cannot
    # satisfy the remaining expected labels.
    for run in sorted(runs, key=len, reverse=True):
        for i in range(len(hits)-len(run)+1):
            if hits[i:i+len(run)] == run:
                del hits[i:i+len(run)]
                break
        else:
            return False
    return bool(runs)


def _ps_resolution(body):
    # Matplotlib PS places each RGB image in a local gsave, via concat + scale.
    # Read operands from executable page contents, not configuration or DSC notes.
    root = re.search(rb'(?m)^([-+.\deE]+) ([-+.\deE]+) scale\s*$', body)
    if root is None:
        return None
    sx, sy = map(float, root.groups())
    vals = []
    pattern = (rb'(?:\[([-+\.\deE ]+)\]\s+concat\s+)?([-+.\deE]+) ([-+.\deE]+) scale\s+'
               rb'/DataString\s+\d+ string def\s+(\d+) (\d+) 8\s+\[')
    for mat, x, y, w, h in re.findall(pattern, body):
        coefficients = list(map(float, mat.split())) if mat else [1,0,0,1,0,0]
        if len(coefficients) != 6:
            return None
        a,b,c,d,_,_ = coefficients
        u = abs(float(x)) * math.hypot(a*sx, b*sy)
        v = abs(float(y)) * math.hypot(c*sx, d*sy)
        if not (u and v):
            return None
        vals.append(72*min(int(w)/u, int(h)/v))
    return min(vals) if vals and len(vals)==len(re.findall(rb'\b(?:color)?image\b',body)) else None


def measure_eps(path: str, req: dict, baseline: dict) -> dict:
    data = FsPath(path).read_bytes()
    header_ok = data[:256].find(b"%!PS-Adobe") >= 0 and b"EPSF" in data[:256]
    bbox = _eps_bbox(data)
    if bbox:
        x0, y0, x1, y1 = bbox
        wmm, hmm = (x1 - x0) / 72.0 * 25.4, (y1 - y0) / 72.0 * 25.4
    else:
        wmm = hmm = 0.0
    body = _eps_body(data)
    body_text = body.decode("latin-1", "ignore")
    pages = len(re.findall(rb"(?m)^\s*showpage\b", body))
    parse_ok = True
    try:
        parser = _eps_parse_body(body_text)
    except Exception:
        parse_ok = False
        parser = {"widths": [], "alpha": False, "has_show": False, "has_drawing": False}
    if header_ok and bbox is not None and parse_ok:
        fmt = "EPS" if pages <= 1 else f"EPS/{pages}pages"
    else:
        fmt = "unknown"
    ftypes, fflags, has_font = _eps_font_info(data)
    source_texts = baseline.get("texts", [])
    source_has_text = bool(source_texts)
    source_has_strokes = bool(baseline.get("has_strokes", False))
    checks = {}
    checks["format"] = _check(str(req["format"]).upper(), fmt, fmt == "EPS" and pages == 1)
    if re.search(rb"\b(?:color)?image\b", body):
        actual = _ps_resolution(body)
        checks["dpi"] = _check(req["dpi"], round(actual, 2) if actual else None,
                               actual is not None and actual >= float(req["dpi"]) - .001)
    checks["width_mm"] = _check(req["width_mm"], round(wmm, 2), abs(wmm - float(req["width_mm"])) <= 0.5)
    checks["height_mm"] = _check(f"<= {float(req['max_height_mm']):g}", round(hmm, 2), hmm <= float(req["max_height_mm"]) + 1e-4)
    req_fonts = str(req["fonts"]).lower()
    if not parse_ok or not header_ok:
        checks["fonts"] = _check(req_fonts, "unknown", False)
    else:
        checks["fonts"] = _eps_font_check(has_font, ftypes, fflags, parser["has_show"],
                                          req_fonts, source_has_text)
    if req_fonts == "embed" and source_has_text and not _ps_glyphs(data, body, baseline.get("glyph_runs", [])):
        checks["fonts"] = _check(req_fonts, "glyphs_missing_or_unverified", False)
    widths = parser["widths"]
    if not parse_ok:
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", None, False)
    elif widths:
        minw = min(widths)
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", round(minw, 3), minw >= float(req["min_line_width_pt"]) - 1e-6)
    else:
        checks["min_line_width_pt"] = _check(f">= {float(req['min_line_width_pt']):g}", None, not source_has_strokes)
    if not bool(req["transparency_allowed"]):
        if not parse_ok or not header_ok or bbox is None:
            checks["transparency"] = _check("none", "unknown", False)
        else:
            alpha = bool(parser["alpha"])
            checks["transparency"] = _check("none", "alpha" if alpha else "none", not alpha)
    issues = []
    if not (header_ok and bbox is not None and pages <= 1):
        issues.append("structure")
    if not parse_ok:
        issues.append("parse")
    if not parser["has_drawing"]:
        issues.append("no_drawing")
    if wmm <= 0 or hmm <= 0:
        issues.append("empty_bbox")
    if req_fonts == "outline":
        if parser["has_show"] or has_font:
            issues.append("text_in_outline")
    else:
        if source_has_text and not parser["has_show"]:
            issues.append("text_missing")
        if parser["has_show"] and not has_font:
            issues.append("font_missing")
    if source_has_strokes and not widths:
        issues.append("strokes_missing")
    m = re.search(rb"(?m)^%%S06PageTransform:\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)", data)
    if m:
        try:
            sc, dx, dy = float(m.group(1)), float(m.group(2)), float(m.group(3))
            if sc <= 0 or dx < -0.01 or dy < -0.01:
                issues.append("page_transform")
        except Exception:
            issues.append("page_transform")
    else:
        issues.append("page_transform")
    meas = "structure_ok_no_renderer" if not issues else "structure_invalid:" + ",".join(issues)
    checks["content_integrity"] = _check("complete", meas, not issues)
    size_mb = _file_mb(path)
    checks["file_size_mb"] = _check(f"<= {float(req['max_file_size_mb']):g}", round(size_mb, 4), size_mb <= float(req["max_file_size_mb"]) + 1e-9)
    return checks


def build_preflight(path: str, req: dict, baseline: dict) -> dict:
    fmt = str(req["format"]).upper()
    if fmt == "TIFF":
        checks = measure_tiff(path, req, baseline)
    elif fmt == "PDF":
        checks = measure_pdf(path, req, baseline)
    elif fmt == "EPS":
        checks = measure_eps(path, req, baseline)
    else:
        raise ValueError(f"unsupported format: {fmt}")
    if baseline.get("composition_errors"):
        checks["content_integrity"] = _check("verified white compositing",
            "unverified: " + ", ".join(sorted(set(baseline["composition_errors"]))[:8]), False)
    if baseline.get("missing"):
        checks["glyph_coverage"] = _check("source font coverage", "unverified: " +
            ", ".join("U+%04X" % v for v in sorted(set(baseline["missing"]))[:8]), False)
    return {
        "file": req["file_name"],
        "checks": checks,
        "all_pass": bool(checks) and all(bool(v["pass"]) for v in checks.values()),
    }


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: export_artwork.py <requirements.json> <figure.py> <output_dir>", file=sys.stderr)
        return 2
    req_path, fig_path, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    req = json.loads(FsPath(req_path).read_text(encoding="utf-8"))
    fmt = str(req["format"]).upper()
    if fmt not in ("TIFF", "PDF", "EPS"):
        raise ValueError(f"unsupported format: {fmt}")
    out = FsPath(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    setup_rc()
    fig = load_figure(fig_path)
    setup_rc()  # the source module may have modified global export defaults
    if fmt != "TIFF":
        for artist in fig.findobj():
            if artist.get_rasterized():
                artist.set_rasterized(False)
        for ax in fig.axes:
            ax.set_rasterization_zorder(None)
    baseline = {}
    try:
        layout = prepare_figure(fig, req)
        baseline = _collect_baseline(fig)
        outpath = out / FsPath(str(req["file_name"])).name
        if fmt == "TIFF":
            save_tiff(fig, req, layout, str(outpath), baseline)
        elif fmt == "PDF":
            save_pdf(fig, req, layout, str(outpath))
        else:
            save_eps(fig, req, layout, str(outpath))
    finally:
        baseline["composition_errors"] = getattr(fig, "_composition_errors", [])
        plt.close(fig)
    pre = build_preflight(str(outpath), req, baseline)
    (out / "preflight.json").write_text(
        json.dumps(pre, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {
        "task": "S06-export-and-preflight",
        "success": bool(pre["all_pass"]),
        "file_name": req["file_name"],
        "format": fmt,
        "all_pass": bool(pre["all_pass"]),
        "preflight": "preflight.json",
        "checks": {k: bool(v["pass"]) for k, v in pre["checks"].items()},
    }
    (out / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"file": outpath.name, "all_pass": pre["all_pass"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
