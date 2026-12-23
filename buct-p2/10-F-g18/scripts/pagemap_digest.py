#!/usr/bin/env python3
"""Canonical digest of page_map text and geometry used by the layout audit."""
import hashlib
import json


def geometry_digest(page_map):
    slides = []
    if isinstance(page_map, dict):
        src = page_map.get("slides")
        if isinstance(src, list):
            for slide in src:
                if not isinstance(slide, dict):
                    continue
                objects = []
                for obj in slide.get("objects") or []:
                    if not isinstance(obj, dict):
                        continue
                    objects.append({
                        "name": obj.get("name"),
                        "geometry_pt": obj.get("geometry_pt"),
                        "text": obj.get("text"),
                    })
                slides.append({"slide": slide.get("slide"), "objects": objects})
    payload = {
        "case_id": page_map.get("case_id") if isinstance(page_map, dict) else None,
        "slides": slides,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
