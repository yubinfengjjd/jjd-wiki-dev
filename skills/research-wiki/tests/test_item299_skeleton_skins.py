# -*- coding: utf-8 -*-
"""Item #299: normalized bbox cropping, skin metadata validation, and template applications API."""
from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from PIL import Image

import rwiki.server as srv
from rwiki.pages import write_page
from rwiki.panel_manifest import candidate_panel_manifest_errors, panel_manifest_errors, validate_normalized_bbox
from rwiki.server import create_app

BODY = "<!-- user:start -->\n<!-- user:end -->\n\n<!-- facts:start -->\n<!-- facts:end -->\n"


def _write_template(root: Path, tid: str, *, aliases: list[str] | None = None) -> None:
    meta = {
        "type": "template",
        "id": tid,
        "title": f"模板 {tid}",
        "status": "ready",
        "panels": [],
        "language": "r",
        "tags": [],
        "chart_types": ["umap"],
        "favorite": False,
        "primary_method": "analysis-fixture",
        "style_tier": "variant",
        "journal_style": "FixtureJournal",
    }
    if aliases:
        meta["aliases"] = aliases
    write_page(root / "templates" / f"{tid}.md", meta, BODY)


def _write_workflow(root: Path, wf_id: str, title: str) -> None:
    write_page(
        root / "methods" / f"{wf_id}.md",
        {
            "type": "method",
            "id": wf_id,
            "title": title,
            "status": "ready",
            "method_kind": "workflow",
            "tags": [],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Fixture 2026"],
            "implementations": [],
            "favorite": False,
        },
        BODY,
    )


def _write_method_fixture(root: Path) -> None:
    write_page(
        root / "methods" / "analysis-fixture.md",
        {
            "type": "method",
            "id": "analysis-fixture",
            "title": "夹具分析方法",
            "status": "ready",
            "method_kind": "analysis",
            "tags": [],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": [],
            "implementations": [],
            "favorite": False,
        },
        BODY,
    )


def _quadrant_image(path: Path, size: int = 200) -> None:
    im = Image.new("RGB", (size, size), (245, 245, 245))
    for x in range(size // 4, size * 3 // 4):
        for y in range(size // 4, size * 3 // 4):
            im.putpixel((x, y), (220, 20, 60))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)


def test_bbox_crop_cache_pixels_and_negative_validation(wiki_repo, tmp_path, monkeypatch):
    config, _, _ = wiki_repo
    monkeypatch.setenv("RWIKI_THUMB_DIR", str(tmp_path / "thumbs"))
    srv._THUMB_MEM_CACHE.clear()
    _quadrant_image(config.wiki_root / "methods" / "bbox-fixture.png")
    gallery_img = config.gallery_root / "gal-bbox" / "figures" / "fig01.png"
    _quadrant_image(gallery_img)

    with TestClient(create_app(config)) as client:
        for prefix, rel in (
            ("/files/wiki", "methods/bbox-fixture.png"),
            ("/files/gallery", "gal-bbox/figures/fig01.png"),
        ):
            url = f"{prefix}/{rel}"
            r = client.get(url, params={"bbox": "0.25,0.25,0.5,0.5"})
            assert r.status_code == 200, r.text
            assert r.headers["content-type"].startswith("image/webp")
            assert "-b0.2500,0.2500,0.5000,0.5000-v2" in r.headers["etag"]
            im = Image.open(io.BytesIO(r.content))
            assert im.size == (100, 100)
            red, green, blue = im.convert("RGB").getpixel((50, 50))
            assert red > 180 and green < 80 and blue < 110

            r_w = client.get(url, params={"w": 320, "bbox": "0.25,0.25,0.5,0.5"})
            assert r_w.status_code == 200
            assert Image.open(io.BytesIO(r_w.content)).size == (100, 100)

            thumb_files = list((tmp_path / "thumbs").glob("*_b0.2500_0.2500_0.5000_0.5000_v2.webp"))
            assert thumb_files, "disk cache key must include quantized bbox"
            # A small thumbnail is memory-cached; removing the disk file and blocking PIL must not affect warm hits.
            for victim in thumb_files:
                victim.unlink()
            orig_open = Image.open
            monkeypatch.setattr(Image, "open", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("warm hit must not reopen image")))
            try:
                r_warm = client.get(url, params={"bbox": "0.25,0.25,0.5,0.5"})
                assert r_warm.status_code == 200
                r_304 = client.get(url, params={"bbox": "0.25,0.25,0.5,0.5"}, headers={"If-None-Match": r_warm.headers["etag"]})
                assert r_304.status_code == 304
            finally:
                monkeypatch.setattr(Image, "open", orig_open)

        bad_values = [
            "0.1,0.2,0.3",
            "a,b,c,d",
            "",
            "nan,0,0.5,0.5",
            "inf,0,0.5,0.5",
            "-0.1,0,0.5,0.5",
            "0.6,0,0.5,0.5",
            "0.5,0.5,0,0.2",
            "0.99,0.99,0.0001,0.0001",
        ]
        for raw in bad_values:
            assert client.get("/files/wiki/methods/bbox-fixture.png", params={"bbox": raw}).status_code == 400, raw
        assert client.get(
            "/files/wiki/methods/bbox-fixture.png",
            params={"bbox": "0.25,0.25,0.5,0.5", "crop": "left"},
        ).status_code == 400
        assert client.get("/files/wiki/../bbox-fixture.png", params={"bbox": "0.1,0.1,0.5,0.5"}).status_code == 404

        srv._THUMB_MEM_CACHE.clear()
        for victim in (tmp_path / "thumbs").glob("*.webp"):
            victim.unlink(missing_ok=True)
        monkeypatch.setattr(srv, "_THUMB_MAX_DECODE_PIXELS", 10_000)
        assert client.get("/files/wiki/methods/bbox-fixture.png", params={"bbox": "0.25,0.25,0.5,0.5"}).status_code == 413


def _minimal_workflow_manifest(skin_fields: dict | None = None) -> dict:
    panel = {
        "panel_key": "fig01/A",
        "figure": "Fig. 1",
        "panel": "1A",
        "evidence_tier": "local_recompute",
        "description": "fixture panel",
    }
    if skin_fields:
        panel.update(skin_fields)
    return {"schema_version": 1, "paper_id": "fixture", "panels": [panel]}


def test_panel_manifest_optional_skin_fields_validate_and_stay_backward_compatible(wiki_repo, tmp_path):
    config, _, _ = wiki_repo
    wf_id = "wf-manifest-fields"
    _write_workflow(config.wiki_root, wf_id, "可选字段清单夹具")
    wf_dir = config.wiki_root / "methods" / wf_id
    (wf_dir / "code" / "figures").mkdir(parents=True, exist_ok=True)
    (wf_dir / "code" / "figures" / "theme_tokens.R").write_text("# tokens\n", encoding="utf-8")
    manifest_path = wf_dir / "panel-manifest.yaml"
    wf_dir.mkdir(exist_ok=True)

    manifest_path.write_text(yaml.safe_dump(_minimal_workflow_manifest(), allow_unicode=True), encoding="utf-8")
    assert panel_manifest_errors(config, wf_id) == []

    valid = _minimal_workflow_manifest({
        "skin_summary": "原刊配色与字号适配",
        "bbox": [0.1, 0.2, 0.5, 0.4],
        "theme_tokens_path": "code/figures/theme_tokens.R",
    })
    manifest_path.write_text(yaml.safe_dump(valid, allow_unicode=True), encoding="utf-8")
    assert panel_manifest_errors(config, wf_id) == []
    assert validate_normalized_bbox([0.1, 0.2, 0.5, 0.4]) == [0.1, 0.2, 0.5, 0.4]

    invalid_cases = [
        ({"skin_summary": "   "}, "skin_summary"),
        ({"bbox": [0.1, 0.2, 0.3]}, "bbox"),
        ({"bbox": [0.1, True, 0.3, 0.4]}, "bbox"),
        ({"bbox": [0.6, 0.0, 0.5, 0.5]}, "bbox"),
        ({"bbox": [0.1, 0.1, 0.0, 0.5]}, "bbox"),
        ({"bbox": [0.1, 0.1, float("nan"), 0.5]}, "bbox"),
        ({"theme_tokens_path": "../secret.R"}, "theme_tokens_path"),
        ({"theme_tokens_path": "/etc/passwd"}, "theme_tokens_path"),
        ({"theme_tokens_path": "code/missing_tokens.R"}, "theme_tokens_path"),
    ]
    for fields, needle in invalid_cases:
        manifest_path.write_text(yaml.safe_dump(_minimal_workflow_manifest(fields), allow_unicode=True), encoding="utf-8")
        errors = panel_manifest_errors(config, wf_id)
        assert any(needle in error for error in errors), (fields, errors)

    candidate_dir = tmp_path / "candidate-workflow"
    (candidate_dir / "review").mkdir(parents=True)
    candidate_manifest = candidate_dir / "review" / "panel-manifest.yaml"
    candidate_manifest.write_text(yaml.safe_dump(_minimal_workflow_manifest(), allow_unicode=True), encoding="utf-8")
    assert candidate_panel_manifest_errors(config, candidate_dir, "wf-candidate") == []
    candidate_manifest.write_text(
        yaml.safe_dump(_minimal_workflow_manifest({"bbox": [0.6, 0.0, 0.5, 0.5]}), allow_unicode=True),
        encoding="utf-8",
    )
    candidate_errors = candidate_panel_manifest_errors(config, candidate_dir, "wf-candidate")
    assert any("bbox" in error for error in candidate_errors)


def _seed_applications_vault(config):
    root = config.wiki_root
    _write_method_fixture(root)
    _write_template(root, "tpl-skin", aliases=["legacy-skin"])
    _write_template(root, "tpl-empty")

    def workflow(wf_id: str, title: str, year: int, template_ref: str, extra_ref: bool = False):
        _write_workflow(root, wf_id, title)
        wf_dir = root / "methods" / wf_id
        (wf_dir / "code" / "panels").mkdir(parents=True, exist_ok=True)
        (wf_dir / "code" / "figures").mkdir(parents=True, exist_ok=True)
        (wf_dir / "notes").mkdir(parents=True, exist_ok=True)
        (wf_dir / "code" / "theme_tokens_wave2.R").write_text("# wave2 tokens\n", encoding="utf-8")
        (wf_dir / "code" / "figures" / "theme_tokens.R").write_text("# fallback tokens\n", encoding="utf-8")
        (wf_dir / "code" / "panels" / "theme_tokens_nested.R").write_text("# nested non-fallback\n", encoding="utf-8")
        (wf_dir / "notes" / "fig01_notes.md").write_text("# Fig 1 notes\n", encoding="utf-8")
        source_script = (
            "library(ggplot2)\n"
            "source(file.path(\n"
            "  here::here(), \"src\", \"figures\", \"theme_tokens_wave2.R\"\n"
            "))\n"
            "# panel script\n"
        )
        (wf_dir / "code" / "panels" / "fig01_a.R").write_text("# explicit token panel\n", encoding="utf-8")
        (wf_dir / "code" / "panels" / "fig01_b.R").write_text(source_script, encoding="utf-8")
        (wf_dir / "code" / "panels" / "fig01_c.R").write_text("# no source call\n", encoding="utf-8")
        panels = [
            {
                "panel_key": "fig01/A",
                "figure_slug": "fig01",
                "panel_letter": "A",
                "figure": "Fig. 1",
                "panel": "1A",
                "evidence_tier": "local_recompute",
                "template_disposition": "paper_variant",
                "template_id": template_ref,
                "script_path": "code/panels/fig01_a.R",
                "description": "显式令牌面板",
                "skin_summary": "Nature 原刊深蓝皮肤",
                "bbox": [0.1, 0.2, 0.5, 0.4],
                "theme_tokens_path": "code/figures/theme_tokens.R",
                "notes_file": "notes/fig01_notes.md",
            },
            {
                "panel_key": "fig01/B",
                "figure_slug": "fig01",
                "panel_letter": "B",
                "figure": "Fig. 1",
                "panel": "1B",
                "evidence_tier": "local_recompute",
                "template_disposition": "reuse_identical",
                "template_id": None if extra_ref else template_ref,
                "extra_templates": [template_ref] if extra_ref else [],
                "script_path": "code/panels/fig01_b.R",
                "description": "脚本 source 面板",
                "disposition_note": "  与原刊完全同构  ",
                "notes_file": "notes/fig01_notes.md",
            },
            {
                "panel_key": "fig01/C",
                "figure_slug": "fig01",
                "panel_letter": "C",
                "figure": "Fig. 1",
                "panel": "1C",
                "evidence_tier": "proxy",
                "template_disposition": "reuse_identical",
                "template_id": template_ref,
                "script_path": "code/panels/fig01_c.R",
                "description": "回退令牌面板",
                "disposition_note": "fallback",
            },
            {
                "panel_key": "fig02/A",
                "figure_slug": "fig02",
                "panel_letter": "A",
                "figure": "Fig. 2",
                "panel": "2A",
                "evidence_tier": "excluded_wet_lab",
                "template_id": template_ref,
                "description": "湿实验剔除",
            },
        ]
        (wf_dir / "panel-manifest.yaml").write_text(
            yaml.safe_dump(
                {
                    "schema_version": 2,
                    "paper_id": f"paper-{wf_id}",
                    "doi": f"10.0000/{wf_id}",
                    "journal": "Fixture Journal",
                    "year": year,
                    "gallery_entry": f"gal-{wf_id}",
                    "panels": panels,
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        gal = config.gallery_root / f"gal-{wf_id}"
        (gal / "figures").mkdir(parents=True, exist_ok=True)
        _quadrant_image(gal / "figures" / "fig01_replica.png")
        (gal / "meta.json").write_text(
            json.dumps(
                {
                    "workflow_id": wf_id,
                    "paper_id": f"paper-{wf_id}",
                    "journal": "Fixture Journal",
                    "year": year,
                    "figures": [
                        {"slug": "fig01", "label": "Fig. 1", "panels": ["A", "B", "C"], "replica": "figures/fig01_replica.png"}
                    ],
                }
            ),
            encoding="utf-8",
        )

    workflow("wf-new", "新论文工作流", 2026, "tpl-skin")
    workflow("wf-old", "旧论文工作流", 2022, "legacy-skin", extra_ref=True)
    time.sleep(0.05)


def test_template_applications_aggregation_urls_sorting_security_and_cache_invalidation(wiki_repo, tmp_path, monkeypatch):
    config, _, _ = wiki_repo
    monkeypatch.setenv("RWIKI_THUMB_DIR", str(tmp_path / "thumbs"))
    _seed_applications_vault(config)

    with TestClient(create_app(config)) as client:
        missing = client.get("/api/templates/no-such-template/applications")
        assert missing.status_code == 404

        empty = client.get("/api/templates/tpl-empty/applications", headers={"Accept-Encoding": "gzip"})
        assert empty.status_code == 200
        assert empty.headers.get("content-encoding") == "gzip"
        assert empty.json()["count"] == 0
        assert empty.json()["applications"] == []

        r = client.get("/api/templates/tpl-skin/applications", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200, r.text
        assert r.headers.get("content-encoding") == "gzip"
        payload = r.json()
        assert payload["template_id"] == "tpl-skin"
        assert payload["count"] == 6  # 3 panels in each of 2 workflows; excluded_wet_lab is filtered.
        apps = payload["applications"]
        assert {app["workflow_id"] for app in apps} == {"wf-new", "wf-old"}
        assert apps[0]["workflow_id"] == "wf-new", "year desc must sort first"
        assert [app["panel_letter"] for app in apps[:3]] == ["A", "B", "C"]

        first = apps[0]
        assert first["paper_title"] == "新论文工作流"
        assert first["journal"] == "Fixture Journal"
        assert first["year"] == 2026
        assert first["template_disposition"] == "paper_variant"
        assert first["skin_summary"] == "Nature 原刊深蓝皮肤"
        assert first["figure_url"] == "/files/gallery/gal-wf-new/figures/fig01_replica.png"
        assert first["bbox"] == [0.1, 0.2, 0.5, 0.4]
        assert first["preview_url"] == "/files/gallery/gal-wf-new/figures/fig01_replica.png?w=720&bbox=0.1000,0.2000,0.5000,0.4000"
        assert first["script_path"] == "code/panels/fig01_a.R"
        assert first["script_url"] == "/files/wiki/methods/wf-new/code/panels/fig01_a.R"
        assert first["theme_tokens_paths"] == ["code/figures/theme_tokens.R"]
        assert first["theme_tokens_urls"] == ["/files/wiki/methods/wf-new/code/figures/theme_tokens.R"]
        assert first["notes_url"] == "/files/wiki/methods/wf-new/notes/fig01_notes.md"
        assert client.get(first["script_url"]).status_code == 200
        assert "explicit token panel" in client.get(first["script_url"]).text

        second = apps[1]
        assert second["skin_summary"] == "与原刊完全同构"
        assert second["bbox"] is None
        assert second["preview_url"] == "/files/gallery/gal-wf-new/figures/fig01_replica.png?w=720"
        assert second["theme_tokens_paths"] == ["code/theme_tokens_wave2.R"]
        assert second["theme_tokens_urls"] == ["/files/wiki/methods/wf-new/code/theme_tokens_wave2.R"]

        third = apps[2]
        assert third["theme_tokens_paths"] == ["code/figures/theme_tokens.R", "code/theme_tokens_wave2.R"]
        assert all(not item.startswith("../") for item in third["theme_tokens_paths"])

        pages = client.get("/api/pages")
        assert pages.status_code == 200
        assert all("applications" not in item for item in pages.json()), "/api/pages must stay zero-bloat"

        # Hot cache must invalidate when panel-manifest.yaml changes.
        time.sleep(0.02)
        manifest_path = config.wiki_root / "methods" / "wf-new" / "panel-manifest.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["panels"][0]["skin_summary"] = "更新后的皮肤摘要"
        manifest_path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
        updated = client.get("/api/templates/tpl-skin/applications")
        assert updated.status_code == 200
        assert updated.json()["applications"][0]["skin_summary"] == "更新后的皮肤摘要"

        # Hot cache must invalidate when code/theme_tokens*.R or gallery/meta.json changes.
        time.sleep(0.02)
        (config.wiki_root / "methods" / "wf-new" / "code" / "theme_tokens_wave2.R").write_text("# changed wave2\n", encoding="utf-8")
        assert client.get("/api/templates/tpl-skin/applications").status_code == 200
        meta_path = config.gallery_root / "gal-wf-new" / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["figures"][0]["replica"] = "figures/changed.png"
        time.sleep(0.02)
        _quadrant_image(config.gallery_root / "gal-wf-new" / "figures" / "changed.png")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        changed = client.get("/api/templates/tpl-skin/applications")
        assert changed.json()["applications"][0]["figure_url"] == "/files/gallery/gal-wf-new/figures/changed.png"


def test_theme_tokens_execution_chain_for_python_and_multi_source_r(wiki_repo, tmp_path, monkeypatch):
    config, _, _ = wiki_repo
    monkeypatch.setenv("RWIKI_THUMB_DIR", str(tmp_path / "thumbs"))
    root = config.wiki_root
    _write_method_fixture(root)
    _write_template(root, "tpl-chain")

    wf_id = "wf-sun-chain"
    _write_workflow(root, wf_id, "Sun 2025 执行链测试工作流")
    wf_dir = root / "methods" / wf_id
    (wf_dir / "code" / "panels" / "fig04").mkdir(parents=True, exist_ok=True)
    (wf_dir / "code" / "panels" / "fig08").mkdir(parents=True, exist_ok=True)
    (wf_dir / "code" / "panels" / "fig09").mkdir(parents=True, exist_ok=True)
    (wf_dir / "code" / "theme_tokens.R").write_text("INK_BLACK <- '#111111'\n", encoding="utf-8")
    (wf_dir / "code" / "theme_tokens_wave2.R").write_text("PAL_CELLTYPE10 <- c(A='#E76F51')\n", encoding="utf-8")
    (wf_dir / "code" / "theme_tokens_wave3.R").write_text("PAL_W3 <- c('#2A52BE')\n", encoding="utf-8")
    (wf_dir / "code" / "theme_tokens_wave4.R").write_text("PAL_9_RISK <- c('#E31A1C')\n", encoding="utf-8")
    (wf_dir / "code" / "panels" / "theme_tokens_nested.R").write_text("# nested ignored\n", encoding="utf-8")

    (wf_dir / "code" / "panels" / "fig08" / "fig08_J.py").write_text("import pymupdf\nprint('ok')\n", encoding="utf-8")
    (wf_dir / "code" / "panels" / "fig04" / "fig04_A.R").write_text(
        'source(file.path(p_root, "src", "theme_tokens.R"))\n'
        'source(file.path(p_root, "src", "theme_tokens_wave2.R"))\n',
        encoding="utf-8",
    )
    (wf_dir / "code" / "panels" / "fig09" / "fig09_B.R").write_text(
        'source(file.path(p_root, "src", "theme_tokens.R"))\n'
        'source(file.path(p_root, "src", "theme_tokens_wave4.R"))\n',
        encoding="utf-8",
    )
    (wf_dir / "code" / "panels" / "fig04" / "fig04_C.R").write_text("# legacy R panel without source()\n", encoding="utf-8")
    (wf_dir / "code" / "panels" / "fig04" / "fig04_D.R").write_text("# explicit invalid path panel\n", encoding="utf-8")

    (wf_dir / "panel-manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "paper_id": "2025-sun-chain",
                "journal": "IJBM",
                "year": 2025,
                "gallery_entry": "gal-sun-chain",
                "panels": [
                    {
                        "panel_key": "fig08/J",
                        "figure": "Fig. 8",
                        "figure_slug": "fig08",
                        "panel": "8J",
                        "panel_letter": "J",
                        "evidence_tier": "local_recompute",
                        "template_disposition": "paper_variant",
                        "template_id": "tpl-chain",
                        "script_path": "code/panels/fig08/fig08_J.py",
                        "description": "Python docking composite panel",
                    },
                    {
                        "panel_key": "fig04/A",
                        "figure": "Fig. 4",
                        "figure_slug": "fig04",
                        "panel": "4A",
                        "panel_letter": "A",
                        "evidence_tier": "local_recompute",
                        "template_disposition": "paper_variant",
                        "template_id": "tpl-chain",
                        "script_path": "code/panels/fig04/fig04_A.R",
                        "theme_tokens_path": "code/theme_tokens_wave2.R",
                        "description": "Dual-source R panel wave2",
                    },
                    {
                        "panel_key": "fig09/B",
                        "figure": "Fig. 9",
                        "figure_slug": "fig09",
                        "panel": "9B",
                        "panel_letter": "B",
                        "evidence_tier": "local_recompute",
                        "template_disposition": "paper_variant",
                        "template_id": "tpl-chain",
                        "script_path": "code/panels/fig09/fig09_B.R",
                        "theme_tokens_path": "code/theme_tokens_wave4.R",
                        "description": "Dual-source R panel wave4",
                    },
                    {
                        "panel_key": "fig04/C",
                        "figure": "Fig. 4",
                        "figure_slug": "fig04",
                        "panel": "4C",
                        "panel_letter": "C",
                        "evidence_tier": "local_recompute",
                        "template_disposition": "paper_variant",
                        "template_id": "tpl-chain",
                        "script_path": "code/panels/fig04/fig04_C.R",
                        "description": "Legacy R panel fallback",
                    },
                    {
                        "panel_key": "fig04/D",
                        "figure": "Fig. 4",
                        "figure_slug": "fig04",
                        "panel": "4D",
                        "panel_letter": "D",
                        "evidence_tier": "local_recompute",
                        "template_disposition": "paper_variant",
                        "template_id": "tpl-chain",
                        "script_path": "code/panels/fig04/fig04_D.R",
                        "theme_tokens_path": "../secret.R",
                        "description": "Out-of-bounds explicit path",
                    },
                ],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    time.sleep(0.05)

    with TestClient(create_app(config)) as client:
        res = client.get("/api/templates/tpl-chain/applications")
        assert res.status_code == 200, res.text
        by_key = {item["panel_key"]: item for item in res.json()["applications"]}

        assert by_key["fig08/J"]["theme_tokens_paths"] == []
        assert by_key["fig08/J"]["theme_tokens_urls"] == []

        assert by_key["fig04/A"]["theme_tokens_paths"] == ["code/theme_tokens.R", "code/theme_tokens_wave2.R"]
        assert by_key["fig04/A"]["theme_tokens_urls"] == [
            f"/files/wiki/methods/{wf_id}/code/theme_tokens.R",
            f"/files/wiki/methods/{wf_id}/code/theme_tokens_wave2.R",
        ]

        assert by_key["fig09/B"]["theme_tokens_paths"] == ["code/theme_tokens.R", "code/theme_tokens_wave4.R"]
        assert by_key["fig09/B"]["theme_tokens_urls"] == [
            f"/files/wiki/methods/{wf_id}/code/theme_tokens.R",
            f"/files/wiki/methods/{wf_id}/code/theme_tokens_wave4.R",
        ]

        assert by_key["fig04/C"]["theme_tokens_paths"] == [
            "code/theme_tokens.R",
            "code/theme_tokens_wave2.R",
            "code/theme_tokens_wave3.R",
            "code/theme_tokens_wave4.R",
        ]
        assert by_key["fig04/D"]["theme_tokens_paths"] == []
