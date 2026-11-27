from pathlib import Path

from .errors import WikiError
from .pages import read_page

LAYOUT_STATUSES = ("pending_signoff", "pending_template", "ready", "archived")
TEMPLATE_STATUSES = ("draft", "ready", "archived")
METHOD_STATUSES = ("draft", "ready", "archived")
# v2 types (2026-10-27) share one status machine; layouts keep their legacy statuses read-only.
STATUSES = ("draft", "ready", "archived")
PAGE_DIRS = ("layouts", "templates", "methods", "interfaces", "chart-types", "projects",
             "sources", "recipes", "scenarios")
ARCHIVE_INDEX = "index-archive.md"
CRAFT_TIERS = ("gold", "standard", "legacy")
CRAFT_TIER_RANK = {"gold": 0, "standard": 1, "legacy": 2}


def craft_tier_rank(value: object) -> int:
    if isinstance(value, str):
        return CRAFT_TIER_RANK.get(value.strip(), 1)
    return 1


def page_paths(wiki_root: Path) -> list[Path]:
    return sorted(path for directory in PAGE_DIRS
                  for path in (wiki_root / directory).glob("*.md"))


def _append_pages(lines: list[str], wiki_root: Path, selected: list[tuple[Path, dict]]) -> None:
    for path, meta in sorted(selected, key=lambda item: item[1]["title"]):
        target = path.relative_to(wiki_root).with_suffix("").as_posix()
        summary = " ".join(str(meta.get("summary") or "").split())
        lines.append(f"- [[{target}|{meta['title']}]]" + (f" — {summary}" if summary else ""))
    lines.append("")


def render_archive_index(wiki_root: Path, pages: list[tuple[Path, dict]]) -> str:
    """Render cold read-only historical recipe archive index (`index-archive.md`).

    Returns an empty string when no historical `recipe` pages exist.
    """
    recipes = [(path, meta) for path, meta in pages if meta.get("type") == "recipe"]
    if not recipes:
        return ""
    lines = [
        "<!-- 由 wiki.py 生成，不要手改 -->",
        "",
        "# 历史归档目录（只读配方）",
        "",
        "返回活跃主目录：[[index|目录]]；检索请用 `catalog.jsonl` 或 `wiki.py find`。",
        "",
        "## 配方",
        "",
    ]
    for status in STATUSES:
        lines.extend([f"### {status}", ""])
        _append_pages(lines, wiki_root, [(p, m) for p, m in recipes if m.get("status") == status])
    other_status = [(p, m) for p, m in recipes if m.get("status") not in STATUSES]
    if other_status:
        lines.extend(["### 状态待核对", ""])
        _append_pages(lines, wiki_root, other_status)
    return "\n".join(lines).rstrip() + "\n"


def render_index(wiki_root: Path, pages: list[tuple[Path, dict]]) -> str:
    """Render hot active index (`index.md`); cold historical recipes live in `index-archive.md`."""
    lines = ["<!-- 由 wiki.py 生成，不要手改 -->", "", "# 目录", "",
             "检索请用 `catalog.jsonl` 或 `wiki.py find`；本页列出活跃知识主干，历史只读配方已拆离至 `index-archive.md`。", ""]

    def by_status(title: str, kind: str, statuses: tuple[str, ...]) -> None:
        lines.extend([f"## {title}", ""])
        for status in statuses:
            lines.extend([f"### {status}", ""])
            _append_pages(lines, wiki_root, [(path, meta) for path, meta in pages
                                             if meta.get("type") == kind and meta.get("status") == status])

    lines.extend(["## 场景", ""])
    _append_pages(lines, wiki_root, [(path, meta) for path, meta in pages if meta.get("type") == "scenario"])

    lines.extend(["## 课题", ""])
    _append_pages(lines, wiki_root, [(path, meta) for path, meta in pages if meta.get("type") == "project"])

    by_status("模板", "template", TEMPLATE_STATUSES)
    for title, method_kind in (("分析家族", "analysis"), ("组合流程", "workflow"),
                               ("技术资料", "technical"), ("待分类方法", None)):
        lines.extend([f"## {title}", ""])
        for status in (*METHOD_STATUSES, None):
            selected = [(path, meta) for path, meta in pages if meta.get("type") == "method"
                        and (meta.get("method_kind") == method_kind if method_kind else
                             meta.get("method_kind") not in ("analysis", "workflow", "technical"))
                        and (meta.get("status") == status if status else meta.get("status") not in METHOD_STATUSES)]
            if selected:
                lines.extend([f"### {status or '状态待核对'}", ""])
                _append_pages(lines, wiki_root, selected)
    for title, page_type in (("来源", "source"), ("接口", "interface"), ("图型", "chart-type")):
        lines.extend([f"## {title}", ""])
        _append_pages(lines, wiki_root, [(path, meta) for path, meta in pages if meta.get("type") == page_type])
    by_status("版式", "layout", LAYOUT_STATUSES)

    recipes = [(path, meta) for path, meta in pages if meta.get("type") == "recipe"]
    if recipes:
        counts = {st: sum(1 for _, m in recipes if m.get("status") == st) for st in STATUSES}
        other_count = len(recipes) - sum(counts.values())
        count_summary = f"ready: {counts['ready']} / draft: {counts['draft']} / archived: {counts['archived']}"
        if other_count:
            count_summary += f" / 待核对: {other_count}"
        lines.extend([
            "## 历史归档索引",
            "",
            f"- [[index-archive|历史归档配方目录]] — 共 {len(recipes)} 条只读历史配方"
            f"（{count_summary}），已拆离以保持主索引精简。",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def readable_pages_with_errors(wiki_root: Path) -> tuple[list[tuple[Path, dict]], list[tuple[Path, str]]]:
    """Return `(readable_pages, skipped_errors)` so callers like `dream` can report unreadable/corrupt pages (R9-L2)."""
    result: list[tuple[Path, dict]] = []
    skipped: list[tuple[Path, str]] = []
    for path in page_paths(wiki_root):
        try:
            meta = read_page(path)[0]
        except (WikiError, OSError, UnicodeDecodeError) as exc:
            skipped.append((path, type(exc).__name__))
            continue
        if isinstance(meta.get("title"), str):
            result.append((path, meta))
    return result, skipped


def readable_pages(wiki_root: Path) -> list[tuple[Path, dict]]:
    """Pages whose frontmatter parses and names a title; lint reports the rest."""
    return readable_pages_with_errors(wiki_root)[0]


def build_index(wiki_root: Path) -> str:
    return render_index(wiki_root, readable_pages(wiki_root))


def build_archive_index(wiki_root: Path) -> str:
    return render_archive_index(wiki_root, readable_pages(wiki_root))
