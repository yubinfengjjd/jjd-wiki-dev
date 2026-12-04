"""Stage 4 one-time original-figure panel slicer.

Slices author/original figure renders into `review/orig_panels/<fig>/<panel>.png`
and maintains a SHA-256 crop manifest for direct Stage 6 contact-sheet reuse.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

from .errors import WikiError

_SAFE_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_VALID_UNITS = frozenset({"norm", "px"})


def _import_numpy() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]
    except ImportError as exc:
        raise WikiError("缺少依赖 numpy，请先安装 skills/research-wiki/requirements.lock.txt") from exc
    return np


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _validate_part(value: str, *, kind: str) -> str:
    clean = str(value or "").strip()
    if not clean or not _SAFE_PART_RE.fullmatch(clean):
        raise WikiError(f"{kind} 只允许字母/数字/下划线/连字符且不能以分隔符开头: {value!r}")
    return clean


def _confined_path(paper_dir: Path, value: str | Path, *, description: str) -> Path:
    raw = Path(value)
    candidate = raw if raw.is_absolute() else paper_dir / raw
    try:
        root = paper_dir.resolve()
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise WikiError(f"{description} 路径无法解析: {value!r}") from exc
    try:
        inside = resolved.is_relative_to(root)
    except ValueError:
        inside = False
    if not inside:
        raise WikiError(f"{description} 路径越出 paper_dir（禁止 ../ escape）: {value!r}")
    return resolved


def trim_outer_whitespace(
    img: Image.Image,
    *,
    white_threshold: int = 248,
    margin_px: int = 4,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Trim a near-white outer border, keeping `margin_px` padding.

    Returns the cropped image and the crop box `(x0, y0, x1, y1)` in original
    image pixel coordinates. An all-white image is returned unchanged with the
    full-image box.
    """
    if margin_px < 0:
        raise WikiError("margin_px 必须为非负整数")
    np = _import_numpy()
    rgb = img.convert("RGB")
    arr = np.asarray(rgb)
    nonwhite = np.any(arr < int(white_threshold), axis=2)
    width, height = rgb.size
    if not nonwhite.any():
        return rgb.copy(), (0, 0, width, height)
    ys, xs = np.where(nonwhite)
    x0 = max(int(xs.min()) - margin_px, 0)
    y0 = max(int(ys.min()) - margin_px, 0)
    x1 = min(int(xs.max()) + margin_px + 1, width)
    y1 = min(int(ys.max()) + margin_px + 1, height)
    return rgb.crop((x0, y0, x1, y1)), (x0, y0, x1, y1)


def _segments_from_white_flags(white: Any, min_gutter: int) -> list[tuple[int, int]]:
    """Content intervals split only by white runs of at least min_gutter."""
    segments: list[tuple[int, int]] = []
    start: int | None = None
    white_start: int | None = None
    for idx, is_white in enumerate(bool(v) for v in white):
        if not is_white:
            if start is None:
                start = idx
            white_start = None
            continue
        if start is None:
            continue
        if white_start is None:
            white_start = idx
        if idx - white_start + 1 >= min_gutter:
            if white_start > start:
                segments.append((start, white_start))
            start = None
            white_start = None
    if start is not None:
        end = white_start if white_start is not None else len(white)
        if end > start:
            segments.append((start, end))
    return segments


def detect_whitespace_panels(
    img: Image.Image,
    *,
    white_threshold: int = 248,
    min_gutter_px: int = 8,
    min_panel_px: int = 32,
) -> list[tuple[int, int, int, int]]:
    """Detect reading-order panel boxes from full-width/full-height white gutters."""
    if min_gutter_px < 1 or min_panel_px < 1:
        raise WikiError("min_gutter_px 与 min_panel_px 必须为正整数")
    np = _import_numpy()
    rgb = img.convert("RGB")
    lum = np.asarray(rgb, dtype=float).mean(axis=2)
    row_white = lum.mean(axis=1) >= float(white_threshold)
    boxes: list[tuple[int, int, int, int]] = []
    for y0, y1 in _segments_from_white_flags(row_white, min_gutter_px):
        band = lum[y0:y1, :]
        col_white = band.mean(axis=0) >= float(white_threshold)
        for x0, x1 in _segments_from_white_flags(col_white, min_gutter_px):
            if (x1 - x0) >= min_panel_px and (y1 - y0) >= min_panel_px:
                boxes.append((x0, y0, x1, y1))
    boxes.sort(key=lambda box: (box[1], box[0]))
    return boxes


def _load_yaml_or_json(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WikiError(f"无法读取 crop spec {path}: {type(exc).__name__}") from exc
    try:
        data = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as exc:
        raise WikiError(f"crop spec 解析失败 {path}: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise WikiError(f"crop spec 必须是 YAML/JSON 对象: {path}")
    return data


def _normalize_unit(raw_unit: Any, *, context: str) -> str | None:
    if raw_unit is None:
        return None
    clean = str(raw_unit).strip().lower()
    if not clean:
        return None
    if clean not in _VALID_UNITS:
        raise WikiError(f"{context} unit 仅支持 'norm' 或 'px'（收到: {raw_unit!r}）")
    return clean


def _extract_box_and_unit(
    value: Any,
    *,
    fig_id: str,
    panel_id: str,
    default_unit: str | None = None,
) -> tuple[list[float], str | None]:
    raw = value
    unit = default_unit
    if isinstance(value, dict):
        if "unit" in value:
            unit = _normalize_unit(value.get("unit"), context=f"{fig_id}/{panel_id}")
        for key in ("box", "orig_box", "crop_box", "bbox"):
            if key in value:
                raw = value[key]
                break
        else:
            if all(key in value for key in ("x0", "y0", "x1", "y1")):
                raw = [value["x0"], value["y0"], value["x1"], value["y1"]]
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise WikiError(f"{fig_id}/{panel_id} crop box 必须是 4 元素 [x0,y0,x1,y1]")
    parsed: list[float] = []
    for v in raw:
        if isinstance(v, bool):
            raise WikiError(f"{fig_id}/{panel_id} crop box 必须是数值")
        try:
            parsed.append(float(v))
        except (TypeError, ValueError) as exc:
            raise WikiError(f"{fig_id}/{panel_id} crop box 必须是数值") from exc
    return parsed, unit


def _pixel_box(
    box: list[float],
    width: int,
    height: int,
    *,
    fig_id: str,
    panel_id: str,
    unit: str | None = None,
) -> tuple[int, int, int, int, bool]:
    if unit == "norm":
        normalized = True
        if not all(0.0 <= v <= 1.0 for v in box):
            raise WikiError(f"{fig_id}/{panel_id} unit='norm' 时坐标必须在 [0, 1] 内: {box!r}")
    elif unit == "px":
        normalized = False
    else:
        normalized = all(0.0 <= v <= 1.0 for v in box)
    if normalized:
        x0, y0, x1, y1 = (
            int(round(box[0] * width)),
            int(round(box[1] * height)),
            int(round(box[2] * width)),
            int(round(box[3] * height)),
        )
    else:
        x0, y0, x1, y1 = (int(round(v)) for v in box)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise WikiError(
            f"{fig_id}/{panel_id} crop box 越界或为空: 原值 {box!r} -> 像素 {(x0, y0, x1, y1)!r}，图像 {width}x{height}"
        )
    return x0, y0, x1, y1, normalized


def _auto_labels(count: int) -> list[str]:
    labels: list[str] = []
    for idx in range(count):
        n = idx + 1
        label = ""
        while n:
            n, rem = divmod(n - 1, 26)
            label = chr(ord("A") + rem) + label
        labels.append(label)
    return labels


def _rel_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def slice_original_panels(
    paper_dir: Path,
    *,
    paper_id: str = "",
    spec_path: Path | None = None,
    fig_id: str | None = None,
    image_path: Path | None = None,
    auto_split: bool = False,
    labels: list[str] | None = None,
    trim_whitespace: bool = False,
    white_threshold: int = 248,
    margin_px: int = 4,
) -> dict[str, Any]:
    """Slice original-figure panels transactionally and atomically update crop_manifest.json."""
    paper_dir = Path(paper_dir).resolve()
    paper_dir.mkdir(parents=True, exist_ok=True)
    clean_fig = _validate_part(fig_id, kind="fig_id") if fig_id is not None else None

    if auto_split:
        if clean_fig is None or image_path is None:
            raise WikiError("auto_split 模式必须同时提供 fig_id 与 image_path")
        src = _confined_path(paper_dir, image_path, description="source_image")
        if not src.is_file():
            raise WikiError(f"source_image 不存在: {src}")
        with Image.open(src) as im:
            source_img = im.convert("RGB")
            detected = detect_whitespace_panels(
                source_img,
                white_threshold=white_threshold,
            )
            if not detected:
                detected = detect_whitespace_panels(
                    source_img,
                    white_threshold=white_threshold,
                    min_panel_px=8,
                )
        if not detected:
            raise WikiError(f"未能从 {src} 自动检测出任何 whitespace panel")
        if labels is not None and len(labels) > 0:
            if len(labels) != len(detected):
                raise WikiError(
                    f"auto_split 检测到 {len(detected)} 个 panel，但 --labels 提供了 {len(labels)} 个标签，数量不匹配"
                )
            use_labels = [_validate_part(label, kind="panel_id") for label in labels]
        else:
            use_labels = _auto_labels(len(detected))
        if len(set(use_labels)) != len(use_labels):
            raise WikiError("auto_split labels 存在重复，会导致 panel 输出互相覆盖")
        figure_specs: dict[str, dict[str, Any]] = {
            clean_fig: {
                "source_path": src,
                "panels": {use_labels[idx]: {"box": box, "unit": "px"} for idx, box in enumerate(detected)},
                "auto_split": True,
                "default_unit": "px",
            },
        }
    else:
        default_spec = paper_dir / "review" / "orig_panels" / "crop_spec.yaml"
        chosen_spec: Path | None = None
        fallback_panel_spec = False
        if spec_path is not None:
            chosen_spec = _confined_path(paper_dir, spec_path, description="crop spec")
            if not chosen_spec.is_file():
                raise WikiError(f"crop spec 不存在: {chosen_spec}")
        elif default_spec.is_file():
            chosen_spec = default_spec
        elif (paper_dir / "src" / "figures" / "panel_spec.yaml").is_file():
            chosen_spec = paper_dir / "src" / "figures" / "panel_spec.yaml"
            fallback_panel_spec = True
        if chosen_spec is None:
            raise WikiError("缺少 crop spec：请提供 --spec，或先创建 review/orig_panels/crop_spec.yaml")
        data = _load_yaml_or_json(chosen_spec)
        root_unit = _normalize_unit(data.get("unit"), context="crop spec")
        figures_node = data.get("figures")
        if not isinstance(figures_node, dict):
            raise WikiError(f"crop spec 缺少 figures 对象: {chosen_spec}")
        wanted = [clean_fig] if clean_fig else list(figures_node)
        missing = [fid for fid in wanted if fid not in figures_node]
        if missing:
            raise WikiError(f"crop spec 中不存在图: {', '.join(str(v) for v in missing)}")
        figure_specs = {}
        for fid in wanted:
            fid_clean = _validate_part(fid, kind="fig_id")
            fcfg = figures_node[fid]
            if not isinstance(fcfg, dict):
                raise WikiError(f"crop spec figures.{fid} 必须是对象")
            fig_unit = _normalize_unit(fcfg.get("unit"), context=f"figures.{fid}") or root_unit
            source_value = image_path or fcfg.get("source_image") or fcfg.get("orig_source_image") or data.get("source_image")
            if not source_value:
                raise WikiError(f"crop spec figures.{fid} 缺少 source_image")
            src = _confined_path(paper_dir, source_value, description=f"figures.{fid}.source_image")
            if not src.is_file():
                raise WikiError(f"source_image 不存在: {src}")
            panels_node = None
            key_order = ("orig_boxes", "crop_boxes", "boxes", "panels") if fallback_panel_spec else ("panels", "crop_boxes", "orig_boxes", "boxes")
            for panels_key in key_order:
                if isinstance(fcfg.get(panels_key), dict):
                    panels_node = fcfg[panels_key]
                    break
            if not isinstance(panels_node, dict) or not panels_node:
                raise WikiError(f"crop spec figures.{fid}.panels 缺失或为空")
            figure_specs[fid_clean] = {
                "source_path": src,
                "panels": panels_node,
                "auto_split": False,
                "default_unit": fig_unit,
            }

    out_root = _confined_path(paper_dir, Path("review") / "orig_panels", description="orig_panels output root")
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_path = _confined_path(paper_dir, out_root / "crop_manifest.json", description="crop_manifest.json")
    existing: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    figures_manifest = dict(existing.get("figures") if isinstance(existing.get("figures"), dict) else {})

    stage_dir = Path(tempfile.mkdtemp(prefix=".slice_stage_", dir=out_root))
    staged_moves: list[tuple[Path, Path]] = []
    staged_figures: dict[str, dict[str, Any]] = {}
    try:
        for fid, fspec in figure_specs.items():
            src = Path(fspec["source_path"])
            default_unit = fspec.get("default_unit")
            with Image.open(src) as im:
                source_img = im.convert("RGB")
                width, height = source_img.size
                panel_meta: dict[str, Any] = {}
                for raw_pid, raw_spec in fspec["panels"].items():
                    pid = _validate_part(raw_pid, kind="panel_id")
                    if fspec.get("auto_split"):
                        box_values = [float(v) for v in raw_spec["box"]]
                        unit = "px"
                    else:
                        box_values, unit = _extract_box_and_unit(
                            raw_spec, fig_id=fid, panel_id=pid, default_unit=default_unit,
                        )
                    x0, y0, x1, y1, normalized = _pixel_box(
                        box_values, width, height, fig_id=fid, panel_id=pid, unit=unit,
                    )
                    cropped = source_img.crop((x0, y0, x1, y1))
                    entry: dict[str, Any] = {
                        "box": [x0, y0, x1, y1],
                        "normalized_input": normalized,
                        "unit": unit or ("norm" if normalized else "px"),
                    }
                    if trim_whitespace:
                        cropped, trim_box = trim_outer_whitespace(
                            cropped, white_threshold=white_threshold, margin_px=margin_px,
                        )
                        entry["trim_box_in_crop"] = list(trim_box)
                    final_path = _confined_path(
                        paper_dir, out_root / fid / f"{pid}.png", description=f"output {fid}/{pid}",
                    )
                    staged_path = stage_dir / fid / f"{pid}.png"
                    staged_path.parent.mkdir(parents=True, exist_ok=True)
                    cropped.save(staged_path, format="PNG")
                    entry.update({
                        "path": _rel_posix(final_path, paper_dir),
                        "sha256": _sha256(staged_path),
                        "width": int(cropped.size[0]),
                        "height": int(cropped.size[1]),
                    })
                    staged_moves.append((staged_path, final_path))
                    panel_meta[pid] = entry
            if not panel_meta:
                raise WikiError(f"{fid} 未生成任何 panel")
            staged_figures[fid] = {
                "source_image": _rel_posix(src, paper_dir),
                "source_sha256": _sha256(src),
                "auto_split": bool(fspec.get("auto_split")),
                "panels": panel_meta,
            }

        # Commit phase: all crops validated & staged successfully
        for staged_path, final_path in staged_moves:
            final_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged_path, final_path)

        figures_manifest.update(staged_figures)
        manifest: dict[str, Any] = {
            "schema_version": 1,
            "paper_id": paper_id,
            "generated_utc": _utc_now(),
            "figures": figures_manifest,
        }
        manifest["total_figures"] = len(figures_manifest)
        manifest["total_panels"] = sum(len(fig.get("panels") or {}) for fig in figures_manifest.values())
        _atomic_write_json(manifest_path, manifest)
        return manifest
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def run_slice_orig(config, paper_id: str, **kwargs) -> dict[str, Any]:
    """Resolve a paper workspace from Config and slice original panels."""
    from .paper import _paper_dir

    return slice_original_panels(_paper_dir(config, paper_id), paper_id=paper_id, **kwargs)
