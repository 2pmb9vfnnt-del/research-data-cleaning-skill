#!/usr/bin/env python3
"""Minimal synthetic-package regression for scope_diff.py (stdlib only).

These packages exercise the checker, not PowerPoint rendering or scientific
content. Run from any directory: python3 test_scope_diff.py
"""
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKER = HERE / "scope_diff.py"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

CT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>"""

PRES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>
  <p:sldSz cx="9144000" cy="6858000"/>
</p:presentation>"""

PRES_RELS = f"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="{PKG_REL}">
  <Relationship Id="rId1" Type="{OFFICE_REL}/slide" Target="slides/slide1.xml"/>
</Relationships>"""

SLIDE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr/>
    <p:pic>
      <p:nvPicPr><p:cNvPr id="2" name="Picture 2"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>
      <p:blipFill><a:blip r:embed="rId2"/></p:blipFill>
      <p:spPr/>
    </p:pic>
  </p:spTree></p:cSld>
</p:sld>"""


def build(path, target="../media/image1.png", image="image1.png",
          extra_rid=False, reverse=False, pretty=False, broken=False):
    if broken:
        path.write_bytes(b"not a zip package")
        return
    rows = [f'<Relationship Id="rId2" Type="{OFFICE_REL}/image" Target="{target}"/>']
    if extra_rid:
        rows.append(f'<Relationship Id="rId3" Type="{OFFICE_REL}/image" Target="{target}"/>')
    if reverse:
        rows.reverse()
    body = "\n    ".join(rows)
    if pretty:
        body = "\n    " + body + "\n"
    rels = (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<Relationships xmlns="{PKG_REL}">{body}</Relationships>').encode()
    files = {
        "[Content_Types].xml": CT_XML.encode(),
        "ppt/presentation.xml": PRES_XML.encode(),
        "ppt/_rels/presentation.xml.rels": PRES_RELS.encode(),
        "ppt/slides/slide1.xml": SLIDE_XML.encode(),
        "ppt/slides/_rels/slide1.xml.rels": rels,
        "ppt/media/" + image: b"\x89PNG\r\n\x1a\n",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def run(before, after, *extra):
    proc = subprocess.run(
        [sys.executable, str(CHECKER), str(before), str(after), *extra],
        capture_output=True, text=True)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {}
    return proc.returncode, report, proc.stderr


def expect(label, code, want, report, stderr):
    if code != want:
        raise AssertionError(f"{label}: exit {code}, want {want}; stderr={stderr}")
    if want == 0 and not report.get("ok"):
        raise AssertionError(f"{label}: zero exit without ok report")
    if want == 1 and report.get("ok") is not False:
        raise AssertionError(f"{label}: violation exit without ok=false")
    print("ok", label)


def main():
    if not CHECKER.is_file():
        print(f"missing checker: {CHECKER}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = root / "base.pptx"
        build(base)
        rel_base = root / "rel_base.pptx"
        build(rel_base, extra_rid=True)
        reordered = root / "reordered.pptx"
        build(reordered, extra_rid=True, reverse=True, pretty=True)

        code, report, err = run(rel_base, reordered)
        expect("relationship reorder/indent", code, 0, report, err)

        swapped = root / "swapped.pptx"
        build(swapped, target="../media/image2.png", image="image2.png")
        code, report, err = run(base, swapped)
        expect("unauthorized target change", code, 1, report, err)
        if not any(v.get("kind") == "slide_rels_changed"
                   for v in report.get("violations", [])):
            raise AssertionError("target change not reported as slide_rels_changed")

        code, report, err = run(base, swapped, "--allow-object", "1:2")
        expect("authorized exclusive image swap", code, 0, report, err)

        broken = root / "broken.pptx"
        build(broken, broken=True)
        code, report, err = run(base, broken)
        expect("broken package", code, 2, report, err)
    print("scope_diff minimal regression checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
