"""Monthly archive rotation and unified reading for wiki/log.md.

v5.8 P2 — Pragmatic, crash-safe log rotation for a local research Wiki:
- Lossless Markdown entry parsing (respecting fenced code blocks, preambles, and per-entry line endings).
- Atomic file replacement (`NamedTemporaryFile` + `fsync` + `os.replace`) with a compact per-vault
  transaction journal inside `.git/` so interrupted rotations recover cleanly without duplicate entries.
- Scoped Git commit (`git add` + `git commit --only -- log.md logs/YYYY-MM.md`) that leaves unrelated
  staged or unstaged files untouched.
- Unified chronological reading across `logs/YYYY-MM.md` + active `log.md` for `dream` and Web `/api/log`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .errors import WikiError

LOG_HEADER = "# 操作日志"
LOG_ARCHIVE_NOTE = "<!-- 历史日志已按月归档至 logs/YYYY-MM.md -->"
ENTRY_HEADING_RE = re.compile(r"^## \[([^\]]+)\]\s*(.*?)\s*$")
MONTHLY_LOG_RE = re.compile(r"^(\d{4}-\d{2})\.md$")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_ROTATION_RECEIPT_RE = re.compile(r"^rotate log\.md: archived \d+ entries to logs/$")

MAX_KEEP_DAYS = 36500
MAX_KEEP_ENTRIES = 100000
_ALLOWED_TX_STATUSES = frozenset({"in_progress"})
_GIT_IN_PROGRESS_FILES = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG")
_GIT_IN_PROGRESS_DIRS = ("rebase-merge", "rebase-apply", "sequencer")
_IN_ROTATION_COMMIT: ContextVar[bool] = ContextVar("rwiki_in_rotation_commit", default=False)
_READ_ERROR = object()


def _parse_utc(raw: str) -> datetime | None:
    text = raw.strip()
    if text.endswith(" UTC"):
        text = text[:-4].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _detect_eol(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    if "\n" in text:
        return "\n"
    if "\r" in text:
        return "\r"
    return "\n"


def _split_physical_lines(text: str) -> list[tuple[str, str]]:
    """Split text into `(content, eol)` preserving exact physical line terminators (`\\r\\n`, `\\n`, `\\r`)."""
    out: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        start = i
        while i < n and text[i] not in ("\r", "\n"):
            i += 1
        content = text[start:i]
        if i < n:
            if text[i] == "\r" and i + 1 < n and text[i + 1] == "\n":
                eol = "\r\n"
                i += 2
            else:
                eol = text[i]
                i += 1
        else:
            eol = ""
        out.append((content, eol))
    return out


def parse_log_document(text: str, *, source: str = "log.md") -> dict:
    """Parse a Markdown log document into `{preamble, eol, entries, has_unclosed_fence}` losslessly.

    - Ignores `## [...]` headings inside fenced code blocks (`` ``` `` / `~~~`).
    - Preserves whitespace-only body lines and exact per-entry physical line endings.
    """
    eol = _detect_eol(text)
    raw_lines = _split_physical_lines(text)
    preamble_lines: list[tuple[str, str]] = []
    entries: list[dict] = []
    current_lines: list[tuple[str, str]] | None = None
    current_meta: dict | None = None
    fence_char: str | None = None
    fence_len = 0

    def _flush() -> None:
        nonlocal current_lines, current_meta
        if current_meta is None or current_lines is None:
            return
        while len(current_lines) > 1 and current_lines[-1][0] == "":
            current_lines.pop()
        tail_eol = current_lines[-1][1] or eol
        parts = [current_lines[idx][0] + current_lines[idx][1] for idx in range(len(current_lines) - 1)]
        parts.append(current_lines[-1][0])
        raw_block = "".join(parts)
        extra_lines = [line for line, _ in current_lines[1:]]
        current_meta["raw_block"] = raw_block
        current_meta["tail_eol"] = tail_eol
        current_meta["extra_lines"] = extra_lines
        entries.append(current_meta)
        current_lines = None
        current_meta = None

    for line, line_eol in raw_lines:
        if fence_char is None:
            fm = _FENCE_OPEN_RE.match(line)
            if fm:
                marker, info = fm.group(1), fm.group(2)
                if marker[0] == "~" or "`" not in info:
                    fence_char = marker[0]
                    fence_len = len(marker)
                    if current_lines is not None:
                        current_lines.append((line, line_eol))
                    else:
                        preamble_lines.append((line, line_eol))
                    continue
        else:
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            if indent <= 3 and stripped.startswith(fence_char * fence_len):
                rest = stripped.lstrip(fence_char)
                if rest.strip() == "":
                    fence_char = None
                    fence_len = 0
            if current_lines is not None:
                current_lines.append((line, line_eol))
            else:
                preamble_lines.append((line, line_eol))
            continue

        m = ENTRY_HEADING_RE.match(line)
        if m:
            _flush()
            stamp = m.group(1).strip()
            msg = m.group(2).strip()
            dt = _parse_utc(stamp)
            current_meta = {
                "time": stamp,
                "message": msg,
                "dt": dt,
                "month": dt.strftime("%Y-%m") if dt else None,
                "source": source,
                "extra_lines": [],
            }
            current_lines = [(line, line_eol)]
        elif current_lines is not None:
            current_lines.append((line, line_eol))
        else:
            preamble_lines.append((line, line_eol))

    _flush()
    while preamble_lines and preamble_lines[-1][0] == "":
        preamble_lines.pop()
    preamble = "".join(c + le for c, le in preamble_lines).rstrip("\r\n")
    return {
        "preamble": preamble,
        "eol": eol,
        "entries": entries,
        "has_unclosed_fence": fence_char is not None,
    }


def parse_log_entries(text: str, *, source: str = "log.md") -> list[dict]:
    """Parse `## [YYYY-MM-DD HH:MM UTC] message` entries from a Markdown log file."""
    return parse_log_document(text, source=source)["entries"]


def _vault_key(wiki_root: Path) -> str:
    """Stable per-vault digest scoped to repo-relative prefix inside Git (or canonical path outside Git)."""
    from .store import _git_scope_info

    scope = _git_scope_info(wiki_root)
    if scope is not None:
        _, repo_prefix = scope
        canonical = f"prefix:{os.path.normcase(repo_prefix)}"
    else:
        canonical = os.path.normcase(os.path.abspath(str(Path(wiki_root).resolve())))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _rotate_tx_path(wiki_root: Path) -> Path:
    from .store import _resolve_git_meta_dir

    vkey = _vault_key(wiki_root)
    gdir = _resolve_git_meta_dir(wiki_root)
    if gdir is not None:
        return gdir / f".rwiki-log-rotate-tx-{vkey}.json"
    return Path(tempfile.gettempdir()) / f"rwiki-log-rotate-tx-{vkey}.json"


def _rotate_stage_dir(wiki_root: Path) -> Path | None:
    from .store import _resolve_git_meta_dir

    gdir = _resolve_git_meta_dir(wiki_root)
    if gdir is not None:
        return gdir / f".rwiki-log-stage-{_vault_key(wiki_root)}"
    return None


def _atomic_write_bytes(target: Path, data: bytes, *, stage_dir: Path | None = None) -> None:
    """Atomically write bytes via temp file + fsync + `os.replace`, staging in `.git/` when on the same volume."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = stage_dir if stage_dir is not None else target.parent
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=tmp_dir, prefix=f".rwiki-{target.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.replace(tmp_path, target)
            tmp_path = None
            return
        except OSError:
            if stage_dir is None:
                raise
            tmp_path.unlink(missing_ok=True)
            tmp_path = None
        # Cross-volume fallback: stage next to target
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=target.parent, prefix=".rwiki-tx-", suffix=".tmp", delete=False
        ) as fh2:
            tmp_path = Path(fh2.name)
            fh2.write(data)
            fh2.flush()
            os.fsync(fh2.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _cleanup_stage_dir(wiki_root: Path) -> None:
    sdir = _rotate_stage_dir(wiki_root)
    if sdir is not None and sdir.is_dir():
        shutil.rmtree(sdir, ignore_errors=True)


def _read_file_bytes_checked(path: Path) -> bytes | None | object:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return _READ_ERROR


def _parse_tx_bytes(raw: bytes | None | object) -> dict | None:
    if raw is None or raw is _READ_ERROR or not isinstance(raw, bytes):
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


def _is_valid_month_key(key: object) -> bool:
    if not isinstance(key, str) or not re.fullmatch(r"\d{4}-\d{2}", key):
        return False
    return 1 <= int(key[5:7]) <= 12


def _validate_tx_schema(wiki_root: Path | None, tx: dict) -> None:
    status = tx.get("status")
    if not isinstance(status, str) or status not in _ALLOWED_TX_STATUSES:
        raise WikiError(f"日志轮转事务日志状态非法或未知（status={status!r}），已拒绝自动处理")
    months_meta = tx.get("months")
    if not isinstance(months_meta, dict) or not months_meta:
        raise WikiError("日志轮转事务日志缺少月份元数据，已拒绝自动处理")
    for mkey, minfo in months_meta.items():
        if not _is_valid_month_key(mkey):
            raise WikiError(f"日志轮转事务日志包含非法月份键（{mkey!r}），已拒绝自动处理")
        if not isinstance(minfo, dict):
            raise WikiError(f"日志轮转事务日志月份条目结构非法（{mkey}），已拒绝自动处理")
        p_sha = minfo.get("post_sha256")
        if p_sha is not None and (not isinstance(p_sha, str) or not p_sha):
            raise WikiError(f"日志轮转事务日志月份目标摘要非法（{mkey}），已拒绝自动处理")
    post_months = tx.get("post_month_sha256")
    if post_months is not None:
        if not isinstance(post_months, dict) or set(post_months.keys()) != set(months_meta.keys()):
            raise WikiError("日志轮转事务日志月份键与目标摘要映射不一致，已拒绝自动处理")
        for mkey, pm_sha in post_months.items():
            if not isinstance(pm_sha, str) or not pm_sha or pm_sha != months_meta[mkey].get("post_sha256"):
                raise WikiError(f"日志轮转事务日志月份 {mkey} 目标摘要不一致，已拒绝自动处理")
    if not isinstance(tx.get("pre_log_sha256"), str) or not isinstance(tx.get("post_log_sha256"), str):
        raise WikiError("日志轮转事务日志缺少日志前后摘要，已拒绝自动处理")
    if wiki_root is not None and "vault_id" in tx:
        if tx.get("vault_id") != _vault_key(wiki_root):
            raise WikiError("日志轮转事务日志属于其他知识库目录，已拒绝跨目录处理")


def _decode_verified_tx_image(b64_val: object, want_sha: object, label: str) -> bytes:
    if not isinstance(b64_val, str) or not isinstance(want_sha, str) or not want_sha:
        raise WikiError(f"事务日志缺少 {label} 镜像，暂无法提供一致日志视图")
    try:
        raw = base64.b64decode(b64_val.encode("ascii"))
    except ValueError as exc:
        raise WikiError(f"事务日志 {label} 镜像解码失败") from exc
    if hashlib.sha256(raw).hexdigest() != want_sha:
        raise WikiError(f"事务日志 {label} 镜像哈希校验失败")
    return raw


def _read_month_bytes_map_checked(wiki_root: Path) -> tuple[dict[str, bytes], bool]:
    out: dict[str, bytes] = {}
    had_error = False
    logs_dir = wiki_root / "logs"
    if logs_dir.is_dir():
        try:
            paths = sorted(logs_dir.glob("*.md"))
        except OSError:
            return out, True
        for path in paths:
            if not MONTHLY_LOG_RE.match(path.name):
                continue
            data = _read_file_bytes_checked(path)
            if data is _READ_ERROR:
                had_error = True
            elif isinstance(data, bytes):
                out[path.stem] = data
    return out, had_error


def _resolve_tx_view(
    tx: dict | None,
    months_map: dict[str, bytes],
    active_bytes: bytes | None,
    *,
    wiki_root: Path | None = None,
    tx_raw: bytes | None | object = None,
) -> tuple[dict[str, bytes], bytes | None]:
    """Reconcile an in-progress crash journal in memory (strictly read-only, fail-closed on corruption/conflict)."""
    if tx_raw is _READ_ERROR:
        raise WikiError("日志轮转事务日志正被锁定或暂不可读，请稍后重试")
    if tx_raw is not None and tx is None:
        raise WikiError("日志轮转事务日志损坏，暂无法提供一致日志视图，请核查后重试")
    if tx is None:
        return months_map, active_bytes
    _validate_tx_schema(wiki_root, tx)
    months_meta: dict[str, dict] = tx["months"]
    cur_sha = hashlib.sha256(active_bytes).hexdigest() if active_bytes is not None else None

    if cur_sha is not None and cur_sha == tx.get("pre_log_sha256"):
        effective_months = dict(months_map)
        for month, minfo in months_meta.items():
            had_file = bool(minfo.get("had_file"))
            want_pre = minfo.get("pre_sha256")
            want_post = minfo.get("post_sha256")
            cur_mb = months_map.get(month)
            cur_msha = hashlib.sha256(cur_mb).hexdigest() if cur_mb is not None else None
            in_pre = (cur_mb is None and not had_file) or (had_file and cur_msha == want_pre)
            in_post = cur_msha is not None and cur_msha == want_post
            if not (in_pre or in_post):
                raise WikiError(f"未完成日志轮转的归档文件 logs/{month}.md 存在状态冲突，暂无法提供一致日志视图")
            if had_file:
                effective_months[month] = _decode_verified_tx_image(minfo.get("pre_bytes_b64"), want_pre, f"logs/{month}.md 原始")
            else:
                effective_months.pop(month, None)
        return effective_months, active_bytes

    if cur_sha is not None and cur_sha == tx.get("post_log_sha256"):
        effective_months = dict(months_map)
        for month, minfo in months_meta.items():
            had_file = bool(minfo.get("had_file"))
            want_pre = minfo.get("pre_sha256")
            want_post = minfo.get("post_sha256")
            cur_mb = effective_months.get(month)
            cur_msha = hashlib.sha256(cur_mb).hexdigest() if cur_mb is not None else None
            if cur_msha == want_post:
                continue
            post_b = _decode_verified_tx_image(minfo.get("post_bytes_b64"), want_post, f"logs/{month}.md 目标")
            in_pre_or_missing = cur_mb is None or (had_file and cur_msha == want_pre)
            if not in_pre_or_missing:
                raise WikiError(f"未完成日志轮转的归档文件 logs/{month}.md 存在冲突修改，暂无法提供一致日志视图")
            effective_months[month] = post_b
        return effective_months, active_bytes

    raise WikiError("存在状态冲突的未完成日志轮转事务，暂无法提供一致日志视图，请先恢复或核查")


def _read_active_tx_raw(wiki_root: Path) -> bytes | None | object:
    return _read_file_bytes_checked(_rotate_tx_path(wiki_root))


def _read_coherent_log_snapshot(wiki_root: Path) -> tuple[dict[str, bytes], bytes | None]:
    """Read `(months_bytes, active_log_bytes)` coherently under `vault_write_lock` without creating files in read-only vaults."""
    from .store import vault_write_lock

    lock = vault_write_lock(wiki_root)
    os_locked = lock.acquire(timeout_sec=15.0, create_if_missing=False)
    try:
        if os_locked:
            tx_raw = _read_active_tx_raw(wiki_root)
            active_bytes = _read_file_bytes_checked(wiki_root / "log.md")
            months_bytes, had_err = _read_month_bytes_map_checked(wiki_root)
            if tx_raw is _READ_ERROR or active_bytes is _READ_ERROR or had_err:
                raise WikiError("日志文件正被锁定或暂不可读，请稍后重试")
            if tx_raw is None:
                return months_bytes, active_bytes  # type: ignore[return-value]
            return _resolve_tx_view(_parse_tx_bytes(tx_raw), months_bytes, active_bytes, wiki_root=wiki_root, tx_raw=tx_raw)  # type: ignore[arg-type]

        # Read-only / fresh vault with no lock file yet: verify one stable read with zero disk writes.
        tx_1 = _read_active_tx_raw(wiki_root)
        active_1 = _read_file_bytes_checked(wiki_root / "log.md")
        months_1, err_m1 = _read_month_bytes_map_checked(wiki_root)
        active_2 = _read_file_bytes_checked(wiki_root / "log.md")
        tx_2 = _read_active_tx_raw(wiki_root)
        months_2, err_m2 = _read_month_bytes_map_checked(wiki_root)
        if (
            tx_1 is not _READ_ERROR and tx_2 is not _READ_ERROR
            and active_1 is not _READ_ERROR and active_2 is not _READ_ERROR
            and not err_m1 and not err_m2
            and tx_1 == tx_2 and active_1 == active_2 and months_1 == months_2
        ):
            if tx_1 is None:
                return months_1, active_1  # type: ignore[return-value]
            return _resolve_tx_view(_parse_tx_bytes(tx_1), months_1, active_1, wiki_root=wiki_root, tx_raw=tx_1)  # type: ignore[arg-type]
        raise WikiError("日志正在变更或被锁定，未能获取一致快照，请稍后重试")
    finally:
        lock.release()


def read_all_log_entries(wiki_root: Path) -> list[dict]:
    """Read archived `logs/YYYY-MM.md` files followed by active `log.md` from one coherent snapshot."""
    months_bytes, active_bytes = _read_coherent_log_snapshot(wiki_root)
    entries: list[dict] = []
    for month in sorted(months_bytes):
        try:
            text = months_bytes[month].decode("utf-8")
        except UnicodeDecodeError:
            continue
        entries.extend(parse_log_entries(text, source=f"logs/{month}.md"))
    if active_bytes is not None:
        try:
            entries.extend(parse_log_entries(active_bytes.decode("utf-8"), source="log.md"))
        except UnicodeDecodeError:
            pass
    return entries


def read_chronological_log_entries(wiki_root: Path, *, newest_first: bool = True) -> list[dict]:
    """Return all log entries sorted stably by UTC timestamp."""
    entries = read_all_log_entries(wiki_root)
    indexed = list(enumerate(entries))
    if newest_first:
        min_dt = datetime.min.replace(tzinfo=timezone.utc)
        indexed.sort(
            key=lambda pair: (pair[1].get("dt") is not None, pair[1].get("dt") or min_dt, pair[0]),
            reverse=True,
        )
    else:
        max_dt = datetime.max.replace(tzinfo=timezone.utc)
        indexed.sort(
            key=lambda pair: (pair[1].get("dt") is None, pair[1].get("dt") or max_dt, pair[0]),
        )
    return [item for _, item in indexed]


def _format_entry(entry: dict, *, eol: str = "\n") -> str:
    raw = entry.get("raw_block")
    if isinstance(raw, str) and raw:
        return raw
    lines = [f"## [{entry['time']}] {entry['message']}"]
    if entry.get("extra_lines"):
        lines.extend(entry["extra_lines"])
    return eol.join(lines)


def _format_entry_with_eol(entry: dict, *, eol: str = "\n") -> str:
    body = _format_entry(entry, eol=eol)
    tail_eol = entry.get("tail_eol")
    if isinstance(tail_eol, str) and tail_eol in ("\r\n", "\n", "\r"):
        return body + tail_eol
    return body + eol


def _merge_monthly_entries(existing: list[dict], incoming: list[dict]) -> list[dict]:
    merged: list[dict] = [*existing, *incoming]
    sentinel = datetime.max.replace(tzinfo=timezone.utc)
    merged.sort(key=lambda item: (item.get("dt") is None, item.get("dt") or sentinel))
    return merged


def _safe_record_separator(prev_rendered: str, doc_eol: str) -> str:
    if prev_rendered.endswith("\r") and not prev_rendered.endswith("\r\n") and doc_eol == "\n":
        return "\r"
    return doc_eol


def _render_active_log_text(preamble: str, to_keep: list[dict], *, eol: str = "\n", receipt_line: str | None = None) -> str:
    clean_pre = preamble.rstrip("\r\n")
    if not clean_pre:
        header_block = f"{LOG_HEADER}{eol}{LOG_ARCHIVE_NOTE}"
    elif LOG_ARCHIVE_NOTE in clean_pre:
        header_block = clean_pre
    else:
        header_block = f"{clean_pre}{eol}{LOG_ARCHIVE_NOTE}"
    out_parts = [header_block + eol]
    for item in to_keep:
        sep = _safe_record_separator(out_parts[-1], eol)
        out_parts.append(sep + _format_entry_with_eol(item, eol=eol))
    if receipt_line:
        sep = _safe_record_separator(out_parts[-1], eol)
        out_parts.append(sep + receipt_line + eol)
    return "".join(out_parts)


def _render_monthly_log_text(month: str, existing_preamble: str, merged: list[dict], *, eol: str = "\n") -> str:
    clean_pre = existing_preamble.rstrip("\r\n")
    header_block = clean_pre if clean_pre else f"# 操作日志归档（{month}）"
    out_parts = [header_block + eol]
    for item in merged:
        sep = _safe_record_separator(out_parts[-1], eol)
        out_parts.append(sep + _format_entry_with_eol(item, eol=eol))
    return "".join(out_parts)


def _plan_rotation(
    raw_bytes: bytes,
    *,
    keep_days: int,
    keep_entries: int,
    ref_now: datetime,
) -> tuple[str, str, list[dict], list[dict], dict[str, list[dict]], dict, bool]:
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WikiError("log.md 包含非法 UTF-8 字节，无法安全轮转；请先修复编码后重试") from exc

    doc = parse_log_document(raw_text, source="log.md")
    preamble = doc["preamble"]
    eol = doc["eol"]
    entries = doc["entries"]
    has_unclosed_fence = bool(doc["has_unclosed_fence"])

    cutoff = ref_now - timedelta(days=keep_days)
    total = len(entries)
    tail_start = max(0, total - keep_entries) if keep_entries > 0 else total

    to_archive: list[dict] = []
    to_keep: list[dict] = []
    for idx, entry in enumerate(entries):
        dt = entry.get("dt")
        in_tail = idx >= tail_start
        in_window = dt is not None and dt >= cutoff
        if in_tail or in_window or dt is None or not entry.get("month"):
            to_keep.append(entry)
        else:
            to_archive.append(entry)

    # Synthetic rotation receipts never self-trigger rotation when no ordinary entries qualify.
    if to_archive and all(_ROTATION_RECEIPT_RE.fullmatch(str(e.get("message") or "").strip()) for e in to_archive):
        to_archive = []
        to_keep = list(entries)

    by_month: dict[str, list[dict]] = {}
    for entry in to_archive:
        by_month.setdefault(str(entry["month"]), []).append(entry)

    bytes_before = len(raw_bytes)
    if to_archive:
        proj_stamp = ref_now.strftime("%Y-%m-%d %H:%M UTC")
        proj_receipt = f"## [{proj_stamp}] rotate log.md: archived {len(to_archive)} entries to logs/"
        projected_bytes_after = len(_render_active_log_text(preamble, to_keep, eol=eol, receipt_line=proj_receipt).encode("utf-8"))
    else:
        projected_bytes_after = bytes_before
    plan = {
        "applied": False,
        "dry_run": True,
        "noop": False,
        "total_active_entries": total,
        "archive_count": len(to_archive),
        "keep_count": len(to_keep),
        "keep_days": keep_days,
        "keep_entries": keep_entries,
        "months": {month: len(items) for month, items in sorted(by_month.items())},
        "bytes_before": bytes_before,
        "bytes_after": projected_bytes_after,
        "projected_bytes_after": projected_bytes_after,
    }
    return preamble, eol, to_archive, to_keep, by_month, plan, has_unclosed_fence


def _assert_no_git_operation_in_progress(wiki_root: Path) -> None:
    """Refuse rotation or save while an active Git merge/rebase/cherry-pick/revert/bisect OR unmerged conflict exists."""
    from .store import _git_scope_info, _resolve_git_meta_dir

    gdir = _resolve_git_meta_dir(wiki_root)
    if gdir is None:
        return
    active = [name for name in _GIT_IN_PROGRESS_FILES if (gdir / name).is_file()]
    active.extend(name for name in _GIT_IN_PROGRESS_DIRS if (gdir / name).is_dir())
    if active:
        raise WikiError(
            f"检测到 Git 仓库正处于未完成的操作中（{', '.join(active)}），已拒绝日志轮转或保存以防破坏当前合并或变基状态"
        )
    scope = _git_scope_info(wiki_root)
    if scope is not None:
        try:
            uproc = subprocess.run(
                ["git", "--no-optional-locks", "-C", scope[0], "-c", "core.quotePath=false", "ls-files", "--unmerged", "-z"],
                capture_output=True, timeout=15,
            )
            if uproc.returncode == 0 and uproc.stdout:
                raise WikiError("检测到 Git 索引存在未解决的合并冲突（unmerged 条目），请先解决冲突后再执行操作")
        except (OSError, subprocess.SubprocessError):
            pass


def _commit_rotation_scoped(config: Config, tx: dict, months: list[str]) -> None:
    """Commit ONLY `log.md` and target `logs/YYYY-MM.md` via `git commit --only` so unrelated staged files stay untouched."""
    from . import push_guard
    from .read_cache import invalidate_cache
    from .store import _git_scope_info, git, head_revision, trailers

    root = config.wiki_root
    _assert_no_git_operation_in_progress(root)
    tx_wiki_rels = ["log.md", *[f"logs/{m}.md" for m in sorted(months)]]
    try:
        push_guard.assert_no_sensitive_changes(root, paths=tx_wiki_rels)
    except TypeError:
        push_guard.assert_no_sensitive_changes(root)

    if _git_scope_info(root) is None:
        invalidate_cache(root)
        return

    status = git(root, "status", "--porcelain", "--", *tx_wiki_rels).strip()
    if not status:
        invalidate_cache(root)
        return

    commit_msg = str(tx.get("commit_message") or "rotate log.md: archived entries to logs/")
    body: list[str] = []
    agent = os.environ.get("RWIKI_AGENT")
    if agent:
        body = ["-m", trailers(None, agent, tx_wiki_rels)]
    # Snapshot existing index entries for `tx_wiki_rels` so a rejected hook restores prior staged bytes cleanly.
    has_head = head_revision(root) is not None
    pre_staged: dict[str, tuple[str, str]] = {}
    sp = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), "-c", "core.quotePath=false", "ls-files", "--stage", "-z", "--", *tx_wiki_rels],
        capture_output=True, timeout=15,
    )
    if sp.returncode == 0 and sp.stdout:
        for rec in sp.stdout.split(b"\x00"):
            if not rec or b"\t" not in rec:
                continue
            meta_b, path_b = rec.split(b"\t", 1)
            toks = meta_b.decode("ascii", errors="ignore").split()
            if len(toks) >= 3 and toks[2] == "0":
                pre_staged[path_b.decode("utf-8", errors="surrogateescape")] = (toks[0], toks[1])

    git(root, "add", "--", *tx_wiki_rels)
    try:
        commit_args = [
            "-c", "user.name=research-wiki",
            "-c", "user.email=research-wiki@localhost",
            "commit",
            *(["--only"] if has_head else []),
            "-m", commit_msg, *body, "--", *tx_wiki_rels,
        ]
        git(root, *commit_args)
    except BaseException:
        for rel in tx_wiki_rels:
            try:
                if rel in pre_staged:
                    mode, oid = pre_staged[rel]
                    git(root, "update-index", "--cacheinfo", f"{mode},{oid},{rel}")
                else:
                    git(root, "rm", "--cached", "-q", "--ignore-unmatch", "--", rel)
            except (WikiError, OSError):
                pass
        raise
    invalidate_cache(root)


def _rollback_written_files(written_files: dict[Path, tuple[bytes | None, bytes]], *, stage_dir: Path | None) -> bool:
    """Restore files written by this rotation only if their bytes still match what we wrote."""
    all_clean = True
    for path, (orig_bytes, written_bytes) in written_files.items():
        cur = _read_file_bytes_checked(path)
        if not isinstance(cur, bytes) or cur != written_bytes:
            all_clean = False
            continue
        try:
            if orig_bytes is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write_bytes(path, orig_bytes, stage_dir=stage_dir)
        except OSError:
            all_clean = False
    return all_clean


def _recover_interrupted_rotation(config: Config) -> bool:
    """Reconcile any interrupted rotation journal under `vault_write_lock`."""
    from .read_cache import invalidate_cache

    root = config.wiki_root
    tx_path = _rotate_tx_path(root)
    tx_raw = _read_file_bytes_checked(tx_path)
    if tx_raw is _READ_ERROR:
        raise WikiError("日志轮转事务日志正被锁定或暂不可读，已中止操作以防数据重复，请稍后重试")
    _cleanup_stage_dir(root)
    if tx_raw is None:
        return False

    _assert_no_git_operation_in_progress(root)
    tx = _parse_tx_bytes(tx_raw)
    if tx is None:
        raise WikiError("日志轮转事务日志损坏，已拒绝继续操作以防数据丢失，请人工核查事务日志文件")
    _validate_tx_schema(root, tx)

    log_path = root / "log.md"
    logs_dir = root / "logs"
    stage_dir = _rotate_stage_dir(root)
    cur_log = _read_file_bytes_checked(log_path)
    if cur_log is _READ_ERROR:
        raise WikiError("log.md 正被锁定或暂不可读，无法安全恢复日志轮转，请稍后重试")
    cur_log_sha = hashlib.sha256(cur_log).hexdigest() if isinstance(cur_log, bytes) else None
    months_dict: dict[str, dict] = tx["months"]
    sorted_months = sorted(months_dict)

    # Phase 1 recovery: active log.md was not updated yet -> restore/remove any already-written monthly files.
    if cur_log_sha is not None and cur_log_sha == tx.get("pre_log_sha256"):
        for month in sorted_months:
            minfo = months_dict[month]
            mpath = logs_dir / f"{month}.md"
            cur_m = _read_file_bytes_checked(mpath)
            if cur_m is _READ_ERROR:
                raise WikiError(f"恢复期间归档文件 logs/{month}.md 正被锁定或不可读，已保留事务日志")
            cur_msha = hashlib.sha256(cur_m).hexdigest() if isinstance(cur_m, bytes) else None
            had_file = bool(minfo.get("had_file"))
            if cur_msha == minfo.get("post_sha256"):
                if had_file:
                    pre_b = _decode_verified_tx_image(minfo.get("pre_bytes_b64"), minfo.get("pre_sha256"), f"logs/{month}.md 原始")
                    _atomic_write_bytes(mpath, pre_b, stage_dir=stage_dir)
                else:
                    mpath.unlink(missing_ok=True)
            elif (had_file and cur_msha != minfo.get("pre_sha256")) or (not had_file and cur_m is not None):
                raise WikiError(f"恢复期间检测到 logs/{month}.md 存在冲突修改，已保留现场与事务日志")
        if logs_dir.is_dir() and not any(logs_dir.iterdir()):
            try:
                logs_dir.rmdir()
            except OSError:
                pass
        tx_path.unlink(missing_ok=True)
        _cleanup_stage_dir(root)
        invalidate_cache(root)
        return False

    # Phase 2 recovery: active log.md already updated -> finish writing any missing monthly archives and commit.
    if cur_log_sha is not None and cur_log_sha == tx.get("post_log_sha256"):
        logs_dir.mkdir(parents=True, exist_ok=True)
        for month in sorted_months:
            minfo = months_dict[month]
            mpath = logs_dir / f"{month}.md"
            cur_m = _read_file_bytes_checked(mpath)
            if cur_m is _READ_ERROR:
                raise WikiError(f"恢复期间归档文件 logs/{month}.md 正被锁定或不可读，已保留事务日志")
            cur_msha = hashlib.sha256(cur_m).hexdigest() if isinstance(cur_m, bytes) else None
            if cur_msha == minfo.get("post_sha256"):
                continue
            had_file = bool(minfo.get("had_file"))
            if cur_m is None or (had_file and cur_msha == minfo.get("pre_sha256")):
                post_b = _decode_verified_tx_image(minfo.get("post_bytes_b64"), minfo.get("post_sha256"), f"logs/{month}.md 目标")
                _atomic_write_bytes(mpath, post_b, stage_dir=stage_dir)
            else:
                raise WikiError(f"恢复期间检测到 logs/{month}.md 存在冲突修改，已保留现场与事务日志")
        token = _IN_ROTATION_COMMIT.set(True)
        try:
            _commit_rotation_scoped(config, tx, sorted_months)
        finally:
            _IN_ROTATION_COMMIT.reset(token)
        tx_path.unlink(missing_ok=True)
        _cleanup_stage_dir(root)
        return True

    raise WikiError("检测到状态冲突的未完成日志轮转事务，已保留现场与事务日志以防重复或丢失，请人工核对 log.md 与 logs/")


def reconcile_interrupted_rotation_for_writer(config: Config) -> None:
    """Called by `store._save` under `vault_write_lock` so routine saves never commit half-applied rotations."""
    if _IN_ROTATION_COMMIT.get():
        return
    _recover_interrupted_rotation(config)


def rotate_log(
    config: Config,
    *,
    keep_days: int = 30,
    keep_entries: int = 100,
    apply: bool = False,
    now: datetime | None = None,
) -> dict:
    """Archive older `log.md` entries into `logs/YYYY-MM.md`.

    Defaults to dry-run (`apply=False`). Always retains at least `keep_entries`
    most recent entries plus any entry within `keep_days` of `now`, as well as
    any entry whose timestamp cannot be parsed as UTC.
    """
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 0 or keep_days > MAX_KEEP_DAYS:
        raise WikiError(f"keep_days 必须为 0 到 {MAX_KEEP_DAYS} 之间的整数")
    if isinstance(keep_entries, bool) or not isinstance(keep_entries, int) or keep_entries < 0 or keep_entries > MAX_KEEP_ENTRIES:
        raise WikiError(f"keep_entries 必须为 0 到 {MAX_KEEP_ENTRIES} 之间的整数")

    root = config.wiki_root
    log_path = root / "log.md"
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    if not apply:
        if not log_path.is_file():
            raise WikiError("log.md 不存在")
        try:
            raw_bytes = log_path.read_bytes()
        except OSError as exc:
            raise WikiError(f"读取 log.md 失败: {exc.strerror or type(exc).__name__}") from exc
        _, _, _, _, _, plan, has_unclosed = _plan_rotation(
            raw_bytes, keep_days=keep_days, keep_entries=keep_entries, ref_now=ref_now
        )
        if has_unclosed:
            plan["warning"] = "log.md 存在未闭合的 Markdown 代码围栏，--apply 前请先补齐围栏边界"
        return plan

    from .asset_checkout import assert_writable
    from .store import vault_write_lock

    assert_writable(config)
    with vault_write_lock(root):
        _assert_no_git_operation_in_progress(root)
        recovered_commit = _recover_interrupted_rotation(config)
        if not log_path.is_file():
            raise WikiError("log.md 不存在")
        try:
            raw_bytes = log_path.read_bytes()
        except OSError as exc:
            raise WikiError(f"读取 log.md 失败: {exc.strerror or type(exc).__name__}") from exc

        preamble, active_eol, to_archive, to_keep, by_month, plan, has_unclosed = _plan_rotation(
            raw_bytes, keep_days=keep_days, keep_entries=keep_entries, ref_now=ref_now
        )
        plan["dry_run"] = False
        if has_unclosed:
            raise WikiError("log.md 存在未闭合的 Markdown 代码围栏，为防止切分边界错位已拒绝轮转")
        if not to_archive:
            plan["applied"] = recovered_commit
            plan["recovered"] = recovered_commit
            plan["noop"] = not recovered_commit
            plan["bytes_after"] = len(raw_bytes)
            return plan

        sorted_months = sorted(by_month)
        logs_dir = root / "logs"
        created_logs_dir = not logs_dir.exists()
        stage_dir = _rotate_stage_dir(root)

        existing_docs: dict[str, tuple[bool, bytes | None, str, str, list[dict]]] = {}
        for month in sorted_months:
            mpath = logs_dir / f"{month}.md"
            if mpath.is_file():
                try:
                    mbytes = mpath.read_bytes()
                    mtext = mbytes.decode("utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise WikiError(f"归档日志 logs/{month}.md 读取或 UTF-8 解码失败，已中止轮转") from exc
                mdoc = parse_log_document(mtext, source=f"logs/{month}.md")
                if mdoc["has_unclosed_fence"]:
                    raise WikiError(f"归档日志 logs/{month}.md 存在未闭合的代码围栏，已中止轮转")
                existing_docs[month] = (True, mbytes, mdoc["preamble"], mdoc["eol"], mdoc["entries"])
            else:
                existing_docs[month] = (False, None, "", active_eol, [])

        rendered_months: dict[str, bytes] = {}
        for month in sorted_months:
            _had, _mbytes, m_pre, m_eol, m_entries = existing_docs[month]
            merged = _merge_monthly_entries(m_entries, by_month[month])
            rendered_months[month] = _render_monthly_log_text(month, m_pre, merged, eol=m_eol).encode("utf-8")

        commit_msg = f"rotate log.md: archived {len(to_archive)} entries to logs/"
        receipt_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        receipt_line = f"## [{receipt_stamp}] {commit_msg}"
        new_log_bytes = _render_active_log_text(
            preamble, to_keep, eol=active_eol, receipt_line=receipt_line
        ).encode("utf-8")

        pre_log_sha = hashlib.sha256(raw_bytes).hexdigest()
        post_log_sha = hashlib.sha256(new_log_bytes).hexdigest()
        tx_path = _rotate_tx_path(root)
        tx_payload: dict[str, object] = {
            "status": "in_progress",
            "vault_id": _vault_key(root),
            "pre_log_sha256": pre_log_sha,
            "pre_log_bytes_b64": base64.b64encode(raw_bytes).decode("ascii"),
            "post_log_sha256": post_log_sha,
            "post_log_bytes_b64": base64.b64encode(new_log_bytes).decode("ascii"),
            "post_month_sha256": {m: hashlib.sha256(b).hexdigest() for m, b in rendered_months.items()},
            "commit_message": commit_msg,
            "months": {
                month: {
                    "had_file": existing_docs[month][0],
                    "pre_sha256": (
                        hashlib.sha256(existing_docs[month][1]).hexdigest()
                        if existing_docs[month][1] is not None
                        else None
                    ),
                    "pre_bytes_b64": (
                        base64.b64encode(existing_docs[month][1]).decode("ascii")
                        if existing_docs[month][1] is not None
                        else None
                    ),
                    "post_sha256": hashlib.sha256(rendered_months[month]).hexdigest(),
                    "post_bytes_b64": base64.b64encode(rendered_months[month]).decode("ascii"),
                }
                for month in sorted_months
            },
        }

        written_files: dict[Path, tuple[bytes | None, bytes]] = {}
        try:
            _atomic_write_bytes(
                tx_path, (json.dumps(tx_payload, ensure_ascii=False) + "\n").encode("utf-8"), stage_dir=stage_dir
            )
            logs_dir.mkdir(parents=True, exist_ok=True)
            for month in sorted_months:
                mpath = logs_dir / f"{month}.md"
                _atomic_write_bytes(mpath, rendered_months[month], stage_dir=stage_dir)
                written_files[mpath] = (existing_docs[month][1], rendered_months[month])

            _atomic_write_bytes(log_path, new_log_bytes, stage_dir=stage_dir)
            written_files[log_path] = (raw_bytes, new_log_bytes)

            token = _IN_ROTATION_COMMIT.set(True)
            try:
                _commit_rotation_scoped(config, tx_payload, sorted_months)
            finally:
                _IN_ROTATION_COMMIT.reset(token)

            tx_path.unlink(missing_ok=True)
            _cleanup_stage_dir(root)
        except BaseException:
            if _rollback_written_files(written_files, stage_dir=stage_dir):
                tx_path.unlink(missing_ok=True)
                _cleanup_stage_dir(root)
                if created_logs_dir and logs_dir.is_dir() and not any(logs_dir.iterdir()):
                    try:
                        logs_dir.rmdir()
                    except OSError:
                        pass
            raise

        plan["applied"] = True
        plan["noop"] = False
        plan["bytes_after"] = len(new_log_bytes)
        return plan
