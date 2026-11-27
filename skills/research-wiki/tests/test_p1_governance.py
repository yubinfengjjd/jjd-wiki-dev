# -*- coding: utf-8 -*-
"""P1 governance engine (Module A): orphan-script manifest gates, craft_tier
ranking/display, `promote-default` slot workflow, and scenario preconditions."""
import json
from pathlib import Path

import pytest
import yaml

import rwiki.agent_flow as agent_flow_mod
from rwiki.catalog import CRAFT_TIERS, craft_tier_rank
from rwiki.context_pack import build_context_pack
from rwiki.curation_workflow import promote_default_template
from rwiki.errors import WikiError
from rwiki.finder import CATALOG, catalog_records, format_find, write_catalog
from rwiki.lint import lint, metadata_errors
from rwiki.method_manifest import method_manifest_errors
from rwiki.pages import read_page, write_page
from rwiki.panel_manifest import panel_manifest_errors
from rwiki.search import RANKING, rank_export
from rwiki.suggest import format_next_steps

BODY = (
    "<!-- user:start -->\n<!-- user:end -->\n\n"
    "## 适用\n\n隔离软件夹具页面；不代表科学有效性。\n\n"
    "<!-- facts:start -->\n<!-- facts:end -->\n"
)

HELPER_NAMES = (
    "_panel_common.R", "_fig_common.py", "plot_helpers.R", "plot_helper.py",
    "common_utils.py", "theme_nature.R", "compose_fig01.R", "__init__.py",
)


def _write_taxonomy(config):
    """受控词表写入 config.taxonomy（JSON 内容，与 load_taxonomy 的 read_json 一致）。"""
    config.taxonomy.write_text(json.dumps({
        "scenarios": {
            "single-cell": {"label": "单细胞"},
            "bulk": {"label": "批量"},
        },
    }, ensure_ascii=False), encoding="utf-8", newline="\n")


def _method_meta(mid="test-m", **overrides):
    meta = {
        "type": "method", "id": mid, "title": "夹具分析方法", "status": "draft",
        "method_kind": "analysis", "summary": "一句摘要",
        "data_contract": {"input": "输入表", "output": "输出表"},
        "tags": ["single-cell"], "inputs": [], "outputs": [],
        "source": {"kind": "written"}, "license": "MIT",
        "cite": ["夹具引用 2026"], "favorite": False,
    }
    meta.update(overrides)
    return meta


def _template_meta(tid, **overrides):
    meta = {
        "type": "template", "id": tid, "title": "火山图模板", "status": "draft",
        "language": "r", "tags": ["single-cell"], "chart_types": ["volcano"],
        "panels": [], "favorite": False, "sources": ["methods/test-m"],
        "primary_method": "test-m",
    }
    meta.update(overrides)
    return meta


def _write_method(root, mid="test-m", **overrides):
    write_page(root / "methods" / f"{mid}.md", _method_meta(mid, **overrides), BODY)
    return root / "methods" / f"{mid}.md"


def _write_template(root, tid, **overrides):
    write_page(root / "templates" / f"{tid}.md", _template_meta(tid, **overrides), BODY)
    return root / "templates" / f"{tid}.md"


def _write_chart_type(root, slug="volcano"):
    """facts 刷新会生成 [[chart-types/<slug>]] 链接；缺页会报断链。"""
    write_page(root / "chart-types" / f"{slug}.md",
               {"type": "chart-type", "slug": slug, "title": "火山图"}, BODY)
    return root / "chart-types" / f"{slug}.md"


def _seed_gallery(config, entry="demo-entry", figures=None):
    """给 v2 panel-manifest 的 gallery_entry 校验提供最小画廊 meta.json。"""
    target = config.gallery_root / entry
    target.mkdir(parents=True, exist_ok=True)
    figures = figures if figures is not None else [
        {"slug": "fig01", "replica": "fig01.png", "panels": ["A"]},
    ]
    for fig in figures:
        replica = fig.get("replica")
        if replica:
            (target / replica).write_bytes(b"\x89PNG\r\n\x1a\n")
    (target / "meta.json").write_text(
        json.dumps({"figures": figures}, ensure_ascii=False), encoding="utf-8", newline="\n")


def _panel_manifest(asset: Path, panels, **fields):
    data = {"schema_version": 2, "panels": panels}
    data.update(fields)
    (asset / "panel-manifest.yaml").write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")


def _computed_panel(script="code/panels/fig01_a.R"):
    return {
        "panel_key": "fig01/A", "figure_slug": "fig01", "panel_letter": "A",
        "evidence_tier": "local_recompute", "script_path": script,
        "template_disposition": "paper_specific_only",
        "disposition_note": "仅本文使用",
    }


def _method_manifest(asset: Path, workflow_id, steps, schema_version=2):
    data = {
        "schema_version": schema_version,
        "paper_id": "demo-paper", "workflow_id": workflow_id, "steps": steps,
    }
    (asset / "method-manifest.yaml").write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")


def _step(sid, script):
    return {
        "step_id": sid, "title": f"步骤 {sid}", "script_path": script,
        "method_disposition": "paper_specific_only", "disposition_note": "仅本文使用",
    }


def _touch(asset: Path, rel: str):
    target = asset / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# fixture\n", encoding="utf-8", newline="\n")


# ---------- A1: panel-manifest orphan script gate ----------

def test_panel_manifest_orphan_script_gate(wiki_repo):
    config, _, _ = wiki_repo
    asset = config.wiki_root / "methods" / "m-orphan"
    _touch(asset, "code/panels/fig01_a.R")
    _touch(asset, "code/panels/fig02_z.py")
    _panel_manifest(asset, [_computed_panel()], gallery_entry="demo-entry")
    _seed_gallery(config)

    errors = panel_manifest_errors(config, asset)
    orphans = [e for e in errors if "孤儿面板脚本" in e]
    assert len(orphans) == 1 and "code/panels/fig02_z.py" in orphans[0]


def test_panel_manifest_helper_exemptions(wiki_repo):
    config, _, _ = wiki_repo
    asset = config.wiki_root / "methods" / "m-helpers"
    _touch(asset, "code/panels/fig01_a.R")
    for name in HELPER_NAMES:
        _touch(asset, f"code/panels/{name}")
    _panel_manifest(asset, [_computed_panel()], gallery_entry="demo-entry")
    _seed_gallery(config)
    assert panel_manifest_errors(config, asset) == []


def test_panel_manifest_nested_orphan_and_v1_skip(wiki_repo):
    config, _, _ = wiki_repo
    asset = config.wiki_root / "methods" / "m-nested"
    _touch(asset, "code/panels/fig01_a.R")
    _touch(asset, "code/panels/sup/fig03_z.R")
    _panel_manifest(asset, [_computed_panel()], gallery_entry="demo-entry")
    _seed_gallery(config)
    errors = panel_manifest_errors(config, asset)
    assert any("code/panels/sup/fig03_z.R" in e for e in errors)

    # schema_version < 2 的旧 manifest 不启用孤儿门禁
    asset_v1 = config.wiki_root / "methods" / "m-v1"
    _touch(asset_v1, "code/panels/fig09_z.py")
    _panel_manifest(
        asset_v1,
        [{"figure": "Fig. 1", "panel": "A", "evidence_tier": "excluded_schematic"}],
        schema_version=1,
    )
    assert panel_manifest_errors(config, asset_v1) == []


# ---------- A1: method-manifest orphan step gate ----------

def test_method_manifest_orphan_step_scripts(wiki_repo):
    config, _, _ = wiki_repo
    asset = config.wiki_root / "methods" / "wf-orphan"
    _touch(asset, "code/steps/01_load.R")
    _touch(asset, "code/steps/02_extra.R")
    _touch(asset, "code/03_orphan.py")
    _method_manifest(asset, "wf-orphan", [_step("s01", "code/steps/01_load.R")])

    errors = method_manifest_errors(config, asset)
    orphans = [e for e in errors if "孤儿分析步骤脚本" in e]
    assert len(orphans) == 2
    assert any("code/steps/02_extra.R" in e for e in orphans)
    assert any("code/03_orphan.py" in e for e in orphans)


def test_method_manifest_all_declared_and_v1_skip(wiki_repo):
    config, _, _ = wiki_repo
    asset = config.wiki_root / "methods" / "wf-clean"
    _touch(asset, "code/steps/01_load.R")
    _touch(asset, "code/03_stats.py")
    for name in ("step_utils.py", "_shared.R"):
        _touch(asset, f"code/steps/{name}")
    _method_manifest(asset, "wf-clean", [
        _step("s01", "code/steps/01_load.R"),
        _step("s02", "code/03_stats.py"),
    ])
    assert method_manifest_errors(config, asset) == []

    # schema_version 1 的旧 workflow 含编号脚本不报错
    asset_v1 = config.wiki_root / "methods" / "wf-legacy"
    _touch(asset_v1, "code/steps/01_load.R")
    _touch(asset_v1, "code/09_legacy.py")
    _method_manifest(asset_v1, "wf-legacy", [_step("s01", "code/steps/01_load.R")],
                     schema_version=1)
    assert method_manifest_errors(config, asset_v1) == []


# ---------- A2: craft_tier metadata validation + helpers ----------

def test_craft_tier_metadata_validation():
    base = _template_meta("tpl-x")
    assert metadata_errors({**base, "craft_tier": "platinum"}) == [
        "craft_tier 必须为 gold、standard 或 legacy"]
    for tier in (*CRAFT_TIERS, None):
        errors = metadata_errors({**base, "craft_tier": tier})
        assert "craft_tier 必须为 gold、standard 或 legacy" not in errors
    assert metadata_errors(base) == []


def test_craft_tier_rank_values():
    assert craft_tier_rank("gold") == 0
    assert craft_tier_rank("standard") == 1
    assert craft_tier_rank("legacy") == 2
    assert craft_tier_rank(None) == 1
    assert craft_tier_rank("platinum") == 1
    assert craft_tier_rank("") == 1


# ---------- A2: catalog.jsonl / find / show exposure ----------

def test_craft_tier_in_catalog_and_find(wiki_repo):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    _write_template(root, "tpl-gold", craft_tier="gold")
    _write_template(root, "tpl-plain")

    write_catalog(config)
    rows = {
        json.loads(line)["id"]: json.loads(line)
        for line in (root / CATALOG).read_text(encoding="utf-8").splitlines() if line.strip()
    }
    assert rows["tpl-gold"]["craft_tier"] == "gold"
    assert "craft_tier" not in rows["tpl-plain"]

    records = {r["id"]: r for r in catalog_records(config)}
    assert records["tpl-gold"]["craft_tier"] == "gold"
    assert "craft_tier" not in records["tpl-plain"]

    text = format_find([{
        "kind": "template", "id": "tpl-gold", "title": "火山图模板", "status": "draft",
        "style_tier": "default", "journal_style": "nature", "craft_tier": "gold",
        "why": ["测试"], "summary": "", "use": "wiki.py use tpl-gold --project <课题目录>",
    }])
    assert "· gold" in text and "nature" in text


# ---------- A2: find/rank ordering ----------

def _rank_index(records):
    docs = [
        {"record": rec, "sections": [
            {"title": "s", "text": "volcano", "tf": {"volcano": 1}, "length": 1}]}
        for rec in records
    ]
    return {
        "documents": docs,
        "statistics": {"document_count": len(docs), "average_length": 1,
                       "df": {"volcano": len(docs)}},
        "ranking": RANKING,
        "coverage": {"scope": "knowledge"},
    }


def _rank_record(tid, **overrides):
    rec = {"id": tid, "kind": "template", "title": "volcano", "status": "ready"}
    rec.update(overrides)
    return rec


def test_rank_export_craft_tier_order():
    index = _rank_index([
        _rank_record("tpl-legacy-default", style_tier="default", craft_tier="legacy"),
        _rank_record("tpl-gold", style_tier="variant", craft_tier="gold"),
        _rank_record("tpl-legacy", style_tier="variant", craft_tier="legacy"),
        _rank_record("tpl-unset", style_tier="variant"),
        _rank_record("tpl-standard", style_tier="variant", craft_tier="standard"),
    ])
    results = rank_export(index, "volcano")
    assert [r["id"] for r in results] == [
        "tpl-legacy-default", "tpl-gold", "tpl-standard", "tpl-unset", "tpl-legacy",
    ]


def test_route_plot_slot_ranking(wiki_repo, monkeypatch):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    _write_template(root, "tpl-old", style_tier="default", journal_style="js-old",
                    craft_tier="legacy", tags=["bulk", "single-cell"])
    _write_template(root, "tpl-gold", style_tier="variant", journal_style="js-g",
                    craft_tier="gold", tags=["single-cell", "bulk"])
    _write_template(root, "tpl-mid", style_tier="variant", journal_style="js-m",
                    tags=["single-cell", "bulk"])
    _write_template(root, "tpl-tail", style_tier="variant", journal_style="js-t",
                    craft_tier="legacy", tags=["single-cell", "bulk"])

    hits = [{"kind": "template", "id": tid, "score": 1.0, "reasons": []}
            for tid in ("tpl-mid", "tpl-gold", "tpl-tail", "tpl-old")]
    monkeypatch.setattr(agent_flow_mod, "suggest", lambda *a, **k: hits)
    monkeypatch.setattr(agent_flow_mod, "ready_for_use", lambda *a, **k: True)
    monkeypatch.setattr(agent_flow_mod, "replay_available", lambda *a, **k: False)

    result = agent_flow_mod.route_flow(config, mode="plot", intent="volcano plot")
    slot = result["slots"][0]
    assert slot["default_template"]["id"] == "tpl-old"
    assert slot["default_template"]["craft_tier"] == "legacy"
    assert [v["id"] for v in slot["variants"]] == ["tpl-gold", "tpl-mid", "tpl-tail"]
    assert {v["craft_tier"] for v in slot["variants"]} == {"gold", "standard", "legacy"}


# ---------- A2: promote-default workflow ----------

def test_promote_default_template(wiki_repo):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_taxonomy(config)
    _write_method(root)
    _write_chart_type(root)
    _write_template(root, "tpl-old", style_tier="default", journal_style="js-old",
                    craft_tier="standard", tags=["bulk"])
    _write_template(root, "tpl-new", style_tier="variant", journal_style="js-new",
                    tags=["single-cell", "bulk"])

    res = promote_default_template(config, "tpl-new", craft_tier="gold")
    assert res["promoted"] == "tpl-new"
    assert res["demoted"] == ["tpl-old"]
    assert res["slot"] == ["test-m", "volcano"]
    assert res["craft_tier"] == "gold"

    new_meta, _ = read_page(root / "templates" / "tpl-new.md")
    assert new_meta["style_tier"] == "default" and new_meta["craft_tier"] == "gold"
    old_meta, _ = read_page(root / "templates" / "tpl-old.md")
    assert old_meta["style_tier"] == "variant"
    # 降级的 variant 已对齐新 default 的主标签
    assert "single-cell" in old_meta["tags"]

    errors = [line for line in lint(config) if line.startswith("ERROR ")]
    assert errors == []


def test_promote_default_preserves_ready_acceptance(wiki_repo, monkeypatch):
    from rwiki.acceptance import acceptance_stale, record_acceptance

    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_taxonomy(config)
    _write_method(root)
    _write_chart_type(root)
    ready_body = (
        "# 模板\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
        "## 适用\n\n适合差异表达火山图。\n\n"
        "## 不适用\n\n不适合无统计检验的原始计数矩阵。\n\n"
        "## 知识关联检查\n\n已核对主归属方法与接口映射。\n\n"
        "## 使用记录\n\n<!-- user:start -->\n<!-- user:end -->\n"
    )
    for tid, tier, js in (("tpl-old", "default", "js-old"), ("tpl-new", "variant", "js-new")):
        _write_template(root, tid, status="ready", style_tier=tier, journal_style=js, tags=["single-cell"])
        pm, _ = read_page(root / "templates" / f"{tid}.md")
        write_page(root / "templates" / f"{tid}.md", pm, ready_body)
        tdir = root / "templates" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (tdir / "spec.json").write_text(
            json.dumps({
                "entry": "code/render.R",
                "language": "r",
                "tables": {
                    "main": {
                        "filename": "main.csv",
                        "interface": "",
                        "description": "测试输入表",
                        "columns": {"x": {"type": "float", "description": "测试数值列"}},
                    }
                },
                "style": {},
            }),
            encoding="utf-8",
        )
        (tdir / "code").mkdir(exist_ok=True)
        (tdir / "code" / "render.R").write_text("# ok\n", encoding="utf-8")
    monkeypatch.setattr("rwiki.acceptance.replay_available", lambda *a, **k: True)
    record_acceptance(config, root / "templates" / "tpl-old.md")
    record_acceptance(config, root / "templates" / "tpl-new.md")
    assert not acceptance_stale(root / "templates" / "tpl-old.md")
    assert not acceptance_stale(root / "templates" / "tpl-new.md")

    res = promote_default_template(config, "tpl-new", craft_tier="gold")
    assert res["promoted"] == "tpl-new" and res["demoted"] == ["tpl-old"]
    assert not acceptance_stale(root / "templates" / "tpl-old.md")
    assert not acceptance_stale(root / "templates" / "tpl-new.md")
    errors = [line for line in lint(config) if line.startswith("ERROR ")]
    assert errors == []


def test_promote_default_rejects_invalid_targets(wiki_repo):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    _write_template(root, "tpl-arch", status="archived", archived_from="template",
                    style_tier="variant", journal_style="js-a")
    _write_template(root, "tpl-live")

    with pytest.raises(WikiError, match="不存在"):
        promote_default_template(config, "tpl-ghost")
    with pytest.raises(WikiError, match="已归档"):
        promote_default_template(config, "tpl-arch")
    with pytest.raises(WikiError, match="craft_tier"):
        promote_default_template(config, "tpl-live", craft_tier="platinum")
    # 单模板槽位缺 journal_style 时 peers 为空，可提升但 style_tier 记为 default
    res = promote_default_template(config, "tpl-live")
    assert res["promoted"] == "tpl-live" and res["demoted"] == []


# ---------- A3: scenario steps[].preconditions lint ----------

def _scenario_meta(steps, **overrides):
    meta = {"type": "scenario", "id": "demo-flow", "title": "演示流程", "picks": []}
    meta.update(overrides)
    if steps is not None:
        meta["steps"] = steps
    return meta


def test_scenario_preconditions_lint():
    bad_values = ("必须是列表", [], ["  "], ["ok", ""], [123])
    for bad in bad_values:
        errors = metadata_errors(_scenario_meta([{"id": "s1", "preconditions": bad}]))
        assert "steps[0].preconditions 必须为非空字符串列表" in errors, bad
    errors = metadata_errors(_scenario_meta([{"id": "s1", "preconditions": ["样本量 ≥ 5"]}]))
    assert not any("preconditions" in e for e in errors)
    # steps 非列表与非 dict 步条目不崩溃
    assert "steps 必须为列表" in metadata_errors(_scenario_meta("x"))
    assert metadata_errors(_scenario_meta([123])) == []


def test_pack_scenario_preconditions(wiki_repo):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    (root / "scenarios").mkdir()
    write_page(root / "scenarios" / "demo-flow.md", _scenario_meta([
        {"step": 1, "id": "s1", "title": "装载", "method_id": "test-m",
         "preconditions": ["样本量 ≥ 5", "无批次混杂"]},
    ]), BODY)

    pack = build_context_pack(config, scenario_id="demo-flow")
    assert "前置红线" in pack["markdown"]
    assert "样本量 ≥ 5" in pack["markdown"]
    matched = pack["scenario_preconditions"]
    assert len(matched) == 1
    assert matched[0]["scenario"] == "demo-flow"
    assert matched[0]["preconditions"] == ["样本量 ≥ 5", "无批次混杂"]


def test_flow_route_analyze_preconditions(wiki_repo, monkeypatch):
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    (root / "scenarios").mkdir()
    write_page(root / "scenarios" / "demo-flow.md", _scenario_meta([
        {"step": 1, "id": "s1", "title": "装载", "method_id": "test-m",
         "preconditions": ["样本量 ≥ 5"]},
    ]), BODY)

    monkeypatch.setattr(agent_flow_mod, "suggest_methods", lambda *a, **k: [{
        "id": "test-m", "title": "夹具分析方法", "page": "methods/test-m.md",
        "status": "ready", "score": 1.0, "reasons": [], "applicable": "",
        "not_applicable": "", "inputs": [], "outputs": [], "implementations": [],
    }])
    monkeypatch.setattr(agent_flow_mod, "discover_methods", lambda *a, **k: {"candidates": []})
    monkeypatch.setattr(agent_flow_mod, "replay_available", lambda *a, **k: False)

    result = agent_flow_mod.route_flow(config, mode="analyze", intent="分析意图")
    cand = result["verified_candidates"][0]
    assert cand["id"] == "test-m"
    assert cand["preconditions"] == ["样本量 ≥ 5"]
    matched = result["scenario_preconditions"]
    assert len(matched) == 1
    assert matched[0]["method_id"] == "test-m"
    assert matched[0]["preconditions"] == ["样本量 ≥ 5"]


def test_format_next_steps_preconditions():
    text = format_next_steps({
        "node_id": "m1", "title": "方法", "kind": "method",
        "curated_branches": [{
            "branch_id": "b1", "direction": "下游分支", "when": "", "hypothesis": "",
            "required_object": "", "produced_interface": "", "requires": [],
            "preconditions": ["红线甲", "红线乙"], "subtree": "",
            "next_methods": [], "reference_recipes": [], "viz_templates": [],
        }],
    })
    assert "前置红线：红线甲；红线乙" in text


# ---------- Round 2/2 QA Regression Tests ----------

def test_first_publish_check_only_bidirectional_manifest_reconciliation(wiki_repo, tmp_path):
    """BLOCKER: first-publish `check_publish_readiness` reconciles candidate v2 manifests
    against planned archival `.R`/`.py` scripts before `wiki/methods/<wf>` exists."""
    from dataclasses import replace
    from rwiki.paper import _ensure_paper_scaffold, _paper_dir, _save_paper, check_publish_readiness

    config, _, _ = wiki_repo
    config = replace(config, sources_root=tmp_path / "sources")
    pdir = _paper_dir(config, "demo-first-pub")
    _ensure_paper_scaffold(pdir)
    _save_paper(pdir, {
        "schema_version": 2,
        "paper_id": "demo-first-pub",
        "title": "Demo First Publish",
        "stage": "S7_WIKI_PUBLISH",
        "gallery_entry": "demo-entry",
    })
    (pdir / "src" / "panels").mkdir(parents=True, exist_ok=True)
    (pdir / "src" / "steps").mkdir(parents=True, exist_ok=True)
    _seed_gallery(config, entry="demo-entry")

    # Planned archival scripts: 2 panels (+2 exempt helpers) & 2 step scripts
    (pdir / "src" / "panels" / "fig01_a.R").write_text("# panel A\n", encoding="utf-8")
    (pdir / "src" / "panels" / "fig02_orphan.R").write_text("# orphan panel\n", encoding="utf-8")
    (pdir / "src" / "panels" / "_panel_common.R").write_text("# shared helper\n", encoding="utf-8")
    (pdir / "src" / "panels" / "theme_pub.R").write_text("# theme helper\n", encoding="utf-8")
    (pdir / "src" / "steps" / "01_load.R").write_text("# step 1\n", encoding="utf-8")
    (pdir / "src" / "02_orphan.py").write_text("# orphan step\n", encoding="utf-8")

    # Candidate manifests intentionally miss orphan scripts AND declare missing scripts
    _panel_manifest(
        pdir / "review",
        [
            _computed_panel("code/panels/fig01_a.R"),
            {**_computed_panel("code/panels/fig99_missing.R"), "panel_key": "fig01/B", "panel_letter": "B"},
        ],
        gallery_entry="demo-entry",
    )
    _method_manifest(
        pdir / "review",
        "demo-first-pub-workflow",
        [
            _step("s01", "code/steps/01_load.R"),
            _step("s02", "code/09_missing.R"),
        ],
        schema_version=2,
    )

    # Target wiki workflow dir does NOT exist yet (first publish)
    assert not (config.wiki_root / "methods" / "demo-first-pub-workflow").exists()

    report = check_publish_readiness(
        config, "demo-first-pub",
        workflow_id="demo-first-pub-workflow", title="首发文献复刻工作流",
    )
    errors = report["errors"]
    assert any("code/panels/fig02_orphan.R" in b and "孤儿面板脚本" in b for b in errors)
    assert any("code/panels/fig99_missing.R" in b for b in errors)
    assert any("code/02_orphan.py" in b and "孤儿分析步骤脚本" in b for b in errors)
    assert any("code/09_missing.R" in b for b in errors)
    assert not any("_panel_common.R" in b or "theme_pub.R" in b for b in errors)

    # Now fix both candidate manifests to match all planned scripts exactly
    _panel_manifest(
        pdir / "review",
        [
            _computed_panel("code/panels/fig01_a.R"),
            {**_computed_panel("code/panels/fig02_orphan.R"), "panel_key": "fig01/B", "panel_letter": "B"},
        ],
        gallery_entry="demo-entry",
    )
    _method_manifest(
        pdir / "review",
        "demo-first-pub-workflow",
        [
            _step("s01", "code/steps/01_load.R"),
            _step("s02", "code/02_orphan.py"),
        ],
        schema_version=2,
    )
    report_clean = check_publish_readiness(
        config, "demo-first-pub",
        workflow_id="demo-first-pub-workflow", title="首发文献复刻工作流",
    )
    manifest_errors = [
        b for b in report_clean["errors"]
        if "panel-manifest" in b or "method-manifest" in b or "孤儿" in b or "script_path" in b
    ]
    assert manifest_errors == []

    # Legacy v1 method-manifest skips reverse orphan step scan on first publish too
    _method_manifest(
        pdir / "review",
        "demo-first-pub-workflow",
        [_step("s01", "code/steps/01_load.R")],
        schema_version=1,
    )
    report_v1 = check_publish_readiness(
        config, "demo-first-pub",
        workflow_id="demo-first-pub-workflow", title="首发文献复刻工作流",
    )
    assert not any("code/02_orphan.py" in b for b in report_v1["errors"])


def test_promote_default_reads_fresh_inside_lock_and_rolls_back_on_error(wiki_repo, monkeypatch):
    """MAJOR: promote-default reads target/peers inside vault_write_lock (preserving concurrent
    edits to author blocks) and rolls back pages + catalog on failure."""
    import threading
    import time
    from rwiki.store import vault_write_lock

    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_taxonomy(config)
    _write_method(root)
    _write_chart_type(root)
    _write_template(root, "tpl-old", style_tier="default", journal_style="js-old", tags=["single-cell"])
    _write_template(root, "tpl-new", style_tier="variant", journal_style="js-new", tags=["single-cell"])
    write_catalog(config)

    # Part A: Concurrent writer edits tpl-old author block while holding vault_write_lock
    lock_acquired = threading.Event()
    errors_in_thread: list[BaseException] = []

    def _concurrent_author_edit():
        try:
            with vault_write_lock(root):
                lock_acquired.set()
                time.sleep(0.08)
                old_path = root / "templates" / "tpl-old.md"
                meta, body = read_page(old_path)
                updated_body = body.replace(
                    "<!-- user:start -->\n<!-- user:end -->",
                    "<!-- user:start -->\n并发作者备注必须保留\n<!-- user:end -->",
                )
                write_page(old_path, meta, updated_body)
        except BaseException as exc:  # pragma: no cover
            errors_in_thread.append(exc)

    t = threading.Thread(target=_concurrent_author_edit)
    t.start()
    assert lock_acquired.wait(timeout=2.0)
    res = promote_default_template(config, "tpl-new", craft_tier="gold")
    t.join(timeout=5.0)
    assert errors_in_thread == []
    assert res["promoted"] == "tpl-new" and res["demoted"] == ["tpl-old"]
    old_meta, old_body = read_page(root / "templates" / "tpl-old.md")
    assert old_meta["style_tier"] == "variant"
    assert "并发作者备注必须保留" in old_body

    # Part B: Simulated failure inside save triggers full rollback of pages & catalog
    old_bytes = (root / "templates" / "tpl-old.md").read_bytes()
    new_bytes = (root / "templates" / "tpl-new.md").read_bytes()
    cat_bytes = (root / CATALOG).read_bytes()

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated save failure")

    monkeypatch.setattr("rwiki.curation_workflow.save", _boom)
    with pytest.raises(RuntimeError, match="simulated save failure"):
        promote_default_template(config, "tpl-old", craft_tier="standard")

    assert (root / "templates" / "tpl-old.md").read_bytes() == old_bytes
    assert (root / "templates" / "tpl-new.md").read_bytes() == new_bytes
    assert (root / CATALOG).read_bytes() == cat_bytes


def test_flow_route_analyze_preconditions_isolated_across_scenarios(wiki_repo, monkeypatch):
    """MAJOR: preconditions are scoped to intent-matched scenarios and never bleed across
    unrelated scenarios sharing a broad method_id."""
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root, mid="set-intersection-and-group-stats", title="集合交集与组间统计")
    (root / "scenarios").mkdir(exist_ok=True)
    write_page(root / "scenarios" / "group-comparison.md", _scenario_meta(
        [{"step": 1, "id": "dist", "title": "组间分布诊断", "method_id": "set-intersection-and-group-stats",
          "preconditions": ["小样本严禁只画均值柱状图"]}],
        id="group-comparison", title="组间比较", keywords=["组间比较", "箱线图"],
        summary="两组或多组连续指标分布与差异展示",
    ), BODY)
    write_page(root / "scenarios" / "correlation.md", _scenario_meta(
        [{"step": 1, "id": "corr", "title": "连续变量相关性检验", "method_id": "set-intersection-and-group-stats",
          "preconditions": ["相关性不等于因果调控"]}],
        id="correlation", title="相关性分析", keywords=["相关性", "共表达"],
        summary="变量两两相关与共表达网络",
    ), BODY)

    monkeypatch.setattr(agent_flow_mod, "suggest_methods", lambda *a, **k: [{
        "id": "set-intersection-and-group-stats", "title": "集合交集与组间统计",
        "page": "methods/set-intersection-and-group-stats.md",
        "status": "ready", "score": 1.0, "reasons": [], "applicable": "",
        "not_applicable": "", "inputs": [], "outputs": [], "implementations": [],
    }])
    monkeypatch.setattr(agent_flow_mod, "discover_methods", lambda *a, **k: {"candidates": []})
    monkeypatch.setattr(agent_flow_mod, "replay_available", lambda *a, **k: False)

    res_gc = agent_flow_mod.route_flow(config, mode="analyze", intent="组间比较")
    assert res_gc["verified_candidates"][0]["preconditions"] == ["小样本严禁只画均值柱状图"]
    assert {e["scenario"] for e in res_gc["scenario_preconditions"]} == {"group-comparison"}

    res_cor = agent_flow_mod.route_flow(config, mode="analyze", intent="相关性分析")
    assert res_cor["verified_candidates"][0]["preconditions"] == ["相关性不等于因果调控"]
    assert {e["scenario"] for e in res_cor["scenario_preconditions"]} == {"correlation"}


def test_pack_explicit_scenario_all_steps_and_budget_truncation(wiki_repo):
    """MAJOR: explicit `--scenario` keeps all steps under sufficient budget (no hard [:3] cap),
    and reports omitted step count explicitly when budget-truncated."""
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    (root / "scenarios").mkdir(exist_ok=True)
    steps = [
        {"step": idx, "id": f"s{idx}", "title": f"阶段步骤{idx}·临床队列评估与验证", "method_id": "test-m",
         "when": f"进入第 {idx} 步临床预测与多队列验证分析场景时的触发说明、样本核对与前置核验要求",
         "preconditions": [
             f"红线要求{idx}：必须先核验第{idx}步数据完整性、随访时间单位一致与独立观测单位",
             f"红线补充{idx}：训练折拟合与外部队列验证必须严格隔离并报告置信区间",
         ]}
        for idx in range(1, 5)
    ]
    write_page(root / "scenarios" / "four-step-flow.md", _scenario_meta(steps, id="four-step-flow", title="四步生存流程"), BODY)

    pack_full = build_context_pack(config, scenario_id="four-step-flow", max_chars=4000)
    for idx in range(1, 5):
        assert f"阶段步骤{idx}" in pack_full["markdown"]
        assert f"红线要求{idx}" in pack_full["markdown"]
    assert len(pack_full["scenario_preconditions"]) == 4
    assert "省略其余" not in pack_full["markdown"]

    pack_tight = build_context_pack(config, scenario_id="four-step-flow", max_chars=650)
    assert pack_tight["truncated"] is True
    assert len(pack_tight["markdown"]) <= 650
    assert "省略其余" in pack_tight["markdown"]
    assert 1 <= len(pack_tight["scenario_preconditions"]) < 4
    for entry in pack_tight["scenario_preconditions"]:
        assert entry["preconditions"][0] in pack_tight["markdown"]


def test_next_scenario_surfaces_step_preconditions(wiki_repo):
    """MAJOR: `rwiki next <scenario>` surfaces scenario step preconditions cleanly."""
    from rwiki.suggest import suggest_next_steps

    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root)
    (root / "scenarios").mkdir(exist_ok=True)
    write_page(root / "scenarios" / "demo-flow.md", _scenario_meta([
        {"step": 1, "id": "s1", "title": "装载校验", "method_id": "test-m",
         "preconditions": ["必须先核对样本独立性"]},
    ]), BODY)

    data = suggest_next_steps(config, "demo-flow")
    branches = data["curated_branches"]
    assert len(branches) == 1
    assert branches[0]["preconditions"] == ["必须先核对样本独立性"]
    rendered = format_next_steps(data)
    assert "前置红线：必须先核对样本独立性" in rendered


def test_lint_validates_scenario_step_interfaces_not_requires(wiki_repo):
    """MAJOR: `lint` validates scenario step `interface`/`inputs`/`outputs` against `wiki/interfaces/`,
    catching inverted slugs while leaving project-input tokens in `requires` untouched."""
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_taxonomy(config)
    (root / "interfaces").mkdir(exist_ok=True)
    write_page(root / "interfaces" / "pseudotime-trajectory-table.md", {
        "type": "interface", "slug": "pseudotime-trajectory-table",
        "title": "拟时序轨迹表", "columns": {"cell_id": "细胞 ID"},
    }, BODY)
    (root / "scenarios").mkdir(exist_ok=True)
    sp = root / "scenarios" / "iface-check.md"
    write_page(sp, _scenario_meta([
        {
            "step": 1, "id": "s1", "title": "轨迹推断",
            "requires": ["visium-spatial-object"],
            "inputs": [],
            "outputs": ["trajectory-pseudotime-table"],
            "interface": "trajectory-pseudotime-table",
        },
    ], id="iface-check", title="接口检查场景"), BODY)

    errors = [line for line in lint(config) if line.startswith("ERROR ")]
    assert any("steps[0].interface 引用的接口页不存在: trajectory-pseudotime-table" in e for e in errors)
    assert any("steps[0].outputs 引用的接口页不存在: trajectory-pseudotime-table" in e for e in errors)
    assert not any("visium-spatial-object" in e for e in errors)

    write_page(sp, _scenario_meta([
        {
            "step": 1, "id": "s1", "title": "轨迹推断",
            "requires": ["visium-spatial-object"],
            "inputs": [],
            "outputs": ["pseudotime-trajectory-table"],
            "interface": "pseudotime-trajectory-table",
        },
    ], id="iface-check", title="接口检查场景"), BODY)
    errors_after = [line for line in lint(config) if line.startswith("ERROR ")]
    assert not any("iface-check.md" in e and ("interface" in e or "outputs" in e) for e in errors_after)


def test_check_publish_readiness_requires_method_manifest_for_v2_panel_manifest(wiki_repo, tmp_path):
    """BLOCKER: both first-publish candidate and existing target v2 panel-manifest require method-manifest.yaml."""
    from dataclasses import replace
    from rwiki.paper import _ensure_paper_scaffold, _paper_dir, _save_paper, check_publish_readiness

    config, _, _ = wiki_repo
    config = replace(config, sources_root=tmp_path / "sources")
    _seed_gallery(config, entry="demo-entry")

    # Case 1: First-publish candidate v2 panel-manifest WITHOUT method-manifest.yaml
    pdir1 = _paper_dir(config, "demo-v2-cand")
    _ensure_paper_scaffold(pdir1)
    _save_paper(pdir1, {
        "schema_version": 2, "paper_id": "demo-v2-cand", "title": "Demo V2 Candidate",
        "stage": "S7_WIKI_PUBLISH", "gallery_entry": "demo-entry",
    })
    (pdir1 / "src" / "panels").mkdir(parents=True, exist_ok=True)
    (pdir1 / "src" / "panels" / "fig01_a.R").write_text("# panel A\n", encoding="utf-8")
    _panel_manifest(pdir1 / "review", [_computed_panel("code/panels/fig01_a.R")], gallery_entry="demo-entry")

    rep1 = check_publish_readiness(
        config, "demo-v2-cand", workflow_id="demo-v2-cand-wf", title="首发候选缺方法清单测试",
    )
    assert any("panel-manifest.yaml 为 schema_version >= 2" in e and "method-manifest.yaml" in e for e in rep1["errors"])

    # Case 2: Existing target workflow has v2 panel-manifest WITHOUT method-manifest.yaml
    pdir2 = _paper_dir(config, "demo-v2-existing")
    _ensure_paper_scaffold(pdir2)
    _save_paper(pdir2, {
        "schema_version": 2, "paper_id": "demo-v2-existing", "title": "Demo V2 Existing",
        "stage": "S7_WIKI_PUBLISH", "gallery_entry": "demo-entry",
    })
    wf_dir = config.wiki_root / "methods" / "demo-v2-existing-wf"
    _touch(wf_dir, "code/panels/fig01_a.R")
    _panel_manifest(wf_dir, [_computed_panel("code/panels/fig01_a.R")], gallery_entry="demo-entry")

    rep2 = check_publish_readiness(
        config, "demo-v2-existing", workflow_id="demo-v2-existing-wf", title="已有目标缺方法清单测试",
    )
    assert any("panel-manifest.yaml 为 schema_version >= 2" in e and "method-manifest.yaml" in e for e in rep2["errors"])

    # Case 3: Providing a v1 method-manifest.yaml satisfies the requirement cleanly
    _method_manifest(pdir1 / "review", "demo-v2-cand-wf", [_step("s01", "code/01_step.R")], schema_version=1)
    rep1_v1 = check_publish_readiness(
        config, "demo-v2-cand", workflow_id="demo-v2-cand-wf", title="首发候选兼容v1方法清单",
    )
    assert not any("必须同时提供 method-manifest.yaml" in e for e in rep1_v1["errors"])


def test_pack_explicit_scenario_ultra_tight_700_and_400_budgets(wiki_repo):
    """MAJOR: ultra-tight budgets (700 & 400 chars) on a realistic 4-step scenario always preserve
    the omission notice in Markdown and expose consistent omitted step IDs/count in JSON."""
    config, _, _ = wiki_repo
    root = config.wiki_root
    _write_method(root, mid="survival-prognosis-analysis", title="生存分析与临床预后建模")
    (root / "scenarios").mkdir(exist_ok=True)
    steps = [
        {
            "step": 1, "id": "km-stratification", "title": "生存分层与 Kaplan-Meier 曲线检验",
            "method_id": "survival-prognosis-analysis",
            "when": "已有个体随访时间、事件结局与分组变量，需比较两组或多组生存差异并展示风险表时",
            "preconditions": [
                "结局编码（0=删失/1=事件）与随访时间单位（天/月/年）必须先核对一致，禁止混用不同单位队列",
                "检查有效事件数（建议 EPV >= 10）与分组完全分离",
                "≥3 组两两 log-rank 比较必须做多重检验校正（BH/Holm）并校验比例风险假设",
            ],
            "templates": ["methods/survival-prognosis-analysis", "templates/km-survival-curve"],
            "next_steps": ["cox-feature-selection", "nonlinear-rcs-risk"],
        },
        {
            "step": 2, "id": "cox-feature-selection", "title": "LASSO/Cox 预后变量筛选与亚组风险森林图",
            "method_id": "survival-prognosis-analysis",
            "when": "需要从候选特征中筛选预后基因构建风险评分，或汇报多因素/亚组 HR 置信区间时",
            "preconditions": ["LASSO 变量筛选与最佳截断值仅允许在训练折内拟合，严禁窥视测试集"],
        },
        {
            "step": 3, "id": "nonlinear-rcs-risk", "title": "连续暴露非线性风险（RCS 限制性立方样条）",
            "method_id": "survival-prognosis-analysis",
            "when": "评估连续型标志物或临床指标与结局风险之间是否存在非线性剂量-反应关系时",
            "preconditions": ["节点数（通常 3–5）须事前设定并报告非线性检验 P 值"],
        },
        {
            "step": 4, "id": "model-discrimination-calibration", "title": "模型区分度（ROC/timeROC）、校准与 DCA 临床净获益评估",
            "method_id": "survival-prognosis-analysis",
            "when": "冻结临床预后或诊断模型后，综合评价列线图、时间依赖 AUC、校准度与临床净获益时",
            "preconditions": ["内部验证与独立外部队列性能必须分开报告"],
        },
    ]
    write_page(
        root / "scenarios" / "clinical-prediction-survival.md",
        _scenario_meta(
            steps,
            id="clinical-prediction-survival",
            title="临床预测与生存分析",
            summary="队列随访或二分类结局：生存曲线、HR 森林图、预后模型构建与评价（区分度、校准、临床获益）。",
        ),
        BODY,
    )

    expected_omitted = [
        "cox-feature-selection",
        "nonlinear-rcs-risk",
        "model-discrimination-calibration",
    ]
    for budget in (700, 400):
        pack = build_context_pack(config, scenario_id="clinical-prediction-survival", max_chars=budget)
        assert pack["truncated"] is True, budget
        assert len(pack["markdown"]) <= budget, budget
        assert "省略其余 3 步" in pack["markdown"], (budget, pack["markdown"])
        assert pack["omitted_scenario_steps"] == expected_omitted, budget
        assert pack["omitted_scenario_step_count"] == 3, budget
        assert pack["omitted"]["scenario_steps"] == expected_omitted, budget
        assert pack["omitted"]["scenario_step_count"] == 3, budget
