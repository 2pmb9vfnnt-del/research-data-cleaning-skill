#!/usr/bin/env python3
"""Inspect exported figure files for dimensions, effective DPI and font metadata.

Python 3.9+; standard library only, Pillow optional for non-PNG rasters.
PNG checks: signature, chunk CRCs and order, IHDR fields, IDAT zlib stream fully
inflated with length and Adler-32 verified by zlib, and every scanline filter
byte. Pixel samples are not reconstructed, so payload damage that leaves CRCs and
the inflated length intact is not detectable here.
PDF checks verify header, trailing %%EOF, last startxref target and xref table or
xref-stream object structure; content streams are not rendered.
Exit codes: 0 checks complete without failure, 2 verification failure,
1 script error or invalid usage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import zlib
from pathlib import Path
import xml.etree.ElementTree as ET

try:
    from PIL import Image
except Exception:
    Image = None

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
ALLOWED_DEPTHS = {
    0: {1, 2, 4, 8, 16},
    2: {8, 16},
    3: {1, 2, 4, 8},
    4: {8, 16},
    6: {8, 16},
}
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
         (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
MAX_RAW_BYTES = 128 * 1024 * 1024


class UncheckableError(Exception):
    """Inspection is possible in principle but not with available resources."""


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def row_bytes(width, channels, bit_depth):
    return (width * channels * bit_depth + 7) // 8


def png_passes(width, height, interlace):
    if not interlace:
        if width and height:
            yield height, width
        return
    for x0, y0, dx, dy in ADAM7:
        pass_width = 0 if width <= x0 else (width - x0 + dx - 1) // dx
        pass_height = 0 if height <= y0 else (height - y0 + dy - 1) // dy
        if pass_width and pass_height:
            yield pass_height, pass_width


def inflate_exact(parts, expected):
    if not parts:
        raise ValueError("PNG contains no IDAT data")
    decoder = zlib.decompressobj()
    output = bytearray()
    try:
        output += decoder.decompress(b"".join(parts), expected + 1)
        while len(output) <= expected and decoder.unconsumed_tail:
            more = decoder.decompress(decoder.unconsumed_tail, expected + 1 - len(output))
            if not more:
                break
            output += more
        if len(output) <= expected and not decoder.unconsumed_tail:
            output += decoder.flush()
    except zlib.error as exc:
        raise ValueError("invalid zlib stream: %s" % exc)
    if len(output) > expected:
        raise ValueError("decompressed image data exceeds expected size")
    if decoder.unconsumed_tail:
        raise ValueError("truncated zlib stream")
    if not decoder.eof:
        raise ValueError("truncated zlib stream")
    if decoder.unused_data:
        raise ValueError("trailing bytes after zlib stream")
    if len(output) != expected:
        raise ValueError("decompressed image data has %d bytes, expected %d" % (len(output), expected))
    return output


def png_info(path):
    data = Path(path).read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    if len(data) <= len(PNG_SIGNATURE):
        raise ValueError("truncated PNG after signature")

    position = len(PNG_SIGNATURE)
    info = {}
    idat_parts = []
    palette_entries = None
    seen = {"ihdr": False, "idat": False, "iend": False}
    last_kind = None
    chunks = 0

    while position < len(data):
        if position + 8 > len(data):
            raise ValueError("truncated PNG chunk header")
        length = struct.unpack(">I", data[position:position + 4])[0]
        kind = data[position + 4:position + 8]
        if length > 0x7FFFFFFF:
            raise ValueError("invalid PNG chunk length")
        payload_start = position + 8
        payload_end = payload_start + length
        crc_end = payload_end + 4
        if crc_end > len(data):
            raise ValueError("truncated PNG chunk")
        payload = data[payload_start:payload_end]
        stored_crc = struct.unpack(">I", data[payload_end:crc_end])[0]
        calculated_crc = zlib.crc32(payload, zlib.crc32(kind)) & 0xFFFFFFFF
        if stored_crc != calculated_crc:
            raise ValueError("PNG chunk CRC mismatch in %s chunk" % kind.decode("latin-1", "replace"))
        chunks += 1
        position = crc_end

        if not seen["ihdr"] and kind != b"IHDR":
            raise ValueError("IHDR is not the first PNG chunk")
        if kind == b"IHDR":
            if seen["ihdr"]:
                raise ValueError("duplicate IHDR chunk")
            if length != 13:
                raise ValueError("invalid IHDR length")
            (width, height, bit_depth, color_type, compression, filter_method, interlace) = struct.unpack(
                ">IIBBBBB", payload
            )
            if width == 0 or height == 0:
                raise ValueError("PNG width and height must be positive")
            if compression != 0 or filter_method != 0:
                raise ValueError("unsupported PNG compression or filter method")
            if color_type not in CHANNELS or bit_depth not in ALLOWED_DEPTHS[color_type]:
                raise ValueError("invalid PNG color type or bit depth")
            if interlace not in (0, 1):
                raise ValueError("invalid PNG interlace method")
            info = {
                "width": width,
                "height": height,
                "bit_depth": bit_depth,
                "color_type": color_type,
                "has_alpha": color_type in (4, 6),
                "interlaced": bool(interlace),
            }
            seen["ihdr"] = True
        elif kind == b"PLTE":
            if seen["idat"]:
                raise ValueError("PLTE chunk appears after IDAT")
            if length == 0 or length % 3 or length > 768:
                raise ValueError("invalid PLTE length")
            palette_entries = length // 3
            if info.get("color_type") == 3 and palette_entries > (1 << info["bit_depth"]):
                raise ValueError("PLTE has more entries than bit depth permits")
        elif kind == b"IDAT":
            if seen["idat"] and last_kind != b"IDAT":
                raise ValueError("non-consecutive IDAT chunks")
            seen["idat"] = True
            idat_parts.append(payload)
        elif kind == b"pHYs":
            if length >= 9:
                x_ppm, y_ppm, unit = struct.unpack(">IIB", payload[:9])
                if unit == 1 and x_ppm and y_ppm:
                    info["dpi"] = [x_ppm * 0.0254, y_ppm * 0.0254]
        elif kind == b"IEND":
            if length != 0:
                raise ValueError("IEND must have zero length")
            if position != len(data):
                raise ValueError("trailing data after IEND")
            seen["iend"] = True
            last_kind = kind
            break
        last_kind = kind

    if not seen["ihdr"]:
        raise ValueError("missing IHDR chunk")
    if not seen["idat"]:
        raise ValueError("missing IDAT chunk")
    if not seen["iend"]:
        raise ValueError("missing IEND chunk")
    if info["color_type"] == 3 and palette_entries is None:
        raise ValueError("indexed PNG is missing PLTE")

    channels = CHANNELS[info["color_type"]]
    passes = list(png_passes(info["width"], info["height"], info["interlaced"]))
    expected = sum(
        pass_height * (1 + row_bytes(pass_width, channels, info["bit_depth"]))
        for pass_height, pass_width in passes
    )
    if expected > MAX_RAW_BYTES:
        raise UncheckableError(
            "decoded PNG data %d bytes exceeds inspection limit %d bytes" % (expected, MAX_RAW_BYTES)
        )
    raw = inflate_exact(idat_parts, expected)

    offset = 0
    scanlines = 0
    for pass_height, pass_width in passes:
        stride = 1 + row_bytes(pass_width, channels, info["bit_depth"])
        for _ in range(pass_height):
            if raw[offset] > 4:
                raise ValueError("invalid PNG filter type %d" % raw[offset])
            offset += stride
            scanlines += 1
    if offset != len(raw):
        raise ValueError("scanline layout does not consume decompressed data")

    info.update({
        "png_chunks": chunks,
        "idat_chunks": len(idat_parts),
        "decoded_scanlines": scanlines,
        "decode_detail": (
            "PNG zlib stream fully inflated (%d bytes); %d chunk CRCs and %d scanline filter bytes checked; "
            "pixel samples not reconstructed" % (len(raw), chunks, scanlines)
        ),
    })
    return info


def raster_info(path):
    if Image is None:
        raise UncheckableError("Pillow is not available for this raster format")
    with Image.open(path) as image:
        image.load()
        dpi = image.info.get("dpi")
        dpi_value = None
        if dpi:
            try:
                dpi_value = [float(dpi[0]), float(dpi[1])]
            except Exception:
                dpi_value = None
        return {
            "width": image.width,
            "height": image.height,
            "bit_depth": None,
            "color_type": image.mode,
            "has_alpha": image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info,
            "dpi": dpi_value,
            "decode_detail": "raster fully decoded by Pillow",
        }


def pdf_info(path):
    data = Path(path).read_bytes()
    header = re.search(rb"%PDF-(\d\.\d)", data[:1024])
    if not header:
        raise ValueError("missing %PDF- header in first 1024 bytes")
    if not data.rstrip(b" \t\r\n\x00").endswith(b"%%EOF"):
        raise ValueError("missing trailing %%EOF marker or trailing data after it")
    start = data.rfind(b"startxref")
    if start < 0:
        raise ValueError("missing startxref")
    match = re.match(rb"startxref\s+(\d+)", data[start:start + 64])
    if not match:
        raise ValueError("malformed startxref")
    offset = int(match.group(1))
    if offset >= len(data):
        raise ValueError("startxref offset is outside the file")
    cursor = offset
    while cursor < len(data) and data[cursor] in b" \t\r\n":
        cursor += 1
    if data.startswith(b"xref", cursor):
        trailer = data.find(b"trailer", cursor)
        if trailer < 0:
            raise ValueError("xref table has no trailer")
        if not re.search(rb"/Size\s+\d+", data[trailer:trailer + 4096]):
            raise ValueError("xref trailer has no valid /Size")
        structure = "xref_table"
    else:
        if not re.match(rb"\d+\s+\d+\s+obj\b", data[cursor:cursor + 64]):
            raise ValueError("startxref does not point to an xref table or xref stream object")
        window = data[cursor:cursor + 65536]
        if not re.search(rb"/Type\s*/XRef\b", window):
            raise ValueError("xref stream object has no /Type /XRef")
        if b"endobj" not in data[cursor:]:
            raise ValueError("xref stream object is truncated")
        structure = "xref_stream"

    text = data.decode("latin-1", errors="ignore")
    boxes = re.findall(
        r"/MediaBox\s*\[\s*([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s*\]",
        text,
    )
    page_count = len(re.findall(r"/Type\s*/Page\b", text))
    fonts = sorted(set(re.findall(r"/BaseFont\s*/([^\s/<>\[\]()]+)", text)))
    font_files = len(re.findall(r"/FontFile[23]?\b", text))
    info = {
        "pdf_version": header.group(1).decode("ascii"),
        "xref_structure": structure,
        "page_count": page_count or len(boxes),
        "fonts": fonts,
        "font_file_streams": font_files,
        "has_text_object_marker": "BT" in text,
    }
    if boxes:
        x0, y0, x1, y1 = [float(value) for value in boxes[0]]
        info["width_mm"] = abs(x1 - x0) * 25.4 / 72.0
        info["height_mm"] = abs(y1 - y0) * 25.4 / 72.0
    return info


def svg_length_mm(value):
    if not value:
        return None
    match = re.fullmatch(r"\s*([-+]?\d*\.?\d+)\s*([A-Za-z%]*)\s*", value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).lower() or "px"
    factors = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72.0, "pc": 25.4 / 6.0, "px": 25.4 / 96.0}
    if unit == "%" or unit not in factors:
        return None
    return number * factors[unit]


def svg_info(path):
    root = ET.parse(path).getroot()
    text_elements = 0
    font_families, font_sizes = set(), set()
    for element in root.iter():
        tag = element.tag.split("}")[-1]
        if tag in ("text", "tspan"):
            text_elements += 1
        if element.get("font-family"):
            font_families.add(element.get("font-family"))
        if element.get("font-size"):
            font_sizes.add(element.get("font-size"))
    return {
        "width_mm": svg_length_mm(root.get("width")),
        "height_mm": svg_length_mm(root.get("height")),
        "viewBox": root.get("viewBox"),
        "text_elements": text_elements,
        "font_families": sorted(font_families),
        "font_size_attributes": sorted(font_sizes),
    }


def add_check(checks, name, ok, detail=""):
    status = "pass" if ok is True else ("fail" if ok is False else "uncheckable")
    checks.append({"name": name, "status": status, "detail": detail})


def inspect_one(path_text, args):
    path = Path(path_text)
    checks = []
    result = {"path": str(path), "format": path.suffix.lower().lstrip("."), "checks": checks}
    if not path.is_file():
        add_check(checks, "file.exists", False, "missing file")
        result["status"] = "failed"
        return result

    result["bytes"] = path.stat().st_size
    result["sha256"] = sha256_file(path)
    add_check(checks, "file.exists", True, "present")
    suffix = path.suffix.lower()

    if suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        try:
            info = png_info(path) if suffix == ".png" else raster_info(path)
        except UncheckableError as exc:
            add_check(checks, "raster.readable", None, str(exc))
            result["status"] = "passed_with_uncheckable"
            return result
        except (ValueError, OSError) as exc:
            add_check(checks, "raster.readable", False, "%s: %s" % (type(exc).__name__, exc))
            result["status"] = "failed"
            return result
        except Exception as exc:
            bomb = getattr(Image, "DecompressionBombError", None)
            if bomb is not None and isinstance(exc, bomb):
                add_check(checks, "raster.readable", None, "image exceeds Pillow decompression-bomb limit")
                result["status"] = "passed_with_uncheckable"
                return result
            raise
        decode_detail = info.pop("decode_detail", "raster decoded")
        add_check(checks, "raster.readable", True, decode_detail)
        result.update(info)
        width, height = info.get("width"), info.get("height")
        if not width or not height:
            add_check(checks, "raster.pixels", False, "width or height is zero or missing")
        else:
            add_check(checks, "raster.pixels", True, "%s x %s px" % (width, height))
            effective_dpi = width / (args.width_mm / 25.4)
            result["effective_dpi_at_target_width"] = effective_dpi
            add_check(checks, "raster.effective_dpi", effective_dpi + 1e-9 >= args.min_dpi,
                      "%.2f dpi at %.2f mm; minimum %.2f" % (effective_dpi, args.width_mm, args.min_dpi))
            dpi = info.get("dpi")
            if dpi and dpi[0]:
                result["physical_width_mm_at_embedded_dpi"] = width / dpi[0] * 25.4
        if info.get("has_alpha"):
            add_check(checks, "raster.transparency", None,
                      "alpha channel present; verify against target requirements")
        add_check(checks, "raster.font_embedding", None, "not applicable to raster images")

    elif suffix == ".pdf":
        try:
            info = pdf_info(path)
        except (OSError, ValueError) as exc:
            add_check(checks, "pdf.readable", False, "%s: %s" % (type(exc).__name__, exc))
            result["status"] = "failed"
            return result
        add_check(checks, "pdf.structure", True,
                  "header, trailing %%EOF, startxref and %s structure verified" % info.get("xref_structure"))
        add_check(checks, "pdf.readable", True,
                  "PDF structural markers verified; content streams and rendering not verified")
        result.update(info)
        if "width_mm" in info:
            difference = abs(info["width_mm"] - args.width_mm)
            add_check(checks, "pdf.width_mm", difference <= args.width_tolerance_mm,
                      "page width %.2f mm; target %.2f mm; tolerance %.2f mm" % (
                          info["width_mm"], args.width_mm, args.width_tolerance_mm))
        else:
            add_check(checks, "pdf.width_mm", None, "MediaBox not parsed")
        add_check(checks, "pdf.font_embedding", None,
                  "complete font inspection unavailable; BaseFont=%s; FontFile streams=%s" % (
                      info.get("fonts", []), info.get("font_file_streams", 0)))
        add_check(checks, "pdf.min_font_size", None, "font size inspection unavailable")
        add_check(checks, "pdf.dpi", None, "vector format; pixel DPI not applicable")
        add_check(checks, "pdf.crop_box", None, "CropBox not evaluated; inspect final rendered page")
        add_check(checks, "pdf.page_size", None, "MediaBox only; verify final trim and crop")

    elif suffix == ".svg":
        try:
            info = svg_info(path)
        except (ET.ParseError, ValueError, OSError) as exc:
            add_check(checks, "svg.readable", False, "%s: %s" % (type(exc).__name__, exc))
            result["status"] = "failed"
            return result
        add_check(checks, "svg.readable", True, "SVG parsed")
        result.update(info)
        if info.get("width_mm") is not None:
            difference = abs(info["width_mm"] - args.width_mm)
            add_check(checks, "svg.width_mm", difference <= args.width_tolerance_mm,
                      "width %.2f mm; target %.2f mm; tolerance %.2f mm" % (
                          info["width_mm"], args.width_mm, args.width_tolerance_mm))
        else:
            add_check(checks, "svg.width_mm", None, "width attribute absent or not convertible to mm")
        add_check(checks, "svg.font_embedding", None,
                  "SVG references fonts; review renderer output and whether text is editable or converted to paths")
        add_check(checks, "svg.min_font_size", None, "font sizes may be set by CSS; inspect final render")
        add_check(checks, "svg.dpi", None, "vector format; pixel DPI not applicable")

    else:
        add_check(checks, "format.supported", None, "unsupported suffix: %s" % suffix)

    statuses = [item["status"] for item in checks]
    if "fail" in statuses:
        result["status"] = "failed"
    elif "uncheckable" in statuses:
        result["status"] = "passed_with_uncheckable"
    else:
        result["status"] = "passed"
    return result


def main():
    parser = argparse.ArgumentParser(description="Inspect exported figure dimensions and metadata.")
    parser.add_argument("--figure", action="append", required=True)
    parser.add_argument("--width-mm", type=float, required=True)
    parser.add_argument("--min-dpi", type=float, default=300.0)
    parser.add_argument("--width-tolerance-mm", type=float, default=0.5)
    parser.add_argument("--out", required=True)
    try:
        args = parser.parse_args()
    except SystemExit as exc:
        return 0 if exc.code in (0, None) else 1
    if args.width_mm <= 0 or args.min_dpi <= 0 or args.width_tolerance_mm < 0:
        print("error: width and min-dpi must be positive; width tolerance must be non-negative")
        return 1
    try:
        figures = [inspect_one(item, args) for item in args.figure]
        all_checks = [check for figure in figures for check in figure["checks"]]
        failed = sum(1 for item in all_checks if item["status"] == "fail")
        uncheckable = sum(1 for item in all_checks if item["status"] == "uncheckable")
        status = "failed" if failed else ("passed_with_uncheckable" if uncheckable else "passed")
        report = {
            "script": "inspect_export.py",
            "version": "1.3",
            "settings": {
                "width_mm": args.width_mm,
                "min_dpi": args.min_dpi,
                "width_tolerance_mm": args.width_tolerance_mm,
            },
            "figures": figures,
            "summary": {
                "figures": len(figures),
                "checks": len(all_checks),
                "failed": failed,
                "uncheckable": uncheckable,
            },
            "status": status,
            "limitations": [
                "Vector checks do not replace visual inspection at final size.",
                "PDF structural checks verify header, trailing %%EOF, last startxref target and xref table/trailer or xref-stream object; content streams, rendering, font embedding, minimum font size and CropBox are not fully parsed.",
                "PNG chunks, CRCs, IHDR fields, the zlib stream and scanline filter bytes are verified; pixel samples are not reconstructed and still require visual inspection or Pillow decoding.",
                "PNG whose inflated data exceeds 128 MiB is marked uncheckable to bound memory use.",
                "Non-PNG rasters are fully decoded with Pillow and marked uncheckable when Pillow is unavailable.",
                "SVG font sizes may be set by CSS.",
                "Unexpected internal exceptions are reported as script errors (exit 1), not as unreadable figures.",
            ],
        }
        code = 0 if status != "failed" else 2
    except Exception as exc:
        report = {
            "script": "inspect_export.py",
            "version": "1.3",
            "status": "error",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "figures": [],
        }
        code = 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("export inspection status=%s -> %s" % (report.get("status"), args.out))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
