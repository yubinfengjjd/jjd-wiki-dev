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
