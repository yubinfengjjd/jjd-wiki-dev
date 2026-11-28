import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, RLock
from typing import Iterable

from .catalog import ARCHIVE_INDEX, build_archive_index, build_index
from .config import Config
from .errors import WikiError
from .process import run
from .read_cache import invalidate_cache, invalidate_page_cache, notify_live_indexes


_WRITE_LOCKS: dict[str, "_VaultWriteLock"] = {}
_WRITE_LOCKS_GUARD = Lock()
_INCREMENTAL_SAVE: ContextVar[tuple[set[Path], set[str]] | None] = ContextVar("rwiki_incremental_save", default=None)
_LOCK_WAIT_TIMEOUT_SEC = 120.0


def _resolve_git_meta_dir(root: Path) -> Path | None:
    """Return absolute `.git` dir for `root` if inside a Git repo (read-only, zero index touch)."""
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-dir"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            gdir = Path(proc.stdout.rstrip("\r\n"))
            if not gdir.is_absolute():
                gdir = (root / gdir).resolve()
            if gdir.is_dir():
                return gdir
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _vault_lock_file(root: Path) -> Path:
    """Store cross-process lock file in system temp dir (never inside Git worktree or `.git/`)."""
    canonical = os.path.normcase(os.path.abspath(str(Path(root).resolve())))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"rwiki-vault-{digest}.lock"


def _acquire_os_lock(fh, deadline: float) -> None:
    if os.name == "nt":
        import msvcrt

        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise WikiError("获取知识库跨进程写入锁超时，请稍后重试")
                time.sleep(0.015)
    else:
        import fcntl

        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise WikiError("获取知识库跨进程写入锁超时，请稍后重试")
                time.sleep(0.015)


def _release_os_lock(fh) -> None:
    try:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


class _VaultWriteLock:
    """Re-entrant cross-thread AND cross-process exclusive lock for one canonical vault root."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._rlock = RLock()
        self._owner_depth = 0
        self._owner_thread: int | None = None
        self._deferred_live_paths: set[str] = set()
        self._fh = None

    def is_held_by_current_thread(self) -> bool:
        return self._owner_depth > 0 and self._owner_thread == threading.get_ident()

    def defer_live_paths(self, rel_paths: Iterable[str]) -> None:
        for rel in rel_paths:
            if isinstance(rel, str) and rel.strip():
                self._deferred_live_paths.add(rel.replace("\\", "/").strip("/"))

    def snapshot_deferred_live_paths(self) -> set[str]:
        return set(self._deferred_live_paths)

    def restore_deferred_live_paths(self, snapshot: set[str]) -> None:
        self._deferred_live_paths = set(snapshot)

    def acquire(self, timeout_sec: float = _LOCK_WAIT_TIMEOUT_SEC, *, create_if_missing: bool = True) -> bool:
        """Acquire in-process RLock and OS file lock under one monotonic deadline.

        When `create_if_missing=False`, never creates a new lock file in a read-only vault:
        returns True if the OS lock was acquired (or already held by this thread), False if no lock file existed.
        """
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        remaining = max(0.0, deadline - time.monotonic())
        if not self._rlock.acquire(timeout=remaining):
            raise WikiError("获取知识库写入锁超时，请稍后重试")
        os_locked = False
        try:
            if self._owner_depth == 0:
                lock_path = _vault_lock_file(self._root)
                if not create_if_missing:
                    try:
                        fd = os.open(str(lock_path), os.O_RDWR)
                    except OSError:
                        self._owner_depth += 1
                        self._owner_thread = threading.get_ident()
                        return False
                    fh = os.fdopen(fd, "r+b")
                    try:
                        fh.seek(0, os.SEEK_END)
                        if fh.tell() == 0:
                            fh.close()
                            self._owner_depth += 1
                            self._owner_thread = threading.get_ident()
                            return False
                        _acquire_os_lock(fh, deadline)
                        self._fh = fh
                        os_locked = True
                    except BaseException:
                        fh.close()
                        raise
                else:
                    lock_path.parent.mkdir(parents=True, exist_ok=True)
                    fh = lock_path.open("a+b")
                    try:
                        fh.seek(0, os.SEEK_END)
                        if fh.tell() == 0:
                            fh.write(b"\0")
                            fh.flush()
                        _acquire_os_lock(fh, deadline)
                        self._fh = fh
                        os_locked = True
                    except BaseException:
                        fh.close()
                        raise
            else:
                os_locked = self._fh is not None
        except BaseException:
            self._rlock.release()
            raise
        self._owner_depth += 1
        self._owner_thread = threading.get_ident()
        return os_locked

    def release(self) -> None:
        deferred: tuple[str, ...] = ()
        self._owner_depth -= 1
        if self._owner_depth == 0:
            self._owner_thread = None
            if self._deferred_live_paths:
                deferred = tuple(sorted(self._deferred_live_paths))
                self._deferred_live_paths.clear()
            fh = self._fh
            self._fh = None
            if fh is not None:
                try:
                    _release_os_lock(fh)
                finally:
                    fh.close()
        self._rlock.release()
        # Flush deferred LiveIndex notifications strictly AFTER releasing both
        # the OS lock and in-process RLock so LiveIndex never inverts lock order.
        if deferred:
            notify_live_indexes(self._root, deferred)

    def __enter__(self) -> "_VaultWriteLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@contextmanager
def incremental_save_scope(only_refresh_paths: set[Path], deleted_pages: set[str]):
    """Scope save() inside this block to refresh facts & catalog only for the touched pages."""
    token = _INCREMENTAL_SAVE.set((only_refresh_paths, deleted_pages))
    try:
        yield
    finally:
        _INCREMENTAL_SAVE.reset(token)


def vault_write_lock(root: Path) -> _VaultWriteLock:
    """Process- and cross-process-wide re-entrant write lock for one canonical vault root.

    Every mutation path (server ``finish``, deletion, ``save``, ``log-rotate``, ``paper publish``)
    shares this lock, serializing reads, plans, file writes, and Git commits across threads and processes.
    """
    key = os.path.normcase(os.path.abspath(str(Path(root).resolve())))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = _WRITE_LOCKS[key] = _VaultWriteLock(Path(root))
        return lock


def defer_live_write(root: Path, rel_paths: Iterable[str]) -> bool:
    """If the current thread holds `vault_write_lock(root)`, queue `rel_paths` for post-release flush."""
    key = os.path.normcase(os.path.abspath(str(Path(root).resolve())))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
    if lock is not None and lock.is_held_by_current_thread():
        lock.defer_live_paths(rel_paths)
        return True
    return False


def _git_scope_info(wiki_root: Path) -> tuple[str, str] | None:
    """Return `(repo_top, repo_prefix)` for `wiki_root`, or None outside Git."""
    try:
        top_p = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        pref_p = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(wiki_root), "-c", "core.quotePath=false", "rev-parse", "--show-prefix"],
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
        if top_p.returncode == 0 and pref_p.returncode == 0 and top_p.stdout.strip():
            return top_p.stdout.rstrip("\r\n"), pref_p.stdout.rstrip("\r\n")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def staged_paths(wiki_root: Path) -> set[str] | None:
    """Wiki-relative paths currently staged in the Git index (None outside Git)."""
    try:
        out = git(wiki_root, "-c", "core.quotePath=false", "diff", "--cached", "--name-only",
                  "-z", "--relative", "--", ".")
    except (WikiError, OSError):
        return None
    return {name for name in out.split("\0") if name}


def head_revision(wiki_root: Path) -> str | None:
    try:
        return git(wiki_root, "rev-parse", "-q", "--verify", "HEAD").strip() or None
    except (WikiError, OSError):
        return None


def unstage_new(wiki_root: Path, before: set[str] | None) -> None:
    """Unstage everything a failed save staged, leaving earlier staging untouched."""
    if before is None:
        return
    after = staged_paths(wiki_root)
    if not after:
        return
    added = sorted(after - before)
    for start in range(0, len(added), 100):
        chunk = added[start:start + 100]
        try:
            git(wiki_root, "reset", "-q", "--", *chunk)
        except (WikiError, OSError):
            for name in chunk:
                try:
                    git(wiki_root, "reset", "-q", "--", name)
                except (WikiError, OSError):
                    pass


def git(wiki_root: Path, *args: str) -> str:
    return run(["git", "-C", str(wiki_root), *args], wiki_root).stdout


def current_branch(wiki_root: Path) -> str:
    """git < 2.22 lacks ``branch --show-current``; symbolic-ref covers older gits and unborn HEAD."""
    try:
        return git(wiki_root, "branch", "--show-current").strip()
    except WikiError:
        pass
    try:
        return git(wiki_root, "symbolic-ref", "--short", "HEAD").strip()
    except WikiError:
        return git(wiki_root, "rev-parse", "--abbrev-ref", "HEAD").strip()


@contextmanager
def guarded(config: Config, *paths: Path, restore_index: bool = True, is_committed=None):
    """Restore the listed files (plus index.md, index-archive.md, catalog.jsonl, and log.md) if the block fails.

    Unstages only paths newly staged during this block so earlier independent staging stays untouched.
    """
    root = config.wiki_root
    watched = {Path(p) for p in paths} | {root / "index.md", root / ARCHIVE_INDEX, root / "log.md", root / "catalog.jsonl"}
    with vault_write_lock(root) as lock:
        deferred_before = lock.snapshot_deferred_live_paths()
        saved = {p: p.read_bytes() if p.is_file() else None for p in watched}
        in_git = (root / ".git").exists() or _in_git(root)
        staged_before = staged_paths(root) if (in_git and restore_index) else None
        head_before = head_revision(root) if in_git else None
        try:
            yield
        except BaseException:
            committed = bool(is_committed()) if is_committed is not None else (in_git and head_revision(root) != head_before)
            if not committed:
                for path, data in saved.items():
                    if data is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(data)
                    invalidate_page_cache(path)
                if restore_index:
                    unstage_new(root, staged_before)
                # Discard deferred LiveIndex notifications from this rolled-back
                # transaction so uncommitted draft content never enters the SSE ring.
                lock.restore_deferred_live_paths(deferred_before)
            invalidate_cache(root)
            raise


def _in_git(root: Path) -> bool:
    return any((parent / ".git").exists() for parent in (Path(root).resolve(), *Path(root).resolve().parents))


PAGES_SHOWN = 20


def save_policy(branch: str) -> str:
    """单人仓库直接提交到当前分支，不再要求写入锁或 ghflow 任务元数据。"""
    return "plain"


def trailers(issue: int | None, agent: str | None, pages: list[str]) -> str:
    lines = [f"Issue: #{issue}"] if issue is not None else []
    if agent:
        lines.append(f"Agent: {agent}")
    shown = ", ".join(pages[:PAGES_SHOWN])
    if len(pages) > PAGES_SHOWN:
        shown += f" … (+{len(pages) - PAGES_SHOWN})"
    lines.append(f"Pages: {shown}")
    return "\n".join(lines)


def save(config: Config, message: str, *, only_refresh_paths: set[Path] | None = None,
         deleted_pages: set[str] | None = None) -> None:
    if only_refresh_paths is None and deleted_pages is None:
        scoped = _INCREMENTAL_SAVE.get()
        if scoped is not None:
            only_refresh_paths, deleted_pages = scoped
    with vault_write_lock(config.wiki_root):
        _save(config, message, only_refresh_paths=only_refresh_paths, deleted_pages=deleted_pages)


def _normalize_incremental_scope(
    root: Path,
    only_refresh_paths: set[Path] | None,
    deleted_pages: set[str] | None,
) -> tuple[set[Path] | None, set[str] | None]:
    """Validate and expand incremental save scope, falling back to full rebuild when cross-page facts may go stale."""
    if only_refresh_paths is None and deleted_pages is None:
        return None, None

    resolved_root = root.resolve()
    normalized_deleted = {
        str(dp).replace("\\", "/").lstrip("/")
        for dp in (deleted_pages or ())
        if str(dp).strip()
    }
    normalized_paths: set[Path] | None = None
    changed_rels: set[str] = set()
    if only_refresh_paths is not None:
        normalized_paths = set()
        for raw_p in only_refresh_paths:
            p = Path(raw_p)
            resolved_p = p.resolve() if p.is_absolute() else (resolved_root / p).resolve()
            if not resolved_p.is_relative_to(resolved_root):
                raise WikiError(f"only_refresh_paths 越出知识库目录: {raw_p}")
            normalized_paths.add(resolved_p)
            changed_rels.add(resolved_p.relative_to(resolved_root).as_posix())

    # Changes to sources/ or deletions of sources/interfaces/recipes can alter cross-page L0 items or many derived facts.
    if (
        any(rel.startswith(("sources/", "interfaces/")) for rel in changed_rels)
        or any(dp.startswith(("sources/", "interfaces/", "recipes/")) for dp in normalized_deleted)
    ):
        return None, None

    # Deleting a template or method can leave stale reverse links in interface/method/scenario/layout facts blocks.
    if normalized_paths is not None and any(
        dp.startswith(("templates/", "methods/", "layouts/")) for dp in normalized_deleted
    ):
        from .facts import FACT_DIRS

        deleted_stems = {Path(dp).stem for dp in normalized_deleted}
        needles = {dp.removesuffix(".md") for dp in normalized_deleted} | deleted_stems
        iface_dir = resolved_root / "interfaces"
        if iface_dir.is_dir():
            for iface_page in sorted(iface_dir.glob("*.md")):
                normalized_paths.add(iface_page.resolve())
        for folder in FACT_DIRS:
            folder_path = resolved_root / folder
            if not folder_path.is_dir():
                continue
            for candidate in sorted(folder_path.glob("*.md")):
                rcand = candidate.resolve()
                if rcand in normalized_paths:
                    continue
                try:
                    raw_text = rcand.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if any(needle and needle in raw_text for needle in needles):
                    normalized_paths.add(rcand)

    return normalized_paths, (normalized_deleted or None)


def _read_text_if_valid_utf8(path: Path) -> str | None:
    """Read UTF-8 text of a derived index file, returning None on absence or decode failure so `save` can rebuild it."""
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def _save(config: Config, message: str, *, only_refresh_paths: set[Path] | None = None,
          deleted_pages: set[str] | None = None) -> None:
    from .asset_checkout import assert_writable
    from .log_archive import _assert_no_git_operation_in_progress, reconcile_interrupted_rotation_for_writer

    assert_writable(config)
    root = config.wiki_root
    _assert_no_git_operation_in_progress(root)
    reconcile_interrupted_rotation_for_writer(config)

    from . import push_guard
    from .facts import refresh_facts
    from .finder import write_catalog
    from .read_cache import read_session

    agent = os.environ.get("RWIKI_AGENT")
    eff_refresh, eff_deleted = _normalize_incremental_scope(root, only_refresh_paths, deleted_pages)
    with read_session():
        if eff_refresh is None:
            refresh_facts(config)
        else:
            refresh_facts(config, only_paths=eff_refresh)
        index_text = build_index(root)
        if _read_text_if_valid_utf8(root / "index.md") != index_text:
            (root / "index.md").write_text(index_text, encoding="utf-8", newline="\n")
        archive_text = build_archive_index(root)
        archive_path = root / ARCHIVE_INDEX
        if archive_text:
            if _read_text_if_valid_utf8(archive_path) != archive_text:
                archive_path.write_text(archive_text, encoding="utf-8", newline="\n")
        elif archive_path.is_file():
            archive_path.unlink()
        if eff_refresh is None and eff_deleted is None:
            write_catalog(config)
        else:
            write_catalog(config, changed_paths=eff_refresh, deleted_pages=eff_deleted)

    # Every git mutation is pathspec-scoped to ``.`` — the working dir is wiki_root,
    # so ``.`` means the wiki subtree only. Unrelated staged/unstaged sibling work
    # in a larger repository stays untouched and uncommitted.
    scope = "."
    # 作者 2026-11-02：清理旧许可排除块，使知识源码与公开资源默认提交。
    push_guard.sync_ignore(root)
    push_guard.assert_no_sensitive_changes(root)
    if not git(root, "status", "--porcelain", "--", scope).strip():
        invalidate_cache(root)
        return
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with (root / "log.md").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"\n## [{timestamp}] {message}\n")
    git(root, "add", "-A", "--", scope)
    body = []
    if agent:
        pages = git(root, "-c", "core.quotePath=false", "diff", "--cached", "--name-only", "-z",
                    "--relative", "--", scope).split("\0")
        body = ["-m", trailers(None, agent, [page for page in pages if page])]
    git(root, "-c", "user.name=research-wiki", "-c", "user.email=research-wiki@localhost",
        "commit", "-m", message, *body, "--", scope)
    invalidate_cache(root)


def init(config: Config) -> None:
    root = config.wiki_root
    assets = Path(__file__).resolve().parents[1] / "assets"
    if root.exists() and any(root.iterdir()):
        for filename in ("AGENTS.md", "CLAUDE.md"):
            shutil.copyfile(assets / filename, root / filename)
        save(config, "update rules")
        return
    # v2 directories (sources/, recipes/, scenarios/) are created when their first page is written.
    for directory in ("layouts", "templates", "methods", "interfaces", "chart-types", "projects"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    for filename in ("AGENTS.md", "CLAUDE.md"):
        shutil.copyfile(assets / filename, root / filename)
    # verify/ holds the replay receipts and outputs that ready entries depend on: keep them in git.
    (root / ".gitignore").write_text("**/__pycache__/\n", encoding="utf-8", newline="\n")
    (root / "log.md").write_text("# 操作日志\n", encoding="utf-8", newline="\n")
    git(root, "init")
    save(config, "init")
