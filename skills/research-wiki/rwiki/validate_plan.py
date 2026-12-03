"""Gate 1 plan.md structural and per-figure replicability validation."""
from __future__ import annotations

import re
from typing import Any

from .errors import WikiError

_HEADER_KEYS = ("replicated_panels", "replicated/total", "可复刻面板", "可复刻率", "total_panels")
_COMPACT_RE = re.compile(r"紧凑|compact|单卡比例|原生比例|缺口|external\s+gap|重排", re.IGNORECASE)
_FRACTION_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")
_INT_RE = re.compile(r"^\d+$")
_PERCENT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*%$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _split_md_row(line: str) -> list[str] | None:
    stripped = line.strip()
    if "|" not in stripped:
        return None
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    compact = [cell.replace(" ", "") for cell in cells]
    return bool(compact) and all(re.fullmatch(r":?-{3,}:?", cell or "") for cell in compact)


def _header_is_replicability(cells: list[str]) -> bool:
    joined = " | ".join(cells).lower()
    return any(key.lower() in joined for key in _HEADER_KEYS)


def _norm_header(cell: str) -> str:
    return re.sub(r"[\s_-]+", " ", cell.strip().strip("`").lower())


def _header_roles(cells: list[str]) -> dict[str, int]:
    roles: dict[str, int] = {}
    for idx, cell in enumerate(cells):
        norm = _norm_header(cell)
        raw = cell.strip().lower()
        if "fig" in norm or "figure" in norm or "图" in raw:
            roles.setdefault("fig", idx)
        if "/" in raw and ("replic" in norm or "可复刻" in raw):
            roles.setdefault("fraction", idx)
        elif ("replicated" in norm and "panel" in norm and "rate" not in norm) or ("可复刻" in raw and "面板" in raw):
            roles.setdefault("replicated", idx)
        elif ("total" in norm and "panel" in norm) or "总面板" in raw:
            roles.setdefault("total", idx)
        if "rate" in norm or "可复刻率" in raw or "复刻率" in raw:
            roles.setdefault("rate", idx)
        if any(key in norm for key in ("layout", "note", "comment")) or any(key in raw for key in ("排版", "布局", "说明", "备注")):
            roles.setdefault("layout", idx)
    return roles


def _parse_count(cell: str) -> int | None:
    text = cell.strip().strip("`")
    return int(text) if _INT_RE.fullmatch(text) else None


def _parse_rate_value(cell: str) -> float | None:
    text = cell.strip().strip("`")
    percent = _PERCENT_RE.fullmatch(text)
    if percent:
        return float(percent.group(1)) / 100.0
    try:
        value = float(text)
    except ValueError:
        return None
    if 0.0 <= value <= 1.0:
        return value
    if 1.0 < value <= 100.0:
        return value / 100.0
    return None


def _cell(cells: list[str], idx: int | None) -> str:
    return cells[idx].strip() if idx is not None and 0 <= idx < len(cells) else ""


def _parse_data_row(cells: list[str], line_no: int, roles: dict[str, int]) -> tuple[dict[str, Any] | None, str | None]:
    fig_idx = roles.get("fig", 0)
    fig_id = _cell(cells, fig_idx).strip("`")
    if not fig_id:
        return None, f"line {line_no}: 缺少 fig_id"

    replicated: int | None = None
    total: int | None = None
    frac_idx = roles.get("fraction")
    fraction = _FRACTION_RE.fullmatch(_cell(cells, frac_idx)) if frac_idx is not None else None
    if fraction is None:
        for idx, cell in enumerate(cells):
            if idx == fig_idx:
                continue
            fraction = _FRACTION_RE.fullmatch(cell.strip())
            if fraction:
                frac_idx = idx
                break
    if fraction:
        replicated = int(fraction.group(1))
        total = int(fraction.group(2))
    else:
        rep_idx = roles.get("replicated")
        total_idx = roles.get("total")
        if rep_idx is not None and total_idx is not None:
            replicated = _parse_count(_cell(cells, rep_idx))
            total = _parse_count(_cell(cells, total_idx))
        if replicated is None or total is None:
            numeric: list[int] = []
            for idx, cell in enumerate(cells):
                if idx in {fig_idx, roles.get("rate"), roles.get("layout")}:
                    continue
                value = _parse_count(cell)
                if value is not None:
                    numeric.append(value)
            if len(numeric) >= 2:
                replicated, total = numeric[0], numeric[1]
    if replicated is None or total is None:
        return None, f"line {line_no}: 无法解析 replicated_panels / total_panels"

    rate: float | None = None
    rate_idx = roles.get("rate")
    if rate_idx is not None:
        rate = _parse_rate_value(_cell(cells, rate_idx))
    if rate is None:
        for idx, cell in enumerate(cells):
            if idx in {fig_idx, roles.get("replicated"), roles.get("total"), roles.get("layout"), frac_idx}:
                continue
            rate = _parse_rate_value(cell)
            if rate is not None:
                break
    if rate is None and total:
        rate = replicated / total

    layout_idx = roles.get("layout")
    if layout_idx is not None:
        layout_note = _cell(cells, layout_idx)
    elif len(cells) >= 4:
        layout_note = " | ".join(cells[3:]).strip()
    else:
        layout_note = ""
    return {
        "fig_id": fig_id,
        "replicated_panels": replicated,
        "total_panels": total,
        "replicability_rate": rate,
        "layout_note": layout_note,
        "line": line_no,
    }, None


def parse_replicability_table(plan_text: str) -> dict[str, Any]:
    """Parse per-figure replicated/total panel disclosure rows from plan.md.

    Both separate-count and fraction forms are accepted. Multiple matching
    Markdown tables are concatenated in document order; malformed rows are
    reported in `errors` rather than silently ignored.
    """
    lines = (plan_text or "").splitlines()
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    has_table = False
    idx = 0
    while idx < len(lines):
        cells = _split_md_row(lines[idx])
        if cells is None or not _header_is_replicability(cells):
            idx += 1
            continue
        has_table = True
        roles = _header_roles(cells)
        idx += 1
        while idx < len(lines):
            if lines[idx].strip().startswith("<!--") and lines[idx].strip().endswith("-->"):
                idx += 1
                continue
            row_cells = _split_md_row(lines[idx])
            if row_cells is None:
                break
            if _is_separator_row(row_cells):
                idx += 1
                continue
            if not any(cell.strip() for cell in row_cells):
                break
            row, error = _parse_data_row(row_cells, idx + 1, roles)
            if row is not None:
                rows.append(row)
            if error:
                errors.append(error)
            idx += 1
        idx += 1

    overall_replicated = sum(int(row["replicated_panels"]) for row in rows)
    overall_total = sum(int(row["total_panels"]) for row in rows)
    overall_rate = (overall_replicated / overall_total) if overall_total else None
    return {
        "has_table": has_table,
        "rows": rows,
        "errors": errors,
        "overall_replicated": overall_replicated,
        "overall_total": overall_total,
        "overall_rate": overall_rate,
    }


def _validate_structural_markdown(plan_text: str) -> None:
    """Preserve the pre-existing Gate 1 structural Markdown checks exactly."""
    cleaned = (plan_text or "").strip()
    if not cleaned:
        raise WikiError("plan.md 内容为空，无法审批复刻计划")
    marker = "\n## 5."
    idx = plan_text.find(marker)
    decision_part = (plan_text[:idx] if idx != -1 else plan_text).strip()
    if not decision_part or not re.search(r"^#\s+\S", plan_text, re.M) or not re.search(r"^##\s+\S", decision_part, re.M):
        raise WikiError("plan.md 结构不完整（需包含非空标题 `# ...` 与至少一个决策小节 `## ...`）")


def validate_plan_markdown(plan_text: str, *, require_replicability: bool = False) -> dict[str, Any]:
    """Validate Gate 1 Markdown plus optional per-figure replicability disclosure.

    Legacy plans without the table remain valid by default. When a table is
    present (or explicitly required), count consistency and compact-layout
    disclosure for objective external gaps become hard validation rules.
    """
    _validate_structural_markdown(plan_text)
    parsed = parse_replicability_table(plan_text)
    if not parsed["has_table"]:
        if require_replicability:
            raise WikiError("plan.md 缺少逐图可复刻率披露表（replicated_panels / total_panels）")
        return {"ok": True, "legacy_compatible": True, "replicability": parsed}

    if parsed["errors"]:
        raise WikiError("plan.md 可复刻率披露表解析失败：" + "；".join(parsed["errors"]))
    if require_replicability and not parsed["rows"]:
        raise WikiError("plan.md 逐图可复刻率披露表为空，至少需要一行 replicated_panels / total_panels")

    count_errors: list[str] = []
    partial_rows: list[dict[str, Any]] = []
    for row in parsed["rows"]:
        rep = int(row["replicated_panels"])
        total = int(row["total_panels"])
        if total < 1:
            count_errors.append(f"line {row['line']} {row['fig_id']}: total_panels 必须 >= 1")
        if rep < 0 or rep > total:
            count_errors.append(
                f"line {row['line']} {row['fig_id']}: replicated_panels 必须满足 0 <= replicated_panels <= total_panels"
            )
        if total >= 1 and rep < total:
            partial_rows.append(row)
    if count_errors:
        raise WikiError("plan.md 可复刻率计数非法：" + "；".join(count_errors))

    marker = "\n## 5."
    idx = plan_text.find(marker)
    decision_part = plan_text[:idx] if idx != -1 else plan_text
    decision_part = _HTML_COMMENT_RE.sub("", decision_part)
    decision_part = "\n".join(
        line for line in decision_part.splitlines() if _split_md_row(line) is None
    )
    missing_compact: list[str] = []
    for row in partial_rows:
        note = str(row.get("layout_note") or "")
        if not (_COMPACT_RE.search(note) or _COMPACT_RE.search(decision_part)):
            missing_compact.append(str(row["fig_id"]))
    if missing_compact:
        raise WikiError(
            "plan.md 存在 replicated_panels < total_panels 的客观外部缺口，但缺少紧凑/原生比例/缺口重排声明: "
            + ", ".join(missing_compact)
        )

    return {
        "ok": True,
        "legacy_compatible": False,
        "replicability": parsed,
        "partial_figures": [row["fig_id"] for row in partial_rows],
        "compact_layout_declared": True,
    }
