import re
import subprocess
from pathlib import Path, PurePosixPath

from .aliases import DIR_TO_TYPE, alias_errors, resolve_page_ref
from .catalog import (
    ARCHIVE_INDEX,
    CRAFT_TIERS,
    LAYOUT_STATUSES,
    METHOD_STATUSES,
    STATUSES,
    TEMPLATE_STATUSES,
    page_paths,
    render_archive_index,
    render_index,
)
from .config import Config, read_json
from .errors import WikiError
from .links import extract_links, resolve
from .layouts import load_layout
from .pages import block_error, get_block, parse_page, read_page, section_text
from .interfaces import load_interface
from .spec import load_spec
from .facts import page_facts
from .templates import layout_ready_errors
from .relations import relation_errors

REQUIRED = {
    "layout": ("type", "id", "title", "status", "gallery_entry", "gallery_version",
               "language", "tags", "chart_types", "favorite", "panels", "templates", "template_panels"),
    "template": ("type", "id", "title", "status", "panels",
                 "language", "tags", "chart_types", "favorite"),
    "chart-type": ("type", "slug", "title"),
    "project": ("type", "slug", "title", "templates"),
    "method": ("type", "id", "title", "status", "tags", "inputs", "outputs", "source", "license", "cite", "favorite"),
    "interface": ("type", "slug", "title", "columns"),
    # v2 (2026-10-27)
    "source": ("type", "id", "title", "url", "commit", "license", "adapter", "trusted", "snapshot"),
    "recipe": ("type", "id", "title", "status", "source", "license", "language", "runner", "entry",
               "tags", "chart_types", "favorite"),
    "scenario": ("type", "id", "title", "picks"),
}


def _string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def _render_bridge_schema_errors(bridges) -> list[str]:
    if not isinstance(bridges, list) or any(not isinstance(item, dict) for item in bridges):
        return ["render_bridges 必须为对象列表"]
    errors: list[str] = []
    for index, item in enumerate(bridges):
        for field in ("interface", "from_output", "extractor_note"):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"render_bridges[{index}].{field} 必须为非空字符串")
        if "unit" in item and item["unit"] is not None and (
            not isinstance(item["unit"], str) or not item["unit"].strip()
        ):
            errors.append(f"render_bridges[{index}].unit 必须为非空字符串")
    return errors


def _primary_method_errors(root: Path, meta: dict) -> list[str]:
    if meta.get("type") != "template" or "primary_method" not in meta:
        return []
    ref = meta.get("primary_method")
    if not isinstance(ref, str) or not ref.strip():
        return []
    target = resolve_page_ref(root, ref, expected_type="method")
    if target is None:
        return [f"primary_method 引用的方法页不存在: {ref}"]
    try:
        target_meta, _ = read_page(target)
    except WikiError as error:
        return [f"primary_method 引用的方法页不可读: {ref} ({error})"]
    if target_meta.get("type") != "method":
        return [f"primary_method 必须指向 method 页: {ref}"]
    if target_meta.get("status") == "archived":
        return [f"primary_method 引用的方法页已归档: {ref}"]
    if target_meta.get("method_kind") != "analysis":
        kind = target_meta.get("method_kind") or "未分类"
        return [f"primary_method 必须指向 method_kind=analysis 的方法页（当前为 {kind}）: {ref}"]
    return []


def _scenario_topology_errors(root: Path, meta: dict) -> list[str]:
    """Validate step next/next_steps targets, subtree references, and directed acyclicity."""
    if meta.get("type") != "scenario" or meta.get("status") == "archived":
        return []
    steps = meta.get("steps")
    if not isinstance(steps, list) or not steps:
        return []
    step_entries: list[tuple[int, str, dict]] = []
    step_ids: set[str] = set()
    errors: list[str] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        sid = str(step.get("id") or step.get("method_id") or f"step-{idx + 1}").strip()
        if sid in step_ids:
            errors.append(f"steps[{idx}].id 存在重复节点 ID: {sid}")
        step_entries.append((idx, sid, step))
        step_ids.add(sid)

    adj: dict[str, list[str]] = {sid: [] for _, sid, _ in step_entries}
    for pos, (idx, sid, step) in enumerate(step_entries):
        sub = step.get("subtree")
        if sub is not None:
            if not isinstance(sub, str):
                errors.append(f"steps[{idx}].subtree 必须为字符串")
            elif sub.strip() and resolve_page_ref(root, sub.strip(), expected_type="scenario") is None:
                errors.append(f"steps[{idx}].subtree 引用的场景页不存在: {sub}")
        raw_iface = step.get("interface")
        if raw_iface is not None:
            if not isinstance(raw_iface, str):
                errors.append(f"steps[{idx}].interface 必须为字符串")
            elif raw_iface.strip() and resolve_page_ref(root, raw_iface.strip(), expected_type="interface") is None:
                errors.append(f"steps[{idx}].interface 引用的接口页不存在: {raw_iface}")
        for io_key in ("inputs", "outputs"):
            raw_io = step.get(io_key)
            if raw_io is None:
                continue
            if not isinstance(raw_io, list):
                errors.append(f"steps[{idx}].{io_key} 必须为字符串列表")
                continue
            for item in raw_io:
                if not isinstance(item, str) or not item.strip():
                    errors.append(f"steps[{idx}].{io_key} 包含空接口 ID")
                elif resolve_page_ref(root, item.strip(), expected_type="interface") is None:
                    errors.append(f"steps[{idx}].{io_key} 引用的接口页不存在: {item}")
        has_explicit_next = ("next" in step) or ("next_steps" in step)
        for key in ("next", "next_steps"):
            if key not in step or step[key] is None:
                continue
            raw_next = step[key]
            if not isinstance(raw_next, list):
                errors.append(f"steps[{idx}].{key} 必须为字符串列表")
                continue
            for target in raw_next:
                if not isinstance(target, str) or not target.strip():
                    errors.append(f"steps[{idx}].{key} 包含空目标 ID")
                    continue
                tid = target.strip()
                if tid not in step_ids:
                    errors.append(f"steps[{idx}].{key} 目标 '{tid}' 不在当前场景 steps 中")
                elif tid not in adj[sid]:
                    adj[sid].append(tid)
        if not has_explicit_next and pos + 1 < len(step_entries):
            implicit_next = step_entries[pos + 1][1]
            if implicit_next not in adj[sid]:
                adj[sid].append(implicit_next)

    state: dict[str, int] = {}
    stack: list[str] = []

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in adj.get(node, ()):
            nxt_state = state.get(nxt, 0)
            if nxt_state == 1:
                return stack[stack.index(nxt):] + [nxt]
            if nxt_state == 0:
                found = dfs(nxt)
                if found is not None:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for _, sid, _ in step_entries:
        if state.get(sid, 0) == 0:
            cycle = dfs(sid)
            if cycle is not None:
                errors.append(f"场景 steps 存在有向环路: {' -> '.join(cycle)}")
                break
    return errors


def _method_impl_slot_errors(meta: dict) -> list[str]:
    """Enforce multi-implementation slot governance on active analysis methods."""
    if meta.get("type") != "method" or meta.get("status") == "archived" or meta.get("method_kind") != "analysis":
        return []
    implementations = meta.get("implementations")
    if not isinstance(implementations, list) or not implementations:
        return []
    items = [item for item in implementations if isinstance(item, dict)]
    if not items:
        return []
    is_slotted = any(
        item.get("impl_tier") is not None or item.get("modality") is not None
        for item in items
    )
    if not is_slotted:
        return []
    mid = str(meta.get("id") or "method")
    errors: list[str] = []
    if len(items) == 1:
        only = items[0]
        iid = str(only.get("id") or "")
        tier = only.get("impl_tier")
        modality = only.get("modality")
        if tier == "variant":
            errors.append(
                f"分析方法 '{mid}' 仅含 1 个实现 '{iid}'，禁止孤立标为 impl_tier: variant（必须为 default）"
            )
        elif tier != "default":
            errors.append(
                f"分析方法 '{mid}' 单实现 '{iid}' 已声明槽位元数据，必须同时声明 impl_tier: default"
            )
        if not isinstance(modality, str) or not modality.strip():
            errors.append(
                f"分析方法 '{mid}' 单实现 '{iid}' 已声明 impl_tier，必须同时声明非空 modality"
            )
        return errors

    defaults = [item for item in items if item.get("impl_tier") == "default"]
    if len(defaults) > 1:
        ids = ", ".join(str(item.get("id") or "") for item in defaults)
        errors.append(
            f"分析方法 '{mid}' 下存在多个 impl_tier: default 实现（每方法至多 1 个主推默认）: {ids}"
        )
    elif len(defaults) == 0:
        ids = ", ".join(str(item.get("id") or "") for item in items)
        errors.append(
            f"分析方法 '{mid}' 含 {len(items)} 个实现但缺少 impl_tier: default 主推默认实现: {ids}"
        )

    for item in items:
        iid = str(item.get("id") or "")
        if item.get("impl_tier") not in ("default", "variant"):
            errors.append(
                f"分析方法 '{mid}' 多实现槽位成员 '{iid}' 必须声明合法 impl_tier（default 或 variant）"
            )
        modality = item.get("modality")
        if not isinstance(modality, str) or not modality.strip():
            errors.append(
                f"分析方法 '{mid}' 多实现槽位成员 '{iid}' 必须声明非空 modality"
            )
        language = item.get("language")
        if not isinstance(language, str) or not language.strip():
            errors.append(
                f"分析方法 '{mid}' 多实现槽位成员 '{iid}' 必须声明非空 language"
            )
    return errors


def _method_tier2_warnings(path: Path, meta: dict) -> list[str]:
    """Tier-2 warnings on active analysis methods: orphan code, missing verify driver or params_used receipt."""
    asset, warnings = path.with_suffix(""), []
    raw_impls = meta.get("implementations")
    impls = [it for it in raw_impls if isinstance(it, dict)] if isinstance(raw_impls, list) else []
    raw_refs: list[str] = []
    for it in impls:
        ep = str(it.get("entrypoint") or "").strip()
        if ep and not ep.startswith("external:"):
            raw_refs.append(ep.partition(":")[0])
        it_files = it.get("files")
        if isinstance(it_files, (list, tuple)):
            raw_refs.extend(f for f in it_files if isinstance(f, str))
    raw_code = meta.get("code")
    for entry in (raw_code if isinstance(raw_code, list) else [raw_code] if isinstance(raw_code, str) else []):
        if isinstance(entry, str) and entry.strip():
            norm = PurePosixPath(entry.strip().replace("\\", "/")).as_posix()
            raw_refs.extend((norm, norm if norm.startswith("code/") else f"code/{norm}"))
    if (asset / "runtime.json").is_file():
        try:
            rt = read_json(asset / "runtime.json")
            rt_impls = rt.get("implementations") if isinstance(rt, dict) else None
            for ri in rt_impls if isinstance(rt_impls, list) else []:
                if isinstance(ri, dict):
                    if ri.get("entry_kind") != "external_program" and isinstance(ri.get("entry"), str):
                        raw_refs.append(ri["entry"])
                    ri_files = ri.get("files")
                    if isinstance(ri_files, (list, tuple)):
                        raw_refs.extend(f for f in ri_files if isinstance(f, str))
        except (WikiError, OSError, ValueError):
            pass
    registered = {PurePosixPath(r.strip().replace("\\", "/")).as_posix() for r in raw_refs if r.strip()}
    if (asset / "code").is_dir():
        for src in sorted((asset / "code").rglob("*")):
            if src.is_file() and "__pycache__" not in src.parts and src.suffix.lower() in (".r", ".py"):
                rel = src.relative_to(asset).as_posix()
                if rel not in registered:
                    warnings.append(f"孤立源码文件未在 implementations/code 中登记: {rel}")
    for it in impls:
        iid = str(it.get("id") or "").strip()
        if not iid or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", iid):
            continue
        if not ((asset / "example" / f"verify_{iid}.py").is_file() or (asset / "example" / f"verify_{iid}.R").is_file()):
            warnings.append(f"实现 {iid} 缺少验证脚本 example/verify_{iid}.{{R,py}}")
        rec_path = asset / "verification" / f"{iid}.json"
        if not rec_path.is_file():
            warnings.append(f"实现 {iid} 缺少校验收据 verification/{iid}.json（params_used 未校验）")
        else:
            try:
                ok = isinstance(rec := read_json(rec_path), dict) and rec.get("params_used_verified") is True
            except (WikiError, OSError, ValueError):
                ok = False
            if not ok:
                warnings.append(f"实现 {iid} 收据 verification/{iid}.json 缺少 params_used_verified=true")
    return warnings


def _render_bridge_target_errors(root: Path, meta: dict) -> list[str]:
    if meta.get("type") != "method":
        return []
    bridges = meta.get("render_bridges")
    if not isinstance(bridges, list):
        return []
    errors: list[str] = []
    for index, item in enumerate(bridges):
        if not isinstance(item, dict):
            continue
        iface = item.get("interface")
        if not isinstance(iface, str) or not iface.strip():
            continue
        target = resolve_page_ref(root, iface, expected_type="interface")
        if target is None:
            errors.append(f"render_bridges[{index}].interface 指向的接口不存在: {iface}")
            continue
        try:
            load_interface(root, target.stem)
        except WikiError as error:
            errors.append(f"render_bridges[{index}].interface 无效: {error}")
    return errors


def metadata_errors(meta: dict, vocabulary: frozenset[str] | None = None) -> list[str]:
    from .method_taxonomy import data_domain_errors
    from .tags import keyword_errors, tag_errors

    page_type = meta.get("type")

    def finish(found: list[str]) -> list[str]:
        found.extend(tag_errors(meta, vocabulary))
        found.extend(keyword_errors(meta))
        found.extend(data_domain_errors(meta))
        if "primary_method" in meta:
            if page_type != "template":
                found.append("primary_method 只能在 template 页声明")
            elif not isinstance(meta.get("primary_method"), str) or not meta["primary_method"].strip():
                found.append("primary_method 必须为非空字符串")
        if "render_bridges" in meta:
            if page_type != "method":
                found.append("render_bridges 只能在 method 页声明")
            else:
                found.extend(_render_bridge_schema_errors(meta.get("render_bridges")))
        if "aliases" in meta:
            ptype = str(meta.get("type") or "unknown")
            pid = str(meta.get("id") or meta.get("slug") or "_unknown")
            found.extend(alias_errors(meta, Path(f"{ptype}s/{pid}.md"), {}, {}))
        return found

    if page_type not in REQUIRED:
        return ["type 缺失或未知"]
    errors = [f"缺少必需键 {key}" for key in REQUIRED[page_type] if key not in meta]
    if page_type == "source":
        from .adapters import ADAPTERS
        if meta.get("adapter") not in ADAPTERS:
            errors.append(f"未知适配器: {meta.get('adapter')}")
        if not isinstance(meta.get("trusted"), bool):
            errors.append("trusted 必须为布尔值")
        return finish(errors)
    if page_type == "scenario":
        if not isinstance(meta.get("picks"), list):
            errors.append("picks 必须为列表")
        steps = meta.get("steps")
        if steps is not None:
            if not isinstance(steps, list):
                errors.append("steps 必须为列表")
            else:
                for idx, step in enumerate(steps):
                    if isinstance(step, dict) and "requires" in step:
                        req = step.get("requires")
                        if not isinstance(req, list) or any(not isinstance(item, str) or not item.strip() for item in req):
                            errors.append(f"steps[{idx}].requires 必须为非空字符串列表")
                    if isinstance(step, dict) and "preconditions" in step:
                        pre = step.get("preconditions")
                        if not isinstance(pre, list) or not pre or any(
                            not isinstance(item, str) or not item.strip() for item in pre
                        ):
                            errors.append(f"steps[{idx}].preconditions 必须为非空字符串列表")
        return finish(errors)
    if page_type not in ("layout", "template", "method", "recipe"):
        return finish(errors)
    status = meta.get("status")
    statuses = {"layout": LAYOUT_STATUSES, "template": TEMPLATE_STATUSES, "method": METHOD_STATUSES,
                "recipe": STATUSES}[page_type]
    if status not in statuses:
        errors.append(f"status 非法: {status}")
    if status == "archived" and "archived_from" not in meta:
        errors.append("缺少必需键 archived_from")
    if page_type == "recipe":
        source = meta.get("source")
        if not isinstance(source, dict) or any(not isinstance(source.get(key), str) or not source[key].strip()
                                               for key in ("id", "item", "commit")):
            errors.append("source 必须含 id、item、commit")
        if not _string_list(meta.get("chart_types", [])):
            errors.append("chart_types 必须为字符串列表")
        if not isinstance(meta.get("license"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", meta["license"]):
            errors.append("license 必须为 SPDX 标识或 none")
    if page_type == "template":
        layouts, sources = meta.get("layouts", []), meta.get("sources", [])
        valid = isinstance(layouts, list) and isinstance(sources, list) and _string_list(layouts + sources)
        if not valid or not (layouts or sources):
            # v2: provenance is a gallery layout or another Wiki page (e.g. recipes/<id>).
            errors.append("模板必须记录来源：layouts（历史版式）或 sources（如 recipes/<id>）；不能新建无来源模板")
        if "style_tier" in meta and meta.get("style_tier") not in ("default", "variant"):
            errors.append("style_tier 必须为 default 或 variant")
        if "journal_style" in meta and (not isinstance(meta.get("journal_style"), str) or not meta["journal_style"].strip()):
            errors.append("journal_style 必须为非空字符串")
        if "craft_tier" in meta and meta.get("craft_tier") is not None:
            if meta.get("craft_tier") not in CRAFT_TIERS:
                errors.append("craft_tier 必须为 gold、standard 或 legacy")
    if page_type == "method":
        from .method_implementations import implementation_metadata_errors
        from .method_taxonomy import purpose_errors
        errors.extend(implementation_metadata_errors(meta))
        errors.extend(purpose_errors(meta))
        if meta.get("method_kind") in ("workflow", "technical") and meta.get("figure_relations"):
            errors.append("workflow/technical 资料不应维护主 figure_relations；迁往真正的分析家族")
        source = meta.get("source")
        fields = {"post": ("gallery_entry",), "project": ("path",), "repo": ("url", "commit"), "written": ()}
        if not isinstance(source, dict) or source.get("kind") not in ("post", "project", "repo", "written"):
            errors.append("source.kind 必须为 post、project、repo 或 written")
        elif any(not isinstance(source.get(key), str) or not source[key].strip() for key in fields[source["kind"]]):
            errors.append("source 缺少来源字段")
        if not isinstance(meta.get("license"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", meta["license"]):
            errors.append("license 必须为 SPDX 标识或 none")
        if not isinstance(meta.get("cite"), list) or any(not isinstance(cite, str) for cite in meta["cite"]):
            errors.append("cite 必须为文献字符串列表")
        elif isinstance(source, dict) and source.get("kind") == "written" and not any(cite.strip() for cite in meta["cite"]):
            errors.append("source.kind written 时 cite 必须非空")
        for key in ("inputs", "outputs"):
            if not isinstance(meta.get(key), list) or any(not isinstance(slug, str) or not slug.strip() for slug in meta[key]):
                errors.append(f"{key} 必须为接口 slug 字符串列表")
        if not isinstance(meta.get("favorite"), bool):
            errors.append("favorite 必须为布尔值")
    return finish(errors)


def asset_diagnostics(config: Config, path, meta: dict) -> list[tuple[str, str]]:
    target = path.with_suffix("")
    try:
        if meta["type"] == "interface":
            load_interface(config.wiki_root, path.stem)
        elif meta["type"] == "method":
            for slug in meta["inputs"] + meta["outputs"]:
                load_interface(config.wiki_root, slug)
        elif meta["type"] == "template" and (target / "spec.json").is_file():
            load_spec(target)
    except WikiError as error:
        return [("ERROR", f"接口或 spec.json: {error}")]
    return []


GALLERY_MISSING = "画廊 meta.json 不存在"


def layout_diagnostics(config: Config, meta: dict) -> list[tuple[str, str]]:
    diagnostics = []
    entry = config.gallery_root / meta["gallery_entry"] / "meta.json"
    if not entry.is_file():
        diagnostics.append(("ERROR", GALLERY_MISSING))
    else:
        gallery = read_json(entry)
        status, approved = meta["status"], gallery["status"] == "approved"
        signed = meta.get('signedoff_version')
        if approved and status == "pending_signoff" and (
                signed == gallery['version'] or gallery.get('approved_version') == gallery['version']):
            diagnostics.append(("ERROR", "画廊 approved，页面仍为 pending_signoff"))
        if status in ('pending_template', 'ready') and 'signedoff_version' in meta and signed != gallery['version']:
            diagnostics.append(('ERROR', '来源当前版本尚未签核'))
        if status in ("pending_template", "ready") and not approved:
            diagnostics.append(("ERROR", f"页面为 {status}，画廊不是 approved"))
        if gallery["version"] > meta["gallery_version"]:
            diagnostics.append(("WARN", "画廊 version 大于 gallery_version，需重新收录"))
    return diagnostics


def adaptable_interface_diagnostics(config: Config, path, meta: dict, body: str) -> list[tuple[str, str]]:
    """An adaptable relation must name the template interfaces it adapts."""
    findings = []
    records = meta.get("figure_relations", [])
    if not isinstance(records, list):
        return findings
    for record in records:
        if not isinstance(record, dict) or record.get("compatibility") != "adaptable":
            continue
        figure = record.get("figure")
        if not isinstance(figure, str) or not figure.startswith("templates/"):
            continue
        target = (
            resolve_page_ref(config.wiki_root, figure, expected_type="template")
            or (config.wiki_root / figure.removesuffix(".md"))
        ).with_suffix("")
        try:
            spec = load_spec(target)
        except (WikiError, OSError, ValueError, KeyError, TypeError):
            continue
        missing = [table["interface"] for table in spec.get("tables", {}).values()
                   if isinstance(table, dict) and table.get("interface")
                   and table["interface"] not in body]
        if missing:
            findings.append(("WARN", f"适配关系 {figure} 的模板读取接口未在正文说明: "
                                      + "、".join(missing)))
    return findings


NO_FIGURE_NOTE = "无图原因"


def figureless_method_diagnostics(config: Config, meta: dict, body: str) -> list[tuple[str, str]]:
    """A ready method with outputs but no template at all must say why in its review section."""
    outputs = set(meta.get("outputs") or [])
    if not outputs:
        return []
    from .facts import declarations, table_interfaces
    structural = [tid for tid, (tm, spec) in declarations(config.wiki_root, "templates").items()
                  if tm.get("status") != "archived" and table_interfaces(spec)
                  and table_interfaces(spec) <= outputs]
    related = [r for r in meta.get("figure_relations") or []
               if isinstance(r, dict) and str(r.get("figure", "")).startswith("templates/")]
    if structural or related:
        return []
    try:
        review = section_text(body, "知识关联检查")
    except WikiError:
        review = ""
    if NO_FIGURE_NOTE in review:
        return []
    return [("WARN", f"方法输出接口没有结构匹配模板，也没有语义模板关系；请在知识关联检查写“{NO_FIGURE_NOTE}：…”")]


def visual_diagnostics(config: Config, path, meta: dict, body: str,
                       valid_metadata: dict) -> list[tuple[str, str]]:
    diagnostics = layout_diagnostics(config, meta) if meta["type"] == "layout" else []
    target = path.with_suffix("")
    if meta["status"] == "ready":
        if not (target / "preview.png").is_file():
            diagnostics.append(("ERROR", "ready 页面缺少 preview.png"))
        if meta["type"] == "template" and not (target / "spec.json").is_file():
            diagnostics.append(("ERROR", "ready 模板缺少 spec.json"))
        if meta["type"] == "layout" and all(
                (resolve_page_ref(config.wiki_root, tid, expected_type="template")
                 or (config.wiki_root / "templates" / f"{tid}.md")) in valid_metadata
                for tid in meta["templates"]):
            diagnostics.extend(("ERROR", error) for error in layout_ready_errors(config, meta))
    if meta["type"] == "layout" and (target / "layout.json").is_file():
        # A bad layout.json is one finding among others, not a reason to stop the report.
        try:
            load_layout(target)
        except WikiError as error:
            diagnostics.append(("ERROR", f"layout.json: {error}"))
    own_list, other_list, directory = (("templates", "layouts", "templates") if meta["type"] == "layout"
                                       else ("layouts", "templates", "layouts"))
    if meta["type"] == "template":
        for value in meta.get("sources") or []:
            raw = str(value).removesuffix('.md')
            resolved = resolve_page_ref(config.wiki_root, raw) or (config.wiki_root / f"{raw}.md")
            if not resolved.is_file():
                diagnostics.append(("ERROR", f"引用的来源页不存在: {value}"))
    for entry_id in meta.get(own_list) or []:
        other_path = (
            resolve_page_ref(config.wiki_root, entry_id, expected_type=DIR_TO_TYPE[directory])
            or (config.wiki_root / directory / f"{entry_id}.md")
        )
        if not other_path.is_file():
            diagnostics.append(("ERROR", f"引用的{'模板' if directory == 'templates' else '版式'}不存在: {entry_id}"))
            continue
        # The referenced page's own schema diagnostics are already in the report.
        if other_path not in valid_metadata:
            continue
        other = valid_metadata[other_path]
        if meta["id"] not in other.get(other_list, []):
            diagnostics.append(("ERROR", f"{entry_id}.{other_list} 未包含 {meta['id']}"))
    applicable = re.search(r"^## 适用\s*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if meta["status"] in ("pending_template", "ready") and (not applicable or not applicable[1].strip()):
        diagnostics.append(("WARN", "适用节为空"))
    return diagnostics


def page_lint_errors(config: Config, path: Path, meta: dict, body: str) -> list[tuple[str, Path | None]]:
    """Page-scoped lint findings shared by `lint()` and `workflow_pre_ready_errors` (zero drift).

    Checks user/facts block structure and broken wikilinks/embeds; returns
    (message, missing_target_or_None) pairs so callers can keep LOCAL-ONLY classification.
    """
    root = config.wiki_root
    findings: list[tuple[str, Path | None]] = []
    for name in ("user", "facts"):
        if meta.get("type") in ("layout", "template", "method", "interface", "recipe", "source", "scenario") \
                or f"<!-- {name}:" in body:
            error = block_error(body, name)
            if error:
                findings.append((error, None))
    for target in extract_links(body):
        resolved = resolve(root, target)
        if not resolved.exists():
            findings.append((f"断链或嵌入目标不存在: {target}", resolved))
    return findings


def lint(config: Config, ci: bool = False) -> list[str]:
    """ci=True：因被 git 忽略（GPL 托管块、画廊、维护记录）而缺失的引用报告为 LOCAL-ONLY。"""
    from .read_cache import read_session

    with read_session():
        return _lint_inner(config, ci=ci)


def _lint_inner(config: Config, ci: bool = False) -> list[str]:
    from .tags import load_vocabulary
    from .asset_checkout import profile
    if profile(config) == 'light':
        # Missing sparse assets are deliberately not execution failures. Full
        # lint remains the unchanged scientific/receipt maintenance workflow.
        result = ['INFO checkout: 轻量检出仅核对页面结构；未核对完整资产和科学/执行证据，维护请切换 full。']
        vocabulary = load_vocabulary(config)
        light_parsed = []
        canonical_ids: dict[tuple[str, str], str] = {}
        for path in page_paths(config.wiki_root):
            meta, body, error = parse_page(path.read_text(encoding='utf-8'))
            light_parsed.append((path, meta, body, error))
            if not error:
                ptype = meta.get('type')
                cid = meta.get('id') or meta.get('slug') or path.stem
                if isinstance(ptype, str) and isinstance(cid, str) and cid:
                    canonical_ids[(ptype, cid)] = path.relative_to(config.wiki_root).as_posix()
        seen_aliases: dict[tuple[str, str], str] = {}
        for path, meta, body, error in light_parsed:
            findings = [error] if error else metadata_errors(meta, vocabulary)
            if not error:
                rel_path = Path(path.relative_to(config.wiki_root).as_posix())
                for err in alias_errors(meta, rel_path, seen_aliases, canonical_ids):
                    if err not in findings:
                        findings.append(err)
            result.extend(f'ERROR {path.relative_to(config.wiki_root).as_posix()}: {message}'
                          for message in findings)
        return result

    root = config.wiki_root
    diagnostics = []
    try:
        vocabulary = load_vocabulary(config)
        vocab_error = None
    except WikiError as error:
        # Keep walking pages, but the run cannot pass without the controlled vocabulary.
        vocabulary = None
        vocab_error = str(error)
    valid_pages = []
    derived_pages = []
    parsed_pages = []
    gpl_missing = []
    if ci:
        from .push_guard import restricted_dirs
        gpl_missing = [root / d for d in restricted_dirs(root) if not (root / d).exists()]

    def local_only(missing) -> bool:
        # 目录以 `/` 结尾传给 check-ignore，目录型忽略规则才会匹配不存在的路径。
        return not Path(missing).exists() and subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", "--", str(missing)],
            capture_output=True).returncode == 0

    def method_missing(path):
        """方法、配方与派生模板的检查依赖其限制性许可源码目录；CI 检出中这些目录被忽略而缺失。"""
        asset = path.with_suffix("")
        return next((f"{d}/" for d in gpl_missing if d.is_relative_to(asset)), None)

    def report(level: str, path, message: str, missing=None) -> None:
        if ci and level == "ERROR" and missing is not None and local_only(missing):
            level = "LOCAL-ONLY"
        diagnostics.append(f"{level} {path.relative_to(root).as_posix()}: {' '.join(message.splitlines())}")

    raw_parsed = []
    canonical_ids: dict[tuple[str, str], str] = {}
    for path in page_paths(root):
        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raw_parsed.append((path, {}, "", f"页面无法按 UTF-8 读取（{type(exc).__name__}）"))
            continue
        meta, body, parse_error = parse_page(raw_text)
        raw_parsed.append((path, meta, body, parse_error))
        if not parse_error:
            ptype = meta.get("type")
            cid = meta.get("id") or meta.get("slug") or path.stem
            if isinstance(ptype, str) and isinstance(cid, str) and cid:
                canonical_ids[(ptype, cid)] = path.relative_to(root).as_posix()

    seen_aliases: dict[tuple[str, str], str] = {}
    for path, meta, body, parse_error in raw_parsed:
        errors = [parse_error] if parse_error else metadata_errors(meta, vocabulary)
        if not parse_error:
            rel_path = Path(path.relative_to(root).as_posix())
            for err in alias_errors(meta, rel_path, seen_aliases, canonical_ids):
                if err not in errors:
                    errors.append(err)
        if not parse_error and meta.get("type") == "method":
            from .method_manifest import method_manifest_errors
            from .panel_manifest import panel_manifest_errors, panel_manifest_warnings
            errors.extend(relation_errors(config, meta))
            errors.extend(_render_bridge_target_errors(root, meta))
            errors.extend(_method_impl_slot_errors(meta))
            errors.extend(panel_manifest_errors(config, path))
            errors.extend(method_manifest_errors(config, path))
            for pm_warn in panel_manifest_warnings(config, path):
                report("WARN", path, pm_warn)
        elif "figure_relations" in meta:
            errors.append("figure_relations 只能在 method 页声明；图端关系由方法页反向计算")
        if not parse_error and meta.get("type") == "template":
            errors.extend(_primary_method_errors(root, meta))
        if not parse_error and meta.get("type") == "scenario":
            errors.extend(_scenario_topology_errors(root, meta))
        for error in errors:
            report("ERROR", path, error)
        if not errors:
            valid_pages.append((path, meta))
        parsed_pages.append((path, meta, body, errors))

    valid_metadata = dict(valid_pages)
    families = {}
    for path, meta, body, errors in parsed_pages:
        if meta.get('type') == 'method':
            from .method_implementations import implementation_status
            if not meta.get('method_kind'):
                report('WARN', path, 'method_kind 缺失：旧页待分类，不参与分析推荐')
            from .method_taxonomy import missing_purpose
            if missing_purpose(meta):
                report('WARN', path, 'purposes 缺失：请按分析用途分类；旧页仍可读，但不进入用途筛选')
            if meta.get('method_kind') == 'analysis' and meta.get('status') != 'archived':
                name = ''.join(str(meta.get('title', '')).casefold().split())
                if name in families:
                    report('ERROR', path, f'重复分析家族：标题与 {families[name]} 相同，须人工核对范围')
                families[name] = path.relative_to(root).as_posix()
                if not meta.get('implementations'):
                    report('WARN', path, '未声明实现：笔记可确认，实现仍待实现')
                for t2_warn in _method_tier2_warnings(path, meta):
                    report('WARN', path, t2_warn)
            for item in implementation_status(path, meta):
                if item['state'] != 'verified':
                    report('WARN', path, f"实现 {item['id']}：{item['state']}；当前不能推荐执行")
                runtime = item.get('runtime') or {}
                if runtime.get('declared') and runtime.get('dependency_match') is False:
                    report('ERROR' if meta.get('status') == 'ready' else 'WARN', path,
                           f"实现 {item['id']}：页面 dependencies 与 runtime.json 不一致，"
                           "展示以 runtime.json 为准")
            from .runtime_contract import lint_manifest
            for message in lint_manifest(path.with_suffix(''), path.stem, 'method'):
                report('WARN', path, message)
        if not errors:
            if meta["type"] == "interface":
                try:
                    meaning = section_text(body, "含义")
                except WikiError:
                    meaning = ""
                if not meaning.strip():
                    report("WARN", path, "含义为空：写明一行代表什么、单位以及与相近接口的区别")
            if meta["type"] == "method" and meta.get("status") == "ready":
                for level, message in (adaptable_interface_diagnostics(config, path, meta, body)
                                       + figureless_method_diagnostics(config, meta, body)):
                    report(level, path, message)
            if meta["type"] in ("layout", "template", "method", "interface", "recipe", "source", "scenario"):
                findings = asset_diagnostics(config, path, meta)
                for level, message in findings:
                    report(level, path, message, method_missing(path))
                if not findings:
                    derived_pages.append((path, meta, body))
            if meta["type"] in ("layout", "template"):
                for level, message in visual_diagnostics(config, path, meta, body, valid_metadata):
                    report(level, path, message,
                           config.gallery_root / meta["gallery_entry"] / "meta.json"
                           if message == GALLERY_MISSING else None)
                if meta["type"] == "template":
                    from .runtime_contract import lint_manifest
                    for message in lint_manifest(path.with_suffix(''), meta['id'], 'template'):
                        report('WARN', path, message)
            elif meta["type"] == "project":
                for entry_id in meta["templates"]:
                    if resolve_page_ref(root, entry_id, expected_types=("template", "layout")) is None:
                        report("ERROR", path, f"引用的模板页不存在: {entry_id}")
                for method_id in meta.get("methods", []):
                    if resolve_page_ref(root, method_id, expected_type="method") is None:
                        report("ERROR", path, f"引用的方法页不存在: {method_id}")
            if meta["type"] == "scenario":
                from .finder import record_for
                from .curation import visible_picks
                for pick in visible_picks(config, meta.get("picks") or []):
                    value = str(pick.get("id") if isinstance(pick, dict) else pick)
                    key = value if ":" in value else value.split("/", 1)[-1].removesuffix(".md")
                    if record_for(config, key) is None:
                        report("ERROR", path, f"场景首选条目不存在或已归档: {value}")
            if (meta['type'] in ('method', 'template', 'layout', 'recipe')
                    and meta.get('status') not in ('archived', 'pending_signoff')):
                from .acceptance import entry_errors, acceptance_stale
                for message in entry_errors(config, path):
                    report('ERROR' if meta['status'] == 'ready' else 'WARN', path, f'入库验收: {message}',
                           method_missing(path))
                if meta['status'] == 'ready' and acceptance_stale(path):
                    report('ERROR', path, '入库验收记录已过期，请核对后 check-entry --record',
                           method_missing(path))
        for message, missing in page_lint_errors(config, path, meta, body):
            report("ERROR", path, message, missing)
    # A canonical relation graph requires valid pages, assets, references and blocks.
    # LOCAL-ONLY 表示本地资产缺失，facts 无法在此检出中重算。
    if not any(line.startswith(("ERROR ", "LOCAL-ONLY ")) for line in diagnostics):
        for path, meta, body in derived_pages:
            if get_block(body, "facts") != page_facts(config, meta):
                report("WARN", path, "facts 与资产不一致，请运行 save")
    index = root / "index.md"
    index_decode_failed = False
    actual_index = ""
    if index.exists():
        try:
            actual_index = index.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            index_decode_failed = True
            report("ERROR", index, f"index.md 无法按 UTF-8 读取（{type(exc).__name__}），请核查或运行 save 重建")
    if not index_decode_failed:
        for target in extract_links(actual_index):
            if not resolve(root, target).exists():
                report("ERROR", index, f"断链或嵌入目标不存在: {target}", resolve(root, target))
    # Malformed metadata still belongs in the directory; lint reports its problems separately.
    from .catalog import readable_pages
    current_pages = readable_pages(root)
    if not index_decode_failed and actual_index != render_index(root, current_pages):
        report("WARN", index, "index.md 与页面不一致，请运行 save")
    archive_index = root / ARCHIVE_INDEX
    expected_archive = render_archive_index(root, current_pages)
    archive_decode_failed = False
    actual_archive = ""
    if archive_index.exists():
        try:
            actual_archive = archive_index.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            archive_decode_failed = True
            report("ERROR", archive_index, f"{ARCHIVE_INDEX} 无法按 UTF-8 读取（{type(exc).__name__}），请核查或运行 save 重建")
    if not archive_decode_failed:
        if actual_archive:
            for target in extract_links(actual_archive):
                if not resolve(root, target).exists():
                    report("ERROR", archive_index, f"断链或嵌入目标不存在: {target}", resolve(root, target))
        if bool(expected_archive) != archive_index.is_file() or actual_archive != expected_archive:
            report("WARN", archive_index, f"{ARCHIVE_INDEX} 与页面不一致，请运行 save")
    if vocab_error:
        diagnostics.append(f"ERROR taxonomy: {vocab_error}")
    # Enforce Output Slot governance per (primary_method, primary_chart_type) among active templates
    slots_by_method_chart: dict[tuple[str, str], list[tuple[Path, str, dict]]] = {}
    for path, meta in readable_pages(root):
        if meta.get("type") == "template" and meta.get("status") != "archived":
            has_style_meta = meta.get("style_tier") is not None or meta.get("journal_style") is not None
            raw_pm = meta.get("primary_method")
            pm_str = raw_pm.strip() if isinstance(raw_pm, str) else ""
            chart_types = meta.get("chart_types") or []
            primary_chart = (
                str(chart_types[0]).strip()
                if isinstance(chart_types, list) and chart_types and isinstance(chart_types[0], str)
                else ""
            )
            if has_style_meta:
                if not pm_str:
                    report(
                        "ERROR",
                        path,
                        "声明了 style_tier 或 journal_style 的活跃模板必须同时具备非空 primary_method",
                    )
                if not primary_chart:
                    report(
                        "ERROR",
                        path,
                        "声明了 style_tier 或 journal_style 的活跃模板必须同时具备非空 chart_types[0]",
                    )
            if pm_str:
                resolved_pm = resolve_page_ref(root, pm_str, expected_type="method")
                canonical_pm = resolved_pm.stem if resolved_pm is not None else pm_str
                slots_by_method_chart.setdefault((canonical_pm, primary_chart), []).append(
                    (path, str(meta.get("id") or path.stem), meta)
                )
    for (pm, primary_chart), entries in sorted(slots_by_method_chart.items()):
        is_styled_slot = any(
            meta.get("style_tier") is not None or meta.get("journal_style") is not None
            for _, _, meta in entries
        )
        if not is_styled_slot:
            continue
        slot_label = f"primary_method '{pm}' + chart_type '{primary_chart or '-'}'"
        if len(entries) == 1:
            path, tid, meta = entries[0]
            if meta.get("style_tier") == "variant":
                report(
                    "ERROR",
                    path,
                    f"{slot_label} 仅含 1 个活跃模板 '{tid}'，禁止孤立标为 style_tier: variant（必须为 default）",
                )
            continue
        defaults = [(path, tid, meta) for path, tid, meta in entries if meta.get("style_tier") == "default"]
        if len(defaults) > 1:
            ids = ", ".join(tid for _, tid, _ in defaults)
            for path, _, _ in defaults:
                report(
                    "ERROR",
                    path,
                    f"{slot_label} 下存在多个 style_tier: default 模板（每方法每图型至多 1 个主推默认）: {ids}",
                )
        elif len(defaults) == 0:
            ids = ", ".join(tid for _, tid, _ in entries)
            for path, _, _ in entries:
                report(
                    "ERROR",
                    path,
                    f"{slot_label} 含 {len(entries)} 个活跃模板但缺少 style_tier: default 主推默认模板: {ids}",
                )
        for path, tid, meta in entries:
            tier = meta.get("style_tier")
            jstyle = meta.get("journal_style")
            if tier not in ("default", "variant"):
                report(
                    "ERROR",
                    path,
                    f"{slot_label} 多模板槽位成员 '{tid}' 必须声明合法 style_tier（default 或 variant）",
                )
            if not isinstance(jstyle, str) or not jstyle.strip():
                report(
                    "ERROR",
                    path,
                    f"{slot_label} 多模板槽位成员 '{tid}' 必须声明非空 journal_style",
                )
        if len(defaults) == 1:
            _, default_tid, default_meta = defaults[0]
            default_tags = default_meta.get("tags")
            if isinstance(default_tags, list) and default_tags and isinstance(default_tags[0], str) and default_tags[0].strip():
                primary_tag = default_tags[0].strip()
                for path, tid, meta in entries:
                    if meta.get("style_tier") == "variant":
                        v_tags = meta.get("tags")
                        v_tag_set = (
                            {str(t).strip() for t in v_tags if isinstance(t, str)}
                            if isinstance(v_tags, list)
                            else set()
                        )
                        if primary_tag not in v_tag_set:
                            report(
                                "ERROR",
                                path,
                                f"{slot_label} 变体 '{tid}' 的 tags 必须包含主推默认 '{default_tid}' 的主标签 '{primary_tag}'",
                            )
    from .curation_workflow import method_map_errors
    for message in method_map_errors(config):
        diagnostics.append(f"ERROR recipes/method-map.json: {message}")
    from .finder import CATALOG, render_catalog
    catalog = root / CATALOG
    if (catalog.read_text(encoding="utf-8") if catalog.is_file() else "") != render_catalog(config):
        report("WARN", catalog, "catalog.jsonl 与页面不一致，请运行 save")
    if ci:
        from .engineering_guard import engineering_guard_errors
        diagnostics.extend(engineering_guard_errors())
    return diagnostics
