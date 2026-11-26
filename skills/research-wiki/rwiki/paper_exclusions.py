"""Manage whole-figure exclusions in paper.json["workflow"]["exclusions"]."""
from __future__ import annotations

import re
from typing import Any

from .config import Config
from .errors import WikiError
from .panel_manifest import normalize_figure_slug
from .paper import _load_paper_strict, _paper_dir, _paper_lock, _save_paper

DEFAULT_EXCLUSION_CODE = "excluded_unreproducible"
_CANONICAL_FIG_RE = re.compile(r"(?:s?fig\d+|supp-[a-z0-9-]+)(?:-[a-z0-9-]+)*")


def exclusion_fig_id(ex: Any) -> str:
    """Resolve one workflow.exclusions item (dict or legacy string) to its canonical fig_id."""
    if isinstance(ex, dict):
        raw = str(ex.get("fig_id") or ex.get("figure") or "").strip()
        if not raw:
            return ""
        if ex.get("fig_id"):
            return raw
        from .paper_workflow import make_paper_fig_id

        return make_paper_fig_id(raw, str(ex.get("kind") or ""))
    raw = str(ex).strip()
    if not raw:
        return ""
    return raw if _CANONICAL_FIG_RE.fullmatch(raw) else normalize_figure_slug(raw)


def extract_excluded_fig_ids(exclusions: list[Any] | None) -> set[str]:
    """Return the set of canonical excluded fig_ids from workflow.exclusions."""
    out: set[str] = set()
    for ex in exclusions or []:
        fid = exclusion_fig_id(ex)
        if fid:
            out.add(fid)
    return out


def _resolve_figure_entry(meta: dict[str, Any], paper_id: str, raw_fig: str) -> dict[str, str]:
    """Resolve raw_fig strictly against all known paper figures (including currently excluded ones)."""
    from .paper_workflow import _target_figure_entries, normalize_fig_id

    cleaned = (raw_fig or "").strip()
    if not cleaned:
        raise WikiError("缺少图号 --fig")
    entries = _target_figure_entries(meta, include_excluded=True)
    for ent in entries:
        if ent["fig_id"] == cleaned:
            return ent
    label_matches = [ent for ent in entries if ent["figure"].casefold() == cleaned.casefold()]
    if len(label_matches) == 1:
        return label_matches[0]
    if len(label_matches) > 1:
        ids = ", ".join(ent["fig_id"] for ent in label_matches)
        raise WikiError(f"图号 {cleaned!r} 在主图与附图中同时存在（匹配 {ids}），请显式传入规范 fig_id")
    try:
        norm = normalize_fig_id(cleaned)
    except WikiError:
        norm = ""
    if norm:
        slug_matches = [ent for ent in entries if ent["fig_id"] == norm]
        if len(slug_matches) == 1:
            return slug_matches[0]
    avail = ", ".join(ent["fig_id"] for ent in entries) or "无"
    raise WikiError(f"图号 {cleaned!r} 不在论文 {paper_id} 的 figures 清单中（可用 fig_id: {avail}）")


def exclude_figure(
    config: Config,
    paper_id: str,
    *,
    fig_id: str,
    reason: str = "",
    code: str = DEFAULT_EXCLUSION_CODE,
    by: str = "",
    undo: bool = False,
    expect_revision: int | None = None,
) -> dict[str, Any]:
    """Add/update or undo a whole-figure exclusion in paper.json['workflow']['exclusions'] under lock."""
    from .paper_workflow import _ensure_workflow_dict, _now_iso, _target_figure_entries

    clean_reason = (reason or "").strip()
    clean_code = (code or "").strip()
    clean_by = (by or "").strip()
    if not undo:
        if not clean_reason:
            raise WikiError("排除目标图必须提供非空 --reason 说明")
        if not clean_code:
            raise WikiError("--code 排除原因码不能为空")

    pdir = _paper_dir(config, paper_id)
    with _paper_lock(pdir):
        meta = _load_paper_strict(pdir, allow_missing=False)
        assert meta is not None
        current_rev = meta.get("revision") if isinstance(meta.get("revision"), int) else 0
        if expect_revision is not None and current_rev != expect_revision:
            raise WikiError(
                f"paper.json revision 不匹配（期望 {expect_revision}，当前 {current_rev}），请先重新查看状态"
            )
        target = _resolve_figure_entry(meta, paper_id, fig_id)
        fid = target["fig_id"]
        wf = _ensure_workflow_dict(meta)
        raw_exclusions = wf.get("exclusions") if isinstance(wf.get("exclusions"), list) else []
        matching = [ex for ex in raw_exclusions if exclusion_fig_id(ex) == fid]
        kept = [ex for ex in raw_exclusions if exclusion_fig_id(ex) != fid]
        existed = bool(matching)

        if undo:
            wf["exclusions"] = kept
            if existed:
                saved = _save_paper(pdir, meta, expected_revision=current_rev)
                new_rev = saved["revision"]
            else:
                new_rev = current_rev
            record: dict[str, Any] | None = None
            action = "undo"
            changed = existed
        else:
            existing = matching[0] if len(matching) == 1 and isinstance(matching[0], dict) else None
            unchanged = existing is not None and (
                str(existing.get("fig_id") or "").strip(),
                str(existing.get("figure") or "").strip(),
                str(existing.get("kind") or "").strip(),
                str(existing.get("code") or "").strip(),
                str(existing.get("reason") or "").strip(),
                str(existing.get("by") or "").strip(),
            ) == (fid, target["figure"], target["kind"], clean_code, clean_reason, clean_by)
            if unchanged:
                record = existing
                new_rev = current_rev
                action = "unchanged"
                changed = False
            else:
                record = {
                    "fig_id": fid,
                    "figure": target["figure"],
                    "kind": target["kind"],
                    "code": clean_code,
                    "reason": clean_reason,
                    "by": clean_by,
                    "at": _now_iso(),
                }
                wf["exclusions"] = [*kept, record]
                saved = _save_paper(pdir, meta, expected_revision=current_rev)
                new_rev = saved["revision"]
                action = "updated" if existed else "excluded"
                changed = True

        remaining = [ent["fig_id"] for ent in _target_figure_entries(meta)]
        return {
            "paper_id": paper_id,
            "revision": new_rev,
            "action": action,
            "changed": changed,
            "fig_id": fid,
            "record": record,
            "exclusions": wf["exclusions"],
            "target_figures": remaining,
        }
