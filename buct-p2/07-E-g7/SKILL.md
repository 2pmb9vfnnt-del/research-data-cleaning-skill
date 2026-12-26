---
name: scientific-artwork-export-preflight
description: Export a matplotlib Figure to a journal-style TIFF, PDF, or EPS requirement file with export_artwork.py, then measure the actual generated file and write a truthful preflight.json. Use when a task provides a requirements JSON, a figure script exposing make_figure(), and requires exact physical width, dpi/color/compression, white-background flattening, embedded or outlined fonts, minimum stroke widths, transparency checks, source-text preservation, and real-file preflight reporting.
---

# Scientific Artwork Export and Preflight

## When to use

Use this Skill when the task provides:

- a JSON requirements file with `file_name`, `format`, `width_mm`, `max_height_mm`, `dpi`, `color_mode`, `compression`, `transparency_allowed`, `fonts`, `min_line_width_pt`, and `max_file_size_mb`;
- a Python script defining `make_figure()` and returning a `matplotlib.figure.Figure`;
- an output directory for the figure, `preflight.json`, and `result.json`.

The runtime contract is synchronous and offline. Do not call Ghostscript, Inkscape, a TeX installation, or any external program.

## Invocation example

    python -X utf8 export_artwork.py requirements.json figure.py ./output

`export_artwork.py` is the fixed entry point at the package root. It must run without AI-generated helper code. Expected output layout:

    ./output/
      Fig2.pdf
      preflight.json
      result.json

## AI workflow

1. Read the requirements JSON and confirm `format`, `file_name`, and the font/transparency rules.
2. Run the invocation above from the package root, or run `export_artwork.py` by absolute path with the same three arguments.
3. Read `preflight.json`; its measured values must come only from the final exported file.
4. If `all_pass` is false, report the failing keys and measured values. Change the source or requirements only when the task authorises it; never edit measured values to make a failing file appear compliant.
5. Do not claim an external viewer or application was tested unless that test was actually performed.

## How to interpret the checks

- The script imports the supplied module. Run only trusted figure code. `journal` is informational. The figure is fitted proportionally to the requested physical width and height limit, with white margins. Keep target dimensions, dpi and file-size cap unchanged even on failure. A successful process exit is not a passing report.
- The exporter raises positive line widths and compensates for the final vector-page placement. It disables artist rasterization for PDF/EPS. `embed` requests non-Type-3 embedded fonts; `outline` draws glyph paths. When forbidden, partial opacity is composited per object over white. EPS always uses opaque colours. In a PDF an unused zero stroke opacity can be removed only after checking painted objects and comparing before/after renders.
- All formats: reopen the output, read format, physical dimensions and file size. All `checks` contain `required`, `measured` and boolean `pass`. `all_pass` is their conjunction. Inspect `transparency` when forbidden. `result.json` is an additional summary, not a replacement for `preflight.json`.
- TIFF: render through Agg, fit without raster enlargement, convert colour mode and apply requested compression. Read tags and pixels, compare mode and lossless decoded pixel data to the prepared canvas, compare final draw calls to source labels and positive path-stroke count, and test for blank output and edge contact. Source font coverage is checked independently; no OCR is assumed.
- PDF: inspect rendered edges, blankness, extracted spans, embedded font resources, alpha of painted paths/text, image masks, actual stroke widths and effective image dpi. Compare embedded text with source alphanumeric multiplicities, including parsed math glyphs. Outlines require no fonts or extracted text; this does not prove each glyph is legible.
- EPS: check page structure, graphics state and stroke widths, font resources and glyph references, and effective image placement dpi for Matplotlib-style image commands. Compare embedded glyph runs to the source, consuming each match once. Draw operators and font resources are structural evidence, not proof of visual rendering or text extraction in a particular viewer. The parser is specific to Matplotlib output, not a PostScript interpreter.

## Limits

A baseline is collected from the supplied Figure before final export. Font fallback, ligatures, automatic tick selection, or changing layout across renderers may cause conservative failures. Counting labels and paths does not certify every individual marker, collection or position. Matching pixels after TIFF encoding cannot detect errors already present in the rendered canvas. Edge tests cannot rule out internal overlaps. Native bitmap detail cannot be restored by resampling. Extreme images may exceed memory, time or size limits. No external renderer, network or runtime AI is required.

### White-background compositing

Patch/Collection getters typically already contain the artist opacity. For an explicit scalar or per-element alpha, use it as an override, not a second multiplier. Preserve absent paint. Resolve colour-mapped collections before freezing their colours, remove alpha, write the equivalent opaque values and read them back against the independent expression `1 - (1 - rgb) * alpha`. Conversion errors fail `content_integrity` and hence `all_pass`. This is an object-level consistency check in addition to file inspection, not an oracle for the appearance of arbitrary overlapping artwork. The per-element reset fallback depends on Matplotlib's array setter. Test new backends with known colour swatches before relying on them.

For AxesImage, unlike Patch face colours, multiply the source pixel opacity by the scalar or 2D image opacity before blending onto white. Resolve scalar rasters through their original colour mapping first. This freezes partially transparent scalar fields as RGB before interpolation; interpolated edges may differ. Suppress PDF image grouping when alpha is prohibited so gaps between separate images do not create soft masks. A failed conversion blocks the integrity check. An exception before export propagates instead of reporting fabricated measurements.

For Line2D, snapshot line, marker face, alternate face, edge and optional gap colours before any writes. Resolve artist alpha as an override. Auto edges use line RGB with non-absent face opacity (the auto flag depends on Matplotlib's private marker-edge attribute). Read back each converted property before export; a mismatch blocks content integrity. This cannot establish final visibility under overlapping elements.