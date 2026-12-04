"""Deterministic Plan A visual-fidelity and statistical-hygiene gates.

The module is deliberately project-agnostic: every probe takes explicit paths or
paper-local configuration and returns structured JSON-serializable evidence.
Heavy optional dependencies (`numpy`, `pymupdf`) are imported lazily inside the
probes that need them so unrelated CLI commands never fail on import.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Sequence

import yaml

from .errors import WikiError

# Reject R identifier/accessor prefixes (`my.wilcox.test`, `foo_t.test`, `obj$t.test`),
# while matching bare `wilcox.test(...)`, namespace-qualified `stats::wilcox.test(...)`,
# and multiline calls `(stats::wilcox.test\n  (x, y))`.
STAT_FN_PAT = re.compile(
    r"(?<![A-Za-z0-9_.$@])(wilcox\.test|t\.test|cor\.test|chisq\.test|fisher\.test|kruskal\.test)\s*\("
)
STAT_ANNOTATION_RE = re.compile(
    r"(?:\b(?:P|p|FDR|fdr|padj|p\.adj|R|r|rho|ρ)\s*[=<>≤≥])",
    re.UNICODE,
)
_WHITE = (1.0, 1.0, 1.0)
_KNOWN_GATE_CONFIG_KEYS = frozenset({
    "schema_version",
    "annotation_text_primitive_overlap",
    "overlap_pdfs",
    "cross_fig_scatter_dots",
    "heatmap_checks",
    "heatmap_check",
    "card_aspect_and_canvas_gap",
    "spatial_orientation_checks",
    "spatial_orientation_check",
    "stat_whitelist",
    "allowed_stat_counts",
    "prototype_calibration",
    "require_prototype_calibration",
    "orig_crop_manifest",
    "tooling_only_notes",
})
_GEOMETRY_CONFIG_KEYS = frozenset({
    "annotation_text_primitive_overlap",
    "overlap_pdfs",
    "cross_fig_scatter_dots",
    "heatmap_checks",
    "heatmap_check",
    "card_aspect_and_canvas_gap",
    "spatial_orientation_checks",
    "spatial_orientation_check",
})
_RAW_OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_digest_key(path: Path, paper_dir: Path) -> str:
    try:
        return path.resolve().relative_to(paper_dir.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _collect_file_digests(paths: set[Path], paper_dir: Path) -> dict[str, dict[str, Any]]:
    digests: dict[str, dict[str, Any]] = {}
    for fp in sorted(paths, key=lambda p: str(p)):
        if fp.is_file():
            key = _file_digest_key(fp, paper_dir)
            digests[key] = {
                "sha256": _sha256_file(fp),
                "size_bytes": int(fp.stat().st_size),
            }
    return digests


def _import_numpy() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError as exc:
        raise WikiError("缺少依赖 numpy，请先安装 skills/research-wiki/requirements.lock.txt") from exc
    return np


def _import_pymupdf() -> Any:
    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise WikiError("缺少依赖 PyMuPDF (pymupdf)，请先安装 skills/research-wiki/requirements.lock.txt") from exc
    return pymupdf


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_number(
    value: Any,
    name: str,
    *,
    positive: bool = False,
    non_negative: bool = False,
    integer: bool = False,
) -> float | int:
    if value is None or isinstance(value, bool):
        raise WikiError(f"参数 {name} 必须是有效数值（收到: {value!r}）")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise WikiError(f"参数 {name} 必须是有效数值（收到: {value!r}）") from exc
    if not math.isfinite(num):
        raise WikiError(f"参数 {name} 必须是有限数值（收到: {value!r}）")
    if integer:
        if not float(num).is_integer():
            raise WikiError(f"参数 {name} 必须是整数（收到: {value!r}）")
        out: float | int = int(num)
    else:
        out = num
    if positive and out <= 0:
        raise WikiError(f"参数 {name} 必须为正数（收到: {value!r}）")
    if non_negative and out < 0:
        raise WikiError(f"参数 {name} 必须为非负数（收到: {value!r}）")
    return out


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


def _try_consume_r_raw_string(text: str, start: int, out: list[str]) -> int | None:
    """Consume an R 4.0+ raw string `r"(...)"` / `R"--[...]--"` preserving newlines."""
    n = len(text)
    if start + 2 >= n or text[start] not in ("r", "R"):
        return None
    if start > 0 and (text[start - 1].isalnum() or text[start - 1] in ("_", ".")):
        return None
    quote = text[start + 1]
    if quote not in ('"', "'"):
        return None
    idx = start + 2
    dashes = 0
    while idx < n and text[idx] == "-":
        dashes += 1
        idx += 1
    if idx >= n or text[idx] not in _RAW_OPEN_TO_CLOSE:
        return None
    closing_seq = _RAW_OPEN_TO_CLOSE[text[idx]] + ("-" * dashes) + quote
    end_idx = text.find(closing_seq, idx + 1)
    stop = (end_idx + len(closing_seq)) if end_idx != -1 else n
    for pos in range(start, stop):
        if text[pos] not in "\r\n":
            out[pos] = " "
    return stop


def _strip_r_comments_and_strings(text: str) -> str:
    """Blank R `#` comments, multiline quotes, and R 4.0+ raw strings while preserving line numbers."""
    out = list(text)
    n = len(text)
    idx = 0
    while idx < n:
        ch = text[idx]
        if ch == "#":
            while idx < n and text[idx] not in "\r\n":
                out[idx] = " "
                idx += 1
            continue
        if ch in ("r", "R"):
            next_pos = _try_consume_r_raw_string(text, idx, out)
            if next_pos is not None:
                idx = next_pos
                continue
        if ch in ("'", '"', "`"):
            quote = ch
            out[idx] = " "
            idx += 1
            escaped = False
            while idx < n:
                cur = text[idx]
                if cur not in "\r\n":
                    out[idx] = " "
                if escaped:
                    escaped = False
                elif cur == "\\":
                    escaped = True
                elif cur == quote:
                    idx += 1
                    break
                idx += 1
            continue
        idx += 1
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

    Comments, multiline quoted strings, and R 4.0+ raw strings are stripped
    before matching across the full script so multiline calls are caught with
    exact starting line numbers while `my.wilcox.test` / `foo_t.test` are ignored.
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
            violations.append({
                "script": rel, "actual": 0, "allowed": allowed_map.get(rel, 0),
                "hits": [], "error": f"无法读取: {type(exc).__name__}",
            })
            continue
        hits: list[dict[str, Any]] = []
        for match in STAT_FN_PAT.finditer(stripped):
            lineno = stripped.count("\n", 0, match.start()) + 1
            hits.append({"line": lineno, "fn": match.group(1), "match": match.group(0).strip()})
        per_file[rel] = hits
        actual = len(hits)
        allowed = allowed_map.get(rel, 0)
        if actual > allowed:
            violations.append({"script": rel, "actual": actual, "allowed": allowed, "hits": hits})

    return {
        "status": "checked",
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
) -> list[tuple[float, Any]]:
    pymupdf = _import_pymupdf()
    found: list[tuple[float, Any]] = []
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
    min_count_i = int(_parse_number(min_count, "min_count", integer=True))
    if min_count_i < 1:
        return {
            "status": "missing_evidence",
            "vector_circles_detected": 0,
            "min_count": min_count_i,
            "passed": False,
            "error": f"min_count 必须 >= 1（收到: {min_count!r}），禁止以 0 个点放行空图",
        }
    tol_f = float(_parse_number(tol_rel, "tol_rel", non_negative=True))
    min_d_f = float(_parse_number(min_diam_pt, "min_diam_pt", positive=True))
    max_d_f = float(_parse_number(max_diam_pt, "max_diam_pt", positive=True))
    if min_d_f > max_d_f:
        raise WikiError("min_diam_pt 不能大于 max_diam_pt")
    anchor_f: float | None = None
    if anchor_diameter_pt is not None:
        anchor_f = float(_parse_number(anchor_diameter_pt, "anchor_diameter_pt", positive=True))

    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return {"status": "missing_evidence", "passed": False, "error": f"Missing PDF: {pdf_path}"}
    try:
        circles = _iter_vector_circles(pdf_path, min_diam_pt=min_d_f, max_diam_pt=max_d_f)
    except WikiError:
        raise
    except Exception as exc:
        return {"status": "checked", "passed": False, "error": f"无法解析 PDF {pdf_path}: {type(exc).__name__}"}

    diameters = [item[0] for item in circles]
    enough = len(diameters) >= min_count_i
    result: dict[str, Any] = {
        "status": "checked" if enough else "missing_evidence",
        "vector_circles_detected": len(diameters),
        "min_count": min_count_i,
        "passed": enough,
    }
    if not enough:
        result["error"] = f"Too few vector circles detected ({len(diameters)}) in {pdf_path.name}"
    if diameters:
        med_d = float(median(diameters))
        result.update({
            "median_diameter_pt": round(med_d, 4),
            "min_diameter_pt": round(float(min(diameters)), 4),
            "max_diameter_pt": round(float(max(diameters)), 4),
        })
        if anchor_f is not None:
            rel = abs(med_d - anchor_f) / anchor_f
            result.update({
                "anchor_diameter_pt": anchor_f,
                "relative_deviation": round(rel, 5),
                "tolerance": tol_f,
            })
            result["passed"] = enough and rel <= tol_f
    elif anchor_f is not None:
        result.update({
            "anchor_diameter_pt": anchor_f,
            "tolerance": tol_f,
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
    tol_default = float(_parse_number(default_tol_rel, "default_tol_rel", non_negative=True))
    spread_limit = float(_parse_number(max_spread, "max_spread", non_negative=True))
    if not panel_specs:
        return {
            "status": "missing_evidence",
            "panels": {},
            "cross_figure_relative_spread": None,
            "max_allowed_spread": spread_limit,
            "passed": False,
            "error": "cross_fig_scatter_dots 面板配置为空，缺少实测证据",
        }

    panels: dict[str, Any] = {}
    medians: list[float] = []
    individual_ok = True
    any_missing = False
    for idx, spec in enumerate(panel_specs):
        if not isinstance(spec, dict):
            panels[f"panel_{idx + 1}"] = {"status": "missing_evidence", "passed": False, "error": "panel spec must be a mapping"}
            individual_ok = False
            any_missing = True
            continue
        pid = str(spec.get("id") or f"panel_{idx + 1}")
        pdf_value = spec.get("pdf")
        if not pdf_value:
            panels[pid] = {"status": "missing_evidence", "passed": False, "error": "missing pdf path"}
            individual_ok = False
            any_missing = True
            continue
        if spec.get("anchor_diameter_pt") is None:
            panels[pid] = {
                "status": "missing_evidence",
                "passed": False,
                "error": "缺少原图锚点 anchor_diameter_pt，禁止无锚点放行",
            }
            individual_ok = False
            any_missing = True
            continue
        try:
            res = measure_pdf_vector_circles(
                _path_with_base(base_dir, pdf_value),
                anchor_diameter_pt=spec.get("anchor_diameter_pt"),
                tol_rel=float(_parse_number(spec.get("tol_rel", tol_default), "tol_rel", non_negative=True)),
                min_count=int(_parse_number(spec.get("min_count", 5), "min_count", integer=True)),
            )
        except Exception as exc:
            res = {"status": "checked", "passed": False, "error": f"{type(exc).__name__}: {exc}"}
        panels[pid] = res
        if res.get("status") == "missing_evidence":
            any_missing = True
        if not res.get("passed"):
            individual_ok = False
        med = res.get("median_diameter_pt")
        if isinstance(med, (int, float)) and med > 0:
            medians.append(float(med))

    spread: float | None = None
    spread_ok = True
    if len(medians) >= 2:
        spread = (max(medians) - min(medians)) / min(medians)
        spread_ok = spread <= spread_limit
    return {
        "status": "missing_evidence" if any_missing else "checked",
        "panels": panels,
        "cross_figure_relative_spread": round(spread, 5) if spread is not None else None,
        "max_allowed_spread": spread_limit,
        "passed": bool(individual_ok and spread_ok and not any_missing),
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


def _element_present_in_text(element: str, text: str) -> bool:
    needle = str(element or "").strip()
    if not needle:
        return False
    pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(needle)}(?![A-Za-z0-9_])", re.IGNORECASE)
    return bool(pat.search(text))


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
    """Measure heatmap cell aspect ratio and PDF-verified expected-element coverage.

    Element matching uses exact token/word boundaries so `CD4` never matches `CD4A`,
    and `plotted_elements` from config cannot bypass real PDF text verification.
    """
    orig_ar = float(_parse_number(orig_aspect, "orig_aspect", positive=True))
    tol_f = float(_parse_number(aspect_tol_rel, "aspect_tol_rel", non_negative=True))
    min_cov_f = float(_parse_number(min_coverage, "min_coverage", non_negative=True))
    min_c_pt = float(_parse_number(min_cell_pt, "min_cell_pt", positive=True))
    max_c_pt = float(_parse_number(max_cell_pt, "max_cell_pt", positive=True))
    min_cells_i = int(_parse_number(min_cells, "min_cells", positive=True, integer=True))

    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        return {"status": "missing_evidence", "passed": False, "error": f"Missing PDF: {pdf_path}"}

    pymupdf = _import_pymupdf()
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
                        if not (min_c_pt <= w <= max_c_pt and min_c_pt <= h <= max_c_pt):
                            continue
                        if w > 0.9 * pw or h > 0.9 * ph:
                            continue
                        aspect = w / max(h, 1e-9)
                        if aspect > 8.0 or aspect < 0.125:
                            continue
                        cells.append((w, h))
    except Exception as exc:
        return {"status": "checked", "passed": False, "error": f"无法解析 PDF {pdf_path}: {type(exc).__name__}"}

    enough_cells = len(cells) >= min_cells_i
    result: dict[str, Any] = {
        "status": "checked" if enough_cells else "missing_evidence",
        "heatmap_cells_detected": len(cells),
        "cells_detected": len(cells),
        "min_cells": min_cells_i,
    }
    aspect_ok = False
    if cells:
        med_w = float(median([cell[0] for cell in cells]))
        med_h = float(median([cell[1] for cell in cells]))
        aspect = med_w / max(med_h, 1e-9)
        rel = abs(aspect - orig_ar) / orig_ar
        aspect_ok = rel <= tol_f
        result.update({
            "median_cell_pt": [round(med_w, 3), round(med_h, 3)],
            "cell_aspect_w_over_h": round(aspect, 5),
            "orig_anchor_aspect": orig_ar,
            "relative_deviation": round(rel, 5),
            "tolerance": tol_f,
        })
    else:
        result["error"] = f"Too few heatmap cells detected ({len(cells)}) in {pdf_path.name}"

    coverage: float | None = None
    coverage_ok = True
    matched: list[str] = []
    missing: list[str] = []
    if expected_elements is not None:
        if len(expected_elements) == 0:
            result["status"] = "missing_evidence"
            result["error"] = "expected_elements 为空列表，缺少点名元素清单"
            coverage_ok = False
        else:
            pdf_text = "\n".join(text_parts)
            # Only real PDF text counts; config-supplied plotted_elements cannot fake coverage.
            for element in expected_elements:
                if _element_present_in_text(str(element), pdf_text):
                    matched.append(str(element))
                else:
                    missing.append(str(element))
            coverage = len(matched) / len(expected_elements)
            coverage_ok = coverage >= min_cov_f
            result.update({
                "expected_elements": list(expected_elements),
                "matched_elements": matched,
                "missing_elements": missing,
                "element_coverage": round(coverage, 5),
                "min_coverage": min_cov_f,
                "evidence_source": "pdf_text",
            })
            if plotted_elements is not None:
                result["ignored_unverified_plotted_elements_count"] = len(plotted_elements)

    result["passed"] = bool(enough_cells and aspect_ok and coverage_ok)
    return result


def _extract_pdf_card_rects(page: Any) -> list[tuple[float, float, float, float]]:
    """Extract distinct top-level card frame/box rectangles from a composite PDF page."""
    pw, ph = float(page.rect.width), float(page.rect.height)
    raw_rects: list[tuple[float, float, float, float]] = []
    for drawing in page.get_drawings():
        for rect in _iter_rectangle_rects(drawing):
            x0, y0, x1, y1 = float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
            w, h = x1 - x0, y1 - y0
            if w < 0.10 * pw or h < 0.10 * ph:
                continue
            if w > 0.95 * pw and h > 0.95 * ph:
                continue
            raw_rects.append((x0, y0, x1, y1))

    # Deduplicate near-identical rects (e.g. fill + stroke of same card)
    deduped: list[tuple[float, float, float, float]] = []
    for cand in sorted(raw_rects, key=lambda r: (-(r[2] - r[0]) * (r[3] - r[1]), r[1], r[0])):
        if any(
            abs(cand[0] - prev[0]) <= 2.0 and abs(cand[1] - prev[1]) <= 2.0
            and abs(cand[2] - prev[2]) <= 2.0 and abs(cand[3] - prev[3]) <= 2.0
            for prev in deduped
        ):
            continue
        # Skip boxes strictly nested inside an already-selected outer card frame
        if any(
            prev[0] - 1.0 <= cand[0] and prev[1] - 1.0 <= cand[1]
            and cand[2] <= prev[2] + 1.0 and cand[3] <= prev[3] + 1.0
            for prev in deduped
        ):
            continue
        deduped.append(cand)
    deduped.sort(key=lambda r: (round(r[1], 1), round(r[0], 1)))
    return deduped


def _rect_union_area(rects: list[tuple[float, float, float, float]], canvas_w: float, canvas_h: float) -> float:
    """Exact 2D union area of axis-aligned rectangles clipped to [0, canvas_w] x [0, canvas_h]."""
    clipped: list[tuple[float, float, float, float]] = []
    xs_set: set[float] = set()
    for x0, y0, x1, y1 in rects:
        cx0 = max(0.0, min(canvas_w, x0))
        cy0 = max(0.0, min(canvas_h, y0))
        cx1 = max(0.0, min(canvas_w, x1))
        cy1 = max(0.0, min(canvas_h, y1))
        if cx1 > cx0 and cy1 > cy0:
            clipped.append((cx0, cy0, cx1, cy1))
            xs_set.add(cx0)
            xs_set.add(cx1)
    if not clipped:
        return 0.0
    xs = sorted(xs_set)
    area = 0.0
    for i in range(len(xs) - 1):
        xa, xb = xs[i], xs[i + 1]
        dx = xb - xa
        if dx <= 0:
            continue
        intervals = sorted((y0, y1) for x0, y0, x1, y1 in clipped if x0 <= xa and x1 >= xb)
        if not intervals:
            continue
        cur_y0, cur_y1 = intervals[0]
        covered_y = 0.0
        for ny0, ny1 in intervals[1:]:
            if ny0 <= cur_y1:
                cur_y1 = max(cur_y1, ny1)
            else:
                covered_y += cur_y1 - cur_y0
                cur_y0, cur_y1 = ny0, ny1
        covered_y += cur_y1 - cur_y0
        area += dx * covered_y
    return area


def _extract_panel_rect(panel: dict[str, Any]) -> tuple[tuple[float, float, float, float] | None, float]:
    """Return (optional (x0,y0,x1,y1), positive area) for a panel or banner dict."""
    if "bbox" in panel and isinstance(panel["bbox"], (list, tuple)) and len(panel["bbox"]) == 4:
        x0 = float(_parse_number(panel["bbox"][0], "bbox[0]"))
        y0 = float(_parse_number(panel["bbox"][1], "bbox[1]"))
        x1 = float(_parse_number(panel["bbox"][2], "bbox[2]"))
        y1 = float(_parse_number(panel["bbox"][3], "bbox[3]"))
        if x1 <= x0 or y1 <= y0:
            raise WikiError(f"panel bbox 宽/高必须为正数: {panel['bbox']!r}")
        return (x0, y0, x1, y1), (x1 - x0) * (y1 - y0)

    w_raw = panel.get("width_in", panel.get("w_in"))
    h_raw = panel.get("height_in", panel.get("h_in"))
    w = float(_parse_number(w_raw, "width_in", positive=True))
    h = float(_parse_number(h_raw, "height_in", positive=True))
    x_raw = panel.get("x_in", panel.get("x0", panel.get("x")))
    y_raw = panel.get("y_in", panel.get("y0", panel.get("y")))
    if x_raw is not None and y_raw is not None:
        x0 = float(_parse_number(x_raw, "x_in"))
        y0 = float(_parse_number(y_raw, "y_in"))
        return (x0, y0, x0 + w, y0 + h), w * h
    return None, w * h


def check_card_aspect_and_canvas_gap(
    *,
    card_checks: list[dict[str, Any]] | None = None,
    canvas_checks: list[dict[str, Any]] | None = None,
    base_dir: Path,
    card_tol_rel: float = 0.20,
    max_gap_ratio: float = 0.25,
) -> dict[str, Any]:
    """Check composite single-card aspect (per-card PDF geometry) and exact canvas gap ratio."""
    tol_default = float(_parse_number(card_tol_rel, "card_tol_rel", non_negative=True))
    gap_default = float(_parse_number(max_gap_ratio, "max_gap_ratio", non_negative=True))
    card_results: dict[str, Any] = {}
    card_ok = True
    for idx, item in enumerate(card_checks or []):
        cid = str(item.get("id") or f"card_{idx + 1}") if isinstance(item, dict) else f"card_{idx + 1}"
        try:
            if not isinstance(item, dict):
                raise WikiError("card check 必须是对象")
            cards_x = int(_parse_number(item.get("cards_x", 1), "cards_x", positive=True, integer=True))
            cards_y = int(_parse_number(item.get("cards_y", 1), "cards_y", positive=True, integer=True))
            orig_aspect = float(_parse_number(item.get("orig_aspect"), "orig_aspect", positive=True))
            tol = float(_parse_number(item.get("tol_rel", tol_default), "tol_rel", non_negative=True))

            measured_cards: list[dict[str, Any]] = []
            if item.get("pdf"):
                pdf_path = _path_with_base(base_dir, item["pdf"])
                if not pdf_path.is_file():
                    raise WikiError(f"Missing PDF: {pdf_path}")
                pymupdf = _import_pymupdf()
                with pymupdf.open(str(pdf_path)) as doc:
                    page = doc[0]
                    rect = page.rect
                    width_in = float(rect.width) / 72.0
                    height_in = float(rect.height) / 72.0
                    if cards_x * cards_y > 1 or item.get("measure_individual_cards"):
                        card_rects = _extract_pdf_card_rects(page)
                        if len(card_rects) >= 2:
                            for c_idx, (x0, y0, x1, y1) in enumerate(card_rects, 1):
                                cw_in = (x1 - x0) / 72.0
                                ch_in = (y1 - y0) / 72.0
                                c_ar = cw_in / ch_in
                                c_rel = abs(c_ar - orig_aspect) / orig_aspect
                                measured_cards.append({
                                    "card_index": c_idx,
                                    "size_in": [round(cw_in, 4), round(ch_in, 4)],
                                    "aspect": round(c_ar, 5),
                                    "relative_deviation": round(c_rel, 5),
                                    "passed": c_rel <= tol,
                                })
            else:
                width_in = float(_parse_number(item.get("width_in"), "width_in", positive=True))
                height_in = float(_parse_number(item.get("height_in"), "height_in", positive=True))

            if measured_cards:
                max_rel = max(c["relative_deviation"] for c in measured_cards)
                passed = all(c["passed"] for c in measured_cards)
                card_results[cid] = {
                    "status": "checked",
                    "rendered_size_in": [round(width_in, 4), round(height_in, 4)],
                    "measurement_mode": "per_card_pdf_geometry",
                    "measured_cards": measured_cards,
                    "single_card_aspect": measured_cards[0]["aspect"],
                    "orig_anchor_aspect": orig_aspect,
                    "max_relative_deviation": round(max_rel, 5),
                    "relative_deviation": round(max_rel, 5),
                    "tolerance": tol,
                    "passed": passed,
                }
            else:
                single_w = width_in / cards_x
                single_h = height_in / cards_y
                aspect = single_w / single_h
                rel = abs(aspect - orig_aspect) / orig_aspect
                passed = rel <= tol
                card_results[cid] = {
                    "status": "checked",
                    "rendered_size_in": [round(width_in, 4), round(height_in, 4)],
                    "measurement_mode": "page_grid_division",
                    "single_card_size_in": [round(single_w, 4), round(single_h, 4)],
                    "single_card_aspect": round(aspect, 5),
                    "orig_anchor_aspect": orig_aspect,
                    "relative_deviation": round(rel, 5),
                    "tolerance": tol,
                    "passed": passed,
                }
        except Exception as exc:
            card_results[cid] = {"status": "checked", "passed": False, "error": f"{type(exc).__name__}: {exc}"}
        card_ok = card_ok and bool(card_results[cid].get("passed"))

    canvas_results: dict[str, Any] = {}
    canvas_ok = True
    for idx, item in enumerate(canvas_checks or []):
        cid = str(item.get("id") or f"canvas_{idx + 1}") if isinstance(item, dict) else f"canvas_{idx + 1}"
        try:
            if not isinstance(item, dict):
                raise WikiError("canvas check 必须是对象")
            canvas_w = float(_parse_number(item.get("canvas_width_in"), "canvas_width_in", positive=True))
            canvas_h = float(_parse_number(item.get("canvas_height_in"), "canvas_height_in", positive=True))
            total_area = canvas_w * canvas_h
            panels = item.get("panels") if isinstance(item.get("panels"), dict) else {}
            if not panels:
                raise WikiError("canvas_checks.panels 不能为空")

            real_rects: list[tuple[float, float, float, float]] = []
            real_area_unpositioned = 0.0
            placeholder_rects: list[tuple[float, float, float, float]] = []
            placeholder_area_unpositioned = 0.0
            placeholder_panels: list[str] = []

            for pid, panel in panels.items():
                if not isinstance(panel, dict):
                    raise WikiError(f"panel {pid!r} 必须是对象")
                rect, area = _extract_panel_rect(panel)
                marker = (str(panel.get("wiki_skeleton", "")) + " " + str(panel.get("native_fn", ""))).lower()
                is_ph = "placeholder" in marker or "make_minimal_gap_panel" in marker
                if is_ph:
                    placeholder_panels.append(str(pid))
                    if rect is not None:
                        placeholder_rects.append(rect)
                    else:
                        placeholder_area_unpositioned += area
                else:
                    if rect is not None:
                        real_rects.append(rect)
                    else:
                        real_area_unpositioned += area

            for banner in item.get("banners") or []:
                if isinstance(banner, dict):
                    rect, area = _extract_panel_rect(banner)
                    if rect is not None:
                        real_rects.append(rect)
                    else:
                        real_area_unpositioned += area

            if real_rects:
                occupied_real = _rect_union_area(real_rects, canvas_w, canvas_h) + real_area_unpositioned
                occupied_real = min(occupied_real, total_area)
                area_mode = "union_clipped"
            else:
                occupied_real = min(real_area_unpositioned, total_area)
                area_mode = "sum_clamped"

            placeholder_area = (
                min(_rect_union_area(placeholder_rects, canvas_w, canvas_h) + placeholder_area_unpositioned, total_area)
                if placeholder_rects else min(placeholder_area_unpositioned, total_area)
            )
            gap_ratio = max(0.0, 1.0 - occupied_real / total_area)
            limit = float(_parse_number(item.get("max_gap_ratio", gap_default), "max_gap_ratio", non_negative=True))
            passed = len(placeholder_panels) == 0 and gap_ratio <= limit
            canvas_results[cid] = {
                "status": "checked",
                "canvas_in": [canvas_w, canvas_h],
                "area_calculation_mode": area_mode,
                "rendered_real_panels": len(panels) - len(placeholder_panels),
                "placeholder_panels": placeholder_panels,
                "placeholder_panels_on_canvas": placeholder_panels,
                "placeholder_area_ratio": round(placeholder_area / total_area, 5),
                "occupied_real_area_ratio": round(occupied_real / total_area, 5),
                "gap_and_placeholder_area_ratio": round(gap_ratio, 5),
                "max_allowed_gap_ratio": limit,
                "passed": passed,
            }
        except Exception as exc:
            canvas_results[cid] = {"status": "checked", "passed": False, "error": f"{type(exc).__name__}: {exc}"}
        canvas_ok = canvas_ok and bool(canvas_results[cid].get("passed"))

    has_any = bool(card_results or canvas_results)
    return {
        "status": "checked" if has_any else "missing_evidence",
        "card_checks": card_results,
        "canvas_checks": canvas_results,
        "passed": bool(has_any and card_ok and canvas_ok),
        **({} if has_any else {"error": "card_checks 与 canvas_checks 均为空，缺少实测证据"}),
    }


def _line_annotation_entries(page: Any) -> list[dict[str, Any]]:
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


def _intersects(a: list[float], b: list[float]) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _segment_intersects_rect(
    x1: float, y1: float, x2: float, y2: float, rect: list[float],
) -> bool:
    """Liang-Barsky exact line-segment vs axis-aligned rectangle intersection."""
    rx0, ry0, rx1, ry1 = rect
    dx = x2 - x1
    dy = y2 - y1
    p = (-dx, dx, -dy, dy)
    q = (x1 - rx0, rx1 - x1, y1 - ry0, ry1 - y1)
    u1, u2 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) <= 1e-12:
            if qi < 0.0:
                return False
        else:
            t = qi / pi
            if pi < 0.0:
                if t > u2:
                    return False
                if t > u1:
                    u1 = t
            else:
                if t < u1:
                    return False
                if t < u2:
                    u2 = t
    return u1 <= u2


def _bezier_chords(p0: Any, p1: Any, p2: Any, p3: Any, steps: int = 12) -> list[tuple[float, float, float, float]]:
    pts: list[tuple[float, float]] = []
    x0, y0 = float(p0.x), float(p0.y)
    x1, y1 = float(p1.x), float(p1.y)
    x2, y2 = float(p2.x), float(p2.y)
    x3, y3 = float(p3.x), float(p3.y)
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        bx = mt**3 * x0 + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
        by = mt**3 * y0 + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
        pts.append((bx, by))
    return [(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(steps)]


def _data_primitives(page: Any) -> list[dict[str, Any]]:
    """Extract typed data primitives (rects + exact segments/curve chords)."""
    pw, ph = float(page.rect.width), float(page.rect.height)
    primitives: list[dict[str, Any]] = []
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

        # 1. Vector circles (compact tight square bbox)
        circle_bbox = _circle_overlap_bbox(drawing)
        if circle_bbox is not None:
            primitives.append({"kind": "circle", "bbox": circle_bbox})
            continue

        # 2. Filled non-white rectangles/quads/bars
        if fill is not None and not _is_white_fill(fill):
            rects = _iter_rectangle_rects(drawing)
            if rects:
                for r in rects:
                    primitives.append({"kind": "rect", "bbox": [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]})
            else:
                primitives.append({"kind": "rect", "bbox": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]})
            continue

        # 3. Stroked curves/lines/polylines -> exact segments (avoid diagonal bbox false positives)
        if drawing.get("color") is not None:
            segs: list[tuple[float, float, float, float]] = []
            for item in items:
                if not item:
                    continue
                op = item[0]
                if op == "l" and len(item) >= 3:
                    p0, p1 = item[1], item[2]
                    segs.append((float(p0.x), float(p0.y), float(p1.x), float(p1.y)))
                elif op == "c" and len(item) >= 5:
                    segs.extend(_bezier_chords(item[1], item[2], item[3], item[4]))
                elif op == "re" and len(item) >= 2:
                    r = item[1]
                    primitives.append({"kind": "rect", "bbox": [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]})
                elif op == "qu" and len(item) >= 2 and hasattr(item[1], "rect"):
                    r = item[1].rect
                    primitives.append({"kind": "rect", "bbox": [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]})
            if segs:
                primitives.append({
                    "kind": "segments",
                    "bbox": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                    "segments": segs,
                })
    return primitives


def _primitive_hits_rect(primitive: dict[str, Any], rect: list[float]) -> bool:
    if not _intersects(rect, primitive["bbox"]):
        return False
    if primitive["kind"] == "segments":
        return any(
            _segment_intersects_rect(x1, y1, x2, y2, rect)
            for x1, y1, x2, y2 in primitive["segments"]
        )
    return True


def check_annotation_text_primitive_overlap(
    pdf_paths: list[Path],
    *,
    padding_pt: float = 0.5,
) -> dict[str, Any]:
    """Detect statistical annotation text colliding with vector data primitives."""
    pad = float(_parse_number(padding_pt, "padding_pt", non_negative=True))
    if not pdf_paths:
        return {
            "status": "missing_evidence",
            "pdfs_scanned": 0,
            "stat_annotations_found": 0,
            "collisions": [],
            "passed": False,
            "error": "未提供任何矢量 PDF 供统计文本防重叠检测",
        }
    pymupdf = _import_pymupdf()
    collisions: list[dict[str, Any]] = []
    annotation_count = 0
    primitives_count = 0
    scanned = 0
    for raw_path in pdf_paths:
        pdf_path = Path(raw_path)
        if not pdf_path.is_file():
            raise WikiError(f"Missing PDF for overlap probe: {pdf_path}")
        scanned += 1
        with pymupdf.open(str(pdf_path)) as doc:
            for page in doc:
                primitives = _data_primitives(page)
                primitives_count += len(primitives)
                for entry in _line_annotation_entries(page):
                    annotation_count += 1
                    x0, y0, x1, y1 = entry["bbox"]
                    padded = [x0 - pad, y0 - pad, x1 + pad, y1 + pad]
                    for primitive in primitives:
                        if _primitive_hits_rect(primitive, padded):
                            collisions.append({
                                "pdf": str(pdf_path),
                                "text": entry["text"],
                                "text_bbox": entry["bbox"],
                                "primitive_bbox": primitive["bbox"],
                                "primitive_kind": primitive["kind"],
                            })
    return {
        "status": "checked",
        "pdfs_scanned": scanned,
        "primitives_found": primitives_count,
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
    min_anisotropy_ratio: float = 1.15,
) -> dict[str, Any]:
    """Check spatial-slice orientation using coordinates, a table, or vector dots."""
    exp_ang = float(_parse_number(expected_angle_deg, "expected_angle_deg"))
    max_diff = float(_parse_number(max_angle_diff_deg, "max_angle_diff_deg", non_negative=True))
    min_aniso = float(_parse_number(min_anisotropy_ratio, "min_anisotropy_ratio", positive=True))

    source = "direct"
    try:
        if x is not None and y is not None:
            xs = [float(_parse_number(v, "x")) for v in x]
            ys = [float(_parse_number(v, "y")) for v in y]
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
        return {"status": "missing_evidence", "passed": False, "error": str(exc), "source": source}

    result: dict[str, Any] = {
        "status": "checked",
        "source": source,
        "transform": transform,
        "n_points": len(xs),
        "expected_angle_deg": exp_ang,
        "max_angle_diff_deg": max_diff,
    }
    if len(xs) < 2:
        result["status"] = "missing_evidence"
        result["error"] = f"坐标点不足（{len(xs)} < 2）"
        result["passed"] = False
        return result

    np = _import_numpy()
    bbox_w = float(max(xs) - min(xs))
    bbox_h = float(max(ys) - min(ys))
    pts = np.column_stack([
        np.asarray(xs, dtype=float) - float(np.mean(xs)),
        np.asarray(ys, dtype=float) - float(np.mean(ys)),
    ])
    cov = np.cov(pts.T)
    if not np.isfinite(cov).all() or float(np.max(np.abs(cov))) <= 1e-12:
        result.update({
            "status": "indeterminate",
            "bbox_w": round(bbox_w, 4), "bbox_h": round(bbox_h, 4),
            "error": "坐标协方差退化，无法估计主轴角度", "passed": False,
        })
        return result
    eigvals, eigvecs = np.linalg.eigh(cov)
    lam_min = float(min(eigvals))
    lam_max = float(max(eigvals))
    anisotropy = (lam_max / lam_min) if lam_min > 1e-12 else float("inf")
    if lam_min > 1e-12 and anisotropy < min_aniso:
        result.update({
            "status": "indeterminate",
            "bbox_w": round(bbox_w, 4),
            "bbox_h": round(bbox_h, 4),
            "anisotropy_ratio": round(anisotropy, 4),
            "min_anisotropy_ratio": min_aniso,
            "error": f"点阵近似各向同性（λ1/λ2 = {anisotropy:.3f} < {min_aniso}），无唯一主轴方向，无法判定朝向",
            "passed": False,
        })
        return result

    major = eigvecs[:, int(np.argmax(eigvals))]
    angle = math.degrees(math.atan2(float(major[1]), float(major[0]))) % 180.0
    raw_diff = abs(angle - exp_ang) % 180.0
    angle_diff = min(raw_diff, 180.0 - raw_diff)
    is_horizontal = bbox_w > bbox_h
    orientation_ok = True
    if expected_orientation == "horizontal":
        orientation_ok = is_horizontal
    elif expected_orientation == "vertical":
        orientation_ok = bbox_h > bbox_w
    elif expected_orientation is not None:
        return {**result, "error": f"未知 expected_orientation: {expected_orientation!r}", "passed": False}
    passed = angle_diff <= max_diff and orientation_ok
    result.update({
        "bbox_w": round(bbox_w, 4),
        "bbox_h": round(bbox_h, 4),
        "anisotropy_ratio": round(anisotropy, 4) if math.isfinite(anisotropy) else None,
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


def _check_not_applicable(section: Any) -> dict[str, Any] | None:
    if not isinstance(section, dict):
        return None
    if section.get("status") == "not_applicable" or section.get("not_applicable") is True:
        reason = str(section.get("reason") or "").strip()
        if not reason:
            return {
                "status": "missing_evidence",
                "passed": False,
                "error": "声明 not_applicable 时必须提供非空 reason 说明",
            }
        return {"status": "not_applicable", "reason": reason, "passed": True}
    return None


def _pdf_list_from_config(section: Any, cfg: dict[str, Any]) -> tuple[list[Any], float]:
    padding = 0.5
    paths: list[Any] = []
    if isinstance(section, dict):
        padding = float(_parse_number(section.get("padding_pt", padding), "padding_pt", non_negative=True))
        for key in ("pdfs", "pdf_paths", "overlap_pdfs"):
            if key in section:
                paths = _resolve_list(section.get(key))
                break
    elif section:
        paths = _resolve_list(section)
    if not paths and "overlap_pdfs" in cfg:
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
        res = fn(*args, **kwargs)
        if isinstance(res, dict) and "status" not in res:
            res["status"] = "checked"
        return res
    except Exception as exc:
        return {"status": "checked", "passed": False, "error": f"{type(exc).__name__}: {exc}"}


def _write_report(target: Path, report: dict[str, Any]) -> None:
    report["report_path"] = str(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, target)


def run_visual_gate_on_dir(
    paper_dir: Path,
    *,
    paper_id: str = "",
    gate_config_path: Path | None = None,
    whitelist_path: Path | None = None,
    out_path: Path | None = None,
    no_write: bool = False,
) -> dict[str, Any]:
    """Run all configured Plan A visual-fidelity probes for one paper directory.

    Enforces strict three-state evidence semantics (`checked`, `not_applicable`,
    `missing_evidence`): empty configs, missing anchors, unknown check keys, or
    invalid numeric parameters never silently exit 0.
    """
    paper_dir = Path(paper_dir).resolve()
    cfg_path = (
        _existing_input_path_with_base(paper_dir, gate_config_path)
        if gate_config_path is not None
        else paper_dir / "src" / "figures" / "visual_gate.yaml"
    )
    cfg: dict[str, Any] = {}
    config_errors: list[str] = []
    tracked_files: set[Path] = set()
    config_present = False
    if cfg_path.is_file():
        config_present = True
        tracked_files.add(cfg_path)
        try:
            loaded = _load_structured_file(cfg_path)
            if loaded is not None and not isinstance(loaded, dict):
                config_errors.append(f"visual_gate 配置必须是对象: {cfg_path}")
            else:
                cfg = loaded or {}
        except WikiError as exc:
            config_errors.append(str(exc))
    elif gate_config_path is not None:
        config_present = True
        config_errors.append(f"visual_gate 配置不存在: {cfg_path}")

    unknown_keys = sorted(str(k) for k in cfg.keys() if k not in _KNOWN_GATE_CONFIG_KEYS)
    if unknown_keys:
        config_errors.append(f"visual_gate 配置包含未知检查项/键名: {', '.join(unknown_keys)}")
    if config_present and not config_errors and not any(k in cfg for k in _GEOMETRY_CONFIG_KEYS):
        config_errors.append("visual_gate 配置为空（未声明任何几何门禁检查项），禁止空配置静默放行")

    wl_path = (
        _existing_input_path_with_base(paper_dir, whitelist_path)
        if whitelist_path is not None
        else paper_dir / "src" / "figures" / "stat_whitelist.json"
    )
    effective_whitelist = wl_path if wl_path.is_file() or whitelist_path is not None else None
    if effective_whitelist is not None and effective_whitelist.is_file():
        tracked_files.add(effective_whitelist)
    inline_wl = cfg.get("stat_whitelist") or cfg.get("allowed_stat_counts")

    checks: dict[str, Any] = {}
    if config_errors:
        checks["config_validation"] = {
            "status": "missing_evidence",
            "passed": False,
            "unknown_keys": unknown_keys,
            "errors": config_errors,
            "error": "；".join(config_errors),
        }

    checks["static_stat_test_scan"] = _safe_check(
        scan_static_stat_tests,
        paper_dir,
        whitelist=inline_wl if isinstance(inline_wl, dict) and effective_whitelist is None else None,
        whitelist_path=effective_whitelist,
    )

    geometry_evidence_keys: list[str] = []

    # 1. Annotation text vs data primitive overlap
    overlap_explicit = "annotation_text_primitive_overlap" in cfg or "overlap_pdfs" in cfg
    overlap_section = cfg.get("annotation_text_primitive_overlap")
    na = _check_not_applicable(overlap_section)
    if na is not None:
        checks["annotation_text_primitive_overlap"] = na
        if na["passed"]:
            geometry_evidence_keys.append("annotation_text_primitive_overlap")
    else:
        try:
            overlap_values, padding = _pdf_list_from_config(overlap_section, cfg)
            auto_discovered = False
            if not overlap_values and not overlap_explicit:
                panels_pdf_root = paper_dir / "runs" / "panels"
                if panels_pdf_root.is_dir():
                    overlap_values = [p for p in sorted(panels_pdf_root.rglob("*.pdf"))]
                    auto_discovered = bool(overlap_values)
            if overlap_values:
                overlap_paths = [_path_with_base(paper_dir, value) for value in overlap_values]
                tracked_files.update(p for p in overlap_paths if p.is_file())
                ov_res = _safe_check(
                    check_annotation_text_primitive_overlap, overlap_paths, padding_pt=padding,
                )
                ov_res["auto_discovered"] = auto_discovered
                if (
                    auto_discovered
                    and ov_res.get("passed")
                    and ov_res.get("primitives_found", 0) == 0
                    and ov_res.get("stat_annotations_found", 0) == 0
                ):
                    ov_res["status"] = "missing_evidence"
                    ov_res["passed"] = False
                    ov_res["error"] = "自动发现的 PDF 均为空白页（0 数据图元且 0 统计标注），禁止空证据静默放行"
                checks["annotation_text_primitive_overlap"] = ov_res
                geometry_evidence_keys.append("annotation_text_primitive_overlap")
            elif overlap_explicit:
                checks["annotation_text_primitive_overlap"] = {
                    "status": "missing_evidence",
                    "pdfs_scanned": 0,
                    "stat_annotations_found": 0,
                    "collisions": [],
                    "passed": False,
                    "error": "annotation_text_primitive_overlap 配置为空列表，缺少 PDF 证据",
                }
        except Exception as exc:
            checks["annotation_text_primitive_overlap"] = {
                "status": "checked",
                "passed": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            geometry_evidence_keys.append("annotation_text_primitive_overlap")

    # 2. Cross-figure scatter dots
    if "cross_fig_scatter_dots" in cfg:
        scatter_section = cfg.get("cross_fig_scatter_dots")
        na = _check_not_applicable(scatter_section)
        if na is not None:
            checks["cross_fig_scatter_dots"] = na
            if na["passed"]:
                geometry_evidence_keys.append("cross_fig_scatter_dots")
        else:
            def _run_scatter() -> dict[str, Any]:
                if isinstance(scatter_section, dict):
                    default_tol = float(_parse_number(scatter_section.get("default_tol_rel", 0.15), "default_tol_rel", non_negative=True))
                    spread = float(_parse_number(scatter_section.get("max_spread", 0.05), "max_spread", non_negative=True))
                    if "panels" in scatter_section or "panel_specs" in scatter_section:
                        raw_panels = scatter_section.get("panels") if "panels" in scatter_section else scatter_section.get("panel_specs")
                        panel_specs = _normalize_check_items(raw_panels)
                    else:
                        panel_specs = _normalize_check_items(scatter_section)
                else:
                    panel_specs = _normalize_check_items(scatter_section)
                    default_tol = 0.15
                    spread = 0.05
                for pspec in panel_specs:
                    if isinstance(pspec, dict) and pspec.get("pdf"):
                        tracked_files.add(_path_with_base(paper_dir, pspec["pdf"]))
                return check_cross_fig_scatter_dots(
                    panel_specs, base_dir=paper_dir, default_tol_rel=default_tol, max_spread=spread,
                )

            checks["cross_fig_scatter_dots"] = _safe_check(_run_scatter)
            geometry_evidence_keys.append("cross_fig_scatter_dots")

    # 3. Heatmap checks
    if "heatmap_checks" in cfg or "heatmap_check" in cfg:
        heatmap_section = cfg.get("heatmap_checks") if "heatmap_checks" in cfg else cfg.get("heatmap_check")
        na = _check_not_applicable(heatmap_section)
        if na is not None:
            checks["heatmap_checks"] = na
            if na["passed"]:
                geometry_evidence_keys.append("heatmap_checks")
        else:
            heatmap_items = _normalize_check_items(heatmap_section)
            if not heatmap_items:
                checks["heatmap_checks"] = {
                    "status": "missing_evidence",
                    "checks": {},
                    "passed": False,
                    "error": "heatmap_checks 配置为空，缺少热图实测证据",
                }
            else:
                heatmap_results: dict[str, Any] = {}
                heatmap_ok = True
                any_missing = False
                for idx, item in enumerate(heatmap_items):
                    if not isinstance(item, dict):
                        heatmap_results[f"heatmap_{idx + 1}"] = {"status": "missing_evidence", "passed": False, "error": "heatmap check must be a mapping"}
                        heatmap_ok = False
                        any_missing = True
                        continue
                    hid = str(item.get("id") or f"heatmap_{idx + 1}")
                    kwargs = {k: v for k, v in item.items() if k not in {"id", "pdf", "pdf_path"}}
                    pdf_value = item.get("pdf") or item.get("pdf_path")
                    if not pdf_value:
                        heatmap_results[hid] = {"status": "missing_evidence", "passed": False, "error": "missing pdf path"}
                    else:
                        hm_pdf = _path_with_base(paper_dir, pdf_value)
                        tracked_files.add(hm_pdf)
                        heatmap_results[hid] = _safe_check(
                            check_heatmap_cell_and_coverage, hm_pdf, **kwargs,
                        )
                    if heatmap_results[hid].get("status") == "missing_evidence":
                        any_missing = True
                    heatmap_ok = heatmap_ok and bool(heatmap_results[hid].get("passed"))
                checks["heatmap_checks"] = {
                    "status": "missing_evidence" if any_missing else "checked",
                    "checks": heatmap_results,
                    "passed": bool(heatmap_ok and not any_missing),
                }
            geometry_evidence_keys.append("heatmap_checks")

    # 4. Card aspect & canvas gap
    if "card_aspect_and_canvas_gap" in cfg:
        card_section = cfg.get("card_aspect_and_canvas_gap")
        na = _check_not_applicable(card_section)
        if na is not None:
            checks["card_aspect_and_canvas_gap"] = na
            if na["passed"]:
                geometry_evidence_keys.append("card_aspect_and_canvas_gap")
        else:
            def _run_card_canvas() -> dict[str, Any]:
                sec = {} if card_section is True else card_section
                if not isinstance(sec, dict):
                    raise WikiError("card_aspect_and_canvas_gap 配置必须是对象或 true")
                card_checks = sec.get("card_checks")
                canvas_checks = sec.get("canvas_checks")
                auto_panel_spec = bool(sec.get("auto_panel_spec") or sec.get("use_panel_spec") or sec.get("enabled"))
                if (canvas_checks is None and auto_panel_spec) or _auto_panel_spec_requested(canvas_checks):
                    canvas_checks = _panel_spec_canvas_checks(paper_dir)
                norm_cards = _normalize_check_items(card_checks)
                for citem in norm_cards:
                    if isinstance(citem, dict) and citem.get("pdf"):
                        tracked_files.add(_path_with_base(paper_dir, citem["pdf"]))
                return check_card_aspect_and_canvas_gap(
                    card_checks=norm_cards,
                    canvas_checks=_normalize_check_items(canvas_checks),
                    base_dir=paper_dir,
                    card_tol_rel=float(_parse_number(sec.get("card_tol_rel", 0.20), "card_tol_rel", non_negative=True)),
                    max_gap_ratio=float(_parse_number(sec.get("max_gap_ratio", 0.25), "max_gap_ratio", non_negative=True)),
                )

            checks["card_aspect_and_canvas_gap"] = _safe_check(_run_card_canvas)
            geometry_evidence_keys.append("card_aspect_and_canvas_gap")

    # 5. Spatial orientation
    if "spatial_orientation_checks" in cfg or "spatial_orientation_check" in cfg:
        spatial_section = cfg.get("spatial_orientation_checks") if "spatial_orientation_checks" in cfg else cfg.get("spatial_orientation_check")
        na = _check_not_applicable(spatial_section)
        if na is not None:
            checks["spatial_orientation_checks"] = na
            if na["passed"]:
                geometry_evidence_keys.append("spatial_orientation_checks")
        else:
            spatial_items = _normalize_check_items(spatial_section)
            if not spatial_items:
                checks["spatial_orientation_checks"] = {
                    "status": "missing_evidence",
                    "checks": {},
                    "passed": False,
                    "error": "spatial_orientation_checks 配置为空，缺少空间朝向证据",
                }
            else:
                spatial_results: dict[str, Any] = {}
                spatial_ok = True
                any_missing = False
                for idx, item in enumerate(spatial_items):
                    if not isinstance(item, dict):
                        spatial_results[f"spatial_{idx + 1}"] = {"status": "missing_evidence", "passed": False, "error": "spatial check must be a mapping"}
                        spatial_ok = False
                        any_missing = True
                        continue
                    sid = str(item.get("id") or f"spatial_{idx + 1}")
                    kwargs = dict(item)
                    kwargs.pop("id", None)
                    for key in ("table_path", "pdf_path"):
                        if kwargs.get(key):
                            resolved_sp = _path_with_base(paper_dir, kwargs[key])
                            kwargs[key] = resolved_sp
                            tracked_files.add(resolved_sp)
                    spatial_results[sid] = _safe_check(check_spatial_orientation, **kwargs)
                    if spatial_results[sid].get("status") == "missing_evidence":
                        any_missing = True
                    spatial_ok = spatial_ok and bool(spatial_results[sid].get("passed"))
                checks["spatial_orientation_checks"] = {
                    "status": "missing_evidence" if any_missing else "checked",
                    "checks": spatial_results,
                    "passed": bool(spatial_ok and not any_missing),
                }
            geometry_evidence_keys.append("spatial_orientation_checks")

    # Prevent silent exit 0 when zero geometry evidence was evaluated
    if not geometry_evidence_keys and "annotation_text_primitive_overlap" not in checks:
        checks["annotation_text_primitive_overlap"] = {
            "status": "missing_evidence",
            "pdfs_scanned": 0,
            "stat_annotations_found": 0,
            "collisions": [],
            "passed": False,
            "error": "未配置任何几何门禁探针且 runs/panels/ 无矢量 PDF 证据，禁止空证据静默放行",
        }

    # Optional Stage 6 5-prototype calibration & orig_panels crop_manifest metadata
    proto_cfg = cfg.get("prototype_calibration")
    if proto_cfg is None and cfg.get("require_prototype_calibration") is True:
        proto_cfg = {"required": True}
    proto_info = _inspect_prototype_calibration(paper_dir, proto_cfg)
    if proto_info is not None:
        checks["prototype_calibration"] = proto_info
        if proto_info.get("receipt"):
            tracked_files.add(_path_with_base(paper_dir, proto_info["receipt"]))

    manifest_info = _inspect_orig_crop_manifest(paper_dir, cfg.get("orig_crop_manifest"))
    tooling_notes: list[str] = []
    if isinstance(cfg.get("tooling_only_notes"), list):
        tooling_notes.extend(str(item) for item in cfg["tooling_only_notes"] if str(item).strip())
    if manifest_info.get("tooling_warning"):
        tooling_notes.append(str(manifest_info["tooling_warning"]))

    passed = bool(checks) and all(
        bool(check.get("passed")) and check.get("status") in {"checked", "not_applicable"}
        for check in checks.values()
    )
    report: dict[str, Any] = {
        "schema_version": 2,
        "paper_id": paper_id or paper_dir.name,
        "generated_utc": _utc_now(),
        "passed": bool(passed),
        "checks": checks,
        "file_digests": _collect_file_digests(tracked_files, paper_dir),
        "orig_crop_manifest": manifest_info,
        "tooling_only_notes": tooling_notes,
        "report_path": None,
    }
    target = Path(out_path) if out_path is not None else paper_dir / "runs" / "visual_fidelity_gate.json"
    if not no_write:
        _write_report(target, report)
    return report


def _inspect_prototype_calibration(paper_dir: Path, cfg_section: Any) -> dict[str, Any] | None:
    """Validate Stage 6 5-prototype calibration receipt, primitives script, and calibration sheet."""
    receipt_path = paper_dir / "runs" / "prototype_calibration.json"
    if cfg_section is None and not receipt_path.is_file():
        return None
    na = _check_not_applicable(cfg_section)
    if na is not None:
        return na
    if isinstance(cfg_section, dict) and cfg_section.get("receipt"):
        receipt_path = _path_with_base(paper_dir, cfg_section["receipt"])
    if not receipt_path.is_file():
        return {
            "status": "missing_evidence",
            "passed": False,
            "error": f"缺少 Stage 6 五原型定标收据: {receipt_path.name}",
        }
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "checked", "passed": False, "error": f"五原型定标收据 JSON 解析失败: {type(exc).__name__}"}
    if not isinstance(data, dict):
        return {"status": "checked", "passed": False, "error": "五原型定标收据必须是 JSON 对象"}

    prim_rel = data.get("primitives_script") or (cfg_section.get("primitives_script") if isinstance(cfg_section, dict) else None)
    sheet_rel = (
        data.get("calibration_sheet")
        or data.get("calibration_image")
        or data.get("calibration_pdf")
        or data.get("sheet_path")
        or (cfg_section.get("calibration_sheet") if isinstance(cfg_section, dict) else None)
    )
    prim_ok = bool(prim_rel) and _path_with_base(paper_dir, prim_rel).is_file()
    sheet_ok = bool(sheet_rel) and _path_with_base(paper_dir, sheet_rel).is_file()
    passed = bool(data.get("passed") is True and prim_ok and sheet_ok)
    errors: list[str] = []
    if data.get("passed") is not True:
        errors.append("收据 passed 不为 true")
    if not prim_ok:
        errors.append(f"primitives 脚本缺失或未声明: {prim_rel!r}")
    if not sheet_ok:
        errors.append(f"五原型校准图缺失或未声明: {sheet_rel!r}")
    res: dict[str, Any] = {
        "status": "checked" if (prim_ok and sheet_ok) else "missing_evidence",
        "receipt": _file_digest_key(receipt_path, paper_dir),
        "primitives_script": prim_rel,
        "primitives_script_exists": prim_ok,
        "calibration_sheet": sheet_rel,
        "calibration_sheet_exists": sheet_ok,
        "passed": passed,
    }
    if errors:
        res["error"] = "五原型定标收据未通过：" + "；".join(errors)
    return res


def _inspect_orig_crop_manifest(paper_dir: Path, cfg_section: Any) -> dict[str, Any]:
    """Inspect Stage 4 review/orig_panels/crop_manifest.json for Stage 6 reuse."""
    manifest_path = paper_dir / "review" / "orig_panels" / "crop_manifest.json"
    if isinstance(cfg_section, dict) and cfg_section.get("path"):
        manifest_path = _path_with_base(paper_dir, cfg_section["path"])
    if not manifest_path.is_file():
        return {"available": False, "path": "review/orig_panels/crop_manifest.json", "total_panels": 0}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("figures"), dict):
            return {"available": False, "path": "review/orig_panels/crop_manifest.json", "tooling_warning": "crop_manifest.json 格式异常"}
        total_panels = sum(len((fig or {}).get("panels") or {}) for fig in data["figures"].values() if isinstance(fig, dict))
        return {
            "available": True,
            "path": "review/orig_panels/crop_manifest.json",
            "total_figures": len(data["figures"]),
            "total_panels": total_panels,
        }
    except (OSError, ValueError) as exc:
        return {"available": False, "path": "review/orig_panels/crop_manifest.json", "tooling_warning": f"crop_manifest.json 读取失败: {type(exc).__name__}"}


def evaluate_gate3_visual_receipt(paper_dir: Path) -> dict[str, Any]:
    """Consume Plan A visual gate receipt during Gate 3 when enabled for this paper.

    Verifies live SHA-256 + size_bytes of every PDF/config recorded in
    `file_digests` so replacing a passing PDF with a blank/modified PDF
    immediately invalidates the receipt, and enforces required Stage 6
    prototype calibration artifacts when configured.
    100% backward-compatible for non-Plan-A legacy workspaces.
    """
    paper_dir = Path(paper_dir).resolve()
    receipt_path = paper_dir / "runs" / "visual_fidelity_gate.json"
    cfg_path = paper_dir / "src" / "figures" / "visual_gate.yaml"
    proto_path = paper_dir / "runs" / "prototype_calibration.json"
    manifest_info = _inspect_orig_crop_manifest(paper_dir, None)

    if not (receipt_path.is_file() or cfg_path.is_file() or proto_path.is_file()):
        return {
            "enabled": False,
            "passed": True,
            "reasons": [],
            "orig_crop_manifest": manifest_info,
            "tooling_only_notes": [],
        }

    reasons: list[str] = []
    tooling_notes: list[str] = []
    if manifest_info.get("tooling_warning"):
        tooling_notes.append(str(manifest_info["tooling_warning"]))

    cfg_data: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded_cfg = _load_structured_file(cfg_path)
            if isinstance(loaded_cfg, dict):
                cfg_data = loaded_cfg
        except WikiError as exc:
            reasons.append(f"src/figures/visual_gate.yaml 解析失败: {exc}")

    receipt_data: dict[str, Any] | None = None
    if not receipt_path.is_file():
        reasons.append("已启用 Plan A 视觉门禁但缺少 runs/visual_fidelity_gate.json，请先运行 rwiki paper visual-gate")
    else:
        try:
            loaded_rep = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            reasons.append(f"runs/visual_fidelity_gate.json 读取/解析失败: {type(exc).__name__}")
            loaded_rep = None
        if isinstance(loaded_rep, dict):
            receipt_data = loaded_rep
            if isinstance(receipt_data.get("tooling_only_notes"), list):
                tooling_notes.extend(str(item) for item in receipt_data["tooling_only_notes"] if str(item).strip())
            checks = receipt_data.get("checks") if isinstance(receipt_data.get("checks"), dict) else {}
            missing_checks = [k for k, v in checks.items() if isinstance(v, dict) and v.get("status") == "missing_evidence"]
            if missing_checks:
                reasons.append(f"visual_fidelity_gate.json 存在未补齐证据项: {', '.join(missing_checks)}")
            if receipt_data.get("passed") is not True:
                failed_checks = [k for k, v in checks.items() if isinstance(v, dict) and not v.get("passed")]
                detail = f"（未通过: {', '.join(failed_checks)}）" if failed_checks else ""
                reasons.append(f"runs/visual_fidelity_gate.json 机器视觉门禁未通过{detail}")

            # Recompute live SHA-256 & size_bytes for every tracked PDF/config in file_digests
            file_digests = receipt_data.get("file_digests")
            if isinstance(file_digests, dict):
                for rel_or_abs, expected in file_digests.items():
                    if not isinstance(expected, dict) or not expected.get("sha256"):
                        reasons.append(f"visual_fidelity_gate.json 文件摘要条目格式非法: {rel_or_abs}")
                        continue
                    fp = _path_with_base(paper_dir, rel_or_abs)
                    if not fp.is_file():
                        reasons.append(f"视觉门禁收据引用文件已缺失（收据过期失效）: {rel_or_abs}")
                        continue
                    live_sha = _sha256_file(fp)
                    live_size = int(fp.stat().st_size)
                    exp_size = expected.get("size_bytes")
                    if live_sha != expected["sha256"] or (exp_size is not None and live_size != int(exp_size)):
                        reasons.append(f"视觉门禁收据引用文件已被修改或替换（SHA-256 过期失效）: {rel_or_abs}")
        elif loaded_rep is not None:
            reasons.append("runs/visual_fidelity_gate.json 必须是 JSON 对象")

    # Enforce mandatory Stage 6 5-prototype calibration receipt when present or declared in config/receipt
    proto_cfg = cfg_data.get("prototype_calibration")
    if proto_cfg is None and cfg_data.get("require_prototype_calibration") is True:
        proto_cfg = {"required": True}
    receipt_checks = receipt_data.get("checks") if isinstance(receipt_data, dict) and isinstance(receipt_data.get("checks"), dict) else {}
    receipt_proto = receipt_checks.get("prototype_calibration")
    receipt_requires_proto = isinstance(receipt_proto, dict) and receipt_proto.get("status") != "not_applicable"
    if proto_path.is_file() or proto_cfg is not None or receipt_requires_proto:
        proto = _inspect_prototype_calibration(paper_dir, proto_cfg if proto_cfg is not None else {"required": True})
        if proto is not None and not proto.get("passed"):
            reasons.append(str(proto.get("error") or "Stage 6 五原型定标收据缺失或未通过"))

    return {
        "enabled": True,
        "passed": len(reasons) == 0,
        "reasons": reasons,
        "orig_crop_manifest": manifest_info,
        "tooling_only_notes": tooling_notes,
    }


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
