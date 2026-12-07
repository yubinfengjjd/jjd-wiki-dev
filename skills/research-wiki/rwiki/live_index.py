"""Item #76 live engine: ultra-low-latency incremental live index + SSE delta sync.

`WikiLiveIndex` keeps a memory-resident snapshot of `/api/pages` entries, the
live paper replication states (`sources_root/papers/*/paper.json`), and a
background git/lint health probe. A lightweight polling watcher (default 40 ms)
detects file additions, deletions and in-place edits; an 80 ms trailing debounce
coalesces bursts into a single `page_upsert`/`page_delete`/`paper_update` SSE
delta frame, each strictly under 4096 bytes. Everything is rebuilt
incrementally: only the changed page is re-parsed, never the whole vault.
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import secrets
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .catalog import PAGE_DIRS
from .config import Config
from .errors import WikiError
from .paper import _resolve_main_pdf
from .paper_workflow import RUBRIC_VERSION, _REQUIRED_PARSE_FILES, _target_figure_entries
from .pages import read_page
from .read_cache import invalidate_page_cache, read_session, register_live_index

_SSE_BUDGET = 3800
_SSE_HARD_LIMIT = 4096
_EVENT_RING = 128
_SUB_QUEUE = 256
_HEALTH_INTERVAL_S = 30.0
_GIT_REFRESH_INTERVAL_S = 120.0
_IDLE_WATCH_SAFETY_S = 5.0
_MAX_FLUSH_DELAY_S = 0.25
_GIT_TIMEOUT_S = 3

# Windows kernel directory-change watcher (0% idle CPU, <1 ms wake on file writes).
if os.name == "nt":
    from ctypes import wintypes

    _k32 = ctypes.windll.kernel32
    _k32.FindFirstChangeNotificationW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
    _k32.FindFirstChangeNotificationW.restype = wintypes.HANDLE
    _k32.FindNextChangeNotification.argtypes = [wintypes.HANDLE]
    _k32.FindNextChangeNotification.restype = wintypes.BOOL
    _k32.FindCloseChangeNotification.argtypes = [wintypes.HANDLE]
    _k32.FindCloseChangeNotification.restype = wintypes.BOOL
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateEventW.restype = wintypes.HANDLE
    _k32.SetEvent.argtypes = [wintypes.HANDLE]
    _k32.SetEvent.restype = wintypes.BOOL
    _k32.ResetEvent.argtypes = [wintypes.HANDLE]
    _k32.ResetEvent.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    _k32.WaitForMultipleObjects.restype = wintypes.DWORD

    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _WIN_NOTIFY_MASK = 0x0001 | 0x0002 | 0x0008 | 0x0010  # FILE_NAME | DIR_NAME | SIZE | LAST_WRITE
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102


class _WinDirWatcher:
    """Zero-CPU blocking OS directory watcher for Windows using FindFirstChangeNotificationW.

    Supports logical `root_groups` mapping a canonical root key (e.g. `wiki_root` or
    `gallery_root`) to one or more `(dir_path, watch_subtree)` targets. A root is reported
    as covered ONLY when every target in its group succeeded in registering AND remains
    armed (any `FindFirstChangeNotificationW` or `FindNextChangeNotification` failure
    immediately revokes coverage for affected roots so callers fall back to stat scans).
    """

    def __init__(
        self,
        dirs: Iterable[Path | tuple[Path, bool]] = (),
        *,
        root_groups: dict[Path, list[tuple[Path, bool]]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self._wake_handle: int | None = None
        self._dir_handles: list[int] = []
        self._handle_groups: dict[int, set[str]] = {}
        self._watched_dirs: set[str] = set()
        if os.name != "nt":
            return
        wake = _k32.CreateEventW(None, True, False, None)
        if not wake or wake == _INVALID_HANDLE:
            return

        # Build deduplicated watch targets: (norm_dir, subtree) -> (resolved_str, set[group_key])
        targets: dict[tuple[str, bool], tuple[str, set[str]]] = {}
        group_required: dict[str, set[tuple[str, bool]]] = {}

        def _add_target(p: Path, subtree: bool, group_key: str | None) -> bool:
            try:
                resolved = str(Path(p).resolve())
            except OSError:
                return False
            if not os.path.isdir(resolved):
                return False
            tkey = (os.path.normcase(resolved), bool(subtree))
            entry = targets.get(tkey)
            if entry is None:
                entry = (resolved, set())
                targets[tkey] = entry
            if group_key is not None:
                entry[1].add(group_key)
                group_required.setdefault(group_key, set()).add(tkey)
            return True

        failed_groups: set[str] = set()
        if root_groups is not None:
            for root_path, specs in root_groups.items():
                try:
                    gkey = os.path.normcase(str(Path(root_path).resolve()))
                except OSError:
                    continue
                if not specs:
                    failed_groups.add(gkey)
                    continue
                for target_path, subtree in specs:
                    if not _add_target(target_path, subtree, gkey):
                        failed_groups.add(gkey)
        for item in dirs:
            if isinstance(item, tuple):
                p, subtree = item
            else:
                p, subtree = item, True
            try:
                gkey = os.path.normcase(str(Path(p).resolve()))
            except OSError:
                continue
            if not _add_target(p, subtree, gkey if root_groups is None else None):
                if root_groups is None:
                    failed_groups.add(gkey)

        handles: list[int] = []
        handle_groups: dict[int, set[str]] = {}
        registered_targets: set[tuple[str, bool]] = set()
        for tkey, (resolved, gkeys) in targets.items():
            _, subtree = tkey
            h = _k32.FindFirstChangeNotificationW(resolved, bool(subtree), _WIN_NOTIFY_MASK)
            if h and h != _INVALID_HANDLE:
                handles.append(h)
                handle_groups[h] = set(gkeys)
                registered_targets.add(tkey)
            else:
                failed_groups.update(gkeys)

        if not handles:
            _k32.CloseHandle(wake)
            return

        covered: set[str] = set()
        for gkey, req_tkeys in group_required.items():
            if gkey not in failed_groups and req_tkeys and req_tkeys.issubset(registered_targets):
                covered.add(gkey)

        self._wake_handle = wake
        self._dir_handles = handles
        self._handle_groups = handle_groups
        self._watched_dirs = covered

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._wake_handle and self._dir_handles and not self._closed)

    def covers(self, path: Path) -> bool:
        try:
            key = os.path.normcase(str(Path(path).resolve()))
        except OSError:
            return False
        with self._lock:
            return not self._closed and key in self._watched_dirs

    def poll_fs_dirty(self) -> bool:
        """Non-blocking (0ms) read-only kernel peek: True if any watched directory handle is signaled.

        Only the watcher thread calls FindNextChangeNotification to re-arm handles, avoiding cross-thread races.
        """
        with self._lock:
            if self._closed or not self._dir_handles:
                return True
            handles = list(self._dir_handles)
        n = len(handles)
        arr = (wintypes.HANDLE * n)(*handles)
        res = _k32.WaitForMultipleObjects(n, arr, False, 0)
        return res != _WAIT_TIMEOUT

    def wake(self) -> None:
        with self._lock:
            if not self._closed and self._wake_handle:
                _k32.SetEvent(self._wake_handle)

    def _revoke_handle_locked(self, h: int) -> None:
        if h in self._dir_handles:
            self._dir_handles.remove(h)
        groups = self._handle_groups.pop(h, set())
        self._watched_dirs.difference_update(groups)
        try:
            _k32.FindCloseChangeNotification(h)
        except Exception:
            pass

    def wait(self, timeout_s: float) -> str:
        """Return 'wake', 'fs', or 'timeout'."""
        with self._lock:
            if self._closed or not self._wake_handle or not self._dir_handles:
                return "timeout"
            all_handles = [self._wake_handle, *self._dir_handles]
        n = len(all_handles)
        arr = (wintypes.HANDLE * n)(*all_handles)
        ms = max(1, int(round(timeout_s * 1000)))
        res = _k32.WaitForMultipleObjects(n, arr, False, ms)
        if res == _WAIT_TIMEOUT:
            return "timeout"
        idx = res - _WAIT_OBJECT_0
        if idx == 0:
            with self._lock:
                if not self._closed and self._wake_handle:
                    _k32.ResetEvent(self._wake_handle)
            return "wake"
        if 1 <= idx < n:
            fired = all_handles[idx]
            with self._lock:
                if not self._closed and fired in self._dir_handles:
                    if not _k32.FindNextChangeNotification(fired):
                        self._revoke_handle_locked(fired)
            return "fs"
        return "timeout"

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._watched_dirs.clear()
            self._handle_groups.clear()
            for h in self._dir_handles:
                try:
                    _k32.FindCloseChangeNotification(h)
                except Exception:
                    pass
            self._dir_handles.clear()
            if self._wake_handle:
                try:
                    _k32.SetEvent(self._wake_handle)
                    _k32.CloseHandle(self._wake_handle)
                except Exception:
                    pass
                self._wake_handle = None

# Page dirs that may carry an asset sibling dir (`<dir>/<id>/`) with companion
# files the index tracks. Companion changes re-parse only `<dir>/<id>.md`.
_ASSET_PAGE_DIRS = frozenset({"templates", "methods", "layouts", "recipes"})
_TRACKED_ASSET_FILES = {
    "templates": ("spec.json", "preview.png"),
    "methods": ("panel-manifest.yaml",),
    "layouts": ("thumb.png",),
    "recipes": ("preview.png",),
}
_CURATION_FILE = "sources/figureya-curation.json"
_PAPER_KEY_PREFIX = "paper::"

_DIR_ORDER = {name: i for i, name in enumerate(PAGE_DIRS)}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _page_order_key(rel: str) -> tuple[int, str]:
    top = rel.split("/", 1)[0]
    return (_DIR_ORDER.get(top, 99), rel)


class _Subscriber:
    """One SSE consumer. `start_rev` partitions replay (ring) vs live (queue).

    `on_frame` (optional) is invoked synchronously from the watcher thread with
    each encoded frame; wire it to `loop.call_soon_threadsafe` for asyncio.
    """

    __slots__ = ("queue", "start_rev", "on_frame")

    def __init__(self, on_frame: Callable[[bytes], None] | None = None) -> None:
        self.queue: queue.Queue[bytes] = queue.Queue(maxsize=_SUB_QUEUE)
        self.start_rev: int = 0
        self.on_frame = on_frame

    def push(self, frame: bytes) -> None:
        if self.on_frame is not None:
            try:
                self.on_frame(frame)
            except Exception:
                pass
            return
        try:
            self.queue.put_nowait(frame)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(frame)
            except queue.Full:
                pass


class WikiLiveIndex:
    """Memory-resident incremental index for pages, live papers and health."""

    def __init__(
        self,
        config: Config,
        page_builder: Callable[[Path, dict], dict | None],
        all_pages_builder: Callable[[], list[dict]],
        *,
        debounce_ms: int = 80,
        poll_interval_s: float | None = None,
        start_threads: bool = True,
    ) -> None:
        self.config = config
        self.wiki_root = Path(config.wiki_root).resolve()
        self._page_builder = page_builder
        self._all_pages_builder = all_pages_builder
        self.debounce_s = max(0.0, debounce_ms / 1000.0)
        self._explicit_poll = poll_interval_s is not None
        self.poll_interval_s = max(0.01, 0.5 if poll_interval_s is None else poll_interval_s)

        self.rev = 0
        self._content_rev = 0
        self._fs_epoch = 0
        self.instance_id = secrets.token_hex(4)
        self.lock = threading.RLock()
        self.pages_by_path: dict[str, dict] = {}
        self.pages_json_bytes: bytes = b"[]"
        self.live_papers: dict[str, dict] = {}
        self.health_snapshot: dict[str, Any] = {
            "git": {"available": False, "branch": "", "local_head": "", "short_head": "",
                    "remote_head": "", "ahead": 0, "behind": 0, "dirty_count": 0, "synced": False},
            "lint": {"ok": True, "error_count": 0, "warning_count": 0, "sample": []},
            "computed_at": "",
            "rev": 0,
        }
        self.event_ring: deque[dict] = deque(maxlen=_EVENT_RING)
        self.subscribers: set[_Subscriber] = set()

        self._file_mtimes: dict[str, tuple[int, int]] = {}
        self._dir_mtimes: dict[str, int] = {}
        self._known_names: dict[str, set[str]] = {}
        self._hidden: set[str] = set()
        self._impl_status: dict[str, tuple[tuple, int]] = {}
        self._galleries: list[tuple[str, dict]] = []
        self._ops_snapshot: dict[str, Any] = {}
        self._ops_json_bytes: bytes = b"{}"
        self._ops_etag: str = '"ops-rev-0-"'
        self._is_light_profile: bool = False

        self._pending_changed: set[str] = set()
        self._pending_deleted: set[str] = set()
        self._deadline: float | None = None
        self._first_seen: float | None = None
        self._poll_lock = threading.Lock()
        self._built = False
        self._build_lock = threading.Lock()
        self._apply_inflight = 0

        self._stop = threading.Event()
        self._watch_event = threading.Event()
        self._health_event = threading.Event()
        self._win_watcher: _WinDirWatcher | None = None
        self._threads: list[threading.Thread] = []

        # Stat-only baseline: the full page build is deferred to _ensure_built so
        # constructing the app never runs evidence checks for light listings.
        self._prime_mtimes()
        register_live_index(self)
        if start_threads:
            self.start()

    # ---------- lifecycle ----------

    def start(self) -> None:
        with self.lock:
            if self._threads:
                return
            self._stop.clear()
            watch = threading.Thread(target=self._watch_loop, name="rwiki-live-watch", daemon=True)
            health = threading.Thread(target=self._health_loop, name="rwiki-live-health", daemon=True)
            self._threads = [watch, health]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._watch_event.set()
        watcher = self._win_watcher
        if watcher is not None:
            watcher.wake()
        self._health_event.set()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=5.0)
        self._threads = []
        if watcher is not None:
            watcher.close()
            self._win_watcher = None
        with self.lock:
            self.subscribers.clear()

    def threads_running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    # ---------- initial build ----------

    def _prime_mtimes(self) -> None:
        """Stat-only baseline for the watcher; performs zero page/evidence reads."""
        try:
            files, dirs = self._collect_tracked()
        except Exception:
            files, dirs = {}, {}
        self._file_mtimes = files
        self._dir_mtimes = dirs

    def _ensure_built(self) -> None:
        """Run the full-vault build once, lazily — never while holding vault_write_lock."""
        if self._built:
            return
        with self._build_lock:
            if not self._built:
                self._initial_build()

    def _initial_build(self) -> None:
        from .store import vault_write_lock
        with vault_write_lock(self.wiki_root), read_session():
            entries = self._all_pages_builder()
        with self.lock:
            for entry in entries:
                path = entry.get("path")
                if isinstance(path, str) and path:
                    self.pages_by_path[path] = entry
            self._refresh_hidden_locked()
            self._galleries = self._scan_galleries()
            self.live_papers = self._scan_live_papers()
            with self._poll_lock:
                files, dirs = self._collect_tracked()
                self._file_mtimes = files
                self._dir_mtimes = dirs
            self._rebuild_pages_json_locked()
            self.rev += 1
            self._set_ops_snapshot_locked(self.build_ops_snapshot())
            self._built = True

    # ---------- tracked-file scanning ----------

    def _papers_root(self) -> Path | None:
        sources = getattr(self.config, "sources_root", None)
        if not sources:
            return None
        root = Path(sources).resolve() / "papers"
        return root if root.is_dir() else None

    def _stat_file(self, p: str | Path) -> tuple[int, int] | None:
        try:
            st = os.stat(p)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _dir_mtime(self, p: str | Path) -> int | None:
        try:
            st = os.stat(p)
        except OSError:
            return None
        return st.st_mtime_ns if stat.S_ISDIR(st.st_mode) else None

    def _scandir_names(self, dpath: str | Path, suffix: str | None = None) -> set[str]:
        names: set[str] = set()
        try:
            with os.scandir(dpath) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    if suffix is not None and not entry.name.endswith(suffix):
                        continue
                    try:
                        if entry.is_file(follow_symlinks=True):
                            names.add(entry.name)
                    except OSError:
                        continue
        except OSError:
            pass
        return names

    def _scan_asset_dir(self, top: str, dname: str, dpath: str,
                        files: dict[str, tuple[int, int]], dirs: dict[str, int]) -> None:
        """Track companion files under `<top>/<dname>/` (and `notes/` for methods)."""
        key = f"{top}/{dname}"
        dmt = self._dir_mtime(dpath)
        if dmt is None:
            return
        dirs[key] = dmt
        wanted = _TRACKED_ASSET_FILES.get(top, ())
        known_key = f"asset:{key}"
        if self._dir_mtimes.get(key) != dmt or known_key not in self._known_names:
            known: set[str] = set()
            for name in wanted:
                try:
                    st = os.stat(os.path.join(dpath, name))
                    if stat.S_ISREG(st.st_mode):
                        known.add(name)
                except OSError:
                    continue
            self._known_names[known_key] = known
        else:
            known = self._known_names[known_key]
        for name in known:
            sig = self._stat_file(os.path.join(dpath, name))
            if sig is not None:
                files[f"{key}/{name}"] = sig
        if top == "methods":
            notes_dir = os.path.join(dpath, "notes")
            nmt = self._dir_mtime(notes_dir)
            if nmt is not None:
                nkey = f"{key}/notes"
                dirs[nkey] = nmt
                if self._dir_mtimes.get(nkey) != nmt or nkey not in self._known_names:
                    self._known_names[nkey] = self._scandir_names(notes_dir, ".md")
                for name in self._known_names[nkey]:
                    sig = self._stat_file(os.path.join(notes_dir, name))
                    if sig is not None:
                        files[f"{nkey}/{name}"] = sig

    def _collect_tracked(self) -> tuple[dict[str, tuple[int, int]], dict[str, int]]:
        files: dict[str, tuple[int, int]] = {}
        dirs: dict[str, int] = {}
        root_str = str(self.wiki_root)
        for top in PAGE_DIRS:
            dpath = os.path.join(root_str, top)
            dmt = self._dir_mtime(dpath)
            if dmt is None:
                self._known_names.pop(top, None)
                continue
            dirs[top] = dmt
            if self._dir_mtimes.get(top) != dmt or top not in self._known_names:
                names = self._scandir_names(dpath, ".md")
                self._known_names[top] = names
                if top in _ASSET_PAGE_DIRS:
                    asset_names: set[str] = set()
                    try:
                        with os.scandir(dpath) as it:
                            for entry in it:
                                if entry.name.startswith("."):
                                    continue
                                try:
                                    if entry.is_dir(follow_symlinks=True):
                                        asset_names.add(entry.name)
                                except OSError:
                                    continue
                    except OSError:
                        pass
                    self._known_names[f"dirs:{top}"] = asset_names
            else:
                names = self._known_names[top]
            if top in _ASSET_PAGE_DIRS:
                for dname in self._known_names.get(f"dirs:{top}", set()):
                    self._scan_asset_dir(top, dname, os.path.join(dpath, dname), files, dirs)
            for name in names:
                sig = self._stat_file(os.path.join(dpath, name))
                if sig is not None:
                    files[f"{top}/{name}"] = sig
        cur = os.path.join(root_str, _CURATION_FILE)
        sig = self._stat_file(cur)
        if sig is not None:
            files[_CURATION_FILE] = sig
        papers = self._papers_root()
        if papers is not None:
            papers_str = str(papers)
            pmt = self._dir_mtime(papers_str)
            if pmt is not None:
                dirs["@papers"] = pmt
                if self._dir_mtimes.get("@papers") != pmt or "@papers" not in self._known_names:
                    sub: set[str] = set()
                    try:
                        with os.scandir(papers_str) as it:
                            for entry in it:
                                if entry.name.startswith("."):
                                    continue
                                try:
                                    if entry.is_dir(follow_symlinks=True):
                                        sub.add(entry.name)
                                except OSError:
                                    continue
                    except OSError:
                        pass
                    self._known_names["@papers"] = sub
                for pid in self._known_names["@papers"]:
                    pdir = os.path.join(papers_str, pid)
                    dmt = self._dir_mtime(pdir)
                    if dmt is not None:
                        dirs[f"@papers/{pid}"] = dmt
                    sig = self._stat_file(os.path.join(pdir, "paper.json"))
                    if sig is not None:
                        files[f"{_PAPER_KEY_PREFIX}{pid}"] = sig
        return files, dirs

    def _poll_once(self) -> tuple[set[str], set[str]]:
        with self._poll_lock:
            files, dirs = self._collect_tracked()
            changed = {key for key, sig in files.items() if self._file_mtimes.get(key) != sig}
            deleted = {key for key in self._file_mtimes if key not in files}
            self._file_mtimes = files
            self._dir_mtimes = dirs
            return changed, deleted

    def has_pending_writes(self) -> bool:
        with self.lock:
            return bool(self._pending_changed or self._pending_deleted or self._apply_inflight)

    def is_hot(self) -> bool:
        return self._built and self.threads_running() and not self.has_pending_writes()

    def is_light_profile(self) -> bool:
        return self._is_light_profile

    def sync_once(self, force: bool = False) -> None:
        """Synchronous freshness pass; skipped on hot path when background watcher is active and idle."""
        self._ensure_built()
        if not force and self.threads_running() and not self.has_pending_writes():
            return
        # Wait out an in-flight watcher apply so this read lands after it.
        wait_deadline = time.monotonic() + 5.0
        while self._apply_inflight and time.monotonic() < wait_deadline:
            time.sleep(0.005)
        # Loop: the watcher may merge a just-polled change into _pending_* while
        # we drain; a second pass flushes that interleave too.
        for _ in range(3):
            try:
                changed, deleted = self._poll_once()
            except Exception:
                changed, deleted = set(), set()
            now = time.monotonic()
            with self.lock:
                if changed or deleted:
                    self._pending_changed |= changed
                    self._pending_deleted |= deleted
                    if self._first_seen is None:
                        self._first_seen = now
                pending = bool(self._pending_changed or self._pending_deleted)
                if pending:
                    self._deadline = now
            if not pending:
                break
            self._drain_pending()
        # An apply triggered mid-drain must land before we report fresh data.
        while self._apply_inflight and time.monotonic() < wait_deadline:
            time.sleep(0.005)

    # ---------- watch loop ----------

    def _build_win_watcher(self) -> tuple[_WinDirWatcher | None, frozenset[str]]:
        if os.name != "nt":
            return None, frozenset()
        # Watch wiki_root non-recursively + each existing PAGE_DIR recursively so `.git/`
        # is never locked by a subtree change-notification handle on Windows.
        wiki_targets: list[tuple[Path, bool]] = [(self.wiki_root, False)]
        existing_page_dirs: set[str] = set()
        for top in PAGE_DIRS:
            sub = self.wiki_root / top
            if sub.is_dir():
                wiki_targets.append((sub, True))
                existing_page_dirs.add(top)
        root_groups: dict[Path, list[tuple[Path, bool]]] = {self.wiki_root: wiki_targets}
        gal_root = getattr(self.config, "gallery_root", None)
        if gal_root:
            gp = Path(gal_root)
            if gp.is_dir():
                root_groups[gp] = [(gp, True)]
        extra_dirs: list[tuple[Path, bool]] = []
        papers_root = self._papers_root()
        if papers_root is not None:
            extra_dirs.append((papers_root, True))
        elif getattr(self.config, "sources_root", None):
            src_root = Path(self.config.sources_root)
            if src_root.is_dir():
                extra_dirs.append((src_root, True))
        watcher = _WinDirWatcher(extra_dirs, root_groups=root_groups)
        if not watcher.active:
            watcher.close()
            return None, frozenset()
        return watcher, frozenset(existing_page_dirs)

    def _watch_loop(self) -> None:
        watcher, watched_page_dirs = self._build_win_watcher()
        self._win_watcher = watcher
        last_activity = 0.0
        try:
            while not self._stop.is_set():
                with self.lock:
                    dl = self._deadline
                if dl is not None:
                    wait_s = min(0.05 if watcher else self.poll_interval_s, max(0.005, dl - time.monotonic()))
                elif watcher is not None and watcher.active:
                    wait_s = _IDLE_WATCH_SAFETY_S
                elif self._explicit_poll:
                    wait_s = self.poll_interval_s
                else:
                    # Adaptive backoff on non-Windows: responsive after edits, low CPU when idle.
                    wait_s = 0.15 if (time.monotonic() - last_activity) < 5.0 else 1.5

                if watcher is not None and watcher.active:
                    reason = watcher.wait(wait_s)
                    self._watch_event.clear()
                    if reason == "fs":
                        with self.lock:
                            self._fs_epoch += 1
                        # Re-register watches if a new PAGE_DIR was created under wiki_root.
                        current_page_dirs = frozenset(
                            top for top in PAGE_DIRS if (self.wiki_root / top).is_dir()
                        )
                        if current_page_dirs != watched_page_dirs:
                            old_watcher = watcher
                            watcher, watched_page_dirs = self._build_win_watcher()
                            self._win_watcher = watcher
                            old_watcher.close()
                else:
                    woken = self._watch_event.wait(timeout=wait_s)
                    self._watch_event.clear()
                    reason = "wake" if woken else "timeout"

                if self._stop.is_set():
                    break
                try:
                    changed, deleted = self._poll_once()
                except Exception:
                    changed, deleted = set(), set()
                if changed or deleted:
                    last_activity = time.monotonic()
                    now = last_activity
                    with self.lock:
                        self._fs_epoch += 1
                        self._pending_changed |= changed
                        self._pending_deleted |= deleted
                        if self._first_seen is None:
                            self._first_seen = now
                        self._deadline = min(now + self.debounce_s,
                                             self._first_seen + _MAX_FLUSH_DELAY_S)
                elif reason == "wake":
                    last_activity = time.monotonic()
                self._drain_pending()
        finally:
            if watcher is not None:
                watcher.close()
                if self._win_watcher is watcher:
                    self._win_watcher = None

    def fs_token(self, gallery_root: Path | None = None) -> tuple[str, int] | None:
        """Return a stable token for `read_cache` if an active kernel watcher covers the requested roots."""
        watcher = self._win_watcher
        if watcher is None or not watcher.active:
            return None
        if not watcher.covers(self.wiki_root):
            return None
        if gallery_root is not None and not watcher.covers(gallery_root):
            return None
        if watcher.poll_fs_dirty():
            return None
        with self.lock:
            return (self.instance_id, self._fs_epoch)

    def _drain_pending(self) -> None:
        with self.lock:
            if not (self._pending_changed or self._pending_deleted):
                return
            if self._deadline is None or time.monotonic() < self._deadline:
                return
            changed, deleted = self._pending_changed, self._pending_deleted
            self._pending_changed, self._pending_deleted = set(), set()
            self._deadline = self._first_seen = None
        try:
            self.apply_changes(changed, deleted)
        except Exception:
            pass

    def notify_local_write(self, paths: Iterable[str] = ()) -> None:
        """Immediate in-process hint after a local mutation; O(1), never blocks.

        Never acquires `_build_lock` or publishes SSE while `vault_write_lock`
        is held by the current thread — paths are deferred onto the lock and
        flushed only after the outermost lock exits (and discarded on
        `guarded()` rollback). Never forces an eager initial build on a cold
        sync index (`not self._built` and no watcher thread).
        """
        keys = [p.replace("\\", "/").strip("/") for p in paths if isinstance(p, str) and p.strip()]
        if not keys:
            return
        from .store import defer_live_write
        if defer_live_write(self.wiki_root, keys):
            return
        running = self.threads_running()
        with self.lock:
            self._fs_epoch += 1
            built = self._built
            if built or running:
                for key in keys:
                    self._pending_changed.add(key)
                now = time.monotonic()
                if self._first_seen is None:
                    self._first_seen = now
                self._deadline = min(now + self.debounce_s,
                                     self._first_seen + _MAX_FLUSH_DELAY_S)
        if running:
            self._watch_event.set()
            watcher = self._win_watcher
            if watcher is not None:
                watcher.wake()
        elif built:
            with self.lock:
                if self._deadline is not None:
                    self._deadline = time.monotonic()
            self._drain_pending()

    # ---------- incremental apply ----------

    def apply_changes(self, changed: set[str], deleted: set[str]) -> None:
        """Apply one debounced flush: re-parse ONLY touched pages, never the vault.

        `vault_write_lock` is taken before `self.lock` so the O(vault) context
        reads below never overlap an in-flight unlink/rename from a mutation
        path (Windows: readers without delete-sharing cause WinError 32).
        """
        if not changed and not deleted:
            return
        self._ensure_built()
        from .store import vault_write_lock
        with self.lock:
            self._apply_inflight += 1
        try:
            with vault_write_lock(self.wiki_root), read_session():
                self._apply_changes_inner(set(changed), set(deleted))
        finally:
            with self.lock:
                self._apply_inflight -= 1

    def _apply_changes_inner(self, changed: set[str], deleted: set[str]) -> None:
        upserted: list[str] = []
        removed: list[str] = []
        papers: list[str] = []
        hidden_dirty = False
        with self.lock:
            for rel in sorted(changed | deleted):
                if rel.startswith(_PAPER_KEY_PREFIX):
                    pid = rel[len(_PAPER_KEY_PREFIX):]
                    pdir = (self._papers_root() or Path()) / pid if pid else None
                    if pdir is not None and (pdir / "paper.json").is_file():
                        summary = self._read_live_paper(pdir)
                        if summary is not None:
                            self.live_papers[pid] = summary
                            papers.append(pid)
                        elif pid in self.live_papers:
                            self.live_papers.pop(pid, None)
                            papers.append(pid)
                    elif pid in self.live_papers:
                        self.live_papers.pop(pid, None)
                        papers.append(pid)
                    continue
                if rel == _CURATION_FILE:
                    hidden_dirty = True
                    continue
                parts = rel.split("/")
                is_page_key = len(parts) == 2 and parts[0] in PAGE_DIRS and parts[1].endswith(".md")
                if is_page_key:
                    page_rel = rel
                elif len(parts) >= 2 and parts[0] in _ASSET_PAGE_DIRS:
                    page_rel = f"{parts[0]}/{parts[1]}.md"
                else:
                    continue
                full = self.wiki_root / page_rel
                if (is_page_key and rel in deleted) or not full.is_file():
                    if self.pages_by_path.pop(page_rel, None) is not None:
                        removed.append(page_rel)
                    continue
                try:
                    invalidate_page_cache(full)
                    meta, _ = read_page(full)
                    entry = self._page_builder(full, meta)
                except (WikiError, OSError, ValueError, KeyError):
                    entry = None
                if entry is None:
                    if self.pages_by_path.pop(page_rel, None) is not None:
                        removed.append(page_rel)
                else:
                    self.pages_by_path[page_rel] = entry
                    upserted.append(page_rel)
            if hidden_dirty or upserted or removed:
                self._refresh_hidden_locked()
            self._galleries = self._scan_galleries()
            self.rev += 1
            self._content_rev += 1
            self._rebuild_pages_json_locked()
            self._set_ops_snapshot_locked(self.build_ops_snapshot())
            uniq_up = sorted(set(upserted), key=_page_order_key)
            uniq_del = sorted(set(removed))
            uniq_papers = sorted(set(papers))
            if uniq_up or uniq_del or uniq_papers:
                pages_payload = [self.pages_by_path[p] for p in uniq_up if p in self.pages_by_path] if uniq_up else None
                if uniq_up and not uniq_del and not uniq_papers:
                    kind = "page_upsert"
                    paths = uniq_up
                elif uniq_del and not uniq_up and not uniq_papers:
                    kind = "page_delete"
                    paths = uniq_del
                elif uniq_papers and not uniq_up and not uniq_del:
                    kind = "paper_update"
                    paths = uniq_papers
                else:
                    kind = "batch_delta"
                    paths = uniq_up + uniq_del + uniq_papers
                self._emit_locked(
                    kind,
                    paths,
                    pages=pages_payload,
                    deleted_paths=uniq_del or None,
                    paper_ids=uniq_papers or None,
                )
        self._health_event.set()

    def _refresh_hidden_locked(self) -> None:
        try:
            from . import curation
            self._hidden = curation.excluded_paths(self.config)
        except Exception:
            self._hidden = set()

    def _rebuild_pages_json_locked(self) -> None:
        ordered = sorted(self.pages_by_path, key=_page_order_key)
        records = [self.pages_by_path[k] for k in ordered if k not in self._hidden]
        self.pages_json_bytes = json.dumps(records, ensure_ascii=False).encode("utf-8")

    def _set_ops_snapshot_locked(self, snap: dict[str, Any]) -> None:
        self._ops_snapshot = snap
        self._ops_json_bytes = json.dumps(snap, ensure_ascii=False).encode("utf-8")
        health = snap.get("health") or {}
        self._ops_etag = f'"ops-rev-{snap.get("rev", 0)}-{health.get("computed_at", "")}"'

    # ---------- public reads ----------

    def get_pages_json(self) -> bytes:
        self._ensure_built()
        with self.lock:
            return self.pages_json_bytes

    def pages_etag(self) -> str:
        self._ensure_built()
        with self.lock:
            return f'"pages-rev-{self.rev}"'

    def get_ops_snapshot(self) -> dict:
        self._ensure_built()
        with self.lock:
            return self._ops_snapshot

    def get_ops_json(self) -> tuple[bytes, str]:
        self._ensure_built()
        with self.lock:
            return self._ops_json_bytes, self._ops_etag

    # ---------- ops counts ----------

    def _impl_signature(self, asset_dir: Path) -> tuple:
        parts: list[tuple[str, int, int]] = []
        for sub in ("code", "verification"):
            d = asset_dir / sub
            if not d.is_dir():
                continue
            for p in d.rglob("*"):
                try:
                    if not p.is_file():
                        continue
                    st = p.stat()
                except OSError:
                    continue
                parts.append((p.relative_to(asset_dir).as_posix(), st.st_mtime_ns, st.st_size))
        return tuple(sorted(parts))

    def _verified_impls(self, rel: str, meta: dict) -> int:
        page = self.wiki_root / rel
        asset = page.parent / page.stem
        try:
            sig = self._impl_signature(asset)
        except OSError:
            sig = ()
        cached = self._impl_status.get(rel)
        if cached and cached[0] == sig:
            return cached[1]
        try:
            from .method_implementations import implementation_status
            rows = implementation_status(page, meta)
            count = sum(1 for row in rows if row.get("state") == "verified")
        except Exception:
            count = 0
        self._impl_status[rel] = (sig, count)
        return count

    def build_ops_snapshot(self) -> dict:
        """Recompute ops counts from in-memory `pages_by_path` + gallery + live papers."""
        counts = {"templates_total": 0, "templates_gold": 0, "templates_standard": 0,
                  "templates_legacy": 0, "templates_defaults": 0, "methods_families": 0,
                  "methods_impls": 0, "methods_verified_impls": 0, "recipes_active": 0,
                  "scenarios_active": 0, "interfaces": 0, "scenarios": 0, "projects": 0,
                  "galleries": 0, "live_papers": 0, "papers_replicated": 0}
        for rel, entry in self.pages_by_path.items():
            if rel in self._hidden:
                continue
            meta = entry.get("meta") or {}
            if meta.get("status") == "archived":
                continue
            ptype = meta.get("type")
            if ptype == "template":
                counts["templates_total"] += 1
                tier = meta.get("craft_tier") or "standard"
                if tier in ("gold", "standard", "legacy"):
                    counts[f"templates_{tier}"] += 1
                if meta.get("style_tier") == "default":
                    counts["templates_defaults"] += 1
            elif ptype == "scenario":
                counts["scenarios_active"] += 1
                counts["scenarios"] += 1
            elif ptype == "interface":
                counts["interfaces"] += 1
            elif ptype == "project":
                if not Path(rel).name.startswith("_"):
                    counts["projects"] += 1
            elif ptype == "recipe":
                counts["recipes_active"] += 1
            elif ptype == "method" and meta.get("method_kind") == "analysis":
                counts["methods_families"] += 1
                impls = meta.get("implementations") or []
                counts["methods_impls"] += len(impls) if isinstance(impls, list) else 0
                counts["methods_verified_impls"] += self._verified_impls(rel, meta)
        counts["galleries"] = len(self._galleries)
        papers = sorted(self.live_papers.values(),
                        key=lambda s: (s.get("stage_number") or 99, s.get("paper_id") or ""))
        counts["live_papers"] = len(papers)
        counts["papers_replicated"] = sum(1 for p in papers
                                          if (p.get("stage_number") or 0) >= 8
                                          or p.get("stage") == "ready")
        return {"rev": self.rev, "generated_at": _now_iso(), "wiki_root": str(self.wiki_root),
                "counts": counts, "live_papers": papers, "health": self.health_snapshot}

    # ---------- galleries ----------

    def _scan_galleries(self) -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        seen: set[str] = set()
        root = getattr(self.config, "gallery_root", None)
        if not root:
            return out
        gpath = Path(root)
        if not gpath.is_dir():
            return out
        try:
            entries = sorted(p for p in gpath.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return out
        dir_names = {p.name for p in entries}
        for entry_dir in entries:
            meta_path = entry_dir / "meta.json"
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(meta, dict):
                out.append((entry_dir.name, meta))
                seen.add(entry_dir.name)
        # Also include real gallery subdirectories referenced by gallery/index.json
        # even when they lack a root meta.json (e.g., figure-level gallery bundles).
        index_path = gpath / "index.json"
        if index_path.is_file():
            try:
                rows = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rows = []
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    rid = str(row.get("id") or "").strip()
                    if not rid:
                        continue
                    dir_name = rid.split("__", 1)[0]
                    if dir_name in dir_names and dir_name not in seen:
                        out.append((dir_name, {"id": dir_name, "from_index": True}))
                        seen.add(dir_name)
        return out

    # ---------- live papers ----------

    def _scan_live_papers(self) -> dict[str, dict]:
        papers = self._papers_root()
        out: dict[str, dict] = {}
        if papers is None:
            return out
        try:
            dirs = sorted(p for p in papers.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return out
        for pdir in dirs:
            if not (pdir / "paper.json").is_file():
                continue
            summary = self._read_live_paper(pdir)
            if summary is not None:
                out[summary["paper_id"]] = summary
        return out

    def _deps_clean(self, pdir: Path) -> bool:
        report = pdir / "review" / "deps_report.json"
        if not report.is_file():
            return False
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return not data.get("missing") and not data.get("unknown")

    def _paper_visual_gate(self, meta: dict, wf: dict) -> tuple[dict, int, int]:
        reviews = wf.get("figure_reviews") if isinstance(wf.get("figure_reviews"), dict) else {}
        entries = _target_figure_entries(meta)
        total = len(entries)
        passed = 0
        for ent in entries:
            rec = reviews.get(ent["fig_id"])
            if isinstance(rec, dict) and rec.get("verdict") == "pass" \
                    and rec.get("rubric_version") == RUBRIC_VERSION:
                passed += 1
        empty_signoff = wf.get("empty_figures_signoff") or wf.get("visual_empty_signoff")
        if total == 0 and isinstance(empty_signoff, dict) and empty_signoff.get("reason"):
            return ({"passed": True, "status": "skipped_empty", "reasons": [],
                     "passed_count": 0, "total": 0}, passed, total)
        ok = total > 0 and passed >= total
        gate = {"passed": ok,
                "status": "active" if total else "pending_empty_signoff",
                "reasons": [] if (ok or not total) else [f"{total - passed} 张目标图尚未通过 D1-D6 复审"],
                "passed_count": passed, "total": total}
        return gate, passed, total

    def _gallery_workflow_id(self, paper_id: str) -> str:
        for _, gmeta in self._galleries:
            if str(gmeta.get("paper_id") or "") == paper_id:
                wid = str(gmeta.get("workflow_id") or "").strip()
                if wid:
                    return wid
        return ""

    def _featured_figures(self, paper_id: str, workflow_id: str) -> list[dict]:
        from .papers_api import _gallery_url
        gallery_root = Path(getattr(self.config, "gallery_root", "") or "")
        out: list[dict] = []
        wanted = {v for v in (workflow_id, paper_id) if v}
        for entry, gmeta in self._galleries:
            if str(gmeta.get("workflow_id") or "") not in wanted \
                    and str(gmeta.get("paper_id") or "") != paper_id:
                continue
            for fig in (gmeta.get("figures") or [])[:3]:
                if not isinstance(fig, dict):
                    continue
                slug = str(fig.get("slug") or "")
                replica = fig.get("replica") or fig.get("file")
                sbs = fig.get("side_by_side")
                out.append({
                    "slug": slug,
                    "label": str(fig.get("label") or slug),
                    "replica_url": _gallery_url(gallery_root, entry, replica),
                    "side_by_side_url": _gallery_url(gallery_root, entry, sbs) if sbs else None,
                })
                if len(out) >= 3:
                    return out
        return out

    def _read_live_paper(self, pdir: Path) -> dict | None:
        """Fast in-memory reader for one paper.json; zero subprocess/digest hashing."""
        try:
            meta = json.loads((pdir / "paper.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict):
            return None
        wf = meta.get("workflow") if isinstance(meta.get("workflow"), dict) else {}
        approvals = [a for a in (wf.get("approvals") or []) if isinstance(a, dict)]

        def approved(gate: str) -> bool:
            return any(str(a.get("gate") or "") == gate and str(a.get("action") or "") == "approve"
                       for a in approvals)

        gen = meta.get("generation") if isinstance(meta.get("generation"), int) else 1
        pdf = _resolve_main_pdf(pdir, meta)
        pdf_ready = pdf.is_file() and (gen == 1 or meta.get("fetch_generation") == gen)
        parsed_ready = (pdf_ready
                        and all((pdir / rel).is_file() for rel in _REQUIRED_PARSE_FILES)
                        and bool(meta.get("parse_intake_digest"))
                        and (gen == 1 or meta.get("parse_generation") == gen))
        plan_rel = str(meta.get("plan_path") or "plan.md")
        planned_ready = (parsed_ready and (pdir / plan_rel).is_file()
                         and (gen == 1 or meta.get("plan_generation") == gen))

        plan_ok = approved("plan")
        deps_ok = approved("deps") or self._deps_clean(pdir)
        visual_gate, vpassed, vtotal = self._paper_visual_gate(meta, wf)
        visual_ok = bool(visual_gate["passed"])
        pub_wid = str(meta.get("published_workflow_id") or "").strip()
        workflow_id = pub_wid or self._gallery_workflow_id(str(meta.get("paper_id") or pdir.name))
        wf_page_exists = bool(pub_wid and (self.wiki_root / "methods" / f"{pub_wid}.md").is_file())
        mark_ok = False
        if wf_page_exists:
            try:
                wmeta, _ = read_page(self.wiki_root / "methods" / f"{pub_wid}.md")
                mark_ok = str(wmeta.get("status") or "") == "ready"
            except (WikiError, OSError):
                mark_ok = False

        if not pdf_ready:
            stage_num, stage_name = 2, "fetch"
        elif not parsed_ready:
            stage_num, stage_name = 3, "parse"
        elif not planned_ready:
            stage_num, stage_name = 4, "plan"
        elif not plan_ok:
            stage_num, stage_name = 4, "gate1_plan_approval"
        elif not deps_ok:
            stage_num, stage_name = 5, "gate2_deps_approval"
        elif not visual_ok:
            stage_num, stage_name = 6, "gate3_visual_review"
        elif not wf_page_exists:
            stage_num, stage_name = 7, "publish"
        elif not mark_ok:
            stage_num, stage_name = 8, "gate4_pre_ready"
        else:
            stage_num, stage_name = 8, "ready"

        stale: list[str] = []
        if plan_ok and not planned_ready:
            stale.append("Gate 1 已批准但当前 plan.md 缺失或上游产物已更新")
        if mark_ok and not visual_ok:
            stale.append("workflow 已 mark-ready 但图复审记录不再完整")
        if pub_wid and not wf_page_exists:
            stale.append(f"published_workflow_id={pub_wid} 但 methods/{pub_wid}.md 不存在")

        gates = {
            "plan": {"passed": plan_ok, "status": "approved" if plan_ok else "pending",
                     "reasons": [] if plan_ok else ["尚未审批 Gate 1（plan）"]},
            "deps": {"passed": deps_ok,
                     "status": "approved" if approved("deps") else ("not_required" if deps_ok else "pending"),
                     "reasons": [] if deps_ok else ["尚未审批 Gate 2（deps）或存在缺失依赖"]},
            "visual": visual_gate,
            "mark_ready": {"passed": mark_ok, "status": "ready" if mark_ok else "pending",
                           "reasons": [] if mark_ok else ["workflow 页尚未 mark-ready"]},
        }
        todo = [
            {"id": "trace", "stage": 1, "label": "文献溯源与目录初始化", "status": "done", "reason": ""},
            {"id": "fetch", "stage": 2, "label": "原文献 PDF 与附加材料归档",
             "status": "done" if pdf_ready else "pending",
             "reason": "" if pdf_ready else "尚未针对当前代完成 fetch / 主 PDF 归档"},
            {"id": "parse", "stage": 3, "label": "正文+附加材料解析与湿实验剥离",
             "status": "done" if parsed_ready else "pending",
             "reason": "" if parsed_ready else "尚未针对当前代原文完成完整 parse"},
            {"id": "plan", "stage": 4, "label": "生成小规模降维复刻计划",
             "status": "done" if planned_ready else "pending",
             "reason": "" if planned_ready else "尚未基于最新解析产物生成 plan.md"},
            {"id": "gate1_plan", "stage": 4, "label": "Gate 1：作者审批复刻计划",
             "status": "done" if plan_ok else "blocked",
             "reason": "" if plan_ok else "尚未审批 Gate 1（plan）"},
            {"id": "gate2_deps", "stage": 5, "label": "Gate 2：环境依赖核查与装包审批",
             "status": "skipped" if gates["deps"]["status"] == "not_required" else ("done" if deps_ok else "blocked"),
             "reason": "" if deps_ok else "尚未审批 Gate 2（deps）或存在缺失依赖"},
            {"id": "gate3_visual", "stage": 6, "label": "Gate 3：全量计算图逐图 D1-D6 视觉复审",
             "status": "skipped" if visual_gate["status"] == "skipped_empty" else ("done" if visual_ok else "blocked"),
             "reason": "" if visual_ok else "；".join(visual_gate["reasons"])},
            {"id": "publish", "stage": 7, "label": "发布 Wiki workflow 页与双份源码存档",
             "status": "done" if wf_page_exists else "pending",
             "reason": "" if wf_page_exists else "待前置 Gate 全部通过后发布"},
            {"id": "gate4_mark_ready", "stage": 8, "label": "Gate 4：pre-ready 核查与作者 mark-ready",
             "status": "done" if mark_ok else ("blocked" if wf_page_exists else "pending"),
             "reason": "" if mark_ok else "workflow 页尚未 mark-ready"},
        ]
        try:
            mtime = (pdir / "paper.json").stat().st_mtime
            updated = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
        except OSError:
            updated = str(meta.get("updated_at") or _now_iso())
        paper_id = str(meta.get("paper_id") or pdir.name)
        return {
            "paper_id": paper_id,
            "title": str(meta.get("title") or paper_id),
            "journal": str(meta.get("journal") or ""),
            "year": meta.get("year"),
            "doi": str(meta.get("doi") or ""),
            "pmcid": str(meta.get("pmcid") or ""),
            "workflow_id": workflow_id,
            "stage": stage_name,
            "stage_number": stage_num,
            "revision": meta.get("revision") if isinstance(meta.get("revision"), int) else 0,
            "gates": gates,
            "todo_checklist": todo,
            "stale_reasons": stale,
            "updated_at": str(meta.get("updated_at") or updated),
            "featured_figures": self._featured_figures(paper_id, workflow_id),
            "_visual_counts": [vpassed, vtotal],
        }

    # ---------- SSE ----------

    def _compact_page(self, entry: dict) -> dict:
        meta = entry.get("meta") or {}
        return {"path": entry.get("path"), "type": meta.get("type"),
                "title": meta.get("title"), "status": meta.get("status"),
                "craft_tier": meta.get("craft_tier")}

    def _compact_paper(self, paper: dict) -> dict:
        return {"paper_id": paper.get("paper_id"), "title": paper.get("title"),
                "stage": paper.get("stage"), "stage_number": paper.get("stage_number"),
                "revision": paper.get("revision"), "updated_at": paper.get("updated_at")}

    def _ops_payload(
        self,
        ops: dict,
        compact_papers: bool = False,
        *,
        include_papers: bool = True,
    ) -> dict:
        out: dict[str, Any] = {
            "rev": ops.get("rev"),
            "counts": ops.get("counts"),
            "health": ops.get("health"),
        }
        if include_papers:
            papers = ops.get("live_papers") or []
            out["live_papers"] = (
                [self._compact_paper(p) for p in papers]
                if compact_papers
                else [{k: v for k, v in p.items() if not k.startswith("_")} for p in papers]
            )
        return out

    def _frame(self, kind: str, payload: dict, *, include_id: bool = True) -> bytes:
        out = {"instance_id": self.instance_id, **payload}
        data = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if include_id:
            return f"id: {self.instance_id}:{out['rev']}\nevent: {kind}\ndata: {data}\n\n".encode("utf-8")
        return f"event: {kind}\ndata: {data}\n\n".encode("utf-8")

    def format_delta_event(self, event: dict) -> bytes:
        """Serialize one atomic delta; strictly < 4096 bytes via staged trimming."""
        kind = event["kind"]
        include_papers = kind != "health_update"
        paths = list(event.get("paths") or [])[:50]
        deleted_paths = list(event.get("deleted_paths") or [])[:50]
        paper_ids = list(event.get("paper_ids") or [])[:50]
        payload: dict[str, Any] = {"rev": event["rev"], "kind": kind, "paths": paths}
        if deleted_paths:
            payload["deleted_paths"] = deleted_paths
        if paper_ids:
            payload["paper_ids"] = paper_ids
        if event.get("ops"):
            payload["ops"] = self._ops_payload(event["ops"], include_papers=include_papers)
        if event.get("pages") is not None:
            payload["pages"] = event["pages"]
        raw = self._frame(kind, payload)
        if len(raw) <= _SSE_HARD_LIMIT:
            return raw
        if event.get("pages"):
            payload["pages"] = [self._compact_page(p) for p in event["pages"]]
            payload["refetch_paths"] = paths
            raw = self._frame(kind, payload)
            if len(raw) <= _SSE_HARD_LIMIT:
                return raw
        if payload.get("ops"):
            payload["ops"] = self._ops_payload(
                event["ops"], compact_papers=True, include_papers=include_papers,
            )
            raw = self._frame(kind, payload)
            if len(raw) <= _SSE_HARD_LIMIT:
                return raw
        payload.pop("pages", None)
        raw = self._frame(kind, payload)
        if len(raw) > _SSE_HARD_LIMIT and payload.get("ops"):
            slim_ops: dict[str, Any] = {"rev": event["ops"]["rev"], "counts": event["ops"]["counts"]}
            if include_papers:
                slim_ops["live_papers"] = [
                    self._compact_paper(p) for p in event["ops"].get("live_papers") or []
                ]
            else:
                slim_ops["health"] = event["ops"].get("health")
            payload["ops"] = slim_ops
            raw = self._frame(kind, payload)
        if len(raw) > _SSE_HARD_LIMIT:
            resync_payload: dict[str, Any] = {"rev": event["rev"], "kind": "resync", "paths": paths}
            if deleted_paths:
                resync_payload["deleted_paths"] = deleted_paths
            raw = self._frame("resync", resync_payload)
        return raw

    def _emit_locked(
        self,
        kind: str,
        paths: list[str],
        pages: list[dict] | None = None,
        *,
        deleted_paths: list[str] | None = None,
        paper_ids: list[str] | None = None,
    ) -> None:
        event = {
            "rev": self.rev,
            "kind": kind,
            "paths": paths,
            "pages": pages,
            "deleted_paths": deleted_paths,
            "paper_ids": paper_ids,
            "ops": self._ops_snapshot,
        }
        self.event_ring.append(event)
        frame = self.format_delta_event(event)
        for sub in list(self.subscribers):
            sub.push(frame)

    def subscribe(self, on_frame: Callable[[bytes], None] | None = None) -> _Subscriber:
        self._ensure_built()
        sub = _Subscriber(on_frame)
        with self.lock:
            sub.start_rev = self.rev
            self.subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self.lock:
            self.subscribers.discard(sub)

    def hello_frame(self) -> bytes:
        self._ensure_built()
        with self.lock:
            payload = {"rev": self.rev, "kind": "hello", "ops": self._ops_payload(self._ops_snapshot)}
            # Per WHATWG EventSource spec, omit SSE `id:` on `hello` so reconnecting clients
            # that drop before replayed deltas never advance `Last-Event-ID` past missed frames.
            return self._frame("hello", payload, include_id=False)

    def replay_frames(self, last_id: int | str | None, upto_rev: int | None = None) -> list[bytes]:
        """Return missed frames after `last_id`, or a single `resync` frame on restart/gap."""
        with self.lock:
            if last_id is None:
                return []
            resync_frame = self._frame("resync", {"rev": self.rev, "kind": "resync", "paths": []})
            if isinstance(last_id, str):
                raw = last_id.strip()
                if not raw:
                    return []
                if ":" in raw:
                    inst, rev_str = raw.split(":", 1)
                    if inst != self.instance_id:
                        return [resync_frame]
                    try:
                        parsed_rev = int(rev_str)
                    except ValueError:
                        return [resync_frame]
                else:
                    try:
                        parsed_rev = int(raw)
                    except ValueError:
                        return [resync_frame]
            else:
                parsed_rev = int(last_id)

            upto = self.rev if upto_rev is None else min(upto_rev, self.rev)
            if parsed_rev < 0 or parsed_rev > self.rev:
                return [resync_frame]
            if parsed_rev == upto:
                return []
            ring = list(self.event_ring)
            if not ring:
                return [resync_frame] if parsed_rev > 0 else []
            if parsed_rev > 0 and parsed_rev < ring[0]["rev"] - 1:
                return [resync_frame]
            if parsed_rev == 0 and self.rev - ring[0]["rev"] >= _EVENT_RING:
                return [resync_frame]
            return [self.format_delta_event(ev) for ev in ring
                    if parsed_rev < ev["rev"] <= upto and ev["kind"] != "resync"]

    # ---------- health snapshot ----------

    def _git_root(self) -> Path | None:
        for cand in (self.wiki_root, self.wiki_root.parent):
            if (cand / ".git").exists():
                return cand
        return None

    def _git(self, git_root: Path, *args: str) -> str | None:
        try:
            proc = subprocess.run(["git", "-C", str(git_root), *args],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=_GIT_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    def _compute_git(self) -> dict:
        git_info = {"available": False, "branch": "", "local_head": "", "short_head": "",
                    "remote_head": "", "ahead": 0, "behind": 0, "dirty_count": 0, "synced": False}
        git_root = self._git_root()
        if git_root is not None:
            head = self._git(git_root, "rev-parse", "HEAD")
            if head:
                git_info["available"] = True
                git_info["local_head"] = head
                git_info["short_head"] = head[:12]
                git_info["branch"] = self._git(git_root, "rev-parse", "--abbrev-ref", "HEAD") or ""
                remote = self._git(git_root, "rev-parse", "--verify", "--quiet", "@{u}")
                if remote:
                    git_info["remote_head"] = remote
                    ab = self._git(git_root, "rev-list", "--left-right", "--count", "HEAD...@{u}")
                    if ab:
                        parts = ab.split()
                        if len(parts) == 2:
                            try:
                                git_info["ahead"], git_info["behind"] = int(parts[0]), int(parts[1])
                            except ValueError:
                                pass
                status = self._git(git_root, "status", "--porcelain")
                if status is not None:
                    git_info["dirty_count"] = len([ln for ln in status.splitlines() if ln.strip()])
                git_info["synced"] = (git_info["ahead"] == 0 and git_info["behind"] == 0
                                      and git_info["dirty_count"] == 0 and bool(remote))
        return git_info

    def _run_lint_isolated(self) -> list[str]:
        """Run lint out-of-process on large vaults so it never contends for uvicorn's Python GIL."""
        if len(self._file_mtimes) < 30 and len(self.pages_by_path) < 30:
            from .lint import lint
            return lint(self.config)
        skill_root = str(Path(__file__).resolve().parents[1])
        payload = json.dumps({
            "wiki_root": str(self.config.wiki_root),
            "gallery_root": str(self.config.gallery_root),
            "taxonomy": str(self.config.taxonomy),
            "python_exe": str(self.config.python_exe),
            "rscript_exe": str(self.config.rscript_exe),
            "port": self.config.port,
            "sources_root": str(self.config.sources_root) if self.config.sources_root else None,
            "work_root": str(self.config.work_root) if self.config.work_root else None,
        }, ensure_ascii=False)
        code = (
            "import json, sys; from pathlib import Path; "
            f"sys.path.insert(0, {skill_root!r}); "
            "from rwiki.config import Config; from rwiki.lint import lint; "
            "d = json.loads(sys.stdin.read()); "
            "cfg = Config(Path(d['wiki_root']), Path(d['gallery_root']), Path(d['taxonomy']), "
            "Path(d['python_exe']), Path(d['rscript_exe']), port=d['port'], "
            "sources_root=Path(d['sources_root']) if d['sources_root'] else None, "
            "work_root=Path(d['work_root']) if d['work_root'] else None); "
            "print(json.dumps(lint(cfg), ensure_ascii=False))"
        )
        kw: dict[str, Any] = {"input": payload, "capture_output": True, "text": True, "encoding": "utf-8", "timeout": 45}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run([sys.executable, "-X", "utf8", "-c", code], **kw)
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout)
        return []

    def _compute_health(self, *, run_lint: bool = True, git_info: dict | None = None) -> dict:
        try:
            from .asset_checkout import profile
            self._is_light_profile = profile(self.config) == "light"
        except Exception:
            pass
        if git_info is None:
            git_info = self._compute_git()
        lint_info = dict(self.health_snapshot.get("lint") or {"ok": True, "error_count": 0, "warning_count": 0, "sample": []})
        if run_lint:
            try:
                messages = self._run_lint_isolated()
                errors = [m for m in messages if m.startswith("ERROR")]
                warnings = [m for m in messages if m.startswith("WARN")]
                lint_info = {"ok": not errors, "error_count": len(errors),
                             "warning_count": len(warnings), "sample": errors[:5]}
            except Exception:
                pass
        return {"git": git_info, "lint": lint_info, "computed_at": _now_iso(), "rev": self.rev}

    def _git_state_sig(self, git_root: Path | None) -> tuple:
        """Fast stat-only signature of `.git/` metadata to skip idle `git` subprocesses."""
        if git_root is None:
            return ()
        git_dir = git_root / ".git"
        if git_dir.is_file():
            try:
                text = git_dir.read_text(encoding="utf-8", errors="replace").strip()
                if text.lower().startswith("gitdir:"):
                    cand = Path(text.split(":", 1)[1].strip())
                    git_dir = cand if cand.is_absolute() else (git_root / cand)
            except OSError:
                pass
        sig: list[tuple[str, int, int]] = []
        for rel in ("HEAD", "index", "packed-refs", "FETCH_HEAD"):
            p = git_dir / rel
            try:
                st = os.stat(p)
                sig.append((rel, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
        head_file = git_dir / "HEAD"
        try:
            head_txt = head_file.read_text(encoding="utf-8", errors="replace").strip()
            if head_txt.startswith("ref:"):
                ref_rel = head_txt.split(":", 1)[1].strip()
                st = os.stat(git_dir / ref_rel)
                sig.append((ref_rel, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
        return tuple(sig)

    def _health_loop(self) -> None:
        # Brief initial settle so ephemeral startup/test teardown never races with `git` touching `.git/`.
        if self._stop.wait(timeout=0.2):
            return
        # Phase 1: fast git snapshot (<30ms) so UI shows branch/HEAD on first paint.
        git_root = self._git_root()
        last_git_sig = self._git_state_sig(git_root)
        last_git_ts = time.monotonic()
        last_lint_key: tuple[int, str, int] | None = None
        try:
            self._apply_health(self._compute_health(run_lint=False))
        except Exception:
            pass
        # Phase 2: brief grace so startup HTTP traffic never contends with initial lint.
        self._stop.wait(timeout=2.0)
        while not self._stop.is_set():
            triggered = self._health_event.is_set()
            self._health_event.clear()
            now = time.monotonic()
            cur_git_sig = self._git_state_sig(git_root)
            need_git = (
                triggered
                or last_lint_key is None
                or cur_git_sig != last_git_sig
                or (now - last_git_ts) >= _GIT_REFRESH_INTERVAL_S
            )
            if need_git:
                try:
                    git_info = self._compute_git()
                except Exception:
                    git_info = dict(self.health_snapshot.get("git") or {})
                last_git_sig = cur_git_sig
                last_git_ts = now
                lint_key = (self._content_rev, str(git_info.get("local_head") or ""), int(git_info.get("dirty_count") or 0))
                run_lint = last_lint_key is None or lint_key != last_lint_key
                try:
                    if run_lint:
                        content_rev_before = self._content_rev
                        snap = self._compute_health(run_lint=True, git_info=git_info)
                        last_lint_key = (
                            content_rev_before,
                            str((snap.get("git") or {}).get("local_head") or ""),
                            int((snap.get("git") or {}).get("dirty_count") or 0),
                        )
                    else:
                        snap = {
                            "git": git_info,
                            "lint": dict(self.health_snapshot.get("lint") or {"ok": True, "error_count": 0, "warning_count": 0, "sample": []}),
                            "computed_at": _now_iso(),
                            "rev": self.rev,
                        }
                except Exception:
                    snap = None
                if snap is not None:
                    self._apply_health(snap)
            self._health_event.wait(timeout=_HEALTH_INTERVAL_S)

    def _apply_health(self, snap: dict) -> None:
        with self.lock:
            previous = {k: v for k, v in self.health_snapshot.items() if k != "computed_at"}
            current = {k: v for k, v in snap.items() if k != "computed_at"}
            changed = previous != current
            self.health_snapshot = snap
            if self._ops_snapshot:
                updated = {**self._ops_snapshot, "health": snap}
                if changed:
                    self.rev += 1
                    updated["rev"] = self.rev
                self._set_ops_snapshot_locked(updated)
                if changed:
                    self._emit_locked("health_update", [])
            elif changed:
                self.rev += 1
                self._emit_locked("health_update", [])
