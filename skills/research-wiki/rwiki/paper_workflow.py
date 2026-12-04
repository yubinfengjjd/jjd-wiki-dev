"""Deterministic state machine, human-in-the-loop gates, and multi-env deps check for paper replication."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .adapters import (
    BASE_PACKAGES as R_BASE_PACKAGES,
    LIBRARY as R_LIBRARY_RE,
    NAMESPACED as R_NAMESPACED_RE,
    PKG_VECTOR as R_PKG_VECTOR_RE,
    QUOTED as R_QUOTED_RE,
)
from .clean import clean_workspace
from .confine import confined
from .config import Config
from .errors import WikiError
from .lint import lint
from .method_manifest import method_manifest_errors
from .method_verify import _assert_no_reparse_in_chain, _sanitize_text
from .pages import read_page
from .panel_manifest import (
    EXCLUDED_EVIDENCE_TIERS,
    load_panel_manifest,
    normalize_figure_slug,
    panel_manifest_errors,
)
from .paper_exclusions import exclude_figure, extract_excluded_fig_ids
from .paper_panels import find_unreviewed_panel_scripts, iter_figure_and_panel_scripts
from .paper import (
    _atomic_replace_file,
    _figure_script_matcher,
    _load_paper,
    _load_paper_strict,
    _paper_dir,
    _paper_lock,
    _resolve_main_pdf,
    _save_paper,
    figure_script_binding_error,
    parse_plan_scale_strategy,
    validate_pdf_file,
)

WORKFLOW_SCHEMA_VERSION = 1
RUBRIC_VERSION = 1
RUBRIC_DIMS = ("d1", "d2", "d3", "d4", "d5", "d6")
RUBRIC_LABELS = {
    "d1": "逐 Panel 吸管精确配色",
    "d2": "整图(±3%)与逐 Panel 宽窄比例(±8%)",
    "d3": "原生包图元结构与坐标系保真",
    "d4": "字体族/字重/字号层级与描边线宽对齐",
    "d5": "数据真实无死色带/无重复/无硬凑",
    "d6": "零文字截断碰撞与排除边界诚实",
}
MAX_IMAGE_WARN_BYTES = 5 * 1024 * 1024
_VALID_RECEIPT_PASS_STATES = frozenset({"pass", "passed", "ok", "verified"})

_R_EXTS = frozenset({".r", ".rmd", ".qmd"})
_PY_EXTS = frozenset({".py"})
_KNOWN_MENTION_PKGS = (
    "Seurat", "Scanpy", "WGCNA", "hdWGCNA", "DESeq2", "edgeR", "limma", "clusterProfiler",
    "CellChat", "CellPhoneDB", "NicheNet", "Monocle", "Monocle2", "Monocle3", "slingshot",
    "scVelo", "Harmony", "RCTD", "cell2location", "SPOTlight", "PROGENy", "scMetabolism",
    "AUCell", "ComplexHeatmap", "circlize", "patchwork", "ggplot2", "GseaVis", "ggradar",
    "UpSetR", "ggVennDiagram", "ggtern", "ggh4x", "scRNAtoolVis", "ggridges", "irGSEA",
)

_PY_PROBE_SCRIPT = (
    "import importlib.metadata as md, importlib.util as iu, json, sys\n"
    "req = json.loads(sys.stdin.read() or '[]')\n"
    "dists = {}\n"
    "for d in md.distributions():\n"
    "    name = d.metadata['Name'] if d.metadata and 'Name' in d.metadata else None\n"
    "    if name:\n"
    "        dists[name.lower()] = {'name': name, 'version': d.version or ''}\n"
    "pkg_map = {k: list(v) for k, v in md.packages_distributions().items()}\n"
    "specs = {}\n"
    "for mod in req:\n"
    "    try:\n"
    "        specs[mod] = iu.find_spec(mod) is not None\n"
    "    except Exception:\n"
    "        specs[mod] = False\n"
    "out = {\n"
    "    'version': sys.version.splitlines()[0],\n"
    "    'stdlib': sorted(getattr(sys, 'stdlib_module_names', set())),\n"
    "    'packages_distributions': pkg_map,\n"
    "    'distributions': dists,\n"
    "    'specs': specs,\n"
    "}\n"
    "print(json.dumps(out, ensure_ascii=False))\n"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_bytes_strict(path: Path) -> str:
    """Hash actual file bytes directly; never relies on (mtime, size) caches."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError as exc:
        raise WikiError(f"读取文件计算哈希失败: {path.name} ({type(exc).__name__})") from exc
    return h.hexdigest()


def canonical_digest(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _atomic_replace_file(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def make_paper_fig_id(
    raw_label: str,
    kind: str = "",
    *,
    source_file: str = "",
    main_pdf_name: str = "",
) -> str:
    """Stable kind- and source-qualified figure ID: main -> fig01, main-PDF supp -> sfig01, supp file -> sfig01-<src_slug>."""
    text = (raw_label or "").strip()
    if not text:
        raise WikiError("图号不能为空")
    is_supp = (kind or "").strip().lower() == "supplementary"
    slug = normalize_figure_slug(text)
    if not slug:
        raise WikiError(f"无法解析图号标识: {raw_label!r}")
    if is_supp:
        if slug.startswith("fig") and slug[3:].isdigit():
            base = f"s{slug}"
        elif not slug.startswith(("sfig", "supp-")):
            base = f"supp-{slug}"
        else:
            base = slug
        clean_src = (source_file or "").strip()
        if clean_src and clean_src != (main_pdf_name or "").strip():
            src_slug = re.sub(r"[^a-z0-9]+", "-", clean_src.lower()).strip("-")[:24].strip("-")
            if not src_slug:
                src_slug = hashlib.sha256(clean_src.encode("utf-8")).hexdigest()[:8]
            return f"{base}-{src_slug}"
        return base
    return slug


def compute_figure_identity_digest(entry: dict[str, Any]) -> str:
    """Bind a figure review to the exact upstream source file bytes, source filename, label, kind, and caption (D1)."""
    return canonical_digest({
        "fig_id": str(entry.get("fig_id") or ""),
        "figure": str(entry.get("figure") or ""),
        "kind": str(entry.get("kind") or "main"),
        "source_file": str(entry.get("source_file") or ""),
        "source_sha256": str(entry.get("source_sha256") or ""),
        "legend_excerpt": str(entry.get("legend_excerpt") or ""),
    })


def normalize_fig_id(raw: str) -> str:
    slug = normalize_figure_slug(raw)
    if not slug:
        raise WikiError(f"无法解析图号标识: {raw!r}")
    return slug


def _validate_safe_rel_path(rel: str, label: str) -> str:
    if not isinstance(rel, str) or not rel.strip() or "\\" in rel or ":" in rel or any(ord(ch) < 32 for ch in rel):
        raise WikiError(f"{label} 必须为安全相对路径（禁止盘符、反斜杠或控制字符）: {rel!r}")
    cleaned = rel.strip()
    p = PurePosixPath(cleaned)
    if (
        p.is_absolute()
        or PureWindowsPath(cleaned).anchor
        or not p.parts
        or any(part in ("", ".", "..") or part != part.rstrip(" .") for part in p.parts)
    ):
        raise WikiError(f"{label} 路径越界或包含非法分段: {rel!r}")
    return cleaned


def _resolve_paper_rel_file(pdir: Path, rel: str, label: str) -> tuple[str, Path]:
    safe_rel = _validate_safe_rel_path(rel, label)
    candidate = pdir / safe_rel
    if not confined(candidate, pdir, pdir):
        raise WikiError(f"{label} 超出文献工作区范围: {safe_rel}")
    _assert_no_reparse_in_chain(candidate, pdir, f"{label} ({safe_rel})")
    if not candidate.is_file():
        raise WikiError(f"{label} 文件不存在: {safe_rel}")
    return safe_rel, candidate


def _validate_image_file(path: Path, label: str) -> list[str]:
    """Verify image is genuinely decodable PNG/JPEG with non-zero dimensions (rejects header-only stubs)."""
    warnings: list[str] = []
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WikiError(f"{label} 无法读取文件状态: {type(exc).__name__}") from exc
    if size <= 0:
        raise WikiError(f"{label} 为空文件（0 字节）")
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError as exc:
        raise WikiError(f"{label} 无法读取内容: {type(exc).__name__}") from exc
    is_png = header.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = header.startswith(b"\xff\xd8\xff")
    if not (is_png or is_jpeg):
        raise WikiError(f"{label} 不是有效的 PNG 或 JPEG 图像文件（魔数校验失败）")
    try:
        from PIL import Image

        with Image.open(path) as img:
            fmt = (img.format or "").upper()
            if fmt not in ("PNG", "JPEG"):
                raise WikiError(f"{label} 图像格式不支持（仅允许 PNG/JPEG，检测到 {fmt!r}）")
            img.verify()
        with Image.open(path) as img2:
            img2.load()
            w, h = img2.size
            if w < 1 or h < 1:
                raise WikiError(f"{label} 图像尺寸非法: {w}x{h}")
    except WikiError:
        raise
    except Exception as exc:
        raise WikiError(f"{label} 图像无法解码或已损坏（拒绝伪造/残缺图像）: {type(exc).__name__}") from exc
    if size > MAX_IMAGE_WARN_BYTES:
        warnings.append(f"{label} 体积超过 5 MB（{size / (1024 * 1024):.1f} MB），建议压缩后再归档")
    return warnings


def _walk_pdf_xref(raw: bytes, label: str) -> None:
    """Byte-level startxref -> xref -> object-head walk used when PyMuPDF is unavailable but a valid raster exists."""
    offset = int(h[-1]) if (h := re.findall(rb"startxref\s+(\d+)\s+%%EOF", raw)) else -1
    if not 0 <= offset < len(raw):
        raise WikiError(f"{label} PDF startxref 交叉引用指针缺失或越界（疑似截断/伪造 PDF）")
    tail = raw[offset:]
    if not re.match(rb"xref\s", tail):
        if not (
            re.match(rb"\d+\s+\d+\s+obj\b", tail)
            and re.search(rb"/Type\s*/XRef\b", tail)
            and b"endobj" in tail
            and re.search(rb"/Type\s*/Page(?![A-Za-z])", raw)
        ):
            raise WikiError(f"{label} PDF startxref 偏移处无 xref 表/XRef 流或页面对象缺失（拒绝截断/伪造 PDF）")
        return
    rows = [ln.strip() for ln in tail.splitlines()[1:] if ln.strip()]
    i, found_page = 0, False
    while i < len(rows) and not rows[i].startswith(b"trailer"):
        sec = re.fullmatch(rb"(\d+)\s+(\d+)", rows[i])
        i += 1
        if not sec:
            raise WikiError(f"{label} PDF xref 子表头格式非法（疑似截断/伪造）")
        for j in range(int(sec.group(2))):
            ent = re.match(rb"(\d{10})\s+(\d{5})\s+([nf])\b", rows[i]) if i < len(rows) else None
            i += 1
            if not ent:
                raise WikiError(f"{label} PDF xref 条目不完整或格式非法（疑似截断/伪造）")
            if ent.group(3) != b"n":
                continue
            off = int(ent.group(1))
            seg = raw[off:] if 0 <= off < len(raw) else b""
            head = f"{int(sec.group(1)) + j} {int(ent.group(2))} obj".encode()
            end = seg.find(b"endobj")
            if not re.match(re.escape(head) + rb"(?![0-9A-Za-z])", seg) or end < 0:
                raise WikiError(f"{label} PDF xref 条目未指向完整对象（疑似截断/伪造）")
            found_page = found_page or bool(re.search(rb"/Type\s*/Page(?![A-Za-z])", seg[:end]))
    if not found_page:
        raise WikiError(f"{label} PDF 不包含任何页面对象（/Type /Page 缺失，拒绝 0 页 PDF）")


_SVG_DRAWING_TAGS = frozenset({
    "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "text", "tspan", "g", "image", "use", "symbol", "defs", "clippath",
})


def _validate_svg_file(path: Path, label: str) -> None:
    """Verify SVG output is well-formed XML with root <svg> and real geometry/elements, blocking DTD/XXE (C2)."""
    try:
        raw_text = path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        raise WikiError(f"{label} SVG 无法按 UTF-8 读取: {type(exc).__name__}") from exc
    if not raw_text.strip():
        raise WikiError(f"{label} 为空 SVG 文件")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", raw_text, re.I):
        raise WikiError(f"{label} SVG 禁止包含 DOCTYPE 或 ENTITY 声明")
    try:
        root = ET.fromstring(raw_text)
    except ET.ParseError as exc:
        raise WikiError(f"{label} SVG XML 语法无效（拒绝伪造/损坏 SVG）: {exc}") from exc
    local_root = root.tag.rsplit("}", 1)[-1].lower()
    if local_root != "svg":
        raise WikiError(f"{label} XML 根节点不是 <svg>（收到: <{local_root}>）")
    has_dims = bool(root.attrib.get("viewBox") or (root.attrib.get("width") and root.attrib.get("height")))
    has_child = any(
        child.tag.rsplit("}", 1)[-1].lower() in _SVG_DRAWING_TAGS
        for child in root.iter()
        if child is not root
    )
    if not has_child and not has_dims:
        raise WikiError(f"{label} SVG 缺少尺寸声明（viewBox/width+height）与绘图元素，拒绝空壳 SVG")


_REQUIRED_PARSE_FILES = (
    "extracted/methods_computational.md",
    "extracted/captions.json",
    "extracted/step_supp_map.json",
    "extracted/excluded_wet_lab.md",
)


def _ensure_workflow_dict(meta: dict) -> dict:
    wf = meta.get("workflow")
    if not isinstance(wf, dict):
        wf = {
            "schema_version": WORKFLOW_SCHEMA_VERSION,
            "approvals": [],
            "figure_reviews": {},
            "figure_review_log": [],
            "exclusions": [],
        }
        meta["workflow"] = wf
    wf.setdefault("schema_version", WORKFLOW_SCHEMA_VERSION)
    wf.setdefault("approvals", [])
    wf.setdefault("figure_reviews", {})
    wf.setdefault("figure_review_log", [])
    wf.setdefault("exclusions", [])
    return wf


def compute_intake_digest(pdir: Path, meta: dict) -> str | None:
    """Direct-byte digest over main PDF + intake/supp/ files (upstream source of parse)."""
    pdf = _resolve_main_pdf(pdir, meta)
    if not pdf.is_file():
        return None
    parts: dict[str, str] = {"main_pdf": sha256_bytes_strict(pdf)}
    supp_dir = pdir / "intake" / "supp"
    if supp_dir.is_dir():
        for sp in sorted(p for p in supp_dir.rglob("*") if p.is_file()):
            if confined(sp, supp_dir, pdir):
                rel = sp.relative_to(supp_dir).as_posix()
                parts[f"supp/{rel}"] = sha256_bytes_strict(sp)
    return canonical_digest(parts)


def compute_parse_digest(pdir: Path) -> str | None:
    """Direct-byte digest over ALL 4 mandatory parse artifacts; returns None if ANY required file is missing (C1)."""
    parts: dict[str, str] = {}
    for rel in _REQUIRED_PARSE_FILES:
        fp = pdir / rel
        if not fp.is_file() or not confined(fp, pdir, pdir):
            return None
        try:
            _assert_no_reparse_in_chain(fp, pdir, rel)
        except WikiError:
            return None
        parts[rel] = sha256_bytes_strict(fp)
    return canonical_digest(parts)


def extract_plan_decision_sha256(plan_text: str) -> str:
    """Hash Sections 1-4 of plan.md (decision content), excluding Section 5 Coordinator checkboxes."""
    marker = "\n## 5."
    idx = plan_text.find(marker)
    decision_part = plan_text[:idx] if idx != -1 else plan_text
    normalized = "\n".join(line.rstrip() for line in decision_part.replace("\r\n", "\n").splitlines()).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def build_plan_projection(pdir: Path, meta: dict, *, plan_text: str | None = None) -> dict[str, Any]:
    """Structured decision projection for Gate 1 bound to live intake + live parse + steps + figures + scale.
    Applies the SAME plan.md pre-parse on read-only `paper next` and `approve --gate plan` (identical digest)."""
    wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
    raw_steps = meta.get("steps") if isinstance(meta.get("steps"), list) else []
    raw_figs = meta.get("figures") if isinstance(meta.get("figures"), list) else []
    plan_path = pdir / "plan.md"
    if plan_text is None:
        try:
            plan_text = plan_path.read_text(encoding="utf-8") if plan_path.is_file() else ""
        except (OSError, UnicodeDecodeError):
            plan_text = ""
    base_scale = meta.get("scale_down_strategy")
    scale = dict(base_scale) if isinstance(base_scale, dict) else {}
    try:
        scale = {**scale, **parse_plan_scale_strategy(plan_text)}
    except WikiError:
        pass
    exclusions = wf.get("exclusions") if isinstance(wf.get("exclusions"), list) else []
    decision_sha = extract_plan_decision_sha256(plan_text) if plan_text else ""
    return {
        "intake_digest": compute_intake_digest(pdir, meta) or "",
        "parse_digest": compute_parse_digest(pdir) or "",
        "plan_decision_block_sha256": decision_sha,
        "steps": [
            {
                "step_id": str(s.get("step_id") or ""),
                "order": s.get("order"),
                "title": str(s.get("title") or ""),
            }
            for s in raw_steps
            if isinstance(s, dict)
        ],
        "figures": [
            {
                "fig_id": ent["fig_id"],
                "figure": ent["figure"],
                "kind": ent["kind"],
                "source_file": ent["source_file"],
                "identity_digest": ent["identity_digest"],
            }
            for ent in _target_figure_entries(meta, include_excluded=True)
        ],
        "scale_down_strategy": {
            "max_cells": scale.get("max_cells"),
            "max_samples": scale.get("max_samples"),
            "include_supp_figures": scale.get("include_supp_figures"),
            "seed": scale.get("seed"),
        },
        "exclusions": sorted(
            json.dumps(x, ensure_ascii=False, sort_keys=True) if isinstance(x, dict) else str(x)
            for x in exclusions
        ),
    }


def _validate_plan_markdown(plan_text: str, meta: dict | None = None) -> None:
    """Ensure plan.md is structurally valid; replicability rules live in validate_plan.py."""
    from .validate_plan import validate_plan_markdown

    target_ids = _target_figure_slugs(meta) if (meta and meta.get("figures")) else None
    excluded_ids = (
        [e["fig_id"] for e in _target_figure_entries(meta, include_excluded=True) if e["fig_id"] not in set(target_ids or ())]
        if (meta and meta.get("figures")) else None
    )
    validate_plan_markdown(plan_text, target_fig_ids=target_ids, excluded_fig_ids=excluded_ids)


def _plan_upstream_drift(pdir: Path, meta: dict) -> list[tuple[str, str]]:
    """Return structured (code, message) drift items for intake -> parse -> plan chain.

    Codes: 'need_fetch', 'need_parse', 'need_plan'. Manual refinements to plan.md Sections 1-4 are
    blessed during `paper approve --gate plan` rather than treated as upstream corruption.
    """
    items: list[tuple[str, str]] = []
    cur_gen = meta.get("generation", 1)
    live_intake = compute_intake_digest(pdir, meta)
    if not live_intake:
        items.append(("need_fetch", "主 PDF 缺失，请先完成 fetch"))
    elif cur_gen > 1 and meta.get("fetch_generation") != cur_gen:
        items.append(("need_fetch", "工作区已重置，请重新执行 fetch 确认当前代原文 PDF 与附加材料"))
    elif not meta.get("parse_intake_digest") or (cur_gen > 1 and meta.get("parse_generation") != cur_gen):
        items.append(("need_parse", "尚未针对当前代原文完成 parse，请先运行 parse 与 plan"))
    elif meta.get("parse_intake_digest") != live_intake:
        items.append(("need_parse", "原文 PDF 或附加材料已更新，parse 产物已过期，请重跑 parse 与 plan"))
    elif not meta.get("plan_intake_digest") or meta.get("plan_intake_digest") != live_intake:
        items.append(("need_plan", "原文 PDF 或附加材料已更新，当前 plan 仍基于旧版原文，请重跑 plan"))

    live_parse = compute_parse_digest(pdir)
    if not live_parse:
        items.append(("need_parse", "解析产物不完整（extracted/ 必需文件缺失），请重跑 parse 与 plan"))
    elif meta.get("parse_digest") and meta.get("parse_digest") != live_parse:
        items.append(("need_parse", "解析产物已被修改或与 parse 摘要不一致，请重跑 parse 与 plan"))
    elif not meta.get("plan_parse_digest") or meta.get("plan_parse_digest") != live_parse or (cur_gen > 1 and meta.get("plan_generation") != cur_gen):
        items.append(("need_plan", "当前 plan 未绑定最新解析产物或工作区已重置，请重跑 plan"))
    return items


def _plan_upstream_drift_reasons(pdir: Path, meta: dict) -> list[str]:
    return [msg for _, msg in _plan_upstream_drift(pdir, meta)]


def compute_plan_digest(pdir: Path, meta: dict) -> tuple[str | None, bool]:
    """Return (plan_digest, is_legacy_plan_only). None if plan.md or required parse artifacts do not exist or plan.md is invalid."""
    plan_path = pdir / "plan.md"
    if not plan_path.is_file():
        return None, False
    try:
        plan_text = plan_path.read_text(encoding="utf-8")
        _validate_plan_markdown(plan_text, meta)
    except (OSError, UnicodeDecodeError, WikiError):
        return None, False
    if compute_parse_digest(pdir) is None:
        return None, False
    has_structured = bool(meta.get("plan_projection")) or bool(meta.get("scale_down_strategy")) or bool(meta.get("steps")) or bool(meta.get("figures"))
    if has_structured:
        proj = build_plan_projection(pdir, meta, plan_text=plan_text)
        return canonical_digest(proj), False
    return sha256_bytes_strict(plan_path), True


def _tokenize_r_code(text: str) -> list[tuple[str, str]]:
    """Minimal R lexer yielding ('ident'|'str'|'sym', value) while completely ignoring # comments."""
    tokens: list[tuple[str, str]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch in ('"', "'"):
            q = ch
            i += 1
            buf: list[str] = []
            while i < n and text[i] != q:
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            if i < n:
                i += 1
            tokens.append(("str", "".join(buf)))
            continue
        if ch.isalpha() or ch == ".":
            start = i
            while i < n and (text[i].isalnum() or text[i] in (".", "_")):
                i += 1
            tokens.append(("ident", text[start:i]))
            continue
        if text.startswith(":::", i):
            tokens.append(("sym", ":::"))
            i += 3
            continue
        if text.startswith("::", i):
            tokens.append(("sym", "::"))
            i += 2
            continue
        if text.startswith("<-", i):
            tokens.append(("sym", "<-"))
            i += 2
            continue
        tokens.append(("sym", ch))
        i += 1
    return tokens


def _extract_r_packages_static(text: str) -> set[str]:
    """Token-aware R dependency extraction: ignores comments and arbitrary string literals."""
    pkgs: set[str] = set()
    toks = _tokenize_r_code(text)
    n = len(toks)
    for i, (kind, val) in enumerate(toks):
        # 1. library(pkg) / require("pkg") / requireNamespace("pkg") — ONLY real code-level call sites!
        if kind == "ident" and val in ("library", "require", "requireNamespace"):
            if i + 2 < n and toks[i + 1] == ("sym", "("):
                arg_k, arg_v = toks[i + 2]
                # Skip keyword=value like package="foo"
                if arg_k == "ident" and arg_v == "package" and i + 4 < n and toks[i + 3] == ("sym", "="):
                    arg_k, arg_v = toks[i + 4]
                if arg_k in ("ident", "str") and re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", arg_v):
                    pkgs.add(arg_v)
        # 2. pkg::func / pkg:::func — ONLY code-level ident :: ident!
        elif kind == "sym" and val in ("::", ":::") and i >= 1 and i + 1 < n:
            prev_k, prev_v = toks[i - 1]
            next_k, _ = toks[i + 1]
            if prev_k == "ident" and next_k == "ident" and re.fullmatch(r"[A-Za-z][A-Za-z0-9.]*", prev_v):
                pkgs.add(prev_v)
        # 3. *_packages <- c("pkg1", "pkg2")
        elif kind == "ident" and val.endswith("_packages") and i + 4 < n:
            if toks[i + 1] == ("sym", "<-") and toks[i + 2] == ("ident", "c") and toks[i + 3] == ("sym", "("):
                j = i + 4
                depth = 1
                while j < n and depth > 0:
                    if toks[j] == ("sym", "("):
                        depth += 1
                    elif toks[j] == ("sym", ")"):
                        depth -= 1
                    elif depth == 1 and toks[j][0] == "str":
                        tok = toks[j][1].strip()
                        if "/" in tok:
                            tok = tok.rsplit("/", 1)[-1]
                        if re.fullmatch(r"[A-Za-z][A-Za-z0-9.]+", tok):
                            pkgs.add(tok)
                    j += 1
    return {p for p in pkgs if p and p not in R_BASE_PACKAGES}


def _extract_py_imports_static(text: str) -> set[str]:
    mods: set[str] = set()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        for m in re.finditer(r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", text, re.M):
            mods.add(m.group(1))
        return mods
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = (alias.name or "").split(".", 1)[0].strip()
                if top:
                    mods.add(top)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top = node.module.split(".", 1)[0].strip()
                if top:
                    mods.add(top)
    return mods


def _collect_paper_dependencies(pdir: Path) -> dict[str, Any]:
    """Collect dependencies with true SSOT priority: src/runtime.json > src/ & upstream_repo/ static > mentions."""
    r_from_rt: set[str] = set()
    py_from_rt: set[str] = set()
    has_runtime_ssot = False
    sources_meta: list[dict[str, str]] = []
    input_hashes: dict[str, str] = {}

    # Priority 1: src/runtime.json (strict schema validation!)
    rt_path = pdir / "src" / "runtime.json"
    if os.path.lexists(rt_path):
        _assert_no_reparse_in_chain(rt_path, pdir, "src/runtime.json")
        if not confined(rt_path, pdir, pdir) or not rt_path.is_file():
            raise WikiError("src/runtime.json 非法或越界")
        input_hashes["src/runtime.json"] = sha256_bytes_strict(rt_path)
        try:
            rt = json.loads(rt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise WikiError(f"src/runtime.json 解析失败: {type(exc).__name__}") from exc
        if not isinstance(rt, dict):
            raise WikiError("src/runtime.json 根节点必须为 JSON 对象")

        _RUNTIME_LANG_MAP = {"r": "r", "python": "python", "py": "python"}

        def _ingest_req(req_obj: Any, default_lang: str = "", *, context: str = "src/runtime.json") -> bool:
            declared_any = False
            if isinstance(req_obj, dict):
                declared_any = True
                for k, vals in req_obj.items():
                    kl = str(k).strip().lower()
                    if kl not in ("r", "r_packages", "python", "py", "python_packages"):
                        raise WikiError(
                            f"{context} required_packages 包含不支持的语言键: {k!r}（仅允许 R / Python）"
                        )
                    if not isinstance(vals, list):
                        raise WikiError(f"{context} required_packages.{k} 必须为字符串列表")
                    for p in vals:
                        if not isinstance(p, str) or not p.strip():
                            raise WikiError(f"{context} required_packages.{k} 包含非法包名")
                        if kl in ("r", "r_packages"):
                            r_from_rt.add(p.strip())
                        else:
                            py_from_rt.add(p.strip())
            elif isinstance(req_obj, list):
                # C11: List-form required_packages MUST declare a valid canonical language (never silently fall back to R!)
                canon_lang = _RUNTIME_LANG_MAP.get(default_lang.strip().lower())
                if not canon_lang:
                    raise WikiError(
                        f"{context} 使用列表形式 required_packages 时必须声明合法 language（仅允许 R / Python，收到: {default_lang!r}）"
                    )
                declared_any = True
                for p in req_obj:
                    if not isinstance(p, str) or not p.strip():
                        raise WikiError(f"{context} required_packages 包含非法包名")
                    if canon_lang == "python":
                        py_from_rt.add(p.strip())
                    else:
                        r_from_rt.add(p.strip())
            elif req_obj is not None:
                raise WikiError(f"{context} required_packages 必须为对象或列表")
            return declared_any

        top_lang = str(rt.get("language") or "").strip()
        if "required_packages" in rt:
            has_runtime_ssot = _ingest_req(rt.get("required_packages"), top_lang, context="src/runtime.json") or has_runtime_ssot
        for key, target_set in (("r_packages", r_from_rt), ("python_packages", py_from_rt)):
            if key in rt:
                vals = rt[key]
                if not isinstance(vals, list) or any(not isinstance(x, str) or not x.strip() for x in vals):
                    raise WikiError(f"src/runtime.json {key} 必须为非空字符串列表")
                target_set.update(x.strip() for x in vals)
                has_runtime_ssot = True
        if "implementations" in rt:
            if not isinstance(rt["implementations"], list):
                raise WikiError("src/runtime.json implementations 必须为列表")
            for idx, impl in enumerate(rt["implementations"]):
                if not isinstance(impl, dict):
                    raise WikiError(f"src/runtime.json implementations[{idx}] 必须为对象")
                if "required_packages" in impl:
                    impl_lang = str(impl.get("language") or "").strip()
                    has_runtime_ssot = _ingest_req(
                        impl.get("required_packages"),
                        impl_lang,
                        context=f"src/runtime.json implementations[{idx}]",
                    ) or has_runtime_ssot
        sources_meta.append({"source": "src/runtime.json", "priority": "1_ssot"})

    # Priority 2: Static scan of src/ and upstream_repo/
    r_static_src: set[str] = set()
    py_static_src: set[str] = set()
    r_static_up: set[str] = set()
    py_static_up: set[str] = set()
    local_py_stems: set[str] = set()
    code_files: list[tuple[str, str, Path]] = []

    for base_name in ("src", "upstream_repo"):
        base_dir = pdir / base_name
        if not base_dir.is_dir():
            continue
        for fp in sorted(base_dir.rglob("*")):
            if not fp.is_file() or ".git" in fp.parts:
                continue
            if not confined(fp, pdir, pdir):
                continue
            ext = fp.suffix.lower()
            if ext in _R_EXTS or ext in _PY_EXTS:
                rel = fp.relative_to(pdir).as_posix()
                code_files.append((base_name, rel, fp))
                if ext in _PY_EXTS:
                    local_py_stems.add(fp.stem)

    for base_name, rel, fp in code_files:
        input_hashes[rel] = sha256_bytes_strict(fp)
        text = fp.read_text(encoding="utf-8", errors="replace")
        ext = fp.suffix.lower()
        if ext in _R_EXTS:
            found_r = _extract_r_packages_static(text)
            if found_r:
                (r_static_src if base_name == "src" else r_static_up).update(found_r)
                sources_meta.append({"source": rel, "priority": "2_static_r"})
        elif ext in _PY_EXTS:
            found_py = {m for m in _extract_py_imports_static(text) if m not in local_py_stems}
            if found_py:
                (py_static_src if base_name == "src" else py_static_up).update(found_py)
                sources_meta.append({"source": rel, "priority": "2_static_py"})

    # Honor SSOT priority:
    # - When src/runtime.json declares required packages, it + local src/ are authoritative;
    #   extra upstream_repo/ packages become optional_static_hints (do NOT block publish).
    # - When src/runtime.json does NOT declare packages, src/ + upstream_repo/ static scan are required.
    optional_static_hints: dict[str, list[str]] = {"r": [], "python": []}
    if has_runtime_ssot:
        r_required = r_from_rt | r_static_src
        py_required = py_from_rt | py_static_src
        optional_static_hints["r"] = sorted(r_static_up - r_required - R_BASE_PACKAGES)
        optional_static_hints["python"] = sorted(py_static_up - py_required)
    else:
        r_required = r_static_src | r_static_up
        py_required = py_static_src | py_static_up

    # Priority 3: Prose mentions (low-confidence informational only; NEVER triggers Gate 2)
    mentions: list[str] = []
    comp_path = pdir / "extracted" / "methods_computational.md"
    if comp_path.is_file() and confined(comp_path, pdir, pdir):
        comp_text = comp_path.read_text(encoding="utf-8", errors="replace")
        low = comp_text.casefold()
        for pkg in _KNOWN_MENTION_PKGS:
            if re.search(r"(?<![a-z0-9])" + re.escape(pkg.casefold()) + r"(?![a-z0-9])", low):
                mentions.append(pkg)

    r_required = {p for p in r_required if p and p not in R_BASE_PACKAGES}
    deps_inputs_digest = canonical_digest({
        "has_runtime_ssot": has_runtime_ssot,
        "input_hashes": input_hashes,
        "r_required": sorted(r_required),
        "python_required": sorted(py_required),
    })
    return {
        "has_runtime_ssot": has_runtime_ssot,
        "r_required": sorted(r_required),
        "python_required": sorted(py_required),
        "optional_static_hints": optional_static_hints,
        "sources": sources_meta,
        "mentions": sorted(set(mentions)),
        "deps_inputs_digest": deps_inputs_digest,
    }


def _probe_python_env(config: Config, required_mods: list[str] | None = None) -> dict[str, Any]:
    """Query bio/template Python environment in isolated mode (-I) with find_spec + packages_distributions."""
    exe = config.python_exe
    if not exe or not Path(exe).is_file():
        return {"ok": False, "error": "<python_exe> 不可用或不存在", "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    try:
        proc = subprocess.run(
            [str(exe), "-I", "-c", _PY_PROBE_SCRIPT],
            input=json.dumps(list(required_mods or []), ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": _sanitize_text(f"<python_exe> 探测失败: {exc}"), "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "ok": False,
            "error": _sanitize_text(f"<python_exe> 探测返回非零 ({proc.returncode}): {proc.stderr.strip()[:200]}"),
            "version": "",
            "stdlib": set(),
            "packages_distributions": {},
            "distributions": {},
            "specs": {},
        }
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return {"ok": False, "error": f"<python_exe> 探测输出非合法 JSON: {exc}", "version": "", "stdlib": set(), "packages_distributions": {}, "distributions": {}, "specs": {}}
    return {
        "ok": True,
        "error": "",
        "version": _sanitize_text(str(data.get("version") or "")),
        "stdlib": set(data.get("stdlib") or []),
        "packages_distributions": data.get("packages_distributions") or {},
        "distributions": data.get("distributions") or {},
        "specs": data.get("specs") or {},
    }


def _parse_r_description(desc_path: Path) -> tuple[str, str] | None:
    try:
        text = desc_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    pkg = ""
    ver = ""
    for line in text.splitlines():
        if line.startswith("Package:"):
            pkg = line.split(":", 1)[1].strip()
        elif line.startswith("Version:"):
            ver = line.split(":", 1)[1].strip()
        if pkg and ver:
            break
    return (pkg, ver) if (pkg and ver) else None


def _resolve_rscript_exe(config: Config) -> Path | None:
    raw = config.rscript_exe
    if raw is None:
        return None
    p = Path(raw)
    if p.is_file():
        return p
    found = shutil.which(str(raw))
    return Path(found) if found and Path(found).is_file() else None


def _probe_r_env_static(config: Config) -> dict[str, Any]:
    """Pure static read-only R package probe: validates R runner + BASE_PACKAGES + installed DESCRIPTION/Meta."""
    rscript = _resolve_rscript_exe(config)
    runner_ok = rscript is not None
    installed: dict[str, dict[str, str]] = {
        pkg: {"version": "base", "lib": "r_base"} for pkg in sorted(R_BASE_PACKAGES)
    }
    scanned_libs: list[dict[str, Any]] = []
    lib_errors: list[str] = []

    candidate_dirs: list[tuple[str, Path]] = []
    if rscript is not None:
        seen_sys: set[str] = set()
        for parent_idx in (1, 2):
            if len(rscript.parents) > parent_idx:
                sys_lib = rscript.parents[parent_idx] / "library"
                norm = os.path.normcase(str(sys_lib))
                if sys_lib.is_dir() and norm not in seen_sys:
                    seen_sys.add(norm)
                    candidate_dirs.append(("<r_sys_lib>", sys_lib))

    for idx, lib_path in enumerate(config.r_libs or ()):
        lp = Path(lib_path)
        tag = f"<r_lib{idx}>"
        if lp.is_dir():
            candidate_dirs.append((tag, lp))
        else:
            lib_errors.append(f"{tag} 目录不存在")

    for tag, lib_dir in candidate_dirs:
        pkg_count = 0
        try:
            entries = sorted(lib_dir.iterdir())
        except OSError as exc:
            lib_errors.append(f"{tag} 不可读: {type(exc).__name__}")
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            desc = entry / "DESCRIPTION"
            if not desc.is_file():
                continue
            # B1: Require R CMD INSTALL installed-state artifact Meta/package.rds (rejects raw source trees!)
            if not (entry / "Meta" / "package.rds").is_file():
                continue
            parsed = _parse_r_description(desc)
            if parsed is None:
                continue
            pkg_name, pkg_ver = parsed
            installed[pkg_name] = {"version": pkg_ver, "lib": tag}
            pkg_count += 1
        scanned_libs.append({"tag": tag, "packages_found": pkg_count})

    return {
        "ok": runner_ok and not lib_errors,
        "runner_ok": runner_ok,
        "error": "" if runner_ok else "<rscript_exe> 不可用或未安装",
        "lib_errors": lib_errors,
        "installed": installed,
        "scanned_libs": scanned_libs,
    }


def deps_check(config: Config, paper_id: str, *, record: bool = False) -> dict[str, Any]:
    """Check paper R/Python dependencies read-only across configured Wiki runtime environments."""
    pdir, _meta = _load_paper(config, paper_id)
    collected = _collect_paper_dependencies(pdir)

    r_env = _probe_r_env_static(config) if collected["r_required"] else {
        "ok": True,
        "runner_ok": True,
        "error": "",
        "lib_errors": [],
        "installed": {},
        "scanned_libs": [],
    }
    py_env = _probe_python_env(config, collected["python_required"]) if collected["python_required"] else {
        "ok": True,
        "error": "",
        "version": "",
        "stdlib": set(),
        "packages_distributions": {},
        "distributions": {},
        "specs": {},
    }

    installed: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []

    for pkg in collected["r_required"]:
        if not r_env["runner_ok"]:
            unknown.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}", "reason": r_env["error"]})
            continue
        hit = r_env["installed"].get(pkg)
        if hit:
            installed.append({"ecosystem": "r", "name": pkg, "version": hit["version"], "source": hit["lib"]})
        elif r_env["lib_errors"]:
            unknown.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}", "reason": "；".join(r_env["lib_errors"])})
        else:
            missing.append({"ecosystem": "r", "name": pkg, "key": f"r:{pkg}"})

    for mod in collected["python_required"]:
        if not py_env["ok"]:
            unknown.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}", "reason": py_env["error"]})
            continue
        specs = py_env.get("specs") or {}
        spec_found = specs.get(mod)
        if mod in py_env["stdlib"] and spec_found is not False:
            installed.append({"ecosystem": "python", "name": mod, "dist": "stdlib", "version": py_env["version"], "source": "<python_exe>"})
            continue
        # Require actual importable spec (prevents orphaned .dist-info false positives)
        if spec_found is False:
            missing.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}"})
            continue
        mapped_dists = py_env["packages_distributions"].get(mod) or []
        if mapped_dists:
            dname = mapped_dists[0]
            dinfo = py_env["distributions"].get(dname.lower()) or {}
            installed.append({
                "ecosystem": "python",
                "name": mod,
                "dist": dinfo.get("name") or dname,
                "version": dinfo.get("version") or "",
                "source": "<python_exe>",
            })
            continue
        direct = py_env["distributions"].get(mod.lower()) or py_env["distributions"].get(mod.lower().replace("_", "-"))
        if direct or spec_found is True:
            installed.append({
                "ecosystem": "python",
                "name": mod,
                "dist": (direct.get("name") if direct else mod),
                "version": (direct.get("version") if direct else ""),
                "source": "<python_exe>",
            })
        else:
            missing.append({"ecosystem": "python", "name": mod, "key": f"python:{mod}"})

    env_digest = canonical_digest({
        "python_version": py_env.get("version") or "",
        "r_runner_ok": r_env["runner_ok"],
        "r_libs": r_env["scanned_libs"],
        "installed": sorted(
            f"{item['ecosystem']}:{item['name']}={item.get('version', '')}" for item in installed
        ),
        "missing": sorted(item["key"] for item in missing),
        "unknown": sorted(item["key"] for item in unknown),
    })
    # M2: Approval digest binds BOTH inputs AND exact missing package batch!
    approval_digest = canonical_digest({
        "deps_inputs_digest": collected["deps_inputs_digest"],
        "missing": sorted(item["key"] for item in missing),
        "r_runner_ok": r_env["runner_ok"],
        "python_version": py_env.get("version") or "",
    })

    report = {
        "schema_version": 1,
        "paper_id": paper_id,
        "checked_at": _now_iso(),
        "has_runtime_ssot": collected["has_runtime_ssot"],
        "deps_inputs_digest": collected["deps_inputs_digest"],
        "approval_digest": approval_digest,
        "environment_digest": env_digest,
        "r_runner_ok": r_env["runner_ok"],
        "r_probe_error": r_env["error"] or None,
        "r_scanned_libs": r_env["scanned_libs"],
        "python_probe_ok": py_env["ok"],
        "python_probe_error": py_env["error"] or None,
        "sources": collected["sources"],
        "installed": installed,
        "missing": missing,
        "unknown": unknown,
        "optional_static_hints": collected["optional_static_hints"],
        "mentions": collected["mentions"],
        "mentions_note": "mentions 与 optional_static_hints 仅为辅助提示，不触发装包审批门禁。",
        "recorded_path": None,
    }
    if record:
        with _paper_lock(pdir):
            review_dir = pdir / "review"
            if os.path.lexists(review_dir):
                _assert_no_reparse_in_chain(review_dir, pdir, "review")
            out_path = review_dir / "deps_report.json"
            if os.path.lexists(out_path):
                _assert_no_reparse_in_chain(out_path, pdir, "review/deps_report.json")
            _atomic_write_text(out_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        report["recorded_path"] = "review/deps_report.json"
    return report


def _latest_gate_record(wf: dict, gate: str) -> dict | None:
    approvals = wf.get("approvals") if isinstance(wf.get("approvals"), list) else []
    latest: dict | None = None
    for item in approvals:
        if isinstance(item, dict) and item.get("gate") == gate:
            latest = item
    return latest


def approve_gate(
    config: Config,
    paper_id: str,
    *,
    gate: str,
    by: str,
    note: str = "",
    expect_revision: int | None = None,
    expect_digest: str | None = None,
    revoke: bool = False,
) -> dict[str, Any]:
    """Append an immutable human approval/revocation record for Gate 1 (plan) or Gate 2 (deps) under lock."""
    clean_gate = (gate or "").strip().lower()
    if clean_gate == "visual":
        raise WikiError("Gate 3 视觉复审不允许使用 approve --gate visual 跳过，请逐图运行 rwiki paper review-figure")
    if clean_gate not in ("plan", "deps"):
        raise WikiError(f"--gate 仅支持 plan 或 deps（收到: {gate!r}）")
    clean_by = (by or "").strip()
    if not clean_by:
        raise WikiError("--by 审批署名不能为空（仅作审计备注，不冒充系统身份认证）")

    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        current_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        if expect_revision is not None and current_rev != expect_revision:
            raise WikiError(
                f"paper.json revision 不匹配（期望 {expect_revision}，当前 {current_rev}），请先重新查看状态"
            )

        wf = _ensure_workflow_dict(meta)
        entry: dict[str, Any] = {
            "gate": clean_gate,
            "action": "revoke" if revoke else "approve",
            "by": clean_by,
            "by_role": "audit_note_not_os_auth",
            "note": (note or "").strip(),
            "at": _now_iso(),
        }

        if not revoke:
            if clean_gate == "plan":
                drift = _plan_upstream_drift_reasons(pdir, meta)
                if drift:
                    raise WikiError("复刻计划前置链路已失效，不能批准旧计划：" + "；".join(drift))
                plan_path = pdir / "plan.md"
                if not plan_path.is_file():
                    raise WikiError(f"尚未生成有效的 plan.md，请先运行 rwiki paper plan {paper_id}")
                try:
                    plan_text = plan_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise WikiError(f"无法读取 plan.md: {type(exc).__name__}") from exc
                _validate_plan_markdown(plan_text, meta)
                live_dec_sha = extract_plan_decision_sha256(plan_text)
                meta["plan_decision_block_sha256"] = live_dec_sha
                parsed_scale = parse_plan_scale_strategy(plan_text)
                if parsed_scale:
                    scale = meta.get("scale_down_strategy")
                    if not isinstance(scale, dict):
                        scale = {}
                        meta["scale_down_strategy"] = scale
                    scale.update(parsed_scale)
                has_structured = bool(meta.get("plan_projection")) or bool(meta.get("scale_down_strategy")) or bool(meta.get("steps")) or bool(meta.get("figures"))
                if has_structured:
                    meta["plan_projection"] = build_plan_projection(pdir, meta, plan_text=plan_text)
                plan_digest, is_legacy = compute_plan_digest(pdir, meta)
                if not plan_digest:
                    raise WikiError(f"尚未生成有效的 plan.md，请先运行 rwiki paper plan {paper_id}")
                if expect_digest and expect_digest.strip() and expect_digest.strip() != plan_digest:
                    raise WikiError(
                        f"计划摘要已变化（TOCTOU 防护拦截：期望 {expect_digest.strip()}，当前 {plan_digest}）"
                    )
                entry["plan_digest"] = plan_digest
                entry["plan_decision_block_sha256"] = live_dec_sha
                entry["intake_digest"] = compute_intake_digest(pdir, meta) or ""
                entry["parse_digest"] = compute_parse_digest(pdir) or ""
                entry["legacy_plan_only"] = is_legacy
            elif clean_gate == "deps":
                dep_rep = deps_check(config, paper_id, record=False)
                if dep_rep["unknown"]:
                    raise WikiError(
                        "存在未能完成探测的运行环境依赖（unknown），请先修复 Python/R 环境后再审批装包"
                    )
                supplied_digest = (expect_digest or "").strip()
                if dep_rep["missing"]:
                    if not supplied_digest:
                        raise WikiError(
                            "存在缺失依赖包，--expect-digest 必填：请先运行 `rwiki paper deps-check <id> --json` "
                            "获取 approval_digest 并按当前缺包批次签名审批"
                        )
                    if supplied_digest != dep_rep["approval_digest"]:
                        raise WikiError(
                            f"待审批缺包批次或源码依赖摘要已变化（TOCTOU 防护拦截：期望 {supplied_digest}，当前 {dep_rep['approval_digest']}）"
                        )
                elif supplied_digest and supplied_digest != dep_rep["approval_digest"]:
                    raise WikiError(
                        f"待审批缺包批次或源码依赖摘要已变化（TOCTOU 防护拦截：期望 {supplied_digest}，当前 {dep_rep['approval_digest']}）"
                    )
                entry["deps_inputs_digest"] = dep_rep["deps_inputs_digest"]
                entry["approval_digest"] = dep_rep["approval_digest"]
                entry["environment_digest"] = dep_rep["environment_digest"]
                entry["approved_missing"] = sorted(item["key"] for item in dep_rep["missing"])

        wf["approvals"].append(entry)
        saved = _save_paper(pdir, meta, expected_revision=current_rev)
        return {
            "paper_id": paper_id,
            "revision": saved["revision"],
            "record": entry,
        }


def _upsert_revision_rules(pdir: Path, round_num: int, fig_slug: str, raw_fig: str, failed_dims: list[str], note: str, by: str) -> str:
    """Idempotently update/insert one figure's revision rules in review/revision_rules_round<N>.md under lock."""
    review_dir = pdir / "review"
    if os.path.lexists(review_dir):
        _assert_no_reparse_in_chain(review_dir, pdir, "review")
    review_dir.mkdir(parents=True, exist_ok=True)
    _assert_no_reparse_in_chain(review_dir, pdir, "review")

    rel = f"review/revision_rules_round{round_num}.md"
    target = pdir / rel
    if os.path.lexists(target):
        _assert_no_reparse_in_chain(target, pdir, rel)
    if not confined(target, review_dir, pdir):
        raise WikiError(f"返修规则路径越界: {rel}")

    start_marker = f"<!-- fig:{fig_slug}:start -->"
    end_marker = f"<!-- fig:{fig_slug}:end -->"

    dim_lines = [f"- `{d.upper()}`（{RUBRIC_LABELS[d]}）：FAIL" for d in failed_dims]
    block_lines = [
        start_marker,
        f"## {raw_fig} (`{fig_slug}`) — Round {round_num} 返修规范",
        f"- 复审记录人（审计备注）：{by} | 时间：{_now_iso()}",
        *dim_lines,
        f"- 修改要求：{note or '请逐项修复上述未通过维度并重新生成并排对比图'}",
        end_marker,
    ]
    new_block = "\n".join(block_lines)

    if target.is_file():
        existing = target.read_text(encoding="utf-8")
        pattern = re.compile(re.escape(start_marker) + r"[\s\S]*?" + re.escape(end_marker))
        if pattern.search(existing):
            updated = pattern.sub(lambda _m: new_block, existing)
        else:
            updated = existing.rstrip("\n") + "\n\n" + new_block + "\n"
    else:
        header = f"# 视觉复审返修规范（Round {round_num}）\n\n"
        updated = header + new_block + "\n"

    _atomic_write_text(target, updated)
    return rel


def _target_figure_entries(meta: dict, *, include_excluded: bool = False) -> list[dict[str, str]]:
    """Return ordered list of target figures with stable kind+source-qualified fig_id and identity_digest."""
    wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
    excluded = set() if include_excluded else extract_excluded_fig_ids(wf.get("exclusions"))

    main_pdf_name = Path(str(meta.get("pdf_path") or "paper.pdf")).name
    entries: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    used_counts: dict[str, int] = {}
    for fg in meta.get("figures") or []:
        if not isinstance(fg, dict):
            continue
        raw = str(fg.get("figure") or "").strip()
        if not raw:
            continue
        kind = str(fg.get("kind") or "main")
        src_file = str(fg.get("source_file") or "")
        legend_excerpt = str(fg.get("legend_excerpt") or "")
        explicit_fid = str(fg.get("fig_id") or "").strip()
        if explicit_fid:
            fid = explicit_fid
        else:
            base = make_paper_fig_id(raw, kind, source_file=src_file, main_pdf_name=main_pdf_name)
            cnt = used_counts.get(base, 0) + 1
            used_counts[base] = cnt
            fid = base if cnt == 1 else f"{base}-{cnt}"
        if (not include_excluded and fid in excluded) or fid in seen_ids:
            continue
        seen_ids.add(fid)
        ent: dict[str, str] = {
            "fig_id": fid,
            "figure": raw,
            "kind": kind,
            "source_file": src_file,
            "source_sha256": str(fg.get("source_sha256") or ""),
            "legend_excerpt": legend_excerpt,
            "base_slug": make_paper_fig_id(raw, kind),
        }
        ent["identity_digest"] = str(fg.get("identity_digest") or compute_figure_identity_digest(ent))
        entries.append(ent)
    return entries


def _target_figure_slugs(meta: dict) -> list[str]:
    return [item["fig_id"] for item in _target_figure_entries(meta)]


def _resolve_fig_id_for_paper(meta: dict, raw_fig: str) -> str:
    """Resolve user-supplied fig_id against paper's kind-qualified figure targets; reject ambiguous labels."""
    cleaned = (raw_fig or "").strip()
    if not cleaned:
        raise WikiError("缺少图号 --fig")
    entries = _target_figure_entries(meta)
    # 1. Exact fig_id match (e.g. 'fig01' or 'sfig01')
    for ent in entries:
        if ent["fig_id"] == cleaned:
            return ent["fig_id"]
    # 2. Match by raw figure label (case-insensitive)
    label_matches = [ent["fig_id"] for ent in entries if ent["figure"].casefold() == cleaned.casefold()]
    if len(label_matches) == 1:
        return label_matches[0]
    if len(label_matches) > 1:
        raise WikiError(
            f"图号 {cleaned!r} 在主图与附图中同时存在（匹配 {', '.join(label_matches)}），请显式传入规范 fig_id（如 fig01 / sfig01）"
        )
    # 3. Match by normalized slug
    norm = normalize_fig_id(cleaned)
    slug_matches = [ent["fig_id"] for ent in entries if ent["fig_id"] == norm]
    if len(slug_matches) == 1:
        return slug_matches[0]
    return norm


def _validate_one_figure_review(
    pdir: Path,
    meta: dict,
    *,
    fig_id: str,
    dims: dict[str, str],
    by: str,
    side_by_side: str = "",
    outputs: list[str] | None = None,
    scripts: list[str] | None = None,
    no_scripts_reason: str = "",
    round_num: Any = 1,
    note: str = "",
) -> dict[str, Any]:
    """Pure validation & hashing for one figure review record (writes NOTHING to disk)."""
    if isinstance(round_num, bool) or not isinstance(round_num, int) or round_num < 1:
        raise WikiError(f"--round 必须为 >= 1 的整数（收到: {round_num!r}）")
    raw_fig = (fig_id or "").strip()
    if not raw_fig:
        raise WikiError("缺少图号 --fig")
    fig_slug = _resolve_fig_id_for_paper(meta, raw_fig)

    clean_dims: dict[str, str] = {}
    for d in RUBRIC_DIMS:
        val = str((dims or {}).get(d) or "").strip().lower()
        if val not in ("pass", "fail"):
            raise WikiError(f"图 {raw_fig} 必须显式给出全部六维判定（{d} 需为 pass 或 fail，禁止跳过或 --pass-all）")
        clean_dims[d] = val

    verdict = "pass" if all(v == "pass" for v in clean_dims.values()) else "fail"
    failed_dims = [d for d in RUBRIC_DIMS if clean_dims[d] == "fail"]
    warnings: list[str] = []

    sbs_rel = ""
    sbs_sha = ""
    if side_by_side and side_by_side.strip():
        sbs_rel, sbs_path = _resolve_paper_rel_file(pdir, side_by_side.strip(), "side_by_side")
        warnings.extend(_validate_image_file(sbs_path, f"side_by_side ({sbs_rel})"))
        sbs_sha = sha256_bytes_strict(sbs_path)
    elif verdict == "pass":
        raise WikiError(f"图 {raw_fig} 判定为 PASS 时必须提供有效 --side-by-side 相对路径并通过真实图像解码校验")

    resolved_outputs: list[tuple[str, Path, str]] = []
    for item in outputs or []:
        if not isinstance(item, str) or not item.strip():
            continue
        rel, fp = _resolve_paper_rel_file(pdir, item.strip(), "outputs")
        ext = fp.suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".pdf", ".svg"):
            raise WikiError(f"output ({rel}) 不是受支持的视觉成图格式（仅允许 PNG/JPEG/PDF/SVG）")
        resolved_outputs.append((rel, fp, ext))

    has_valid_raster = False
    for rel, fp, ext in resolved_outputs:
        if ext in (".png", ".jpg", ".jpeg"):
            warnings.extend(_validate_image_file(fp, f"output ({rel})"))
            has_valid_raster = True
        elif ext == ".svg":
            _validate_svg_file(fp, f"output ({rel})")

    outputs_map: dict[str, str] = {}
    for rel, fp, ext in resolved_outputs:
        if ext == ".pdf":
            validate_pdf_file(fp, f"output ({rel})", skip_raster_check=has_valid_raster)
        outputs_map[rel] = sha256_bytes_strict(fp)

    scripts_map: dict[str, str] = {}
    for item in scripts or []:
        if not isinstance(item, str) or not item.strip():
            continue
        rel, fp = _resolve_paper_rel_file(pdir, item.strip(), "scripts")
        scripts_map[rel] = sha256_bytes_strict(fp)

    target_entries = _target_figure_entries(meta)
    all_entries = _target_figure_entries(meta, include_excluded=True)
    clean_no_scripts = (no_scripts_reason or "").strip()
    if verdict == "pass":
        if not outputs_map:
            raise WikiError(f"图 {raw_fig} 判定为 PASS 时必须通过 --outputs 绑定至少 1 个成图产物相对路径")
        if not scripts_map and not clean_no_scripts:
            raise WikiError(
                f"图 {raw_fig} 判定为 PASS 时必须通过 --scripts 绑定绘图脚本相对路径"
                "（确无本地脚本的特殊情况请显式提供 --no-scripts-reason <说明>）"
            )
        if clean_no_scripts and not scripts_map:
            matches_script, *_ = _figure_script_matcher(fig_slug, target_entries, all_entries)
            for rel_script, _fp in iter_figure_and_panel_scripts(pdir):
                if matches_script(rel_script):
                    raise WikiError(
                        f"检测到目标图专属绘图脚本 {rel_script}，禁止使用 --no-scripts-reason 跳过绑定"
                    )
        if scripts_map:
            bind_err = figure_script_binding_error(
                pdir, fig_slug, sorted(scripts_map), target_entries=target_entries, all_entries=all_entries
            )
            if bind_err:
                raise WikiError(bind_err)

    target_by_id = {e["fig_id"]: e for e in target_entries}
    target_ent = target_by_id.get(fig_slug)
    fig_identity = target_ent["identity_digest"] if target_ent is not None else ""

    return {
        "fig_id": fig_slug,
        "raw_fig": raw_fig,
        "figure_identity_digest": fig_identity,
        "rubric_version": RUBRIC_VERSION,
        "verdict": verdict,
        "dims": clean_dims,
        "failed_dims": failed_dims,
        "round": round_num,
        "by": by,
        "by_role": "audit_note_not_os_auth",
        "note": (note or "").strip(),
        "side_by_side": sbs_rel,
        "side_by_side_sha256": sbs_sha,
        "outputs": outputs_map,
        "scripts": scripts_map,
        "no_scripts_reason": clean_no_scripts,
        "revision_rules_file": f"review/revision_rules_round{round_num}.md" if verdict == "fail" else None,
        "warnings": warnings,
        "reviewed_at": _now_iso(),
    }


def review_figure(
    config: Config,
    paper_id: str,
    *,
    fig_id: str | None = None,
    dims: dict[str, str] | None = None,
    by: str = "",
    side_by_side: str = "",
    outputs: list[str] | None = None,
    scripts: list[str] | None = None,
    no_scripts_reason: str = "",
    round_num: int = 1,
    note: str = "",
    batch_path: Path | None = None,
    skip_empty_reason: str = "",
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """Atomically validate and record explicit D1-D6 visual review under workspace lock (zero partial writes)."""
    clean_by = (by or "").strip()
    if not clean_by:
        raise WikiError("--by 复审署名不能为空（仅作审计备注）")
    if isinstance(round_num, bool) or not isinstance(round_num, int) or round_num < 1:
        raise WikiError(f"--round 必须为 >= 1 的整数（收到: {round_num!r}）")

    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        current_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        if expect_revision is not None and current_rev != expect_revision:
            raise WikiError(f"paper.json revision 不匹配（期望 {expect_revision}，当前 {current_rev}）")

        wf = _ensure_workflow_dict(meta)

        if skip_empty_reason and skip_empty_reason.strip():
            targets = _target_figure_slugs(meta)
            if targets:
                raise WikiError(
                    f"本篇文献存在 {len(targets)} 张非排除计算图（{', '.join(targets)}），禁止使用 --skip-empty 跳过视觉复审"
                )
            drift = _plan_upstream_drift_reasons(pdir, meta)
            if drift:
                raise WikiError("复刻计划已过期，请先刷新计划再签注：" + "；".join(drift))
            plan_digest, _ = compute_plan_digest(pdir, meta)
            if not plan_digest:
                raise WikiError(f"尚未生成 plan.md，请先运行 rwiki paper plan {paper_id}")
            signoff = {
                "reason": skip_empty_reason.strip(),
                "by": clean_by,
                "by_role": "audit_note_not_os_auth",
                "plan_digest": plan_digest,
                "at": _now_iso(),
            }
            wf["empty_figures_signoff"] = signoff
            saved = _save_paper(pdir, meta, expected_revision=current_rev)
            return {"paper_id": paper_id, "revision": saved["revision"], "empty_figures_signoff": signoff}

        # Stage 1: Validate ALL records in memory BEFORE writing ANY revision_rules or paper.json!
        staged_records: list[dict[str, Any]] = []
        if batch_path is not None:
            bp = Path(batch_path)
            if not bp.is_file():
                raise WikiError(f"--batch 文件不存在: {bp.name}")
            try:
                items = json.loads(bp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                raise WikiError(f"--batch JSON 读取失败: {type(exc).__name__}") from exc
            if not isinstance(items, list) or not items:
                raise WikiError("--batch 文件必须为非空 JSON 数组")
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    raise WikiError(f"--batch[{idx}] 必须为对象")
                raw_round = item.get("round", round_num)
                if isinstance(raw_round, bool) or not isinstance(raw_round, int) or raw_round < 1:
                    raise WikiError(f"--batch[{idx}].round 必须为 >= 1 的整数（收到: {raw_round!r}）")
                item_dims = item.get("dims") if isinstance(item.get("dims"), dict) else {d: item.get(d) for d in RUBRIC_DIMS}
                item_by = str(item.get("by") or clean_by).strip()
                if not item_by:
                    raise WikiError(f"--batch[{idx}].by 不能为空")
                staged_records.append(
                    _validate_one_figure_review(
                        pdir,
                        meta,
                        fig_id=str(item.get("fig") or item.get("fig_id") or ""),
                        dims=item_dims,
                        by=item_by,
                        side_by_side=str(item.get("side_by_side") or ""),
                        outputs=item.get("outputs") if isinstance(item.get("outputs"), list) else [],
                        scripts=item.get("scripts") if isinstance(item.get("scripts"), list) else [],
                        no_scripts_reason=str(item.get("no_scripts_reason") or ""),
                        round_num=raw_round,
                        note=str(item.get("note") or ""),
                    )
                )
        else:
            staged_records.append(
                _validate_one_figure_review(
                    pdir,
                    meta,
                    fig_id=fig_id or "",
                    dims=dims or {},
                    by=clean_by,
                    side_by_side=side_by_side,
                    outputs=outputs,
                    scripts=scripts,
                    no_scripts_reason=no_scripts_reason,
                    round_num=round_num,
                    note=note,
                )
            )

        # Stage 2 (C8): Validate review/ & rule paths BEFORE snapshotting ANY bytes; rollback ONLY actually modified validated files!
        rule_rounds = sorted({rec["round"] for rec in staged_records if rec["verdict"] == "fail"})
        review_dir = pdir / "review"
        if rule_rounds:
            if os.path.lexists(review_dir):
                _assert_no_reparse_in_chain(review_dir, pdir, "review")
                if not confined(review_dir, pdir, pdir):
                    raise WikiError("review 目录越界，拒绝写入返修规则")
            for rnum in rule_rounds:
                rel_r = f"review/revision_rules_round{rnum}.md"
                rp = pdir / rel_r
                if os.path.lexists(rp):
                    _assert_no_reparse_in_chain(rp, pdir, rel_r)
                if not confined(rp, review_dir, pdir):
                    raise WikiError(f"返修规则路径越界: {rel_r}")

        written_rules: dict[Path, bytes | None] = {}
        try:
            for rec in staged_records:
                if rec["verdict"] == "fail":
                    rp = pdir / f"review/revision_rules_round{rec['round']}.md"
                    if rp not in written_rules:
                        # Snapshot only after chain validation succeeded above
                        old_bytes = rp.read_bytes() if rp.is_file() else None
                        rec["revision_rules_file"] = _upsert_revision_rules(
                            pdir,
                            rec["round"],
                            rec["fig_id"],
                            rec["raw_fig"],
                            rec["failed_dims"],
                            rec["note"],
                            rec["by"],
                        )
                        written_rules[rp] = old_bytes
                    else:
                        rec["revision_rules_file"] = _upsert_revision_rules(
                            pdir,
                            rec["round"],
                            rec["fig_id"],
                            rec["raw_fig"],
                            rec["failed_dims"],
                            rec["note"],
                            rec["by"],
                        )
                wf["figure_reviews"][rec["fig_id"]] = rec
                wf["figure_review_log"].append(rec)

            saved = _save_paper(pdir, meta, expected_revision=current_rev)
        except BaseException:
            for rp, old_bytes in written_rules.items():
                try:
                    # Re-verify confinement and zero reparse points before touching disk on rollback!
                    if not confined(rp, review_dir, pdir):
                        continue
                    if os.path.lexists(review_dir):
                        _assert_no_reparse_in_chain(review_dir, pdir, "review")
                    if os.path.lexists(rp):
                        _assert_no_reparse_in_chain(rp, pdir, rp.name)
                    if old_bytes is None:
                        rp.unlink(missing_ok=True)
                    else:
                        _atomic_write_text(rp, old_bytes.decode("utf-8"))
                except (OSError, WikiError):
                    pass
            raise
        return {
            "paper_id": paper_id,
            "revision": saved["revision"],
            "reviewed": staged_records,
        }


def _evaluate_gates_live(config: Config, pdir: Path, meta: dict) -> dict[str, Any]:
    """Compute Gate 1, Gate 2, Gate 3, and Gate 4 live from workspace facts (strictly read-only)."""
    wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
    stale_reasons: list[str] = []

    # --- Gate 1: Plan approval (with full upstream intake -> parse -> plan chain) ---
    plan_drift = _plan_upstream_drift_reasons(pdir, meta)
    plan_digest, legacy_plan = compute_plan_digest(pdir, meta)
    latest_plan = _latest_gate_record(wf, "plan")
    if plan_drift:
        stale_reasons.extend(plan_drift)
        gate1 = {
            "status": "stale",
            "passed": False,
            "digest": plan_digest,
            "legacy_plan_only": legacy_plan,
            "reasons": plan_drift,
        }
    elif not plan_digest:
        gate1 = {"status": "not_planned", "passed": False, "digest": None, "legacy_plan_only": False, "reasons": ["尚未生成 plan.md"]}
    elif not latest_plan or latest_plan.get("action") == "revoke":
        gate1 = {"status": "pending_approval", "passed": False, "digest": plan_digest, "legacy_plan_only": legacy_plan, "reasons": ["等待作者审批复刻计划（Gate 1）"]}
    elif latest_plan.get("plan_digest") != plan_digest:
        reason = "复刻计划结构投影（上游原文/解析/步骤/图清单/降维参数或决策正文）已变更，Gate 1 审批已失效，请重新确认"
        stale_reasons.append(reason)
        gate1 = {"status": "stale", "passed": False, "digest": plan_digest, "approved_digest": latest_plan.get("plan_digest"), "legacy_plan_only": legacy_plan, "reasons": [reason]}
    else:
        gate1 = {"status": "approved", "passed": True, "digest": plan_digest, "by": latest_plan.get("by"), "at": latest_plan.get("at"), "legacy_plan_only": legacy_plan, "reasons": []}

    # --- Gate 2: Deps check & approval (monotonic + batch-bound) ---
    dep_rep = deps_check(config, meta.get("paper_id") or pdir.name, record=False)
    cur_missing = sorted(item["key"] for item in dep_rep["missing"])
    cur_unknown = sorted(item["key"] for item in dep_rep["unknown"])
    latest_deps = _latest_gate_record(wf, "deps")

    if cur_unknown:
        reason = f"环境依赖探测失败（unknown: {', '.join(cur_unknown)}），需修复运行环境配置后重检"
        stale_reasons.append(reason)
        gate2 = {
            "status": "needs_recheck",
            "passed": False,
            "missing": cur_missing,
            "unknown": cur_unknown,
            "deps_inputs_digest": dep_rep["deps_inputs_digest"],
            "approval_digest": dep_rep["approval_digest"],
            "environment_digest": dep_rep["environment_digest"],
            "reasons": [reason],
        }
    elif not cur_missing:
        status_label = "satisfied" if (latest_deps and latest_deps.get("action") == "approve") else "not_required"
        gate2 = {
            "status": status_label,
            "passed": True,
            "missing": [],
            "unknown": [],
            "deps_inputs_digest": dep_rep["deps_inputs_digest"],
            "approval_digest": dep_rep["approval_digest"],
            "environment_digest": dep_rep["environment_digest"],
            "reasons": [],
        }
    else:
        if not latest_deps or latest_deps.get("action") == "revoke":
            gate2 = {
                "status": "pending_approval",
                "passed": False,
                "missing": cur_missing,
                "unknown": [],
                "deps_inputs_digest": dep_rep["deps_inputs_digest"],
                "approval_digest": dep_rep["approval_digest"],
                "environment_digest": dep_rep["environment_digest"],
                "reasons": [f"缺失必需依赖包（{', '.join(cur_missing)}），须由作者按批次审批后再安装"],
            }
        else:
            app_missing = set(latest_deps.get("approved_missing") or [])
            new_missing = sorted(set(cur_missing) - app_missing)
            inputs_changed = latest_deps.get("deps_inputs_digest") != dep_rep["deps_inputs_digest"]
            if new_missing or inputs_changed:
                reasons = []
                if new_missing:
                    reasons.append(f"出现未在已批准批次中的新缺失包: {', '.join(new_missing)}")
                if inputs_changed:
                    reasons.append("源码或 src/runtime.json 依赖声明已变更，需重新核查依赖并审批")
                stale_reasons.extend(reasons)
                gate2 = {
                    "status": "needs_recheck",
                    "passed": False,
                    "missing": cur_missing,
                    "new_missing": new_missing,
                    "unknown": [],
                    "deps_inputs_digest": dep_rep["deps_inputs_digest"],
                    "approval_digest": dep_rep["approval_digest"],
                    "environment_digest": dep_rep["environment_digest"],
                    "reasons": reasons,
                }
            else:
                gate2 = {
                    "status": "approved_pending_install",
                    "passed": False,
                    "missing": cur_missing,
                    "unknown": [],
                    "by": latest_deps.get("by"),
                    "at": latest_deps.get("at"),
                    "deps_inputs_digest": dep_rep["deps_inputs_digest"],
                    "approval_digest": dep_rep["approval_digest"],
                    "environment_digest": dep_rep["environment_digest"],
                    "reasons": [f"作者已批准装包，但以下缺失包尚未在专用环境中安装完成: {', '.join(cur_missing)}"],
                }

    # --- Gate 3: Visual review (per-figure source-qualified IDs + identity binding + real visual outputs) ---
    target_entries = _target_figure_entries(meta)
    all_entries = _target_figure_entries(meta, include_excluded=True)
    target_figs = [e["fig_id"] for e in target_entries]
    reviews = wf.get("figure_reviews") if isinstance(wf.get("figure_reviews"), dict) else {}
    unreviewed_panels, unreviewed_by_fig = find_unreviewed_panel_scripts(pdir, target_entries, all_entries, reviews)
    per_figure: dict[str, dict[str, Any]] = {}
    visual_reasons: list[str] = []

    if not target_figs:
        signoff = wf.get("empty_figures_signoff") if isinstance(wf.get("empty_figures_signoff"), dict) else None
        if signoff and plan_digest and not plan_drift and signoff.get("plan_digest") == plan_digest and signoff.get("reason"):
            gate3 = {
                "status": "skipped_empty",
                "passed": True,
                "rubric_version": RUBRIC_VERSION,
                "target_figures": [],
                "per_figure": {},
                "empty_signoff": signoff,
                "reasons": [],
            }
        else:
            reason = "计算目标图清单为空；不允许自动放行，请补充目标图或显式运行 review-figure --skip-empty <原因> --by <署名>"
            visual_reasons.append(reason)
            gate3 = {
                "status": "pending_empty_signoff",
                "passed": False,
                "rubric_version": RUBRIC_VERSION,
                "target_figures": [],
                "per_figure": {},
                "reasons": visual_reasons,
            }
    else:
        for ent in target_entries:
            fig_slug = ent["fig_id"]
            rec = reviews.get(fig_slug)
            if not isinstance(rec, dict):
                per_figure[fig_slug] = {"status": "pending", "passed": False, "reasons": ["尚未提交 D1-D6 复审"]}
                visual_reasons.append(f"{fig_slug}: 尚未复审")
                continue
            if rec.get("rubric_version") != RUBRIC_VERSION:
                msg = f"{fig_slug}: rubric_version 已升级（已审 v{rec.get('rubric_version')} != 当前 v{RUBRIC_VERSION}），需重审"
                stale_reasons.append(msg)
                per_figure[fig_slug] = {"status": "stale", "passed": False, "reasons": [msg]}
                visual_reasons.append(msg)
                continue
            if rec.get("verdict") != "pass":
                msg = f"{fig_slug}: Round {rec.get('round', 1)} 未通过（失败维度: {', '.join(rec.get('failed_dims') or [])}）"
                per_figure[fig_slug] = {
                    "status": "failed",
                    "passed": False,
                    "round": rec.get("round", 1),
                    "failed_dims": rec.get("failed_dims") or [],
                    "revision_rules_file": rec.get("revision_rules_file"),
                    "reasons": [msg],
                }
                visual_reasons.append(msg)
                continue

            # C3: Verify figure identity digest matches current plan's caption & source file!
            drift: list[str] = []
            expected_ident = ent["identity_digest"]
            recorded_ident = str(rec.get("figure_identity_digest") or "")
            if recorded_ident != expected_ident:
                drift.append("图注或上游来源文件已变更（figure_identity_digest 不匹配），旧复审收据已失效")
            if not (rec.get("outputs") and isinstance(rec.get("outputs"), dict)):
                drift.append("缺少 --outputs 成图产物绑定")
            if not (rec.get("scripts") and isinstance(rec.get("scripts"), dict)) and not str(rec.get("no_scripts_reason") or "").strip():
                drift.append("缺少 --scripts 绘图脚本绑定或 --no-scripts-reason 签注")

            files_to_check: list[tuple[str, str, str]] = []
            if rec.get("side_by_side"):
                files_to_check.append(("side_by_side", rec["side_by_side"], str(rec.get("side_by_side_sha256") or "")))
            else:
                drift.append("缺少 side_by_side 证据路径")
            for rel, expected_sha in (rec.get("outputs") or {}).items():
                files_to_check.append(("output", rel, str(expected_sha or "")))
            for rel, expected_sha in (rec.get("scripts") or {}).items():
                files_to_check.append(("script", rel, str(expected_sha or "")))

            for kind_label, rel, expected_sha in files_to_check:
                try:
                    _safe_rel, fp = _resolve_paper_rel_file(pdir, rel, kind_label)
                    live_sha = sha256_bytes_strict(fp)
                    if live_sha != expected_sha:
                        drift.append(f"{kind_label} 内容已变更: {rel}")
                except WikiError as exc:
                    drift.append(f"{kind_label} 不可用或越界 ({rel}): {exc}")

            missing_panels = unreviewed_by_fig.get(fig_slug) or []
            if missing_panels:
                drift.append(f"检测到未绑定或存在多源歧义的面板脚本: {', '.join(missing_panels)}")

            if drift:
                msg = f"{fig_slug}: " + "；".join(drift)
                stale_reasons.append(msg)
                per_figure[fig_slug] = {"status": "stale", "passed": False, "reasons": drift}
                visual_reasons.append(msg)
            else:
                per_figure[fig_slug] = {
                    "status": "passed",
                    "passed": True,
                    "round": rec.get("round", 1),
                    "by": rec.get("by"),
                    "reviewed_at": rec.get("reviewed_at"),
                    "reasons": [],
                }

        from .visual_gate import evaluate_gate3_visual_receipt

        plan_a_gate = evaluate_gate3_visual_receipt(pdir)
        if plan_a_gate["enabled"] and not plan_a_gate["passed"]:
            visual_reasons.extend(plan_a_gate["reasons"])
        all_passed = (
            bool(per_figure)
            and all(v["passed"] for v in per_figure.values())
            and not unreviewed_panels
            and bool(plan_a_gate["passed"])
        )
        gate3 = {
            "status": "passed" if all_passed else "pending_or_failed",
            "passed": all_passed,
            "rubric_version": RUBRIC_VERSION,
            "target_figures": target_figs,
            "passed_count": sum(1 for v in per_figure.values() if v["passed"]),
            "total_count": len(target_figs),
            "per_figure": per_figure,
            "unreviewed_figure_scripts": unreviewed_panels,
            "plan_a_visual_gate": plan_a_gate,
            "tooling_only_notes": plan_a_gate.get("tooling_only_notes") or [],
            "reasons": [] if all_passed else visual_reasons,
        }

    # --- Gate 4: Author mark-ready on published workflow + pre-ready consistency ---
    pub_wid = str(meta.get("published_workflow_id") or "").strip()
    wf_page = (config.wiki_root / "methods" / f"{pub_wid}.md") if pub_wid else None
    pre_ready = workflow_pre_ready_errors(config, pub_wid) if (wf_page is not None and wf_page.is_file()) else None
    if wf_page is not None and wf_page.is_file():
        wmeta, _ = read_page(wf_page)
        wstatus = str(wmeta.get("status") or "draft")
        pre_ok = bool(pre_ready and pre_ready["ok"])
        if wstatus == "ready" and pre_ok:
            gate4 = {"status": "ready", "passed": True, "workflow_id": pub_wid, "reasons": []}
        elif wstatus == "ready" and not pre_ok:
            msg = f"workflow 页 {pub_wid} 虽为 ready 但未通过当前 pre-ready 校验，需修复面板/方法清单或收据"
            stale_reasons.append(msg)
            gate4 = {"status": "ready_invalid", "passed": False, "workflow_id": pub_wid, "reasons": [msg]}
        else:
            gate4 = {
                "status": wstatus,
                "passed": False,
                "workflow_id": pub_wid,
                "reasons": [f"workflow 页 {pub_wid} 仍为 {wstatus}，待 pre-ready 检查通过后由作者 mark-ready"],
            }
    else:
        gate4 = {
            "status": "not_published",
            "passed": False,
            "workflow_id": pub_wid or None,
            "reasons": ["尚未发布 workflow 页"],
        }

    return {
        "gates": {"plan": gate1, "deps": gate2, "visual": gate3, "mark_ready": gate4},
        "stale_reasons": stale_reasons,
        "deps_report": dep_rep,
        "pre_ready": pre_ready,
    }


def evaluate_publish_gates(config: Config, paper_id: str) -> dict[str, Any]:
    """Strict gate check called by `publish_paper_workflow` and `publish --check-only`."""
    pdir, meta = _load_paper(config, paper_id)
    live = _evaluate_gates_live(config, pdir, meta)
    gates = live["gates"]
    errors: list[str] = []
    warnings: list[str] = []

    if not gates["plan"]["passed"]:
        errors.append("Gate 1（复刻计划审批）未通过：" + "；".join(gates["plan"]["reasons"]))
    if gates["plan"].get("legacy_plan_only"):
        warnings.append("工作区缺少结构化 plan_projection，当前退回 plan.md 字节哈希校验；建议重新运行 rwiki paper plan")

    if not gates["deps"]["passed"]:
        errors.append("Gate 2（依赖检查与装包门禁）未通过：" + "；".join(gates["deps"]["reasons"]))

    if not gates["visual"]["passed"]:
        errors.append("Gate 3（逐图六维视觉复审）未通过：" + "；".join(gates["visual"]["reasons"]))

    return {"gates": gates, "errors": errors, "warnings": warnings}


def _validate_panel_receipts(config: Config, asset_dir: Path, workflow_id: str, manifest_data: dict[str, Any]) -> list[str]:
    """Strict validation of panel-receipts.json matching papers_api.py schema & covering all computed panels."""
    errors: list[str] = []
    receipts_path = asset_dir / "panel-receipts.json"
    if not receipts_path.is_file():
        return [f"methods/{workflow_id}/panel-receipts.json 缺失"]
    if not confined(receipts_path, asset_dir, config.wiki_root):
        return [f"methods/{workflow_id}/panel-receipts.json 越界"]
    try:
        raw = json.loads(receipts_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return [f"panel-receipts.json 无法解析: {type(exc).__name__}"]
    if not isinstance(raw, dict):
        return ["panel-receipts.json 根节点必须为 JSON 对象（禁止顶层列表）"]

    entries = raw.get("panels") if "panels" in raw else raw.get("receipts")
    index: dict[str, dict[str, Any]] = {}
    if isinstance(entries, dict):
        for k, v in entries.items():
            if isinstance(v, dict):
                index[str(k).strip()] = v
    elif isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            pk = item.get("panel_key")
            if isinstance(pk, str) and pk.strip():
                index[pk.strip()] = item
            sp = item.get("script_path")
            if isinstance(sp, str) and sp.strip():
                index[sp.strip()] = item
    else:
        return ["panel-receipts.json 必须包含 panels 或 receipts 映射/列表"]

    for idx, panel in enumerate(manifest_data.get("panels") or []):
        if not isinstance(panel, dict):
            continue
        if panel.get("evidence_tier") in EXCLUDED_EVIDENCE_TIERS:
            continue
        pk = str(panel.get("panel_key") or "").strip()
        sp = str(panel.get("script_path") or "").strip()
        label = pk or sp or f"panels[{idx}]"
        rec = index.get(pk) if pk else None
        if rec is None and sp:
            rec = index.get(sp)
        if not isinstance(rec, dict):
            errors.append(f"panel-receipts.json 缺少计算面板 {label} 的运行收据")
            continue
        state = str(rec.get("state") or rec.get("status") or "").strip().lower()
        if state not in _VALID_RECEIPT_PASS_STATES:
            errors.append(f"panel-receipts.json 面板 {label} 收据状态未通过（当前 {state!r}）")
        expected_sha = rec.get("script_sha256") or rec.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha.strip():
            errors.append(f"panel-receipts.json 面板 {label} 缺少脚本字节摘要（script_sha256）")
        elif sp:
            script_fp = asset_dir / sp
            if not confined(script_fp, asset_dir, config.wiki_root) or not script_fp.is_file():
                errors.append(f"panel-receipts.json 面板 {label} 对应脚本不存在或越界: {sp}")
            else:
                live_sha = sha256_bytes_strict(script_fp)
                if live_sha != expected_sha.strip():
                    errors.append(f"panel-receipts.json 面板 {label} 脚本哈希已过期（{sp} 已被修改）")
    return errors


def _resolve_panel_canonical_figure(panel: dict[str, Any], idx: int) -> tuple[str | None, str | None]:
    """Resolve one computed panel entry to AT MOST ONE canonical figure ID, rejecting ALL conflicting ID fields (D2, E1).

    Explicit canonical ID fields (`figure_slug` and `panel_key` prefix) MUST match EXACTLY when both are present —
    never prefix-matched, so `figure_slug: sfig01` + `panel_key: sfig01-a-txt/B` is rejected instead of splitting
    gallery identity vs coverage identity!
    """
    fslug = str(panel.get("figure_slug") or "").strip().lower()
    fig_raw = str(panel.get("figure") or "").strip()
    fig_norm = normalize_figure_slug(fig_raw).lower() if fig_raw else ""

    pk_head = ""
    pk = str(panel.get("panel_key") or "").strip().lower()
    if pk:
        head = pk
        for sep in ("/", "_", ":"):
            if sep in head:
                head = head.split(sep, 1)[0]
                break
        if head:
            if not re.fullmatch(r"(?:s?fig\d+|supp-[a-z0-9-]+)(?:-[a-z0-9-]+)*", head):
                head = normalize_figure_slug(head).lower()
            pk_head = head

    # E1: Explicit canonical target ID fields MUST match EXACTLY (no prefix tolerance between figure_slug and panel_key!)
    if fslug and pk_head and fslug != pk_head:
        return (
            None,
            f"panel-manifest.yaml panels[{idx}] 明确目标图身份冲突：figure_slug={fslug!r} 与 panel_key 前缀={pk_head!r} 不一致",
        )

    # F1: When figure_slug is omitted, panel_key prefix MUST match figure's normalized slug exactly so gallery & coverage
    #     can never resolve two different figures (e.g. figure='Supplementary Figure 1' -> sfig01 vs panel_key='sfig01-a-txt/B')!
    if not fslug and pk_head and fig_norm and pk_head != fig_norm:
        return (
            None,
            f"panel-manifest.yaml panels[{idx}] 省略 figure_slug 时 panel_key 前缀 ({pk_head!r}) 与 figure ({fig_raw!r} -> {fig_norm!r}) 不一致，请显式声明 figure_slug: {pk_head}",
        )

    explicit_id = fslug or pk_head
    if explicit_id:
        if fig_norm and not (explicit_id == fig_norm or explicit_id.startswith(fig_norm + "-")):
            return (
                None,
                f"panel-manifest.yaml panels[{idx}] 身份字段冲突：figure={fig_raw!r}（{fig_norm!r}）与规范图 ID {explicit_id!r} 指向不同目标图",
            )
        return explicit_id, None

    if fig_norm:
        return fig_norm, None
    return None, f"panel-manifest.yaml panels[{idx}] 缺少可识别的目标图标识（figure_slug / figure / panel_key）"


def workflow_pre_ready_errors(config: Config, workflow_id: str, *, include_global_lint: bool = False) -> dict[str, Any]:
    """Read-only workflow pre-ready gate shared by `paper next` AND real single/batch `mark-ready` (C4).

    By default (`include_global_lint=False`), lints ONLY the target workflow and its own derived
    templates/methods/panels so an unrelated warning in an older Wiki page never blocks `mark-ready`.
    """
    asset_dir = config.wiki_root / "methods" / workflow_id
    pm_errors = panel_manifest_errors(config, workflow_id)
    mm_errors = method_manifest_errors(config, workflow_id)
    receipts_errors: list[str] = []

    wf_page = config.wiki_root / "methods" / f"{workflow_id}.md"
    is_paper_workflow = False
    if wf_page.is_file():
        try:
            wmeta, _ = read_page(wf_page)
            if wmeta.get("license") == "LicenseRef-Literature-Workflow":
                is_paper_workflow = True
        except WikiError:
            pass

    receipt_path = asset_dir / "verification" / "workflow-publish-receipt.json"
    sm_path = asset_dir / "source" / "source-manifest.json"
    if receipt_path.is_file() or sm_path.is_file():
        is_paper_workflow = True

    target_entries: list[dict[str, str]] = []
    valid_empty_signoff = False
    has_publish_evidence = False

    if receipt_path.is_file():
        has_publish_evidence = True
        try:
            rec_data = json.loads(receipt_path.read_text(encoding="utf-8"))
            if not isinstance(rec_data, dict):
                pm_errors.append(f"workflow {workflow_id} 的 verification/workflow-publish-receipt.json 格式非法")
            else:
                raw_tfigs = rec_data.get("target_figures")
                if not isinstance(raw_tfigs, list):
                    pm_errors.append(f"workflow {workflow_id} 的发布凭证缺少合法 target_figures 列表")
                else:
                    for item in raw_tfigs:
                        if isinstance(item, dict) and str(item.get("fig_id") or "").strip():
                            target_entries.append({
                                "fig_id": str(item["fig_id"]).strip().lower(),
                                "base_slug": str(item.get("base_slug") or item["fig_id"]).strip().lower(),
                            })
                        elif isinstance(item, str) and item.strip():
                            target_entries.append({"fig_id": item.strip().lower(), "base_slug": item.strip().lower()})
                es = rec_data.get("empty_figures_signoff")
                if (
                    len(target_entries) == 0
                    and isinstance(es, dict)
                    and str(es.get("reason") or "").strip()
                    and str(es.get("by") or "").strip()
                    and str(es.get("plan_digest") or "").strip()
                ):
                    valid_empty_signoff = True
        except (OSError, ValueError) as exc:
            pm_errors.append(f"workflow {workflow_id} 的发布凭证无法读取: {type(exc).__name__}")
    elif sm_path.is_file():
        has_publish_evidence = True
        try:
            sm_data = json.loads(sm_path.read_text(encoding="utf-8"))
            if isinstance(sm_data, dict):
                raw_tfigs = sm_data.get("target_figures")
                if isinstance(raw_tfigs, list):
                    for item in raw_tfigs:
                        if isinstance(item, str) and item.strip():
                            target_entries.append({"fig_id": item.strip().lower(), "base_slug": item.strip().lower()})
                if len(target_entries) == 0 and bool(sm_data.get("empty_figures_signoff")):
                    valid_empty_signoff = True
        except (OSError, ValueError):
            pass

    if is_paper_workflow and not has_publish_evidence:
        pm_errors.append(
            f"workflow {workflow_id} 缺少发布凭证 verification/workflow-publish-receipt.json，拒绝 mark-ready"
        )

    # C4: Mandatory panel-manifest.yaml whenever computational targets exist (even under --no-sync-code!)
    #     OR when a paper workflow has 0 figures WITHOUT a valid empty_figures_signoff!
    requires_panel_manifest = len(target_entries) > 0 or (is_paper_workflow and has_publish_evidence and not valid_empty_signoff)

    pm_path = asset_dir / "panel-manifest.yaml"
    if not pm_path.is_file():
        if requires_panel_manifest:
            pm_errors.append(
                f"workflow {workflow_id} 包含计算目标图（或缺少有效零图签注），必须交付 schema_version >= 2 的 panel-manifest.yaml、"
                "method-manifest.yaml 与 panel-receipts.json 后方可 mark-ready"
            )
    else:
        try:
            pm_data = load_panel_manifest(pm_path)
        except WikiError as exc:
            pm_data = None
            if str(exc) not in pm_errors:
                pm_errors.append(str(exc))
        if isinstance(pm_data, dict):
            sv = pm_data.get("schema_version")
            if isinstance(sv, bool) or not isinstance(sv, int) or sv < 2:
                pm_errors.append(
                    f"workflow {workflow_id} 的 panel-manifest.yaml 必须为 schema_version >= 2（当前 {sv!r}）"
                )
            computed = [
                p for p in (pm_data.get("panels") or [])
                if isinstance(p, dict) and p.get("evidence_tier") not in EXCLUDED_EVIDENCE_TIERS
            ]
            if target_entries:
                covered_figs: set[str] = set()
                for idx_p, p in enumerate(pm_data.get("panels") or []):
                    if not isinstance(p, dict) or p.get("evidence_tier") in EXCLUDED_EVIDENCE_TIERS:
                        continue
                    canon_fig, conflict_err = _resolve_panel_canonical_figure(p, idx_p)
                    if conflict_err:
                        pm_errors.append(conflict_err)
                    elif canon_fig:
                        covered_figs.add(canon_fig)
                uncovered: list[str] = []
                for tgt in target_entries:
                    fid = tgt["fig_id"]
                    base = tgt["base_slug"]
                    matched = (fid in covered_figs) or (fid == base and base in covered_figs)
                    if not matched:
                        uncovered.append(fid)
                if uncovered:
                    pm_errors.append(
                        f"workflow {workflow_id} 的 panel-manifest.yaml 计算面板未覆盖以下发布目标图: {', '.join(uncovered)}"
                    )
            if computed:
                receipts_errors.extend(_validate_panel_receipts(config, asset_dir, workflow_id, pm_data))
            elif target_entries:
                receipts_errors.append(f"workflow {workflow_id} 存在计算目标图但 panel-manifest.yaml 中无任何有效计算面板")

    lint_errors: list[str] = []
    if include_global_lint:
        lint_diags = lint(config)
        lint_errors = [line for line in lint_diags if line.startswith("ERROR ")]
    else:
        from .acceptance import entry_errors
        from .aliases import resolve_page_ref
        from .lint import page_lint_errors

        scoped_pages: list[tuple[Path, str]] = []
        wmeta_local: dict = {}
        if wf_page.is_file():
            scoped_pages.append((wf_page, f"methods/{workflow_id}.md"))
            for err in entry_errors(config, wf_page, replay=False):
                lint_errors.append(f"ERROR methods/{workflow_id}.md: {err}")
            try:
                wmeta_local, _ = read_page(wf_page)
            except WikiError:
                wmeta_local = {}
        derived_refs: list[tuple[str, str]] = []
        for mid in wmeta_local.get("derived_methods") or []:
            if isinstance(mid, str) and mid.strip():
                derived_refs.append(("method", mid.strip()))
        for tid in wmeta_local.get("derived_templates") or []:
            if isinstance(tid, str) and tid.strip():
                derived_refs.append(("template", tid.strip()))
        seen_derived: set[Path] = set()
        for kind_name, ref_id in derived_refs:
            dpage = resolve_page_ref(config.wiki_root, ref_id, expected_type=kind_name)
            if dpage is None:
                lint_errors.append(f"ERROR methods/{workflow_id}.md: 派生 {kind_name} 页面不存在: {ref_id}")
                continue
            if dpage in seen_derived:
                continue
            seen_derived.add(dpage)
            drel = dpage.relative_to(config.wiki_root).as_posix()
            scoped_pages.append((dpage, drel))
            for err in entry_errors(config, dpage, replay=(kind_name == "template")):
                lint_errors.append(f"ERROR {drel}: {err}")
        for spage, srel in scoped_pages:
            try:
                smeta, sbody = read_page(spage)
            except WikiError:
                continue
            for msg, _missing in page_lint_errors(config, spage, smeta, sbody):
                lint_errors.append(f"ERROR {srel}: {msg}")

    clean_preview = clean_workspace(config, apply=False)
    clean_count = int(clean_preview.get("total") or len(clean_preview.get("candidates") or []))

    all_errors = [*pm_errors, *mm_errors, *receipts_errors, *lint_errors]
    return {
        "ok": not all_errors,
        "workflow_id": workflow_id,
        "errors": all_errors,
        "panel_manifest_errors": pm_errors,
        "method_manifest_errors": mm_errors,
        "panel_receipts_errors": receipts_errors,
        "lint_error_count": len(lint_errors),
        "lint_errors_sample": lint_errors[:10],
        "clean_candidates_count": clean_count,
    }


def paper_next(config: Config, paper_id: str) -> dict[str, Any]:
    """Strictly read-only live 8-stage workflow status and exact next CLI action."""
    pdir, meta = _load_paper(config, paper_id)
    wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
    live = _evaluate_gates_live(config, pdir, meta)
    gates = live["gates"]
    stale_reasons = list(live["stale_reasons"])
    pre_ready = live["pre_ready"]

    # C9: Compute stage readiness strictly from current generation + live upstream digests!
    cur_gen = meta.get("generation", 1)
    live_intake = compute_intake_digest(pdir, meta)
    live_parse = compute_parse_digest(pdir)
    pdf_ready = bool(live_intake) and (cur_gen == 1 or meta.get("fetch_generation") == cur_gen)
    parsed_ready = (
        pdf_ready
        and bool(live_parse)
        and bool(meta.get("parse_intake_digest"))
        and meta.get("parse_intake_digest") == live_intake
        and (not meta.get("parse_digest") or meta.get("parse_digest") == live_parse)
        and (cur_gen == 1 or meta.get("parse_generation") == cur_gen)
    )
    planned_ready = (
        parsed_ready
        and (pdir / "plan.md").is_file()
        and (not meta.get("plan_intake_digest") or meta.get("plan_intake_digest") == live_intake)
        and (not meta.get("plan_parse_digest") or meta.get("plan_parse_digest") == live_parse)
        and (cur_gen == 1 or meta.get("plan_generation") == cur_gen)
    )
    pub_wid = str(meta.get("published_workflow_id") or "").strip()
    wf_page_exists = bool(pub_wid and (config.wiki_root / "methods" / f"{pub_wid}.md").is_file())
    recovery = wf.get("publish_recovery") if isinstance(wf.get("publish_recovery"), dict) else None

    todo: list[dict[str, Any]] = [
        {"id": "trace", "stage": 1, "label": "文献溯源与目录初始化", "status": "done", "reason": ""},
        {"id": "fetch", "stage": 2, "label": "原文献 PDF 与附加材料归档", "status": "done" if pdf_ready else "pending", "reason": "" if pdf_ready else "尚未针对当前代完成 fetch / 主 PDF 归档"},
        {"id": "parse", "stage": 3, "label": "正文+附加材料解析与湿实验剥离", "status": "done" if parsed_ready else "pending", "reason": "" if parsed_ready else "尚未针对当前代原文完成完整 parse"},
        {"id": "plan", "stage": 4, "label": "生成小规模降维复刻计划", "status": "done" if planned_ready else "pending", "reason": "" if planned_ready else "尚未基于最新解析产物生成 plan.md"},
        {"id": "gate1_plan", "stage": 4, "label": "Gate 1：作者审批复刻计划", "status": "done" if gates["plan"]["passed"] else "blocked", "reason": "；".join(gates["plan"]["reasons"])},
        {
            "id": "gate2_deps",
            "stage": 5,
            "label": "Gate 2：环境依赖核查与装包审批",
            "status": (
                "skipped" if gates["deps"]["status"] == "not_required"
                else ("done" if gates["deps"]["passed"] else "blocked")
            ),
            "reason": (
                "无缺失必需依赖包，跳过装包审批" if gates["deps"]["status"] == "not_required"
                else "；".join(gates["deps"]["reasons"])
            ),
        },
        {
            "id": "gate3_visual",
            "stage": 6,
            "label": "Gate 3：全量计算图逐图 D1-D6 视觉复审",
            "status": (
                "skipped" if gates["visual"]["status"] == "skipped_empty"
                else ("done" if gates["visual"]["passed"] else "blocked")
            ),
            "reason": (
                f"作者已显式签字无计算图：{gates['visual'].get('empty_signoff', {}).get('reason', '')}"
                if gates["visual"]["status"] == "skipped_empty"
                else "；".join(gates["visual"]["reasons"])
            ),
        },
        {"id": "publish", "stage": 7, "label": "发布 Wiki workflow 页与双份源码存档", "status": "done" if wf_page_exists else "pending", "reason": "" if wf_page_exists else "待前置 Gate 全部通过后发布"},
        {
            "id": "gate4_mark_ready",
            "stage": 8,
            "label": "Gate 4：pre-ready 核查与作者 mark-ready",
            "status": "done" if gates["mark_ready"]["passed"] else ("blocked" if wf_page_exists else "pending"),
            "reason": "；".join(gates["mark_ready"]["reasons"]),
        },
    ]

    if not pdf_ready:
        stage_num, stage_name = 2, "fetch"
        next_action = {
            "summary": "下载 OA 全文或导入作者提供的本地 PDF 与附加材料（不绕过付费墙）",
            "argv": ["rwiki", "paper", "fetch", paper_id, "--pdf", "<本地PDF路径>"],
            "human_gate": meta.get("status") == "blocked_paywall",
            "gate_name": "paywall_pdf" if meta.get("status") == "blocked_paywall" else None,
        }
    elif not parsed_ready:
        stage_num, stage_name = 3, "parse"
        next_action = {
            "summary": "解析全文 PDF 与附加材料，剥离湿实验并提取图注与步骤映射",
            "argv": ["rwiki", "paper", "parse", paper_id, "--json"],
            "human_gate": False,
            "gate_name": None,
        }
    elif not planned_ready:
        stage_num, stage_name = 4, "plan"
        next_action = {
            "summary": "生成小规模降维策略与全量计算图复刻计划（plan.md）",
            "argv": ["rwiki", "paper", "plan", paper_id, "--json"],
            "human_gate": False,
            "gate_name": None,
        }
    elif not gates["plan"]["passed"]:
        stage_num, stage_name = 4, "gate1_plan_approval"
        drift_items = _plan_upstream_drift(pdir, meta)
        drift_codes = {code for code, _ in drift_items}
        if "need_fetch" in drift_codes:
            next_action = {
                "summary": "当前代主 PDF 缺失或工作区已重置，请先执行 fetch",
                "argv": ["rwiki", "paper", "fetch", paper_id, "--pdf", "<本地PDF路径>"],
                "human_gate": False,
                "gate_name": "plan_refresh",
            }
        elif "need_parse" in drift_codes:
            next_action = {
                "summary": "上游原文已变更或解析产物缺失，请先重跑 parse 再生成 plan",
                "argv": ["rwiki", "paper", "parse", paper_id, "--json"],
                "human_gate": False,
                "gate_name": "plan_refresh",
            }
        elif "need_plan" in drift_codes:
            next_action = {
                "summary": "已更新解析结果或 plan.md 决策正文变更，请重新运行 plan 再审批 Gate 1",
                "argv": ["rwiki", "paper", "plan", paper_id, "--json"],
                "human_gate": False,
                "gate_name": "plan_refresh",
            }
        else:
            next_action = {
                "summary": "暂停并向作者汇报 plan.md（抽样边界、剔除项、全图清单），获批后落账 Gate 1",
                "argv": [
                    "rwiki", "paper", "approve", paper_id,
                    "--gate", "plan",
                    "--by", "<作者署名>",
                    "--expect-revision", str(meta.get("revision") or 0),
                    "--expect-digest", str(gates["plan"]["digest"] or ""),
                ],
                "human_gate": True,
                "gate_name": "plan",
            }
    elif not gates["deps"]["passed"]:
        stage_num, stage_name = 5, "gate2_deps_approval"
        if gates["deps"].get("unknown"):
            next_action = {
                "summary": "Python 或 R 运行环境探测失败（unknown），请先修复 config.json 的 python_exe / rscript_exe / r_libs 后重跑 deps-check",
                "argv": ["rwiki", "paper", "deps-check", paper_id, "--json"],
                "human_gate": False,
                "gate_name": "deps_env_fix",
            }
        elif gates["deps"]["status"] == "approved_pending_install":
            next_action = {
                "summary": "作者已批准缺失包清单；请在 Wiki 专用环境完成装包后重跑 deps-check 验证",
                "argv": ["rwiki", "paper", "deps-check", paper_id, "--record", "--json"],
                "human_gate": False,
                "gate_name": "deps_install",
            }
        else:
            next_action = {
                "summary": "向作者提交已装 vs 缺失依赖包清单，获批后落账 Gate 2（按批次摘要绑定）再装包",
                "argv": [
                    "rwiki", "paper", "approve", paper_id,
                    "--gate", "deps",
                    "--by", "<作者署名>",
                    "--expect-revision", str(meta.get("revision") or 0),
                    "--expect-digest", str(gates["deps"]["approval_digest"] or ""),
                ],
                "human_gate": True,
                "gate_name": "deps",
            }
    elif not gates["visual"]["passed"]:
        stage_num, stage_name = 6, "gate3_visual_review"
        if gates["visual"]["status"] == "pending_empty_signoff":
            next_action = {
                "summary": "当前无计算目标图，须由作者显式签字说明原因方可跳过 Gate 3",
                "argv": ["rwiki", "paper", "review-figure", paper_id, "--skip-empty", "<原因>", "--by", "<作者署名>"],
                "human_gate": True,
                "gate_name": "visual",
            }
        else:
            first_pending = next(
                (slug for slug, info in gates["visual"]["per_figure"].items() if not info["passed"]),
                "<fig_id>",
            )
            next_action = {
                "summary": f"完成图 {first_pending} 的并排目视审查（D1-D6 全六维显式落账，并绑定成图产物与绘图脚本）",
                "argv": [
                    "rwiki", "paper", "review-figure", paper_id,
                    "--fig", first_pending,
                    "--d1", "<pass|fail>", "--d2", "<pass|fail>", "--d3", "<pass|fail>",
                    "--d4", "<pass|fail>", "--d5", "<pass|fail>", "--d6", "<pass|fail>",
                    "--side-by-side", f"review/{first_pending}_side_by_side.png",
                    "--outputs", f"runs/{first_pending}.png",
                    "--scripts", f"src/figures/{first_pending}.R",
                    "--by", "<复审署名>",
                ],
                "human_gate": True,
                "gate_name": "visual",
            }
    elif not wf_page_exists:
        stage_num, stage_name = 7, "publish"
        wf_hint = (recovery or {}).get("workflow_id") or f"paper-{paper_id}-workflow"
        summary = (
            f"检测到上次发布未完成（status={recovery.get('status')}），请先运行 --check-only 复核后重试发布"
            if recovery and recovery.get("status") in ("in_progress", "failed")
            else "确认衍生 paper_variant 模板均已 verify-template 并 mark-ready，再执行 publish --check-only 预检后正式发布"
        )
        next_action = {
            "summary": summary,
            "argv": [
                "rwiki", "paper", "publish", paper_id,
                "--id", wf_hint,
                "--title", "<简明中文论文流程名>",
                "--check-only", "--json",
            ],
            "human_gate": False,
            "gate_name": None,
        }
    elif not gates["mark_ready"]["passed"]:
        stage_num, stage_name = 8, "gate4_pre_ready"
        if pre_ready and not pre_ready["ok"]:
            next_action = {
                "summary": "pre-ready 检查未通过（请修复 panel-manifest.yaml v2 / method-manifest.yaml / panel-receipts.json / lint ERROR 后重试）",
                "argv": ["rwiki", "lint"],
                "human_gate": False,
                "gate_name": "pre_ready",
            }
        else:
            next_action = {
                "summary": f"pre-ready 检查全部通过，交由作者确认并执行 mark-ready {pub_wid}",
                "argv": ["rwiki", "mark-ready", pub_wid],
                "human_gate": True,
                "gate_name": "mark_ready",
            }
    else:
        stage_num, stage_name = 8, "ready"
        next_action = {
            "summary": f"文献复刻工作流 {pub_wid} 已完成并经作者 mark-ready 确认",
            "argv": ["rwiki", "show", pub_wid],
            "human_gate": False,
            "gate_name": None,
        }

    return {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "paper_id": paper_id,
        "title": meta.get("title") or paper_id,
        "revision": meta.get("revision") if isinstance(meta.get("revision"), int) else 0,
        "stage_number": stage_num,
        "stage": stage_name,
        "rubric_version": RUBRIC_VERSION,
        "gates": gates,
        "stale_reasons": stale_reasons,
        "todo_checklist": todo,
        "publish_recovery": recovery,
        "pre_ready": pre_ready,
        "next_action": next_action,
    }
