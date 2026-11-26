"""Read-only offline memory consolidation ('Dreaming') for Research Wiki.

Inspects recent logs, project step cards, optional local `_project/project.json`
lesson drafts, implementation/template verification freshness, legacy recipe
coverage, and context-injection hygiene, producing an actionable consolidation
proposal without modifying any official Wiki files.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .aliases import resolve_page_ref
from .asset_checkout import profile as checkout_profile
from .catalog import readable_pages_with_errors
from .config import Config
from .errors import WikiError
from .links import extract_links
from .log_archive import read_all_log_entries
from .method_implementations import implementation_status
from .method_verify import _sanitize_text
from .pages import block_bounds, block_error, read_page, section_text
from .project_tracker import list_projects_with_warnings, strip_author_block_safe
from .read_cache import read_session
from .recipes import current_run as recipe_current_run
from .verification import replay_available

AGENTS_SIZE_WARN_BYTES = 16 * 1024
INDEX_SIZE_WARN_BYTES = 48 * 1024
LOG_ROTATE_ENTRIES_THRESHOLD = 400
LOG_ROTATE_BYTES_THRESHOLD = 50 * 1024
MIN_SINCE_DAYS = 1
MAX_SINCE_DAYS = 3650

PITFALL_SECTION_NAMES = (
    "踩坑与工程避障记录",
    "踩坑与避障",
    "排坑记录",
    "排坑与注意事项",
    "工程避障记录",
    "本地边界与排坑",
)
PITFALL_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+(.+?)\s*$")
ACTION_WORD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]{1,30})")


_SAFE_WIKI_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_UNSAFE_REF_RE = re.compile(r"(?:[\\:]|\.\.|^/|file://|\s)", re.I)


def _safe_section_text(body: str, heading: str) -> str:
    """Extract a level-2 section strictly from fail-closed agent-authored content (R9-M4)."""
    agent_body = strip_author_block_safe(body)[0]
    match = re.search(rf"^## {re.escape(heading)}[ \t]*\r?\n(.*?)(?=^## |\Z)", agent_body, re.M | re.S)
    return match.group(1).strip() if match else ""


def _strip_user_block(body: str) -> str:
    return strip_author_block_safe(body)[0]


def _extract_pitfalls(body: str, steps: list[dict]) -> list[str]:
    notes: list[str] = []
    seen: set[str] = set()
    agent_body = _strip_user_block(body)
    for heading in PITFALL_SECTION_NAMES:
        sec = _safe_section_text(agent_body, heading)
        if not sec:
            continue
        for line in sec.splitlines():
            m = PITFALL_ITEM_RE.match(line)
            if not m:
                continue
            item = _sanitize_text(" ".join(m.group(1).split()))
            if item and item not in seen:
                seen.add(item)
                notes.append(item)
    for step in steps:
        obs = _sanitize_text(" ".join(str(step.get("observation") or "").split()))
        if obs and any(tok in obs for tok in ("边界", "排坑", "踩坑", "代理", "排除", "缺", "兼容", "死锁", "笔误")):
            entry = f"Step {step.get('step')}: {obs[:180]}"
            if entry not in seen:
                seen.add(entry)
                notes.append(entry)
    return notes


def _recipe_has_historical_pass_run(recipe_dir: Path) -> bool:
    runs_dir = recipe_dir / "runs"
    if not runs_dir.is_dir():
        return False
    for rfile in sorted(runs_dir.glob("*.json")):
        try:
            payload = json.loads(rfile.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            continue
        if isinstance(payload, dict) and payload.get("state") == "pass":
            return True
    return False


def _recipe_has_current_as_is_pass(config: Config, page_path: Path) -> bool:
    """Return True iff the recipe has a current source-hash-matching canonical `as-is` pass receipt (M5, M6, M7)."""
    try:
        receipt = recipe_current_run(config, page_path)
    except (WikiError, OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError):
        return False
    if not isinstance(receipt, dict):
        return False
    return receipt.get("state") == "pass" and receipt.get("scope") == "as-is"


def _malformed_recipe_receipt_warnings(root: Path, recipe_dir: Path) -> list[str]:
    runs_dir = recipe_dir / "runs"
    if not runs_dir.is_dir():
        return []
    warns: list[str] = []
    for rfile in sorted(runs_dir.glob("*.json")):
        rel = rfile.relative_to(root).as_posix()
        try:
            payload = json.loads(rfile.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
            warns.append(f"配方运行收据读取或解析失败，已跳过: {rel} ({type(exc).__name__})")
            continue
        if not isinstance(payload, dict):
            warns.append(f"配方运行收据根节点不是 JSON 对象，已跳过: {rel}")
    return warns


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        return target.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _safe_err_reason(exc: Exception) -> str:
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    return type(exc).__name__


def _normalize_applies_to(raw_applies: Any) -> str:
    if isinstance(raw_applies, list):
        return _sanitize_text(", ".join(str(x).strip() for x in raw_applies if str(x).strip()))
    return _sanitize_text(str(raw_applies or ""))


def _scan_local_project_lessons(project_roots: list[Path]) -> dict[str, Any]:
    accepted: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    warnings: list[str] = []
    scanned = 0
    seen_roots: set[str] = set()

    for raw_root in project_roots:
        proot = Path(raw_root)
        try:
            canon_key = os.path.normcase(os.path.abspath(str(proot.resolve())))
        except OSError:
            canon_key = os.path.normcase(os.path.abspath(str(proot)))
        if canon_key in seen_roots:
            continue
        seen_roots.add(canon_key)

        label = proot.name or "project"
        jsonl_file = proot / "01_analysis" / "lessons.jsonl"
        pfile = proot / "wiki-use" / "_project" / "project.json"
        has_jsonl = jsonl_file.exists()
        has_pfile = pfile.exists()

        if not has_jsonl and not has_pfile:
            warnings.append(f"未找到课题经验或状态文件: 01_analysis/lessons.jsonl 或 project.json ({label})")
            continue

        root_scanned = False
        seen_lesson_keys: set[tuple[str, str]] = set()
        proj_id = _sanitize_text(label)

        def _ingest_lesson_item(lesson: dict[str, Any], cur_proj_id: str) -> None:
            raw_st = str(lesson.get("status") or lesson.get("state") or "pending").strip().lower()
            raw_ev = lesson.get("evidence_paths") if isinstance(lesson.get("evidence_paths"), list) else lesson.get("evidence")
            ev_count = len(raw_ev) if isinstance(raw_ev, list) else 0
            lid = _sanitize_text(str(lesson.get("id") or ""))
            claim = _sanitize_text(str(lesson.get("claim") or ""))
            dedup_key = (lid, claim)
            if dedup_key in seen_lesson_keys:
                return
            seen_lesson_keys.add(dedup_key)
            norm_state = "accepted" if raw_st in ("accepted", "active", "verified") else ("pending" if raw_st in ("pending", "draft", "") else raw_st)
            record = {
                "project": cur_proj_id,
                "id": lid,
                "claim": claim,
                "applies_to": _normalize_applies_to(lesson.get("applies_to")),
                "link": _sanitize_text(str(lesson.get("link") or "")),
                "evidence_count": ev_count,
                "decision": _sanitize_text(str(lesson.get("decision") or "")),
                "state": norm_state,
            }
            if norm_state == "accepted":
                accepted.append(record)
            elif norm_state == "pending":
                pending.append(record)

        if has_pfile:
            if not _is_within_root(pfile, proot) or not pfile.is_file():
                warnings.append(f"课题状态文件越界或非法链接，已拒绝读取 ({label})")
            else:
                try:
                    state = json.loads(pfile.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
                    warnings.append(f"读取课题状态失败 ({label}): {_safe_err_reason(exc)}")
                else:
                    if not isinstance(state, dict):
                        warnings.append(f"课题状态格式异常 ({label})")
                    else:
                        root_scanned = True
                        proj_id = _sanitize_text(str(state.get("id") or label))
                        lessons = state.get("lessons") or {}
                        items = list(lessons.values()) if isinstance(lessons, dict) else (lessons if isinstance(lessons, list) else [])
                        for lesson in items:
                            if isinstance(lesson, dict):
                                _ingest_lesson_item(lesson, proj_id)

        if has_jsonl:
            if not _is_within_root(jsonl_file, proot) or not jsonl_file.is_file():
                warnings.append(f"lessons.jsonl 越界或非法链接，已拒绝读取 ({label})")
            else:
                try:
                    lines = jsonl_file.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeDecodeError) as exc:
                    warnings.append(f"读取 lessons.jsonl 失败 ({label}): {_safe_err_reason(exc)}")
                else:
                    root_scanned = True
                    for line_no, raw_ln in enumerate(lines, 1):
                        ln = raw_ln.strip()
                        if not ln:
                            continue
                        try:
                            obj = json.loads(ln)
                        except (ValueError, RecursionError) as exc:
                            warnings.append(f"lessons.jsonl:{line_no} 解析失败 ({label}): {_safe_err_reason(exc)}")
                            continue
                        if isinstance(obj, dict):
                            _ingest_lesson_item(obj, proj_id)
                        else:
                            warnings.append(f"lessons.jsonl:{line_no} 不是 JSON 对象 ({label})")

        if root_scanned:
            scanned += 1

    return {
        "scanned_roots": scanned,
        "accepted_candidates": accepted,
        "pending_review": pending,
        "warnings": warnings,
    }


def _safe_unresolved_stem(raw_ref: str) -> tuple[str, bool]:
    """Validate an unresolved typed ref stem so machine-specific paths are NEVER echoed in dream output (R9-M5)."""
    cleaned = str(raw_ref or "").strip()
    if not cleaned:
        return "", True
    if _UNSAFE_REF_RE.search(cleaned):
        return "<INVALID_REF>", False
    stem = cleaned.split("/", 1)[-1].removesuffix(".md")
    if not stem or "/" in stem or not _SAFE_WIKI_SLUG_RE.fullmatch(stem):
        return "<INVALID_REF>", False
    return stem, True


def _canonical_ref_stem(root: Path, ref: str, expected_type: str) -> str:
    cleaned = str(ref or "").strip()
    if not cleaned:
        return ""
    resolved = resolve_page_ref(root, cleaned, expected_type=expected_type)
    if resolved is not None:
        return resolved.stem
    stem, _ok = _safe_unresolved_stem(cleaned)
    return stem


def consolidate_memory(
    config: Config,
    *,
    since_days: int = 30,
    project_roots: list[Path] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run a read-only offline consolidation audit across the Wiki."""
    if isinstance(since_days, bool) or not isinstance(since_days, int) or since_days < MIN_SINCE_DAYS or since_days > MAX_SINCE_DAYS:
        raise WikiError(f"since_days 必须为 {MIN_SINCE_DAYS} 到 {MAX_SINCE_DAYS} 之间的整数")

    root = config.wiki_root
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    cutoff = ref_now - timedelta(days=since_days)
    mode_profile = checkout_profile(config)
    is_light = mode_profile == "light"
    warnings: list[str] = []

    with read_session():
        # 1. Transcripts / log.md analysis
        all_logs = read_all_log_entries(root)
        active_log_path = root / "log.md"
        active_log_bytes = active_log_path.stat().st_size if active_log_path.is_file() else 0
        active_log_entries = sum(1 for item in all_logs if item.get("source") == "log.md")
        recent_logs = [item for item in all_logs if item.get("dt") is not None and item["dt"] >= cutoff]
        action_counts: Counter[str] = Counter()
        for item in recent_logs:
            msg = str(item.get("message") or "").strip()
            m = ACTION_WORD_RE.match(msg)
            verb = m.group(1).lower() if m else (msg.split()[0] if msg else "other")
            action_counts[verb] += 1
        rotate_recommended = (
            active_log_entries > LOG_ROTATE_ENTRIES_THRESHOLD
            or active_log_bytes > LOG_ROTATE_BYTES_THRESHOLD
        )
        recent_activity = {
            "since_days": since_days,
            "total_log_entries": len(all_logs),
            "active_log_entries": active_log_entries,
            "active_log_bytes": active_log_bytes,
            "recent_entries": len(recent_logs),
            "top_actions": [{"action": k, "count": v} for k, v in action_counts.most_common(8)],
            "log_rotation_recommended": rotate_recommended,
        }

        # 2. Context-injection layer hygiene
        agents_path = root / "AGENTS.md"
        bundled_agents = Path(__file__).resolve().parents[1] / "assets" / "AGENTS.md"
        agents_bytes = agents_path.stat().st_size if agents_path.is_file() else 0
        agents_lines = (
            len(agents_path.read_text(encoding="utf-8", errors="replace").splitlines())
            if agents_path.is_file()
            else 0
        )
        agents_in_sync = (
            agents_path.is_file()
            and bundled_agents.is_file()
            and agents_path.read_bytes().replace(b"\r\n", b"\n")
            == bundled_agents.read_bytes().replace(b"\r\n", b"\n")
        )
        index_path = root / "index.md"
        index_bytes = index_path.stat().st_size if index_path.is_file() else 0
        index_lines = (
            len(index_path.read_text(encoding="utf-8", errors="replace").splitlines())
            if index_path.is_file()
            else 0
        )
        archive_index_path = root / "index-archive.md"
        archive_index_bytes = archive_index_path.stat().st_size if archive_index_path.is_file() else 0
        context_hygiene = {
            "agents_bytes": agents_bytes,
            "agents_lines": agents_lines,
            "agents_bloated": agents_bytes > AGENTS_SIZE_WARN_BYTES,
            "agents_matches_bundled_asset": agents_in_sync,
            "index_bytes": index_bytes,
            "index_lines": index_lines,
            "index_bloated": index_bytes > INDEX_SIZE_WARN_BYTES,
            "archive_index_exists": archive_index_path.is_file(),
            "archive_index_bytes": archive_index_bytes,
        }

        # Load pages once and collect first-pass decode/read errors so corrupt pages are NEVER dropped silently (M6, R9-L2)
        pages, unreadable_pages = readable_pages_with_errors(root)
        for bad_path, bad_reason in unreadable_pages:
            rel = bad_path.relative_to(root).as_posix()
            # Projects emit their own dedicated warning in `list_projects_with_warnings` below
            if rel.startswith("projects/"):
                continue
            warnings.append(f"页面无法读取或解码，已跳过: {rel} ({bad_reason})")
        methods_by_id: dict[str, tuple[Path, dict, str]] = {}
        templates_by_id: dict[str, tuple[Path, dict, str]] = {}
        recipes_by_id: dict[str, tuple[Path, dict]] = {}
        scenarios_by_id: dict[str, tuple[Path, dict]] = {}

        for path, meta in pages:
            ptype = meta.get("type")
            pid = str(meta.get("id") or meta.get("slug") or path.stem)
            rel = path.relative_to(root).as_posix()
            if ptype == "method":
                try:
                    _, body = read_page(path)
                except (WikiError, OSError, UnicodeDecodeError) as exc:
                    warnings.append(f"方法页无法读取，已跳过: {rel} ({type(exc).__name__})")
                    continue
                # R10-L2: Carry malformed method author-marker diagnostic once per method page!
                _, m_user_warn = strip_author_block_safe(body)
                if m_user_warn:
                    warnings.append(f"{rel}: {m_user_warn}")
                methods_by_id[path.stem] = (path, meta, body)
            elif ptype == "template":
                try:
                    _, body = read_page(path)
                except (WikiError, OSError, UnicodeDecodeError) as exc:
                    warnings.append(f"模板页无法读取，已跳过: {rel} ({type(exc).__name__})")
                    continue
                templates_by_id[path.stem] = (path, meta, body)
            elif ptype == "recipe":
                recipes_by_id[path.stem] = (path, meta)
            elif ptype == "scenario":
                scenarios_by_id[pid] = (path, meta)

        # 3. Project step cards & pitfall promotion candidates (M6, M7)
        projects, project_warnings = list_projects_with_warnings(config)
        warnings.extend(project_warnings)
        method_usage: Counter[str] = Counter()
        template_usage: Counter[str] = Counter()
        project_pitfalls: list[dict[str, Any]] = []
        project_frontmatter_drift: list[dict[str, Any]] = []

        for proj in projects:
            meta = proj["meta"]
            body = proj["body"]
            if proj.get("user_block_warning"):
                warnings.append(f"{proj['path']}: {proj['user_block_warning']}")
            raw_fm_methods = meta.get("methods")
            raw_fm_templates = meta.get("templates")
            fm_methods = (
                {
                    _canonical_ref_stem(root, m, "method")
                    for m in raw_fm_methods
                    if isinstance(m, str) and m.strip()
                }
                if isinstance(raw_fm_methods, list)
                else set()
            )
            fm_templates = (
                {
                    _canonical_ref_stem(root, t, "template")
                    for t in raw_fm_templates
                    if isinstance(t, str) and t.strip()
                }
                if isinstance(raw_fm_templates, list)
                else set()
            )
            body_methods: set[str] = set()
            body_templates: set[str] = set()
            agent_body = _strip_user_block(body)
            for target in extract_links(agent_body):
                if target.startswith("methods/"):
                    mid = _canonical_ref_stem(root, target, "method")
                    if (
                        mid in methods_by_id
                        and methods_by_id[mid][1].get("method_kind") == "analysis"
                        and methods_by_id[mid][1].get("status") != "archived"
                    ):
                        body_methods.add(mid)
                elif target.startswith("templates/"):
                    tid = _canonical_ref_stem(root, target, "template")
                    if tid in templates_by_id and templates_by_id[tid][1].get("status") != "archived":
                        body_templates.add(tid)
            for mid in fm_methods | body_methods:
                if mid:
                    method_usage[mid] += 1
            for tid in fm_templates | body_templates:
                if tid:
                    template_usage[tid] += 1

            missing_fm_methods = sorted(body_methods - fm_methods)
            missing_fm_templates = sorted(body_templates - fm_templates)
            if missing_fm_methods or missing_fm_templates:
                project_frontmatter_drift.append({
                    "project": proj["id"],
                    "missing_in_frontmatter_methods": missing_fm_methods,
                    "missing_in_frontmatter_templates": missing_fm_templates,
                })

            pitfalls = _extract_pitfalls(body, proj.get("steps") or [])
            if pitfalls:
                project_pitfalls.append({
                    "project": proj["id"],
                    "title": _sanitize_text(proj["title"]),
                    "pitfall_count": len(pitfalls),
                    "samples": pitfalls[:5],
                })

        high_freq_methods_missing_usage: list[dict[str, Any]] = []
        for mid, count in method_usage.most_common():
            if count < 2 or mid not in methods_by_id:
                continue
            _, mmeta, mbody = methods_by_id[mid]
            if mmeta.get("method_kind") != "analysis" or mmeta.get("status") == "archived":
                continue
            usage_sec = _safe_section_text(mbody, "使用记录").strip()
            not_applicable_sec = _safe_section_text(mbody, "不适用").strip()
            if not usage_sec or not not_applicable_sec:
                high_freq_methods_missing_usage.append({
                    "method_id": mid,
                    "title": _sanitize_text(mmeta.get("title", mid)),
                    "project_count": count,
                    "missing_usage_log": not bool(usage_sec),
                    "missing_not_applicable": not bool(not_applicable_sec),
                })

        local_lessons = _scan_local_project_lessons(list(project_roots or ()))

        # 4. Staleness & verification decay
        stale_methods: list[dict[str, Any]] = []
        draft_methods: list[str] = []
        methods_without_next_steps: list[str] = []
        methods_without_figures: list[str] = []

        for mid, (path, meta, _body) in sorted(methods_by_id.items()):
            if meta.get("status") == "archived":
                continue
            if meta.get("method_kind") != "analysis":
                continue
            if meta.get("status") == "draft":
                draft_methods.append(mid)
            if not meta.get("next_steps"):
                methods_without_next_steps.append(mid)
            if not meta.get("figure_relations"):
                methods_without_figures.append(mid)
            if not is_light:
                statuses = implementation_status(path, meta)
                bad = [
                    {"impl_id": item["id"], "state": item["state"]}
                    for item in statuses
                    if item.get("state") in ("not_run", "stale", "invalid")
                ]
                if bad:
                    stale_methods.append({
                        "method_id": mid,
                        "title": _sanitize_text(meta.get("title", mid)),
                        "status": meta.get("status"),
                        "issues": bad,
                    })

        ready_template_slots: set[tuple[str, str]] = set()
        verified_ready_template_slots: set[tuple[str, str]] = set()
        draft_templates: list[str] = []
        templates_unverified: list[str] = []
        templates_missing_style_meta: list[str] = []

        for tid, (path, meta, _body) in sorted(templates_by_id.items()):
            if meta.get("status") == "archived":
                continue
            if meta.get("status") == "draft":
                draft_templates.append(tid)
            has_replay = False if is_light else replay_available(path.with_suffix(""))
            if not is_light and not has_replay:
                templates_unverified.append(tid)
            pm = str(meta.get("primary_method") or "").strip()
            charts = meta.get("chart_types")
            primary_chart = str(charts[0]).strip() if isinstance(charts, list) and charts and isinstance(charts[0], str) else ""
            if meta.get("status") == "ready" and pm and primary_chart:
                canonical_pm = _canonical_ref_stem(root, pm, "method")
                slot = (canonical_pm, primary_chart)
                ready_template_slots.add(slot)
                if has_replay:
                    verified_ready_template_slots.add(slot)
            if not meta.get("style_tier") or not meta.get("journal_style"):
                templates_missing_style_meta.append(tid)

        # Legacy recipes coverage & decay (M5)
        recipe_map_path = root / "recipes" / "method-map.json"
        recipe_mappings: dict[str, list[str]] = {}
        unmapped_in_file: set[str] = set()
        if recipe_map_path.is_file():
            try:
                raw_map = json.loads(recipe_map_path.read_text(encoding="utf-8"))
                if isinstance(raw_map, dict):
                    mappings_obj = raw_map.get("mappings")
                    if isinstance(mappings_obj, dict):
                        for rid, entry in mappings_obj.items():
                            if isinstance(entry, dict) and isinstance(entry.get("methods"), list):
                                recipe_mappings[rid] = [
                                    _canonical_ref_stem(root, m, "method")
                                    for m in entry["methods"]
                                    if isinstance(m, str) and m.strip()
                                ]
                    raw_unmapped = raw_map.get("unmapped")
                    if isinstance(raw_unmapped, list):
                        unmapped_in_file = {str(r).strip() for r in raw_unmapped if isinstance(r, str) and str(r).strip()}
            except (OSError, UnicodeDecodeError, ValueError, RecursionError):
                pass

        recipe_status_counts: Counter[str] = Counter()
        recipes_covered_by_template: list[str] = []
        recipes_covered_by_verified_template: list[str] = []
        recipes_covered_by_unverified_ready: list[str] = []
        recipes_draft_no_pass: list[str] = []
        recipes_with_stale_pass: list[str] = []
        recipes_unmapped: list[str] = []

        for rid, (path, meta) in sorted(recipes_by_id.items()):
            st = str(meta.get("status") or "unknown")
            recipe_status_counts[st] += 1
            if st == "archived":
                continue
            if not is_light:
                warnings.extend(_malformed_recipe_receipt_warnings(root, path.with_suffix("")))
                has_current_pass = _recipe_has_current_as_is_pass(config, path)
                has_hist_pass = _recipe_has_historical_pass_run(path.with_suffix(""))
                if st == "draft" and not has_current_pass:
                    recipes_draft_no_pass.append(rid)
                if has_hist_pass and not has_current_pass:
                    recipes_with_stale_pass.append(rid)
            mapped_methods = recipe_mappings.get(rid) or []
            if not mapped_methods or rid in unmapped_in_file:
                recipes_unmapped.append(rid)
            else:
                raw_charts = meta.get("chart_types")
                charts = (
                    [str(c).strip() for c in raw_charts if isinstance(c, str) and c.strip()]
                    if isinstance(raw_charts, list)
                    else []
                )
                in_ready = any((m, c) in ready_template_slots for m in mapped_methods for c in charts)
                in_verified = any((m, c) in verified_ready_template_slots for m in mapped_methods for c in charts)
                if in_ready:
                    recipes_covered_by_template.append(rid)
                    if in_verified:
                        recipes_covered_by_verified_template.append(rid)
                    elif not is_light:
                        recipes_covered_by_unverified_ready.append(rid)

        # 5. Scenario draft/missing/archived references across BOTH picks AND steps (L4)
        scenario_gaps: list[dict[str, Any]] = []
        scenario_step_gaps: list[dict[str, Any]] = []

        def _classify_ref(ref: str, expected_kind: str | None = None, *, scenario_id: str = "") -> tuple[str | None, str]:
            cleaned = ref.strip()
            if not cleaned:
                return None, ""
            if cleaned.startswith("templates/") or expected_kind == "template":
                resolved = resolve_page_ref(root, cleaned, expected_type="template")
                if resolved is not None and resolved.stem in templates_by_id:
                    tid = resolved.stem
                    st = str(templates_by_id[tid][1].get("status") or "")
                    return (st if st in ("draft", "archived") else None), f"templates/{tid}"
                stem, ok = _safe_unresolved_stem(cleaned)
                if not ok:
                    warnings.append(f"场景 {scenario_id} 引用了非法模板路径，已脱敏拦截")
                return "missing", f"templates/{stem}"
            if cleaned.startswith("methods/") or expected_kind == "method":
                resolved = resolve_page_ref(root, cleaned, expected_type="method")
                if resolved is not None and resolved.stem in methods_by_id:
                    mid = resolved.stem
                    st = str(methods_by_id[mid][1].get("status") or "")
                    return (st if st in ("draft", "archived") else None), f"methods/{mid}"
                stem, ok = _safe_unresolved_stem(cleaned)
                if not ok:
                    warnings.append(f"场景 {scenario_id} 引用了非法方法路径，已脱敏拦截")
                return "missing", f"methods/{stem}"
            safe_stem, ok = _safe_unresolved_stem(cleaned)
            return None, (cleaned if ok else safe_stem)

        for sid, (_path, meta) in sorted(scenarios_by_id.items()):
            if meta.get("status") == "archived":
                continue
            draft_refs: list[str] = []
            raw_picks = meta.get("picks")
            picks_list = raw_picks if isinstance(raw_picks, list) else []
            for pick in picks_list:
                ref = str(pick.get("id") if isinstance(pick, dict) else pick).strip()
                if ref.startswith("templates/"):
                    tid = _canonical_ref_stem(root, ref, "template")
                    if tid in templates_by_id and templates_by_id[tid][1].get("status") == "draft":
                        draft_refs.append(f"templates/{tid}")
                elif ref.startswith("methods/"):
                    mid = _canonical_ref_stem(root, ref, "method")
                    if mid in methods_by_id and methods_by_id[mid][1].get("status") == "draft":
                        draft_refs.append(f"methods/{mid}")
            if draft_refs:
                scenario_gaps.append({"scenario_id": sid, "draft_picks": sorted(set(draft_refs))})

            step_draft: set[str] = set()
            step_missing: set[str] = set()
            step_archived: set[str] = set()
            raw_steps = meta.get("steps")
            steps_list = raw_steps if isinstance(raw_steps, list) else []
            for st in steps_list:
                if not isinstance(st, dict):
                    continue
                mid_raw = str(st.get("method_id") or "").strip()
                if mid_raw:
                    kind_state, canon_ref = _classify_ref(mid_raw, "method", scenario_id=sid)
                    if kind_state == "draft":
                        step_draft.add(canon_ref)
                    elif kind_state == "missing":
                        step_missing.add(canon_ref)
                    elif kind_state == "archived":
                        step_archived.add(canon_ref)
                raw_st_tpls = st.get("templates") if isinstance(st.get("templates"), list) else []
                for tref in raw_st_tpls:
                    if not isinstance(tref, str) or not tref.strip():
                        continue
                    kind_state, canon_ref = _classify_ref(tref, "template", scenario_id=sid)
                    if kind_state == "draft":
                        step_draft.add(canon_ref)
                    elif kind_state == "missing":
                        step_missing.add(canon_ref)
                    elif kind_state == "archived":
                        step_archived.add(canon_ref)
            if step_draft or step_missing or step_archived:
                scenario_step_gaps.append({
                    "scenario_id": sid,
                    "draft_refs": sorted(step_draft),
                    "missing_refs": sorted(step_missing),
                    "archived_refs": sorted(step_archived),
                })

        # 6. Actionable proposals (ranked P0 -> P2)
        proposals: list[dict[str, str]] = []
        if context_hygiene["agents_bloated"] or not context_hygiene["agents_matches_bundled_asset"]:
            proposals.append({
                "priority": "P0",
                "category": "context_hygiene",
                "title": "瘦身并同步 AGENTS.md 常驻指令层",
                "detail": (
                    f"当前 wiki/AGENTS.md={agents_bytes/1024:.1f} KB ({agents_lines} 行)，"
                    f"与 assets/AGENTS.md 一致={agents_in_sync}"
                ),
                "suggested_command": "核对 assets/AGENTS.md 差异后同步至 wiki/AGENTS.md（或执行 rwiki init 更新内置规则）并运行 rwiki save",
            })
        if context_hygiene["index_bloated"]:
            proposals.append({
                "priority": "P1",
                "category": "context_hygiene",
                "title": "精简活跃 index.md 以控制常驻上下文体积",
                "detail": (
                    f"当前 wiki/index.md={index_bytes/1024:.1f} KB ({index_lines} 行)，"
                    f"超过建议阈值 {INDEX_SIZE_WARN_BYTES/1024:.0f} KB"
                ),
                "suggested_command": "检查过长摘要与冷条目归档后运行 rwiki save 重建索引",
            })
        if rotate_recommended:
            proposals.append({
                "priority": "P1",
                "category": "log_rotation",
                "title": "按月归档历史 log.md 以降低离线回读噪音",
                "detail": f"当前活跃 log.md 共 {active_log_entries} 条 ({active_log_bytes/1024:.1f} KB)",
                "suggested_command": "rwiki log-rotate --keep-days 30 --keep-entries 100 --apply",
            })
        if local_lessons["accepted_candidates"]:
            proposals.append({
                "priority": "P0",
                "category": "lesson_promotion",
                "title": f"有 {len(local_lessons['accepted_candidates'])} 条课题 accepted lesson 待回流正式 Wiki",
                "detail": "已在本地课题经作者决策确认，可评审后写入对应 methods/templates 页面",
                "suggested_command": "逐条审阅后更新对应方法/模板页并执行 rwiki save",
            })
        if project_pitfalls:
            total_pitfalls = sum(item["pitfall_count"] for item in project_pitfalls)
            proposals.append({
                "priority": "P1",
                "category": "pitfall_consolidation",
                "title": f"从 {len(project_pitfalls)} 张课题走线卡提取到 {total_pitfalls} 条排坑/边界线索",
                "detail": "建议将跨课题通用的环境/包兼容排坑提炼回对应规范方法页的『不适用/排坑』节",
                "suggested_command": "rwiki pack --project <slug> 查看聚焦上下文后人工审阅回写",
            })
        if project_frontmatter_drift:
            proposals.append({
                "priority": "P1",
                "category": "cross_page_sync",
                "title": f"{len(project_frontmatter_drift)} 张课题卡正文双链与 frontmatter methods/templates 存在差异",
                "detail": "正文中引用了规范分析方法或模板，但未同步到 frontmatter 列表",
                "suggested_command": "补齐对应 wiki/projects/*.md 的 frontmatter 后运行 rwiki save",
            })
        if stale_methods:
            proposals.append({
                "priority": "P1",
                "category": "verification_decay",
                "title": f"{len(stale_methods)} 个活跃分析方法存在 not_run/stale/invalid 实现分支",
                "detail": "需要重跑实测验证脚本或核对缺失依赖",
                "suggested_command": "rwiki verify-method <method_id> --impl <impl_id>",
            })
        if templates_unverified:
            proposals.append({
                "priority": "P1",
                "category": "verification_decay",
                "title": f"{len(templates_unverified)} 个活跃模板缺少当前有效的 verify/ 回放收据",
                "detail": "代码或示例变动后旧收据已失效或尚未回放",
                "suggested_command": "rwiki verify-template <template_id>",
            })
        if recipes_covered_by_verified_template:
            proposals.append({
                "priority": "P2",
                "category": "legacy_cleanup",
                "title": f"{len(recipes_covered_by_verified_template)} 个历史只读配方已被同槽位且通过当前回放的 ready 模板覆盖",
                "detail": "已移至冷索引 index-archive.md，且替代模板具备当前有效回放收据，可按需批量评估归档",
                "suggested_command": "按需审阅后通过网页或 CLI 标记 archived",
            })
        if methods_without_next_steps:
            proposals.append({
                "priority": "P2",
                "category": "semantic_navigation",
                "title": f"{len(methods_without_next_steps)} 个活跃分析方法缺少 next_steps 下游导航",
                "detail": "补齐后可提升 rwiki next 与 Playbook 串联完整度",
                "suggested_command": "编辑对应 wiki/methods/<id>.md 补齐 next_steps 后 rwiki save",
            })

        return {
            "mode": "read_only_proposal",
            "checkout_profile": mode_profile,
            "asset_checks_skipped": is_light,
            "generated_at": ref_now.isoformat(),
            "warnings": [_sanitize_text(w) for w in warnings],
            "recent_activity": recent_activity,
            "context_hygiene": context_hygiene,
            "lesson_promotions": {
                "project_cards_count": len(projects),
                "top_used_methods": [{"method_id": k, "projects": v} for k, v in method_usage.most_common(10)],
                "top_used_templates": [{"template_id": k, "projects": v} for k, v in template_usage.most_common(10)],
                "high_freq_methods_missing_docs": high_freq_methods_missing_usage,
                "project_pitfalls": project_pitfalls,
                "project_frontmatter_drift": project_frontmatter_drift,
                "local_project_lessons": local_lessons,
            },
            "staleness_and_decay": {
                "draft_methods": draft_methods,
                "stale_or_unverified_methods": stale_methods,
                "draft_templates": draft_templates,
                "unverified_templates": templates_unverified,
                "templates_missing_style_meta_count": len(templates_missing_style_meta),
                "recipes_total": len(recipes_by_id),
                "recipes_by_status": dict(sorted(recipe_status_counts.items())),
                "recipes_covered_by_ready_template_count": len(recipes_covered_by_template),
                "recipes_covered_by_ready_template_sample": recipes_covered_by_template[:20],
                "recipes_covered_by_verified_template_count": len(recipes_covered_by_verified_template),
                "recipes_covered_by_verified_template_sample": recipes_covered_by_verified_template[:20],
                "recipes_covered_by_unverified_ready_template_count": len(recipes_covered_by_unverified_ready),
                "recipes_draft_without_pass_count": len(recipes_draft_no_pass),
                "recipes_with_stale_pass_count": len(recipes_with_stale_pass),
                "recipes_unmapped_count": len(recipes_unmapped),
            },
            "semantic_gaps": {
                "methods_without_next_steps": methods_without_next_steps,
                "methods_without_figure_relations": methods_without_figures,
                "scenarios_with_draft_picks": scenario_gaps,
                "scenarios_with_step_gaps": scenario_step_gaps,
            },
            "proposals": proposals,
        }


def format_dream_markdown(report: dict[str, Any]) -> str:
    """Format a consolidation report into a concise, actionable Markdown brief."""
    ra = report["recent_activity"]
    ch = report["context_hygiene"]
    lp = report["lesson_promotions"]
    sd = report["staleness_and_decay"]
    sg = report["semantic_gaps"]

    lines = [
        "# Research Wiki 离线记忆巩固提案（Dream Report）",
        "",
        f"> 模式：只读提案（未修改任何正式 Wiki 文件） · 检出配置：{report.get('checkout_profile', 'full')} · 生成时间：{report['generated_at']}",
        "",
    ]
    if report.get("asset_checks_skipped"):
        lines.extend([
            "> [提示] 当前为 `light` 轻量检出，已跳过依赖本机资产文件的实跑/回放收据核查；完整核查请切换 `rwiki checkout --profile full`。",
            "",
        ])
    for warn in report.get("warnings") or []:
        lines.append(f"> [警告] {warn}")
    if report.get("warnings"):
        lines.append("")

    lines.extend(["## 1. 优先行动提案", ""])
    if not report["proposals"]:
        lines.append("- 当前无高优先级待巩固项，知识库状态整洁。")
    else:
        for idx, prop in enumerate(report["proposals"], 1):
            lines.append(f"{idx}. **[{prop['priority']}] {prop['title']}** — {prop['detail']}")
            lines.append(f"   - 建议命令：`{prop['suggested_command']}`")

    lines.extend([
        "",
        "## 2. 近期日志与常驻上下文健康度",
        "",
        f"- 近期活动（近 {ra['since_days']} 天）：{ra['recent_entries']} 条 / 活跃 `log.md` 共 {ra['active_log_entries']} 条（{ra['active_log_bytes']/1024:.1f} KB）"
        + (" — **建议轮转归档**" if ra["log_rotation_recommended"] else ""),
        f"- `AGENTS.md`：{ch['agents_lines']} 行 / {ch['agents_bytes']/1024:.1f} KB（与内置模板同步：{ch['agents_matches_bundled_asset']}）",
        f"- `index.md`：{ch['index_lines']} 行 / {ch['index_bytes']/1024:.1f} KB"
        + (" — **超出阈值，建议精简或归档**" if ch["index_bloated"] else "")
        + f"；冷归档 `index-archive.md` 存在：{ch['archive_index_exists']}（{ch['archive_index_bytes']/1024:.1f} KB）",
        "",
        "## 3. 课题经验与排坑回流线索",
        "",
        f"- 已扫描正式课题卡：{lp['project_cards_count']} 张；提取到排坑/边界卡片：{len(lp['project_pitfalls'])} 张",
    ])
    for item in lp["project_pitfalls"][:6]:
        lines.append(f"- **[[projects/{item['project']}|{item['title']}]]**（{item['pitfall_count']} 条）")
        for sample in item["samples"][:2]:
            lines.append(f"  - {sample}")

    local = lp["local_project_lessons"]
    if local["scanned_roots"] or local["warnings"]:
        lines.append(
            f"- 本地课题 `_project` 扫描：{local['scanned_roots']} 个，"
            f"`accepted` 待回流 {len(local['accepted_candidates'])} 条，`pending` 待审 {len(local['pending_review'])} 条"
        )
        for cand in local["accepted_candidates"][:5]:
            lines.append(f"  - `[accepted]` ({cand['project']}/{cand['id']}) {cand['claim']} → `{cand['link'] or '未指定链接'}`")
        for warn in local["warnings"]:
            lines.append(f"  - `[警告]` {warn}")

    lines.extend([
        "",
        "## 4. 验证新鲜度与历史配方覆盖",
        "",
        f"- 分析方法：`draft` {len(sd['draft_methods'])} 个；含 `not_run`/`stale`/`invalid` 实现 {len(sd['stale_or_unverified_methods'])} 个",
        f"- 绘图模板：`draft` {len(sd['draft_templates'])} 个；缺有效回放 {len(sd['unverified_templates'])} 个；待补画风元数据 {sd['templates_missing_style_meta_count']} 个",
        f"- 历史配方（只读归档）：共 {sd['recipes_total']} 个，同槽位 ready 模板覆盖 {sd['recipes_covered_by_ready_template_count']} 个"
        f"（其中当前回放验证通过 {sd.get('recipes_covered_by_verified_template_count', 0)} 个），"
        f"无当前 as-is pass 的 draft {sd['recipes_draft_without_pass_count']} 个，过时历史 pass {sd.get('recipes_with_stale_pass_count', 0)} 个，未映射 {sd['recipes_unmapped_count']} 个",
        f"- 导航缺口：缺 `next_steps` 方法 {len(sg['methods_without_next_steps'])} 个；缺 `figure_relations` 方法 {len(sg['methods_without_figure_relations'])} 个；"
        f"含 draft 首选的场景 {len(sg['scenarios_with_draft_picks'])} 个；含步骤引用缺口的场景 {len(sg.get('scenarios_with_step_gaps') or [])} 个",
        "",
    ])
    return "\n".join(lines)
