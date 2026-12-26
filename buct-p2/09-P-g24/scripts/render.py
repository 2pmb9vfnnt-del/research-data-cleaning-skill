#!/usr/bin/env python3
"""Render a PPTX through LibreOffice and Poppler; triage pages by stable page keys."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from pptx import Presentation


def write_report(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def text(value):
    return str(value).strip() if value is not None else ""


def tool_record(command, arguments):
    try:
        proc = subprocess.run([command] + arguments, capture_output=True, text=True, timeout=30)
        lines = (proc.stdout or proc.stderr or "").strip().splitlines()
        return {
            "found": True, "path": command,
            "version": lines[0] if lines else "", "exit": proc.returncode,
        }
    except Exception as exc:
        return {"found": True, "path": command, "version": "", "error": str(exc)}


def read_keys(path, expected):
    data = load(path)
    if isinstance(data, dict) and isinstance(data.get("pages"), list):
        keys = [text(page.get("page_key")) if isinstance(page, dict) else "" for page in data["pages"]]
    elif isinstance(data, list):
        keys = [text(item) for item in data]
    else:
        raise ValueError("keys source needs deck_spec.pages or a string list")
    if len(keys) != expected:
        raise ValueError("page_key count %d != deck slides %d" % (len(keys), expected))
    if any(not key for key in keys) or len(set(keys)) != len(keys):
        raise ValueError("page_key values must be non-empty and unique")
    return keys


def baseline_image(base_dir, raw):
    path = Path(str(raw))
    if path.is_file():
        return path
    return base_dir / path.name


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--deck", required=True)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--baseline-dir")
    parser.add_argument("--keys-from", help="deck_spec.json with pages[].page_key; default is slide_id")
    parser.add_argument("--soffice")
    parser.add_argument("--dpi", type=int, default=110)
    parser.add_argument("--pixel-threshold", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    deck = Path(args.deck).resolve()
    out = Path(args.outdir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"deck": str(deck), "outdir": str(out), "status": "not_run", "page_images": []}
    report_path = out / "render_report.json"

    def fail(message, code):
        report.update({"status": "failed", "error": message})
        write_report(report_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return code

    if not deck.is_file():
        return fail("deck not found", 1)

    report["deck_sha256"] = sha256(deck)
    try:
        prs = Presentation(str(deck))
        slides = len(prs.slides)
        slide_ids = [str(slide.slide_id) for slide in prs.slides]
    except Exception as exc:
        return fail("cannot read deck: " + str(exc), 1)
    report["deck_slides"] = slides

    try:
        keys = read_keys(args.keys_from, slides) if args.keys_from else slide_ids
    except Exception as exc:
        return fail("invalid page keys: " + str(exc), 1)
    report["page_keys"] = keys

    base = None
    base_dir = Path(args.baseline_dir).resolve() if args.baseline_dir else None
    if base_dir is not None:
        base_report = base_dir / "render_report.json"
        if not base_report.is_file():
            return fail("baseline render_report.json not found", 1)
        try:
            base = load(base_report)
        except Exception as exc:
            return fail("unreadable baseline report: " + str(exc), 1)
        base_keys = base.get("page_keys")
        base_images = base.get("page_images")
        if base.get("status") != "rendered" or not isinstance(base_keys, list):
            return fail("baseline report lacks rendered page_keys", 1)
        if not isinstance(base_images, list) or len(base_images) != len(base_keys):
            return fail("baseline page images do not match page_keys", 1)
        if len(set(map(str, base_keys))) != len(base_keys) or any(not text(k) for k in base_keys):
            return fail("baseline page_keys are invalid", 1)
        report["baseline_deck_sha256"] = base.get("deck_sha256")

    wanted_soffice = args.soffice or os.environ.get("SLIDEKIT_SOFFICE", "soffice")
    soffice = shutil.which(wanted_soffice)
    pdftoppm = shutil.which("pdftoppm")
    report["tools"] = {
        "soffice": tool_record(soffice, ["--version"]) if soffice else {"found": False, "wanted": wanted_soffice},
        "pdftoppm": tool_record(pdftoppm, ["-v"]) if pdftoppm else {"found": False, "wanted": "pdftoppm"},
    }
    report["dpi"] = args.dpi
    missing = [name for name, found in (("soffice", soffice), ("pdftoppm", pdftoppm)) if not found]
    if missing:
        report["missing_tools"] = missing
        return fail("required render tools unavailable", 2)

    try:
        for old in out.glob("page-*.png"):
            old.unlink()
        pdf = out / (deck.stem + ".pdf")
        if pdf.exists():
            pdf.unlink()
        with tempfile.TemporaryDirectory(prefix="slidekit-lo-") as profile:
            subprocess.run(
                [
                    soffice,
                    "-env:UserInstallation=" + Path(profile).as_uri(),
                    "--headless",
                    "--convert-to", "pdf",
                    "--outdir", str(out),
                    str(deck),
                ],
                check=True, capture_output=True, text=True, timeout=args.timeout,
            )
        if not pdf.is_file():
            raise RuntimeError("LibreOffice did not produce PDF")
        subprocess.run(
            [pdftoppm, "-png", "-r", str(args.dpi), str(pdf), str(out / "page")],
            check=True, capture_output=True, text=True, timeout=args.timeout,
        )
        pages = sorted(out.glob("page-*.png"), key=lambda item: int(item.stem.rsplit("-", 1)[1]))
        if not pages:
            raise RuntimeError("Poppler produced no page images")
        if len(pages) != slides:
            raise RuntimeError("rendered pages %d != deck slides %d" % (len(pages), slides))
        if len(pages) != len(keys):
            raise RuntimeError("rendered pages %d != page_key count %d" % (len(pages), len(keys)))
        if sha256(deck) != report["deck_sha256"]:
            raise RuntimeError("deck changed during rendering; rerun")

        report["page_images"] = [str(item) for item in pages]
        report["page_count"] = len(pages)
        report["pdf"] = str(pdf)
        report["deck_sha256"] = sha256(deck)
        report["actual_soffice"] = soffice

        pdffonts = shutil.which("pdffonts")
        if pdffonts:
            fonts = subprocess.run(
                [pdffonts, str(pdf)], check=True, capture_output=True, text=True, timeout=args.timeout
            )
            report["pdf_fonts"] = fonts.stdout.splitlines()

        if base is not None:
            from PIL import Image, ImageChops

            base_keys = [str(k) for k in base["page_keys"]]
            base_images = [str(i) for i in base["page_images"]]
            base_index = {key: index for index, key in enumerate(base_keys)}
            current, previous = set(keys), set(base_keys)
            added = [key for key in keys if key not in previous]
            removed = [key for key in base_keys if key not in current]
            common_cur = [key for key in keys if key in previous]
            common_prev = [key for key in base_keys if key in current]
            comparisons = []
            for index, (key, image_path) in enumerate(zip(keys, report["page_images"]), 1):
                if key not in base_index:
                    comparisons.append({"key": key, "page": index, "status": "added"})
                    continue
                old_position = base_index[key]
                old_path = baseline_image(base_dir, base_images[old_position])
                if not old_path.is_file():
                    raise RuntimeError("baseline page image missing for key: " + key)
                new_image = Image.open(image_path).convert("RGB")
                old_image = Image.open(old_path).convert("RGB")
                entry = {"key": key, "page": index, "baseline_page": old_position + 1, "status": "compared"}
                if new_image.size != old_image.size:
                    entry["size_mismatch"] = [list(new_image.size), list(old_image.size)]
                else:
                    delta = ImageChops.difference(old_image, new_image).convert("L")
                    mask = delta.point(lambda value: 255 if value > args.pixel_threshold else 0)
                    changed = mask.histogram()[255]
                    total = new_image.size[0] * new_image.size[1]
                    entry.update({
                        "changed_pixels": changed,
                        "changed_ratio": round(changed / total, 6),
                        "bbox": mask.getbbox(),
                    })
                comparisons.append(entry)
            report["added"] = added
            report["removed"] = removed
            report["reordered"] = common_cur != common_prev
            report["comparison"] = comparisons
            report["comparison_note"] = (
                "Pages are matched by page_key, not page number; pixel diff only locates changes."
            )
        report["status"] = "rendered"
        code = 0
    except Exception as exc:
        report.update({"status": "failed", "error": str(exc)})
        code = 3

    write_report(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
