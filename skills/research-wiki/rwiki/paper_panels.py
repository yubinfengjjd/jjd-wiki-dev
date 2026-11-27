"""Per-panel script binding, unreviewed panel scanning, and path-hygiene helpers for paper replication."""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from .confine import confined
from .method_verify import _assert_no_reparse_in_chain

PAPER_SCAFFOLD_DIRS = (
    "intake", "intake/supp", "extracted", "extracted/pages", "upstream_repo",
    "src", "src/figures", "src/panels", "data_small", "runs", "review", "review/panels",
)
_FIG_SLUG_REF_RE = re.compile(r"(?:^|[^a-z0-9])(s?fig\d+|supp-[a-z0-9-]+)")
_SHARED_HELPER_STEM_TOKENS = (
    "theme", "util", "utils", "helper", "common", "palette", "style", "shared",
    "base", "lib", "setup", "config", "constants", "defaults", "colors", "colours",
    "fonts", "aesthetic", "aes",
)
_FIG_SCRIPT_EXTS = frozenset({".r", ".rmd", ".qmd", ".py", ".ipynb", ".sh", ".m", ".pl"})
_URL_SCHEME_RE = re.compile(r"^(?:https?|ftp|doi|mailto|s3|gs):", re.I)
_POSIX_ABS_ROOT_RE = re.compile(r"^/(?:mnt|data|Users|home|tmp|var|opt|etc|srv|root|private|Volumes|proc|sys|dev|usr|bin|lib)(?:/|$)")
_POSIX_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_WIN_BS_PATH_RE = re.compile(
    r"^\\{1,4}([A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{1,})"
    r"\\{1,2}([^\r\n<>|\"'*?:\\/\s](?:[^\r\n<>|\"'*?:\\/]*[^\r\n<>|\"'*?:\\/\s])?)"
    r"(?:\\{1,2}([^\r\n<>|\"'*?:]*))?$"
)
_POSIX_UNC_RE = re.compile(
    r"^//([A-Za-z0-9_.-]{2,})/([^\r\n<>|\"'*?:/\\\s](?:[^\r\n<>|\"'*?:/\\]*[^\r\n<>|\"'*?:/\\\s])?)(?:/[^\r\n<>|\"'*?:]*)?$"
)
_ESCAPE_SEG_RE = re.compile(r"^(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2})$")


def is_local_abs_path_literal(value: str) -> bool:
    """Detect hardcoded local drive/UNC/POSIX root paths without false-flagging R/Python regex or Unicode escapes."""
    s = (value or "").strip()
    if len(s) >= 4 and ((s[0], s[-1]) in (("(", ")"), ("[", "]"), ("{", "}"))):
        inner = s[1:-1].strip()
        if inner.startswith(("\\\\", "//")) or re.match(r"^[A-Za-z]:[\\/]", inner):
            s = inner
    if not s or _URL_SCHEME_RE.match(s) or s in ("/", "\\"):
        return False
    if s.lower().startswith("file://") or re.match(r"^[A-Za-z]:[\\/]", s):
        return True
    if s.startswith("\\") and "\n" not in s:
        m = _WIN_BS_PATH_RE.match(s)
        if m:
            seg1, seg2, seg3 = m.group(1), m.group(2), m.group(3)
            if not _ESCAPE_SEG_RE.match(seg1) and (seg3 is not None or len(seg2) >= 2):
                return True
        return False
    if s.startswith("//") and "\n" not in s:
        return bool(_POSIX_UNC_RE.match(s))
    if _POSIX_ABS_ROOT_RE.match(s):
        return True
    if s.startswith("/") and not s.startswith("//") and len(s) >= 3 and "\n" not in s:
        if s.startswith("/<") or s.endswith(">") or re.fullmatch(r"/[^/\s]+/[gimsuy]+", s):
            return False
        parts = PurePosixPath(s).parts
        if len(parts) >= 3 and all(seg and seg not in (".", "..") and not any(c in seg for c in "<>|\"'*?") for seg in parts[1:]):
            return True
        if len(parts) == 2 and parts[1] not in (".", ".."):
            seg = parts[1]
            if (_POSIX_FILE_EXT_RE.search(seg) and not any(c in seg for c in "<>|\"'*?")) or re.fullmatch(
                r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9._\u4e00-\u9fff-]{1,}", seg
            ):
                return True
    return False


def _stem_has_fig_token(stem: str, token: str) -> bool:
    return bool(token and re.search(rf"(?:^|[^a-z0-9]){re.escape(token)}(?:$|[^a-z0-9])", stem))


def _short_fig_prefix(fig_slug: str, target_entries: list | None) -> tuple[str | None, list[str]]:
    slug = fig_slug.lower()
    base = next((str(e.get("base_slug") or "").lower() for e in (target_entries or []) if str(e.get("fig_id") or "").lower() == slug), "")
    base = base or (m.group(1) if (m := re.match(r"^(s?fig\d+)-", slug)) else "")
    if not base or base == slug:
        return None, []
    conflicts = [
        str(e.get("fig_id") or "") for e in (target_entries or [])
        if (fid := str(e.get("fig_id") or "").lower()) != slug
        and (fid == base or str(e.get("base_slug") or "").lower() == base or fid.startswith(base + "-"))
    ]
    return base, conflicts


def _script_path_tokens(rel: str) -> tuple[str, str]:
    """Return (panel_subdir_or_empty, lower_stem) for a workspace-relative script path."""
    p = PurePosixPath(str(rel).replace("\\", "/"))
    parts = p.parts
    panel_sub = parts[2].lower() if (len(parts) >= 4 and parts[0].lower() == "src" and parts[1].lower() == "panels") else ""
    return panel_sub, p.stem.lower()


def _is_helper_stem(stem: str) -> bool:
    return any(tok in stem for tok in _SHARED_HELPER_STEM_TOKENS)


def _figure_script_matcher(fig_slug: str, target_entries: list | None, all_entries: list | None = None):
    slug = fig_slug.lower()
    known = all_entries if all_entries is not None else (target_entries or [])
    other_ids = sorted({fid for e in known if (fid := str(e.get("fig_id") or "").lower()) and fid != slug})
    short_prefix, conflicts = _short_fig_prefix(slug, target_entries)
    allowed_short = short_prefix if (short_prefix and not conflicts) else None
    own_tokens = {slug} | ({allowed_short} if allowed_short else set())

    def _tok_matches(s: str) -> bool:
        if not s:
            return False
        if _stem_has_fig_token(s, slug) and not any(len(o) > len(slug) and _stem_has_fig_token(s, o) for o in other_ids):
            return True
        return bool(allowed_short) and _stem_has_fig_token(s, allowed_short) and not any(_stem_has_fig_token(s, o) for o in other_ids)

    def _foreign_hits(rel: str) -> tuple[list[str], bool]:
        panel_sub, stem = _script_path_tokens(rel)
        fields = [x for x in (panel_sub, stem) if x]
        hits: set[str] = set()
        for f in fields:
            for o in other_ids:
                if _stem_has_fig_token(f, o) and (len(o) > len(slug) or not _stem_has_fig_token(f, slug)):
                    hits.add(o)
        ambig = bool(short_prefix and conflicts and not any(_tok_matches(f) for f in fields) and any(_stem_has_fig_token(f, short_prefix) for f in fields))
        if not hits and not ambig:
            for f in fields:
                for m in _FIG_SLUG_REF_RE.finditer(f):
                    ref = m.group(1).lower()
                    if ref not in own_tokens and not (short_prefix and ref == short_prefix and conflicts):
                        hits.add(ref)
        return sorted(hits), ambig

    def _matches_path(rel: str) -> bool:
        panel_sub, stem = _script_path_tokens(rel)
        hits, ambig = _foreign_hits(rel)
        if hits or ambig:
            return False
        if _tok_matches(stem):
            return True
        return bool(panel_sub and _tok_matches(panel_sub) and not _is_helper_stem(stem))

    return _matches_path, _foreign_hits, other_ids, short_prefix, conflicts


def iter_figure_and_panel_scripts(pdir: Path) -> list[tuple[str, Path]]:
    """Yield workspace-relative `(rel, path)` code files under `src/figures/` and `src/panels/`."""
    out: list[tuple[str, Path]] = []
    fig_dir = pdir / "src" / "figures"
    if fig_dir.is_dir():
        for fp in sorted(fig_dir.iterdir()):
            if fp.is_file() and confined(fp, fig_dir, pdir) and fp.suffix.lower() in _FIG_SCRIPT_EXTS:
                out.append((fp.relative_to(pdir).as_posix(), fp))
    panels_dir = pdir / "src" / "panels"
    if os.path.lexists(panels_dir):
        try:
            _assert_no_reparse_in_chain(panels_dir, pdir, "src/panels")
        except Exception:
            return out
    if panels_dir.is_dir():
        for fp in sorted(panels_dir.rglob("*")):
            if fp.is_file() and confined(fp, panels_dir, pdir) and fp.suffix.lower() in _FIG_SCRIPT_EXTS:
                out.append((fp.relative_to(pdir).as_posix(), fp))
    return out


def figure_script_binding_error(
    pdir: Path, fig_slug: str, script_rels: list, *, target_entries: list | None = None, all_entries: list | None = None
) -> str | None:
    """Verify bound --scripts include a real plotting entrypoint for the target figure (single-file or src/panels/<fig>/)."""
    matches_path, foreign_hits, _other_ids, short_prefix, conflicts = _figure_script_matcher(fig_slug, target_entries, all_entries)
    bad_foreign: set[str] = set()
    ambig_rels: list[str] = []
    for rel in script_rels:
        hits, ambig = foreign_hits(rel)
        bad_foreign.update(hits)
        if ambig:
            ambig_rels.append(rel)
    if bad_foreign:
        return f"--scripts 绑定的脚本指向其他目标图（{', '.join(sorted(bad_foreign))}），缺少图 {fig_slug} 的实际绘图入口脚本"
    if ambig_rels:
        peers = ", ".join(sorted([fig_slug, *conflicts]))
        return (
            f"--scripts 包含归属存在多源歧义的脚本（{', '.join(sorted(ambig_rels))}；"
            f"共享前缀 {short_prefix} 冲突目标: {peers}），请为图 {fig_slug} 使用显式消歧命名脚本"
        )
    if any(matches_path(rel) for rel in script_rels):
        return None
    dedicated = [rel for rel, _ in iter_figure_and_panel_scripts(pdir) if matches_path(rel)]
    if dedicated:
        return f"检测到目标图专属绘图脚本 {dedicated[0]}，--scripts 必须绑定匹配 {fig_slug} 的绘图入口脚本（不能只绑定共享主题/辅助脚本或其他脚本）"
    if all(_is_helper_stem(_script_path_tokens(rel)[1]) for rel in script_rels):
        return f"--scripts 仅绑定共享主题/辅助工具脚本（{', '.join(script_rels)}），缺少图 {fig_slug} 的实际绘图入口脚本"
    return None


def find_unreviewed_panel_scripts(
    pdir: Path, target_entries: list[dict[str, str]], all_entries: list[dict[str, str]], reviews: dict[str, Any]
) -> tuple[list[str], dict[str, list[str]]]:
    """Scan `src/panels/` for active target figures' unbound or multi-source-ambiguous panel scripts."""
    panels_dir = pdir / "src" / "panels"
    if not panels_dir.is_dir():
        return [], {}
    panel_files = [rel for rel, _ in iter_figure_and_panel_scripts(pdir) if rel.startswith("src/panels/")]
    if not panel_files:
        return [], {}
    matchers = {ent["fig_id"]: _figure_script_matcher(ent["fig_id"], target_entries, all_entries) for ent in target_entries}
    by_fig: dict[str, list[str]] = {}
    all_unreviewed: list[str] = []
    for rel in panel_files:
        matched_fid = next((fid for fid, (matches, *_rest) in matchers.items() if matches(rel)), None)
        if matched_fid is not None:
            rec = reviews.get(matched_fid) if isinstance(reviews.get(matched_fid), dict) else {}
            bound = rec.get("scripts") if isinstance(rec.get("scripts"), dict) else {}
            if rel not in bound:
                by_fig.setdefault(matched_fid, []).append(rel)
                all_unreviewed.append(rel)
            continue
        ambig_fids = [fid for fid, (_matches, foreign_hits, *_rest) in matchers.items() if foreign_hits(rel)[1]]
        if ambig_fids:
            all_unreviewed.append(rel)
            for fid in ambig_fids:
                by_fig.setdefault(fid, []).append(rel)
    return sorted(set(all_unreviewed)), by_fig
