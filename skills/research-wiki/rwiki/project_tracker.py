"""Lightweight Markdown stepwise project tracker (`wiki/projects/<id>.md`)."""
from __future__ import annotations

import re
from pathlib import Path

from .config import Config
from .errors import WikiError
from .pages import block_bounds, block_error, read_page, write_page

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
STEP_HEADING_RE = re.compile(
    r"^###\s+(?:Step|Stage)\s+(\d+)(?:\s*[（(][^）)]*[）)])?\s*[:：]\s*(.+?)\s*$",
    re.M,
)


def _projects_dir(config: Config) -> Path:
    return config.wiki_root / "projects"


def _validate_id(project_id: str) -> str:
    pid = project_id.strip()
    if not SLUG_RE.fullmatch(pid):
        raise WikiError(f"课题 ID 非法（仅允许小写字母、数字、连字符和下划线）: {project_id}")
    return pid


USER_START_MARKER = "<!-- user:start -->"
USER_END_MARKER = "<!-- user:end -->"
_PLAUSIBLE_USER_MARKER_RE = re.compile(r"<!--\s*user\s*:\s*(?:start|end)\b(?:[^>]*-->)?", re.I)
_FLEX_USER_START_RE = re.compile(r"<!--\s*user\s*:\s*start\s*-->", re.I)
_FLEX_USER_END_RE = re.compile(r"<!--\s*user\s*:\s*end\s*-->", re.I)


def strip_author_block_safe(body: str) -> tuple[str, str | None]:
    """Strip `<!-- user:start --> ... <!-- user:end -->` author-only content.

    Canonical markers strip silently. Minor whitespace or case variations (e.g.
    `<!-- user: start --> ... <!-- user: end -->`) strip the matched pair and return a
    soft warning WITHOUT truncating subsequent Markdown content. Genuinely unclosed or
    duplicated markers fail closed before the earliest marker so private notes never leak.
    """
    plausible = list(_PLAUSIBLE_USER_MARKER_RE.finditer(body))
    err = block_error(body, "user")
    if err is None:
        start, end = block_bounds(body, "user")
        outer_start = start - len(USER_START_MARKER)
        outer_end = end + len(USER_END_MARKER)
        outside_plausible = [
            m for m in plausible
            if not (m.start() == outer_start and m.end() == start)
            and not (m.start() == end and m.end() == outer_end)
            and (m.start() < outer_start or m.start() >= outer_end)
        ]
        if not outside_plausible:
            return body[:outer_start] + body[outer_end:], None
        cut_at = min(outer_start, *(m.start() for m in outside_plausible))
        return body[:cut_at], "作者保护区存在额外非标准 user 标记，已按保守策略截断最早标记之后内容以防私有笔记外泄"
    if not plausible:
        return body, None
    starts = list(_FLEX_USER_START_RE.finditer(body))
    ends = list(_FLEX_USER_END_RE.finditer(body))
    if len(starts) == 1 and len(ends) == 1 and starts[0].end() <= ends[0].start() and len(plausible) == 2:
        s_m, e_m = starts[0], ends[0]
        return (
            body[: s_m.start()] + body[e_m.end() :],
            "作者保护区 user 标记含轻微空白或大小写差异，已剥离该配对区块并保留后续公开正文",
        )
    cut_at = plausible[0].start()
    return body[:cut_at], f"作者保护区 user 标记异常（{err}），已截断最早疑似标记之后内容以防私有笔记外泄"


def _agent_body_only(body: str) -> str:
    """Exclude author-only `user` block fail-closed before structured extraction (M7, M8)."""
    return strip_author_block_safe(body)[0]


def parse_steps(body: str) -> list[dict]:
    """Parse `### Step N：...` sections from the agent-authored body (excluding the `user` block) (M7)."""
    agent_body = _agent_body_only(body)
    matches = list(STEP_HEADING_RE.finditer(agent_body))
    steps: list[dict] = []
    for idx, match in enumerate(matches):
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(agent_body)
        chunk = agent_body[start:end]
        # Stop before HTML comment markers or next level-2 heading
        stop = re.search(r"^(?:##\s|<!--\s*user:)", chunk, re.M)
        if stop:
            chunk = chunk[:stop.start()]

        def _extract(*labels: str) -> str:
            for label in labels:
                m = re.search(rf"^[ \t]*-[ \t]*\*\*【{re.escape(label)}】\*\*[ \t]*[:：][ \t]*(.+?)[ \t]*$", chunk, re.M)
                if m:
                    return m.group(1).strip()
            return ""

        steps.append({
            "step": int(match.group(1)),
            "title": match.group(2).strip(),
            "templates": _extract("所用模版", "所用模板", "所用分析方法与可切换模板", "方法与模板", "原生算法与模板"),
            "observation": _extract(
                "观察结果与排坑",
                "实跑结果",
                "原文结论与本地数据边界",
                "原文结论与本地小规模边界",
                "原文结论与本地代理边界",
                "原文结论与本地回放边界",
                "发表补表实测与湿实验排除边界",
                "发表补表实测与本地回放边界",
            ),
            "next_branch": _extract("触发下一步", "触发下一步分叉"),
        })
    return steps


def _project_dict(config: Config, path: Path, meta: dict, body: str) -> dict:
    slug = str(meta.get("slug") or path.stem)
    _, user_warn = strip_author_block_safe(body)
    return {
        "id": slug,
        "slug": slug,
        "title": str(meta.get("title") or slug),
        "path": path.relative_to(config.wiki_root).as_posix(),
        "meta": meta,
        "steps": parse_steps(body),
        "body": body,
        "user_block_warning": user_warn,
    }


def list_projects_with_warnings(config: Config) -> tuple[list[dict], list[str]]:
    """List all readable non-template project pages plus relative-path warnings for unreadable/corrupt files (M6)."""
    directory = _projects_dir(config)
    if not directory.is_dir():
        return [], []
    projects: list[dict] = []
    warnings: list[str] = []
    for path in sorted(directory.glob("*.md")):
        if path.name.startswith("_"):
            continue
        rel = path.relative_to(config.wiki_root).as_posix()
        try:
            meta, body = read_page(path)
        except (WikiError, OSError, UnicodeDecodeError) as exc:
            warnings.append(f"课题页无法读取或解码，已跳过: {rel} ({type(exc).__name__})")
            continue
        if meta.get("type") != "project":
            continue
        projects.append(_project_dict(config, path, meta, body))
    return projects, warnings


def list_projects(config: Config) -> list[dict]:
    """List all non-template project pages under `wiki/projects/*.md`."""
    projects, _ = list_projects_with_warnings(config)
    return projects


def get_project(config: Config, project_id: str) -> dict:
    pid = _validate_id(project_id)
    path = _projects_dir(config) / f"{pid}.md"
    if not path.is_file():
        raise WikiError(f"课题页不存在: {pid}")
    meta, body = read_page(path)
    return _project_dict(config, path, meta, body)


def add_project_step(
    config: Config,
    project_id: str,
    *,
    title: str,
    templates: str | list[str] = "",
    observation: str = "",
    next_branch: str = "",
    project_title: str | None = None,
    commit: bool = False,
) -> dict:
    """Append a 3-line stepwise card (`### Step N：...`) to `wiki/projects/<id>.md`."""
    pid = _validate_id(project_id)
    step_title = title.strip()
    if not step_title:
        raise WikiError("步骤标题不能为空")

    # R11-9 & R12-F08: Reject author-protection markers AND embedded line breaks in single-line step fields BEFORE writing!
    tpl_raw_check = " ".join(str(x) for x in templates) if isinstance(templates, list) else str(templates or "")
    for field_name, field_val in (
        ("title", step_title),
        ("templates", tpl_raw_check),
        ("observation", str(observation or "")),
        ("next_branch", str(next_branch or "")),
        ("project_title", str(project_title or "")),
    ):
        if _PLAUSIBLE_USER_MARKER_RE.search(field_val):
            raise WikiError(
                "步骤字段不能包含 <!-- user:start --> / <!-- user:end --> 作者保护区标记，请移除或改写后再追加步骤"
            )
        if "\n" in field_val or "\r" in field_val:
            raise WikiError(
                f"步骤单行字段 {field_name} 不能包含换行符（以防注入伪造标题或破坏步骤结构），请合并为单行后再写入"
            )

    from .read_cache import invalidate_cache
    from .store import save, vault_write_lock

    with vault_write_lock(config.wiki_root):
        directory = _projects_dir(config)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{pid}.md"
        if path.is_file():
            meta, body = read_page(path)
            # R9-M3: Refuse to append steps when author-protection markers are malformed so hidden duplicates can never form!
            _, user_warn = strip_author_block_safe(body)
            if user_warn is not None:
                raise WikiError(
                    f"课题页 {pid} {user_warn}；请先修复标准 <!-- user:start --> / <!-- user:end --> 标记后再追加步骤"
                )
        else:
            heading = (project_title or pid).strip()
            meta = {"type": "project", "slug": pid, "title": heading, "templates": []}
            body = f"# {heading}\n\n## 课题步进记录\n\n<!-- user:start -->\n<!-- user:end -->\n"

        existing = parse_steps(body)
        step_num = (max(item["step"] for item in existing) + 1) if existing else 1

        if isinstance(templates, list):
            tpl_items = [str(item).strip() for item in templates if str(item).strip()]
            tpl_text = "、".join(tpl_items)
        else:
            tpl_text = str(templates).strip()
            tpl_items = [part.strip(" `") for part in re.split(r"[,，、;；]+", tpl_text) if part.strip(" `")]

        recorded_tpls = meta.setdefault("templates", [])
        if isinstance(recorded_tpls, list):
            for item in tpl_items:
                if item not in recorded_tpls and (config.wiki_root / "templates" / f"{item}.md").is_file():
                    recorded_tpls.append(item)

        block = (
            f"### Step {step_num}：{step_title}\n"
            f"- **【所用模版】**：{tpl_text or '待补充'}\n"
            f"- **【观察结果与排坑】**：{observation.strip() or '待补充'}\n"
            f"- **【触发下一步】**：{next_branch.strip() or '待确定'}\n"
        )
        marker = "<!-- user:start -->"
        if marker in body:
            idx = body.index(marker)
            prefix = body[:idx].rstrip()
            new_body = f"{prefix}\n\n{block}\n{body[idx:]}"
        else:
            new_body = f"{body.rstrip()}\n\n{block}"

        write_page(path, meta, new_body)
        if commit and (config.wiki_root / ".git").exists():
            save(config, f"project {pid}: step {step_num}")
        invalidate_cache(config.wiki_root)
        return _project_dict(config, path, meta, new_body)
