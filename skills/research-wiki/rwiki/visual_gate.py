"""Deterministic Plan A visual-fidelity and statistical-hygiene gates.

The module is deliberately project-agnostic: every probe takes explicit paths or
paper-local configuration and returns structured JSON-serializable evidence.
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Sequence

import numpy as np
import pymupdf
import yaml

from .errors import WikiError

STAT_FN_PAT = re.compile(
    r"\b(wilcox\.test|t\.test|cor\.test|chisq\.test|fisher\.test|kruskal\.test)\s*\("
)
STAT_ANNOTATION_RE = re.compile(
    r"(?:\b(?:P|p|FDR|fdr|padj|p\.adj|R|r|rho|ρ)\s*[=<>≤≥])",
    re.UNICODE,
)
_WHITE = (1.0, 1.0, 1.0)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_structured_file(path: Path) -> Any:
    if not path.is_file():
        raise WikiError(f"配置/白名单文件不存在: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WikiError(f"无法读取配置/白名单文件 {path}: {type(exc).__name__}") from exc
    try:
        if path.suffix.lower() == ".json":
            return json.loads(text)
        return yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as exc:
        raise WikiError(f"配置/白名单文件解析失败 {path}: {type(exc).__name__}") from exc


def _strip_r_comments_and_strings(text: str) -> str:
    """Blank R `#` comments and single/double quoted literals, preserving lines.

    This deliberately uses a small lexer rather than a regex so `#` inside a
    string and escaped quotes never create false positives or mask real calls.
    """
    out = list(text)
    quote: str | None = None
    escaped = False
    commented = False
    for idx, ch in enumerate(text):
        if commented:
            if ch in "\r\n":
                commented = False
            else:
                out[idx] = " "
            continue
        if quote is not None:
            if ch in "\r\n":
                quote = None
                escaped = False
                continue
            out[idx] = " "
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch == "#":
            out[idx] = " "
            commented = True
        elif ch in ("'", '"'):
            out[idx] = " "
            quote = ch
            escaped = False
    return "".join(out)


def _normalize_rel_key(path: str) -> str:
    return Path(str(path).strip()).as_posix().lstrip("./")


def _load_whitelist(
    whitelist: dict[str, int] | None,
    whitelist_path: Path | None,
) -> dict[str, int]:
    raw: Any = whitelist
    if raw is None and whitelist_path is not None:
        raw = _load_structured_file(whitelist_path)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise WikiError("统计检验白名单必须是 JSON/YAML 对象")
    if "allowed_stat_counts" in raw:
        raw = raw.get("allowed_stat_counts")
    if not isinstance(raw, dict):
        raise WikiError("统计检验白名单 allowed_stat_counts 必须是对象")
    result: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise WikiError(f"统计检验白名单计数必须是非负整数: {key!r}={value!r}")
        result[_normalize_rel_key(str(key))] = value
    return result


def scan_static_stat_tests(
    paper_dir: Path,
    *,
    panels_dir: Path | None = None,
    whitelist: dict[str, int] | None = None,
    whitelist_path: Path | None = None,
) -> dict[str, Any]:
    """Scan panel R scripts for unapproved statistical-test calls.

    Comments and quoted string literals are stripped before matching, while
    executable namespace-qualified calls such as `stats::wilcox.test(...)` are
    still counted.
    """
    paper_dir = Path(paper_dir)
    panels_root = Path(panels_dir) if panels_dir is not None else paper_dir / "src" / "panels"
    allowed_map = _load_whitelist(whitelist, whitelist_path)
    files = sorted(panels_root.rglob("*.R")) if panels_root.is_dir() else []

    per_file: dict[str, list[dict[str, Any]]] = {}
    violations: list[dict[str, Any]] = []
    for fp in files:
        try:
            rel = fp.relative_to(paper_dir).as_posix()
        except ValueError:
            rel = fp.relative_to(panels_root).as_posix()
        rel = _normalize_rel_key(rel)
        try:
            stripped = _strip_r_comments_and_strings(fp.read_text(encoding="utf-8", errors="ignore"))
        except OSError as exc:
            violations.append({"script": rel, "actual": 0, "allowed": allowed_map.get(rel, 0),
                               "hits": [], "error": f"无法读取: {type(exc).__name__}"})
            continue
        hits: list[dict[str, Any]] = []
        for lineno, line in enumerate(stripped.splitlines(), 1):
            for match in STAT_FN_PAT.finditer(line):
                hits.append({"line": lineno, "fn": match.group(1), "match": match.group(0)})
        per_file[rel] = hits
        actual = len(hits)
        allowed = allowed_map.get(rel, 0)
        if actual > allowed:
            violations.append({"script": rel, "actual": actual, "allowed": allowed, "hits": hits})

    return {
        "total_panel_scripts_scanned": len(files),
        "scripts_with_stat_calls_count": sum(1 for hits in per_file.values() if hits),
        "per_file_inventory": per_file,
        "violations": violations,
        "passed": len(violations) == 0,
    }


def _points_close(a: Any, b: Any, tol: float = 0.75) -> bool:
    try:
        return math.hypot(float(a.x) - float(b.x), float(a.y) - float(b.y)) <= tol
    except (AttributeError, TypeError, ValueError):
        return False


def _closed_curve_chain(items: list[Any]) -> bool:
    if len(items) < 2 or any(not item or item[0] != "c" for item in items):
        return False
    return _points_close(items[0][1], items[-1][-1])


def _circle_diameter(drawing: dict[str, Any], min_diam_pt: float, max_diam_pt: float) -> float | None:
    rect = drawing.get("rect")
    if rect is None:
        return None
    w, h = float(rect.width), float(rect.height)
    items = drawing.get("items") or []
    if not items or any(not item or item[0] != "c" for item in items):
        return None
    ratio = max(w, h) / max(min(w, h), 1e-9)
    diameter: float | None = None
    if len(items) == 2 and 1.20 <= ratio <= 1.45:
        diameter = min(w, h)
    elif len(items) == 4 and abs(w - h) <= 0.6:
        diameter = 0.5 * (w + h)
    elif _closed_curve_chain(items) and abs(w - h) <= 0.6:
        diameter = 0.5 * (w + h)
    if diameter is not None and min_diam_pt <= diameter <= max_diam_pt:
        return diameter
    return None


def _iter_vector_circles(
    pdf_path: Path,
    *,
    min_diam_pt: float = 1.5,
    max_diam_pt: float = 20.0,
) -> list[tuple[float, pymupdf.Rect]]:
    found: list[tuple[float, pymupdf.Rect]] = []
    with pymupdf.open(str(pdf_path)) as doc:
        for page in doc:
            for drawing in page.get_drawings():
                diameter = _circle_diameter(drawing, min_diam_pt, max_diam_pt)
                if diameter is not None:
                    found.append((diameter, drawing["rect"]))
    return found


def measure_pdf_vector_circles(
    pdf_path: Path,
    *,
    anchor_diameter_pt: float | None = None,
    tol_rel: float = 0.15,
    min_diam_pt: float = 1.5,
    max_diam_pt: float = 20.0,
    min_count: int = 5,
) -> dict[str, Any]:
    """Measure vector scatter-dot diameters in a PDF."""
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return {"passed": False, "error": f"Missing PDF: {pdf_path}"}
    try:
        circles = _iter_vector_circles(pdf_path, min_diam_pt=min_diam_pt, max_diam_pt=max_diam_pt)
    except Exception as exc:  # PyMuPDF can raise several concrete parse exceptions.
        return {"passed": False, "error": f"无法解析 PDF {pdf_path}: {type(exc).__name__}"}
    diameters = [item[0] for item in circles]
    result: dict[str, Any] = {
        "vector_circles_detected": len(diameters),
        "min_count": min_count,
        "passed": len(diameters) >= min_count,
    }
    if len(diameters) < min_count:
        result["error"] = f"Too few vector circles detected ({len(diameters)}) in {pdf_path.name}"
    if diameters:
        med_d = float(median(diameters))
        result.update({
            "median_diameter_pt": round(med_d, 4),
            "min_diameter_pt": round(float(min(diameters)), 4),
            "max_diameter_pt": round(float(max(diameters)), 4),
        })
        if anchor_diameter_pt is not None:
            if anchor_diameter_pt <= 0:
                raise WikiError("anchor_diameter_pt 必须为正数")
            rel = abs(med_d - float(anchor_diameter_pt)) / float(anchor_diameter_pt)
            result.update({
                "anchor_diameter_pt": float(anchor_diameter_pt),
                "relative_deviation": round(rel, 5),
                "tolerance": tol_rel,
            })
            result["passed"] = len(diameters) >= min_count and rel <= tol_rel
    elif anchor_diameter_pt is not None:
        result.update({
            "anchor_diameter_pt": float(anchor_diameter_pt),
            "tolerance": tol_rel,
        })
    return result


def _path_with_base(base_dir: Path, value: str | Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(base_dir) / path


def _existing_input_path_with_base(base_dir: Path, value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute() or path.is_file():
        return path
    candidate = Path(base_dir) / path
    return candidate if candidate.is_file() else path


def check_cross_fig_scatter_dots(
    panel_specs: list[dict[str, Any]],
    *,
    base_dir: Path,
    default_tol_rel: float = 0.15,
    max_spread: float = 0.05,
) -> dict[str, Any]:
    """Check per-panel scatter diameter anchors and cross-figure diameter spread."""
    panels: dict[str, Any] = {}
    medians: list[float] = []
    individual_ok = bool(panel_specs)
    for idx, spec in enumerate(panel_specs or []):
        pid = str(spec.get("id") or f"panel_{idx + 1}")
        pdf_value = spec.get("pdf")
        if not pdf_value:
            panels[pid] = {"passed": False, "error": "missing pdf path"}
            individual_ok = False
            continue
        try:
            res = measure_pdf_vector_circles(
                _path_with_base(base_dir, pdf_value),
                anchor_diameter_pt=spec.get("anchor_diameter_pt"),
                tol_rel=float(spec.get("tol_rel", default_tol_rel)),
                min_count=int(spec.get("min_count", 5)),
            )
        except Exception as exc:
            res = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        panels[pid] = res
        if not res.get("passed"):
            individual_ok = False
        med = res.get("median_diameter_pt")
        if isinstance(med, (int, float)) and med > 0:
            medians.append(float(med))

    spread: float | None = None
    spread_ok = True
    if len(medians) >= 2:
        spread = (max(medians) - min(medians)) / min(medians)
        spread_ok = spread <= max_spread
    return {
        "panels": panels,
        "cross_figure_relative_spread": round(spread, 5) if spread is not None else None,
        "max_allowed_spread": max_spread,
        "passed": bool(individual_ok and spread_ok),
    }


def _is_white_fill(fill: Any) -> bool:
    try:
        return tuple(float(x) for x in fill) == _WHITE
    except (TypeError, ValueError):
        return False


def _iter_rectangle_rects(drawing: dict[str, Any]) -> list[Any]:
    """Yield individual rectangle/quad rects, including grouped vector paths."""
    items = drawing.get("items") or []
    rects: list[Any] = []
    for item in items:
        if not item:
            continue
        if item[0] == "re" and len(item) > 1:
            rects.append(item[1])
        elif item[0] == "qu" and len(item) > 1 and hasattr(item[1], "rect"):
            rects.append(item[1].rect)
    if rects:
        return rects
    if len(items) >= 4 and all(item and item[0] == "l" for item in items) and drawing.get("rect") is not None:
        return [drawing["rect"]]
    return []


def check_heatmap_cell_and_coverage(
    pdf_path: Path,
    *,
    orig_aspect: float,
    aspect_tol_rel: float = 0.25,
    expected_elements: list[str] | None = None,
    plotted_elements: list[str] | None = None,
    min_coverage: float = 0.80,
    min_cell_pt: float = 4.0,
    max_cell_pt: float = 80.0,
    min_cells: int = 4,
) -> dict[str, Any]:
    """Measure heatmap cell aspect ratio and expected-element coverage."""
    if orig_aspect <= 0:
        raise WikiError("orig_aspect 必须为正数")
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return {"passed": False, "error": f"Missing PDF: {pdf_path}"}

    cells: list[tuple[float, float]] = []
    text_parts: list[str] = []
    try:
        with pymupdf.open(str(pdf_path)) as doc:
            for page in doc:
                pw, ph = float(page.rect.width), float(page.rect.height)
                text_parts.append(page.get_text("text"))
                for drawing in page.get_drawings():
                    fill = drawing.get("fill")
                    if fill is None or _is_white_fill(fill):
                        continue
                    for rect in _iter_rectangle_rects(drawing):
                        w, h = float(rect.width), float(rect.height)
                        if not (min_cell_pt <= w <= max_cell_pt and min_cell_pt <= h <= max_cell_pt):
                            continue
                        if w > 0.9 * pw or h > 0.9 * ph:
                            continue
                        aspect = w / max(h, 1e-9)
                        if aspect > 8.0 or aspect < 0.125:
                            continue
                        cells.append((w, h))
    except Exception as exc:
        return {"passed": False, "error": f"无法解析 PDF {pdf_path}: {type(exc).__name__}"}

    result: dict[str, Any] = {
        "heatmap_cells_detected": len(cells),
        "cells_detected": len(cells),
        "min_cells": min_cells,
    }
    aspect_ok = False
    if cells:
        med_w = float(median([cell[0] for cell in cells]))
        med_h = float(median([cell[1] for cell in cells]))
        aspect = med_w / max(med_h, 1e-9)
        rel = abs(aspect - float(orig_aspect)) / float(orig_aspect)
        aspect_ok = rel <= aspect_tol_rel
        result.update({
            "median_cell_pt": [round(med_w, 3), round(med_h, 3)],
            "cell_aspect_w_over_h": round(aspect, 5),
            "orig_anchor_aspect": float(orig_aspect),
            "relative_deviation": round(rel, 5),
            "tolerance": aspect_tol_rel,
        })
    else:
        result["error"] = f"Too few heatmap cells detected ({len(cells)}) in {pdf_path.name}"

    coverage: float | None = None
    coverage_ok = True
    matched: list[str] = []
    missing: list[str] = []
    if expected_elements is not None:
        plotted_text = "\n".join(str(item) for item in (plotted_elements or [])).casefold()
        pdf_text = "\n".join(text_parts).casefold()
        for element in expected_elements:
            needle = str(element).casefold()
            if needle and (needle in plotted_text or needle in pdf_text):
                matched.append(str(element))
            else:
                missing.append(str(element))
        coverage = len(matched) / len(expected_elements) if expected_elements else 1.0
        coverage_ok = coverage >= min_coverage
        result.update({
            "expected_elements": list(expected_elements),
            "matched_elements": matched,
            "missing_elements": missing,
            "element_coverage": round(coverage, 5),
            "min_coverage": min_coverage,
        })

    result["passed"] = bool(len(cells) >= min_cells and aspect_ok and coverage_ok)
    return result


def check_card_aspect_and_canvas_gap(
    *,
    card_checks: list[dict[str, Any]] | None = None,
    canvas_checks: list[dict[str, Any]] | None = None,
    base_dir: Path,
    card_tol_rel: float = 0.20,
    max_gap_ratio: float = 0.25,
) -> dict[str, Any]:
    """Check composite single-card aspect and canvas gap/placeholder ratio."""
    card_results: dict[str, Any] = {}
    card_ok = True
    for idx, item in enumerate(card_checks or []):
        cid = str(item.get("id") or f"card_{idx + 1}")
        try:
            if item.get("pdf"):
                pdf_path = _path_with_base(base_dir, item["pdf"])
                if not pdf_path.is_file():
                    raise WikiError(f"Missing PDF: {pdf_path}")
                with pymupdf.open(str(pdf_path)) as doc:
                    rect = doc[0].rect
                    width_in = float(rect.width) / 72.0
                    height_in = float(rect.height) / 72.0
            else:
                width_in = float(item.get("width_in"))
                height_in = float(item.get("height_in"))
            cards_x = int(item.get("cards_x", 1))
            cards_y = int(item.get("cards_y", 1))
            orig_aspect = float(item.get("orig_aspect"))
            if cards_x < 1 or cards_y < 1 or height_in <= 0 or orig_aspect <= 0:
                raise WikiError("cards_x/cards_y/height_in/orig_aspect 必须为正值")
            single_w = width_in / cards_x
            single_h = height_in / cards_y
            aspect = single_w / single_h
            tol = float(item.get("tol_rel", card_tol_rel))
            rel = abs(aspect - orig_aspect) / orig_aspect
            passed = rel <= tol
            card_results[cid] = {
                "rendered_size_in": [round(width_in, 4), round(height_in, 4)],
                "single_card_size_in": [round(single_w, 4), round(single_h, 4)],
                "single_card_aspect": round(aspect, 5),
                "orig_anchor_aspect": orig_aspect,
                "relative_deviation": round(rel, 5),
                "tolerance": tol,
                "passed": passed,
            }
        except Exception as exc:
            card_results[cid] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
            passed = False
        card_ok = card_ok and bool(card_results[cid].get("passed"))

    canvas_results: dict[str, Any] = {}
    canvas_ok = True
    for idx, item in enumerate(canvas_checks or []):
        cid = str(item.get("id") or f"canvas_{idx + 1}")
        try:
            canvas_w = float(item.get("canvas_width_in"))
            canvas_h = float(item.get("canvas_height_in"))
            total_area = canvas_w * canvas_h
            if total_area <= 0:
                raise WikiError("canvas_width_in/canvas_height_in 必须为正数")
            panels = item.get("panels") if isinstance(item.get("panels"), dict) else {}
            real_area = 0.0
            placeholder_area = 0.0
            placeholder_panels: list[str] = []
            for pid, panel in panels.items():
                if not isinstance(panel, dict):
                    continue
                area = float(panel.get("width_in", 0.0)) * float(panel.get("height_in", 0.0))
                marker = (str(panel.get("wiki_skeleton", "")) + " " + str(panel.get("native_fn", ""))).lower()
                if "placeholder" in marker or "make_minimal_gap_panel" in marker:
                    placeholder_area += area
                    placeholder_panels.append(str(pid))
                else:
                    real_area += area
            banner_area = 0.0
            for banner in item.get("banners") or []:
                if isinstance(banner, dict):
                    bw = float(banner.get("w_in", banner.get("width_in", 0.0)))
                    bh = float(banner.get("h_in", banner.get("height_in", 0.0)))
                    banner_area += bw * bh
            occupied = real_area + banner_area
            gap_ratio = 1.0 - occupied / total_area
            limit = float(item.get("max_gap_ratio", max_gap_ratio))
            passed = len(placeholder_panels) == 0 and gap_ratio <= limit
            canvas_results[cid] = {
                "canvas_in": [canvas_w, canvas_h],
                "rendered_real_panels": len(panels) - len(placeholder_panels),
                "placeholder_panels": placeholder_panels,
                "placeholder_panels_on_canvas": placeholder_panels,
                "placeholder_area_ratio": round(placeholder_area / total_area, 5),
                "occupied_real_area_ratio": round(occupied / total_area, 5),
                "gap_and_placeholder_area_ratio": round(gap_ratio, 5),
                "max_allowed_gap_ratio": limit,
                "passed": passed,
            }
        except Exception as exc:
            canvas_results[cid] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        canvas_ok = canvas_ok and bool(canvas_results[cid].get("passed"))

    return {
        "card_checks": card_results,
        "canvas_checks": canvas_results,
        "passed": bool((card_results or canvas_results) and card_ok and canvas_ok),
    }


def _line_annotation_entries(page: pymupdf.Page) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        data = page.get_text("dict")
    except Exception:
        return entries
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans") or []
            text = "".join(str(span.get("text", "")) for span in spans).strip()
            bbox = line.get("bbox") or block.get("bbox")
            if text and bbox and STAT_ANNOTATION_RE.search(text):
                entries.append({"text": text, "bbox": [float(v) for v in bbox]})
                continue
            for span in spans:
                stext = str(span.get("text", "")).strip()
                sbbox = span.get("bbox")
                if stext and sbbox and STAT_ANNOTATION_RE.search(stext):
                    entries.append({"text": stext, "bbox": [float(v) for v in sbbox]})
    return entries


def _circle_overlap_bbox(drawing: dict[str, Any]) -> list[float] | None:
    """Return a geometrically corrected bbox for vector circle primitives."""
    rect = drawing.get("rect")
    if rect is None:
        return None
    items = drawing.get("items") or []
    if not items or any(not item or item[0] != "c" for item in items):
        return None
    w, h = float(rect.width), float(rect.height)
    ratio = max(w, h) / max(min(w, h), 1e-9)
    if len(items) == 2 and 1.20 <= ratio <= 1.45:
        side = min(w, h)
        cx, cy = 0.5 * (float(rect.x0) + float(rect.x1)), 0.5 * (float(rect.y0) + float(rect.y1))
        return [cx - 0.5 * side, cy - 0.5 * side, cx + 0.5 * side, cy + 0.5 * side]
    if (len(items) == 4 and abs(w - h) <= 0.6) or (_closed_curve_chain(items) and abs(w - h) <= 0.6):
        return [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]
    return None


def _data_primitive_bboxes(page: pymupdf.Page) -> list[list[float]]:
    pw, ph = float(page.rect.width), float(page.rect.height)
    primitives: list[list[float]] = []
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None:
            continue
        w, h = float(rect.width), float(rect.height)
        fill = drawing.get("fill")
        if fill is not None and (w > 0.85 * pw or h > 0.85 * ph):
            continue
        items = drawing.get("items") or []
        if len(items) == 1 and items[0][0] == "l" and (w < 1.5 or h < 1.5):
            continue
        if fill is None and len(items) == 1 and items[0][0] == "re":
            if w * h > 0.5 * pw * ph:
                continue
        keep = False
        if any(item and item[0] == "c" for item in items):
            keep = True
        elif fill is not None and not _is_white_fill(fill):
            keep = True
        elif drawing.get("color") is not None:
            if len(items) > 1 or any(item and item[0] in ("c", "qu", "re") for item in items):
                keep = True
            elif len(items) == 1 and items[0][0] == "l" and w >= 1.5 and h >= 1.5:
                keep = True
        if keep:
            circle_bbox = _circle_overlap_bbox(drawing)
            primitives.append(circle_bbox if circle_bbox is not None else [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)])
    return primitives


def _intersects(a: list[float], b: list[float]) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def check_annotation_text_primitive_overlap(
    pdf_paths: list[Path],
    *,
    padding_pt: float = 0.5,
) -> dict[str, Any]:
    """Detect statistical annotation text colliding with vector data primitives."""
    collisions: list[dict[str, Any]] = []
    annotation_count = 0
    scanned = 0
    for raw_path in pdf_paths or []:
        pdf_path = Path(raw_path)
        if not pdf_path.is_file():
            raise WikiError(f"Missing PDF for overlap probe: {pdf_path}")
        scanned += 1
        with pymupdf.open(str(pdf_path)) as doc:
            for page in doc:
                primitives = _data_primitive_bboxes(page)
                for entry in _line_annotation_entries(page):
                    annotation_count += 1
                    x0, y0, x1, y1 = entry["bbox"]
                    padded = [x0 - padding_pt, y0 - padding_pt, x1 + padding_pt, y1 + padding_pt]
                    for primitive in primitives:
                        if _intersects(padded, primitive):
                            collisions.append({
                                "pdf": str(pdf_path),
                                "text": entry["text"],
                                "text_bbox": entry["bbox"],
                                "primitive_bbox": primitive,
                            })
    return {
        "pdfs_scanned": scanned,
        "stat_annotations_found": annotation_count,
        "collisions": collisions,
        "passed": len(collisions) == 0,
    }


def _read_coordinate_table(
    table_path: Path,
    *,
    x_col: str,
    y_col: str,
    sample_col: str | None,
    sample_value: str | None,
) -> tuple[list[float], list[float]]:
    suffixes = [s.lower() for s in table_path.suffixes]
    delimiter = "," if ".csv" in suffixes else "\t"
    opener = gzip.open if ".gz" in suffixes else open
    xs: list[float] = []
    ys: list[float] = []
    try:
        with opener(table_path, "rt", encoding="utf-8-sig", newline="") as handle:  # type: ignore[arg-type]
            reader = csv.DictReader(handle, delimiter=delimiter)
            if reader.fieldnames is None or x_col not in reader.fieldnames or y_col not in reader.fieldnames:
                raise WikiError(f"坐标表缺少列 {x_col}/{y_col}: {table_path}")
            for row in reader:
                if sample_col is not None and sample_value is not None:
                    if str(row.get(sample_col, "")) != str(sample_value):
                        continue
                try:
                    xv = float(str(row.get(x_col, "")))
                    yv = float(str(row.get(y_col, "")))
                except ValueError:
                    continue
                if math.isfinite(xv) and math.isfinite(yv):
                    xs.append(xv)
                    ys.append(yv)
    except OSError as exc:
        raise WikiError(f"无法读取坐标表 {table_path}: {type(exc).__name__}") from exc
    return xs, ys


def _transform_points(xvals: list[float], yvals: list[float], transform: str) -> tuple[list[float], list[float]]:
    if transform == "none":
        return xvals, yvals
    if transform == "swap_neg":
        return [-v for v in yvals], [-v for v in xvals]
    if transform == "swap":
        return list(yvals), list(xvals)
    if transform == "flip_x":
        return [-v for v in xvals], list(yvals)
    if transform == "flip_y":
        return list(xvals), [-v for v in yvals]
    raise WikiError(f"未知空间坐标 transform: {transform!r}")


def check_spatial_orientation(
    *,
    x: Sequence[float] | None = None,
    y: Sequence[float] | None = None,
    table_path: Path | None = None,
    x_col: str = "spatial_x",
    y_col: str = "spatial_y",
    sample_col: str | None = None,
    sample_value: str | None = None,
    transform: str = "none",
    pdf_path: Path | None = None,
    expected_angle_deg: float = 0.0,
    max_angle_diff_deg: float = 30.0,
    expected_orientation: str | None = None,
) -> dict[str, Any]:
    """Check spatial-slice orientation using coordinates, a table, or vector dots."""
    source = "direct"
    try:
        if x is not None and y is not None:
            xs = [float(v) for v in x]
            ys = [float(v) for v in y]
        elif table_path is not None:
            source = "table"
            xs, ys = _read_coordinate_table(
                Path(table_path), x_col=x_col, y_col=y_col,
                sample_col=sample_col, sample_value=sample_value,
            )
        elif pdf_path is not None:
            source = "pdf"
            if not Path(pdf_path).is_file():
                raise WikiError(f"Missing PDF for spatial orientation probe: {pdf_path}")
            circles = _iter_vector_circles(Path(pdf_path), min_diam_pt=0.5, max_diam_pt=30.0)
            xs = [float(rect.x0 + rect.x1) / 2.0 for _, rect in circles]
            ys = [float(rect.y0 + rect.y1) / 2.0 for _, rect in circles]
        else:
            raise WikiError("空间朝向检查需要 x/y、table_path 或 pdf_path 之一")
        if len(xs) != len(ys):
            raise WikiError("x/y 坐标长度不一致")
        xs, ys = _transform_points(xs, ys, transform)
    except WikiError as exc:
        return {"passed": False, "error": str(exc), "source": source}

    result: dict[str, Any] = {
        "source": source,
        "transform": transform,
        "n_points": len(xs),
        "expected_angle_deg": float(expected_angle_deg),
        "max_angle_diff_deg": float(max_angle_diff_deg),
    }
    if len(xs) < 2:
        result["error"] = f"坐标点不足（{len(xs)} < 2）"
        result["passed"] = False
        return result

    bbox_w = float(max(xs) - min(xs))
    bbox_h = float(max(ys) - min(ys))
    pts = np.column_stack([np.asarray(xs, dtype=float) - float(np.mean(xs)),
                           np.asarray(ys, dtype=float) - float(np.mean(ys))])
    cov = np.cov(pts.T)
    if not np.isfinite(cov).all() or float(np.max(np.abs(cov))) <= 1e-12:
        result.update({
            "bbox_w": round(bbox_w, 4), "bbox_h": round(bbox_h, 4),
            "error": "坐标协方差退化，无法估计主轴角度", "passed": False,
        })
        return result
    eigvals, eigvecs = np.linalg.eigh(cov)
    major = eigvecs[:, int(np.argmax(eigvals))]
    angle = math.degrees(math.atan2(float(major[1]), float(major[0]))) % 180.0
    raw_diff = abs(angle - float(expected_angle_deg)) % 180.0
    angle_diff = min(raw_diff, 180.0 - raw_diff)
    is_horizontal = bbox_w > bbox_h
    orientation_ok = True
    if expected_orientation == "horizontal":
        orientation_ok = is_horizontal
    elif expected_orientation == "vertical":
        orientation_ok = bbox_h > bbox_w
    elif expected_orientation is not None:
        return {**result, "error": f"未知 expected_orientation: {expected_orientation!r}", "passed": False}
    passed = angle_diff <= max_angle_diff_deg and orientation_ok
    result.update({
        "bbox_w": round(bbox_w, 4),
        "bbox_h": round(bbox_h, 4),
        "is_horizontal": is_horizontal,
        "angle_deg": round(angle, 4),
        "angle_diff_deg": round(angle_diff, 4),
        "expected_orientation": expected_orientation,
        "orientation_passed": orientation_ok,
        "passed": bool(passed),
    })
    return result


def _resolve_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _pdf_list_from_config(section: Any, cfg: dict[str, Any]) -> tuple[list[Any], float]:
    padding = 0.5
    paths: list[Any] = []
    if isinstance(section, dict):
        padding = float(section.get("padding_pt", padding))
        for key in ("pdfs", "pdf_paths", "overlap_pdfs"):
            if section.get(key):
                paths = _resolve_list(section.get(key))
                break
    elif section:
        paths = _resolve_list(section)
    if not paths and cfg.get("overlap_pdfs"):
        paths = _resolve_list(cfg.get("overlap_pdfs"))
    return paths, padding


def _panel_spec_canvas_checks(paper_dir: Path) -> list[dict[str, Any]]:
    spec_path = paper_dir / "src" / "figures" / "panel_spec.yaml"
    if not spec_path.is_file():
        return []
    data = _load_structured_file(spec_path)
    figures = data.get("figures") if isinstance(data, dict) else None
    if not isinstance(figures, dict):
        return []
    checks: list[dict[str, Any]] = []
    for fig_id, entry in figures.items():
        if not isinstance(entry, dict):
            continue
        if "canvas_width_in" not in entry or "canvas_height_in" not in entry:
            continue
        checks.append({
            "id": str(fig_id),
            "canvas_width_in": entry.get("canvas_width_in"),
            "canvas_height_in": entry.get("canvas_height_in"),
            "panels": entry.get("panels") or {},
            "banners": entry.get("banners") or [],
        })
    return checks


def _normalize_check_items(value: Any) -> list[Any]:
    """Accept either a list of checks or an id -> check mapping."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return [value]
    if "checks" in value and isinstance(value.get("checks"), (list, dict)):
        return _normalize_check_items(value.get("checks"))
    direct_keys = {"pdf", "pdf_path", "table_path", "x", "y", "orig_aspect", "expected_elements"}
    if any(key in value for key in direct_keys):
        return [value]
    items: list[Any] = []
    for key, item in value.items():
        if not isinstance(item, dict):
            return [value]
        copied = dict(item)
        copied.setdefault("id", str(key))
        items.append(copied)
    return items


def _auto_panel_spec_requested(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in {"auto", "enabled", "panel_spec", "true"}


def _safe_check(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        return {"passed": False, "error": f"{type(exc).__name__}: {exc}"}


def run_visual_gate_on_dir(
    paper_dir: Path,
    *,
    paper_id: str = "",
    gate_config_path: Path | None = None,
    whitelist_path: Path | None = None,
    out_path: Path | None = None,
    no_write: bool = False,
) -> dict[str, Any]:
    """Run all configured Plan A visual-fidelity probes for one paper directory."""
    paper_dir = Path(paper_dir).resolve()
    cfg_path = _existing_input_path_with_base(paper_dir, gate_config_path) if gate_config_path is not None else paper_dir / "src" / "figures" / "visual_gate.yaml"
    cfg: dict[str, Any] = {}
    if cfg_path.is_file():
        loaded = _load_structured_file(cfg_path)
        if loaded is not None and not isinstance(loaded, dict):
            raise WikiError(f"visual_gate 配置必须是对象: {cfg_path}")
        cfg = loaded or {}
    elif gate_config_path is not None:
        raise WikiError(f"visual_gate 配置不存在: {cfg_path}")

    wl_path = _existing_input_path_with_base(paper_dir, whitelist_path) if whitelist_path is not None else paper_dir / "src" / "figures" / "stat_whitelist.json"
    effective_whitelist = wl_path if wl_path.is_file() or whitelist_path is not None else None
    checks: dict[str, Any] = {}
    checks["static_stat_test_scan"] = _safe_check(
        scan_static_stat_tests, paper_dir, whitelist_path=effective_whitelist,
    )

    overlap_section = cfg.get("annotation_text_primitive_overlap")
    overlap_values, padding = _pdf_list_from_config(overlap_section, cfg)
    auto_discovered = False
    if not overlap_values:
        panels_pdf_root = paper_dir / "runs" / "panels"
        if panels_pdf_root.is_dir():
            overlap_values = [p for p in sorted(panels_pdf_root.rglob("*.pdf"))]
            auto_discovered = bool(overlap_values)
    if overlap_values:
        overlap_paths = [_path_with_base(paper_dir, value) for value in overlap_values]
        checks["annotation_text_primitive_overlap"] = _safe_check(
            check_annotation_text_primitive_overlap, overlap_paths, padding_pt=padding,
        )
        checks["annotation_text_primitive_overlap"]["auto_discovered"] = auto_discovered
    else:
        checks["annotation_text_primitive_overlap"] = {
            "pdfs_scanned": 0, "stat_annotations_found": 0, "collisions": [],
            "skipped": True, "passed": True,
        }

    scatter_section = cfg.get("cross_fig_scatter_dots")
    if scatter_section:
        if isinstance(scatter_section, dict):
            default_tol = float(scatter_section.get("default_tol_rel", 0.15))
            spread = float(scatter_section.get("max_spread", 0.05))
            if "panels" in scatter_section or "panel_specs" in scatter_section:
                panel_specs = _normalize_check_items(scatter_section.get("panels") or scatter_section.get("panel_specs") or [])
            else:
                panel_specs = _normalize_check_items(scatter_section)
        else:
            panel_specs = _normalize_check_items(scatter_section)
            default_tol = 0.15
            spread = 0.05
        checks["cross_fig_scatter_dots"] = _safe_check(
            check_cross_fig_scatter_dots, panel_specs, base_dir=paper_dir,
            default_tol_rel=default_tol, max_spread=spread,
        )

    heatmap_section = cfg.get("heatmap_checks") or cfg.get("heatmap_check")
    if heatmap_section:
        heatmap_items = _normalize_check_items(heatmap_section)
        heatmap_results: dict[str, Any] = {}
        heatmap_ok = bool(heatmap_items)
        for idx, item in enumerate(heatmap_items):
            if not isinstance(item, dict):
                heatmap_results[f"heatmap_{idx + 1}"] = {"passed": False, "error": "heatmap check must be a mapping"}
                heatmap_ok = False
                continue
            hid = str(item.get("id") or f"heatmap_{idx + 1}")
            kwargs = {k: v for k, v in item.items() if k not in {"id", "pdf", "pdf_path"}}
            pdf_value = item.get("pdf") or item.get("pdf_path")
            heatmap_results[hid] = _safe_check(
                check_heatmap_cell_and_coverage, _path_with_base(paper_dir, pdf_value or ""), **kwargs,
            )
            heatmap_ok = heatmap_ok and bool(heatmap_results[hid].get("passed"))
        checks["heatmap_checks"] = {"checks": heatmap_results, "passed": heatmap_ok}

    card_section = cfg.get("card_aspect_and_canvas_gap")
    if card_section:
        if card_section is True:
            card_section = {}
        if not isinstance(card_section, dict):
            raise WikiError("card_aspect_and_canvas_gap 配置必须是对象或 true")
        card_checks = card_section.get("card_checks")
        canvas_checks = card_section.get("canvas_checks")
        auto_panel_spec = bool(card_section.get("auto_panel_spec") or card_section.get("use_panel_spec") or card_section.get("enabled"))
        if (canvas_checks is None and auto_panel_spec) or _auto_panel_spec_requested(canvas_checks):
            canvas_checks = _panel_spec_canvas_checks(paper_dir)
        card_checks = _normalize_check_items(card_checks)
        canvas_checks = _normalize_check_items(canvas_checks)
        checks["card_aspect_and_canvas_gap"] = _safe_check(
            check_card_aspect_and_canvas_gap,
            card_checks=card_checks,
            canvas_checks=canvas_checks,
            base_dir=paper_dir,
            card_tol_rel=float(card_section.get("card_tol_rel", 0.20)),
            max_gap_ratio=float(card_section.get("max_gap_ratio", 0.25)),
        )

    spatial_section = cfg.get("spatial_orientation_checks") or cfg.get("spatial_orientation_check")
    if spatial_section:
        spatial_items = _normalize_check_items(spatial_section)
        spatial_results: dict[str, Any] = {}
        spatial_ok = bool(spatial_items)
        for idx, item in enumerate(spatial_items):
            if not isinstance(item, dict):
                spatial_results[f"spatial_{idx + 1}"] = {"passed": False, "error": "spatial check must be a mapping"}
                spatial_ok = False
                continue
            sid = str(item.get("id") or f"spatial_{idx + 1}")
            kwargs = dict(item)
            kwargs.pop("id", None)
            for key in ("table_path", "pdf_path"):
                if kwargs.get(key):
                    kwargs[key] = _path_with_base(paper_dir, kwargs[key])
            spatial_results[sid] = _safe_check(check_spatial_orientation, **kwargs)
            spatial_ok = spatial_ok and bool(spatial_results[sid].get("passed"))
        checks["spatial_orientation_checks"] = {"checks": spatial_results, "passed": spatial_ok}

    passed = all(bool(check.get("passed")) for check in checks.values())
    report: dict[str, Any] = {
        "schema_version": 1,
        "paper_id": paper_id or paper_dir.name,
        "generated_utc": _utc_now(),
        "passed": bool(passed),
        "checks": checks,
        "report_path": None,
    }
    target = Path(out_path) if out_path is not None else paper_dir / "runs" / "visual_fidelity_gate.json"
    if not no_write:
        report["report_path"] = str(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    return report


def run_visual_gate(
    config,
    paper_id: str,
    *,
    gate_config_path: Path | None = None,
    whitelist_path: Path | None = None,
    out_path: Path | None = None,
    no_write: bool = False,
) -> dict[str, Any]:
    """Resolve a paper workspace from Config and run the Plan A visual gate."""
    from .paper import _paper_dir

    return run_visual_gate_on_dir(
        _paper_dir(config, paper_id),
        paper_id=paper_id,
        gate_config_path=gate_config_path,
        whitelist_path=whitelist_path,
        out_path=out_path,
        no_write=no_write,
    )
