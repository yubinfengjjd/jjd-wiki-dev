"""Tests for v5.8 AI memory architecture upgrades:
- P0: Hot/cold index split (`index.md` vs `index-archive.md`) & lean synced `AGENTS.md`
- P1: Read-only offline consolidation (`rwiki dream` & MCP `rwiki_dream`)
- P2: Budgeted focused context pack (`rwiki pack` & MCP `rwiki_pack`) + monthly `rwiki log-rotate`
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import write_config
from rwiki.catalog import ARCHIVE_INDEX, build_archive_index, build_index
from rwiki.cli import main
from rwiki.config import Config
from rwiki.context_pack import build_context_pack
from rwiki.dream import consolidate_memory, format_dream_markdown
from rwiki.errors import WikiError
from rwiki.lint import lint
from rwiki.log_archive import read_all_log_entries, rotate_log
from rwiki.pages import write_page
from rwiki.server import create_app
from rwiki.store import init, save


def _make_wiki(tmp_path: Path) -> tuple[Config, Path]:
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    gallery.mkdir(parents=True, exist_ok=True)
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(
        json.dumps({"scenarios": {"single-cell": {"label": "单细胞分析"}}}),
        encoding="utf-8",
    )
    cfg = Config(
        wiki,
        gallery,
        taxonomy,
        Path(sys.executable),
        Path("Rscript"),
        8765,
        work_root=tmp_path / "work",
    )
    init(cfg)
    cfg_path = write_config(tmp_path / "config.json", wiki)
    return cfg, cfg_path


def _seed_sample_wiki(cfg: Config) -> None:
    root = cfg.wiki_root
    (root / "recipes").mkdir(exist_ok=True)
    (root / "scenarios").mkdir(exist_ok=True)
    (root / "sources").mkdir(exist_ok=True)

    # Active analysis method
    write_page(
        root / "methods/diff-expr.md",
        {
            "type": "method",
            "id": "diff-expr",
            "title": "差异表达分析",
            "status": "ready",
            "method_kind": "analysis",
            "tags": ["single-cell"],
            "purposes": ["差异与富集"],
            "inputs": ["deg-table"],
            "outputs": ["deg-table"],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": "组间差异表达分析家族。",
            "data_contract": {"input": "表达矩阵", "output": "差异表"},
            "implementations": [
                {
                    "id": "limma-de",
                    "title": "limma 差异分析",
                    "language": "R",
                    "impl_tier": "default",
                    "modality": "bulk",
                    "entrypoint": "code/limma.R:run_limma",
                    "dependencies": ["limma"],
                }
            ],
        },
        (
            "# 差异表达分析\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
            "## 用途\n识别组间差异表达基因。\n\n"
            "## 适用\n多样本连续表达矩阵。\n\n"
            "## 不适用\n单样本无重复设计。\n\n"
            "<!-- user:start -->\n<!-- user:end -->\n"
        ),
    )

    # Active default ready template
    write_page(
        root / "templates/volcano-std.md",
        {
            "type": "template",
            "id": "volcano-std",
            "title": "标准火山图",
            "status": "ready",
            "panels": ["A"],
            "language": "r",
            "tags": ["single-cell"],
            "chart_types": ["volcano"],
            "primary_method": "diff-expr",
            "style_tier": "default",
            "journal_style": "Standard",
            "favorite": False,
            "summary": "差异基因标准火山图。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # Interface
    write_page(
        root / "interfaces/deg-table.md",
        {
            "type": "interface",
            "slug": "deg-table",
            "title": "差异基因表",
            "columns": {
                "gene": {"type": "str", "required": True, "description": "基因名"},
                "log2FC": {"type": "float", "required": True, "description": "对数倍变化"},
                "padj": {"type": "float", "required": False, "description": "校正 P 值"},
            },
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # Historical read-only recipe
    write_page(
        root / "recipes/legacy-volcano.md",
        {
            "type": "recipe",
            "id": "legacy-volcano",
            "title": "旧版火山图配方",
            "status": "draft",
            "source": {"id": "figureya", "item": "legacy-volcano", "commit": "abc1234"},
            "license": "MIT",
            "language": "r",
            "runner": "rscript",
            "entry": "code.R",
            "tags": ["single-cell"],
            "chart_types": ["volcano"],
            "favorite": False,
            "summary": "历史归档火山图配方。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    (root / "recipes/method-map.json").write_text(
        json.dumps({"mappings": {"legacy-volcano": {"methods": ["diff-expr"]}}, "unmapped": []}),
        encoding="utf-8",
    )

    # Scenario Playbook
    write_page(
        root / "scenarios/deg-playbook.md",
        {
            "type": "scenario",
            "id": "deg-playbook",
            "title": "差异表达与火山图分支树",
            "picks": [{"id": "methods/diff-expr", "note": "核心差异分析"}],
            "summary": "从表达矩阵到差异基因与火山图的标准路线。",
            "steps": [
                {
                    "id": "run-deg",
                    "step": 1,
                    "title": "Stage 1 · 差异表达检验",
                    "method_id": "diff-expr",
                    "when": "需要比较病例与对照组差异表达时",
                    "requires": ["expr-matrix"],
                    "inputs": ["deg-table"],
                    "outputs": ["deg-table"],
                    "templates": ["templates/volcano-std"],
                    "next_steps": [],
                }
            ],
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # Project step card with pitfalls and frontmatter drift
    write_page(
        root / "projects/demo-study.md",
        {
            "type": "project",
            "slug": "demo-study",
            "title": "示例单细胞差异课题",
            "playbook": "deg-playbook",
            "templates": ["volcano-std"],
            "methods": [],
            "summary": "验证差异分析与火山图走线。",
        },
        (
            "# 示例单细胞差异课题\n\n"
            "### Step 1：差异表达分析\n"
            "- **【所用模版】**：[[methods/diff-expr]] + [[templates/volcano-std]]\n"
            "- **【观察结果与排坑】**：Windows 下旧版 ggplot2 存在图例兼容边界问题。\n"
            "- **【触发下一步】**：富集分析\n\n"
            "## 踩坑与工程避障记录\n"
            "1. **Windows 兼容避障**：避开 `cowplot::get_legend()`，改用原生图例。\n\n"
            "<!-- user:start -->\n<!-- user:end -->\n"
        ),
    )

    save(cfg, "seed v5.8 memory architecture fixture")


def test_p0_cold_hot_index_split_and_lint_freshness(tmp_path):
    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    # Empty wiki has no recipes -> no index-archive.md
    assert not (root / ARCHIVE_INDEX).exists()

    _seed_sample_wiki(cfg)
    index_text = (root / "index.md").read_text(encoding="utf-8")
    archive_text = (root / ARCHIVE_INDEX).read_text(encoding="utf-8")

    # Recipes are split out of hot index.md into cold index-archive.md
    assert "[[recipes/legacy-volcano|" not in index_text
    assert "## 历史归档索引" in index_text
    assert "[[index-archive|历史归档配方目录]]" in index_text
    assert "[[recipes/legacy-volcano|旧版火山图配方]]" in archive_text
    assert "[[index|目录]]" in archive_text
    assert index_text == build_index(root)
    assert archive_text == build_archive_index(root)

    # Corrupt index-archive.md -> lint warns about drift
    (root / ARCHIVE_INDEX).write_text("stale archive\n", encoding="utf-8")
    diags = lint(cfg)
    assert any(ARCHIVE_INDEX in line and "WARN" in line for line in diags)

    # Restore via save
    save(cfg, "refresh archive index")
    assert (root / ARCHIVE_INDEX).read_text(encoding="utf-8") == archive_text


def test_p0_bundled_agents_md_is_lean_and_contains_core_boundaries():
    bundled = Path(__file__).resolve().parents[1] / "assets" / "AGENTS.md"
    raw = bundled.read_bytes()
    text = raw.decode("utf-8")
    assert len(raw) < 16 * 1024, f"AGENTS.md should stay lean (<16KB), got {len(raw)} bytes"
    for must_have in (
        "<!-- user:start -->",
        "index-archive.md",
        "rwiki dream",
        "rwiki pack",
        "rwiki log-rotate",
        "装包前置审批铁律",
    ):
        assert must_have in text


def test_p1_dream_is_strictly_read_only_and_detects_promotions_and_decay(tmp_path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    # Prepare an external local _project/project.json with accepted + pending lessons
    local_proj = tmp_path / "external-study"
    state_dir = local_proj / "wiki-use" / "_project"
    state_dir.mkdir(parents=True)
    (state_dir / "project.json").write_text(
        json.dumps(
            {
                "id": "ext-study",
                "lessons": {
                    "L1": {
                        "id": "L1",
                        "claim": "小样本队列应避免过度拟合复杂模型",
                        "applies_to": "n < 50 队列",
                        "link": "methods/diff-expr",
                        "evidence": ["run:r1"],
                        "decision": "decision:d1",
                        "state": "accepted",
                    },
                    "L2": {
                        "id": "L2",
                        "claim": "待审草稿",
                        "applies_to": "单细胞",
                        "evidence": ["obs:o1"],
                        "state": "pending",
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    before_snapshot = {
        p.relative_to(cfg.wiki_root).as_posix(): p.read_bytes()
        for p in cfg.wiki_root.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }

    report = consolidate_memory(cfg, since_days=30, project_roots=[local_proj])
    assert report["mode"] == "read_only_proposal"
    assert report["lesson_promotions"]["project_cards_count"] == 1
    assert len(report["lesson_promotions"]["project_pitfalls"]) == 1
    assert len(report["lesson_promotions"]["project_frontmatter_drift"]) == 1
    assert report["lesson_promotions"]["project_frontmatter_drift"][0]["missing_in_frontmatter_methods"] == ["diff-expr"]

    local_res = report["lesson_promotions"]["local_project_lessons"]
    assert local_res["scanned_roots"] == 1
    assert [c["id"] for c in local_res["accepted_candidates"]] == ["L1"]
    assert [c["id"] for c in local_res["pending_review"]] == ["L2"]

    decay = report["staleness_and_decay"]
    assert decay["recipes_covered_by_ready_template_count"] == 1
    assert decay["recipes_draft_without_pass_count"] == 1
    assert any(item["method_id"] == "diff-expr" for item in decay["stale_or_unverified_methods"])

    md = format_dream_markdown(report)
    assert "只读提案" in md and "L1" in md

    # CLI refuses writing --out inside wiki_root
    bad_rc = main(["--config", str(cfg_path), "dream", "--out", str(cfg.wiki_root / "dream.md")])
    assert bad_rc == 1
    assert "禁止直接写入正式 Wiki" in capsys.readouterr().err

    # CLI allows writing --out outside wiki_root
    ext_out = tmp_path / "review-dream.md"
    ok_rc = main([
        "--config", str(cfg_path), "dream",
        "--project-root", str(local_proj),
        "--out", str(ext_out),
    ])
    assert ok_rc == 0
    capsys.readouterr()
    assert ext_out.is_file() and "Dream Report" in ext_out.read_text(encoding="utf-8")

    # Wiki directory remained byte-for-byte untouched
    after_snapshot = {
        p.relative_to(cfg.wiki_root).as_posix(): p.read_bytes()
        for p in cfg.wiki_root.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    assert after_snapshot == before_snapshot


def test_p2_context_pack_respects_budget_and_loads_local_project(tmp_path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    local_proj = tmp_path / "local-study"
    state_dir = local_proj / "wiki-use" / "_project"
    state_dir.mkdir(parents=True)
    (state_dir / "summary.md").write_text("当前进展：已完成 QC，准备跑差异表达。", encoding="utf-8")
    (state_dir / "project.json").write_text(
        json.dumps(
            {
                "id": "local-study",
                "lessons": {
                    "L1": {
                        "id": "L1",
                        "claim": "先过滤低表达基因再做 limma",
                        "applies_to": "Bulk 表达矩阵",
                        "link": "methods/diff-expr",
                        "state": "accepted",
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    pack = build_context_pack(
        cfg,
        project_id="demo-study",
        stage="Stage 1",
        project_root=local_proj,
        max_chars=4000,
    )
    assert pack["char_count"] <= 4000
    assert pack["included"]["project"] == "demo-study"
    assert pack["included"]["scenario"] == "deg-playbook"
    assert "diff-expr" in pack["included"]["methods"]
    assert "volcano-std" in pack["included"]["templates"]
    assert "deg-table" in pack["included"]["interfaces"]
    assert pack["included"]["local_lessons_count"] == 1
    assert "先过滤低表达基因再做 limma" in pack["markdown"]
    assert "Windows 兼容避障" in pack["markdown"]

    # Tight budget enforces hard max_chars truncation
    tight = build_context_pack(cfg, project_id="demo-study", max_chars=420)
    assert tight["truncated"] is True
    assert tight["char_count"] <= 420
    assert len(tight["markdown"]) <= 420

    # Validation errors
    with pytest.raises(WikiError, match="至少需指定"):
        build_context_pack(cfg)
    with pytest.raises(WikiError, match="max_chars"):
        build_context_pack(cfg, project_id="demo-study", max_chars=100)

    # CLI --json roundtrip
    rc = main(["--config", str(cfg_path), "pack", "--project", "demo-study", "--max-chars", "1200", "--json"])
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["char_count"] <= 1200


def test_p2_log_rotate_dry_run_apply_and_api_continuity(tmp_path):
    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    log_path = root / "log.md"
    log_path.write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] old august event 1\n\n"
        "## [2026-08-15 02:00 UTC] old august event 2\n\n"
        "## [2026-09-10 03:00 UTC] old sept event\n\n"
        "## [2026-11-20 04:00 UTC] recent nov event\n",
        encoding="utf-8",
    )
    save(cfg, "seed logs for rotation")

    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    dry = rotate_log(cfg, keep_days=30, keep_entries=2, apply=False, now=now)
    assert dry["dry_run"] is True and dry["applied"] is False
    assert dry["archive_count"] == 3
    assert dry["months"] == {"2026-08": 2, "2026-09": 1}
    assert not (root / "logs").exists()

    applied = rotate_log(cfg, keep_days=30, keep_entries=2, apply=True, now=now)
    assert applied["applied"] is True and applied["dry_run"] is False
    assert (root / "logs/2026-08.md").is_file()
    assert (root / "logs/2026-09.md").is_file()
    assert (root / "log.md").read_text(encoding="utf-8").startswith("# 操作日志\n")

    # Full chronological continuity preserved across logs/*.md + log.md
    all_entries = read_all_log_entries(root)
    messages = [e["message"] for e in all_entries]
    assert "old august event 1" in messages
    assert "old sept event" in messages
    assert "recent nov event" in messages

    # Web API /api/log seamlessly returns newest-first across rotated archives + active log
    client = TestClient(create_app(cfg))
    api_logs = client.get("/api/log").json()
    api_msgs = [item["message"] for item in api_logs]
    assert "old august event 1" in api_msgs
    assert api_msgs.index("recent nov event") < api_msgs.index("old sept event") < api_msgs.index("old august event 1")


def test_mcp_exposes_dream_and_pack_tools(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import mcp_server

    cfg, _ = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    list_resp = mcp_server.dispatch_mcp_request(cfg, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert "rwiki_dream" in tool_names
    assert "rwiki_pack" in tool_names

    dream_resp = mcp_server.dispatch_mcp_request(
        cfg,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rwiki_dream", "arguments": {"since_days": 30}}},
    )
    assert dream_resp["result"]["isError"] is False
    assert dream_resp["result"]["structuredContent"]["mode"] == "read_only_proposal"

    pack_resp = mcp_server.dispatch_mcp_request(
        cfg,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "rwiki_pack", "arguments": {"project_id": "demo-study", "max_chars": 2000}},
        },
    )
    assert pack_resp["result"]["isError"] is False
    assert pack_resp["result"]["structuredContent"]["char_count"] <= 2000


def test_h1_light_checkout_allows_readonly_dream_pack_and_dry_rotate(tmp_path, capsys, monkeypatch):
    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    import rwiki.asset_checkout as ac
    import rwiki.dream as dream_mod

    monkeypatch.setattr(ac, "profile", lambda _cfg: "light")
    monkeypatch.setattr(dream_mod, "checkout_profile", lambda _cfg: "light")

    # Read-only commands succeed on light checkout
    assert main(["--config", str(cfg_path), "dream", "--json"]) == 0
    dream_payload = json.loads(capsys.readouterr().out)
    assert dream_payload["checkout_profile"] == "light"
    assert dream_payload["asset_checks_skipped"] is True
    assert dream_payload["staleness_and_decay"]["stale_or_unverified_methods"] == []
    assert dream_payload["staleness_and_decay"]["unverified_templates"] == []

    assert main(["--config", str(cfg_path), "pack", "--project", "demo-study", "--json"]) == 0
    pack_payload = json.loads(capsys.readouterr().out)
    assert pack_payload["included"]["project"] == "demo-study"

    assert main(["--config", str(cfg_path), "log-rotate", "--json"]) == 0
    rot_dry = json.loads(capsys.readouterr().out)
    assert rot_dry["dry_run"] is True

    # Mutating log-rotate --apply is still blocked on light checkout
    assert main(["--config", str(cfg_path), "log-rotate", "--apply"]) == 1
    assert "轻量检出" in capsys.readouterr().err


def test_h2_m6_log_rotate_preserves_same_minute_duplicates_noop_and_rollback(tmp_path, capsys, monkeypatch):
    cfg, cfg_path = _make_wiki(tmp_path)
    root = cfg.wiki_root
    log_path = root / "log.md"
    log_path.write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] batch save\n\n"
        "## [2026-08-01 01:00 UTC] batch save\n\n"
        "## [2026-11-20 04:00 UTC] recent event\n",
        encoding="utf-8",
    )
    save(cfg, "seed duplicate log entries")

    now = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)
    # Failure during save rolls back cleanly and removes empty logs/ dir
    import rwiki.store as store_mod
    real_save = store_mod.save

    def boom(*_args, **_kwargs):
        raise WikiError("simulated save failure")

    monkeypatch.setattr(store_mod, "save", boom)
    with pytest.raises(WikiError, match="simulated save failure"):
        rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert not (root / "logs").exists()
    monkeypatch.setattr(store_mod, "save", real_save)

    # Real apply preserves BOTH same-minute identical entries
    applied = rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert applied["applied"] is True and applied["archive_count"] == 2
    aug_text = (root / "logs/2026-08.md").read_text(encoding="utf-8")
    assert aug_text.count("## [2026-08-01 01:00 UTC] batch save") == 2

    # Second --apply run reports noop cleanly (never misleadingly prints 仅预览)
    rc = main(["--config", str(cfg_path), "log-rotate", "--keep-days", "30", "--keep-entries", "10", "--apply"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "无需归档" in out and "仅预览" not in out

    # Non-UTF8 byte in active log.md does not crash /api/log
    log_path.write_bytes(b"\xff\xfeinvalid")
    client = TestClient(create_app(cfg))
    resp = client.get("/api/log")
    assert resp.status_code == 200
    assert any(item["message"] == "batch save" for item in resp.json())


def test_h3_m1_m5_context_pack_malformed_inputs_redaction_and_stage_matching(tmp_path):
    cfg, _ = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    # Malformed local _project: non-UTF8 summary.md + non-dict project.json
    bad_local = tmp_path / "secret-user-dir"
    sdir = bad_local / "wiki-use" / "_project"
    sdir.mkdir(parents=True)
    (sdir / "summary.md").write_bytes(b"\xff\xfe\x00bad")
    (sdir / "project.json").write_text("[]", encoding="utf-8")

    # Project with broken implicit playbook & method, plus duplicated explicit method refs
    write_page(
        cfg.wiki_root / "projects/broken-refs.md",
        {
            "type": "project",
            "slug": "broken-refs",
            "title": "缺失关联课题",
            "playbook": "nonexistent-playbook",
            "templates": [],
            "methods": ["diff-expr", "missing-method"],
        },
        "# 缺失关联课题\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(cfg, "add broken-refs project")

    pack = build_context_pack(
        cfg,
        project_id="broken-refs",
        method_ids=["diff-expr", "methods/diff-expr"],
        project_root=bad_local,
        max_chars=4000,
    )
    # Local absolute path never leaks; only basename is exposed
    assert pack["selectors"]["project_root"] == "secret-user-dir"
    assert str(tmp_path) not in pack["markdown"]
    assert pack["included"]["methods"] == ["diff-expr"]
    assert any("nonexistent-playbook" in w for w in pack["warnings"])
    assert "读取 summary.md 失败" in pack["markdown"]
    assert "不是 JSON 对象" in pack["markdown"]

    # Stage mismatch on step_num vs title Stage N
    write_page(
        cfg.wiki_root / "scenarios/offset-stages.md",
        {
            "type": "scenario",
            "id": "offset-stages",
            "title": "偏置阶段场景",
            "picks": [],
            "steps": [
                {"id": "s5", "step": 5, "title": "Stage 2 · 实际第二阶段", "method_id": "diff-expr"},
            ],
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(cfg, "add offset-stages")
    matched = build_context_pack(cfg, scenario_id="offset-stages", stage="Stage 2")
    assert "Stage 2 · 实际第二阶段" in matched["markdown"]
    unmatched = build_context_pack(cfg, scenario_id="offset-stages", stage="Stage 9")
    assert "未命中匹配阶段" in unmatched["markdown"]


def test_h4_mcp_strict_parameter_validation(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import mcp_server

    cfg, _ = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)

    bad_cases = [
        ("rwiki_dream", {"project_roots": "E:\\not-a-list"}),
        ("rwiki_dream", {"since_days": True}),
        ("rwiki_pack", {"method_ids": "diff-expr"}),
        ("rwiki_pack", {"project_id": 123}),
        ("rwiki_pack", {"project_id": "demo-study", "max_chars": False}),
        ("rwiki_pack", {"project_id": "demo-study", "max_chars": 12.5}),
    ]
    for idx, (tool_name, args) in enumerate(bad_cases, 10):
        resp = mcp_server.dispatch_mcp_request(
            cfg,
            {"jsonrpc": "2.0", "id": idx, "method": "tools/call", "params": {"name": tool_name, "arguments": args}},
        )
        assert "result" in resp, f"Should not escape to JSON-RPC -32603: {resp}"
        assert resp["result"]["isError"] is True

    # Explicit null max_chars falls back cleanly to default 4000
    ok_resp = mcp_server.dispatch_mcp_request(
        cfg,
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": "rwiki_pack", "arguments": {"project_id": "demo-study", "max_chars": None}},
        },
    )
    assert ok_resp["result"]["isError"] is False
    assert ok_resp["result"]["structuredContent"]["max_chars"] == 4000


def test_h5_m2_m3_m4_l1_dream_guards_canonicalization_and_empty_archive_lint(tmp_path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    root = cfg.wiki_root

    # H5: --out pointing to an existing directory or mixed-case wiki subpath is rejected fast
    out_dir = tmp_path / "existing-dir"
    out_dir.mkdir()
    assert main(["--config", str(cfg_path), "dream", "--out", str(out_dir)]) == 1
    assert "不能是已存在的目录" in capsys.readouterr().err

    mixed_wiki_out = Path(str(root).upper()) / "nested-new" / "dream.md"
    assert main(["--config", str(cfg_path), "dream", "--out", str(mixed_wiki_out)]) == 1
    assert "禁止直接写入正式 Wiki" in capsys.readouterr().err

    # M2: CRLF AGENTS.md still counts as synced with LF bundled asset
    agents_file = root / "AGENTS.md"
    agents_file.write_bytes(agents_file.read_bytes().replace(b"\n", b"\r\n"))

    # M4: Typed prefix in frontmatter (`methods/diff-expr`) & `method-map.json` canonicalizes cleanly
    write_page(
        root / "projects/demo-study.md",
        {
            "type": "project",
            "slug": "demo-study",
            "title": "示例单细胞差异课题",
            "playbook": "deg-playbook",
            "templates": ["templates/volcano-std"],
            "methods": ["methods/diff-expr"],
            "summary": "验证差异分析与火山图走线。",
        },
        "# 示例\n[[methods/diff-expr]]\n<!-- user:start -->\n[[methods/other-user-link]]\n<!-- user:end -->\n",
    )
    (root / "recipes/method-map.json").write_text(
        json.dumps({"mappings": {"legacy-volcano": {"methods": ["methods/diff-expr"]}}, "unmapped": []}),
        encoding="utf-8",
    )

    # M3: Malformed evidence (int) in local project does not crash dream; warning shows in Markdown
    bad_local = tmp_path / "malformed-local"
    sdir = bad_local / "wiki-use" / "_project"
    sdir.mkdir(parents=True)
    (sdir / "project.json").write_text(
        json.dumps({"id": "bad", "lessons": [{"id": "L1", "claim": "c", "evidence": 123, "state": "accepted"}]}),
        encoding="utf-8",
    )
    missing_local = tmp_path / "no-such-project"
    report = consolidate_memory(cfg, project_roots=[bad_local, missing_local])
    assert report["context_hygiene"]["agents_matches_bundled_asset"] is True
    assert report["lesson_promotions"]["project_frontmatter_drift"] == []
    assert report["staleness_and_decay"]["recipes_covered_by_ready_template_count"] == 1
    assert report["lesson_promotions"]["local_project_lessons"]["accepted_candidates"][0]["evidence_count"] == 0
    md = format_dream_markdown(report)
    assert "[警告]" in md and "no-such-project" in md

    # L1: Removing last recipe -> save() unlinks index-archive.md; stray 0-byte archive file triggers lint WARN
    (root / "recipes/legacy-volcano.md").unlink()
    (root / "recipes/method-map.json").unlink()
    save(cfg, "remove last recipe")
    assert not (root / ARCHIVE_INDEX).exists()
    (root / ARCHIVE_INDEX).write_text("", encoding="utf-8")
    diags = lint(cfg)
    assert any(ARCHIVE_INDEX in line and "WARN" in line for line in diags)
