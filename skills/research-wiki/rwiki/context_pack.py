"""Focused, token-budgeted context pack assembly (`rwiki pack`) for subagents."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .aliases import resolve_page_ref
from .catalog import readable_pages
from .config import Config
from .errors import WikiError
from .interfaces import load_interface
from .method_implementations import implementation_status
from .pages import block_error, read_page, section_text
from .project_tracker import get_project
from .read_cache import read_session
from .verification import replay_available

DEFAULT_MAX_CHARS = 4000
MIN_MAX_CHARS = 400
PITFALL_HEADINGS = ("踩坑与工程避障记录", "踩坑与避障", "排坑记录", "工程避障记录")
STAGE_NUM_RE = re.compile(r"^(?:stage|step)\s*(\d+)$", re.I)
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")


def _safe_section_text(body: str, heading: str) -> str:
    if block_error(body, "user") is None:
        try:
            return section_text(body, heading)
        except WikiError:
            return ""
    match = re.search(rf"^## {re.escape(heading)}[ \t]*\r?\n(.*?)(?=^## |<!-- user:|\Z)", body, re.M | re.S)
    return match.group(1).strip() if match else ""


def _compact(text: str, limit: int = 240) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def _matches_stage(item_texts: list[str], stage: str | None, *, step_num: Any = None) -> bool:
    if not stage or not stage.strip():
        return True
    needle = stage.strip().lower()
    hay = " ".join(str(t or "") for t in item_texts).lower()
    num_match = STAGE_NUM_RE.match(needle)
    if num_match:
        target_num = int(num_match.group(1))
        if step_num is not None:
            try:
                if int(step_num) == target_num:
                    return True
            except (TypeError, ValueError):
                pass
        return bool(re.search(rf"\b(?:stage|step)\s*{target_num}\b", hay))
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
    out: dict[str, Any] = {"summary": "", "accepted_lessons": [], "warnings": []}

    summary_path = state_dir / "summary.md"
    if summary_path.exists():
        if not _is_within_root(summary_path, proot) or not summary_path.is_file():
            out["warnings"].append("summary.md 指向课题目录外或非法链接，已跳过读取")
        else:
            try:
                out["summary"] = summary_path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as exc:
                out["warnings"].append(f"读取 summary.md 失败: {_safe_err_reason(exc)}")

    pjson = state_dir / "project.json"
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
                        if isinstance(item, dict) and str(item.get("state") or item.get("status") or "") == "accepted":
                            out["accepted_lessons"].append({
                                "id": str(item.get("id") or ""),
                                "claim": str(item.get("claim") or ""),
                                "applies_to": str(item.get("applies_to") or ""),
                                "link": str(item.get("link") or ""),
                            })
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                out["warnings"].append(f"读取 project.json 失败: {_safe_err_reason(exc)}")
    elif not summary_path.exists():
        out["warnings"].append("未找到 wiki-use/_project/ 状态目录")
    return out


def build_context_pack(
    config: Config,
    *,
    project_id: str | None = None,
    scenario_id: str | None = None,
    method_ids: list[str] | None = None,
    stage: str | None = None,
    project_root: Path | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any]:
    """Assemble a concise, focused Markdown context pack for a task or subagent."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < MIN_MAX_CHARS:
        raise WikiError(f"max_chars 必须为不小于 {MIN_MAX_CHARS} 的整数")
    explicit_methods = [m.strip() for m in (method_ids or []) if isinstance(m, str) and m.strip()]
    explicit_scenario = scenario_id.strip() if isinstance(scenario_id, str) and scenario_id.strip() else None
    clean_project_id = project_id.strip() if isinstance(project_id, str) and project_id.strip() else None
    if not any((clean_project_id, explicit_scenario, explicit_methods, project_root)):
        raise WikiError("至少需指定 --project、--scenario、--method 或 --project-root 之一")

    root = config.wiki_root
    stage_query = stage.strip() if isinstance(stage, str) and stage.strip() else None

    with read_session():
        sections: list[str] = []
        included: dict[str, Any] = {
            "project": None,
            "scenario": None,
            "methods": [],
            "templates": [],
            "interfaces": [],
            "local_lessons_count": 0,
        }

        # Track (method_ref, is_explicit) so missing explicit args fail fast while broken implicit refs warn cleanly.
        target_methods: list[tuple[str, bool]] = [(m, True) for m in explicit_methods]
        fallback_project_methods: list[str] = []
        target_interfaces: list[str] = []
        inferred_scenario: str | None = explicit_scenario
        scenario_is_explicit = explicit_scenario is not None
        warnings: list[str] = []

        header_parts = ["# Research Wiki 聚焦记忆包（Focused Context Pack）"]
        scope_bits = []
        if clean_project_id:
            scope_bits.append(f"project=`{clean_project_id}`")
        if inferred_scenario:
            scope_bits.append(f"scenario=`{inferred_scenario}`")
        if explicit_methods:
            scope_bits.append("methods=" + ",".join(f"`{m}`" for m in explicit_methods))
        if stage_query:
            scope_bits.append(f"stage=`{stage_query}`")
        header_parts.append(f"> 范围：{' · '.join(scope_bits) if scope_bits else '本地课题现场'} | 预算上限：{max_chars} 字符 | 只读摘要")
        sections.append("\n".join(header_parts))

        # 1. Local project state (summary + accepted lessons)
        if project_root is not None:
            local = _load_local_state(Path(project_root))
            block = ["## 本地课题现场（_project）"]
            if local["summary"]:
                block.append(_compact(local["summary"], 600))
            if local["accepted_lessons"]:
                included["local_lessons_count"] = len(local["accepted_lessons"])
                block.append("### 已确认经验（accepted lessons）")
                for lesson in local["accepted_lessons"][:6]:
                    block.append(
                        f"- **{lesson['id']}**: {_compact(lesson['claim'], 160)} "
                        f"（适用：{_compact(lesson['applies_to'], 80)}"
                        + (f"；关联：`{lesson['link']}`" if lesson["link"] else "")
                        + "）"
                    )
            for warn in local["warnings"]:
                block.append(f"- [提示] {warn}")
            sections.append("\n".join(block))

        # 2. Wiki project step card
        if clean_project_id:
            proj = get_project(config, clean_project_id)
            included["project"] = proj["id"]
            pmeta = proj["meta"]
            if not inferred_scenario and isinstance(pmeta.get("playbook"), str) and pmeta["playbook"].strip():
                inferred_scenario = pmeta["playbook"].strip()
                scenario_is_explicit = False
            block = [f"## 课题卡：{proj['title']} (`projects/{proj['id']}`)"]
            if pmeta.get("summary"):
                block.append(f"- 摘要：{_compact(pmeta['summary'], 260)}")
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
                block.append(f"- **Step {s['step']} · {s['title']}**")
                if s.get("templates"):
                    block.append(f"  - 模板/方法：{_compact(s['templates'], 160)}")
                if s.get("observation"):
                    block.append(f"  - 观察/边界：{_compact(s['observation'], 200)}")
                if s.get("next_branch"):
                    block.append(f"  - 下一步：{_compact(s['next_branch'], 140)}")
            for heading in PITFALL_HEADINGS:
                psec = _safe_section_text(proj["body"], heading)
                if psec:
                    pit_lines = [ln.strip() for ln in psec.splitlines() if ln.strip()][:4]
                    if pit_lines:
                        block.append("### 课题踩坑与工程避障")
                        block.extend(f"- {_compact(LIST_MARKER_RE.sub('', ln), 180)}" for ln in pit_lines)
                    break
            raw_pmethods = pmeta.get("methods")
            if isinstance(raw_pmethods, list):
                fallback_project_methods = [m.strip() for m in raw_pmethods if isinstance(m, str) and m.strip()][:4]
            sections.append("\n".join(block))

        # 3. Scenario Playbook steps
        if inferred_scenario:
            spage = resolve_page_ref(root, inferred_scenario, expected_type="scenario")
            if spage is None:
                if scenario_is_explicit:
                    raise WikiError(f"场景页不存在: {inferred_scenario}")
                warnings.append(f"课题关联的场景页不存在，已跳过: {inferred_scenario}")
            else:
                smeta, _sbody = read_page(spage)
                included["scenario"] = spage.stem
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
                chosen = matched[:4] if stage_query else steps[:3]
                block = [f"## 决策树：{smeta.get('title', spage.stem)} (`scenarios/{spage.stem}`)"]
                if smeta.get("summary"):
                    block.append(f"- 摘要：{_compact(smeta['summary'], 220)}")
                if stage_query and not chosen:
                    block.append(f"- （未命中匹配阶段 `{stage_query}` 的决策树步骤）")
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
                    reqs = ", ".join(str(r) for r in raw_reqs)
                    tpls = ", ".join(str(t) for t in raw_tpls[:5])
                    nxts = ", ".join(str(n) for n in raw_nxts)
                    block.append(f"- **Step {st.get('step', '?')} · {st.get('title') or st.get('id')}** (`method: {mid or '-'}`)")
                    if st.get("when"):
                        block.append(f"  - 触发：{_compact(st['when'], 150)}")
                    if reqs:
                        block.append(f"  - 上游前提：`{reqs}`")
                    if tpls:
                        block.append(f"  - 关联资产：`{tpls}`")
                    if nxts:
                        block.append(f"  - 后续分支：`{nxts}`")
                sections.append("\n".join(block))

        # Fall back to project methods if neither explicit methods nor playbook steps yielded methods.
        if not target_methods and fallback_project_methods:
            target_methods.extend((m, False) for m in fallback_project_methods)

        # Index templates by primary_method for default recommendation
        default_templates_by_method: dict[str, list[dict[str, Any]]] = {}
        for path, meta in readable_pages(root):
            if meta.get("type") != "template" or meta.get("status") == "archived":
                continue
            raw_pm = str(meta.get("primary_method") or "").strip()
            if not raw_pm:
                continue
            resolved_pm = resolve_page_ref(root, raw_pm, expected_type="method")
            canonical_pm = resolved_pm.stem if resolved_pm is not None else raw_pm
            default_templates_by_method.setdefault(canonical_pm, []).append({
                "id": str(meta.get("id") or path.stem),
                "title": str(meta.get("title") or path.stem),
                "status": str(meta.get("status") or ""),
                "style_tier": str(meta.get("style_tier") or "default"),
                "journal_style": str(meta.get("journal_style") or ""),
                "chart_types": meta.get("chart_types") if isinstance(meta.get("chart_types"), list) else [],
                "replay_ok": replay_available(path.with_suffix("")),
            })

        # 4. Focused Method Digests (canonical deduplication by resolved stem)
        resolved_methods: list[tuple[Path, str]] = []
        seen_method_stems: set[str] = set()
        for raw_mid, is_explicit in target_methods:
            mpage = resolve_page_ref(root, raw_mid, expected_type="method")
            if mpage is None:
                if is_explicit:
                    raise WikiError(f"分析方法不存在: {raw_mid}")
                warnings.append(f"关联的分析方法不存在，已跳过: {raw_mid}")
                continue
            if mpage.stem in seen_method_stems:
                continue
            seen_method_stems.add(mpage.stem)
            resolved_methods.append((mpage, mpage.stem))

        if resolved_methods:
            mblock = ["## 聚焦分析方法与推荐默认模板"]
            for mpage, canonical_id in resolved_methods[:6]:
                mmeta, mbody = read_page(mpage)
                included["methods"].append(canonical_id)
                raw_in = mmeta.get("inputs") if isinstance(mmeta.get("inputs"), list) else []
                raw_out = mmeta.get("outputs") if isinstance(mmeta.get("outputs"), list) else []
                for iface in [*raw_in, *raw_out]:
                    if isinstance(iface, str) and iface.strip() and iface.strip() not in target_interfaces:
                        target_interfaces.append(iface.strip())

                impl_statuses = implementation_status(mpage, mmeta)
                status_map = {item["id"]: item["state"] for item in impl_statuses}
                impl_summaries = []
                raw_impls = mmeta.get("implementations") if isinstance(mmeta.get("implementations"), list) else []
                for impl in raw_impls[:4]:
                    if not isinstance(impl, dict):
                        continue
                    iid = str(impl.get("id") or "")
                    tier = f"/{impl['impl_tier']}" if impl.get("impl_tier") else ""
                    mod = f",{impl['modality']}" if impl.get("modality") else ""
                    impl_summaries.append(f"`{iid}`[{status_map.get(iid, 'not_run')}{tier}{mod}]")

                mblock.append(f"### {mmeta.get('title', canonical_id)} (`methods/{canonical_id}`, `{mmeta.get('status')}`)")
                if mmeta.get("summary"):
                    mblock.append(f"- 摘要：{_compact(mmeta['summary'], 180)}")
                for sec_name in ("适用", "不适用"):
                    txt = _safe_section_text(mbody, sec_name)
                    if txt:
                        mblock.append(f"- {sec_name}：{_compact(txt, 160)}")
                if impl_summaries:
                    mblock.append(f"- 实现分支：{', '.join(impl_summaries)}")

                cands = default_templates_by_method.get(canonical_id) or []
                cands_sorted = sorted(
                    cands,
                    key=lambda c: (
                        0 if c["status"] == "ready" else 1,
                        0 if c["style_tier"] == "default" else 1,
                        0 if c["replay_ok"] else 1,
                        c["id"],
                    ),
                )
                shown_tpls = [c for c in cands_sorted if c["style_tier"] == "default"][:3] or cands_sorted[:2]
                if shown_tpls:
                    tpl_bits = []
                    for t in shown_tpls:
                        included["templates"].append(t["id"])
                        style_tag = f"·{t['journal_style']}" if t["journal_style"] else ""
                        ver_tag = "回放通过" if t["replay_ok"] else "未回放"
                        tpl_bits.append(f"`{t['id']}`({t['title']}{style_tag},{ver_tag})")
                    variant_count = max(0, len(cands) - len(shown_tpls))
                    extra = f"（另有 {variant_count} 套可选变体画风）" if variant_count else ""
                    mblock.append(f"- 主推模板：{', '.join(tpl_bits)}{extra}")
            sections.append("\n".join(mblock))

        # 5. Interface column contracts
        iface_lines: list[str] = []
        seen_ifaces: set[str] = set()
        for slug in target_interfaces:
            if len(iface_lines) >= 4:
                break
            ipage = resolve_page_ref(root, slug, expected_type="interface")
            if ipage is None or ipage.stem in seen_ifaces:
                continue
            try:
                definition = load_interface(root, ipage.stem)
            except WikiError:
                continue
            seen_ifaces.add(ipage.stem)
            included["interfaces"].append(ipage.stem)
            cols = definition.get("columns") or {}
            req_cols = [k for k, v in cols.items() if isinstance(v, dict) and v.get("required", True)]
            opt_cols = [k for k, v in cols.items() if isinstance(v, dict) and not v.get("required", True)]
            iface_lines.append(
                f"- **`interfaces/{ipage.stem}`**（{definition.get('title', ipage.stem)}）："
                f"必需列 `[{', '.join(req_cols[:8])}]`"
                + (f"，可选列 `[{', '.join(opt_cols[:5])}]`" if opt_cols else "")
            )
        if iface_lines:
            sections.append("## 关联数据接口契约\n" + "\n".join(iface_lines))

        if warnings:
            sections.append("## 提示与跳过项\n" + "\n".join(f"- {w}" for w in warnings))

        raw_markdown = "\n\n".join(sections).strip() + "\n"
        truncated = False
        if len(raw_markdown) > max_chars:
            truncated = True
            footer = f"\n\n> [已按 max_chars={max_chars} 预算截断；完整内容请用 rwiki show <id> 按需读取]\n"
            budget = max(0, max_chars - len(footer))
            markdown = raw_markdown[:budget].rstrip() + footer
            if len(markdown) > max_chars:
                markdown = markdown[:max_chars]
        else:
            markdown = raw_markdown

        return {
            "selectors": {
                "project": clean_project_id,
                "scenario": inferred_scenario,
                "methods": explicit_methods,
                "stage": stage_query,
                # Redact to basename only so local absolute paths never leak into logs or Wiki artifacts.
                "project_root": (Path(project_root).name or "project") if project_root else None,
            },
            "max_chars": max_chars,
            "char_count": len(markdown),
            "truncated": truncated,
            "warnings": warnings,
            "included": {
                **included,
                "methods": list(dict.fromkeys(included["methods"])),
                "templates": sorted(set(included["templates"])),
                "interfaces": sorted(set(included["interfaces"])),
            },
            "markdown": markdown,
        }
