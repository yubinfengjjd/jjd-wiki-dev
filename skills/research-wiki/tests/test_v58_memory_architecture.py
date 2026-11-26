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
    # Failure during commit rolls back cleanly and removes empty logs/ dir
    import rwiki.log_archive as la_mod
    real_commit = la_mod._commit_rotation_scoped

    def boom(*_args, **_kwargs):
        raise WikiError("simulated save failure")

    monkeypatch.setattr(la_mod, "_commit_rotation_scoped", boom)
    with pytest.raises(WikiError, match="simulated save failure"):
        rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert not (root / "logs").exists()
    monkeypatch.setattr(la_mod, "_commit_rotation_scoped", real_commit)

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


def test_r1_h1_cross_process_rotate_and_save_serialization(tmp_path, monkeypatch):
    """H1: Cross-process vault_write_lock serializes rotate_log(apply=True) and concurrent save()."""
    import subprocess
    import threading
    import time
    import rwiki.log_archive as la_mod

    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] old batch\n\n"
        "## [2026-11-20 04:00 UTC] recent keep\n",
        encoding="utf-8",
    )
    save(cfg, "seed h1")

    # Spawn a second Python process that acquires vault_write_lock and runs real `save(cfg, "concurrent save receipt")`
    # while parent is paused INSIDE `rotate_log(apply=True)` (during `_merge_monthly_entries`).
    child_code = (
        "import sys; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from rwiki.config import Config; from rwiki.store import save, vault_write_lock\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "with vault_write_lock(cfg.wiki_root):\n"
        "    (cfg.wiki_root / 'concurrent_marker.txt').write_text('ok\\n', encoding='utf-8')\n"
        "    save(cfg, 'concurrent save receipt')\n"
    )
    child_proc: list[subprocess.Popen] = []
    real_merge = la_mod._merge_monthly_entries

    def paused_merge(existing, incoming):
        p = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-c", child_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        child_proc.append(p)
        # Wait briefly — child MUST block on cross-process OS lock while parent holds vault_write_lock!
        time.sleep(0.5)
        assert p.poll() is None, "Child save() should block while parent holds cross-process vault lock"
        return real_merge(existing, incoming)

    monkeypatch.setattr(la_mod, "_merge_monthly_entries", paused_merge)
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    res = rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert res["applied"] is True
    assert len(child_proc) == 1
    out, err = child_proc[0].communicate(timeout=30)
    assert child_proc[0].returncode == 0, f"child failed: {out}\n{err}"

    # BOTH the rotation commit AND the concurrent save receipt MUST survive in Git history and combined logs!
    all_msgs = [e["message"] for e in read_all_log_entries(root)]
    assert "old batch" in all_msgs
    assert "recent keep" in all_msgs
    assert any("rotate log.md" in m for m in all_msgs)
    assert "concurrent save receipt" in all_msgs
    git_log = subprocess.check_output(
        ["git", "-C", str(root), "log", "--format=%s", "-n", "5"], text=True, encoding="utf-8"
    )
    assert "concurrent save receipt" in git_log
    assert "rotate log.md" in git_log


def test_r1_h2_h3_h4_log_rotate_multiplicity_lossless_and_hook_rollback(tmp_path):
    """H2: Identical entries preserved across batches. H3: Preambles/U+2028/fences preserved. H4: Failed hook restores exact staged log."""
    import subprocess

    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    # --- H2: Two identical entries rotated in SEPARATE batches must BOTH survive ---
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 00:00 UTC] batch\n\n"
        "## [2026-11-20 00:00 UTC] recent 1\n",
        encoding="utf-8",
    )
    save(cfg, "seed h2 batch 1")
    r1 = rotate_log(cfg, keep_days=30, keep_entries=0, apply=True, now=now)
    assert r1["archive_count"] == 1

    # Introduce second independent identical occurrence in active log.md
    cur = (root / "log.md").read_text(encoding="utf-8")
    (root / "log.md").write_text(cur + "\n## [2026-08-01 00:00 UTC] batch\n", encoding="utf-8")
    r2 = rotate_log(cfg, keep_days=30, keep_entries=0, apply=True, now=now)
    assert r2["archive_count"] == 1
    aug_text = (root / "logs/2026-08.md").read_text(encoding="utf-8")
    assert aug_text.count("## [2026-08-01 00:00 UTC] batch") == 2

    # --- H3: Preambles, U+2028, leading blank line, and fenced code headings preserved losslessly ---
    (root / "logs/2026-07.md").write_text(
        "# 操作日志归档（2026-07）\nArchive prose\n\n## Migration note\nKeep me.\n\n"
        "## [2026-07-01 00:00 UTC] earlier july\n",
        encoding="utf-8",
    )
    (root / "log.md").write_text(
        "# 操作日志\nActive prose\n\n## Manual note\nKeep active.\n\n"
        "## [2026-07-10 00:00 UTC] july entry\n\n"
        "line\u2028same-physical-line\n"
        "```md\n"
        "## [2026-11-24 00:00 UTC] quoted\n"
        "```\n\n"
        "## [2026-11-20 00:00 UTC] nov keep\n",
        encoding="utf-8",
    )
    save(cfg, "seed h3")
    r3 = rotate_log(cfg, keep_days=30, keep_entries=0, apply=True, now=now)
    assert r3["archive_count"] == 1  # Quoted heading inside fence MUST NOT become a separate entry!
    active_after = (root / "log.md").read_text(encoding="utf-8")
    july_after = (root / "logs/2026-07.md").read_text(encoding="utf-8")
    assert "Active prose" in active_after and "## Manual note" in active_after
    assert "Archive prose" in july_after and "## Migration note" in july_after
    assert "line\u2028same-physical-line" in july_after
    assert "## [2026-07-10 00:00 UTC] july entry\n\nline\u2028same-physical-line" in july_after
    assert "```md\n## [2026-11-24 00:00 UTC] quoted\n```" in july_after

    # --- H4: Failed Git pre-commit hook restores EXACT pre-existing staged :log.md bytes, worktree, and HEAD ---
    staged_bytes = (
        b"# \xe6\x93\x8d\xe4\xbd\x9c\xe6\x97\xa5\xe5\xbf\x97\n\n"
        b"## [2026-06-01 00:00 UTC] staged old\n\n"
        b"## [2026-11-21 00:00 UTC] staged recent\n"
    )
    (root / "log.md").write_bytes(staged_bytes)
    subprocess.run(["git", "-C", str(root), "add", "log.md"], check=True)
    worktree_bytes = staged_bytes + b"\n## [2026-11-22 00:00 UTC] unstaged extra\n"
    (root / "log.md").write_bytes(worktree_bytes)

    hooks_dir = tmp_path / "fail_hooks"
    hooks_dir.mkdir()
    hook_file = hooks_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook_file.chmod(0o755)
    subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", str(hooks_dir)], check=True)

    head_before = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    with pytest.raises(WikiError):
        rotate_log(cfg, keep_days=30, keep_entries=0, apply=True, now=now)

    assert subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() == head_before
    assert (root / "log.md").read_bytes() == worktree_bytes
    assert subprocess.check_output(["git", "-C", str(root), "show", ":log.md"]) == staged_bytes
    assert not (root / "logs/2026-06.md").exists()


def test_r1_h5_m9_mcp_binary_framing_cjk_crlf_and_malformed_recovery(tmp_path):
    """H5: Binary Content-Length framing handles CJK UTF-8 & clean CRLF on Windows. M9: Malformed JSON recovers."""
    import subprocess

    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    mcp_script = Path(__file__).resolve().parents[1] / "mcp_server.py"

    def _frame(obj: dict) -> bytes:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    # Two back-to-back UTF-8 framed requests (CJK in frame 1!)
    stream_in = (
        _frame({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "rwiki_pack", "arguments": {"project_id": "demo-study", "stage": "差异"}},
        })
        + _frame({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "rwiki_dream", "arguments": {"since_days": 30}},
        })
    )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(mcp_script), "--config", str(cfg_path)],
        input=stream_in,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    raw_out = proc.stdout
    assert b"\r\r\n" not in raw_out, "Windows stdout must emit exact CRLF (\\r\\n), never \\r\\r\\n"
    # Parse both binary frames
    frames = []
    pos = 0
    while pos < len(raw_out):
        sep = raw_out.index(b"\r\n\r\n", pos)
        hdr = raw_out[pos:sep].decode("ascii")
        length = int(hdr.split(":", 1)[1].strip())
        body_start = sep + 4
        body_bytes = raw_out[body_start : body_start + length]
        frames.append(json.loads(body_bytes.decode("utf-8")))
        pos = body_start + length
    assert [f["id"] for f in frames] == [1, 2]
    assert frames[0]["result"]["isError"] is False
    assert frames[1]["result"]["isError"] is False

    # M9: Malformed NDJSON + non-object JSON + valid request -> server responds to all 3 without crashing!
    ndjson_in = (
        b"{bad}\n"
        b"[]\n"
        + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}).encode("utf-8")
        + b"\n"
    )
    proc2 = subprocess.run(
        [sys.executable, "-X", "utf8", str(mcp_script), "--config", str(cfg_path)],
        input=ndjson_in,
        capture_output=True,
        timeout=30,
    )
    assert proc2.returncode == 0, proc2.stderr.decode("utf-8", "replace")
    lines = [json.loads(ln.decode("utf-8")) for ln in proc2.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3
    assert lines[0]["error"]["code"] == -32700
    assert lines[1]["error"]["code"] == -32600
    assert lines[2]["id"] == 3 and "result" in lines[2]


def test_r1_m1_l1_l8_crash_journal_bytes_and_chronological_api(tmp_path):
    """M1: Interrupted rotation hides uncommitted monthly writes from /api/log and recovers cleanly. L1: Exact bytes & decode error. L8: True chronological /api/log."""
    import subprocess

    cfg, cfg_path = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    # --- L1: CRLF raw bytes_before matches stat().st_size & bytes_after reflects projected reduction ---
    crlf_log = (
        b"# \xe6\x93\x8d\xe4\xbd\x9c\xe6\x97\xa5\xe5\xbf\x97\r\n\r\n"
        b"## [2026-08-01 01:00 UTC] old crlf event\r\n\r\n"
        b"## [2026-08-02 01:00 UTC] old crlf event second long enough to shrink file cleanly\r\n\r\n"
        b"## [2026-11-20 04:00 UTC] recent crlf event\r\n"
    )
    (root / "log.md").write_bytes(crlf_log)
    dry = rotate_log(cfg, keep_days=30, keep_entries=1, apply=False, now=now)
    assert dry["bytes_before"] == (root / "log.md").stat().st_size
    assert dry["bytes_after"] < dry["bytes_before"]
    assert (root / "log.md").read_bytes() == crlf_log

    # --- M1: Simulated hard crash (os._exit(73)) right after writing monthly archive & before swapping log.md ---
    save(cfg, "seed m1")
    crash_script = (
        "import os, sys; from datetime import datetime, timezone; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "import rwiki.log_archive as la\n"
        "from rwiki.config import Config\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "real_w = la._atomic_write_bytes\n"
        "def crash_after_month(target, data, **kw):\n"
        "    real_w(target, data, **kw)\n"
        "    if target.parent.name == 'logs':\n"
        "        os._exit(73)\n"
        "la._atomic_write_bytes = crash_after_month\n"
        "la.rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))\n"
    )
    cp = subprocess.run([sys.executable, "-X", "utf8", "-c", crash_script], capture_output=True, timeout=30)
    assert cp.returncode == 73
    assert (root / "logs/2026-08.md").is_file()

    # Before retry: /api/log MUST show exact 1 copy (ZERO duplicates!)
    client = TestClient(create_app(cfg))
    api_msgs = [item["message"] for item in client.get("/api/log").json()]
    assert api_msgs.count("old crlf event") == 1

    # Retry recovers cleanly and commits exact 1 copy
    rec = rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert rec["applied"] is True
    assert [e["message"] for e in read_all_log_entries(root)].count("old crlf event") == 1

    # --- L8: Out-of-order entries across rotated archive & active log sort newest-first chronologically in /api/log ---
    (root / "logs/2026-08.md").unlink(missing_ok=True)
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-20 00:00 UTC] registered first\n\n"
        "## [2026-08-10 00:00 UTC] registered second\n",
        encoding="utf-8",
    )
    save(cfg, "seed l8")
    # Remove the seed save line so 2026-08-10 is the sole tail entry kept
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-20 00:00 UTC] registered first\n\n"
        "## [2026-08-10 00:00 UTC] registered second\n",
        encoding="utf-8",
    )
    rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    api_l8 = [item["message"] for item in client.get("/api/log").json()]
    assert api_l8.index("registered first") < api_l8.index("registered second")

    # --- L1: Invalid UTF-8 in log.md returns clean CLI WikiError (rc=1, no traceback) ---
    (root / "log.md").write_bytes(b"\xff\xfe")
    rc_bad = main(["--config", str(cfg_path), "log-rotate"])
    assert rc_bad == 1


def test_r1_m2_m3_m4_m7_m8_l3_pack_and_dream_hardening(tmp_path, monkeypatch):
    """M2: Path redaction. M3: Light evidence states. M4: Budget priority & accurate included/omitted. M7: User block excluded. M8: Ready over draft default. L3: Unmatched stage suppresses fallback."""
    import rwiki.context_pack as cp_mod

    cfg, _ = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    root = cfg.wiki_root

    # M2 + M4: Local _project with machine path & 7 accepted lessons + long summary
    local_proj = tmp_path / "cohort-study"
    sdir = local_proj / "wiki-use" / "_project"
    sdir.mkdir(parents=True)
    (sdir / "summary.md").write_text(
        r"本地数据位于 C:\MockPrivate\cohort.csv ，" + ("详细背景说明" * 90),
        encoding="utf-8",
    )
    lessons_obj = {
        f"L{i}": {
            "id": f"L{i}",
            "claim": rf"经验 {i} 来自 C:\MockPrivate\cohort.csv 的分析",
            "applies_to": "队列",
            "link": r"C:\MockPrivate\cohort.csv" if i == 1 else "methods/diff-expr",
            "state": "accepted",
        }
        for i in range(1, 8)
    }
    (sdir / "project.json").write_text(json.dumps({"id": "cohort-study", "lessons": lessons_obj}, ensure_ascii=False), encoding="utf-8")

    # M2: Dream & Pack both redact machine paths
    drep = consolidate_memory(cfg, project_roots=[local_proj])
    dmd = format_dream_markdown(drep)
    assert "MockPrivate" not in json.dumps(drep, ensure_ascii=False)
    assert "MockPrivate" not in dmd

    # M4 at max_chars=400: explicit --method diff-expr MUST be visible in Markdown despite huge local summary!
    pack_tight = build_context_pack(cfg, method_ids=["diff-expr"], project_root=local_proj, max_chars=400)
    assert pack_tight["char_count"] <= 400
    assert "MockPrivate" not in pack_tight["markdown"]
    assert "methods/diff-expr" in pack_tight["markdown"]
    assert pack_tight["included"]["methods"] == ["diff-expr"]
    assert pack_tight["omitted"]["local_lessons_count"] == 7

    # M4 at max_chars=4000: visible lessons == 6, omitted lessons == 1
    pack_full = build_context_pack(cfg, method_ids=["diff-expr"], project_root=local_proj, max_chars=4000)
    assert "MockPrivate" not in pack_full["markdown"]
    assert pack_full["included"]["local_lessons_count"] == 6
    assert pack_full["omitted"]["local_lessons_count"] == 1

    # M2: Path-like paper target rejected cleanly
    with pytest.raises(WikiError, match="target 参数不能包含本地文件路径"):
        build_context_pack(cfg, paper_id="2026-demo", role="analysis", target=r"C:\MockPrivate\step.py")

    # M7: Step inside <!-- user:start --> ... <!-- user:end --> MUST NOT leak into Dream pitfalls or Pack!
    pfile = root / "projects/demo-study.md"
    ptext = pfile.read_text(encoding="utf-8").replace(
        "<!-- user:start -->\n<!-- user:end -->",
        "<!-- user:start -->\n### Step 7：笔记\n- **【观察结果与排坑】**：用户私有排坑内容\n<!-- user:end -->",
    )
    pfile.write_text(ptext, encoding="utf-8")
    save(cfg, "add user block note")
    drep_m7 = consolidate_memory(cfg)
    assert "用户私有排坑内容" not in json.dumps(drep_m7["lesson_promotions"]["project_pitfalls"], ensure_ascii=False)
    pack_m7 = build_context_pack(cfg, project_id="demo-study", stage="Stage 7")
    assert "用户私有排坑内容" not in pack_m7["markdown"]

    # L3: Unmatched stage suppresses implicit project-wide fallback methods
    write_page(
        root / "projects/demo-study.md",
        {
            "type": "project",
            "slug": "demo-study",
            "title": "示例单细胞差异课题",
            "playbook": "deg-playbook",
            "templates": ["volcano-std"],
            "methods": ["diff-expr"],
            "summary": "验证差异分析与火山图走线。",
        },
        "# 示例单细胞差异课题\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(cfg, "set project methods for l3")
    pack_l3 = build_context_pack(cfg, project_id="demo-study", stage="unmatched-xyz")
    assert pack_l3["included"]["methods"] == []

    # M8: Draft default MUST NOT hide a ready variant; status always shown!
    write_page(
        root / "templates/volcano-std.md",
        {
            "type": "template", "id": "volcano-std", "title": "标准火山图", "status": "draft",
            "panels": ["A"], "language": "r", "tags": ["single-cell"], "chart_types": ["volcano"],
            "primary_method": "diff-expr", "style_tier": "default", "journal_style": "Standard",
            "favorite": False, "summary": "草稿默认火山图。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    write_page(
        root / "templates/variant-volcano.md",
        {
            "type": "template", "id": "variant-volcano", "title": "变体火山图", "status": "ready",
            "panels": ["A"], "language": "r", "tags": ["single-cell"], "chart_types": ["volcano"],
            "primary_method": "diff-expr", "style_tier": "variant", "journal_style": "Nature",
            "favorite": False, "summary": "已就绪变体火山图。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(cfg, "set draft default and ready variant")
    pack_m8 = build_context_pack(cfg, method_ids=["diff-expr"])
    assert "variant-volcano" in pack_m8["included"]["templates"]
    assert "ready" in pack_m8["markdown"]

    # M3: Light checkout reports `未核查(light)` instead of false `未回放` / `invalid`!
    monkeypatch.setattr(cp_mod, "checkout_profile", lambda _cfg: "light")
    pack_light = build_context_pack(cfg, method_ids=["diff-expr"])
    assert pack_light["checkout_profile"] == "light"
    assert pack_light["asset_checks_skipped"] is True
    assert "未核查(light)" in pack_light["markdown"]
    assert "未回放" not in pack_light["markdown"]
    assert "[invalid" not in pack_light["markdown"]


def test_r1_m5_m6_l2_l4_l5_l6_l7_dream_lint_catalog_hardening(tmp_path, capsys):
    """M5: Stale recipe pass & unverified template coverage. M6: Corrupt project/archive index resilience. L2/L4/L5/L6/L7."""
    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    root = cfg.wiki_root

    # M5: Give legacy-volcano a stale pass receipt (hash mismatch) while volcano-std has NO replay receipt
    runs_dir = root / "recipes/legacy-volcano/runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    src_dir = root / "recipes/legacy-volcano/source"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "code.R").write_text("plot(1:10)\n", encoding="utf-8")
    (runs_dir / "2026-01-01.json").write_text(
        json.dumps({"state": "pass", "scope": "repair", "code": {"code.R": "stale-wrong-hash"}}),
        encoding="utf-8",
    )

    # L4: Scenario with picks=[] and draft method in steps[0].method_id
    write_page(
        root / "methods/diff-expr.md",
        {
            "type": "method", "id": "diff-expr", "title": "差异表达分析", "status": "draft",
            "method_kind": "analysis", "tags": ["single-cell"], "purposes": ["差异与富集"],
            "inputs": ["deg-table"], "outputs": ["deg-table"], "source": {"kind": "written"},
            "license": "MIT", "cite": ["Test 2026"], "favorite": False, "summary": "草稿方法。",
            "data_contract": {"input": "表达矩阵", "output": "差异表"},
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    write_page(
        root / "scenarios/deg-playbook.md",
        {
            "type": "scenario", "id": "deg-playbook", "title": "差异分支树", "picks": [],
            "summary": "测试步骤引用缺口。",
            "steps": [{"id": "s1", "step": 1, "title": "Step 1", "method_id": "diff-expr"}],
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # L7: Readable recipe with non-standard `status: legacy`
    write_page(
        root / "recipes/bad-status.md",
        {
            "type": "recipe", "id": "bad-status", "title": "非标准状态配方", "status": "legacy",
            "source": {"id": "figureya", "item": "bad-status", "commit": "abc1234"},
            "license": "MIT", "language": "r", "runner": "rscript", "entry": "code.R",
            "tags": ["single-cell"], "chart_types": ["volcano"], "favorite": False, "summary": "非标准状态。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(cfg, "seed m5 l4 l7")

    # L7: Cold index-archive.md MUST display `bad-status` under `### 状态待核对`!
    archive_md = (root / ARCHIVE_INDEX).read_text(encoding="utf-8")
    assert "### 状态待核对" in archive_md and "[[recipes/bad-status|非标准状态配方]]" in archive_md

    # M6: Corrupt project page + L5 oversized index.md + L6 duplicated project_root
    (root / "projects/corrupt.md").write_bytes(b"\xff\xfe\x00bad")
    (root / "index.md").write_text((root / "index.md").read_text(encoding="utf-8") + ("x" * 52000), encoding="utf-8")
    dup_root = tmp_path / "dup-local"
    (dup_root / "wiki-use" / "_project").mkdir(parents=True)
    (dup_root / "wiki-use" / "_project" / "project.json").write_text(
        json.dumps({"id": "dup", "lessons": [{"id": "L1", "claim": "c", "state": "accepted"}]}),
        encoding="utf-8",
    )

    rep = consolidate_memory(cfg, project_roots=[dup_root, dup_root])
    # M5
    sd = rep["staleness_and_decay"]
    assert sd["recipes_draft_without_pass_count"] == 1
    assert sd["recipes_with_stale_pass_count"] == 1
    assert sd["recipes_covered_by_verified_template_count"] == 0
    assert not any(p["category"] == "legacy_cleanup" for p in rep["proposals"])
    # M6
    assert any("projects/corrupt.md" in w for w in rep["warnings"])
    # L4
    assert any(g["scenario_id"] == "deg-playbook" and "methods/diff-expr" in g["draft_refs"] for g in rep["semantic_gaps"]["scenarios_with_step_gaps"])
    # L5
    assert rep["context_hygiene"]["index_bloated"] is True
    assert any("index.md" in p["title"] for p in rep["proposals"])
    assert "超出阈值" in format_dream_markdown(rep)
    # L6
    assert rep["lesson_promotions"]["local_project_lessons"]["scanned_roots"] == 1
    assert len(rep["lesson_promotions"]["local_project_lessons"]["accepted_candidates"]) == 1

    # M6: Corrupted index-archive.md emits lint ERROR without crashing and preserves bytes
    corrupt_bytes = b"\xff\xfe\x00bad"
    (root / ARCHIVE_INDEX).write_bytes(corrupt_bytes)
    diags = lint(cfg)
    assert any(ARCHIVE_INDEX in d and d.startswith("ERROR ") for d in diags)
    assert (root / ARCHIVE_INDEX).read_bytes() == corrupt_bytes

    # L2: Out-of-range & huge since_days fail cleanly in CLI with rc=1 (no OverflowError)
    for bad_days in ("3651", "9999999999"):
        rc = main(["--config", str(cfg_path), "dream", "--since-days", bad_days])
        assert rc == 1
        assert "1 到 3650" in capsys.readouterr().err


def test_r2_h1_interrupted_rotation_reconciled_before_routine_save(tmp_path):
    """H1: Crash after monthly archive write -> routine save() reconciles BEFORE staging/committing -> zero permanent duplication."""
    import subprocess

    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] old h1 event\n\n"
        "## [2026-11-20 04:00 UTC] recent h1 event\n",
        encoding="utf-8",
    )
    save(cfg, "seed r2 h1")

    crash_script = (
        "import os, sys; from datetime import datetime, timezone; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "import rwiki.log_archive as la\n"
        "from rwiki.config import Config\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "real_w = la._atomic_write_bytes\n"
        "def crash_after_month(target, data, **kw):\n"
        "    real_w(target, data, **kw)\n"
        "    if target.parent.name == 'logs':\n"
        "        os._exit(73)\n"
        "la._atomic_write_bytes = crash_after_month\n"
        "la.rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))\n"
    )
    cp = subprocess.run([sys.executable, "-X", "utf8", "-c", crash_script], capture_output=True, timeout=30)
    assert cp.returncode == 73
    assert (root / "logs/2026-08.md").is_file()

    # Unrelated routine save() MUST reconcile the Phase 1 crash first, never committing the half-applied logs/2026-08.md!
    (root / "unrelated_note.txt").write_text("unrelated\n", encoding="utf-8")
    save(cfg, "unrelated routine save")
    tracked_logs = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "--", "logs"], text=True, encoding="utf-8"
    ).strip()
    assert tracked_logs == ""
    assert not (root / "logs/2026-08.md").exists()

    # Subsequent rotation archives cleanly with EXACTLY 1 copy in both read_all_log_entries and /api/log
    rec = rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert rec["applied"] is True
    assert [e["message"] for e in read_all_log_entries(root)].count("old h1 event") == 1
    client = TestClient(create_app(cfg))
    api_msgs = [item["message"] for item in client.get("/api/log").json()]
    assert api_msgs.count("old h1 event") == 1


def test_r2_h2_phase2_recovery_guarded_against_failing_precommit_hook(tmp_path):
    """H2: Phase 2 crash recovery wraps save() in guarded() and preserves journal & files if pre-commit fails."""
    import subprocess
    import rwiki.log_archive as la

    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] old h2 event\n\n"
        "## [2026-11-20 04:00 UTC] recent h2 event\n",
        encoding="utf-8",
    )
    save(cfg, "seed r2 h2")
    head_before = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    # Hard crash right after replacing active log.md (before save())
    crash_script = (
        "import os, sys; from datetime import datetime, timezone; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "import rwiki.log_archive as la\n"
        "from rwiki.config import Config\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "real_w = la._atomic_write_bytes\n"
        "def crash_after_log(target, data, **kw):\n"
        "    real_w(target, data, **kw)\n"
        "    if target.name == 'log.md':\n"
        "        os._exit(74)\n"
        "la._atomic_write_bytes = crash_after_log\n"
        "la.rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))\n"
    )
    cp = subprocess.run([sys.executable, "-X", "utf8", "-c", crash_script], capture_output=True, timeout=30)
    assert cp.returncode == 74
    post_log_bytes = (root / "log.md").read_bytes()
    tx_path = la._rotate_tx_path(root)
    assert tx_path.is_file()

    # Install failing pre-commit hook and attempt recovery
    hooks_dir = tmp_path / "fail_hooks_h2"
    hooks_dir.mkdir()
    hook_file = hooks_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook_file.chmod(0o755)
    subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", str(hooks_dir)], check=True)

    with pytest.raises(WikiError):
        rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)

    # Recovery failure MUST preserve HEAD, post_log_bytes, tx journal, and leave NOTHING staged!
    assert subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() == head_before
    assert (root / "log.md").read_bytes() == post_log_bytes
    assert tx_path.is_file()
    staged_after_fail = subprocess.check_output(
        ["git", "-C", str(root), "diff", "--cached", "--name-only"], text=True, encoding="utf-8"
    ).strip()
    assert staged_after_fail == ""

    # Remove failing hook -> retry completes Phase 2 commit cleanly and clears journal
    subprocess.run(["git", "-C", str(root), "config", "--unset", "core.hooksPath"], check=True)
    res = rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    assert res["applied"] is True
    assert res["recovered"] is True
    assert not tx_path.exists()
    assert subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() != head_before
    assert [e["message"] for e in read_all_log_entries(root)].count("old h2 event") == 1


def test_r2_h3_intent_to_add_preserved_on_failed_rotation_hook(tmp_path):
    """H3: Failed rotation preserves `git add -N` (intent-to-add) flag without turning it into staged content."""
    import subprocess

    cfg, _ = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-08-01 01:00 UTC] old h3 event\n\n"
        "## [2026-11-20 04:00 UTC] recent h3 event\n",
        encoding="utf-8",
    )
    save(cfg, "seed r2 h3")

    pending = root / "pending.txt"
    pending.write_text("intent only\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-N", "pending.txt"], check=True)
    assert subprocess.check_output(
        ["git", "-C", str(root), "diff", "--cached", "--name-status", "--", "pending.txt"], text=True
    ).strip() == ""
    assert subprocess.check_output(
        ["git", "-C", str(root), "status", "--porcelain", "--", "pending.txt"], text=True
    ).rstrip("\r\n") == " A pending.txt"

    hooks_dir = tmp_path / "fail_hooks_h3"
    hooks_dir.mkdir()
    hook_file = hooks_dir / "pre-commit"
    hook_file.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook_file.chmod(0o755)
    subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", str(hooks_dir)], check=True)

    with pytest.raises(WikiError):
        rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)

    assert subprocess.check_output(
        ["git", "-C", str(root), "diff", "--cached", "--name-status", "--", "pending.txt"], text=True
    ).strip() == ""
    assert subprocess.check_output(
        ["git", "-C", str(root), "status", "--porcelain", "--", "pending.txt"], text=True
    ).rstrip("\r\n") == " A pending.txt"


def test_r2_m1_m2_m3_l2_coherent_reader_stage_dir_crlf_and_bounds(tmp_path, capsys, monkeypatch):
    """M1: Generation-checked coherent reader across rotation/recovery. M2: Out-of-worktree stage dir. M3: Whitespace body line + CRLF preserved. L2: keep_days/keep_entries bounds."""
    import subprocess
    import rwiki.log_archive as la

    cfg, cfg_path = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    # --- M3: CRLF + trailing whitespace-only body line `"  \r\n"` preserved verbatim ---
    crlf_body = (
        b"# \xe6\x93\x8d\xe4\xbd\x9c\xe6\x97\xa5\xe5\xbf\x97\r\n\r\n"
        b"## [2026-08-01 01:00 UTC] old ws line event\r\n"
        b"first line\r\n"
        b"  \r\n"
        b"\r\n"
        b"## [2026-11-20 04:00 UTC] recent ws event\r\n"
    )
    (root / "log.md").write_bytes(crlf_body)
    save(cfg, "seed r2 m3")

    # --- M1 Interleaving A: Mutate via real rotate_log right after first tx_1 read inside reader ---
    real_read_tx = la._read_active_tx_raw
    triggered = {"done": False}

    def interleaved_tx_read(wroot):
        val = real_read_tx(wroot)
        if not triggered["done"]:
            triggered["done"] = True
            rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
        return val

    monkeypatch.setattr(la, "_read_active_tx_raw", interleaved_tx_read)
    snap_entries = read_all_log_entries(root)
    monkeypatch.setattr(la, "_read_active_tx_raw", real_read_tx)
    assert [e["message"] for e in snap_entries].count("old ws line event") == 1

    # Verify M3 result in logs/2026-08.md: CRLF preserved AND trailing `"  \r\n"` body line intact!
    aug_raw = (root / "logs/2026-08.md").read_bytes()
    assert b"\r\n" in aug_raw
    assert b"first line\r\n  \r\n" in aug_raw

    # --- M1 Interleaving B: Phase 1 crash recovered mid-read returns exact 1 copy ---
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-07-01 01:00 UTC] old m1b event\n\n"
        "## [2026-11-20 04:00 UTC] recent m1b event\n",
        encoding="utf-8",
    )
    save(cfg, "seed r2 m1b")
    crash_p1 = (
        "import os, sys; from datetime import datetime, timezone; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "import rwiki.log_archive as la\n"
        "from rwiki.config import Config\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "real_w = la._atomic_write_bytes\n"
        "def crash_after_m(target, data, **kw):\n"
        "    real_w(target, data, **kw)\n"
        "    if target.parent.name == 'logs':\n"
        "        os._exit(73)\n"
        "la._atomic_write_bytes = crash_after_m\n"
        "la.rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))\n"
    )
    assert subprocess.run([sys.executable, "-X", "utf8", "-c", crash_p1], capture_output=True, timeout=30).returncode == 73
    triggered_b = {"done": False}

    def interleaved_recovery_tx_read(wroot):
        val = real_read_tx(wroot)
        if not triggered_b["done"]:
            triggered_b["done"] = True
            rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
        return val

    monkeypatch.setattr(la, "_read_active_tx_raw", interleaved_recovery_tx_read)
    snap_b = read_all_log_entries(root)
    monkeypatch.setattr(la, "_read_active_tx_raw", real_read_tx)
    assert [e["message"] for e in snap_b].count("old m1b event") == 1

    # --- M2: Hard exit after fsync (before os.replace) leaves ZERO `.tmp` files in tracked `logs/` ---
    (root / "log.md").write_text(
        "# 操作日志\n\n"
        "## [2026-06-01 01:00 UTC] old m2 event\n\n"
        "## [2026-11-20 04:00 UTC] recent m2 event\n",
        encoding="utf-8",
    )
    save(cfg, "seed r2 m2")
    crash_fsync = (
        "import os, sys; from datetime import datetime, timezone; from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "import rwiki.log_archive as la\n"
        "from rwiki.config import Config\n"
        f"cfg = Config(Path({str(root)!r}), Path({str(cfg.gallery_root)!r}), Path({str(cfg.taxonomy)!r}), "
        f"Path({str(cfg.python_exe)!r}), Path('Rscript'), 8765, work_root=Path({str(cfg.work_root)!r}))\n"
        "real_replace = os.replace\n"
        "def crash_before_replace(src, dst):\n"
        "    if '.rwiki-log-rotate-tx' in Path(dst).name:\n"
        "        os._exit(75)\n"
        "    return real_replace(src, dst)\n"
        "os.replace = crash_before_replace\n"
        "la.rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))\n"
    )
    assert subprocess.run([sys.executable, "-X", "utf8", "-c", crash_fsync], capture_output=True, timeout=30).returncode == 75
    assert not any((root / "logs").glob("*.tmp"))
    assert not any(root.glob("*.tmp"))
    rotate_log(cfg, keep_days=30, keep_entries=1, apply=True, now=now)
    tracked_logs = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "--", "logs"], text=True, encoding="utf-8"
    ).splitlines()
    assert all(not p.endswith(".tmp") for p in tracked_logs)
    assert "logs/2026-06.md" in tracked_logs

    # --- L2: Huge keep_days & keep_entries fail cleanly with WikiError (no OverflowError) ---
    rc_big = main(["--config", str(cfg_path), "log-rotate", "--keep-days", "9999999999"])
    assert rc_big == 1
    assert "36500" in capsys.readouterr().err
    with pytest.raises(WikiError, match="keep_entries"):
        rotate_log(cfg, keep_entries=2_000_000)


def test_r2_m4_m5_m10_l1_pack_redaction_caps_numeric_yaml_and_replay_ranking(tmp_path, capsys):
    """M4: General POSIX & playbook path redaction. M5: Long title clipping & 6-method cap honesty. M10: Numeric YAML summary. L1: Replay-verified template ranks ahead of unverified default."""
    from rwiki.verification import digest as file_digest, replay_inputs

    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    root = cfg.wiki_root

    # M4 + M10: Numeric YAML summary (2026) + unsafe playbook path + POSIX absolute path in local summary.md
    write_page(
        root / "projects/path-num-proj.md",
        {
            "type": "project",
            "slug": "path-num-proj",
            "title": "数值摘要与路径清洗课题",
            "playbook": r"C:\MockPrivate\workflow.md",
            "templates": [],
            "methods": ["diff-expr"],
            "summary": 2026,
        },
        "# 数值摘要与路径清洗课题\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    local_proj = tmp_path / "posix-proj"
    sdir = local_proj / "wiki-use" / "_project"
    sdir.mkdir(parents=True)
    (sdir / "summary.md").write_text(
        "输入表位于 /workspace/internal/patients.csv ，文档见 https://example.org/docs/guide 。",
        encoding="utf-8",
    )

    # M5 (long title) + M10 (numeric summary) on diff-expr
    write_page(
        root / "methods/diff-expr.md",
        {
            "type": "method",
            "id": "diff-expr",
            "title": "超长差异表达分析标题" * 55,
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
            "summary": 2026,
            "data_contract": {"input": "表达矩阵", "output": "差异表"},
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # L1: Add a replay-verified ready variant template alongside unverified ready default `volcano-std`
    write_page(
        root / "templates/volcano-verified.md",
        {
            "type": "template",
            "id": "volcano-verified",
            "title": "回放通过火山图",
            "status": "ready",
            "panels": ["A"],
            "language": "r",
            "tags": ["single-cell"],
            "chart_types": ["volcano"],
            "primary_method": "diff-expr",
            "style_tier": "variant",
            "journal_style": "Nature",
            "favorite": False,
            "summary": "已通过回放核验。",
        },
        "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    tdir = root / "templates/volcano-verified"
    (tdir / "code").mkdir(parents=True, exist_ok=True)
    (tdir / "example").mkdir(parents=True, exist_ok=True)
    (tdir / "verify").mkdir(parents=True, exist_ok=True)
    (tdir / "spec.json").write_text(json.dumps({"entry": "code/plot.R", "tables": {}}), encoding="utf-8")
    (tdir / "code/plot.R").write_text("cat('ok')\n", encoding="utf-8")
    (tdir / "example/data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    for ext in ("png", "pdf", "svg"):
        (tdir / f"verify/figure.{ext}").write_bytes(b"fake-output-" + ext.encode("ascii"))
    (tdir / "preview.png").write_bytes(b"fake-output-png")
    (tdir / "verify/verify.json").write_text(
        json.dumps({
            "schema_version": 2,
            "exit_code": 0,
            "inputs": replay_inputs(tdir),
            "outputs": {ext: file_digest(tdir / f"verify/figure.{ext}") for ext in ("png", "pdf", "svg")},
        }),
        encoding="utf-8",
    )

    # M5: Add 6 more methods (7 total) to verify 6-item cap sets omitted.methods and truncated=True
    extra_ids = [f"extra-m{i}" for i in range(1, 7)]
    for mid in extra_ids:
        write_page(
            root / f"methods/{mid}.md",
            {
                "type": "method", "id": mid, "title": f"方法 {mid}", "status": "ready",
                "method_kind": "analysis", "tags": ["single-cell"], "purposes": ["差异与富集"],
                "inputs": [], "outputs": [], "source": {"kind": "written"}, "license": "MIT",
                "cite": ["Test 2026"], "favorite": False, "summary": f"方法 {mid} 摘要。",
                "data_contract": {"input": "矩阵", "output": "表"},
            },
            "<!-- facts:start -->\n<!-- facts:end -->\n<!-- user:start -->\n<!-- user:end -->\n",
        )
    save(cfg, "seed r2 m4 m5 m10 l1")

    # Verify M4 + M10 + L1 via CLI JSON
    rc = main([
        "--config", str(cfg_path), "pack",
        "--project", "path-num-proj",
        "--project-root", str(local_proj),
        "--max-chars", "4000",
        "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "/workspace/internal/patients.csv" not in serialized
    assert "MockPrivate" not in serialized
    assert "https://example.org/docs/guide" in payload["markdown"]
    assert "2026" in payload["markdown"]
    # L1: Replay-verified ready template MUST appear before unverified default!
    assert payload["markdown"].index("`volcano-verified`") < payload["markdown"].index("`volcano-std`")

    # M5 (tight budget with 500-char CJK title): canonical `methods/diff-expr` stays visible & matches included
    tight = build_context_pack(cfg, method_ids=["diff-expr"], max_chars=400)
    assert tight["char_count"] <= 400
    assert "methods/diff-expr" in tight["markdown"]
    assert tight["included"]["methods"] == ["diff-expr"]

    # M5 (7 explicit methods under generous budget): 6 included, 7th omitted, truncated=True!
    capped = build_context_pack(cfg, method_ids=["diff-expr", *extra_ids], max_chars=8000)
    assert len(capped["included"]["methods"]) == 6
    assert capped["omitted"]["methods"] == ["extra-m6"]
    assert capped["truncated"] is True


def test_r2_m6_m7_m8_dream_as_is_scope_malformed_receipt_and_malformed_user_markers(tmp_path):
    """M6: Canonical `scope: "as-is"` pass receipt recognized. M7: Malformed `runs/*.json` warns without crashing. M8: Malformed/duplicated user markers fail closed in both Dream and Pack."""
    from rwiki.recipes import tree_hashes

    cfg, _ = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    root = cfg.wiki_root

    # M6: Give legacy-volcano a hash-matching `scope: "as-is"` pass receipt
    rdir = root / "recipes/legacy-volcano"
    (rdir / "source").mkdir(parents=True, exist_ok=True)
    (rdir / "runs").mkdir(parents=True, exist_ok=True)
    (rdir / "source/code.R").write_text("plot(1:5)\n", encoding="utf-8")
    (rdir / "runs/2026-11-24.json").write_text(
        json.dumps({
            "state": "pass",
            "scope": "as-is",
            "started_at": "2026-11-24T00:00:00Z",
            "duration_s": 1.2,
            "code": tree_hashes(rdir / "source"),
        }),
        encoding="utf-8",
    )
    # M7: Add a malformed non-dict JSON receipt (`[]`) in the same runs/ directory
    (rdir / "runs/bad-list.json").write_text("[]", encoding="utf-8")

    # M8: Project card with duplicated `<!-- user:end -->` hiding protected author step & pitfall
    write_page(
        root / "projects/demo-study.md",
        {
            "type": "project",
            "slug": "demo-study",
            "title": "示例单细胞差异课题",
            "playbook": "deg-playbook",
            "templates": ["volcano-std"],
            "methods": ["diff-expr"],
            "summary": "测试畸形作者区边界。",
        },
        (
            "# 示例单细胞差异课题\n\n"
            "### Step 1：公开步骤\n"
            "- **【观察结果与排坑】**：公开兼容排坑\n\n"
            "<!-- user:start -->\n"
            "### Step 7：作者私有笔记\n"
            "- **【观察结果与排坑】**：受保护的排坑记录\n"
            "<!-- user:end -->\n"
            "<!-- user:end -->\n"
        ),
    )
    save(cfg, "seed r2 m6 m7 m8")

    rep = consolidate_memory(cfg)
    sd = rep["staleness_and_decay"]
    assert sd["recipes_draft_without_pass_count"] == 0
    assert sd["recipes_with_stale_pass_count"] == 0
    assert any("bad-list.json" in w for w in rep["warnings"])
    assert any("demo-study.md" in w for w in rep["warnings"])
    assert "受保护的排坑记录" not in json.dumps(rep["lesson_promotions"]["project_pitfalls"], ensure_ascii=False)

    pack = build_context_pack(cfg, project_id="demo-study", stage="Stage 7", max_chars=4000)
    assert "受保护的排坑记录" not in pack["markdown"]
    assert any("demo-study.md" in w for w in pack["warnings"])


def test_r2_m9_mcp_stdio_surrogate_and_empty_object_resilience(tmp_path):
    """M9: Lone UTF-16 surrogate & empty `{}` request return JSON-RPC -32600 without crashing stdio server."""
    import subprocess

    cfg, cfg_path = _make_wiki(tmp_path)
    _seed_sample_wiki(cfg)
    mcp_script = Path(__file__).resolve().parents[1] / "mcp_server.py"

    ndjson_in = (
        b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n'
        b"{}\n"
        b'{"jsonrpc":"2.0","id":2,"method":"ping","params":{}}\n'
    )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(mcp_script), "--config", str(cfg_path)],
        input=ndjson_in,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    lines = [json.loads(ln.decode("utf-8")) for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 3
    assert lines[0]["error"]["code"] == -32600
    assert lines[1]["error"]["code"] == -32600
    assert lines[2]["id"] == 2 and "result" in lines[2]


def test_v58_hardening_redaction_markers_mcp_deep_json_and_log_safety(tmp_path):
    """Focused regressions for v5.8 hardening: path redaction (spaces/Unicode/parens/URLs/prose),
    author-block & multiline step validation, MCP strict framing/bounds, deep/big-int JSON resilience,
    corrupt UTF-8 index rebuild, active-merge refusal, receipt non-self-trigger, and bad-journal HTTP 503."""
    import subprocess
    from datetime import timedelta
    import mcp_server
    import rwiki.log_archive as la
    import rwiki.runtime_contract as rc
    from rwiki.dream import _malformed_recipe_receipt_warnings
    from rwiki.method_implementations import implementation_status
    from rwiki.method_verify import _sanitize_text
    from rwiki.project_tracker import add_project_step
    from rwiki.recipes import receipts
    from rwiki.verification import replay_available

    cfg, cfg_path = _make_wiki(tmp_path)
    root = cfg.wiki_root
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)

    # 1. Path redaction: path-only values, Unicode, parens, URL protection, and prose preservation
    assert _sanitize_text("/mnt/private for review") == "<ABS_PATH>"
    assert _sanitize_text(r"D:\private for review") == "<ABS_PATH>"
    assert _sanitize_text("/mnt/private and research cohort") == "<ABS_PATH>"
    assert _sanitize_text("/mnt/组内 研究（一期）") == "<ABS_PATH>"
    assert _sanitize_text("/mnt/Ångström étude cohort") == "<ABS_PATH>"
    assert _sanitize_text("/mnt/private (stage 1)/file.csv") == "<ABS_PATH>"
    assert _sanitize_text("See /tmp/private and continue processing tomorrow.") == "See <ABS_PATH> and continue processing tomorrow."
    assert (
        _sanitize_text("See https://example.invalid/a-/data/results.csv and /opt/my app/run.sh for details.")
        == "See https://example.invalid/a-/data/results.csv and <ABS_PATH> for details."
    )

    # 2. Project tracker rejects raw author-block markers AND embedded newlines in single-line step fields,
    #    while strip_author_block_safe strips minor whitespace (`<!-- user: start -->`) without truncating trailing body!
    from rwiki.project_tracker import strip_author_block_safe

    stripped_body, soft_warn = strip_author_block_safe(
        "# Demo\n\n### Step 1：前置步骤\n\n<!-- user: start -->\n私有笔记\n<!-- user: end -->\n\n### Step 2：后续公开步骤\n"
    )
    assert "私有笔记" not in stripped_body
    assert "### Step 2：后续公开步骤" in stripped_body
    assert soft_warn is not None
    with pytest.raises(WikiError, match="作者保护区标记"):
        add_project_step(cfg, "proj-marker", title="S1", observation="Use `<!-- user:start -->`", commit=False)
    with pytest.raises(WikiError, match="换行符"):
        add_project_step(cfg, "proj-nl", title="S1", observation="line1\n### Step 50: fake", commit=False)
    assert not (root / "projects/proj-marker.md").exists() and not (root / "projects/proj-nl.md").exists()

    # 3. MCP strict framing: >4300-digit Content-Length returns None directly and framed -32600 via stdio
    assert mcp_server._parse_strict_content_length(b"9" * 5000) is None
    mcp_proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(mcp_server.__file__)), "--config", str(cfg_path), "--wiki-root", str(root)],
        input=b"Content-Length: " + (b"9" * 5000) + b"\r\n\r\n",
        capture_output=True,
        timeout=30,
    )
    assert mcp_proc.returncode == 0
    assert b"Content-Length:" in mcp_proc.stdout and b"-32600" in mcp_proc.stdout

    # 4. Deeply nested & huge-int JSON receipts never crash dream / pack / lint / verification
    deep_payload = "[" * 20000 + "0" + "]" * 20000
    rdir = root / "recipes" / "deep-rec"
    (rdir / "runs").mkdir(parents=True, exist_ok=True)
    (rdir / "runs" / "ok.json").write_text('{"state":"pass"}', encoding="utf-8")
    (rdir / "runs" / "deep.json").write_text(deep_payload, encoding="utf-8")
    assert len(receipts(rdir)) == 1
    assert any("RecursionError" in w for w in _malformed_recipe_receipt_warnings(root, rdir))

    m_page = root / "methods" / "deep-method.md"
    m_page.write_text(
        "---\n"
        "id: deep-method\ntype: method\ntitle: Deep Method\nstatus: ready\n"
        "method_kind: analysis\nsummary: Deep receipt safety\n"
        "data_contract:\n  input: x\n  output: y\n"
        "implementations:\n  - id: broken-deep\n    title: Broken\n    language: Python\n"
        "    entrypoint: code/run.py:main\n    dependencies: [numpy]\n    verification: verification/deep.json\n"
        "---\n\n# Deep Method\n",
        encoding="utf-8",
    )
    m_asset = root / "methods" / "deep-method"
    (m_asset / "code").mkdir(parents=True, exist_ok=True)
    (m_asset / "verification").mkdir(parents=True, exist_ok=True)
    (m_asset / "code" / "run.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (m_asset / "verification" / "deep.json").write_text(deep_payload, encoding="utf-8")
    (m_asset / "runtime.json").write_text('{"n": ' + ("9" * 5000) + "}", encoding="utf-8")

    t_asset = root / "templates" / "deep-tpl"
    (t_asset / "verify").mkdir(parents=True, exist_ok=True)
    (t_asset / "verify" / "verify.json").write_text(deep_payload, encoding="utf-8")
    save(cfg, "seed deep receipts")

    assert implementation_status(m_page)[0]["state"] == "invalid"
    assert replay_available(t_asset) is False
    assert rc.branch_closure_hash(m_asset, {"id": "broken-deep", "files": ["code/run.py"]}) is None
    assert isinstance(lint(cfg), list)
    assert consolidate_memory(cfg, now=now)["mode"] == "read_only_proposal"
    pk = build_context_pack(cfg, method_ids=["deep-method"], max_chars=2000)
    assert "deep-method" in pk["included"]["methods"]

    # 5. Corrupt UTF-8 index.md rebuilt cleanly on save()
    (root / "index.md").write_bytes(b"\xff\xfeinvalid-utf8")
    save(cfg, "rebuild corrupt index")
    assert "# 目录" in (root / "index.md").read_text(encoding="utf-8")

    # 6. Zero-retention rotation receipt never self-triggers (clock-independent) & dry-run matches actual bytes
    (root / "log.md").write_text("# 操作日志\n\n## [2026-08-01 01:00 UTC] old event\n", encoding="utf-8")
    save(cfg, "seed receipt guard")
    t1 = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(days=1)
    t2 = t1 + timedelta(days=1)
    dry = rotate_log(cfg, keep_days=0, keep_entries=0, apply=False, now=t1)
    res1 = rotate_log(cfg, keep_days=0, keep_entries=0, apply=True, now=t1)
    assert res1["applied"] is True and dry["projected_bytes_after"] == res1["bytes_after"]
    res2 = rotate_log(cfg, keep_days=0, keep_entries=0, apply=True, now=t2)
    assert res2["noop"] is True

    # 7. Active Git merge (`MERGE_HEAD`) blocks both save() and rotate_log()
    orig_b = subprocess.check_output(["git", "-C", str(root), "branch", "--show-current"], text=True).strip()
    subprocess.run(["git", "-C", str(root), "checkout", "-q", "-b", "topic"], check=True)
    (root / "topic.txt").write_text("topic\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "topic.txt"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "topic"], check=True)
    subprocess.run(["git", "-C", str(root), "checkout", "-q", orig_b], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "merge", "--no-commit", "--no-ff", "topic"], check=True)
    try:
        with pytest.raises(WikiError, match="MERGE_HEAD"):
            save(cfg, "save during active merge")
        with pytest.raises(WikiError, match="MERGE_HEAD"):
            rotate_log(cfg, keep_days=0, keep_entries=0, apply=True, now=t2)
    finally:
        subprocess.run(["git", "-C", str(root), "merge", "--abort"], check=True)

    # 8. Malformed / empty `{}` / invalid-month-key journals fail closed with HTTP 503 + Retry-After: 1
    tx_path = la._rotate_tx_path(root)
    client = TestClient(create_app(cfg), raise_server_exceptions=False)
    for bad_payload in ("{}", json.dumps({"status": "in_progress", "months": {"archive-copy": {}}, "pre_log_sha256": "a", "post_log_sha256": "b"})):
        tx_path.write_text(bad_payload, encoding="utf-8")
        resp = client.get("/api/log")
        assert resp.status_code == 503 and resp.headers.get("retry-after") == "1"
        with pytest.raises(WikiError):
            save(cfg, "save blocked on corrupt journal")
    tx_path.unlink()
