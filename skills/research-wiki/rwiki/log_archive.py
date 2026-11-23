"""Append-only log.md parsing and cold monthly archival (`wiki/logs/YYYY-MM.md`)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import Config
from .errors import WikiError

LOG_HEADER = "# 操作日志"
LOG_HEADING_RE = re.compile(r"^## \[([^\]\n]+)\] (.*)$")
LOG_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})(?::(\d{2}))?\s*UTC$")
MONTHLY_LOG_RE = re.compile(r"^\d{4}-\d{2}\.md$")


def _parse_utc(raw_time: str) -> datetime | None:
    match = LOG_TIME_RE.match(raw_time.strip())
    if not match:
        return None
    date_part, hm_part, sec_part = match.groups()
    fmt = "%Y-%m-%d %H:%M:%S" if sec_part else "%Y-%m-%d %H:%M"
    stamp = f"{date_part} {hm_part}:{sec_part}" if sec_part else f"{date_part} {hm_part}"
    try:
        return datetime.strptime(stamp, fmt).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_log_entries(text: str, *, source: str = "log.md") -> list[dict]:
    """Parse chronological `## [timestamp] message` entries from a log Markdown file."""
    entries: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        match = LOG_HEADING_RE.match(line)
        if match:
            if current is not None:
                entries.append(current)
            raw_time = match.group(1).strip()
            dt = _parse_utc(raw_time)
            current = {
                "time": raw_time,
                "message": match.group(2),
                "dt": dt,
                "month": dt.strftime("%Y-%m") if dt else None,
                "source": source,
                "extra_lines": [],
            }
        elif current is not None:
            if line.strip() or current["extra_lines"]:
                current["extra_lines"].append(line)
    if current is not None:
        entries.append(current)
    for item in entries:
        while item["extra_lines"] and not item["extra_lines"][-1].strip():
            item["extra_lines"].pop()
    return entries


def read_all_log_entries(wiki_root: Path) -> list[dict]:
    """Read archived `logs/YYYY-MM.md` files (chronological) followed by active `log.md`."""
    entries: list[dict] = []
    logs_dir = wiki_root / "logs"
    if logs_dir.is_dir():
        for path in sorted(logs_dir.glob("*.md")):
            if not MONTHLY_LOG_RE.match(path.name):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            entries.extend(parse_log_entries(text, source=f"logs/{path.name}"))
    active = wiki_root / "log.md"
    if active.is_file():
        try:
            entries.extend(parse_log_entries(active.read_text(encoding="utf-8"), source="log.md"))
        except (OSError, UnicodeDecodeError):
            pass
    return entries


def _format_entry(entry: dict) -> str:
    lines = [f"## [{entry['time']}] {entry['message']}"]
    if entry.get("extra_lines"):
        lines.extend(entry["extra_lines"])
    return "\n".join(lines)


def _entry_key(entry: dict) -> tuple[str, str, tuple[str, ...]]:
    return (entry["time"], entry["message"], tuple(entry.get("extra_lines") or ()))


def _merge_monthly_entries(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """Merge incoming entries into existing monthly archive while preserving multiplicity.

    Same-minute duplicate entries inside `incoming` are all preserved (never dropped).
    If an entry already appears N times in `existing` and M times in `incoming`, we
    append all `incoming` entries beyond what was already present only when re-importing;
    for normal rotation from `log.md`, `existing` and `incoming` are disjoint and every
    incoming occurrence is appended. Result is stably sorted by UTC timestamp.
    """
    existing_counts: Counter[tuple[str, str, tuple[str, ...]]] = Counter(_entry_key(item) for item in existing)
    merged: list[dict] = list(existing)
    for item in incoming:
        key = _entry_key(item)
        if existing_counts[key] > 0:
            existing_counts[key] -= 1
            continue
        merged.append(item)
    sentinel = datetime.max.replace(tzinfo=timezone.utc)
    merged.sort(key=lambda item: (item.get("dt") is None, item.get("dt") or sentinel))
    return merged


def _plan_rotation(raw_text: str, *, keep_days: int, keep_entries: int, ref_now: datetime) -> tuple[list[dict], list[dict], dict[str, list[dict]], dict]:
    entries = parse_log_entries(raw_text, source="log.md")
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

    by_month: dict[str, list[dict]] = {}
    for entry in to_archive:
        by_month.setdefault(str(entry["month"]), []).append(entry)

    bytes_before = len(raw_text.encode("utf-8"))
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
        "bytes_after": bytes_before,
    }
    return to_archive, to_keep, by_month, plan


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
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 0:
        raise WikiError("keep_days 必须为非负整数")
    if isinstance(keep_entries, bool) or not isinstance(keep_entries, int) or keep_entries < 0:
        raise WikiError("keep_entries 必须为非负整数")

    root = config.wiki_root
    log_path = root / "log.md"
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    if not apply:
        if not log_path.is_file():
            raise WikiError("log.md 不存在")
        raw_text = log_path.read_text(encoding="utf-8")
        _, _, _, plan = _plan_rotation(raw_text, keep_days=keep_days, keep_entries=keep_entries, ref_now=ref_now)
        return plan

    from .asset_checkout import assert_writable
    from .store import guarded, save, vault_write_lock

    assert_writable(config)
    with vault_write_lock(root):
        if not log_path.is_file():
            raise WikiError("log.md 不存在")
        raw_text = log_path.read_text(encoding="utf-8")
        to_archive, to_keep, by_month, plan = _plan_rotation(
            raw_text, keep_days=keep_days, keep_entries=keep_entries, ref_now=ref_now
        )
        plan["dry_run"] = False
        if not to_archive:
            plan["applied"] = False
            plan["noop"] = True
            return plan

        logs_dir = root / "logs"
        created_logs_dir = not logs_dir.exists()
        month_paths = [logs_dir / f"{month}.md" for month in sorted(by_month)]

        try:
            with guarded(config, log_path, *month_paths):
                logs_dir.mkdir(parents=True, exist_ok=True)
                for month in sorted(by_month):
                    mpath = logs_dir / f"{month}.md"
                    existing = (
                        parse_log_entries(mpath.read_text(encoding="utf-8"), source=f"logs/{month}.md")
                        if mpath.is_file()
                        else []
                    )
                    merged = _merge_monthly_entries(existing, by_month[month])
                    blocks = [f"# 操作日志归档（{month}）"]
                    blocks.extend(_format_entry(item) for item in merged)
                    mpath.write_text("\n\n".join(blocks) + "\n", encoding="utf-8", newline="\n")

                header_lines = [LOG_HEADER, "<!-- 历史日志已按月归档至 logs/YYYY-MM.md -->"]
                new_blocks = ["\n".join(header_lines)]
                new_blocks.extend(_format_entry(item) for item in to_keep)
                new_log_text = "\n\n".join(new_blocks) + "\n"
                log_path.write_text(new_log_text, encoding="utf-8", newline="\n")
                save(config, f"rotate log.md: archived {len(to_archive)} entries to logs/")
        except BaseException:
            if created_logs_dir and logs_dir.is_dir() and not any(logs_dir.iterdir()):
                try:
                    logs_dir.rmdir()
                except OSError:
                    pass
            raise

        plan["applied"] = True
        plan["noop"] = False
        plan["bytes_after"] = len(log_path.read_bytes())
        return plan
