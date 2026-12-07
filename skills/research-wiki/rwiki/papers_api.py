"""Paper replication showcase API helpers: `/api/papers`, `/api/papers/{id}`, and `/panel-code`."""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from .aliases import resolve_page_ref
from .code_assets import MAX_PREVIEW_BYTES, _SKIP_DIRS, _hash, _language, _relative, _safe_existing
from .confine import _link, _restricted_link, confined
from .config import Config, read_json
from .errors import WikiError
from .pages import read_page
from .read_cache import cached_vault_value
from .panel_manifest import (
    EXCLUDED_EVIDENCE_TIERS,
    load_panel_manifest,
    manifest_path_for,
    normalize_figure_slug,
    summarize_panel_manifest,
    validate_normalized_bbox,
)

_EMPTY_STATS = {
    "figures": 0,
    "panels": 0,
    "original_table": 0,
    "local_recompute": 0,
    "proxy": 0,
    "excluded_wet_lab": 0,
    "excluded_schematic": 0,
    "excluded_imaging": 0,
    "excluded_external_cohort": 0,
    "excluded_total": 0,
    "computed": 0,
    "templates": 0,
}


def _gallery_url(gallery_root: Path, entry: str, rel_file: str | None) -> str | None:
    if not entry or not isinstance(rel_file, str) or not rel_file.strip():
        return None
    rel_clean = rel_file.strip().lstrip("/")
    if not _relative(entry) or not _relative(rel_clean):
        return None
    root_resolved = gallery_root.resolve()
    target = root_resolved.joinpath(*PurePosixPath(entry).parts, *PurePosixPath(rel_clean).parts)
    if not _safe_existing(target, root_resolved) or not target.is_file():
        return None
    rel_posix = target.resolve().relative_to(root_resolved).as_posix()
    return "/files/gallery/" + quote(rel_posix, safe="/")


def _index_paper_galleries(gallery_root: Path) -> tuple[dict[str, tuple[str, dict[str, Any]]], dict[str, dict[str, Any]]]:
    by_workflow: dict[str, tuple[str, dict[str, Any]]] = {}
    by_entry: dict[str, dict[str, Any]] = {}
    root = gallery_root.resolve()
    if not root.is_dir():
        return by_workflow, by_entry
    for entry_dir in sorted(root.iterdir()):
        if not entry_dir.is_dir() or entry_dir.name.startswith(".") or not _safe_existing(entry_dir, root):
            continue
        meta_path = entry_dir / "meta.json"
        if not meta_path.is_file() or not _safe_existing(meta_path, root):
            continue
        try:
            gmeta = read_json(meta_path)
        except (WikiError, OSError, ValueError):
            continue
        if not isinstance(gmeta, dict):
            continue
        if not (isinstance(gmeta.get("figures"), list) or gmeta.get("workflow_id")):
            continue
        by_entry[entry_dir.name] = gmeta
        wf_id = str(gmeta.get("workflow_id") or "").strip()
        if wf_id and wf_id not in by_workflow:
            by_workflow[wf_id] = (entry_dir.name, gmeta)
    return by_workflow, by_entry


def _workflow_dir_confined(wiki_root: Path, method_page: Path) -> Path | None:
    """Validate unresolved `methods/<id>` directory and its ancestors against canonical `wiki_root`."""
    try:
        root_resolved = wiki_root.resolve()
        page_resolved = method_page.resolve()
        if not page_resolved.is_relative_to(root_resolved):
            return None
        workflow_dir = method_page.with_suffix("")
        if not confined(workflow_dir, wiki_root, wiki_root):
            return None
        for anc in (workflow_dir, *workflow_dir.parents):
            try:
                if anc.resolve() == root_resolved:
                    break
            except OSError:
                return None
            if _link(anc):
                return None
        if not workflow_dir.resolve().is_relative_to(root_resolved):
            return None
        return workflow_dir
    except (OSError, RuntimeError, ValueError):
        return None


def _resolve_panel_script(
    wiki_root: Path,
    method_page: Path,
    rel_path: str,
    *,
    workflow_dir: Path | None = None,
) -> Path | None:
    """Shared validator for `detail.script_available` and `/api/papers/{id}/panel-code`."""
    if not isinstance(rel_path, str):
        return None
    rel_clean = rel_path.strip().lstrip("/")
    if not _relative(rel_clean):
        return None
    parts = PurePosixPath(rel_clean).parts
    if len(parts) < 2 or parts[0] not in ("code", "source") or any(
        part.startswith(".") or part.lower() in _SKIP_DIRS for part in parts
    ):
        return None
    if workflow_dir is None:
        workflow_dir = _workflow_dir_confined(wiki_root, method_page)
    if workflow_dir is None:
        return None
    target = workflow_dir.joinpath(*parts)
    if not confined(target, workflow_dir, wiki_root) or not confined(target, wiki_root, wiki_root):
        return None
    # Reject symlinks/junctions inside the workflow directory unless they are valid restricted checkout links.
    cur = target
    while cur != workflow_dir:
        if _link(cur) and not _restricted_link(cur, wiki_root):
            return None
        cur = cur.parent
    try:
        return target if target.is_file() else None
    except OSError:
        return None


def _safe_workflow_relpath(raw: Any) -> tuple[str, tuple[str, ...]] | None:
    if not isinstance(raw, str):
        return None
    rel_clean = raw.strip()
    if not rel_clean or not _relative(rel_clean):
        return None
    parts = PurePosixPath(rel_clean).parts
    if any(part.startswith(".") or part.lower() in _SKIP_DIRS for part in parts):
        return None
    return rel_clean, parts


def _confined_workflow_file(workflow_dir: Path, wiki_root: Path, parts: tuple[str, ...]) -> Path | None:
    target = workflow_dir.joinpath(*parts)
    if not confined(target, workflow_dir, wiki_root) or not confined(target, wiki_root, wiki_root):
        return None
    cur = target
    while cur != workflow_dir:
        if _link(cur) and not _restricted_link(cur, wiki_root):
            return None
        cur = cur.parent
    try:
        return target if target.is_file() else None
    except OSError:
        return None


def _scan_theme_token_files(wiki_root: Path, workflow_dir: Path) -> list[str]:
    """Scan the workflow for candidate `theme_tokens*.R` files in deterministic path order."""
    code_dir = workflow_dir / "code"
    if not code_dir.is_dir() or (_link(code_dir) and not _restricted_link(code_dir, wiki_root)):
        return []
    out: list[str] = []
    try:
        candidates = sorted((path for path in code_dir.rglob("*") if path.is_file()), key=lambda path: path.as_posix())
    except OSError:
        return []
    for target in candidates:
        try:
            rel_posix = target.relative_to(workflow_dir).as_posix()
        except ValueError:
            continue
        parsed = _safe_workflow_relpath(rel_posix)
        if parsed is None:
            continue
        rel_clean, parts = parsed
        if len(parts) < 2 or parts[0] != "code" or not target.name.startswith("theme_tokens") or target.suffix != ".R":
            continue
        if _confined_workflow_file(workflow_dir, wiki_root, parts) is not None:
            out.append(rel_clean)
    return sorted(dict.fromkeys(out))


def _parse_theme_tokens_from_script(script_target: Path | None, token_files: list[str]) -> list[str]:
    """Resolve multi-line `source(file.path(..., "theme_tokens*.R"))` references by exact basename."""
    if script_target is None or not token_files:
        return []
    try:
        raw = script_target.read_bytes()[:MAX_PREVIEW_BYTES]
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    names: list[str] = []
    for source_start in re.finditer(r"\bsource\s*\(", text):
        depth = 1
        quote_char = ""
        escaped = False
        segment_end = -1
        for pos in range(source_start.end(), len(text)):
            ch = text[pos]
            if escaped:
                escaped = False
                continue
            if quote_char:
                if ch == "\\":
                    escaped = True
                elif ch == quote_char:
                    quote_char = ""
                continue
            if ch in ("'", '"'):
                quote_char = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    segment_end = pos
                    break
        if segment_end < 0:
            continue
        segment = text[source_start.end():segment_end]
        for name_match in re.finditer(r"theme_tokens[A-Za-z0-9_.-]*\.R", segment):
            names.append(name_match.group(0))
    resolved: list[str] = []
    by_name: dict[str, list[str]] = {}
    for rel in token_files:
        by_name.setdefault(PurePosixPath(rel).name, []).append(rel)
    for name in names:
        for rel in by_name.get(name, []):
            if rel not in resolved:
                resolved.append(rel)
    return resolved


def _is_standard_theme_tokens_fallback(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    if len(parts) == 2 and parts[0] == "code":
        return True
    return len(parts) == 3 and parts[0] == "code" and parts[1] == "figures"


def _script_suffix(script_target: Path | None, item: dict[str, Any]) -> str:
    if script_target is not None:
        return script_target.suffix.lower()
    raw = str(item.get("script_path") or "").strip()
    return PurePosixPath(raw).suffix.lower() if raw else ""


def _theme_tokens_for_panel(
    wiki_root: Path,
    workflow_dir: Path,
    item: dict[str, Any],
    script_target: Path | None,
    token_files: list[str],
) -> list[str]:
    explicit_declared = "theme_tokens_path" in item and item.get("theme_tokens_path") is not None
    explicit_rel: str | None = None
    if explicit_declared:
        explicit = _safe_workflow_relpath(item.get("theme_tokens_path"))
        if explicit is not None:
            rel_clean, parts = explicit
            if _confined_workflow_file(workflow_dir, wiki_root, parts) is not None:
                explicit_rel = rel_clean

    suffix = _script_suffix(script_target, item)
    is_r_script = suffix == ".r"
    has_non_r_script = bool(suffix) and not is_r_script

    if has_non_r_script:
        return [explicit_rel] if explicit_rel is not None else []

    if is_r_script:
        merged = _parse_theme_tokens_from_script(script_target, token_files)
        if explicit_rel is not None and explicit_rel not in merged:
            merged.append(explicit_rel)
        if merged:
            return merged
        if explicit_declared:
            return []
        return [rel for rel in token_files if _is_standard_theme_tokens_fallback(rel)]

    if explicit_rel is not None:
        return [explicit_rel]
    if explicit_declared:
        return []
    return [rel for rel in token_files if _is_standard_theme_tokens_fallback(rel)]


def _workflow_file_url(workflow_id: str, rel_path: str) -> str:
    return "/files/wiki/methods/" + quote(workflow_id, safe="") + "/" + quote(rel_path, safe="/")


def template_applications(config: Config, template_id: str) -> dict[str, Any] | None:
    """Aggregate real computed panels that reuse one journal-skeleton template across paper workflows."""
    wiki_root = config.wiki_root.resolve()
    requested = str(template_id or "").strip()
    if not requested:
        return None
    template_page = resolve_page_ref(wiki_root, requested, expected_type="template")
    if (
        template_page is None
        or not _safe_existing(template_page, wiki_root)
        or not confined(template_page, wiki_root, wiki_root)
    ):
        return None
    try:
        template_meta, _ = read_page(template_page)
    except (WikiError, OSError, UnicodeDecodeError):
        return None
    if template_meta.get("type") != "template":
        return None
    canonical_template_id = str(template_meta.get("id") or template_page.stem).strip() or requested
    raw_aliases = template_meta.get("aliases") or []
    aliases = [
        str(alias).strip()
        for alias in (raw_aliases if isinstance(raw_aliases, list) else [])
        if isinstance(alias, str) and str(alias).strip()
    ]
    match_ids = {canonical_template_id, requested, *aliases}

    records = _iter_paper_workflows(config, include_receipts=False)
    applications: list[dict[str, Any]] = []
    for rec in records:
        workflow_id = str(rec["workflow_id"])
        method_page = rec["path"]
        workflow_dir = _workflow_dir_confined(wiki_root, method_page)
        if workflow_dir is None:
            continue
        gallery_entry = str(rec.get("gallery_entry") or "")
        figure_url_by_slug: dict[str, str] = {}
        figures_meta = rec.get("gallery_meta", {}).get("figures") or []
        for fig in figures_meta:
            if not isinstance(fig, dict):
                continue
            slug = str(fig.get("slug") or "").strip()
            url = _gallery_url(config.gallery_root.resolve(), gallery_entry, fig.get("replica"))
            if slug and url:
                figure_url_by_slug[slug] = url
        token_files = _scan_theme_token_files(wiki_root, workflow_dir)

        for item in rec.get("manifest", {}).get("panels") or []:
            if not isinstance(item, dict):
                continue
            tier = str(item.get("evidence_tier") or "").strip()
            if tier in EXCLUDED_EVIDENCE_TIERS:
                continue
            refs: list[str] = []
            primary_ref = str(item.get("template_id") or "").strip()
            if primary_ref:
                refs.append(primary_ref)
            extra_refs = item.get("extra_templates") or []
            if isinstance(extra_refs, list):
                refs.extend(str(ref).strip() for ref in extra_refs if isinstance(ref, str) and str(ref).strip())
            if not any(ref in match_ids for ref in refs):
                continue

            figure_slug = _derive_figure_slug(item)
            panel_letter = _derive_panel_letter(item)
            panel_key = str(item.get("panel_key") or f"{figure_slug}_{panel_letter}").strip()
            raw_script = str(item.get("script_path") or "").strip().lstrip("/")
            script_target = _resolve_panel_script(wiki_root, method_page, raw_script, workflow_dir=workflow_dir) if raw_script else None
            script_path = raw_script or None
            script_url = _workflow_file_url(workflow_id, raw_script) if script_target else None

            notes_url = None
            parsed_notes = _safe_workflow_relpath(item.get("notes_file"))
            if parsed_notes is not None:
                notes_clean, notes_parts = parsed_notes
                if _confined_workflow_file(workflow_dir, wiki_root, notes_parts) is not None:
                    notes_url = _workflow_file_url(workflow_id, notes_clean)

            token_paths = _theme_tokens_for_panel(wiki_root, workflow_dir, item, script_target, token_files)
            token_urls = [_workflow_file_url(workflow_id, rel) for rel in token_paths]
            bbox_values = validate_normalized_bbox(item.get("bbox"))
            quantized_bbox = [round(float(v), 4) for v in bbox_values] if bbox_values is not None else None
            figure_url = figure_url_by_slug.get(figure_slug)
            preview_url = None
            if figure_url:
                preview_url = figure_url + "?w=720"
                if quantized_bbox is not None:
                    bbox_param = ",".join(f"{value:.4f}" for value in quantized_bbox)
                    preview_url += "&bbox=" + quote(bbox_param, safe=",")

            skin_summary = str(item.get("skin_summary") or "").strip() or str(item.get("disposition_note") or "").strip()
            year = rec.get("year") if isinstance(rec.get("year"), int) and not isinstance(rec.get("year"), bool) else None
            applications.append({
                "workflow_id": workflow_id,
                "paper_id": str(rec.get("paper_id") or ""),
                "paper_title": str(rec.get("meta", {}).get("title") or workflow_id),
                "journal": str(rec.get("journal") or ""),
                "year": year,
                "doi": str(rec.get("doi") or ""),
                "figure": str(item.get("figure") or figure_slug),
                "figure_slug": figure_slug,
                "panel": str(item.get("panel") or ""),
                "panel_letter": panel_letter,
                "panel_key": panel_key,
                "evidence_tier": tier,
                "description": str(item.get("description") or ""),
                "skin_summary": skin_summary,
                "bbox": quantized_bbox,
                "preview_url": preview_url,
                "figure_url": figure_url,
                "script_path": script_path,
                "script_url": script_url,
                "notes_url": notes_url,
                "template_disposition": str(item.get("template_disposition") or "").strip() or None,
                "theme_tokens_paths": token_paths,
                "theme_tokens_urls": token_urls,
                "template_refs": refs,
            })

    applications.sort(key=lambda app: (
        -(app["year"] or 0),
        app["paper_id"] or "",
        app["figure_slug"],
        app["panel_letter"],
    ))
    return {
        "template_id": canonical_template_id,
        "requested_template_id": requested,
        "template_title": str(template_meta.get("title") or canonical_template_id),
        "title": str(template_meta.get("title") or canonical_template_id),
        "aliases": aliases,
        "count": len(applications),
        "applications": applications,
    }


def template_applications_json(config: Config, template_id: str) -> bytes | None:
    payload = template_applications(config, template_id)
    if payload is None:
        return None
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _summarize_receipts(
    wiki_root: Path,
    method_page: Path,
    receipts_meta: dict[str, Any],
    *,
    workflow_dir: Path | None = None,
) -> dict[str, Any] | None:
    if not receipts_meta:
        return None
    entries = receipts_meta.get("panels") or receipts_meta.get("receipts") or []
    if isinstance(entries, dict):
        items = [v for v in entries.values() if isinstance(v, dict)]
    elif isinstance(entries, list):
        items = [v for v in entries if isinstance(v, dict)]
    else:
        items = []
    if workflow_dir is None:
        workflow_dir = _workflow_dir_confined(wiki_root, method_page)
    status_counts: dict[str, int] = {}
    hash_checked = 0
    hash_matched = 0
    hash_mismatched = 0
    script_missing = 0
    for item in items:
        st = str(item.get("status") or "unknown").strip() or "unknown"
        status_counts[st] = status_counts.get(st, 0) + 1
        sp = str(item.get("script_path") or "").strip()
        expected_sha = str(item.get("script_sha256") or "").strip().lower()
        target = _resolve_panel_script(wiki_root, method_page, sp, workflow_dir=workflow_dir) if sp else None
        if sp and target is None:
            script_missing += 1
        if expected_sha and target is not None:
            hash_checked += 1
            if _hash(target).lower() == expected_sha:
                hash_matched += 1
            else:
                hash_mismatched += 1
    return {
        "total": len(items),
        "generated": status_counts.get("generated", 0),
        "smoke_tested": status_counts.get("smoke_tested", 0),
        "hash_checked": hash_checked,
        "hash_matched": hash_matched,
        "hash_mismatched": hash_mismatched,
        "script_missing": script_missing,
        "status_counts": status_counts,
    }


def _iter_paper_workflows(
    config: Config,
    *,
    include_receipts: bool = True,
    target_workflow_id: str | None = None,
) -> list[dict[str, Any]]:
    wiki_root = config.wiki_root.resolve()
    gallery_root = config.gallery_root.resolve()
    by_workflow, by_entry = _index_paper_galleries(gallery_root)
    methods_dir = wiki_root / "methods"
    if not methods_dir.is_dir():
        return []

    candidate_paths: list[Path]
    if target_workflow_id:
        direct = methods_dir / f"{target_workflow_id}.md"
        if direct.is_file():
            candidate_paths = [direct]
        else:
            candidate_paths = sorted(methods_dir.glob("*.md"))
    else:
        candidate_paths = sorted(methods_dir.glob("*.md"))

    def _scan(paths: list[Path]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for path in paths:
            try:
                meta, _ = read_page(path)
            except (WikiError, OSError, UnicodeDecodeError):
                continue
            if meta.get("type") != "method" or meta.get("status") == "archived":
                continue
            wf_id = str(meta.get("id") or path.stem)
            if target_workflow_id and wf_id != target_workflow_id:
                continue
            mpath = manifest_path_for(config, path)
            has_manifest = mpath.is_file()
            has_gallery = wf_id in by_workflow
            if not has_manifest and not has_gallery:
                continue

            manifest_data: dict[str, Any] = {}
            manifest_error: str | None = None
            if has_manifest:
                try:
                    manifest_data = load_panel_manifest(mpath)
                except WikiError as exc:
                    manifest_data = {}
                    manifest_error = str(exc)

            gallery_entry = str(manifest_data.get("gallery_entry") or "").strip()
            gmeta: dict[str, Any] = {}
            if gallery_entry and gallery_entry in by_entry:
                gmeta = by_entry[gallery_entry]
            elif wf_id in by_workflow:
                gallery_entry, gmeta = by_workflow[wf_id]
            elif gallery_entry and _relative(gallery_entry):
                cand = gallery_root / gallery_entry / "meta.json"
                if cand.is_file() and _safe_existing(cand, gallery_root):
                    try:
                        loaded = read_json(cand)
                        if isinstance(loaded, dict):
                            gmeta = loaded
                    except (WikiError, OSError, ValueError):
                        pass

            stats = summarize_panel_manifest(manifest_data) if manifest_data.get("panels") else dict(_EMPTY_STATS)
            figures_meta = gmeta.get("figures") if isinstance(gmeta.get("figures"), list) else []
            cover_url = None
            for fig in figures_meta:
                if isinstance(fig, dict):
                    cover_url = _gallery_url(gallery_root, gallery_entry, fig.get("replica"))
                    if cover_url:
                        break
            if not cover_url and gallery_entry:
                cover_url = _gallery_url(gallery_root, gallery_entry, "figures/fig01_replica.png")

            year = manifest_data.get("year") or gmeta.get("year")
            if year is None:
                m_year = re.search(r"\b(19|20)\d{2}\b", " ".join(str(c) for c in (meta.get("cite") or [])))
                if m_year:
                    year = int(m_year.group(0))

            journal = str(manifest_data.get("journal") or gmeta.get("journal") or "").strip()
            doi = str(manifest_data.get("doi") or gmeta.get("doi") or "").strip()
            paper_id = str(manifest_data.get("paper_id") or gmeta.get("paper_id") or "").strip()

            receipt_counts = None
            if include_receipts:
                receipts_meta, _ = _load_receipts_index(path.with_suffix(""))
                receipt_counts = _summarize_receipts(wiki_root, path, receipts_meta)

            gallery_slugs = {
                str(f.get("slug") or "").strip()
                for f in figures_meta
                if isinstance(f, dict) and str(f.get("slug") or "").strip()
                and _gallery_url(gallery_root, gallery_entry, f.get("replica"))
            }
            manifest_figs: dict[str, dict[str, Any]] = {}
            for item in manifest_data.get("panels") or []:
                if not isinstance(item, dict):
                    continue
                slug = _derive_figure_slug(item)
                if not slug:
                    continue
                info = manifest_figs.setdefault(
                    slug,
                    {"slug": slug, "label": str(item.get("figure") or slug), "has_computed": False},
                )
                tier = str(item.get("evidence_tier") or "")
                if tier not in EXCLUDED_EVIDENCE_TIERS:
                    info["has_computed"] = True
            reproduced_figure_count = len(gallery_slugs)
            manifest_only_figures = [
                {"slug": slug, "label": info["label"]}
                for slug, info in manifest_figs.items()
                if slug not in gallery_slugs and not info["has_computed"]
            ]

            out.append({
                "workflow_id": wf_id,
                "path": path,
                "meta": meta,
                "manifest": manifest_data,
                "manifest_error": manifest_error,
                "gallery_entry": gallery_entry,
                "gallery_meta": gmeta,
                "cover_url": cover_url,
                "paper_id": paper_id,
                "doi": doi,
                "journal": journal,
                "year": year,
                "license": str(manifest_data.get("license") or meta.get("license") or ""),
                "upstream_repo": str(gmeta.get("upstream_repo") or ""),
                "figure_count": len(figures_meta) or stats["figures"],
                "reproduced_figure_count": reproduced_figure_count,
                "manifest_only_figures": manifest_only_figures,
                "manifest_only_figure_count": len(manifest_only_figures),
                "stats": stats,
                "has_receipts": (path.with_suffix("") / "panel-receipts.json").is_file(),
                "receipt_counts": receipt_counts,
            })
        return out

    records = _scan(candidate_paths)
    if target_workflow_id and not records and len(candidate_paths) == 1:
        records = _scan(sorted(methods_dir.glob("*.md")))
    return records


def paper_origins_by_template(config: Config) -> dict[str, list[dict[str, Any]]]:
    """Map template IDs referenced in replicated paper manifests back to their paper workflows."""
    return cached_vault_value(
        config.wiki_root,
        "paper_origins_by_template",
        lambda: _build_paper_origins_by_template(config),
        gallery_root=config.gallery_root,
    )


def _build_paper_origins_by_template(config: Config) -> dict[str, list[dict[str, Any]]]:
    mapping: dict[str, list[dict[str, Any]]] = {}
    for rec in _iter_paper_workflows(config, include_receipts=False):
        panels = rec["manifest"].get("panels")
        if not isinstance(panels, list):
            continue
        counts: dict[str, int] = {}
        for item in panels:
            if not isinstance(item, dict):
                continue
            tier = item.get("evidence_tier")
            if isinstance(tier, str) and tier in EXCLUDED_EVIDENCE_TIERS:
                continue
            tid = item.get("template_id")
            if isinstance(tid, str) and tid.strip():
                counts[tid.strip()] = counts.get(tid.strip(), 0) + 1
            for etid in item.get("extra_templates") or []:
                if isinstance(etid, str) and etid.strip():
                    counts[etid.strip()] = counts.get(etid.strip(), 0) + 1
        for tid, panel_count in counts.items():
            mapping.setdefault(tid, []).append({
                "workflow_id": rec["workflow_id"],
                "title": rec["meta"].get("title") or rec["workflow_id"],
                "paper_id": rec["paper_id"],
                "doi": rec["doi"],
                "journal": rec["journal"],
                "year": rec["year"],
                "panel_count": panel_count,
            })
    return mapping


def _find_project_page(wiki_root: Path, paper_id: str, workflow_id: str) -> str | None:
    proj_dir = wiki_root / "projects"
    if not proj_dir.is_dir():
        return None
    if paper_id and (proj_dir / f"{paper_id}.md").is_file():
        return f"projects/{paper_id}.md"
    for p in sorted(proj_dir.glob("*.md")):
        try:
            meta, body = read_page(p)
        except (WikiError, OSError, UnicodeDecodeError):
            continue
        if meta.get("slug") == paper_id or workflow_id in body:
            return p.relative_to(wiki_root).as_posix()
    return None


def list_papers(config: Config) -> list[dict[str, Any]]:
    """Return summary cards for all replicated papers in the Wiki."""
    return cached_vault_value(
        config.wiki_root,
        "papers_list",
        lambda: _build_list_papers(config),
        gallery_root=config.gallery_root,
    )


def _build_list_papers(config: Config) -> list[dict[str, Any]]:
    wiki_root = config.wiki_root.resolve()
    items: list[dict[str, Any]] = []
    for rec in _iter_paper_workflows(config):
        wf_id = rec["workflow_id"]
        meta = rec["meta"]
        items.append({
            "workflow_id": wf_id,
            "title": meta.get("title") or wf_id,
            "summary": meta.get("summary") or "",
            "paper_id": rec["paper_id"],
            "doi": rec["doi"],
            "journal": rec["journal"],
            "year": rec["year"],
            "license": rec["license"],
            "upstream_repo": rec["upstream_repo"],
            "workflow_page": f"methods/{wf_id}.md",
            "project_page": _find_project_page(wiki_root, rec["paper_id"], wf_id),
            "gallery_entry": rec["gallery_entry"],
            "cover_url": rec["cover_url"],
            "figure_count": rec["figure_count"],
            "reproduced_figure_count": rec["reproduced_figure_count"],
            "manifest_only_figures": rec["manifest_only_figures"],
            "manifest_only_figure_count": rec["manifest_only_figure_count"],
            "has_receipts": rec["has_receipts"],
            "receipt_counts": rec["receipt_counts"],
            "manifest_error": rec["manifest_error"],
            "stats": rec["stats"],
        })
    items.sort(key=lambda x: (-(int(x["year"]) if isinstance(x["year"], int) else 0), x["workflow_id"]))
    return items


def _load_template_summaries(wiki_root: Path) -> dict[str, dict[str, Any]]:
    summaries: dict[str, dict[str, Any]] = {}
    tpl_dir = wiki_root / "templates"
    if not tpl_dir.is_dir():
        return summaries
    for path in sorted(tpl_dir.glob("*.md")):
        try:
            meta, _ = read_page(path)
        except (WikiError, OSError, UnicodeDecodeError):
            continue
        if meta.get("type") != "template" or meta.get("status") == "archived":
            continue
        tid = str(meta.get("id") or path.stem)
        preview_file = path.with_suffix("") / "preview.png"
        summaries[tid] = {
            "id": tid,
            "title": meta.get("title") or tid,
            "path": path.relative_to(wiki_root).as_posix(),
            "status": meta.get("status") or "draft",
            "language": meta.get("language") or "",
            "style_tier": meta.get("style_tier"),
            "journal_style": meta.get("journal_style"),
            "chart_types": list(meta.get("chart_types") or []),
            "preview_url": f"/files/wiki/templates/{quote(tid)}/preview.png" if preview_file.is_file() else None,
        }
    return summaries


def _load_receipts_index(asset_dir: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    rpath = asset_dir / "panel-receipts.json"
    if not rpath.is_file():
        return {}, {}
    try:
        raw = json.loads(rpath.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}, {}
    if not isinstance(raw, dict):
        return {}, {}

    index: dict[str, dict[str, Any]] = {}
    entries = raw.get("panels") or raw.get("receipts") or []
    if isinstance(entries, dict):
        for k, v in entries.items():
            if isinstance(v, dict):
                index[str(k)] = v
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
    return raw, index


def _derive_panel_letter(item: dict[str, Any]) -> str:
    if isinstance(item.get("panel_letter"), str) and item["panel_letter"].strip():
        return item["panel_letter"].strip()
    pk = item.get("panel_key")
    if isinstance(pk, str) and "/" in pk:
        return pk.split("/", 1)[1].strip()
    pan = str(item.get("panel") or "").strip()
    m = re.match(r"^(?:S?\d+)([A-Za-z].*)$", pan)
    return m.group(1) if m else pan


def _derive_figure_slug(item: dict[str, Any]) -> str:
    if isinstance(item.get("figure_slug"), str) and item["figure_slug"].strip():
        return item["figure_slug"].strip()
    pk = item.get("panel_key")
    if isinstance(pk, str) and "/" in pk:
        return pk.split("/", 1)[0].strip()
    return normalize_figure_slug(str(item.get("figure") or ""))


def get_paper_detail(config: Config, workflow_id: str) -> dict[str, Any] | None:
    """Return full figure gallery + atomic panel details for a replicated paper workflow."""
    if not _relative(workflow_id):
        return None
    matches = _iter_paper_workflows(config, include_receipts=False, target_workflow_id=workflow_id)
    if not matches:
        return None
    rec = matches[0]

    wiki_root = config.wiki_root.resolve()
    gallery_root = config.gallery_root.resolve()
    asset_dir = rec["path"].with_suffix("")
    workflow_dir = _workflow_dir_confined(wiki_root, rec["path"])
    gmeta = rec["gallery_meta"]
    gallery_entry = rec["gallery_entry"]

    tpl_summaries = _load_template_summaries(wiki_root)
    receipts_meta, receipts_index = _load_receipts_index(asset_dir)

    figures_out: list[dict[str, Any]] = []
    fig_by_slug: dict[str, dict[str, Any]] = {}
    for raw_fig in gmeta.get("figures") or []:
        if not isinstance(raw_fig, dict):
            continue
        slug = str(raw_fig.get("slug") or "").strip()
        if not slug:
            continue
        label = str(raw_fig.get("label") or slug)
        fig_entry = {
            "slug": slug,
            "label": label,
            "caption": str(raw_fig.get("caption") or ""),
            "is_supplementary": slug.lower().startswith("sfig") or "supp" in label.lower(),
            "declared_panels": list(raw_fig.get("panels") or []),
            "replica_url": _gallery_url(gallery_root, gallery_entry, raw_fig.get("replica")),
            "side_by_side_url": _gallery_url(gallery_root, gallery_entry, raw_fig.get("side_by_side")),
            "replica_px": list(raw_fig.get("replica_px") or []),
            "side_by_side_px": list(raw_fig.get("side_by_side_px") or []),
            "visual_review": str(raw_fig.get("visual_review") or ""),
            "panels": [],
        }
        figures_out.append(fig_entry)
        fig_by_slug[slug] = fig_entry

    for item in rec["manifest"].get("panels") or []:
        if not isinstance(item, dict):
            continue
        fig_slug = _derive_figure_slug(item)
        letter = _derive_panel_letter(item)
        panel_key = str(item.get("panel_key") or (f"{fig_slug}/{letter}" if fig_slug and letter else "")).strip()
        tier = str(item.get("evidence_tier") or "")
        is_excluded = tier in EXCLUDED_EVIDENCE_TIERS

        raw_script = str(item.get("script_path") or "").strip().lstrip("/")
        script_exists = _resolve_panel_script(wiki_root, rec["path"], raw_script, workflow_dir=workflow_dir) is not None

        tid = item.get("template_id")
        tpl_summary = tpl_summaries.get(tid.strip()) if isinstance(tid, str) and tid.strip() else None
        extra_summaries = [
            tpl_summaries[et.strip()]
            for et in (item.get("extra_templates") or [])
            if isinstance(et, str) and et.strip() in tpl_summaries
        ]
        receipt = receipts_index.get(panel_key) or (receipts_index.get(raw_script) if raw_script else None)

        panel_entry = {
            "panel_key": panel_key,
            "figure_slug": fig_slug,
            "figure": str(item.get("figure") or fig_slug),
            "panel_letter": letter,
            "panel": str(item.get("panel") or letter),
            "evidence_tier": tier,
            "is_excluded": is_excluded,
            "description": str(item.get("description") or item.get("note") or ""),
            "note": str(item.get("note") or item.get("description") or ""),
            "script_path": raw_script,
            "script_available": script_exists,
            "code_url": (
                f"/api/papers/{quote(workflow_id, safe='')}/panel-code?path={quote(raw_script, safe='/')}"
                if raw_script else None
            ),
            "input_tables": list(item.get("input_tables") or []),
            "methods": list(item.get("methods") or []),
            "template_id": tid.strip() if isinstance(tid, str) and tid.strip() else None,
            "template": tpl_summary,
            "extra_templates": extra_summaries,
            "receipt": receipt,
        }

        if fig_slug not in fig_by_slug:
            label = str(item.get("figure") or fig_slug)
            synthetic = {
                "slug": fig_slug,
                "label": label,
                "caption": "",
                "is_supplementary": fig_slug.lower().startswith("sfig") or "supp" in label.lower(),
                "declared_panels": [],
                "replica_url": None,
                "side_by_side_url": None,
                "replica_px": [],
                "side_by_side_px": [],
                "visual_review": "",
                "panels": [],
            }
            figures_out.append(synthetic)
            fig_by_slug[fig_slug] = synthetic
        fig_by_slug[fig_slug]["panels"].append(panel_entry)

    for fig in figures_out:
        fig["manifest_only"] = (
            bool(fig["panels"]) and all(p["is_excluded"] for p in fig["panels"]) and not fig.get("replica_url")
        )

    runtime_data: dict[str, Any] | None = None
    runtime_path = asset_dir / "code" / "runtime.json"
    if runtime_path.is_file():
        try:
            loaded_rt = read_json(runtime_path)
            if isinstance(loaded_rt, dict):
                runtime_data = loaded_rt
        except (WikiError, OSError, ValueError):
            pass

    receipt_counts = _summarize_receipts(wiki_root, rec["path"], receipts_meta, workflow_dir=workflow_dir) or {
        "total": 0,
        "generated": 0,
        "smoke_tested": 0,
        "hash_checked": 0,
        "hash_matched": 0,
        "hash_mismatched": 0,
        "script_missing": 0,
        "status_counts": {},
    }
    reproduced_figure_count = sum(1 for fig in figures_out if fig.get("replica_url"))
    manifest_only_figure_count = sum(1 for fig in figures_out if fig["manifest_only"])

    return {
        "workflow_id": workflow_id,
        "title": rec["meta"].get("title") or workflow_id,
        "summary": rec["meta"].get("summary") or "",
        "paper_id": rec["paper_id"],
        "doi": rec["doi"],
        "journal": rec["journal"],
        "year": rec["year"],
        "license": rec["license"],
        "upstream_repo": rec["upstream_repo"],
        "upstream_commit": str(gmeta.get("upstream_commit") or ""),
        "workflow_page": f"methods/{workflow_id}.md",
        "project_page": _find_project_page(wiki_root, rec["paper_id"], workflow_id),
        "gallery_entry": gallery_entry,
        "cover_url": rec["cover_url"],
        "excluded_wet_lab": list(gmeta.get("excluded_wet_lab") or []),
        "reproduced_figure_count": reproduced_figure_count,
        "manifest_only_figure_count": manifest_only_figure_count,
        "manifest_error": rec["manifest_error"],
        "stats": rec["stats"],
        "receipts_summary": {
            "present": bool(receipts_meta),
            "generated_at": receipts_meta.get("generated_at") if isinstance(receipts_meta, dict) else None,
            "count": receipt_counts["total"],
            **receipt_counts,
        },
        "runtime": runtime_data,
        "figures": figures_out,
        "notes": _list_paper_notes(wiki_root, rec["path"]),
    }


def _list_paper_notes(wiki_root: Path, method_page: Path) -> list[dict[str, Any]]:
    """List `methods/<workflow_id>/notes/*.md` reviewer notes (name/title/figure_slug/size)."""
    workflow_dir = _workflow_dir_confined(wiki_root, method_page)
    if workflow_dir is None:
        return []
    notes_dir = workflow_dir / "notes"
    try:
        if not notes_dir.is_dir():
            return []
    except OSError:
        return []
    if _link(notes_dir) and not _restricted_link(notes_dir, wiki_root):
        return []
    out: list[dict[str, Any]] = []
    try:
        candidates = sorted(p for p in notes_dir.glob("*.md") if p.is_file())
    except OSError:
        return []
    for note_path in candidates:
        if _link(note_path) and not _restricted_link(note_path, wiki_root):
            continue
        if not confined(note_path, notes_dir, wiki_root):
            continue
        try:
            stat = note_path.stat()
            text = note_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        title = ""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                title = stripped.lstrip("#").strip()
                break
        stem = note_path.stem
        figure_slug = stem[:-6] if stem.endswith("_notes") else ""
        out.append({
            "name": note_path.name,
            "title": title or stem,
            "figure_slug": figure_slug,
            "size": stat.st_size,
        })
    return out


def read_paper_note(config: Config, workflow_id: str, name: str) -> dict[str, Any]:
    """Read one reviewer note confined inside `methods/<workflow_id>/notes/`."""
    if not _relative(workflow_id) or not _relative(name):
        raise WikiError("非法的论文或笔记名")
    if not isinstance(name, str) or not name.endswith(".md") or "/" in name or "\\" in name \
            or ".." in name or name.startswith(".") or "\x00" in name or name != name.strip():
        raise WikiError("非法笔记文件名")
    wiki_root = config.wiki_root.resolve()
    method_page = resolve_page_ref(wiki_root, workflow_id, expected_type="method")
    if (
        method_page is None
        or not _safe_existing(method_page, wiki_root)
        or not confined(method_page, wiki_root, wiki_root)
    ):
        raise WikiError("工作流页面不存在")
    meta, _ = read_page(method_page)
    if meta.get("type") != "method" or meta.get("status") == "archived":
        raise WikiError("工作流不可用")
    workflow_dir = _workflow_dir_confined(wiki_root, method_page)
    if workflow_dir is None:
        raise WikiError("工作流目录不可用")
    notes_dir = workflow_dir / "notes"
    if _link(notes_dir) and not _restricted_link(notes_dir, wiki_root):
        raise WikiError("笔记目录不可用")
    target = notes_dir / name
    if not confined(target, notes_dir, wiki_root):
        raise WikiError("笔记不存在")
    if _link(target) and not _restricted_link(target, wiki_root):
        raise WikiError("笔记不存在")
    if not target.is_file():
        raise WikiError("笔记不存在")
    text = target.read_text(encoding="utf-8")
    title = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            break
    stem = target.stem
    return {
        "workflow_id": str(meta.get("id") or workflow_id),
        "name": target.name,
        "title": title or stem,
        "figure_slug": stem[:-6] if stem.endswith("_notes") else "",
        "size": target.stat().st_size,
        "text": text,
    }


def read_paper_panel_code(config: Config, workflow_id: str, rel_path: str) -> dict[str, Any]:
    """Read a single panel or workflow script safely within `methods/<workflow_id>/(code|source)/`."""
    if not _relative(workflow_id) or not _relative(rel_path):
        raise WikiError("非法的论文或脚本路径")

    parts = PurePosixPath(rel_path).parts
    if len(parts) < 2 or parts[0] not in ("code", "source") or any(
        part.startswith(".") or part.lower() in _SKIP_DIRS for part in parts
    ):
        raise WikiError("仅允许读取工作流 code/ 或 source/ 目录下的脚本文件")

    wiki_root = config.wiki_root.resolve()
    method_page = resolve_page_ref(wiki_root, workflow_id, expected_type="method")
    if (
        method_page is None
        or not _safe_existing(method_page, wiki_root)
        or not confined(method_page, wiki_root, wiki_root)
    ):
        raise WikiError("工作流页面不存在")
    meta, _ = read_page(method_page)
    if meta.get("type") != "method" or meta.get("status") == "archived":
        raise WikiError("工作流不可用")

    mpath = manifest_path_for(config, method_page)
    if not _safe_existing(mpath, wiki_root) or not mpath.is_file():
        raise WikiError("仅允许读取已注册论文工作流的面板脚本")

    target = _resolve_panel_script(wiki_root, method_page, rel_path)
    if target is None:
        raise WikiError("脚本文件不存在")

    size = target.stat().st_size
    language = _language(target)
    if size > MAX_PREVIEW_BYTES:
        text, encoding, note = None, None, "文件超过 1 MiB 文本查看上限，请下载原文件。"
    elif language in ("binary", "unknown"):
        text, encoding, note = None, None, "二进制或未知文件类型，仅提供原字节下载。"
    else:
        raw = target.read_bytes()
        if b"\x00" in raw or any(byte < 9 or 13 < byte < 32 for byte in raw):
            text, encoding, note = None, None, "内容包含二进制控制字节。"
        else:
            try:
                text, encoding, note = raw.decode("utf-8-sig"), "utf-8", ""
            except UnicodeDecodeError:
                text, encoding, note = raw.decode("utf-8", errors="replace"), "utf-8", "包含非 UTF-8 字符，已替换显示。"

    return {
        "workflow_id": str(meta.get("id") or workflow_id),
        "path": rel_path,
        "language": language,
        "size": size,
        "sha256": _hash(target),
        "encoding": encoding,
        "text": text,
        "note": note,
    }
