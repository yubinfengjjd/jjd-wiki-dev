# -*- coding: utf-8 -*-
"""Item #291 regressions: idle CPU watcher, change-gated health lint,
non-blocking async endpoints, SafeGZip (skipping SSE & /files/),
thumbnail 600-DPI pixel ceiling, and /api/papers/{id} vault cache + invalidation."""
from __future__ import annotations

import io
import json
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

import rwiki.papers_api as papers_api
import rwiki.server as srv
from rwiki.live_index import WikiLiveIndex
from rwiki.pages import write_page
from rwiki.server import create_app


BODY = (
    "<!-- user:start -->\n<!-- user:end -->\n\n"
    "## 适用\n\n性能回归夹具页面。\n\n"
    "<!-- facts:start -->\n<!-- facts:end -->\n"
)


def _setup_paper_vault(config):
    root = config.wiki_root
    wf_id = "wf-perf-paper"
    meta = {
        "type": "method",
        "id": wf_id,
        "title": "性能回归论文工作流",
        "status": "ready",
        "method_kind": "workflow",
        "summary": "s",
        "tags": ["paper-replication"],
        "inputs": [],
        "outputs": [],
        "source": {"kind": "written"},
        "license": "MIT",
        "cite": ["Test 2026"],
        "implementations": [],
        "favorite": False,
    }
    write_page(root / "methods" / f"{wf_id}.md", meta, BODY)
    asset = root / "methods" / wf_id
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "notes").mkdir(parents=True, exist_ok=True)
    (asset / "code" / "fig01_a.R").write_text("# panel a\n", encoding="utf-8")
    (asset / "panel-manifest.yaml").write_text(
        yaml.safe_dump({
            "schema_version": 2,
            "paper_id": "PMC-PERF-1",
            "gallery_entry": "gal-perf",
            "panels": [
                {
                    "panel_key": "fig01/A",
                    "figure": "Fig. 1",
                    "panel": "1A",
                    "evidence_tier": "local_recompute",
                    "script_path": "code/fig01_a.R",
                    "description": "Panel A",
                }
            ],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (asset / "notes" / "fig01_notes.md").write_text("# Fig 1 初始笔记\n\n版本 1。\n", encoding="utf-8")
    gal = config.gallery_root / "gal-perf"
    (gal / "figures").mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), (40, 80, 120))
    img.save(gal / "figures" / "fig01_replica.png")
    (gal / "meta.json").write_text(
        json.dumps({
            "workflow_id": wf_id,
            "paper_id": "PMC-PERF-1",
            "figures": [{"slug": "fig01", "label": "Fig. 1", "replica": "figures/fig01_replica.png"}],
        }),
        encoding="utf-8",
    )
    # Let Windows NTFS flush deferred directory mtime metadata from fixture creation.
    time.sleep(0.05)
    return wf_id


def test_gzip_compresses_json_but_skips_sse_and_files(wiki_repo, tmp_path, monkeypatch):
    config, _, _ = wiki_repo
    monkeypatch.setenv("RWIKI_THUMB_DIR", str(tmp_path / "thumbs"))
    wf_id = _setup_paper_vault(config)
    # Add enough templates so /api/pages exceeds minimum_size=500 bytes.
    for i in range(6):
        write_page(
            config.wiki_root / "templates" / f"tpl-{i}.md",
            {
                "type": "template",
                "id": f"tpl-{i}",
                "title": f"性能测试绘图模板 {i} — 带较长描述文本以触发压缩",
                "status": "draft",
                "language": "r",
                "tags": ["single-cell"],
                "chart_types": ["umap"],
                "panels": [],
                "sources": [],
                "favorite": False,
            },
            BODY,
        )

    with TestClient(create_app(config)) as client:
        r_pages = client.get("/api/pages", headers={"Accept-Encoding": "gzip"})
        assert r_pages.status_code == 200
        assert r_pages.headers.get("content-encoding") == "gzip"
        assert isinstance(r_pages.json(), list)

        r_paper = client.get(f"/api/papers/{wf_id}", headers={"Accept-Encoding": "gzip"})
        assert r_paper.status_code == 200
        assert r_paper.headers.get("content-encoding") == "gzip"
        assert r_paper.json()["workflow_id"] == wf_id

        # Negative: SSE /api/events must NEVER be gzip-buffered
        with client.stream("GET", "/api/events?once=true", headers={"Accept-Encoding": "gzip"}) as r_sse:
            assert r_sse.status_code == 200
            assert "gzip" not in (r_sse.headers.get("content-encoding") or "").lower()
            body = r_sse.read().decode("utf-8")
            assert "event: hello" in body

        # Negative: /files/ WebP thumbnails must NOT be double-compressed with gzip
        r_img = client.get(
            "/files/gallery/gal-perf/figures/fig01_replica.png?w=360",
            headers={"Accept-Encoding": "gzip"},
        )
        assert r_img.status_code == 200
        assert r_img.headers["content-type"].startswith("image/webp")
        assert "gzip" not in (r_img.headers.get("content-encoding") or "").lower()


def test_paper_detail_cached_and_invalidates_on_note_or_receipt_edit(wiki_repo, monkeypatch):
    config, _, _ = wiki_repo
    wf_id = _setup_paper_vault(config)
    real_detail = papers_api.get_paper_detail
    calls: list[str] = []

    def counted_detail(cfg, wid):
        calls.append(wid)
        return real_detail(cfg, wid)

    monkeypatch.setattr(papers_api, "get_paper_detail", counted_detail)

    with TestClient(create_app(config)) as client:
        r1 = client.get(f"/api/papers/{wf_id}")
        assert r1.status_code == 200
        assert r1.json()["notes"][0]["title"] == "Fig 1 初始笔记"
        assert len(calls) == 1

        # Warm hit MUST reuse vault cache (zero recompute)
        r2 = client.get(f"/api/papers/{wf_id}")
        assert r2.status_code == 200
        assert len(calls) == 1

        # Missing paper returns 404 cleanly
        assert client.get("/api/papers/no-such-paper").status_code == 404

        # Editing a reviewer note MUST invalidate cache immediately
        note_path = config.wiki_root / "methods" / wf_id / "notes" / "fig01_notes.md"
        time.sleep(0.02)
        note_path.write_text("# Fig 1 更新后笔记\n\n版本 2。\n", encoding="utf-8")
        r3 = client.get(f"/api/papers/{wf_id}")
        assert r3.status_code == 200
        assert r3.json()["notes"][0]["title"] == "Fig 1 更新后笔记"
        assert calls.count(wf_id) == 2

        # Adding panel-receipts.json MUST also invalidate cache immediately
        receipt_path = config.wiki_root / "methods" / wf_id / "panel-receipts.json"
        time.sleep(0.02)
        receipt_path.write_text(
            json.dumps({"panels": [{"panel_key": "fig01/A", "status": "smoke_tested", "script_path": "code/fig01_a.R"}]}),
            encoding="utf-8",
        )
        r4 = client.get(f"/api/papers/{wf_id}")
        assert r4.status_code == 200
        assert r4.json()["receipts_summary"]["smoke_tested"] == 1
        assert calls.count(wf_id) == 3


def test_thumb_decode_ceiling_supports_600dpi_and_preserves_413_guard(wiki_repo, tmp_path, monkeypatch):
    assert srv._THUMB_MAX_DECODE_PIXELS >= 80_000_000, "600-DPI composite figures (>40 MP) must not 413"
    config, _, _ = wiki_repo
    monkeypatch.setenv("RWIKI_THUMB_DIR", str(tmp_path / "thumbs"))
    _setup_paper_vault(config)

    # Guard still fires 413 when an image exceeds _THUMB_MAX_DECODE_PIXELS
    monkeypatch.setattr(srv, "_THUMB_MAX_DECODE_PIXELS", 200_000)
    with TestClient(create_app(config)) as client:
        r_413 = client.get("/files/gallery/gal-perf/figures/fig01_replica.png?w=360")
        assert r_413.status_code == 413


def test_isolated_lint_uses_file_mtimes_before_initial_build(wiki_repo, monkeypatch):
    config, _, _ = wiki_repo
    # Create 32 lightweight pages so vault is classified as large even before _initial_build().
    for i in range(32):
        write_page(
            config.wiki_root / "projects" / f"p-{i:02d}.md",
            {"type": "project", "id": f"p-{i:02d}", "title": f"课题 {i}"},
            BODY,
        )

    idx = WikiLiveIndex(config, lambda p, m: None, lambda: [], start_threads=False)
    assert len(idx.pages_by_path) == 0, "pages_by_path must still be empty before _initial_build()"
    assert len(idx._file_mtimes) >= 30

    called_subprocess = []

    def fake_run(cmd, **kw):
        called_subprocess.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

    monkeypatch.setattr("rwiki.live_index.subprocess.run", fake_run)
    result = idx._run_lint_isolated()
    assert result == []
    assert len(called_subprocess) == 1, "large vault must run lint out-of-process even when pages_by_path is empty"


def test_live_watcher_detects_external_write_promptly_at_low_idle_cpu(wiki_repo):
    config, _, _ = wiki_repo
    write_page(
        config.wiki_root / "templates" / "tpl-watch.md",
        {
            "type": "template",
            "id": "tpl-watch",
            "title": "初始标题",
            "status": "draft",
            "language": "r",
            "tags": [],
            "chart_types": [],
            "panels": [],
            "sources": [],
            "favorite": False,
        },
        BODY,
    )
    app = create_app(config)
    with TestClient(app) as client:
        assert client.get("/api/live/ops").status_code == 200
        idx = app.state.live_index
        sub = idx.subscribe()
        # External file edit (bypassing HTTP & notify_local_write)
        target = config.wiki_root / "templates" / "tpl-watch.md"
        raw = target.read_text(encoding="utf-8").replace("初始标题", "外部修改后标题")
        t0 = time.monotonic()
        target.write_text(raw, encoding="utf-8")
        got = b""
        while time.monotonic() - t0 < 3.0:
            try:
                got += sub.queue.get(timeout=0.1)
            except Exception:
                pass
            if b"templates/tpl-watch.md" in got:
                break
        elapsed = time.monotonic() - t0
        idx.unsubscribe(sub)
        assert b"templates/tpl-watch.md" in got, "OS watcher must push SSE delta on external file edit"
        assert elapsed < 1.5, f"external edit detection too slow: {elapsed:.2f}s"


def test_paper_detail_cache_invalidates_on_source_script_and_nested_gallery_images(wiki_repo, monkeypatch):
    import hashlib

    config, _, _ = wiki_repo
    wf_id = _setup_paper_vault(config)
    asset = config.wiki_root / "methods" / wf_id
    src_dir = asset / "source"
    src_dir.mkdir(parents=True, exist_ok=True)
    src_script = src_dir / "fig01_src.R"
    src_bytes = b"# original source panel script\n"
    src_script.write_bytes(src_bytes)
    expected_sha = hashlib.sha256(src_bytes).hexdigest()

    (asset / "panel-manifest.yaml").write_text(
        yaml.safe_dump({
            "schema_version": 2,
            "paper_id": "PMC-PERF-1",
            "gallery_entry": "gal-perf",
            "panels": [
                {
                    "panel_key": "fig01/A",
                    "figure": "Fig. 1",
                    "panel": "1A",
                    "evidence_tier": "local_recompute",
                    "script_path": "source/fig01_src.R",
                    "description": "Panel A from source/",
                }
            ],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (asset / "panel-receipts.json").write_text(
        json.dumps({
            "panels": [
                {
                    "panel_key": "fig01/A",
                    "status": "smoke_tested",
                    "script_path": "source/fig01_src.R",
                    "script_sha256": expected_sha,
                }
            ]
        }),
        encoding="utf-8",
    )
    gal = config.gallery_root / "gal-perf"
    nested_sbs = gal / "figures" / "fig01" / "compare" / "side_by_side.png"
    (gal / "meta.json").write_text(
        json.dumps({
            "workflow_id": wf_id,
            "paper_id": "PMC-PERF-1",
            "figures": [
                {
                    "slug": "fig01",
                    "label": "Fig. 1",
                    "replica": "figures/fig01_replica.png",
                    "side_by_side": "figures/fig01/compare/side_by_side.png",
                }
            ],
        }),
        encoding="utf-8",
    )
    time.sleep(0.05)

    real_detail = papers_api.get_paper_detail
    calls: list[str] = []

    def counted_detail(cfg, wid):
        calls.append(wid)
        return real_detail(cfg, wid)

    monkeypatch.setattr(papers_api, "get_paper_detail", counted_detail)

    with TestClient(create_app(config)) as client:
        # 1) Cold load + warm cache hit
        r1 = client.get(f"/api/papers/{wf_id}")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["receipts_summary"]["hash_matched"] == 1
        assert d1["receipts_summary"]["hash_mismatched"] == 0
        assert d1["figures"][0]["side_by_side_url"] is None
        assert calls.count(wf_id) == 1

        r2 = client.get(f"/api/papers/{wf_id}")
        assert r2.status_code == 200
        assert calls.count(wf_id) == 1

        # 2) Edit receipt-referenced `source/` script -> must invalidate and match direct recompute
        time.sleep(0.02)
        src_script.write_bytes(b"# mutated source panel script\n")
        r3 = client.get(f"/api/papers/{wf_id}")
        assert r3.status_code == 200
        d3 = r3.json()
        direct3 = real_detail(config, wf_id)
        assert d3 == direct3
        assert d3["receipts_summary"]["hash_matched"] == 0
        assert d3["receipts_summary"]["hash_mismatched"] == 1
        assert calls.count(wf_id) == 2

        # 3) Add nested gallery comparison image -> must invalidate and expose side_by_side_url
        time.sleep(0.02)
        nested_sbs.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 320), (10, 20, 30)).save(nested_sbs)
        r4 = client.get(f"/api/papers/{wf_id}")
        assert r4.status_code == 200
        d4 = r4.json()
        direct4 = real_detail(config, wf_id)
        assert d4 == direct4
        assert d4["figures"][0]["side_by_side_url"] == "/files/gallery/gal-perf/figures/fig01/compare/side_by_side.png"
        assert calls.count(wf_id) == 3

        # 4) Delete nested gallery comparison image -> must invalidate and clear side_by_side_url
        time.sleep(0.02)
        nested_sbs.unlink()
        r5 = client.get(f"/api/papers/{wf_id}")
        assert r5.status_code == 200
        d5 = r5.json()
        direct5 = real_detail(config, wf_id)
        assert d5 == direct5
        assert d5["figures"][0]["side_by_side_url"] is None
        assert calls.count(wf_id) == 4


def test_win_dir_watcher_partial_registration_and_rearm_failure_falls_back_cleanly(wiki_repo, monkeypatch):
    import os
    import sys
    import rwiki.live_index as li

    if os.name != "nt" or sys.platform != "win32":
        pytest.skip("Windows FindFirstChangeNotificationW specific test")

    config, _, _ = wiki_repo
    wf_id = _setup_paper_vault(config)
    gal_norm = os.path.normcase(str(config.gallery_root.resolve()))

    real_first = li._k32.FindFirstChangeNotificationW

    def partial_first(path_str, subtree, mask):
        if os.path.normcase(str(Path(path_str).resolve())) == gal_norm:
            return li._INVALID_HANDLE
        return real_first(path_str, subtree, mask)

    monkeypatch.setattr(li._k32, "FindFirstChangeNotificationW", partial_first)

    # 1) Direct watcher verification: wiki covered, gallery NOT covered
    app = create_app(config)
    with TestClient(app) as client:
        idx = app.state.live_index
        deadline = time.monotonic() + 3.0
        while idx._win_watcher is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert idx._win_watcher is not None and idx._win_watcher.active
        assert idx._win_watcher.covers(config.wiki_root) is True
        assert idx._win_watcher.covers(config.gallery_root) is False
        assert idx.fs_token(config.gallery_root) is None

        # Warm /api/papers/{wf_id}, then edit gallery meta.json -> MUST immediately reflect updated label
        r1 = client.get(f"/api/papers/{wf_id}")
        assert r1.status_code == 200
        assert r1.json()["figures"][0]["label"] == "Fig. 1"

        meta_path = config.gallery_root / "gal-perf" / "meta.json"
        time.sleep(0.02)
        meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
        meta_obj["figures"][0]["label"] = "Fig. 1 Updated"
        meta_path.write_text(json.dumps(meta_obj), encoding="utf-8")

        r2 = client.get(f"/api/papers/{wf_id}")
        assert r2.status_code == 200
        assert r2.json()["figures"][0]["label"] == "Fig. 1 Updated"

    # 2) FindNextChangeNotification failure must revoke coverage for that root group immediately
    monkeypatch.setattr(li._k32, "FindFirstChangeNotificationW", real_first)
    watcher = li._WinDirWatcher(root_groups={config.gallery_root: [(config.gallery_root, True)]})
    try:
        assert watcher.covers(config.gallery_root) is True
        monkeypatch.setattr(li._k32, "FindNextChangeNotification", lambda h: 0)
        (config.gallery_root / "gal-perf" / "trigger.tmp").write_text("x", encoding="utf-8")
        reason = watcher.wait(2.0)
        assert reason == "fs"
        assert watcher.covers(config.gallery_root) is False
    finally:
        watcher.close()
