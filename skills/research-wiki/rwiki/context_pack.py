"""Focused, token-budgeted context pack assembly (`rwiki pack`) for subagents."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from .aliases import resolve_page_ref
from .asset_checkout import profile as checkout_profile
from .catalog import craft_tier_rank, readable_pages
from .config import Config
from .errors import WikiError
from .interfaces import load_interface
from .method_implementations import implementation_status
from .method_verify import _sanitize_text
from .pages import block_error, read_page, section_text
from .project_tracker import get_project, strip_author_block_safe
from .read_cache import read_session
from .verification import replay_available

DEFAULT_MAX_CHARS = 4000
MIN_MAX_CHARS = 400
PITFALL_HEADINGS = ("踩坑与工程避障记录", "踩坑与避障", "排坑记录", "工程避障记录")
STAGE_NUM_RE = re.compile(r"^(?:stage|step)\s*(\d+)$", re.I)
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
_UNSAFE_TARGET_RE = re.compile(r"(?:[\\:]|\.\.|^/|file://)", re.I)


def _safe_section_text(body: str, heading: str) -> str:
    """Extract a level-2 section strictly from fail-closed agent-authored content (R9-M4)."""
    agent_body = strip_author_block_safe(body)[0]
    match = re.search(rf"^## {re.escape(heading)}[ \t]*\r?\n(.*?)(?=^## |\Z)", agent_body, re.M | re.S)
    return match.group(1).strip() if match else ""


def _strip_user_block(body: str) -> str:
    return strip_author_block_safe(body)[0]


def _compact(text: str, limit: int = 240) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def _normalize_decimal_digits(raw: str) -> str | None:
    """Convert any Unicode decimal digits (e.g. ASCII, fullwidth '１', Arabic-Indic '١') to normalized ASCII digits (L1, L4)."""
    if not raw:
        return None
    out: list[str] = []
    for ch in raw:
        d = unicodedata.digit(ch, -1)
        if d < 0:
            return None
        out.append(str(d))
    return "".join(out).lstrip("0") or "0"


def _matches_stage(item_texts: list[str], stage: str | None, *, step_num: Any = None) -> bool:
    if not stage or not stage.strip():
        return True
    needle = stage.strip().lower()
    hay = " ".join(str(t or "") for t in item_texts).lower()
    num_match = STAGE_NUM_RE.match(needle)
    if num_match:
        target_digits = _normalize_decimal_digits(num_match.group(1))
        if target_digits is not None:
            if step_num is not None and not isinstance(step_num, bool):
                step_digits = _normalize_decimal_digits(str(step_num).strip())
                if step_digits is not None and step_digits == target_digits:
                    return True
            for m in re.finditer(r"\b(?:stage|step)\s*(\d+)\b", hay):
                if _normalize_decimal_digits(m.group(1)) == target_digits:
                    return True
            return False
    if needle in hay:
        return True
    tokens = [tok for tok in re.split(r"[\s,，/|+]+", needle) if tok]
    return bool(tokens) and all(tok in hay for tok in tokens)


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        return target.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _safe_err_reason(exc: Exception) -> str:
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    return type(exc).__name__


def _load_local_state(project_root: Path) -> dict[str, Any]:
    proot = Path(project_root)
    state_dir = proot / "wiki-use" / "_project"
    analysis_dir = proot / "01_analysis"
    out: dict[str, Any] = {"summary": "", "accepted_lessons": [], "warnings": []}
    seen_keys: set[tuple[str, str]] = set()

    def _add_accepted(item: dict[str, Any]) -> None:
        raw_st = str(item.get("status") or item.get("state") or "").strip().lower()
        if raw_st not in ("accepted", "active", "verified"):
            return
        lid = _sanitize_text(str(item.get("id") or ""))
        claim = _sanitize_text(str(item.get("claim") or ""))
        if (lid, claim) in seen_keys:
            return
        seen_keys.add((lid, claim))
        raw_app = item.get("applies_to")
        app_str = ", ".join(str(x).strip() for x in raw_app if str(x).strip()) if isinstance(raw_app, list) else str(raw_app or "")
        out["accepted_lessons"].append({
            "id": lid,
            "claim": claim,
            "applies_to": _sanitize_text(app_str),
            "link": _sanitize_text(str(item.get("link") or "")),
        })

    summary_path = state_dir / "summary.md"
    alt_summary = analysis_dir / "summary.md"
    chosen_summary = summary_path if summary_path.exists() else (alt_summary if alt_summary.exists() else None)
    if chosen_summary is not None:
        if not _is_within_root(chosen_summary, proot) or not chosen_summary.is_file():
            out["warnings"].append("summary.md 指向课题目录外或非法链接，已跳过读取")
        else:
            try:
                out["summary"] = _sanitize_text(chosen_summary.read_text(encoding="utf-8").strip())
            except (OSError, UnicodeDecodeError) as exc:
                out["warnings"].append(f"读取 summary.md 失败: {_safe_err_reason(exc)}")

    pjson = state_dir / "project.json"
    jsonl_path = analysis_dir / "lessons.jsonl"
    if pjson.exists():
        if not _is_within_root(pjson, proot) or not pjson.is_file():
            out["warnings"].append("project.json 指向课题目录外或非法链接，已跳过读取")
        else:
            try:
                payload = json.loads(pjson.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    out["warnings"].append("project.json 根节点不是 JSON 对象，已跳过 lessons")
                else:
                    lessons = payload.get("lessons") or {}
                    items = list(lessons.values()) if isinstance(lessons, dict) else (lessons if isinstance(lessons, list) else [])
                    for item in items:
                        if isinstance(item, dict):
                            _add_accepted(item)
            except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
                out["warnings"].append(f"读取 project.json 失败: {_safe_err_reason(exc)}")

    if jsonl_path.exists():
        if not _is_within_root(jsonl_path, proot) or not jsonl_path.is_file():
            out["warnings"].append("lessons.jsonl 指向课题目录外或非法链接，已跳过读取")
        else:
            try:
                for line_no, raw_ln in enumerate(jsonl_path.read_text(encoding="utf-8").splitlines(), 1):
                    ln = raw_ln.strip()
                    if not ln:
                        continue
                    try:
                        obj = json.loads(ln)
                    except (ValueError, RecursionError) as exc:
                        out["warnings"].append(f"读取 lessons.jsonl:{line_no} 失败: {_safe_err_reason(exc)}")
                        continue
                    if isinstance(obj, dict):
                        _add_accepted(obj)
            except (OSError, UnicodeDecodeError) as exc:
                out["warnings"].append(f"读取 lessons.jsonl 失败: {_safe_err_reason(exc)}")

    if not pjson.exists() and not jsonl_path.exists() and chosen_summary is None:
        out["warnings"].append("未找到 01_analysis/lessons.jsonl 或 wiki-use/_project/ 状态目录")
    return out


def _build_paper_brief(
    config: Config,
    paper_id: str,
    *,
    role: str | None,
    target: str | None,
) -> tuple[str, list[str]]:
    """Build a bounded, path-redacted paper replication subagent brief and return (markdown_block, suggested_methods)."""
    from .panel_manifest import normalize_figure_slug
    from .paper import _load_paper
    from .paper_workflow import paper_next

    pdir, meta = _load_paper(config, paper_id)
    nxt = paper_next(config, paper_id)
    target_q = (target or "").strip().casefold()
    suggested_methods: list[str] = []

    title = _sanitize_text(str(meta.get("title") or paper_id))
    block = [
        f"## 文献复刻任务卡：`papers/{paper_id}` · {_compact(title, 80)}",
        f"- 当前阶段：Stage {nxt['stage_number']} `{nxt['stage']}` | revision=`{nxt['revision']}` | 角色：`{role or 'coordinator'}`",
        f"- 本地工程目录：`<sources_root>/papers/{paper_id}/`（源码一律写 `src/`，严禁散落临时探针或绝对路径）",
        f"- 门禁状态：Plan=`{nxt['gates']['plan']['status']}` | Deps=`{nxt['gates']['deps']['status']}` | Visual=`{nxt['gates']['visual']['status']}`",
    ]
    if nxt["stale_reasons"]:
        block.append("- 失效提醒：" + "；".join(_compact(_sanitize_text(r), 140) for r in nxt["stale_reasons"][:3]))

    scale = meta.get("scale_down_strategy") if isinstance(meta.get("scale_down_strategy"), dict) else {}
    if scale:
        block.append(
            f"- 降维边界：max_cells={scale.get('max_cells')}, max_samples={scale.get('max_samples')}, "
            f"seed={scale.get('seed', 42)}, include_supp={scale.get('include_supp_figures')}"
        )

    if role == "analysis":
        steps = [s for s in (meta.get("steps") or []) if isinstance(s, dict)]
        if target_q:
            steps = [
                s for s in steps
                if target_q in str(s.get("step_id") or "").casefold()
                or target_q in str(s.get("title") or "").casefold()
            ]
        block.append("### 目标分析步骤（Analysis Subagent）")
        if not steps:
            block.append("- 未命中指定分析步骤，请检查 `plan.md` 与 `extracted/methods_computational.md`。")
        for st in steps[:5]:
            existing = [m.get("id") for m in (st.get("existing_methods") or []) if isinstance(m, dict) and m.get("id")]
            suggested_methods.extend(existing[:2])
            scripts = ", ".join(st.get("repo_scripts") or []) or "按 Methods 重建"
            block.append(
                f"- **Step {st.get('order', '?')} `{st.get('step_id')}` · {_compact(_sanitize_text(st.get('title', '')), 80)}**"
                f" | 参考脚本：`{_compact(_sanitize_text(scripts), 100)}`"
                + (f" | 可复用家族：`{', '.join(existing[:3])}`" if existing else "")
            )
        block.append("- 强制规范：脚本编号入 `src/01_...`，真实日志写 `runs/`，禁擅自装包（先 `rwiki paper deps-check` 交作者批复），禁复刻湿实验。")
    elif role == "figure":
        from .paper_workflow import _resolve_fig_id_for_paper, make_paper_fig_id

        figs = [f for f in (meta.get("figures") or []) if isinstance(f, dict)]
        if target and target.strip():
            resolved_fid = _resolve_fig_id_for_paper(meta, target.strip())
            main_pdf_name = Path(str(meta.get("pdf_path") or "paper.pdf")).name
            figs = [
                f for f in figs
                if str(
                    f.get("fig_id")
                    or make_paper_fig_id(
                        str(f.get("figure") or ""),
                        str(f.get("kind") or ""),
                        source_file=str(f.get("source_file") or ""),
                        main_pdf_name=main_pdf_name,
                    )
                ) == resolved_fid
            ]
        per_fig = nxt["gates"]["visual"].get("per_figure") or {}
        block.append("### 目标复刻图表（Figure Subagent）")
        if not figs:
            block.append("- 未命中指定图表，请检查 `plan.md` 与 `extracted/captions.json`。")
        for fg in figs[:6]:
            raw_name = str(fg.get("figure") or "")
            slug = str(fg.get("fig_id") or normalize_figure_slug(raw_name))
            st_info = per_fig.get(slug) or {}
            st_tag = st_info.get("status", "pending")
            block.append(
                f"- **{_sanitize_text(raw_name)} (`{slug}`, {fg.get('kind', 'main')}, review=`{st_tag}`)**："
                f"{_compact(_sanitize_text(fg.get('legend_excerpt', '')), 150)}"
            )
            if st_tag == "failed":
                raw_round = st_info.get("round")
                if isinstance(raw_round, int) and not isinstance(raw_round, bool) and raw_round >= 1:
                    expected_rel = f"review/revision_rules_round{raw_round}.md"
                    from .paper_workflow import _resolve_paper_rel_file
                    try:
                        safe_rel, rr_path = _resolve_paper_rel_file(pdir, expected_rel, "revision_rules")
                        full_rr = rr_path.read_text(encoding="utf-8", errors="replace")
                        start_m = f"<!-- fig:{slug}:start -->"
                        end_m = f"<!-- fig:{slug}:end -->"
                        m = re.search(re.escape(start_m) + r"([\s\S]*?)" + re.escape(end_m), full_rr)
                        excerpt_src = m.group(1) if m else ""
                        if excerpt_src.strip():
                            rr_text = _sanitize_text(excerpt_src)
                            block.append(f"  - 返修规范（`{safe_rel}`）：{_compact(rr_text, 220)}")
                    except (WikiError, OSError):
                        pass
        block.append("- 强制规范：源码写 `src/figures/`，禁伪统计/死色带/偷换图型，完成后必须显式六维 `rwiki paper review-figure` 落账。")
    else:
        block.append(
            f"- 进度概览：steps={len(meta.get('steps') or [])}, figures={len(meta.get('figures') or [])}, "
            f"下一步：`{' '.join(nxt['next_action']['argv'])}`"
        )

    return "\n".join(block), suggested_methods


def _select_recommended_templates(cands: list[dict[str, Any]], *, is_light: bool) -> list[dict[str, Any]]:
    """Prefer usable `ready` templates; in full mode prioritize replay-verified candidates over unverified defaults (M3, M8, L1)."""
    if not cands:
        return []

    def _rank_key(c: dict[str, Any]) -> tuple[int, ...]:
        status_rank = 0 if c["status"] == "ready" else 1
        tier_rank = 0 if c["style_tier"] == "default" else 1
        if is_light:
            # M3: In light checkout, replay is not checked — keep evidence-dependent ranking neutral!
            return (status_rank, tier_rank, craft_tier_rank(c.get("craft_tier")), 0, c["id"])
        # L1: In full mode, replay-verified ready templates rank ahead of unverified defaults
        replay_rank = 0 if c["replay_state"] == "pass" else 1
        return (status_rank, replay_rank, tier_rank, craft_tier_rank(c.get("craft_tier")), c["id"])

    ranked = sorted(cands, key=_rank_key)
    ready_only = [c for c in ranked if c["status"] == "ready"]
    if ready_only:
        return ready_only[:3]
    # Only fall back to draft when no ready template exists at all
    draft_defaults = [c for c in ranked if c["style_tier"] == "default"]
    return draft_defaults[:3] or ranked[:2]


def build_context_pack(
    config: Config,
    *,
    project_id: str | None = None,
    scenario_id: str | None = None,
    method_ids: list[str] | None = None,
    stage: str | None = None,
    project_root: Path | None = None,
    paper_id: str | None = None,
    role: str | None = None,
    target: str | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    """Assemble a concise, focused Markdown context pack for a task or subagent."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < MIN_MAX_CHARS:
        raise WikiError(f"max_chars 必须为不小于 {MIN_MAX_CHARS} 的整数")
    explicit_methods = [m.strip() for m in (method_ids or []) if isinstance(m, str) and m.strip()]
    explicit_scenario = scenario_id.strip() if isinstance(scenario_id, str) and scenario_id.strip() else None
    clean_project_id = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    clean_paper_id = paper_id.strip() if isinstance(paper_id, str) and paper_id.strip() else None
    clean_role = role.strip().lower() if isinstance(role, str) and role.strip() else None
    clean_target = target.strip() if isinstance(target, str) and target.strip() else None

    if (clean_role or clean_target) and not clean_paper_id:
        raise WikiError("指定 --role 或 --target 时必须同时指定 --paper <paper_id>")
    if clean_role is not None and clean_role not in ("analysis", "figure"):
        raise WikiError(f"--role 仅支持 analysis 或 figure（收到: {role!r}）")
    # M2: Reject machine-specific path-like paper targets cleanly before echoing them anywhere
    if clean_target and _UNSAFE_TARGET_RE.search(clean_target):
        raise WikiError("target 参数不能包含本地文件路径，请传入步骤 step_id 或图号（如 fig01）")
    if not any((clean_project_id, explicit_scenario, explicit_methods, project_root, clean_paper_id)):
        raise WikiError("至少需指定 --project、--scenario、--method、--project-root 或 --paper 之一")

    root = config.wiki_root
    stage_query = _sanitize_text(stage.strip()) if isinstance(stage, str) and stage.strip() else None
    if stage_query:
        sm = STAGE_NUM_RE.match(stage_query)
        if sm:
            norm_digits = _normalize_decimal_digits(sm.group(1))
            if norm_digits is None or len(norm_digits) > 9:
                raise WikiError("stage 阶段编号超出允许范围（最多 9 位数字）")
    mode_profile = checkout_profile(config)
    is_light = mode_profile == "light"

    with read_session():
        # Track (method_ref, is_explicit) so missing explicit args fail fast while broken implicit refs warn cleanly.
        target_methods: list[tuple[str, bool]] = [(m, True) for m in explicit_methods]
        fallback_project_methods: list[str] = []
        target_interfaces: list[str] = []
        inferred_scenario: str | None = explicit_scenario
        scenario_is_explicit = explicit_scenario is not None
        scenario_preconditions: list[dict[str, Any]] = []
        omitted_scenario_steps: list[str] = []
        warnings: list[str] = []

        # Collect candidate sections with priority metadata for budget-aware assembly (M4)
        # Each section item: {"id": str, "priority": int, "mandatory": bool, "text": str, "meta": dict}
        candidate_sections: list[dict[str, Any]] = []
        all_matched_methods: list[str] = []
        all_matched_templates: list[str] = []
        all_matched_interfaces: list[str] = []
        total_local_lessons = 0

        # 0. Optional paper replication subagent brief (Priority 1 - explicit target)
        if clean_paper_id:
            paper_md, paper_methods = _build_paper_brief(
                config,
                clean_paper_id,
                role=clean_role,
                target=clean_target,
            )
            candidate_sections.append({
                "id": "paper",
                "priority": 1,
                "mandatory": True,
                "text": _sanitize_text(paper_md),
                "meta": {"paper": clean_paper_id},
            })
            for pm in paper_methods:
                target_methods.append((pm, False))

        # 1. Wiki project step card (Priority 2 - explicit target)
        if clean_project_id:
            proj = get_project(config, clean_project_id)
            pmeta = proj["meta"]
            if proj.get("user_block_warning"):
                warnings.append(f"{proj['path']}: {proj['user_block_warning']}")
            if not inferred_scenario and isinstance(pmeta.get("playbook"), str) and pmeta["playbook"].strip():
                raw_pb = pmeta["playbook"].strip()
                if _UNSAFE_TARGET_RE.search(raw_pb):
                    warnings.append(f"课题关联的 playbook 字段包含非法路径字符，已跳过: {_sanitize_text(raw_pb)}")
                else:
                    inferred_scenario = raw_pb
                    scenario_is_explicit = False
            block = [f"## 课题卡：`projects/{proj['id']}` · {_compact(_sanitize_text(proj['title']), 80)}"]
            if pmeta.get("summary"):
                block.append(f"- 摘要：{_compact(_sanitize_text(pmeta['summary']), 260)}")
            steps = proj.get("steps") or []
            matched_steps = [
                s for s in steps
                if _matches_stage(
                    [str(s.get("step")), s.get("title", ""), s.get("templates", ""), s.get("observation", "")],
                    stage_query,
                    step_num=s.get("step"),
                )
            ]
            shown_steps = matched_steps[:3] if stage_query else steps[-2:]
            for s in shown_steps:
                block.append(f"- **Step {s['step']} · {_sanitize_text(s['title'])}**")
                if s.get("templates"):
                    block.append(f"  - 模板/方法：{_compact(_sanitize_text(s['templates']), 160)}")
                if s.get("observation"):
                    block.append(f"  - 观察/边界：{_compact(_sanitize_text(s['observation']), 200)}")
                if s.get("next_branch"):
                    block.append(f"  - 下一步：{_compact(_sanitize_text(s['next_branch']), 140)}")
            agent_proj_body = _strip_user_block(proj["body"])
            for heading in PITFALL_HEADINGS:
                psec = _safe_section_text(agent_proj_body, heading)
                if psec:
                    pit_lines = [ln.strip() for ln in psec.splitlines() if ln.strip()][:4]
                    if pit_lines:
                        block.append("### 课题踩坑与工程避障")
                        block.extend(
                            f"- {_compact(_sanitize_text(LIST_MARKER_RE.sub('', ln)), 180)}"
                            for ln in pit_lines
                        )
                    break
            raw_pmethods = pmeta.get("methods")
            if isinstance(raw_pmethods, list):
                fallback_project_methods = [m.strip() for m in raw_pmethods if isinstance(m, str) and m.strip()][:4]
            candidate_sections.append({
                "id": "project",
                "priority": 2,
                "mandatory": True,
                "text": "\n".join(block),
                "meta": {"project": proj["id"]},
            })

        # 2. Scenario Playbook steps (Priority 2 if explicit, else 3)
        if inferred_scenario:
            spage = resolve_page_ref(root, inferred_scenario, expected_type="scenario")
            if spage is None:
                if scenario_is_explicit:
                    raise WikiError(f"场景页不存在: {_sanitize_text(inferred_scenario)}")
                warnings.append(f"课题关联的场景页不存在，已跳过: {_sanitize_text(inferred_scenario)}")
                inferred_scenario = None
            else:
                smeta, _sbody = read_page(spage)
                raw_steps = smeta.get("steps")
                steps = [s for s in raw_steps if isinstance(s, dict)] if isinstance(raw_steps, list) else []
                matched = [
                    s for s in steps
                    if _matches_stage(
                        [str(s.get("step") or ""), str(s.get("id") or ""), str(s.get("title") or ""),
                         str(s.get("when") or ""), str(s.get("method_id") or "")],
                        stage_query,
                        step_num=s.get("step"),
                    )
                ]
                chosen = (matched if stage_query else steps) if scenario_is_explicit else (matched[:4] if stage_query else steps[:3])
                heading_lines = [f"## 决策树：`scenarios/{spage.stem}` · {_compact(_sanitize_text(smeta.get('title', spage.stem)), 80)}"]
                if smeta.get("summary"):
                    heading_lines.append(f"- 摘要：{_compact(_sanitize_text(smeta['summary']), 220)}")
                if stage_query and not chosen:
                    heading_lines.append(f"- （未命中匹配阶段 `{stage_query}` 的决策树步骤）")
                step_records: list[dict[str, Any]] = []
                for st in chosen:
                    mid = str(st.get("method_id") or "").strip()
                    if mid:
                        target_methods.append((mid, False))
                    raw_in = st.get("inputs") if isinstance(st.get("inputs"), list) else []
                    raw_out = st.get("outputs") if isinstance(st.get("outputs"), list) else []
                    for iface in [*raw_in, *raw_out, st.get("interface")]:
                        if isinstance(iface, str) and iface.strip() and iface.strip() not in target_interfaces:
                            target_interfaces.append(iface.strip())
                    raw_reqs = st.get("requires") if isinstance(st.get("requires"), list) else []
                    raw_tpls = st.get("templates") if isinstance(st.get("templates"), list) else []
                    raw_nxts = st.get("next_steps") if isinstance(st.get("next_steps"), list) else (
                        st.get("next") if isinstance(st.get("next"), list) else []
                    )
                    reqs = ", ".join(_sanitize_text(str(r)) for r in raw_reqs)
                    tpls = ", ".join(_sanitize_text(str(t)) for t in raw_tpls[:5])
                    nxts = ", ".join(_sanitize_text(str(n)) for n in raw_nxts)
                    raw_pre = st.get("preconditions") if isinstance(st.get("preconditions"), list) else []
                    pre_items = [_sanitize_text(str(p)) for p in raw_pre if isinstance(p, str) and p.strip()]
                    safe_mid = _sanitize_text(mid) if mid else "-"
                    safe_st_title = _sanitize_text(str(st.get("title") or st.get("id") or ""))
                    st_lines = [f"- **Step {st.get('step', '?')} · {safe_st_title}** (`method: {safe_mid}`)"]
                    if st.get("when"):
                        st_lines.append(f"  - 触发：{_compact(_sanitize_text(st['when']), 150)}")
                    if reqs:
                        st_lines.append(f"  - 上游前提：`{reqs}`")
                    pre_entry = None
                    if pre_items:
                        st_lines.append(
                            f"  - 前置红线（Preconditions）：{'；'.join(_compact(p, 160) for p in pre_items[:4])}"
                        )
                        pre_entry = {
                            "scenario": spage.stem,
                            "step_id": str(st.get("id") or st.get("step") or ""),
                            "step_title": safe_st_title,
                            "preconditions": pre_items,
                        }
                    if tpls:
                        st_lines.append(f"  - 关联资产：`{tpls}`")
                    if nxts:
                        st_lines.append(f"  - 后续分支：`{nxts}`")
                    step_records.append({
                        "step_id": str(st.get("id") or st.get("step") or ""),
                        "precondition_entry": pre_entry,
                        "text": "\n".join(st_lines),
                    })
                if step_records:
                    candidate_sections.append({
                        "id": "scenario",
                        "priority": 2 if scenario_is_explicit else 3,
                        "mandatory": scenario_is_explicit,
                        "heading": "\n".join(heading_lines),
                        "records": step_records,
                        "meta": {"scenario": spage.stem},
                    })
                else:
                    candidate_sections.append({
                        "id": "scenario",
                        "priority": 2 if scenario_is_explicit else 3,
                        "mandatory": scenario_is_explicit,
                        "text": "\n".join(heading_lines),
                        "meta": {"scenario": spage.stem},
                    })

        # L3: Only fall back to project-wide methods when NO stage filter was requested!
        if not target_methods and fallback_project_methods and not stage_query:
            target_methods.extend((m, False) for m in fallback_project_methods)

        # Index templates by primary_method for default recommendation (M3, M8)
        default_templates_by_method: dict[str, list[dict[str, Any]]] = {}
        for path, meta in readable_pages(root):
            if meta.get("type") != "template" or meta.get("status") == "archived":
                continue
            raw_pm = str(meta.get("primary_method") or "").strip()
            if not raw_pm:
                continue
            resolved_pm = resolve_page_ref(root, raw_pm, expected_type="method")
            canonical_pm = resolved_pm.stem if resolved_pm is not None else raw_pm
            replay_state = "not_checked" if is_light else ("pass" if replay_available(path.with_suffix("")) else "not_replayed")
            default_templates_by_method.setdefault(canonical_pm, []).append({
                "id": str(meta.get("id") or path.stem),
                "title": str(meta.get("title") or path.stem),
                "status": str(meta.get("status") or "draft"),
                "style_tier": str(meta.get("style_tier") or "default"),
                "journal_style": str(meta.get("journal_style") or ""),
                "craft_tier": str(meta.get("craft_tier") or "standard"),
                "chart_types": meta.get("chart_types") if isinstance(meta.get("chart_types"), list) else [],
                "replay_state": replay_state,
            })

        # 3. Focused Method Digests (Priority 1 when explicit --method, Priority 3 when implicit!) (M3, M4, M8)
        resolved_methods: list[tuple[Path, str, bool]] = []
        seen_method_stems: set[str] = set()
        for raw_mid, is_explicit in target_methods:
            mpage = resolve_page_ref(root, raw_mid, expected_type="method")
            if mpage is None:
                if is_explicit:
                    raise WikiError(f"分析方法不存在: {_sanitize_text(raw_mid)}")
                warnings.append(f"关联的分析方法不存在，已跳过: {_sanitize_text(raw_mid)}")
                continue
            if mpage.stem in seen_method_stems:
                continue
            seen_method_stems.add(mpage.stem)
            resolved_methods.append((mpage, mpage.stem, is_explicit))

        # M5: Track ALL resolved method IDs BEFORE applying the per-section 6-item cap so omitted.methods is exact!
        all_matched_methods = [canonical_id for _, canonical_id, _ in resolved_methods]
        method_records: list[dict[str, Any]] = []
        for mpage, canonical_id, is_explicit in resolved_methods[:6]:
            mmeta, mbody = read_page(mpage)
            # R9-M4: Always run fail-closed author block stripping on method body and record malformed-marker diagnostics!
            agent_mbody, m_user_warn = strip_author_block_safe(mbody)
            if m_user_warn:
                warnings.append(f"methods/{canonical_id}.md: {m_user_warn}")
            raw_in = mmeta.get("inputs") if isinstance(mmeta.get("inputs"), list) else []
            raw_out = mmeta.get("outputs") if isinstance(mmeta.get("outputs"), list) else []
            for iface in [*raw_in, *raw_out]:
                if isinstance(iface, str) and iface.strip() and iface.strip() not in target_interfaces:
                    target_interfaces.append(iface.strip())

            status_map: dict[str, str] = {}
            if not is_light:
                impl_statuses = implementation_status(mpage, mmeta)
                status_map = {item["id"]: item["state"] for item in impl_statuses}
            impl_summaries = []
            raw_impls = mmeta.get("implementations") if isinstance(mmeta.get("implementations"), list) else []
            for impl in raw_impls[:4]:
                if not isinstance(impl, dict):
                    continue
                iid = _sanitize_text(str(impl.get("id") or ""))
                tier = f"/{_sanitize_text(str(impl['impl_tier']))}" if impl.get("impl_tier") else ""
                mod = f",{_sanitize_text(str(impl['modality']))}" if impl.get("modality") else ""
                state_label = "未核查(light)" if is_light else status_map.get(str(impl.get("id") or ""), "not_run")
                impl_summaries.append(f"`{iid}`[{state_label}{tier}{mod}]")

            # M5: Compact canonical ref FIRST + capped title so even at max_chars=400 `methods/<id>` is never clipped off!
            rec_lines = [
                f"### `methods/{canonical_id}` · {_compact(_sanitize_text(mmeta.get('title', canonical_id)), 80)} (`{mmeta.get('status')}`)"
            ]
            if mmeta.get("summary"):
                rec_lines.append(f"- 摘要：{_compact(_sanitize_text(mmeta['summary']), 180)}")
            for sec_name in ("适用", "不适用"):
                txt = _safe_section_text(agent_mbody, sec_name)
                if txt:
                    rec_lines.append(f"- {sec_name}：{_compact(_sanitize_text(txt), 160)}")
            if impl_summaries:
                rec_lines.append(f"- 实现分支：{', '.join(impl_summaries)}")

            cands = default_templates_by_method.get(canonical_id) or []
            shown_tpls = _select_recommended_templates(cands, is_light=is_light)
            rec_tpl_ids: list[str] = []
            if shown_tpls:
                tpl_bits = []
                for t in shown_tpls:
                    rec_tpl_ids.append(t["id"])
                    if t["id"] not in all_matched_templates:
                        all_matched_templates.append(t["id"])
                    style_tag = f"·{_sanitize_text(t['journal_style'])}" if t["journal_style"] else ""
                    if t["replay_state"] == "not_checked":
                        ver_tag = "未核查(light)"
                    elif t["replay_state"] == "pass":
                        ver_tag = "回放通过"
                    else:
                        ver_tag = "未回放"
                    tpl_bits.append(f"`{t['id']}`({_sanitize_text(t['title'])}{style_tag},{t['status']},{ver_tag})")
                variant_count = max(0, len(cands) - len(shown_tpls))
                extra = f"（另有 {variant_count} 套可选变体画风）" if variant_count else ""
                rec_lines.append(f"- 主推模板：{', '.join(tpl_bits)}{extra}")

            method_records.append({
                "method_id": canonical_id,
                "is_explicit": is_explicit,
                "templates": rec_tpl_ids,
                "text": "\n".join(rec_lines),
            })

        if method_records:
            has_explicit_m = any(r["is_explicit"] for r in method_records)
            candidate_sections.append({
                "id": "methods",
                "priority": 1 if has_explicit_m else 3,
                "mandatory": has_explicit_m,
                "heading": "## 聚焦分析方法与推荐默认模板",
                "records": method_records,
                "meta": {},
            })

        # 4. Local project state (summary + accepted lessons) — Priority 2 if ONLY selector, else Priority 4 so explicit targets ALWAYS fit first (M4)!
        local_only = not any((clean_project_id, explicit_scenario, explicit_methods, clean_paper_id))
        if project_root is not None:
            local = _load_local_state(Path(project_root))
            total_local_lessons = len(local["accepted_lessons"])
            local_records: list[dict[str, Any]] = []
            if local["summary"]:
                local_records.append({"kind": "summary", "text": _compact(local["summary"], 600)})
            if local["accepted_lessons"]:
                local_records.append({"kind": "lessons_hdr", "text": "### 已确认经验（accepted lessons）"})
                for lesson in local["accepted_lessons"][:6]:
                    local_records.append({
                        "kind": "lesson",
                        "text": (
                            f"- **{lesson['id']}**: {_compact(lesson['claim'], 160)} "
                            f"（适用：{_compact(lesson['applies_to'], 80)}"
                            + (f"；关联：`{lesson['link']}`" if lesson["link"] else "")
                            + "）"
                        ),
                    })
            for warn in local["warnings"]:
                local_records.append({"kind": "warning", "text": f"- [提示] {warn}"})
            candidate_sections.append({
                "id": "local_project",
                "priority": 2 if local_only else 4,
                "mandatory": local_only,
                "heading": "## 本地课题现场（_project）",
                "records": local_records,
                "meta": {"total_local_lessons": total_local_lessons},
            })

        # 5. Interface column contracts (Priority 5) — track ALL resolved interfaces before 4-item cap (M5)
        iface_records: list[dict[str, Any]] = []
        seen_ifaces: set[str] = set()
        for slug in target_interfaces:
            ipage = resolve_page_ref(root, slug, expected_type="interface")
            if ipage is None or ipage.stem in seen_ifaces:
                continue
            try:
                definition = load_interface(root, ipage.stem)
            except WikiError:
                continue
            seen_ifaces.add(ipage.stem)
            all_matched_interfaces.append(ipage.stem)
            if len(iface_records) >= 4:
                continue
            cols = definition.get("columns") or {}
            req_cols = [k for k, v in cols.items() if isinstance(v, dict) and v.get("required", True)]
            opt_cols = [k for k, v in cols.items() if isinstance(v, dict) and not v.get("required", True)]
            iface_records.append({
                "interface_id": ipage.stem,
                "text": (
                    f"- **`interfaces/{ipage.stem}`**（{_compact(_sanitize_text(definition.get('title', ipage.stem)), 60)}）："
                    f"必需列 `[{', '.join(req_cols[:8])}]`"
                    + (f"，可选列 `[{', '.join(opt_cols[:5])}]`" if opt_cols else "")
                ),
            })
        if iface_records:
            candidate_sections.append({
                "id": "interfaces",
                "priority": 5,
                "mandatory": False,
                "heading": "## 关联数据接口契约",
                "records": iface_records,
                "meta": {},
            })

        if warnings:
            candidate_sections.append({
                "id": "warnings",
                "priority": 6,
                "mandatory": False,
                "text": "## 提示与跳过项\n" + "\n".join(f"- {_sanitize_text(w)}" for w in warnings),
                "meta": {},
            })

        # Build compact, budget-capped header so long selector lists NEVER starve explicit targets at max_chars=400 (M6)
        header_parts = ["# Research Wiki 聚焦记忆包（Focused Context Pack）"]
        scope_bits = []
        if clean_paper_id:
            scope_bits.append(f"paper=`{_compact(clean_paper_id, 24)}`" + (f"({clean_role})" if clean_role else ""))
        if clean_target:
            scope_bits.append(f"target=`{_compact(_sanitize_text(clean_target), 24)}`")
        if clean_project_id:
            scope_bits.append(f"project=`{_compact(clean_project_id, 24)}`")
        if inferred_scenario:
            scope_bits.append(f"scenario=`{_compact(inferred_scenario, 24)}`")
        if explicit_methods:
            if len(explicit_methods) == 1:
                scope_bits.append(f"methods=`{_compact(explicit_methods[0], 28)}`")
            else:
                scope_bits.append(f"methods=`{_compact(explicit_methods[0], 20)}`+{len(explicit_methods) - 1}项")
        if stage_query:
            scope_bits.append(f"stage=`{_compact(stage_query, 20)}`")
        profile_note = " | light模式(未核查资产收据)" if is_light else ""
        scope_str = " · ".join(scope_bits) if scope_bits else "本地课题现场"
        max_header_chars = min(200, max(110, max_chars // 3))
        meta_line = f"> 范围：{scope_str} | 预算上限：{max_chars} 字符{profile_note} | 只读摘要"
        if len(header_parts[0]) + 1 + len(meta_line) > max_header_chars:
            short_title = "# Research Wiki 记忆包"
            header_parts = [short_title]
            avail_scope = max(12, max_header_chars - len(short_title) - len(f"\n> 范围： | 上限：{max_chars}{profile_note}"))
            meta_line = f"> 范围：{_compact(scope_str, avail_scope)} | 上限：{max_chars}{profile_note}"
        header_parts.append(meta_line)
        header_text = "\n".join(header_parts)

        # Priority-ordered, boundary-aware budget assembly (M4)
        footer = f"\n\n> [已按 max_chars={max_chars} 预算截断；完整内容请用 rwiki show <id> 按需读取]\n"
        # Stable sort by priority so explicit requested targets ALWAYS enter Markdown before supporting context
        ordered = sorted(enumerate(candidate_sections), key=lambda pair: (pair[1]["priority"], pair[0]))

        # First try assembling the full untruncated pack to check if everything already fits cleanly
        full_blocks: list[str] = [header_text]
        for _, sec in ordered:
            if "records" in sec:
                if sec["records"]:
                    full_blocks.append(sec["heading"] + "\n" + "\n".join(r["text"] for r in sec["records"]))
            else:
                full_blocks.append(sec["text"])
        full_markdown = _sanitize_text("\n\n".join(full_blocks).strip() + "\n")

        included: dict[str, Any] = {
            "project": None,
            "scenario": None,
            "paper": None,
            "methods": [],
            "templates": [],
            "interfaces": [],
            "local_lessons_count": 0,
        }
        omitted_sections: list[str] = []
        visible_local_lessons = 0
        truncated = False

        if len(full_markdown) <= max_chars:
            markdown = full_markdown
            for _, sec in ordered:
                sid = sec["id"]
                if sid == "paper":
                    included["paper"] = sec["meta"]["paper"]
                elif sid == "project":
                    included["project"] = sec["meta"]["project"]
                elif sid == "scenario":
                    included["scenario"] = sec["meta"]["scenario"]
                    for rec in sec.get("records") or []:
                        if rec.get("precondition_entry"):
                            scenario_preconditions.append(rec["precondition_entry"])
                elif sid == "methods":
                    for rec in sec["records"]:
                        included["methods"].append(rec["method_id"])
                        included["templates"].extend(rec["templates"])
                elif sid == "interfaces":
                    for rec in sec["records"]:
                        included["interfaces"].append(rec["interface_id"])
                elif sid == "local_project":
                    visible_local_lessons = sum(1 for r in sec["records"] if r["kind"] == "lesson")
        else:
            truncated = True
            budget = max(0, max_chars - len(footer))
            parts: list[str] = [header_text]
            used = len(header_text)

            def _rem() -> int:
                return max(0, budget - used)

            for _, sec in ordered:
                sid = sec["id"]
                sep_len = 2  # "\n\n"
                if "records" in sec:
                    heading = sec["heading"]
                    recs = sec["records"]
                    if not recs:
                        continue
                    needed_hdr = sep_len + len(heading)
                    if _rem() < needed_hdr + 20:
                        if sec["mandatory"] and _rem() > sep_len + len(heading) + 8:
                            # Fit partial mandatory first record so explicit requested target is ALWAYS visible!
                            first_rec = recs[0]
                            extra_note = ""
                            if sid == "scenario" and len(recs) > 1:
                                short_note = f"- （省略其余 {len(recs) - 1} 步）"
                                if _rem() - needed_hdr - 1 - (1 + len(short_note)) >= 12:
                                    extra_note = short_note
                            avail = _rem() - needed_hdr - 1 - ((1 + len(extra_note)) if extra_note else 0)
                            snippet = first_rec["text"][:avail].rstrip()
                            if snippet:
                                block_str = heading + "\n" + snippet + (("\n" + extra_note) if extra_note else "")
                                parts.append(block_str)
                                used += sep_len + len(block_str)
                                if sid == "methods":
                                    included["methods"].append(first_rec["method_id"])
                                    for tid in first_rec["templates"]:
                                        if tid in snippet:
                                            included["templates"].append(tid)
                                elif sid == "scenario":
                                    included["scenario"] = sec["meta"]["scenario"]
                                    omitted_scenario_steps = [r["step_id"] for r in recs[1:]]
                                    if first_rec.get("precondition_entry") and "前置红线" in snippet:
                                        scenario_preconditions.append(first_rec["precondition_entry"])
                                elif sid == "local_project" and first_rec["kind"] == "lesson":
                                    visible_local_lessons += 1
                                continue
                        if sid == "scenario":
                            omitted_scenario_steps = [r["step_id"] for r in recs]
                        omitted_sections.append(sid)
                        continue

                    sec_lines = [heading]
                    sec_used = needed_hdr
                    added_any = False
                    kept_scenario_recs: list[dict[str, Any]] = []
                    for r_idx, rec in enumerate(recs):
                        r_text = rec["text"]
                        add_len = 1 + len(r_text)
                        if sec_used + add_len <= _rem():
                            sec_lines.append(r_text)
                            sec_used += add_len
                            added_any = True
                            if sid == "methods":
                                included["methods"].append(rec["method_id"])
                                included["templates"].extend(rec["templates"])
                            elif sid == "interfaces":
                                included["interfaces"].append(rec["interface_id"])
                            elif sid == "scenario":
                                included["scenario"] = sec["meta"]["scenario"]
                                kept_scenario_recs.append(rec)
                                if rec.get("precondition_entry"):
                                    scenario_preconditions.append(rec["precondition_entry"])
                            elif sid == "local_project" and rec["kind"] == "lesson":
                                visible_local_lessons += 1
                        else:
                            # If nothing in a mandatory section fit yet (e.g. a long single record at max_chars=400),
                            # fit a clean line-truncated prefix of the first record so the target is visible!
                            if not added_any and sec["mandatory"]:
                                avail = _rem() - sec_used - 1
                                if avail >= 24:
                                    snippet = r_text[:avail].rstrip()
                                    if snippet:
                                        sec_lines.append(snippet)
                                        sec_used += 1 + len(snippet)
                                        added_any = True
                                        if sid == "methods":
                                            included["methods"].append(rec["method_id"])
                                            for tid in rec["templates"]:
                                                if tid in snippet:
                                                    included["templates"].append(tid)
                                        elif sid == "scenario":
                                            included["scenario"] = sec["meta"]["scenario"]
                                            kept_scenario_recs.append(rec)
                                            if rec.get("precondition_entry") and "前置红线" in snippet:
                                                scenario_preconditions.append(rec["precondition_entry"])
                                        elif sid == "local_project" and rec["kind"] == "lesson":
                                            visible_local_lessons += 1
                            break
                    # When a scenario section had to omit steps due to budget, reserve room for an explicit omission notice
                    if sid == "scenario" and added_any and len(kept_scenario_recs) < len(recs):
                        sc_slug = sec["meta"]["scenario"]
                        omitted_steps = len(recs) - len(kept_scenario_recs)
                        note = f"- （因字符预算受限，省略其余 {omitted_steps} 步；完整见 rwiki show {sc_slug}）"
                        while sec_used + 1 + len(note) > _rem() and len(kept_scenario_recs) > 1:
                            dropped = kept_scenario_recs.pop()
                            popped_line = sec_lines.pop()
                            sec_used -= 1 + len(popped_line)
                            if dropped.get("precondition_entry") and dropped["precondition_entry"] in scenario_preconditions:
                                scenario_preconditions.remove(dropped["precondition_entry"])
                            omitted_steps = len(recs) - len(kept_scenario_recs)
                            note = f"- （因字符预算受限，省略其余 {omitted_steps} 步；完整见 rwiki show {sc_slug}）"
                        if sec_used + 1 + len(note) > _rem() and len(kept_scenario_recs) == 1:
                            avail_step = _rem() - needed_hdr - 1 - (1 + len(note))
                            if avail_step < 16:
                                note = f"- （省略其余 {omitted_steps} 步）"
                                avail_step = _rem() - needed_hdr - 1 - (1 + len(note))
                            if avail_step >= 12:
                                raw_first = sec_lines[-1]
                                kept_lns: list[str] = []
                                cur_l = 0
                                for ln in raw_first.splitlines():
                                    add_l = len(ln) + (1 if kept_lns else 0)
                                    if cur_l + add_l <= avail_step:
                                        kept_lns.append(ln)
                                        cur_l += add_l
                                    else:
                                        break
                                trimmed = "\n".join(kept_lns).rstrip() if kept_lns else raw_first[:avail_step].rstrip()
                                sec_used -= 1 + len(sec_lines[-1])
                                sec_lines[-1] = trimmed
                                sec_used += 1 + len(trimmed)
                                first_entry = kept_scenario_recs[0].get("precondition_entry")
                                if first_entry and "前置红线" not in trimmed and first_entry in scenario_preconditions:
                                    scenario_preconditions.remove(first_entry)
                        if sec_used + 1 + len(note) <= _rem():
                            sec_lines.append(note)
                            sec_used += 1 + len(note)
                        omitted_scenario_steps = [r["step_id"] for r in recs[len(kept_scenario_recs):]]
                    elif sid == "scenario" and not added_any:
                        omitted_scenario_steps = [r["step_id"] for r in recs]
                    # Drop orphan lessons heading if zero lessons fit
                    if sid == "local_project" and sec_lines and sec_lines[-1] == "### 已确认经验（accepted lessons）":
                        sec_lines.pop()
                        added_any = len(sec_lines) > 1
                    if added_any:
                        block_str = "\n".join(sec_lines)
                        parts.append(block_str)
                        used += sep_len + len(block_str)
                    else:
                        omitted_sections.append(sid)
                else:
                    text = sec["text"]
                    if sep_len + len(text) <= _rem():
                        parts.append(text)
                        used += sep_len + len(text)
                        if sid == "paper":
                            included["paper"] = sec["meta"]["paper"]
                        elif sid == "project":
                            included["project"] = sec["meta"]["project"]
                        elif sid == "scenario":
                            included["scenario"] = sec["meta"]["scenario"]
                    elif sec["mandatory"] and _rem() >= sep_len + 32:
                        avail = _rem() - sep_len
                        # Fit complete lines first, else prefix
                        kept_lines: list[str] = []
                        cur_len = 0
                        for ln in text.splitlines():
                            add = len(ln) + (1 if kept_lines else 0)
                            if cur_len + add <= avail:
                                kept_lines.append(ln)
                                cur_len += add
                            else:
                                break
                        snippet = "\n".join(kept_lines).rstrip() if kept_lines else text[:avail].rstrip()
                        if snippet:
                            parts.append(snippet)
                            used += sep_len + len(snippet)
                            if sid == "paper":
                                included["paper"] = sec["meta"]["paper"]
                            elif sid == "project":
                                included["project"] = sec["meta"]["project"]
                            elif sid == "scenario":
                                included["scenario"] = sec["meta"]["scenario"]
                        else:
                            omitted_sections.append(sid)
                    else:
                        omitted_sections.append(sid)

            assembled = _sanitize_text("\n\n".join(parts).rstrip())
            if len(assembled) > budget:
                assembled = assembled[:budget].rstrip()
            markdown = assembled + footer
            if len(markdown) > max_chars:
                markdown = markdown[:max_chars]

        # M5: Verify `included` strictly reflects canonical tokens actually rendered in final body (excluding header)!
        body_md = markdown[len(header_text):] if markdown.startswith(header_text) else markdown
        included["methods"] = [
            m for m in list(dict.fromkeys(included["methods"])) if f"methods/{m}" in body_md
        ]
        included["templates"] = sorted(
            t for t in set(included["templates"]) if f"`{t}`" in body_md
        )
        included["interfaces"] = sorted(
            i for i in set(included["interfaces"]) if f"interfaces/{i}" in body_md
        )
        if included["project"] and f"projects/{included['project']}" not in body_md:
            included["project"] = None
        if included["scenario"] and f"scenarios/{included['scenario']}" not in body_md:
            included["scenario"] = None
            scenario_preconditions = []
        if included["paper"] and f"papers/{included['paper']}" not in body_md:
            included["paper"] = None
        included["local_lessons_count"] = visible_local_lessons

        omitted_methods = [m for m in all_matched_methods if m not in included["methods"]]
        omitted_templates = sorted(set(all_matched_templates) - set(included["templates"]))
        omitted_interfaces = sorted(set(all_matched_interfaces) - set(included["interfaces"]))
        omitted_local_lessons = max(0, total_local_lessons - visible_local_lessons)
        if omitted_methods or omitted_templates or omitted_interfaces or omitted_local_lessons > 0 or omitted_scenario_steps or omitted_sections:
            truncated = True

        clean_warnings = [_sanitize_text(w) for w in warnings]
        return {
            "checkout_profile": mode_profile,
            "asset_checks_skipped": is_light,
            "selectors": {
                "project": _sanitize_text(clean_project_id) if clean_project_id else None,
                "scenario": _sanitize_text(inferred_scenario) if inferred_scenario else None,
                "paper": _sanitize_text(clean_paper_id) if clean_paper_id else None,
                "role": clean_role,
                "target": _sanitize_text(clean_target) if clean_target else None,
                "methods": [_sanitize_text(m) for m in explicit_methods],
                "stage": stage_query,
                # Redact to basename only so local absolute paths never leak into logs or Wiki artifacts.
                "project_root": (Path(project_root).name or "project") if project_root else None,
            },
            "max_chars": max_chars,
            "char_count": len(markdown),
            "truncated": truncated,
            "warnings": clean_warnings,
            "included": included,
            "scenario_preconditions": scenario_preconditions,
            "omitted_scenario_steps": omitted_scenario_steps,
            "omitted_scenario_step_count": len(omitted_scenario_steps),
            "omitted": {
                "methods": omitted_methods,
                "templates": omitted_templates,
                "interfaces": omitted_interfaces,
                "local_lessons_count": omitted_local_lessons,
                "scenario_steps": omitted_scenario_steps,
                "scenario_step_count": len(omitted_scenario_steps),
                "sections": omitted_sections,
            },
            "markdown": markdown,
        }
