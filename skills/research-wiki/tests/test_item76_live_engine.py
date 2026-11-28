# -*- coding: utf-8 -*-
"""Item #76 live engine: incremental live index, SSE delta sync, /api/live/ops,
paper notes, ?crop= serving, and resident-launcher plumbing."""
import io
import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from PIL import Image
from fastapi.testclient import TestClient

from rwiki.live_index import WikiLiveIndex
from rwiki.pages import write_page
from rwiki.server import create_app

BODY = (
    "<!-- user:start -->\n<!-- user:end -->\n\n"
    "## 适用\n\n夹具页面；不代表科学有效性。\n\n"
    "<!-- facts:start -->\n<!-- facts:end -->\n"
)


def _template_meta(tid="tpl-a", **overrides):
    meta = {
        "type": "template", "id": tid, "title": "模板A", "status": "draft",
        "language": "r", "tags": [], "chart_types": [], "panels": [],
        "sources": [], "favorite": False,
    }
    meta.update(overrides)
    return meta


def _write_template(root, tid="tpl-a", **overrides):
    write_page(root / "templates" / f"{tid}.md", _template_meta(tid, **overrides), BODY)


def _write_method(root, mid="m-one", **overrides):
    meta = {
        "type": "method", "id": mid, "title": "方法一", "status": "draft",
        "method_kind": "analysis", "summary": "x", "tags": [], "inputs": [],
        "outputs": [], "source": {"kind": "written"}, "license": "MIT",
        "cite": ["c"], "implementations": [], "favorite": False,
    }
    meta.update(overrides)
    write_page(root / "methods" / f"{mid}.md", meta, BODY)


def _write_scenario(root, sid="s-one", **overrides):
    meta = {"type": "scenario", "id": sid, "title": "场景一", "status": "draft",
            "tags": [], "picks": []}
    meta.update(overrides)
    write_page(root / "scenarios" / f"{sid}.md", meta, BODY)


def _paper_json(pdir: Path, **overrides):
    meta = {
        "paper_id": pdir.name, "title": "演示论文", "journal": "Nature",
        "year": 2026, "doi": "10.x/y", "pmcid": "PMC1", "revision": 1,
        "generation": 1,
        "workflow": {"schema_version": 1, "approvals": [], "figure_reviews": {},
                     "exclusions": []},
    }
    meta.update(overrides)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "paper.json").write_text(json.dumps(meta, ensure_ascii=False),
                                   encoding="utf-8", newline="\n")
    return meta


def _make_index(config, **kw):
    def page_builder(path, meta):
        return {"path": path.resolve().relative_to(config.wiki_root).as_posix(), "meta": meta}

    def all_pages():
        from rwiki.catalog import readable_pages
        return [page_builder(path, meta) for path, meta in readable_pages(config.wiki_root)]

    return WikiLiveIndex(config, page_builder, all_pages,
                         start_threads=False, **kw)


@pytest.fixture
def live_vault(wiki_repo, tmp_path):
    config, config_path, vault = wiki_repo
    root = config.wiki_root
    _write_template(root, "tpl-gold", craft_tier="gold", style_tier="default")
    _write_template(root, "tpl-std")
    (root / "templates" / "tpl-gold").mkdir(exist_ok=True)
    (root / "templates" / "tpl-gold" / "spec.json").write_text(json.dumps({
        "tables": {"expr": {"interface": "matrix.csv"}, "meta": {"interface": "samples.csv"}}
    }), encoding="utf-8")
    _write_method(root, "m-one", implementations=[{"id": "py", "language": "python"}])
    _write_scenario(root, "s-one", preconditions=["interfaces/x.md"],
                    steps=[{"id": "s1", "title": "第一步", "preconditions": ["methods/m-one.md"]}])
    sources = tmp_path / "src"
    _paper_json(sources / "papers" / "demo-paper")
    return replace(config, sources_root=sources)


def _wait_for(predicate, timeout=5.0, step=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


# ---------- live index core ----------

def test_live_index_initial_build_and_ops(live_vault):
    idx = _make_index(live_vault)
    idx._ensure_built()
    assert "templates/tpl-gold.md" in idx.pages_by_path
    ops = idx.get_ops_snapshot()
    counts = ops["counts"]
    assert counts["templates_gold"] == 1 and counts["templates_standard"] == 1
    assert counts["templates_defaults"] == 1
    assert counts["methods_families"] == 1 and counts["methods_impls"] == 1
    assert counts["scenarios_active"] == 1
    assert counts["live_papers"] == 1
    paper = ops["live_papers"][0]
    assert paper["paper_id"] == "demo-paper" and paper["stage_number"] == 2
    assert set(paper["gates"]) == {"plan", "deps", "visual", "mark_ready"}
    assert len(paper["todo_checklist"]) == 9
    assert ops["rev"] == idx.rev


def test_apply_changes_reparses_only_touched(live_vault, monkeypatch):
    import rwiki.live_index as li

    idx = _make_index(live_vault)
    calls = []
    real_read = li.read_page

    def counted(path, *a, **k):
        calls.append(Path(path).name)
        return real_read(path, *a, **k)

    monkeypatch.setattr(li, "read_page", counted)
    idx._ensure_built()
    rev0 = idx.rev
    idx.apply_changes({"templates/tpl-gold.md"}, set())
    assert idx.rev == rev0 + 1
    assert calls == ["tpl-gold.md"]
    evt = idx.event_ring[-1]
    assert evt["kind"] == "page_upsert" and evt["paths"] == ["templates/tpl-gold.md"]
    assert evt["pages"][0]["path"] == "templates/tpl-gold.md"


def test_apply_changes_delete_and_companion(live_vault):
    idx = _make_index(live_vault)
    idx.apply_changes(set(), {"templates/tpl-std.md"})
    assert "templates/tpl-std.md" not in idx.pages_by_path
    assert idx.event_ring[-1]["kind"] == "page_delete"

    idx.apply_changes({"templates/tpl-gold/spec.json"}, set())
    evt = idx.event_ring[-1]
    assert evt["kind"] == "page_upsert" and evt["paths"] == ["templates/tpl-gold.md"]


def test_paper_update_event(live_vault):
    idx = _make_index(live_vault)
    pdir = live_vault.sources_root / "papers" / "demo-paper"
    meta = json.loads((pdir / "paper.json").read_text(encoding="utf-8"))
    meta["workflow"]["approvals"] = [{"gate": "plan", "action": "approve"}]
    (pdir / "paper.json").write_text(json.dumps(meta), encoding="utf-8")
    idx.apply_changes({"paper::demo-paper"}, set())
    evt = idx.event_ring[-1]
    assert evt["kind"] == "paper_update" and evt["paths"] == ["demo-paper"]
    assert idx.live_papers["demo-paper"]["gates"]["plan"]["passed"] is True


def test_paper_ready_stage(live_vault):
    pdir = live_vault.sources_root / "papers" / "demo-paper"
    (pdir / "intake").mkdir(parents=True, exist_ok=True)
    (pdir / "intake" / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
    for rel in ("extracted/methods_computational.md", "extracted/captions.json",
                "extracted/step_supp_map.json", "extracted/excluded_wet_lab.md"):
        (pdir / rel).parent.mkdir(parents=True, exist_ok=True)
        (pdir / rel).write_text("x", encoding="utf-8")
    (pdir / "plan.md").write_text("# plan", encoding="utf-8")
    meta = {
        "paper_id": "demo-paper", "title": "t", "revision": 7, "generation": 1,
        "pdf_path": "intake/paper.pdf", "parse_intake_digest": "abc",
        "published_workflow_id": "m-one",
        "workflow": {"schema_version": 1,
                     "approvals": [{"gate": "plan", "action": "approve"},
                                   {"gate": "deps", "action": "approve"}],
                     "figure_reviews": {"fig01": {"verdict": "pass", "rubric_version": 1}},
                     "exclusions": []},
        "figures": [{"fig_id": "fig01", "figure": "Fig. 1", "kind": "main"}],
    }
    (pdir / "paper.json").write_text(json.dumps(meta), encoding="utf-8")
    _write_method(live_vault.wiki_root, "m-one", status="ready")
    idx = _make_index(live_vault)
    idx._ensure_built()
    paper = idx.live_papers["demo-paper"]
    assert paper["stage"] == "ready" and paper["stage_number"] == 8
    assert paper["gates"]["visual"]["passed"] is True
    assert paper["gates"]["mark_ready"]["passed"] is True
    assert paper["todo_checklist"][-1]["status"] == "done"


def test_watcher_coalesces_burst(live_vault):
    idx = _make_index(live_vault, poll_interval_s=0.02, debounce_ms=60)
    idx.start()
    try:
        sub = idx.subscribe()
        root = live_vault.wiki_root
        for i in range(20):
            write_page(root / "templates" / "tpl-std.md",
                       _template_meta("tpl-std", round=i), BODY)
        rev_seen = _wait_for(lambda: idx.rev > 1, timeout=5)
        assert rev_seen
        time.sleep(0.3)  # let any stragglers flush
        frames = []
        while True:
            try:
                frames.append(sub.queue.get_nowait())
            except Exception:
                break
        delta = [f for f in frames
                 if b"event: page_upsert" in f or b"event: page_delete" in f
                 or b"event: paper_update" in f]
        assert 1 <= len(delta) <= 2
        assert all(len(f) < 4096 for f in frames)
        body = b"".join(delta).decode("utf-8")
        assert "templates/tpl-std.md" in body
    finally:
        idx.stop()


def test_delta_event_size_budget(live_vault):
    idx = _make_index(live_vault)
    big_pages = [{"path": f"templates/bulk-{i}.md",
                  "meta": {"type": "template", "title": "x" * 400,
                           "status": "draft", "craft_tier": "gold"}}
                 for i in range(50)]
    ev = {"rev": 9, "kind": "page_upsert", "paths": [p["path"] for p in big_pages],
          "pages": big_pages, "ops": idx.get_ops_snapshot()}
    frame = idx.format_delta_event(ev)
    assert len(frame) < 4096
    assert b"refetch_paths" in frame or b'"pages"' in frame
    # Guaranteed fallback: resync always fits.
    assert b"event:" in frame


# ---------- HTTP surface ----------

@pytest.fixture
def client(live_vault):
    app = create_app(live_vault)
    with TestClient(app) as c:
        yield c, app


def test_ops_endpoint_etag(client):
    c, app = client
    resp = c.get("/api/live/ops")
    assert resp.status_code == 200
    snap = resp.json()
    assert snap["counts"]["templates_gold"] == 1
    assert snap["live_papers"][0]["paper_id"] == "demo-paper"
    assert snap["health"]["lint"]["ok"] in (True, False)
    etag = resp.headers["etag"]
    assert etag.startswith('"ops-rev-')
    assert c.get("/api/live/ops", headers={"If-None-Match": etag}).status_code == 304


def test_pages_fast_path_etag(client):
    c, _ = client
    resp = c.get("/api/pages")
    assert resp.status_code == 200
    records = resp.json()
    tpl = next(r for r in records if r["path"] == "templates/tpl-gold.md")
    assert tpl["craft_tier"] == "gold" and tpl["meta"]["craft_tier"] == "gold"
    assert tpl["interfaces"] == ["matrix.csv", "samples.csv"]
    scen = next(r for r in records if r["path"] == "scenarios/s-one.md")
    assert set(scen["preconditions"]) == {"interfaces/x.md", "methods/m-one.md"}
    etag = resp.headers["etag"]
    assert etag.startswith('"pages-rev-')
    assert c.get("/api/pages", headers={"If-None-Match": etag}).status_code == 304


def test_playbooks_preconditions(client):
    c, _ = client
    resp = c.get("/api/playbooks")
    assert resp.status_code == 200
    data = resp.json()
    scen = next(s for s in data["scenarios"] if s["id"] == "s-one")
    assert scen["preconditions"] == ["interfaces/x.md"]


def test_events_once_and_replay(client):
    c, app = client
    idx = app.state.live_index
    with c.stream("GET", "/api/events?once=true") as resp:
        body = resp.read().decode("utf-8")
    assert resp.status_code == 200
    assert "event: hello" in body and '"kind":"hello"' in body

    idx.apply_changes({"templates/tpl-std.md"}, set())
    with c.stream("GET", "/api/events?once=true&last_event_id=0") as resp:
        body = resp.read().decode("utf-8")
    assert "page_upsert" in body and "templates/tpl-std.md" in body
    with c.stream("GET", "/api/events?once=true",
                  headers={"Last-Event-ID": str(idx.rev)}) as resp:
        body2 = resp.read().decode("utf-8")
    assert "page_upsert" not in body2


def test_events_resync_on_gap(client):
    c, app = client
    idx = app.state.live_index
    for _ in range(130):
        idx.apply_changes({"templates/tpl-std.md"}, set())
    with c.stream("GET", "/api/events?once=true&last_event_id=1") as resp:
        body = resp.read().decode("utf-8")
    assert '"kind":"resync"' in body or "event: resync" in body


def test_notify_local_write_pushes_delta(client):
    c, app = client
    idx = app.state.live_index
    sub = idx.subscribe()
    resp = c.post("/api/templates/tpl-std/favorite", json={"value": True})
    assert resp.status_code == 200
    deadline = time.monotonic() + 3
    got = []
    while time.monotonic() < deadline:
        try:
            got.append(sub.queue.get(timeout=0.1))
        except Exception:
            pass
        if b"templates/tpl-std.md" in b"".join(got):
            break
    idx.unsubscribe(sub)
    assert b"templates/tpl-std.md" in b"".join(got)
    idx2 = c.get("/api/pages").json()
    tpl = next(r for r in idx2 if r["path"] == "templates/tpl-std.md")
    assert tpl["meta"]["favorite"] is True


def test_no_thread_leak_after_client_close(live_vault):
    before = {t.name for t in threading.enumerate()}
    for _ in range(3):
        app = create_app(live_vault)
        with TestClient(app):
            assert any(t.name == "rwiki-live-watch" for t in threading.enumerate())
    leaked = {t.name for t in threading.enumerate()} - before
    assert not any(n.startswith("rwiki-live-") for n in leaked)


def test_health_snapshot_fills(client):
    c, app = client
    idx = app.state.live_index
    ok = _wait_for(lambda: bool(idx.health_snapshot.get("computed_at")), timeout=10)
    assert ok
    git = idx.health_snapshot["git"]
    assert git["available"] is True
    assert git["short_head"]


def test_crop_half_image(client, live_vault):
    c, _ = client
    img = Image.new("RGB", (800, 400), (10, 20, 30))
    path = live_vault.wiki_root / "templates" / "tpl-gold" / "preview.png"
    img.save(path)
    rel = "templates/tpl-gold/preview.png"
    resp = c.get(f"/files/wiki/{rel}?crop=left")
    assert resp.status_code == 200 and resp.headers["content-type"] == "image/webp"
    half = Image.open(io.BytesIO(resp.content))
    assert (half.width, half.height) == (400, 400)
    resp2 = c.get(f"/files/wiki/{rel}?crop=right&w=160")
    half2 = Image.open(io.BytesIO(resp2.content))
    assert (half2.width, half2.height) == (160, 160)
    assert c.get(f"/files/wiki/{rel}?crop=middle").status_code == 422


def test_paper_notes(client, live_vault):
    c, _ = client
    root = live_vault.wiki_root
    workflow_id = "wf-demo"
    _write_method(root, workflow_id, status="ready", method_kind="analysis",
                  method_family="paper_workflow")
    (root / "methods" / workflow_id).mkdir(exist_ok=True)
    (root / "methods" / workflow_id / "panel-manifest.yaml").write_text(
        yaml.safe_dump({"schema_version": 2, "panels": []}), encoding="utf-8")
    notes_dir = root / "methods" / workflow_id / "notes"
    notes_dir.mkdir()
    (notes_dir / "fig01_notes.md").write_text("# Fig 1 复审备注\n\nD1 通过。\n",
                                            encoding="utf-8")
    gallery = live_vault.gallery_root / "g-demo"
    gallery.mkdir()
    (gallery / "meta.json").write_text(json.dumps({
        "workflow_id": workflow_id, "paper_id": "demo-paper",
        "figures": [{"slug": "fig01", "label": "Fig 1", "replica": "fig01.png"}],
    }), encoding="utf-8")

    detail = c.get(f"/api/papers/{workflow_id}")
    assert detail.status_code == 200
    notes = detail.json()["notes"]
    assert notes == [{"name": "fig01_notes.md", "title": "Fig 1 复审备注",
                      "figure_slug": "fig01", "size": notes[0]["size"]}]

    note = c.get(f"/api/papers/{workflow_id}/note?name=fig01_notes.md")
    assert note.status_code == 200
    assert note.json()["title"] == "Fig 1 复审备注"
    assert "D1 通过" in note.json()["text"]
    assert c.get(f"/api/papers/{workflow_id}/note?name=missing.md").status_code == 404
    assert c.get(f"/api/papers/{workflow_id}/note?name=..%2Fsecret.md").status_code == 404
    assert c.get(f"/api/papers/{workflow_id}/note?name=fig01.txt").status_code == 404
    assert c.get(f"/api/papers/{workflow_id}/note?name=.hidden.md").status_code == 404
