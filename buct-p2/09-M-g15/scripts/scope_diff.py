#!/usr/bin/env python3
"""Conservative edit-scope diff between two .pptx packages.

Python 3 standard library only. Exit codes: 0 = no unauthorized change
found, 1 = violation(s), 2 = input or package error. Structural inspection
aid only: it cannot judge scientific correctness, visual quality or rendered
output. See SKILL.md for the authorization contract and notes-master rules.
"""
import argparse
import copy
import hashlib
import json
import posixpath
import sys
import zipfile
import xml.etree.ElementTree as ET

R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SHAPES = {"sp", "pic", "graphicFrame", "grpSp", "cxnSp"}
PROTECTED = (
    "ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/",
    "ppt/notesMasters/", "ppt/handoutMasters/",
)
CT = "[Content_Types].xml"
PRES = "ppt/presentation.xml"
EMPTY_SLIDE = {"rels": {}, "shapes": [], "direct": []}


def lt(tag):
    return tag.rsplit("}", 1)[-1]


def canon(elem):
    """Stable XML digest; whitespace-only leaf text is preserved."""
    digest = hashlib.sha256()

    def feed(text):
        data = text.encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)

    def walk(node):
        feed(node.tag)
        feed(json.dumps(sorted(node.attrib.items()), ensure_ascii=False))
        text = node.text or ""
        if len(node) and not text.strip():
            text = ""
        feed(text)
        for child in node:
            walk(child)
        feed("</>")

    walk(elem)
    return digest.hexdigest()


def rels_hash(data):
    """Canonical Relationship-set digest, ignoring layout and entry order."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    if lt(root.tag) != "Relationships":
        return None
    rows = []
    for el in root:
        if lt(el.tag) != "Relationship":
            return None
        rows.append(json.dumps([el.tag, sorted(el.attrib.items())],
                               ensure_ascii=False, separators=(",", ":")))
    head = json.dumps([root.tag, sorted(root.attrib.items())],
                      ensure_ascii=False, separators=(",", ":"))
    payload = head + "\n" + "\n".join(sorted(rows))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def part_hash(name, data):
    if name.endswith(".rels"):
        digest = rels_hash(data)
        return digest if digest is not None else hashlib.sha256(data).hexdigest()
    if not name.endswith(".xml"):
        return hashlib.sha256(data).hexdigest()
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return hashlib.sha256(data).hexdigest()
    return canon(root)


def rpath(part):
    folder, name = posixpath.split(part)
    return posixpath.join(folder, "_rels", name + ".rels")


def owner_of(path):
    folder, name = posixpath.split(path)
    if posixpath.basename(folder) == "_rels" and name.endswith(".rels"):
        return posixpath.join(posixpath.dirname(folder), name[:-5])
    return path


def resolve(base, target):
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), target))


def content_types(deck):
    if CT not in deck.names:
        raise ValueError("[Content_Types].xml missing")
    defaults, overrides = {}, {}
    root = ET.fromstring(deck.data[CT])
    for el in root:
        kind = lt(el.tag)
        ctype = el.get("ContentType") or ""
        if kind == "Default":
            ext = (el.get("Extension") or "").strip(".").lower()
            if not ext or not ctype or ext in defaults:
                raise ValueError("invalid Default in [Content_Types].xml")
            defaults[ext] = ctype
        elif kind == "Override":
            pn = el.get("PartName") or ""
            key = posixpath.normpath("/" + pn.lstrip("/")) if pn else ""
            if not pn or not ctype or key == "/" or key in overrides:
                raise ValueError("invalid Override in [Content_Types].xml")
            overrides[key] = ctype
    return {"defaults": defaults, "overrides": overrides}


def ext_of(part):
    return posixpath.splitext(part)[1][1:].lower()


def ctype_of(part, reg):
    key = "/" + part.lstrip("/")
    if key in reg["overrides"]:
        return reg["overrides"][key]
    return reg["defaults"].get(ext_of(part))


def uses_default(part, reg):
    return ("/" + part.lstrip("/")) not in reg["overrides"]


def shapes_of(root):
    tree = next((e for e in root.iter() if lt(e.tag) == "spTree"), None)
    if tree is None:
        return []
    out = []
    for child in tree:
        if lt(child.tag) not in SHAPES:
            continue
        cnv = next((e for e in child.iter() if lt(e.tag) == "cNvPr"), None)
        out.append({
            "id": cnv.get("id", "") if cnv is not None else "",
            "hash": canon(child),
            "rids": sorted({
                v for e in child.iter() for k, v in e.attrib.items()
                if k.startswith(R) and v
            }),
        })
    return out


def direct_rids(root):
    tree = next((e for e in root.iter() if lt(e.tag) == "spTree"), None)
    shape_nodes = (
        {id(c) for c in tree if lt(c.tag) in SHAPES} if tree is not None else set()
    )
    out = set()

    def walk(node):
        for key, value in node.attrib.items():
            if key.startswith(R) and value:
                out.add(value)
        for child in node:
            if id(child) not in shape_nodes:
                walk(child)

    walk(root)
    return sorted(out)


def skeleton(root, drop_ids):
    clone = copy.deepcopy(root)
    tree = next((e for e in clone.iter() if lt(e.tag) == "spTree"), None)
    if tree is not None:
        for child in list(tree):
            if lt(child.tag) not in SHAPES:
                continue
            cnv = next((e for e in child.iter() if lt(e.tag) == "cNvPr"), None)
            if cnv is not None and cnv.get("id", "") in drop_ids:
                tree.remove(child)
    return canon(clone)


class Deck:
    def __init__(self, path, drop_by_part=None):
        drop = drop_by_part or {}
        with zipfile.ZipFile(path) as zf:
            self.data = {n: zf.read(n) for n in zf.namelist()
                         if not n.endswith("/")}
        self.names = set(self.data)
        self.parts = {n: part_hash(n, d) for n, d in self.data.items()}
        self._rcache = {}
        self.order, self.size = self._presentation()
        self.ct = content_types(self)
        self.slides = []
        for number, part in enumerate(self.order, 1):
            if part not in self.names:
                raise ValueError("missing slide part: %s" % part)
            root = ET.fromstring(self.data[part])
            rels = self.rels(part)
            notes = next((t for k, t, e in rels.values()
                          if k == "notesSlide" and not e), None)
            notes_rels = {}
            if notes:
                if notes not in self.names:
                    raise ValueError("missing notes part: %s" % notes)
                notes_rels = self.rels(notes)
            self.slides.append({
                "number": number, "part": part, "shapes": shapes_of(root),
                "rels": rels, "notes": notes, "notes_rels": notes_rels,
                "direct": direct_rids(root),
                "skeleton": skeleton(root, drop.get(part, set())),
            })

    def rels(self, part):
        if part in self._rcache:
            return self._rcache[part]
        out = {}
        path = rpath(part)
        if path in self.names:
            root = ET.fromstring(self.data[path])
            for el in root:
                if lt(el.tag) != "Relationship":
                    continue
                external = el.get("TargetMode") == "External"
                target = el.get("Target", "")
                out[el.get("Id", "")] = (
                    el.get("Type", "").rsplit("/", 1)[-1],
                    target if external else resolve(part, target),
                    external,
                )
        self._rcache[part] = out
        return out

    def _presentation(self):
        if PRES not in self.names:
            raise ValueError("ppt/presentation.xml missing")
        root = ET.fromstring(self.data[PRES])
        targets = {rid: t for rid, (_, t, e) in self.rels(PRES).items() if not e}
        order = []
        for el in root.iter():
            if lt(el.tag) != "sldId":
                continue
            rid = el.get(R + "id")
            if rid not in targets:
                raise ValueError("slide relationship missing: %s" % rid)
            order.append(targets[rid])
        size = None
        for el in root.iter():
            if lt(el.tag) == "sldSz":
                size = [el.get("cx"), el.get("cy")]
        return order, size


def build_refs(deck):
    names, get = deck.names, deck.rels
    slide_parts = {s["part"] for s in deck.slides}
    note_parts = {s["notes"] for s in deck.slides if s["notes"]}
    protected = {n for n in names if n.startswith(PROTECTED)}
    anchors = slide_parts | note_parts | protected | {PRES}
    refs = {}

    def add(part, field, value):
        info = refs.setdefault(part, {
            "protected": set(), "slides": set(), "notes": set(),
            "direct": set(), "objects": set(),
        })
        info[field].add(value)

    def reach(targets):
        seen, stack = set(), [t for t in targets if t]
        while stack:
            target = stack.pop()
            if (not target or target in seen or target in anchors
                    or target not in names):
                continue
            seen.add(target)
            for _, nxt, external in get(target).values():
                if not external:
                    stack.append(nxt)
        return seen

    for slide in deck.slides:
        rels = slide["rels"]
        for shape in slide["shapes"]:
            rids = [rels[r][1] for r in shape["rids"]
                    if r in rels and not rels[r][2]]
            for target in reach(rids):
                add(target, "slides", slide["part"])
                add(target, "objects", (slide["part"], shape["id"]))
        for rid in slide["direct"]:
            rids = [rels[rid][1]] if rid in rels and not rels[rid][2] else []
            for target in reach(rids):
                add(target, "slides", slide["part"])
                add(target, "direct", slide["part"])
        for _, nxt, external in slide["notes_rels"].values():
            if external:
                continue
            for target in reach([nxt]):
                add(target, "notes", slide["notes"])
    for part in protected:
        for _, nxt, external in get(part).values():
            if external:
                continue
            for target in reach([nxt]):
                add(target, "protected", part)
    return refs


def merge_refs(*sources):
    out = {}
    for src in sources:
        for part, info in src.items():
            slot = out.setdefault(part, {
                "protected": set(), "slides": set(), "notes": set(),
                "direct": set(), "objects": set(),
            })
            for field in slot:
                slot[field] |= info[field]
    return out


def content_types_diff(before, after, auth_added, auth_removed):
    violations, allowed = [], []
    old, new = before.ct, after.ct
    bp, ap = set(before.parts), set(after.parts)

    for part in sorted(bp & ap):
        if part == CT:
            continue
        t0, t1 = ctype_of(part, old), ctype_of(part, new)
        if t0 != t1:
            violations.append({"kind": "content_type_changed", "part": part,
                               "before": t0, "after": t1})
    for part in sorted(ap):
        if part != CT and ctype_of(part, new) is None:
            violations.append({"kind": "content_type_missing", "part": part})

    for ext in sorted(set(old["defaults"]) | set(new["defaults"])):
        p0, p1 = old["defaults"].get(ext), new["defaults"].get(ext)
        if p0 == p1:
            continue
        old_users = ({p for p in bp if p != CT and ext_of(p) == ext
                      and uses_default(p, old)} if p0 is not None else set())
        new_users = ({p for p in ap if p != CT and ext_of(p) == ext
                      and uses_default(p, new)} if p1 is not None else set())
        entry = "Default:" + ext
        if p0 is None:
            ok = bool(new_users) and new_users <= auth_added
            state = "added"
            detail = "new default is not required solely by authorized added parts"
        elif p1 is None:
            ok = bool(old_users) and old_users <= auth_removed
            state = "removed"
            detail = "default removal affects existing parts or the mapping was unused"
        else:
            ok = (bool(old_users) and bool(new_users)
                  and old_users <= auth_removed and new_users <= auth_added)
            state = "changed"
            detail = ("default ContentType change affects existing parts, "
                      "is unused, or is unnecessary")
        if ok:
            allowed.append({"part": CT, "entry": entry, "state": state,
                            "reason": "limited to authorized added/removed parts"})
        else:
            violations.append({"kind": "content_type_mapping", "entry": entry,
                               "state": state, "detail": detail})

    for key in sorted(set(old["overrides"]) | set(new["overrides"])):
        p0, p1 = old["overrides"].get(key), new["overrides"].get(key)
        if p0 == p1:
            continue
        part = key.lstrip("/")
        entry = "Override:" + key
        if p0 is None:
            ok = part in auth_added and part in ap
            state, detail = "added", "override is not for an authorized added part"
        elif p1 is None:
            ok = part in auth_removed and part not in ap
            state = "removed"
            detail = "override removal affects an existing part or is unnecessary"
        else:
            ok = part in auth_added and part in ap
            state, detail = "changed", "override change affects an existing part"
        if ok:
            allowed.append({"part": CT, "entry": entry, "state": state,
                            "reason": "authorized added/removed part"})
        else:
            violations.append({"kind": "content_type_mapping", "entry": entry,
                               "state": state, "detail": detail})
    return violations, allowed


def changed(old, new):
    for rid in sorted(set(old) | set(new)):
        if old.get(rid) != new.get(rid):
            yield rid, old.get(rid), new.get(rid)


def rid_scope(slide, ids):
    allowed, other = set(), set()
    for shape in slide["shapes"]:
        (allowed if shape["id"] in ids else other).update(shape["rids"])
    return allowed, other


def notes_rel_ok(old, new, allowed_notes):
    for rel in (old, new):
        if rel is None:
            continue
        kind, target, external = rel
        if kind != "notesSlide" or external or target not in allowed_notes:
            return False
    return True


def slide_rels_check(before, after, ids, whole_ok, notes_ok, allowed_notes):
    b_allowed, b_other = (rid_scope(before, ids) if ids is not None
                          else (set(), set()))
    a_allowed, a_other = (rid_scope(after, ids) if ids is not None
                          else (set(), set()))
    b_direct, a_direct = set(before["direct"]), set(after["direct"])
    bad = []
    for rid, old, new in changed(before["rels"], after["rels"]):
        if any(rel is not None and rel[0] == "notesSlide" for rel in (old, new)):
            if notes_ok and notes_rel_ok(old, new, allowed_notes):
                continue
            bad.append({
                "relationship": rid,
                "detail": "notesSlide relationship change needs --allow-notes "
                          "for this page and a private notes target",
            })
            continue
        if ids is not None:
            if old is not None and new is not None:
                ok = (rid in b_allowed and rid in a_allowed
                      and rid not in b_other and rid not in a_other
                      and rid not in b_direct and rid not in a_direct)
            elif old is not None:
                ok = (rid in b_allowed and rid not in b_other
                      and rid not in b_direct)
            else:
                ok = (rid in a_allowed and rid not in a_other
                      and rid not in a_direct)
            if not ok:
                bad.append({"relationship": rid,
                            "detail": "relationship is not exclusive to "
                                      "authorized shapes"})
            continue
        if whole_ok:
            continue
        bad.append({"relationship": rid, "detail": "relationship change not authorized"})
    return bad


def is_notes_master_path(path):
    return (path.startswith("ppt/notesMasters/") and path.endswith(".xml")
            and "/_rels/" not in path)


def check_notes(before, after, private_notes, allow_parts, violations, warnings):
    b_map = {s["part"]: s for s in before.slides}
    reserved = (
        {s["part"] for s in before.slides}
        | {s["part"] for s in after.slides}
        | {s["notes"] for s in before.slides + after.slides if s["notes"]}
        | {PRES, CT}
    )
    for slide in after.slides:
        note = slide["notes"]
        if not note or note not in private_notes:
            continue
        prev = b_map.get(slide["part"])
        prev_rels = prev["notes_rels"] if prev else {}
        old_note = prev["notes"] if prev else None
        rels_part = rpath(note)
        if (old_note == note
                and before.parts.get(note) == after.parts.get(note)
                and before.parts.get(rels_part) == after.parts.get(rels_part)):
            continue
        back = next((t for k, t, e in slide["notes_rels"].values()
                     if k == "slide" and not e), None)
        if back != slide["part"]:
            violations.append({"kind": "notes_link", "slide": slide["number"],
                               "part": note,
                               "detail": "notes must point back to its own slide"})
        if any(k == "notesMaster" and e for k, _, e in slide["notes_rels"].values()):
            violations.append({"kind": "notes_relation", "slide": slide["number"],
                               "part": note, "detail": "external notes master"})
        old_master = next((t for k, t, e in prev_rels.values()
                           if k == "notesMaster" and not e), None)
        new_master = next((t for k, t, e in slide["notes_rels"].values()
                           if k == "notesMaster" and not e), None)
        if new_master is None:
            if old_master is not None:
                violations.append({
                    "kind": "notes_master_changed", "slide": slide["number"],
                    "part": note,
                    "detail": "existing notes master relationship was removed",
                })
            else:
                warnings.append({"kind": "notes_without_master",
                                 "slide": slide["number"], "part": note})
        elif old_master == new_master:
            pass
        elif (old_master is None and is_notes_master_path(new_master)
              and new_master in before.parts
              and before.parts.get(new_master) == after.parts.get(new_master)):
            warnings.append({
                "kind": "notes_master_reused", "slide": slide["number"],
                "part": note, "after": new_master,
                "detail": "new notes link to an existing, unchanged notes master",
            })
        elif (is_notes_master_path(new_master) and new_master in allow_parts
              and new_master in after.parts):
            warnings.append({
                "kind": "notes_master_authorized", "slide": slide["number"],
                "part": note, "before": old_master, "after": new_master,
                "detail": "notes master change explicitly authorized by --allow-part",
            })
        else:
            violations.append({
                "kind": "notes_master_changed", "slide": slide["number"],
                "part": note, "before": old_master, "after": new_master,
                "detail": "redirecting a notes master, or linking to a master that "
                          "was added or modified, requires --allow-part naming the "
                          "existing ppt/notesMasters/*.xml target part",
            })
        old_vals = set(prev_rels.values())
        for rid, (kind, target, external) in slide["notes_rels"].items():
            if kind in ("slide", "notesMaster"):
                continue
            if (kind, target, external) in old_vals:
                continue
            if not external and (target.startswith(PROTECTED) or target in reserved):
                violations.append({
                    "kind": "notes_relation", "slide": slide["number"], "part": note,
                    "relationship": rid,
                    "detail": "notes relationship may not target a protected or "
                              "shared package anchor",
                })


def diff(before, after, allow_slides, allow_objects, allow_notes,
         allow_parts, allow_structure):
    violations, allowed, warnings = [], [], []
    b_slides = {s["part"]: s for s in before.slides}
    a_slides = {s["part"]: s for s in after.slides}
    total = len(before.slides)

    for n in sorted(set(allow_slides) | set(allow_objects) | set(allow_notes)):
        if n < 1 or n > total:
            violations.append({"kind": "invalid_scope", "slide": n,
                               "detail": "baseline slide number out of range"})

    whole, obj_parts = {}, {}
    for slide in before.slides:
        n = slide["number"]
        if n in allow_objects:
            obj_parts[slide["part"]] = allow_objects[n]
            if n in allow_slides:
                warnings.append({"kind": "scope_narrowed", "slide": n,
                                 "detail": "--allow-object narrows --allow-slide "
                                           "for this page"})
        elif n in allow_slides:
            whole[slide["part"]] = n

    for part, ids in sorted(obj_parts.items()):
        known = {s["id"] for s in b_slides[part]["shapes"]}
        for sid in sorted(ids - known):
            violations.append({"kind": "invalid_scope",
                               "slide": b_slides[part]["number"], "shape": sid,
                               "detail": "authorized shape id not found in "
                                         "baseline slide"})

    order_changed = before.order != after.order
    if order_changed:
        entry = {"kind": "slide_order", "before": len(before.order),
                 "after": len(after.order)}
        (allowed if allow_structure else violations).append(entry)
    if before.size != after.size:
        entry = {"kind": "slide_size", "before": before.size, "after": after.size}
        (allowed if allow_structure else violations).append(entry)

    removed = set(b_slides) - set(a_slides)
    added = set(a_slides) - set(b_slides)
    for part in sorted(removed | added):
        slide = b_slides.get(part) or a_slides[part]
        entry = {"kind": "slide_removed" if part in removed else "slide_added",
                 "slide": slide["number"], "part": part}
        (allowed if allow_structure else violations).append(entry)
    struct_parts = (removed | added) if allow_structure else set()

    notes_users = {}
    for slide in before.slides + after.slides:
        if slide["notes"]:
            notes_users.setdefault(slide["notes"], set()).add(slide["part"])

    note_pages, note_parts_ok = set(), set()
    for slide in before.slides:
        n = slide["number"]
        if n not in allow_notes:
            continue
        owner = slide["part"]
        note_pages.add(owner)
        targets = set()
        if slide["notes"]:
            targets.add(slide["notes"])
        if owner in a_slides and a_slides[owner]["notes"]:
            targets.add(a_slides[owner]["notes"])
        for target in targets:
            if notes_users.get(target) == {owner}:
                note_parts_ok.add(target)
            else:
                users = notes_users.get(target, set())
                violations.append({
                    "kind": "shared_notes", "part": target,
                    "slides": sorted({(b_slides.get(p) or a_slides[p])["number"]
                                      for p in users}),
                })

    struct_note_parts = set()
    for part in struct_parts:
        slide = b_slides.get(part) or a_slides[part]
        if slide["notes"] and notes_users.get(slide["notes"]) == {part}:
            struct_note_parts.add(slide["notes"])
    private_notes = note_parts_ok | struct_note_parts

    check_notes(before, after, private_notes, allow_parts, violations, warnings)

    for part, ids in sorted(obj_parts.items()):
        old, new = b_slides.get(part), a_slides.get(part)
        if old is None or new is None:
            continue
        old_shapes = {s["id"]: s for s in old["shapes"]}
        new_shapes = {s["id"]: s for s in new["shapes"]}
        for sid in sorted(set(old_shapes) | set(new_shapes)):
            if sid in ids:
                continue
            if sid not in old_shapes or sid not in new_shapes:
                violations.append({
                    "kind": "shape_changed", "slide": old["number"], "shape": sid,
                    "state": "added" if sid not in old_shapes else "removed",
                })
            elif old_shapes[sid]["hash"] != new_shapes[sid]["hash"]:
                violations.append({"kind": "shape_changed", "slide": old["number"],
                                   "shape": sid, "state": "changed"})
        before_order = [s["id"] for s in old["shapes"] if s["id"] not in ids]
        after_order = [s["id"] for s in new["shapes"] if s["id"] not in ids]
        if before_order != after_order:
            violations.append({"kind": "shape_order", "slide": old["number"]})
        if old["skeleton"] != new["skeleton"]:
            violations.append({
                "kind": "slide_properties_changed", "slide": old["number"],
                "part": part,
                "detail": "background, transition, timing, clrMapOvr, root "
                          "attributes or non-shape content changed under "
                          "object-scoped authorization",
            })

    refs = merge_refs(build_refs(before), build_refs(after))
    slide_no = {s["part"]: s["number"] for s in before.slides}
    for slide in after.slides:
        slide_no.setdefault(slide["part"], slide["number"])

    for part in sorted(set(before.parts) | set(after.parts)):
        old_h, new_h = before.parts.get(part), after.parts.get(part)
        if old_h == new_h:
            continue
        state = "added" if old_h is None else "removed" if new_h is None else "changed"
        if part in allow_parts:
            allowed.append({"part": part, "state": state,
                            "reason": "explicit part authorization"})
            continue
        if part == CT:
            continue
        if part in (PRES, rpath(PRES)):
            if allow_structure:
                allowed.append({"part": part, "state": state,
                                "reason": "structural authorization"})
            elif not (order_changed or before.size != after.size):
                violations.append({"kind": "presentation_changed", "part": part,
                                   "state": state})
            continue
        if part.startswith(PROTECTED):
            violations.append({"kind": "protected_part", "part": part, "state": state})
            continue
        if part in b_slides or part in a_slides:
            if part not in b_slides or part not in a_slides:
                if part in struct_parts:
                    allowed.append({"part": part, "slide": slide_no.get(part),
                                    "state": state,
                                    "reason": "structural authorization"})
                continue
            if part in whole:
                allowed.append({"part": part, "slide": whole[part], "state": state})
            elif part in obj_parts:
                allowed.append({
                    "part": part, "slide": slide_no.get(part), "state": state,
                    "reason": "object-scoped authorization; slide properties and "
                              "other objects are checked separately",
                })
            else:
                violations.append({"kind": "slide_changed", "part": part,
                                   "slide": slide_no.get(part), "state": state})
            continue

        base = owner_of(part)
        if base in b_slides or base in a_slides:
            b_s, a_s = b_slides.get(base), a_slides.get(base)
            if base in struct_parts:
                bad = slide_rels_check(b_s or EMPTY_SLIDE, a_s or EMPTY_SLIDE,
                                       None, True, True, private_notes)
                reason = "structural slide relationships"
            else:
                ids = obj_parts.get(base)
                notes_ok = base in note_pages
                whole_ok = base in whole
                if ids is None and not notes_ok and not whole_ok:
                    violations.append({
                        "kind": "slide_rels_changed", "part": part,
                        "slide": slide_no.get(base), "state": state,
                        "detail": "relationship changes not limited to authorized "
                                  "notes or shape-exclusive resources",
                    })
                    continue
                bad = slide_rels_check(b_s or EMPTY_SLIDE, a_s or EMPTY_SLIDE,
                                       ids, whole_ok, notes_ok, private_notes)
                reason = ("relationships limited to authorized notes or "
                          "shape-exclusive resources")
            if bad:
                violations.append({"kind": "slide_rels_changed", "part": part,
                                   "slide": slide_no.get(base), "state": state,
                                   "details": bad})
            else:
                allowed.append({"part": part, "slide": slide_no.get(base),
                                "state": state, "reason": reason})
            continue

        if base in private_notes:
            note_owner = next((s["part"] for s in before.slides + after.slides
                               if s["notes"] == base), None)
            allowed.append({
                "part": part,
                "slide": slide_no.get(note_owner) if note_owner else None,
                "state": state,
                "reason": "authorized private notes part or its relationships",
            })
            continue
        if base in notes_users:
            violations.append({"kind": "notes_changed", "part": part, "state": state})
            continue

        info = refs.get(base)
        if not info:
            violations.append({"kind": "unreferenced_part", "part": part,
                               "state": state})
            continue
        if info["protected"]:
            violations.append({
                "kind": "protected_part", "part": part, "state": state,
                "detail": "resource is referenced by protected package part(s)",
                "protected_by": sorted(info["protected"])[:8],
            })
            continue
        if not info["slides"] and not info["notes"]:
            violations.append({"kind": "unreferenced_part", "part": part,
                               "state": state})
            continue
        problems = []
        for spart in sorted(info["slides"]):
            if spart in whole or spart in struct_parts:
                continue
            if spart in obj_parts:
                ids = obj_parts[spart]
                if spart in info["direct"]:
                    problems.append({"slide": slide_no.get(spart),
                                     "detail": "slide-level use; object "
                                               "authorization is insufficient"})
                else:
                    others = sorted({sid for op, sid in info["objects"]
                                     if op == spart and sid not in ids})
                    if others:
                        problems.append({"slide": slide_no.get(spart),
                                         "unauthorized_shapes": others})
            else:
                problems.append({"slide": slide_no.get(spart),
                                 "detail": "slide not authorized"})
        for npart in sorted(info["notes"]):
            if npart not in private_notes:
                problems.append({"notes": npart, "detail": "notes not authorized"})
        if problems:
            kind = ("shared_part" if len(info["slides"]) + len(info["notes"]) > 1
                    else "slide_resource")
            violations.append({"kind": kind, "part": part, "state": state,
                               "problems": problems})
        else:
            allowed.append({
                "part": part, "state": state,
                "reason": "exclusive resource of authorized page, shape, or notes",
            })

    if CT not in allow_parts:
        auth_added = {e["part"] for e in allowed
                      if e.get("state") == "added" and e.get("part")}
        auth_removed = {e["part"] for e in allowed
                        if e.get("state") == "removed" and e.get("part")}
        ct_violations, ct_allowed = content_types_diff(
            before, after, auth_added, auth_removed)
        violations.extend(ct_violations)
        allowed.extend(ct_allowed)

    return {"ok": not violations, "violations": violations,
            "allowed": allowed, "warnings": warnings}


def parse_objects(values):
    out = {}
    for value in values or []:
        if ":" not in value:
            raise ValueError("--allow-object must be SLIDE:ID[,ID]")
        slide_text, ids_text = value.split(":", 1)
        ids = {item.strip() for item in ids_text.split(",") if item.strip()}
        if not ids:
            raise ValueError("--allow-object requires at least one shape id")
        out.setdefault(int(slide_text), set()).update(ids)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check local edit scope between two PPTX decks")
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--allow-slide", action="append", type=int, default=[])
    parser.add_argument("--allow-object", action="append", default=[])
    parser.add_argument("--allow-notes", action="append", type=int, default=[])
    parser.add_argument("--allow-part", action="append", default=[])
    parser.add_argument("--allow-structure", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args(argv)
    try:
        allow_slides = set(args.allow_slide)
        allow_notes = set(args.allow_notes)
        allow_objects = parse_objects(args.allow_object)
        allow_parts = {item.lstrip("/") for item in args.allow_part}
        probe = Deck(args.before)
        drop = {probe.order[n - 1]: ids for n, ids in allow_objects.items()
                if 1 <= n <= len(probe.order)}
        before = Deck(args.before, drop)
        after = Deck(args.after, drop)
        report = diff(before, after, allow_slides, allow_objects, allow_notes,
                      allow_parts, args.allow_structure)
        report.update({
            "before": args.before,
            "after": args.after,
            "allow_slides": sorted(allow_slides),
            "allow_objects": {str(k): sorted(v)
                              for k, v in sorted(allow_objects.items())},
            "allow_notes": sorted(allow_notes),
            "allow_parts": sorted(allow_parts),
            "allow_structure": bool(args.allow_structure),
        })
        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        print(text)
        return 0 if report["ok"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
