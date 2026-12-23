#!/usr/bin/env python3
"""Delivery gate: input probes, transactional publish, structured failure classes."""
import argparse, copy, hashlib, json, re, shutil, subprocess, sys, uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECK, FINALIZE = HERE / "deck.py", HERE / "finalize.py"
SKILL_VERSION = "1.7.0"
DEFAULT_PAGE_TYPES = ("cover", "conclusion")
PUBLISHED = ("result.json", "plan.json", "presentation.pptx", "presentation.pdf", "pages",
             "page_map.json", "coverage.json", "contract.json", "validation.json",
             "changes.jsonl", "build_manifest.json", "render_manifest.json",
             "template_map.json", "page_reviews.json")
MUTATIONS = {"replace_text", "place_image", "delete_shape", "delete_placeholder",
             "remove_empty_placeholder", "add_slide", "replace_picture_placeholder", "set_notes"}
MISSING_CODES = {"case_unreadable", "template_missing", "template_unreadable",
                 "source_ref_file_missing", "source_ref_unreadable", "image_missing",
                 "image_unreadable", "task_ref_file_missing", "task_ref_unreadable"}
UNCERTAIN_CODES = {"render_unverified", "page_reviews_unverified", "review_basis_missing",
                   "renderer_missing", "render_failed"}
REQUIRED_MODULES = (("pptx", "python-pptx"), ("PIL", "Pillow"),
                    ("lxml", "lxml"), ("fitz", "PyMuPDF"))
BASIS_KEYS = ("facts", "numbers", "figure_refs")
TEXT_SUFFIX = {".md", ".txt", ".json", ".csv", ".tsv", ".tex", ".yaml", ".yml"}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


def dump(path, obj):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def safe_json(path, default=None):
    try:
        if path is None:
            return default
        p = Path(path)
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default
    except Exception:
        return default


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_text(path):
    try:
        p = Path(path)
        return p.read_text(encoding="utf-8") if p.is_file() else ""
    except Exception:
        return ""


def read_events(path):
    out = []
    for line in read_text(path).splitlines():
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def rel_path(value, root):
    p = Path(str(value))
    return (p if p.is_absolute() else Path(root) / p).resolve()


def append_event(directory, event, **kw):
    try:
        with open(Path(directory) / "changes.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now_iso(), "event": event, **kw},
                               ensure_ascii=False) + "\n")
    except Exception:
        pass


def call(script, args):
    return subprocess.call([sys.executable, str(script), *[str(a) for a in args]])


def quarantine_files(directory, names, tag):
    """Move every listed existing item into one fresh quarantine dir; never deletes."""
    d = Path(directory); q = None; moved = []
    for n in names:
        p = d / n
        if not p.exists():
            continue
        if q is None:
            q = d / "quarantine" / (tag + "-" + stamp())
            q.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(q / n)); moved.append(n)
    return moved


def theme_info(master):
    try:
        from pptx.opc.constants import RELATIONSHIP_TYPE as RT
        root = ET.fromstring(master.part.part_related_by(RT.THEME).blob)
    except Exception:
        return {}
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    out = {}
    fs = root.find(".//a:fontScheme", ns)
    if fs is not None:
        for tag in ("majorFont", "minorFont"):
            n = fs.find("a:" + tag, ns)
            if n is not None:
                out[tag] = {k: (n.find("a:" + k, ns).get("typeface")
                                if n.find("a:" + k, ns) is not None else None)
                            for k in ("latin", "ea", "cs")}
    cs = root.find(".//a:clrScheme", ns)
    if cs is not None:
        colors = {}
        for c in list(cs):
            child = c[0] if len(c) else None
            if child is not None:
                colors[c.tag.split("}")[-1]] = child.get("val") or child.get("lastClr")
        out["colors"] = colors
    return out


def typeface_names(pptx_path):
    try:
        from pptx import Presentation
        prs = Presentation(str(pptx_path))
    except Exception:
        return None
    names = set()
    blobs = [m.part.blob for m in prs.slide_masters]
    for m in prs.slide_masters:
        try:
            t = theme_info(m)
        except Exception:
            t = {}
        for key in ("majorFont", "minorFont"):
            for v in (t.get(key) or {}).values():
                if v and not str(v).startswith("+"):
                    names.add(str(v).strip())
        blobs += [l.part.blob for l in m.slide_layouts]
    blobs += [s.part.blob for s in prs.slides]
    for blob in blobs:
        text = blob.decode("utf-8", "ignore") if isinstance(blob, bytes) else str(blob)
        for hit in re.findall(r'typeface="([^"]{1,80})"', text):
            hit = hit.strip()
            if hit and not hit.startswith("+"):
                names.add(hit)
    return sorted(names)


def font_preflight(pptx_path):
    req = typeface_names(pptx_path)
    out = {"required": req or [], "missing": [], "status": "unverifiable",
           "tool": shutil.which("fc-list"),
           "note": "family match only; glyph substitution and embedding are not certified"}
    if req is None:
        out["note"] = "pptx could not be opened for font inspection"
        return out
    fc = out["tool"]
    if not fc:
        return out
    try:
        proc = subprocess.run([fc, "--format", "%{family}\n"],
                              capture_output=True, text=True, timeout=20)
        fams = {f.strip().lower() for line in (proc.stdout or "").splitlines()
                for f in line.split(",")}
        miss = [n for n in req if n.lower() not in fams]
        out.update({"missing": miss, "available_families": len(fams),
                    "status": "pass" if not miss else "missing"})
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def font_report(pptx_path, pdf_fonts):
    req = typeface_names(pptx_path) or []
    pdf = [str(f) for f in (pdf_fonts or [])]
    norm = [f.split("+")[-1].lower().replace(" ", "") for f in pdf]
    found = [t for t in req if any(t.lower().replace(" ", "") in p for p in norm)]
    absent = [t for t in req if t not in found]
    return {"theme_or_explicit_fonts": req, "pdf_fonts": sorted(pdf),
            "found_in_pdf": found, "absent_in_pdf": absent,
            "status": "differs" if absent else ("pass" if req else "unverifiable"),
            "note": "name match only; substitution, fallback and glyph loss need page review"}


def probe_modules():
    found, missing = {}, []
    for mod, pkg in REQUIRED_MODULES:
        try:
            m = __import__(mod)
            found[pkg] = getattr(m, "__version__", None) or getattr(m, "version", None)
        except Exception as exc:
            missing.append({"module": mod, "package": pkg,
                            "error": f"{type(exc).__name__}: {exc}"})
    return {"found": found, "missing": missing}


def renderer_info():
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    return {"path": exe, "available": bool(exe)}


def pptx_readable(path):
    try:
        from pptx import Presentation
        Presentation(str(path))
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def probe_ref(path, page=None):
    """Real readability probe. Returns None when OK/undeterminable, else reason."""
    path = Path(path)
    if not path.is_file():
        return f"missing: {path}"
    suf = path.suffix.lower()
    if suf == ".pdf":
        try:
            import fitz
        except Exception:
            return None
        try:
            with fitz.open(str(path)) as doc:
                n = doc.page_count
                if n < 1:
                    return f"PDF has no pages: {path}"
                target = int(page) if isinstance(page, int) and page > 0 else 1
                if target > n:
                    return f"page {target} exceeds {n} pages: {path}"
                pg = doc.load_page(target - 1)
                pg.get_text("text")
                pg.get_pixmap(dpi=8)
            return None
        except Exception as exc:
            return f"PDF unreadable: {path} ({type(exc).__name__}: {exc})"
    if suf in {".pptx", ".potx", ".pptm"}:
        try:
            from pptx import Presentation
        except Exception:
            return None
        try:
            Presentation(str(path))
        except Exception as exc:
            return f"pptx unreadable: {path} ({type(exc).__name__}: {exc})"
        return None
    if suf in TEXT_SUFFIX:
        try:
            text = path.read_text(encoding="utf-8")
        except Exception as exc:
            return f"text unreadable: {path} ({type(exc).__name__})"
        if not text.strip():
            return f"empty text file: {path}"
    return None


def write_failure_result(case_path, dest, stage, code, detail,
                         category="runtime_failure", run_dir=None, plan_path=None):
    dest = Path(dest).resolve()
    try:
        dest.mkdir(parents=True, exist_ok=True)
        if not run_dir or dest != Path(run_dir).resolve():
            quarantine_files(dest, PUBLISHED, "failclose")
    except Exception as exc:
        print(f"failclose cannot prepare {dest}: {exc}", file=sys.stderr)
        return {}
    case = safe_json(case_path, {}) or {}
    plan = safe_json(plan_path, {}) or {}
    cid = str(case.get("case_id") or plan.get("case_id") or "UNKNOWN-CASE")
    contract = case.get("output_contract")
    result = copy.deepcopy(contract) if isinstance(contract, dict) else {}
    result.update({
        "case_id": cid, "status": "failed", "classification": category,
        "main_result": {"produced": False, "stage": stage, "reason": detail},
        "sources": [], "uncertainty": {"plan": [], "pages": {},
            "unverified": ["presentation, export and page review stopped at " + stage]},
        "issues": [{"code": code, "detail": detail, "blocking": True, "stage": stage}],
        "page_reviews": {"status": "not_run", "path": None,
                         "reasons": ["run stopped at " + stage], "deviations": []},
        "run": {"failclosed_at": now_iso(), "stage": stage, "skill_version": SKILL_VERSION,
                "run_dir": str(Path(run_dir).resolve()) if run_dir else None,
                "dest": str(dest), "metrics": {}},
        "validation": {"failclose": {"stage": stage, "code": code, "category": category,
                                     "at": now_iso(),
                                     "contract_preserved": isinstance(contract, dict)}}})
    try:
        dump(dest / "result.json", result)
        print(f"failclosed {dest / 'result.json'} classification={category} stage={stage}",
              file=sys.stderr)
    except Exception as exc:
        print(f"failclose write failed: {exc}", file=sys.stderr)
    return result


def image_problem(path):
    if not path.is_file():
        return "image_missing", f"image missing: {path}"
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        return "image_unreadable", f"image must be PNG/JPEG: {path}"
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.verify()
    except Exception as exc:
        return "image_unreadable", f"image unreadable: {path} ({type(exc).__name__}: {exc})"
    return None


def input_problems(plan_path, sources, case_path):
    probs = []
    if not isinstance(safe_json(case_path, None), dict):
        probs.append(("case_unreadable", f"cannot read case.json: {case_path}"))
    plan = safe_json(plan_path, None)
    if not isinstance(plan, dict):
        return probs
    src = Path(sources).resolve()

    def require(rel, code, page=None):
        if not str(rel or "").strip():
            probs.append((code, "required path is empty")); return
        msg = probe_ref(rel_path(rel, src), page)
        if msg:
            probs.append((code, msg))

    require(plan.get("base_pptx"), "template_missing")
    tr = plan.get("task_refs") if isinstance(plan.get("task_refs"), dict) else {}
    for key in ("audience", "duration_min", "expected_slides"):
        if isinstance(tr.get(key), dict):
            require(tr[key].get("file"), "task_ref_unreadable", tr[key].get("page"))
    for c in plan.get("slides") if isinstance(plan.get("slides"), list) else []:
        if not isinstance(c, dict):
            continue
        for r in c.get("source_refs") or []:
            if isinstance(r, dict) and str(r.get("file", "")).strip():
                require(r.get("file"), "source_ref_unreadable", r.get("page"))
        for im in c.get("images") or []:
            if not isinstance(im, dict):
                continue
            if str(im.get("path", "")).strip():
                prob = image_problem(rel_path(im["path"], src))
                if prob:
                    probs.append(prob)
            ref = im.get("source_ref")
            if isinstance(ref, dict) and str(ref.get("file", "")).strip():
                require(ref.get("file"), "source_ref_unreadable", ref.get("page"))
    return probs


def normalize_plan(src, dest_dir):
    plan = safe_json(src, None)
    if not isinstance(plan, dict):
        return str(src)
    constraints = plan.get("constraints")
    if not isinstance(constraints, dict):
        constraints = {}; plan["constraints"] = constraints
    raw = constraints.get("required_page_types")
    req = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []
    if not req:
        constraints["required_page_types"] = list(DEFAULT_PAGE_TYPES)
    try:
        p = Path(dest_dir) / "plan.normalized.json"
        dump(p, plan); return str(p)
    except Exception:
        return str(src)


def recover_checkpoint(out, plan, case_path=None):
    """Accept a re-openable checkpoint with 1..expected completed pages; always partial."""
    out = Path(out)
    man = safe_json(out / "build_manifest.json", {}) or {}
    run_id = str(man.get("run_id", "")) if isinstance(man, dict) else ""
    rd = out / "runs" / run_id if run_id else None
    if not rd or not rd.is_dir():
        runs = sorted(p for p in (out / "runs").glob("*") if p.is_dir()) \
            if (out / "runs").is_dir() else []
        rd = runs[-1] if runs else None
    if rd is None or not (rd / "checkpoint.pptx").is_file():
        return None
    try:
        from pptx import Presentation
        prs = Presentation(str(rd / "checkpoint.pptx"))
        count = len(prs.slides)
    except Exception:
        return None
    if count < 1:
        return None
    plan = plan if isinstance(plan, dict) else {}
    expected = int(plan.get("expected_slides", 0) or 0)
    if expected and count > expected:
        return None
    shutil.copy2(rd / "checkpoint.pptx", out / "presentation.pptx")
    case = safe_json(case_path, {}) if case_path else {}
    cid = str((case or {}).get("case_id") or plan.get("case_id") or "")
    pm = safe_json(rd / "page_map.partial.json", None)
    rows = pm.get("slides") if isinstance(pm, dict) and isinstance(pm.get("slides"), list) else []
    if len(rows) != count:
        plan_slides = plan.get("slides") if isinstance(plan.get("slides"), list) else []
        rows = []
        for idx, slide in enumerate(prs.slides):
            cfg = plan_slides[idx] if idx < len(plan_slides) \
                and isinstance(plan_slides[idx], dict) else {}
            layout, master = slide.slide_layout, slide.slide_layout.slide_master
            rows.append({
                "slide": str(cfg.get("id") or f"recovered-{idx + 1}"),
                "page_type": cfg.get("page_type"), "claim": cfg.get("claim", ""),
                "structural": bool(cfg.get("structural", False)),
                "source_refs": cfg.get("source_refs", []), "notes": cfg.get("notes", ""),
                "master_index": list(prs.slide_masters).index(master) + 1,
                "master_part": str(master.part.partname), "layout": layout.name,
                "layout_part": str(layout.part.partname),
                "objects": [], "retained_objects": [],
                "recovered_from_checkpoint": True})
    pm_out = {"case_id": cid, "run_id": rd.name, "task_refs": plan.get("task_refs", {}),
              "status": "partial", "recovered_from_checkpoint": rd.name,
              "recovered_slides": count, "expected_slides": expected, "slides": rows}
    dump(out / "page_map.json", pm_out)
    if isinstance(man, dict):
        if man.get("status") in (None, "pass", "running"):
            man["status"] = "failed"
        man["recovered_from_checkpoint"] = rd.name
        man["recovered_slides"] = count
        man["partial_recovery"] = True
        man["completed_slides"] = [r.get("slide") for r in rows if isinstance(r, dict)]
        dump(out / "build_manifest.json", man)
        dump(rd / "build_manifest.json", man)
    append_event(out, "recovered_checkpoint", run_id=rd.name, slides=count,
                 expected=expected, partial=count != expected)
    return {"slides": count, "expected": expected, "checkpoint": rd.name,
            "partial": count != expected, "page_map_slides": len(rows)}


def task_refs_hashed(plan, base):
    rows = []
    tr = plan.get("task_refs") if isinstance(plan.get("task_refs"), dict) else {}
    base = Path(base)
    for key in ("audience", "duration_min", "expected_slides"):
        r = tr.get(key)
        if not isinstance(r, dict) or not str(r.get("file", "")).strip():
            continue
        p = rel_path(r["file"], base)
        rows.append({"key": key, "path": str(p), "exists": p.is_file(),
                     "sha256": sha_file(p) if p.is_file() else None})
    return rows


def enrich_build(out, plan, case_path):
    rows = task_refs_hashed(plan, Path(case_path).resolve().parent)
    man = safe_json(Path(out) / "build_manifest.json", None)
    if isinstance(man, dict):
        man.setdefault("inputs", {})["task_refs"] = rows
        dump(Path(out) / "build_manifest.json", man)
        rid = str(man.get("run_id", ""))
        if rid and (Path(out) / "runs" / rid).is_dir():
            dump(Path(out) / "runs" / rid / "build_manifest.json", man)
    val = safe_json(Path(out) / "validation.json", None)
    if isinstance(val, dict):
        val.setdefault("inputs", {})["task_refs"] = rows
        dump(Path(out) / "validation.json", val)


def plan_types(plan):
    raw_slides = plan.get("slides") if isinstance(plan.get("slides"), list) else []
    types = [str(s.get("page_type", "")).strip() for s in raw_slides if isinstance(s, dict)]
    constraints = plan.get("constraints") if isinstance(plan.get("constraints"), dict) else {}
    raw = constraints.get("required_page_types")
    req = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []
    if not req:
        req = list(DEFAULT_PAGE_TYPES)
    missing = sorted(set(req) - set(types))
    order = []
    if "cover" in req and (not types or types[0] != "cover"):
        order.append("cover must be the first slide")
    if "conclusion" in req and (not types or types[-1] != "conclusion"):
        order.append("conclusion must be the last slide")
    return req, types, missing, order


def type_issues(plan):
    req, types, missing, order = plan_types(plan)
    issues = []
    if missing:
        issues.append({"code": "page_types_missing",
                       "detail": "required page types not built: " + ", ".join(missing),
                       "blocking": True})
    if order:
        issues.append({"code": "page_type_order", "detail": "; ".join(order),
                       "blocking": True})
    return issues


def patch_build(out, plan):
    issues = type_issues(plan)
    if not issues:
        return False
    man = safe_json(out / "build_manifest.json", None)
    if isinstance(man, dict):
        if man.get("status") == "pass":
            man["status"] = "incomplete"
        man["page_type_issues"] = issues
        dump(out / "build_manifest.json", man)
        rid = str(man.get("run_id", ""))
        if rid and (out / "runs" / rid).is_dir():
            dump(out / "runs" / rid / "build_manifest.json", man)
    val = safe_json(out / "validation.json", None)
    if isinstance(val, dict) and isinstance(val.get("build"), dict):
        if val["build"].get("status") == "pass":
            val["build"]["status"] = "incomplete"
        val["build"]["page_type_issues"] = issues
        dump(out / "validation.json", val)
    cov = safe_json(out / "coverage.json", None)
    if isinstance(cov, dict):
        req, types, missing, order = plan_types(plan)
        cov.update({"required_page_types": req, "found_page_types": sorted(set(types)),
                    "missing_page_types": missing, "page_type_order_issues": order})
        if missing or order:
            cov["status"] = "incomplete"
        dump(out / "coverage.json", cov)
    append_event(out, "page_type_gate_build", issues=[i["code"] for i in issues])
    return True


def input_signature(plan, case_path, sources):
    parts = []
    if isinstance(plan, dict):
        parts.append("plan:" + json.dumps(plan, ensure_ascii=False, sort_keys=True))
        if plan.get("base_pptx"):
            p = rel_path(plan["base_pptx"], sources)
            parts.append("base:" + (sha_file(p) if p.is_file() else "missing:" + str(p)))
    cp = Path(case_path)
    parts.append("case:" + (sha_file(cp) if cp.is_file() else "missing:" + str(cp)))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def inspect(a):
    base = Path(a.base)
    if not base.is_file():
        write_failure_result(a.case, a.dest, "inspect", "template_missing",
                             f"template not found or not a file: {a.base}",
                             "missing_material")
        return 2
    mods, rend = probe_modules(), renderer_info()
    if mods["missing"]:
        detail = "required Python modules unavailable: " + ", ".join(
            f"{m['package']} ({m['error']})" for m in mods["missing"])
        write_failure_result(a.case, a.dest, "inspect", "dependency_missing",
                             detail, "runtime_failure")
        return 2
    proc = subprocess.run([sys.executable, str(DECK), "inspect", "--base", a.base,
                           "--out", a.out], capture_output=True, text=True)
    if proc.returncode != 0:
        ok, err = pptx_readable(base)
        if not ok:
            write_failure_result(a.case, a.dest, "inspect", "template_unreadable",
                                 f"template cannot be opened: {err}", "missing_material")
        else:
            write_failure_result(a.case, a.dest, "inspect", "inspect_failed",
                                 ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-1200:],
                                 "runtime_failure")
        return proc.returncode or 2
    tm = safe_json(a.out, None)
    if isinstance(tm, dict):
        tm["font_preflight"] = font_preflight(a.base)
        tm["tool_preflight"] = {"modules": mods["found"], "renderer": rend}
        dump(a.out, tm)
    return 0


def run_finalize(run, dest, plan, case_path):
    """Transaction: isolate dest, run finalize, accept only exit code and a fresh result."""
    run, dest = Path(run).resolve(), Path(dest).resolve()
    if dest != run:
        quarantine_files(dest, PUBLISHED, "prepublish")
    quarantine_files(run, ("result.json",), "prefinalize")
    rc = call(FINALIZE, ["--run-dir", run, "--plan", plan, "--case", case_path,
                         "--dest", dest])
    plan_snap = safe_json(run / "plan.json", {}) or {}
    case = safe_json(case_path, {}) or {}
    cid = str(case.get("case_id") or (plan_snap.get("case_id") if isinstance(plan_snap, dict) else "") or "")
    res = safe_json(dest / "result.json", None)
    if isinstance(res, dict) and cid and str(res.get("case_id", "")) != cid:
        res = None
    if not isinstance(res, dict) and dest != run:
        res = safe_json(run / "result.json", None)
        if isinstance(res, dict) and cid and str(res.get("case_id", "")) != cid:
            res = None
    if rc not in (0, 1) or not isinstance(res, dict):
        return (rc if rc else 2), None, cid
    return rc, res, cid


def build(a):
    out = Path(a.out_dir).resolve(); out.mkdir(parents=True, exist_ok=True)
    old_log = read_text(out / "changes.jsonl")
    quarantine_files(out, ("plan.json", "result.json"), "prebuild")
    norm = normalize_plan(a.plan, out)
    plan_orig = safe_json(a.plan, None)
    rc = call(DECK, ["build", "--plan", norm, "--sources", a.sources,
                     "--case", a.case, "--out-dir", out])
    new_log = read_text(out / "changes.jsonl")
    if old_log or new_log:
        (out / "changes.jsonl").write_text(old_log + new_log, encoding="utf-8")
    plan_norm = safe_json(norm, None)
    sig = input_signature(plan_norm if isinstance(plan_norm, dict) else {}, a.case, a.sources)
    append_event(out, "lineage", signature=sig, origin="build")
    plan = plan_orig if isinstance(plan_orig, dict) else plan_norm
    if isinstance(plan, dict) and patch_build(out, plan) and rc == 0:
        rc = 1
    man = safe_json(out / "build_manifest.json", {}) or {}
    run_id = str(man.get("run_id", "")) if isinstance(man, dict) else ""
    snap = out / "runs" / run_id / "plan.json"
    if (out / "presentation.pptx").is_file() and snap.is_file():
        tmp = out / "plan.json.tmp"; shutil.copy2(snap, tmp); tmp.replace(out / "plan.json")
    plan_full = plan_norm if isinstance(plan_norm, dict) else (
        plan if isinstance(plan, dict) else {})
    if (out / "presentation.pptx").is_file() and plan_full:
        enrich_build(out, plan_full, a.case)
    pptx = out / "presentation.pptx"
    recovered = None
    if rc != 0 and not pptx.is_file():
        recovered = recover_checkpoint(out, plan_full, a.case)
        if recovered:
            pptx = out / "presentation.pptx"
            if not (out / "plan.json").is_file() and Path(norm).is_file():
                shutil.copy2(norm, out / "plan.json")
            append_event(out, "build_recovered", checkpoint=pptx,
                         slides=recovered["slides"], expected=recovered["expected"])
    if rc != 0 and pptx.is_file():
        published = False
        if (out / "plan.json").is_file():
            frc, res, cid = run_finalize(out, a.dest, norm, a.case)
            if res is not None:
                if recovered:
                    add_issue(out, a.dest, {
                        "code": "checkpoint_recovery", "blocking": True,
                        "detail": ("build stopped before completion; recovered %d/%d "
                                   "completed pages from checkpoint %s and forced partial"
                                   % (recovered["slides"], recovered["expected"],
                                      recovered["checkpoint"]))})
                augment(out, a.dest); published = True
        if not published:
            write_failure_result(a.case, a.dest, "build", "build_incomplete",
                                 "build stopped before completion while a deck exists",
                                 "runtime_failure", out, a.plan)
        return rc if rc else 1
    if rc != 0:
        val = safe_json(out / "validation.json", {}) or {}
        err = ((val.get("build") or {}).get("error") if isinstance(val, dict) else None) \
            or "build did not produce presentation.pptx"
        probs = input_problems(norm, a.sources, a.case)
        if probs:
            code, detail = probs[0]
            write_failure_result(a.case, a.dest, "build", code,
                                 f"{err}; input diagnosis: {detail}",
                                 "missing_material", out, a.plan)
        else:
            write_failure_result(a.case, a.dest, "build", "build_failed", err,
                                 "runtime_failure", out, a.plan)
        return rc
    return rc


def invalidate_render(out, reason):
    q = Path(out) / "quarantine" / ("renderinv-" + stamp()); q.mkdir(parents=True, exist_ok=True)
    moved = []
    for n in ("presentation.pdf", "pages", "page_reviews.json"):
        p = Path(out) / n
        if p.exists():
            shutil.move(str(p), str(q / n)); moved.append(n)
    rm = safe_json(Path(out) / "render_manifest.json", None)
    if not (isinstance(rm, dict) and rm.get("status") == "fail"):
        p = Path(out) / "render_manifest.json"
        if p.exists():
            shutil.move(str(p), str(q / p.name)); moved.append(p.name)
    append_event(out, "render_invalidated", reason=reason, moved=moved)


def manual_publish(out, dest, case_path, code, detail, category, stage="render"):
    """Publish only verified run artifacts; every other published name is quarantined."""
    out, dest = Path(out).resolve(), Path(dest).resolve()
    if dest != out:
        dest.mkdir(parents=True, exist_ok=True)
        quarantine_files(dest, PUBLISHED, "manual")
    copied, main = [], {}
    for n in ("plan.json", "presentation.pptx", "page_map.json", "build_manifest.json",
              "changes.jsonl", "template_map.json"):
        p = out / n
        if p.is_file():
            shutil.copy2(p, dest / n); copied.append(n)
            if n == "presentation.pptx":
                main["pptx"] = {"path": n, "sha256": sha_file(p)}
            elif n in ("plan.json", "page_map.json"):
                main[n.split(".")[0]] = n
    rm = safe_json(out / "render_manifest.json", None)
    if isinstance(rm, dict) and rm.get("status") != "pass":
        rm = dict(rm)
        rm.update({"pdf": None, "pages_dir": None})
        for k in ("pdf_sha256", "pages_sha256"):
            rm.pop(k, None)
        dump(dest / "render_manifest.json", rm)
    val = safe_json(out / "validation.json", None)
    if isinstance(val, dict):
        val = copy.deepcopy(val)
        r = val.get("render")
        if isinstance(r, dict) and r.get("status") == "pass":
            r = dict(r)
            r.update({"status": "fail", "pdf": None, "pages_dir": None,
                      "error": "render artifacts were not published: " + code})
            val["render"] = r
        val["unverified"] = sorted(set(val.get("unverified") or []) | {
            "render and page review not verified in this publication"})
        dump(dest / "validation.json", val)
        copied.append("validation.json")
    case = safe_json(case_path, {}) or {}
    contract = case.get("output_contract")
    result = copy.deepcopy(contract) if isinstance(contract, dict) else {}
    has_pptx = "presentation.pptx" in copied
    result.update({
        "case_id": str(case.get("case_id") or "UNKNOWN-CASE"),
        "status": "partial" if has_pptx else "failed",
        "classification": category, "main_result": main, "sources": [],
        "uncertainty": {"plan": [], "pages": {},
                        "unverified": ["render and page review not run: " + code]},
        "issues": [{"code": code, "detail": detail, "blocking": True, "stage": stage}],
        "page_reviews": {"status": "not_run", "path": None,
                         "reasons": [detail], "deviations": []},
        "run": {"manual_publish": True, "at": now_iso(), "skill_version": SKILL_VERSION,
                "run_dir": str(out), "dest": str(dest), "metrics": {}},
        "validation": {"render": {"status": "not_run", "error": detail},
                       "unverifiable": ["render and page review"]}})
    dump(dest / "result.json", result)
    if dest != out:
        dump(out / "result.json", result)
    return result


def publish_partial(a, stage, code, detail, category, rc=2):
    out, dest = Path(a.out_dir).resolve(), Path(a.dest).resolve()
    invalidate_render(out, code)
    issue = {"code": code, "detail": detail, "blocking": True, "stage": stage}
    if (out / "presentation.pptx").is_file() and (out / "plan.json").is_file() \
            and not probe_modules()["missing"]:
        norm = normalize_plan(out / "plan.json", out)
        frc, res, cid = run_finalize(out, dest, norm, a.case)
        if res is not None:
            add_issue(out, dest, issue)
            augment(out, dest)
            final = safe_json((dest if dest != out else out) / "result.json", {}) or {}
            status = final.get("status")
            return 0 if status == "complete" else (1 if status == "partial" else 2)
    if (out / "presentation.pptx").is_file():
        manual_publish(out, dest, a.case, code, detail, category, stage=stage)
        augment(out, dest)
        return 1
    write_failure_result(a.case, dest, stage, code, detail, category, out, out / "plan.json")
    return rc


def render(a):
    out = Path(a.out_dir).resolve()
    mods, rend = probe_modules(), renderer_info()
    if mods["missing"]:
        detail = "required Python modules unavailable: " + ", ".join(
            f"{m['package']} ({m['error']})" for m in mods["missing"])
        return publish_partial(a, "render", "dependency_missing", detail, "runtime_failure")
    if not rend["available"]:
        return publish_partial(a, "render", "renderer_missing",
                               "LibreOffice soffice/libreoffice not found", "unverifiable")
    pptx = Path(a.pptx)
    if not pptx.is_file():
        write_failure_result(a.case, a.dest, "render", "pptx_missing",
                             f"pptx missing: {pptx}", "runtime_failure",
                             out, out / "plan.json")
        return 2
    ok, err = pptx_readable(pptx)
    if not ok:
        write_failure_result(a.case, a.dest, "render", "pptx_unreadable",
                             f"pptx unreadable: {err}", "runtime_failure",
                             out, out / "plan.json")
        return 2
    args = ["render", "--pptx", a.pptx, "--out-dir", out]
    if a.page_map:
        args += ["--page-map", a.page_map]
    rc = call(DECK, args)
    if rc == 0:
        rm = safe_json(out / "render_manifest.json", None)
        pdf = out / "presentation.pdf"
        if isinstance(rm, dict) and rm.get("status") == "pass" and pdf.is_file():
            rm["pdf_sha256"] = sha_file(pdf)
            rm["font_report"] = font_report(a.pptx, rm.get("fonts"))
            dump(out / "render_manifest.json", rm)
            rd = out / "runs" / str(rm.get("run_id", ""))
            if rd.is_dir():
                dump(rd / "render_manifest.json", rm)
            val = safe_json(out / "validation.json", None)
            if isinstance(val, dict) and isinstance(val.get("render"), dict):
                val["render"]["font_report"] = rm["font_report"]
                dump(out / "validation.json", val)
            return 0
        return publish_partial(a, "render", "render_failed",
                               "render returned success without verified PDF", "unverifiable")
    rm = safe_json(out / "render_manifest.json", {}) or {}
    detail = (rm.get("error") if isinstance(rm, dict) else None) or "render failed"
    return publish_partial(a, "render", "render_failed", detail, "unverifiable", rc or 2)


def fail(a):
    write_failure_result(a.case, a.dest, a.stage, a.code, a.detail,
                         a.category or "runtime_failure")
    return 2


def parse_ts(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def metrics(run):
    all_events = read_events(Path(run) / "changes.jsonl")
    result = safe_json(Path(run) / "result.json", {}) or {}
    cid = str(result.get("case_id") or "")
    if not cid:
        for e in reversed(all_events):
            if e.get("event") == "start" and e.get("case_id"):
                cid = str(e["case_id"]); break
    events = all_events
    if cid:
        scoped, active = [], None
        for e in all_events:
            if e.get("event") == "start" and e.get("case_id"):
                active = str(e["case_id"])
            if active == cid:
                scoped.append(e)
        if scoped:
            events = scoped
    lineages = [e for e in events if e.get("event") == "lineage"]
    starts = [i for i, e in enumerate(events) if e.get("event") == "start"]
    chain = events[starts[-1]:] if starts else events

    def total(start_ev, end_ev):
        sec, t0 = 0.0, None
        for e in chain:
            t = parse_ts(e.get("ts"))
            if e.get("event") == start_ev:
                t0 = t
            elif e.get("event") == end_ev and t0 and t:
                sec += max(0.0, (t - t0).total_seconds()); t0 = None
        return round(sec, 3)

    first_render = next((i for i, e in enumerate(events)
                         if e.get("event") == "render_finished"), None)
    rework = []
    if first_render is not None:
        rework = sorted({str(e["slide"]) for e in events[first_render + 1:]
                         if e.get("slide") and e.get("event") in MUTATIONS})
    rv = safe_json(Path(run) / "page_reviews.json", {}) or {}
    slides = rv.get("slides") if isinstance(rv, dict) and isinstance(rv.get("slides"), list) else []
    mm = rv.get("manual_minutes") if isinstance(rv, dict) else None
    manual_minutes = float(mm) if isinstance(mm, (int, float)) and not isinstance(mm, bool) else None
    first_ts = parse_ts(chain[0].get("ts")) if chain else None
    last_ts = parse_ts(chain[-1].get("ts")) if chain else None
    log_sec = max(0.0, (last_ts - first_ts).total_seconds()) if first_ts and last_ts else None
    return {"build_seconds": total("start", "build_finished"),
            "render_seconds": total("render_started", "render_finished"),
            "log_seconds": round(log_sec, 3) if log_sec is not None else None,
            "history_events": len(events), "log_events": len(all_events),
            "lineage_events": len(lineages), "chain_events": len(chain),
            "lineage_id": lineages[-1].get("signature") if lineages else None,
            "manual_review_pages": len(slides), "manual_review_checks": len(slides) * 7,
            "manual_review_minutes": manual_minutes,
            "rework_pages": len(rework), "rework_page_ids": rework,
            "rework_basis": "case history after first render_finished; plan revisions included"}


def classify_result(result):
    status = str(result.get("status", ""))
    codes = {str(i.get("code")) for i in result.get("issues", []) if isinstance(i, dict)}
    if status == "complete":
        return "complete"
    if status == "partial":
        if codes & {"dependency_missing"}:
            return "runtime_failure"
        if codes & UNCERTAIN_CODES:
            return "unverifiable"
        return "partial"
    prior = result.get("classification")
    if prior in ("missing_material", "unverifiable", "runtime_failure"):
        return prior
    if codes & MISSING_CODES:
        return "missing_material"
    if codes & UNCERTAIN_CODES:
        return "unverifiable"
    return "runtime_failure"


def augment(run, dest):
    data = metrics(run)
    pm = safe_json(Path(run) / "page_map.json", None)
    img_by = {}
    if isinstance(pm, dict) and isinstance(pm.get("slides"), list):
        for s in pm["slides"]:
            if isinstance(s, dict):
                img_by[str(s.get("slide"))] = s.get("images") or []
    targets = [Path(run) / "result.json"]
    if Path(dest).resolve() != Path(run).resolve():
        targets.append(Path(dest) / "result.json")
    for p in targets:
        result = safe_json(p, None)
        if not isinstance(result, dict):
            continue
        run_obj = result.get("run") if isinstance(result.get("run"), dict) else {}
        result["run"] = run_obj
        if not isinstance(run_obj.get("metrics"), dict):
            run_obj["metrics"] = {}
        run_obj["metrics"].update(data)
        run_obj["skill_version"] = SKILL_VERSION
        result["classification"] = classify_result(result)
        for src in result.get("sources") if isinstance(result.get("sources"), list) else []:
            if isinstance(src, dict):
                imgs = img_by.get(str(src.get("slide")))
                if imgs:
                    src["images"] = imgs
        dump(p, result)


def add_issue(run, dest, issue, force_partial=True):
    targets = [Path(run)]
    if Path(dest).resolve() != Path(run).resolve():
        targets.append(Path(dest))
    for d in targets:
        rp = d / "result.json"; res = safe_json(rp, None)
        if not isinstance(res, dict):
            continue
        cur = res.get("issues") if isinstance(res.get("issues"), list) else []
        if not any(isinstance(i, dict) and i.get("code") == issue["code"]
                   and i.get("detail") == issue["detail"] for i in cur):
            cur.append(dict(issue))
        res["issues"] = cur
        if force_partial and res.get("status") == "complete":
            res["status"] = "partial"
        res["classification"] = classify_result(res)
        val = res.get("validation")
        if not isinstance(val, dict):
            val = {}; res["validation"] = val
        fin = val.get("finalize") if isinstance(val.get("finalize"), dict) else {}
        val["finalize"] = fin
        fin["issues"] = cur
        fin["status"] = res.get("status", "failed")
        dump(rp, res)
        vp = d / "validation.json"; v = safe_json(vp, None)
        if isinstance(v, dict):
            f = v.get("finalize") if isinstance(v.get("finalize"), dict) else {}
            v["finalize"] = f; f["issues"] = cur; f["status"] = res.get("status", "failed")
            dump(vp, v)


def enforce_final(run, dest, plan):
    issues = type_issues(plan)
    if not issues:
        return None
    for i in issues:
        add_issue(run, dest, i)
    targets = [run] + ([dest] if Path(dest).resolve() != Path(run).resolve() else [])
    req, types, missing, order = plan_types(plan)
    for d in targets:
        cp = Path(d) / "coverage.json"; cov = safe_json(cp, None)
        if isinstance(cov, dict):
            cov.update({"required_page_types": req, "found_page_types": sorted(set(types)),
                        "missing_page_types": missing, "page_type_order_issues": order})
            if missing or order:
                cov["status"] = "incomplete"
            dump(cp, cov)
        append_event(d, "page_type_gate_finalize", issues=[i["code"] for i in issues])
    return 1


def review_basis_missing(run):
    rv = safe_json(Path(run) / "page_reviews.json", None)
    if not isinstance(rv, dict):
        return []
    missing = []
    for s in rv.get("slides") if isinstance(rv.get("slides"), list) else []:
        if not isinstance(s, dict):
            continue
        sid = s.get("id"); rb = s.get("review_basis")
        if not isinstance(rb, dict):
            missing.append(f"{sid}: review_basis object missing"); continue
        for k in BASIS_KEYS:
            if not str(rb.get(k, "")).strip():
                missing.append(f"{sid}: review_basis.{k} missing")
    return missing


def enforce_review_basis(run, dest):
    missing = review_basis_missing(run)
    if not missing:
        return None
    issue = {"code": "review_basis_missing", "blocking": True,
             "detail": "facts/numbers/figure_refs require review_basis: "
                       + "; ".join(missing[:8])}
    add_issue(run, dest, issue)
    targets = [Path(run)] + (
        [Path(dest)] if Path(dest).resolve() != Path(run).resolve() else [])
    for d in targets:
        rp = d / "result.json"; res = safe_json(rp, None)
        if isinstance(res, dict):
            pr = res.get("page_reviews")
            if isinstance(pr, dict):
                pr["status"] = "fail"
                pr["reasons"] = list(pr.get("reasons") or []) + [
                    "review_basis missing for facts/numbers/figure_refs"]
            dump(rp, res)
    return 1


def enforce_task_refs(run, dest, case_path):
    plan = safe_json(Path(run) / "plan.json", None)
    if not isinstance(plan, dict):
        return None
    man = safe_json(Path(run) / "build_manifest.json", None)
    rows = (((man or {}).get("inputs") or {}).get("task_refs") or []) \
        if isinstance(man, dict) else []
    rec = {str(r.get("key")): r for r in rows if isinstance(r, dict)}
    tr = plan.get("task_refs") if isinstance(plan.get("task_refs"), dict) else {}
    base = Path(case_path).resolve().parent
    changed = False
    for key in ("audience", "duration_min", "expected_slides"):
        r = tr.get(key)
        if not isinstance(r, dict) or not str(r.get("file", "")).strip():
            continue
        p = rel_path(r["file"], base)
        msg = probe_ref(p, r.get("page"))
        if msg:
            add_issue(run, dest, {"code": "task_ref_unreadable", "blocking": True,
                                  "detail": f"task_refs.{key}: {msg}"})
            changed = True
        cur = sha_file(p) if p.is_file() else None
        row = rec.get(key)
        if not isinstance(row, dict) or not row.get("sha256"):
            add_issue(run, dest, {"code": "task_refs_unbound", "blocking": True,
                                  "detail": f"build manifest lacks task_refs hash for {key}"})
            changed = True
        elif cur != row.get("sha256"):
            add_issue(run, dest, {"code": "task_refs_stale", "blocking": True,
                                  "detail": f"task_refs.{key} changed or removed after build: {p}"})
            changed = True
    return 1 if changed else None


def finalize(a):
    run, dest = Path(a.run_dir).resolve(), Path(a.dest).resolve()
    if not (run / "presentation.pptx").is_file():
        write_failure_result(a.case, dest, "finalize", "pptx_missing",
                             "presentation.pptx missing; cannot finalize",
                             "runtime_failure", run, a.plan)
        return 2
    man = safe_json(run / "build_manifest.json", {}) or {}
    if not (run / "plan.json").is_file() and isinstance(man, dict):
        rid = str(man.get("run_id", ""))
        snap = run / "runs" / rid / "plan.json"
        if rid and snap.is_file():
            shutil.copy2(snap, run / "plan.json")
    rm = safe_json(run / "render_manifest.json", None)
    if isinstance(rm, dict) and rm.get("status") == "pass":
        pdf = run / "presentation.pdf"
        actual = sha_file(pdf) if pdf.is_file() else ""
        if not rm.get("pdf_sha256") or actual != rm.get("pdf_sha256"):
            rm = dict(rm)
            rm.update({"status": "fail", "pdf": None, "pages_dir": None,
                       "error": "PDF missing, unhashed, or differs from render_manifest"})
            for k in ("pdf_sha256", "pages_sha256"):
                rm.pop(k, None)
            dump(run / "render_manifest.json", rm)
    norm = normalize_plan(a.plan, run)
    frc, res, cid = run_finalize(run, dest, norm, a.case)
    if res is None:
        write_failure_result(a.case, dest, "finalize", "finalize_failed",
                             f"finalize.py produced no fresh result (exit {frc})",
                             "runtime_failure", run, a.plan)
        return 2
    plan = safe_json(run / "plan.json", None)
    if not isinstance(plan, dict):
        plan = safe_json(norm, None)
    if isinstance(plan, dict):
        enforce_final(run, dest, plan)
    enforce_review_basis(run, dest)
    enforce_task_refs(run, dest, a.case)
    augment(run, dest)
    res = safe_json((dest if dest != run else run) / "result.json", {}) or {}
    status = res.get("status", "failed")
    return 0 if status == "complete" else (1 if status == "partial" else 2)


def dispatch(a):
    if a.cmd == "inspect":
        return inspect(a)
    if a.cmd == "build":
        return build(a)
    if a.cmd == "render":
        return render(a)
    if a.cmd == "fail":
        return fail(a)
    return finalize(a)


def main():
    ap = argparse.ArgumentParser(description="Delivery gate for academic-slide-deck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("inspect")
    p.add_argument("--base", required=True); p.add_argument("--out", required=True)
    p.add_argument("--case", required=True); p.add_argument("--dest", default="/app/output")
    p = sub.add_parser("build")
    p.add_argument("--plan", required=True); p.add_argument("--sources", required=True)
    p.add_argument("--case", required=True); p.add_argument("--out-dir", required=True)
    p.add_argument("--dest", default="/app/output")
    p = sub.add_parser("render")
    p.add_argument("--pptx", required=True); p.add_argument("--out-dir", required=True)
    p.add_argument("--page-map"); p.add_argument("--case", required=True)
    p.add_argument("--dest", default="/app/output")
    p = sub.add_parser("finalize")
    p.add_argument("--run-dir", required=True); p.add_argument("--plan", required=True)
    p.add_argument("--case", required=True); p.add_argument("--dest", default="/app/output")
    p = sub.add_parser("fail")
    p.add_argument("--case", required=True); p.add_argument("--dest", default="/app/output")
    p.add_argument("--stage", default="preflight"); p.add_argument("--code", default="input_missing")
    p.add_argument("--detail", required=True)
    p.add_argument("--category", choices=["missing_material", "unverifiable", "runtime_failure"])
    a = ap.parse_args()
    try:
        return dispatch(a)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        print(detail, file=sys.stderr)
        if getattr(a, "case", None):
            run_hint = getattr(a, "out_dir", None) or getattr(a, "run_dir", None)
            write_failure_result(a.case, getattr(a, "dest", "/app/output"), a.cmd,
                                 "gate_exception", detail, "runtime_failure",
                                 run_hint, getattr(a, "plan", None))
        return 2


if __name__ == "__main__":
    sys.exit(main())
