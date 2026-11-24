"""Comprehensive tests for v5.9 pstack dual workflows + Codex bug-review hardening regressions (H1-H9, M1-M11, L1)."""
from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from mcp_server import dispatch_mcp_request
from rwiki import paper_workflow as pw
from rwiki.acceptance import record_acceptance
from rwiki.agent_flow import list_playbooks, route_flow, sniff_table_safe
from rwiki.asset_checkout import set_profile
from rwiki.cli import main as cli_main
from rwiki.config import Config
from rwiki.context_pack import build_context_pack
from rwiki.errors import WikiError
from rwiki.pages import read_page, write_page
from rwiki.paper import (
    _load_paper,
    _save_paper,
    build_plan,
    check_publish_readiness,
    fetch_paper,
    parse_paper_pdf,
    publish_paper_workflow,
    trace_paper,
)
from rwiki.paper_workflow import approve_gate, deps_check, paper_next, review_figure
from rwiki.store import init, save
from rwiki.templates import mark_ready, mark_ready_many


def _real_png_bytes(color: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buf, format="PNG")
    return buf.getvalue()


PNG_REAL_A = _real_png_bytes((200, 40, 40))
PNG_REAL_B = _real_png_bytes((40, 200, 40))


def _setup_v59_workspace(tmp_path: Path):
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    gallery.mkdir()
    r_lib0 = tmp_path / "r_lib0"
    r_lib0.mkdir()
    # Fake genuinely installed R package with DESCRIPTION + Meta/package.rds + fake Rscript executable
    pkg_dir = r_lib0 / "ggplot2"
    (pkg_dir / "Meta").mkdir(parents=True)
    (pkg_dir / "DESCRIPTION").write_text("Package: ggplot2\nVersion: 3.5.1\n", encoding="utf-8")
    (pkg_dir / "Meta" / "package.rds").write_bytes(b"RDS")

    fake_rscript = tmp_path / "r_home" / "bin" / "Rscript.exe"
    fake_rscript.parent.mkdir(parents=True)
    fake_rscript.write_text("", encoding="utf-8")

    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(
        json.dumps({"scenarios": {"single-cell": "单细胞分析", "transcriptomics": "转录组"}}),
        encoding="utf-8",
    )
    config = Config(
        wiki,
        gallery,
        taxonomy,
        Path(sys.executable),
        fake_rscript,
        8765,
        r_libs=(r_lib0,),
        sources_root=tmp_path / "sources",
        work_root=tmp_path / "work",
    )
    init(config)

    write_page(
        wiki / "chart-types" / "volcano.md",
        {"type": "chart-type", "slug": "volcano", "title": "火山图"},
        "# 火山图\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    de_dir = wiki / "methods" / "differential-expression"
    (de_dir / "code").mkdir(parents=True, exist_ok=True)
    (de_dir / "example").mkdir(parents=True, exist_ok=True)
    (de_dir / "code" / "wilcox.py").write_text("def run():\n    return 'ok'\n", encoding="utf-8")
    (de_dir / "example" / "verify_wilcox-py.py").write_text(
        "import json, sys\nfrom pathlib import Path\n"
        "out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'deg.csv').write_text('gene,log2FC,padj\\nTP53,2.0,0.001\\n', encoding='utf-8')\n"
        "(out / 'checks.json').write_text(json.dumps({'checks': ['deg output generated'], 'scope': 'v59 test'}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    (de_dir / "runtime.json").write_text(
        json.dumps({
            "schema_version": 1,
            "id": "differential-expression",
            "kind": "method",
            "implementations": [
                {
                    "id": "wilcox-py",
                    "entry": "code/wilcox.py",
                    "entry_function": "run",
                    "language": "Python",
                    "runtime_mode": "standalone",
                    "files": ["code/wilcox.py"],
                    "resources": [],
                    "required_packages": {"Python": []},
                    "optional_packages": {"Python": {}},
                }
            ],
        }),
        encoding="utf-8",
    )
    write_page(
        wiki / "methods" / "differential-expression.md",
        {
            "type": "method",
            "id": "differential-expression",
            "title": "差异表达分析",
            "status": "ready",
            "method_kind": "analysis",
            "tags": ["single-cell", "transcriptomics"],
            "data_domains": ["single-cell"],
            "purposes": ["差异与功能分析"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": "单细胞与转录组差异表达分析方法。",
            "implementations": [
                {
                    "id": "wilcox-py",
                    "title": "Wilcoxon Python 实现",
                    "language": "Python",
                    "entrypoint": "code/wilcox.py:run",
                    "dependencies": [],
                    "impl_tier": "default",
                    "modality": "scRNA",
                }
            ],
            "data_contract": {"input": "矩阵", "output": "deg"},
        },
        "# 差异表达分析\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
        "## 用途\n差异表达检验。\n\n## 适用\n单细胞与 bulk RNA-seq 差异表达分析。\n\n## 不适用\n无重复样本。\n\n"
        "## 输入\n基因表达矩阵。\n\n## 怎么做\nWilcoxon 或 DESeq2。\n\n## 代码\n无。\n\n"
        "## 输出\nDEG 表。\n\n## 知识关联检查\n测试。\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    traj_dir = wiki / "methods" / "trajectory-opportunity"
    (traj_dir / "code").mkdir(parents=True, exist_ok=True)
    (traj_dir / "code" / "run.R").write_text("# placeholder\n", encoding="utf-8")
    write_page(
        wiki / "methods" / "trajectory-opportunity.md",
        {
            "type": "method",
            "id": "trajectory-opportunity",
            "title": "未验证拟时序分支",
            "status": "draft",
            "method_kind": "analysis",
            "tags": ["single-cell"],
            "data_domains": ["single-cell"],
            "purposes": ["差异与功能分析"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": "拟时序轨迹分析（尚待验证）。",
            "implementations": [
                {
                    "id": "monocle3-r",
                    "title": "Monocle3 R 实现",
                    "language": "R",
                    "entrypoint": "code/run.R:run",
                    "dependencies": [],
                    "impl_tier": "default",
                    "modality": "scRNA",
                }
            ],
            "data_contract": {"input": "sce", "output": "pseudotime"},
        },
        "# 未验证拟时序分支\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
        "## 用途\n拟时序分析。\n\n## 适用\n单细胞拟时序分化。\n\n## 不适用\n无。\n\n"
        "## 输入\n单细胞对象。\n\n## 怎么做\n步骤。\n\n## 代码\n无。\n\n"
        "## 输出\n拟时序。\n\n## 知识关联检查\n测试。\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    write_page(
        wiki / "interfaces" / "deg-table.md",
        {
            "type": "interface",
            "slug": "deg-table",
            "title": "差异表达结果表",
            "columns": {
                "gene": {"required": True, "type": "str", "description": "基因名"},
                "log2FC": {"required": True, "type": "float", "description": "对数倍数变化"},
                "padj": {"required": True, "type": "float", "description": "校正 P 值"},
                "cluster": {"required": False, "type": "str", "description": "亚群"},
            },
        },
        "# 差异表达结果表\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    for tid, title, tier, jstyle, status in (
        ("deg-volcano", "差异表达火山图", "default", "nature-clean", "ready"),
        ("deg-volcano-cell", "Cell风格差异火山图", "variant", "cell-bold", "ready"),
        ("draft-variant-tpl", "草稿画风模板", "variant", "lancet-draft", "draft"),
    ):
        tdir = wiki / "templates" / tid
        (tdir / "code").mkdir(parents=True, exist_ok=True)
        (tdir / "example").mkdir(parents=True, exist_ok=True)
        (tdir / "preview.png").write_bytes(PNG_REAL_A)
        (tdir / "code" / "__init__.py").write_text("", encoding="utf-8")
        (tdir / "code" / "panel.py").write_text("def draw(): pass\n", encoding="utf-8")
        (tdir / "code" / "render.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
            "out.mkdir(parents=True, exist_ok=True)\n"
            f"(out / 'figure.png').write_bytes({PNG_REAL_A!r})\n"
            "(out / 'figure.pdf').write_bytes(b'%PDF-1.4\\n%%EOF\\n')\n"
            "(out / 'figure.svg').write_text('<svg/>\\n', encoding='utf-8')\n"
            f"(out / 'preview.png').write_bytes({PNG_REAL_A!r})\n",
            encoding="utf-8",
        )
        (tdir / "example" / "deg-table.csv").write_text("gene,log2FC,padj\nG1,1.5,0.01\n", encoding="utf-8")
        (tdir / "spec.json").write_text(
            json.dumps({
                "entry": "code/render.py",
                "panel": "code/panel.py",
                "language": "python",
                "tables": {"deg": {"interface": "deg-table", "description": "差异表达结果表"}},
                "style": {"palette": "default"},
            }),
            encoding="utf-8",
        )
        write_page(
            wiki / "templates" / f"{tid}.md",
            {
                "type": "template",
                "id": tid,
                "title": title,
                "status": status,
                "panels": ["A"],
                "language": "python",
                "tags": ["single-cell", "transcriptomics"],
                "chart_types": ["volcano"],
                "primary_method": "differential-expression",
                "sources": ["methods/differential-expression"],
                "style_tier": tier,
                "journal_style": jstyle,
                "favorite": False,
            },
            f"# {title}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
            "## 适用\n差异表达火山图可视化。\n\n## 不适用\n非差异表。\n\n## 知识关联检查\n绑定 differential-expression。\n\n<!-- user:start -->\n<!-- user:end -->\n",
        )

    save(config, "init v59 test wiki")
    from rwiki.method_verify import verify_method
    from rwiki.templates import verify_template
    verify_method(config, "differential-expression", "wilcox-py")
    verify_template(config, "deg-volcano")
    verify_template(config, "deg-volcano-cell")
    record_acceptance(config, wiki / "methods" / "differential-expression.md")
    record_acceptance(config, wiki / "templates" / "deg-volcano.md")
    record_acceptance(config, wiki / "templates" / "deg-volcano-cell.md")
    save(config, "record acceptances")

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({
            "wiki_root": str(wiki),
            "gallery_root": str(gallery),
            "taxonomy": str(taxonomy),
            "python_exe": sys.executable,
            "rscript_exe": str(fake_rscript),
            "port": 8765,
            "r_libs": [str(r_lib0)],
            "sources_root": str(tmp_path / "sources"),
            "work_root": str(tmp_path / "work"),
        }),
        encoding="utf-8",
    )
    return config, cfg_path, r_lib0


def _make_pdf(dest: Path, *, with_figures: bool = True, extra_note: str = "") -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    figs_txt = (
        "Figure 1: Single-cell UMAP clustering and differential expression volcano.\n"
        "Figure 2: Western blot validation in mice.\n"
        "Supplementary Figure 1: Pathway enrichment comparison.\n"
        if with_figures
        else "No computational figures in this note.\n"
    )
    page.insert_text(
        (50, 50),
        f"Single-cell demo paper {extra_note}\n\nMethods\n\n"
        "For single-cell RNA-seq analysis, counts from GSE999999 were processed with Seurat, UMAP, "
        "and Wilcoxon differential expression.\n\n"
        "Mice were euthanized for Western blot validation.\n\n" + figs_txt,
        fontsize=9,
    )
    doc.save(str(dest))
    doc.close()
    return dest


def test_trace_preserves_existing_protects_corrupt_json_and_force_reinit_backs_up(tmp_path: Path):
    config, _, _ = _setup_v59_workspace(tmp_path)
    first = trace_paper(config, paper_id="2026-demo", query="Demo Paper", doi="10.1000/test", offline=True)
    assert first["revision"] == 1
    pdir, meta = _load_paper(config, "2026-demo")
    meta["steps"] = [{"step_id": "s1", "title": "Step 1"}]
    meta["workflow"] = {"schema_version": 1, "approvals": [{"gate": "plan", "action": "approve"}]}
    _save_paper(pdir, meta, expected_revision=1)

    merged = trace_paper(config, paper_id="2026-demo", repo_url="https://github.com/example/repo", offline=True)
    assert merged["steps"] == [{"step_id": "s1", "title": "Step 1"}]
    assert len(merged["workflow"]["approvals"]) == 1
    assert merged["revision"] == 3

    with pytest.raises(WikiError, match="并发版本冲突"):
        _save_paper(pdir, dict(merged), expected_revision=1)

    # H6: Corrupt paper.json MUST abort ordinary trace WITHOUT overwriting or writing intake/post.txt
    post_file = tmp_path / "post.txt"
    post_file.write_text("should not be written on corrupt json", encoding="utf-8")
    (pdir / "paper.json").write_text("{corrupt truncated", encoding="utf-8")
    with pytest.raises(WikiError, match="JSON 损坏"):
        trace_paper(config, paper_id="2026-demo", source_text_path=post_file, offline=True)
    assert (pdir / "paper.json").read_text(encoding="utf-8") == "{corrupt truncated"
    assert not (pdir / "intake" / "post.txt").exists()

    # H6 & A2: --force-reinit backs up corrupt bytes, increments revision monotonically, and retires old plan.md!
    (pdir / "plan.md").write_text("# stale old plan\n", encoding="utf-8")
    reset = trace_paper(config, paper_id="2026-demo", query="Fresh Title", offline=True, force_reinit=True)
    assert reset["steps"] == []
    assert reset["generation"] >= 2
    assert reset["revision"] >= 1
    assert not (pdir / "plan.md").exists()
    assert reset.get("reinit_backup", "").startswith("paper.json.bak.")
    assert (pdir / reset["reinit_backup"]).read_text(encoding="utf-8") == "{corrupt truncated"

    # A2: force-reinit from valid paper.json (revision=4) increments revision to 5 (never resets to 1!)
    _save_paper(pdir, dict(reset))
    before_rev = _load_paper(config, "2026-demo")[1]["revision"]
    reset2 = trace_paper(config, paper_id="2026-demo", query="Fresh 2", offline=True, force_reinit=True)
    assert reset2["revision"] == before_rev + 1
    assert reset2["generation"] == reset["generation"] + 1


def test_gate1_upstream_chain_and_cosmetic_vs_decision_edits(tmp_path: Path):
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-g1", query="Gate1 Paper", offline=True)
    pdf_v1 = _make_pdf(tmp_path / "p_v1.pdf", extra_note="v1")
    fetch_paper(config, "2026-g1", pdf_path=pdf_v1, clone_repo=False)
    parse_paper_pdf(config, "2026-g1", render_pages=False)
    build_plan(config, "2026-g1", max_cells=2000)

    nxt = paper_next(config, "2026-g1")
    assert nxt["stage"] == "gate1_plan_approval"
    digest = nxt["gates"]["plan"]["digest"]
    rev = nxt["revision"]

    with pytest.raises(WikiError, match="review-figure"):
        approve_gate(config, "2026-g1", gate="visual", by="author")
    with pytest.raises(WikiError, match="TOCTOU"):
        approve_gate(config, "2026-g1", gate="plan", by="author", expect_digest="deadbeef")

    approve_gate(config, "2026-g1", gate="plan", by="author", expect_revision=rev, expect_digest=digest)
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # Checking a Section 5 checkbox in plan.md must NOT stale Gate 1
    pdir = config.sources_root / "papers" / "2026-g1"
    plan_txt = (pdir / "plan.md").read_text(encoding="utf-8")
    (pdir / "plan.md").write_text(plan_txt.replace("- [ ]", "- [x]", 1), encoding="utf-8")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # H1: Editing Sections 1-4 decision text MUST stale Gate 1!
    (pdir / "plan.md").write_text(plan_txt.replace("`2000`", "`99999`"), encoding="utf-8")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is False
    (pdir / "plan.md").write_text(plan_txt, encoding="utf-8")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # H1: Replacing main PDF via fetch MUST invalidate Gate 1 AND block approving old plan!
    pdf_v2 = _make_pdf(tmp_path / "p_v2.pdf", extra_note="v2-updated")
    fetch_paper(config, "2026-g1", pdf_path=pdf_v2, clone_repo=False)
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is False
    with pytest.raises(WikiError, match="前置链路已失效"):
        approve_gate(config, "2026-g1", gate="plan", by="author")

    # H1 & A1: Re-parsing without re-planning blocks approving old plan AND next_action routes to `plan` (not `parse`!)
    parse_paper_pdf(config, "2026-g1", render_pages=False)
    nxt_after_parse = paper_next(config, "2026-g1")
    assert nxt_after_parse["gates"]["plan"]["passed"] is False
    assert nxt_after_parse["next_action"]["argv"][2] == "plan"
    with pytest.raises(WikiError, match="重跑 plan"):
        approve_gate(config, "2026-g1", gate="plan", by="author")

    # Re-plan -> approve -> deleting extracted/methods_computational.md invalidates Gate 1!
    build_plan(config, "2026-g1", max_cells=1000)
    approve_gate(config, "2026-g1", gate="plan", by="author")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True
    (pdir / "extracted" / "methods_computational.md").unlink()
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is False


def test_gate2_deps_check_multi_env_ssot_comments_and_batch_binding(tmp_path: Path, monkeypatch):
    config, _, r_lib0 = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-g2", query="Gate2 Paper", offline=True)
    pdf = _make_pdf(tmp_path / "p2.pdf")
    fetch_paper(config, "2026-g2", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-g2", render_pages=False)
    build_plan(config, "2026-g2")
    approve_gate(config, "2026-g2", gate="plan", by="author")

    pdir = config.sources_root / "papers" / "2026-g2"
    fake_py_probe = {
        "ok": True,
        "error": "",
        "version": "3.11.9",
        "stdlib": {"json", "os", "sys", "pathlib"},
        "packages_distributions": {"sklearn": ["scikit-learn"], "orphan_mod": ["orphan-dist"]},
        "distributions": {
            "scikit-learn": {"name": "scikit-learn", "version": "1.5.0"},
            "orphan-dist": {"name": "orphan-dist", "version": "0.1.0"},
        },
        "specs": {"sklearn": True, "orphan_mod": False, "missing_bio_pkg": False},
    }
    monkeypatch.setattr(pw, "_probe_python_env", lambda _cfg, _req=None: fake_py_probe)

    # B3: Misspelled language key in src/runtime.json MUST raise WikiError (never silently swallow!)
    (pdir / "src" / "runtime.json").write_text(
        json.dumps({"required_packages": {"pyhton": ["scanpy"]}}), encoding="utf-8"
    )
    with pytest.raises(WikiError, match="不支持的语言键"):
        deps_check(config, "2026-g2", record=False)

    # M3 & B3: R comments, string 'library(notapackage)', and 'StringFakePkg::not_real()' MUST NOT create false deps!
    (pdir / "upstream_repo" / "demo").mkdir(parents=True)
    (pdir / "upstream_repo" / "demo" / "unused.R").write_text("library(UnusedUpstreamPkg)\n", encoding="utf-8")
    (pdir / "src" / "01_step.R").write_text(
        "# library(CommentedFakePkg)\n"
        "msg1 <- 'library(StringLibraryFake)'\n"
        "msg2 <- 'StringFakePkg::not_real()'\n"
        "library(stats)\nlibrary(ggplot2)\nCellChat::createCellChat()\n",
        encoding="utf-8",
    )
    (pdir / "src" / "02_step.py").write_text("import json\nimport sklearn\nimport orphan_mod\nimport missing_bio_pkg\n", encoding="utf-8")
    (pdir / "src" / "runtime.json").write_text(
        json.dumps({"required_packages": {"R": ["ggplot2", "CellChat"], "Python": ["sklearn", "orphan_mod", "missing_bio_pkg"]}}),
        encoding="utf-8",
    )

    rep1 = deps_check(config, "2026-g2", record=True)
    miss_keys = {x["key"] for x in rep1["missing"]}
    assert "r:CommentedFakePkg" not in miss_keys
    assert "r:StringLibraryFake" not in miss_keys
    assert "r:StringFakePkg" not in miss_keys
    assert "r:UnusedUpstreamPkg" not in miss_keys
    assert "UnusedUpstreamPkg" in rep1["optional_static_hints"]["r"]
    assert miss_keys == {"r:CellChat", "python:orphan_mod", "python:missing_bio_pkg"}

    # B2: Approving missing deps WITHOUT --expect-digest MUST be rejected!
    with pytest.raises(WikiError, match="--expect-digest"):
        approve_gate(config, "2026-g2", gate="deps", by="author")

    # M2 & B1: If ggplot2 loses Meta/package.rds (becomes raw source tree), approval_digest changes & TOCTOU rejects!
    g2_before = paper_next(config, "2026-g2")["gates"]["deps"]
    old_token = g2_before["approval_digest"]
    (r_lib0 / "ggplot2" / "Meta" / "package.rds").unlink()
    (r_lib0 / "ggplot2" / "NAMESPACE").write_text("exportPattern('.')\n", encoding="utf-8")
    with pytest.raises(WikiError, match="TOCTOU"):
        approve_gate(config, "2026-g2", gate="deps", by="author", expect_digest=old_token)
    (r_lib0 / "ggplot2" / "Meta" / "package.rds").write_bytes(b"RDS")

    # Approve exact batch -> approved_pending_install -> install all (with Meta/package.rds!) -> satisfied!
    approve_gate(config, "2026-g2", gate="deps", by="author", expect_digest=old_token)
    assert paper_next(config, "2026-g2")["gates"]["deps"]["status"] == "approved_pending_install"
    cellchat_dir = r_lib0 / "CellChat"
    (cellchat_dir / "Meta").mkdir(parents=True)
    (cellchat_dir / "DESCRIPTION").write_text("Package: CellChat\nVersion: 2.0.0\n", encoding="utf-8")
    (cellchat_dir / "Meta" / "package.rds").write_bytes(b"RDS")
    fake_py_probe["specs"]["orphan_mod"] = True
    fake_py_probe["specs"]["missing_bio_pkg"] = True
    fake_py_probe["distributions"]["missing_bio_pkg"] = {"name": "missing_bio_pkg", "version": "0.1.0"}
    assert paper_next(config, "2026-g2")["gates"]["deps"]["status"] == "satisfied"

    # M1: Missing Rscript runner -> R deps become unknown & paper_next points to deps-check (NOT approve!)
    bad_cfg = Config(
        config.wiki_root, config.gallery_root, config.taxonomy,
        config.python_exe, tmp_path / "nonexistent_Rscript.exe", 8765,
        r_libs=config.r_libs, sources_root=config.sources_root, work_root=config.work_root,
    )
    nxt_unk = paper_next(bad_cfg, "2026-g2")
    assert nxt_unk["gates"]["deps"]["unknown"]
    assert nxt_unk["next_action"]["argv"][2] == "deps-check"


def test_gate3_real_image_binding_supp_disambiguation_and_atomic_batch(tmp_path: Path, monkeypatch):
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-g3", query="Gate3 Paper", offline=True)
    pdf = _make_pdf(tmp_path / "p3.pdf", with_figures=True)
    # H3 & A4: TWO separate supplementary files each containing a "Figure 1:" caption MUST both be preserved!
    supp1 = tmp_path / "supp1.txt"
    supp1.write_text("Figure 1: Supplementary UMAP sensitivity analysis.\n", encoding="utf-8")
    supp2 = tmp_path / "supp2.txt"
    supp2.write_text("Figure 1: Supplementary pathway volcano replication.\n", encoding="utf-8")
    fetch_paper(config, "2026-g3", pdf_path=pdf, supp_paths=[supp1, supp2], clone_repo=False)
    parse_paper_pdf(config, "2026-g3", render_pages=False)
    build_plan(config, "2026-g3", include_supp=True)
    approve_gate(config, "2026-g3", gate="plan", by="author")

    nxt0 = paper_next(config, "2026-g3")
    # Main Fig 1 + PDF Supp Fig 1 + supp1 Fig 1 + supp2 Fig 1 = 4 distinct targets!
    assert len(nxt0["gates"]["visual"]["target_figures"]) == 4
    assert "<pass|fail>" in nxt0["next_action"]["argv"]

    pdir = config.sources_root / "papers" / "2026-g3"
    sbs1 = pdir / "review" / "fig01_sbs.png"
    out1 = pdir / "runs" / "fig01.png"
    scr1 = pdir / "src" / "figures" / "fig01.R"
    sbs1.write_bytes(PNG_REAL_A)
    out1.write_bytes(PNG_REAL_A)
    scr1.write_text("# fig01\n", encoding="utf-8")

    # A3: Non-visual .txt output MUST be rejected!
    txt_out = pdir / "runs" / "not_a_figure.txt"
    txt_out.write_text("hello", encoding="utf-8")
    with pytest.raises(WikiError, match="视觉成图格式"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png", outputs=["runs/not_a_figure.txt"], scripts=["src/figures/fig01.R"],
        )

    # H2: Header-only zero-padded fake PNG MUST be rejected!
    stub_png = pdir / "review" / "stub.png"
    stub_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    with pytest.raises(WikiError, match="无法解码|损坏"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/stub.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
        )

    # H2: PASS without --outputs or --scripts rejected!
    with pytest.raises(WikiError, match="--outputs"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png",
        )
    with pytest.raises(WikiError, match="--scripts"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"],
        )

    # H3: Ambiguous "Figure 1" rejected!
    with pytest.raises(WikiError, match="同时存在"):
        review_figure(
            config, "2026-g3", fig_id="Figure 1",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
        )

    # B5: Commit-stage failure rolls back revision_rules_round1.md cleanly!
    real_save_in_pw = pw._save_paper
    monkeypatch.setattr(pw, "_save_paper", lambda *a, **kw: (_ for _ in ()).throw(WikiError("commit fail")))
    with pytest.raises(WikiError, match="commit fail"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={"d1": "fail", "d2": "pass", "d3": "pass", "d4": "pass", "d5": "pass", "d6": "pass"},
            by="coord", round_num=1, note="must rollback",
        )
    assert not (pdir / "review" / "revision_rules_round1.md").exists()
    monkeypatch.setattr(pw, "_save_paper", real_save_in_pw)

    # M10: Batch with invalid round on item 2 MUST NOT write revision_rules_round1.md!
    bad_batch = tmp_path / "bad_batch.json"
    bad_batch.write_text(json.dumps([
        {"fig": "fig01", "dims": {"d1": "fail", "d2": "pass", "d3": "pass", "d4": "pass", "d5": "pass", "d6": "pass"}, "round": 1, "note": "should not write"},
        {"fig": "sfig01", "dims": {d: "pass" for d in pw.RUBRIC_DIMS}, "round": True},
    ]), encoding="utf-8")
    with pytest.raises(WikiError, match="round"):
        review_figure(config, "2026-g3", by="coord", batch_path=bad_batch)
    assert not (pdir / "review" / "revision_rules_round1.md").exists()

    # Pass all 4 figures properly
    for fid in nxt0["gates"]["visual"]["target_figures"]:
        review_figure(
            config, "2026-g3", fig_id=fid,
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
        )
    assert paper_next(config, "2026-g3")["gates"]["visual"]["passed"] is True

    # A3: Adding an unreviewed plotting script in src/ root (`src/01_plot.py`) MUST fail Gate 3!
    (pdir / "src" / "01_plot.py").write_text("import matplotlib.pyplot as plt\n", encoding="utf-8")
    assert paper_next(config, "2026-g3")["gates"]["visual"]["passed"] is False
    (pdir / "src" / "01_plot.py").unlink()
    assert paper_next(config, "2026-g3")["gates"]["visual"]["passed"] is True

    # Mutating fig01 side_by_side bytes invalidates ONLY fig01
    sbs1.write_bytes(PNG_REAL_B)
    g3_drift = paper_next(config, "2026-g3")["gates"]["visual"]
    assert g3_drift["per_figure"]["fig01"]["status"] == "stale"
    sbs1.write_bytes(PNG_REAL_A)

    # Bumping RUBRIC_VERSION invalidates all
    monkeypatch.setattr(pw, "RUBRIC_VERSION", 99)
    assert paper_next(config, "2026-g3")["gates"]["visual"]["passed"] is False
    monkeypatch.setattr(pw, "RUBRIC_VERSION", 1)


def test_publish_hygiene_post_save_recovery_and_mark_ready_gate(tmp_path: Path, monkeypatch):
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-pub", query="Publish Paper", offline=True)
    pdf = _make_pdf(tmp_path / "pub.pdf")
    fetch_paper(config, "2026-pub", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-pub", render_pages=False)
    build_plan(config, "2026-pub", include_supp=False)

    pdir = config.sources_root / "papers" / "2026-pub"
    approve_gate(config, "2026-pub", gate="plan", by="author")
    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_A)
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-pub", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
    )

    # M11 & B6: Windows drive-root, Unix /mnt/..., root-level /report.csv, and non-ASCII /用户/项目/数据.csv MUST ALL be caught!
    (pdir / "src" / "01_winroot.py").write_text("p = '\\\\synthetic\\\\raw.csv'\n", encoding="utf-8")
    (pdir / "src" / "02_unixroot.py").write_text("p = '/mnt/private/raw.csv'\n", encoding="utf-8")
    (pdir / "src" / "03_rootfile.py").write_text("p = '/report.csv'\n", encoding="utf-8")
    (pdir / "src" / "04_cnabs.py").write_text("p = '/用户/项目/数据.csv'\n", encoding="utf-8")
    rep_abs = check_publish_readiness(config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程")
    assert rep_abs["ok"] is False
    for fn in ("01_winroot.py", "02_unixroot.py", "03_rootfile.py", "04_cnabs.py"):
        assert any(fn in e for e in rep_abs["errors"]), f"missed {fn}"
        (pdir / "src" / fn).unlink()

    # A6: Pre-existing code/existing.py MUST be preserved if save() fails before commit!
    wf_dir = config.wiki_root / "methods" / "paper-demo-wf"
    (wf_dir / "code").mkdir(parents=True)
    (wf_dir / "code" / "existing.py").write_text("# pre-existing\n", encoding="utf-8")
    import rwiki.paper as paper_mod
    real_save = paper_mod.save
    monkeypatch.setattr(paper_mod, "save", lambda *a, **kw: (_ for _ in ()).throw(WikiError("pre-commit save crash")))
    with pytest.raises(WikiError, match="pre-commit save crash"):
        publish_paper_workflow(
            config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
            derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
        )
    assert (wf_dir / "code" / "existing.py").read_text(encoding="utf-8") == "# pre-existing\n"
    monkeypatch.setattr(paper_mod, "save", real_save)
    (wf_dir / "code" / "existing.py").unlink()
    (wf_dir / "code").rmdir()
    wf_dir.rmdir()

    # H5 & A6: Failure AFTER Wiki save committed; tampering archived file blocks reconciliation; intact bytes reconcile!
    real_save_paper = paper_mod._save_paper
    def fail_final_save_paper(pd, payload, **kwargs):
        if payload.get("status") == "published":
            raise WikiError("simulated post-save paper.json I/O crash")
        return real_save_paper(pd, payload, **kwargs)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_save_paper)

    with pytest.raises(WikiError, match="post-save"):
        publish_paper_workflow(
            config, "2026-pub",
            workflow_id="paper-demo-wf",
            title="示例文献复刻流程",
            derived_methods=["differential-expression"],
            derived_templates=["deg-volcano"],
        )
    assert (config.wiki_root / "methods" / "paper-demo-wf.md").is_file()
    monkeypatch.setattr(paper_mod, "_save_paper", real_save_paper)

    # Tamper archived file -> reconciliation MUST refuse!
    arch_script = wf_dir / "code" / "figures" / "fig01.R"
    orig_bytes = arch_script.read_bytes()
    arch_script.write_text("# tampered!\n", encoding="utf-8")
    rep_tamp = check_publish_readiness(
        config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
    )
    assert rep_tamp["ok"] is False and rep_tamp["reconcilable_recovery"] is False

    # Restore exact bytes -> reconciliation succeeds!
    arch_script.write_bytes(orig_bytes)
    wid = publish_paper_workflow(
        config, "2026-pub",
        workflow_id="paper-demo-wf",
        title="示例文献复刻流程",
        derived_methods=["differential-expression"],
        derived_templates=["deg-volcano"],
    )
    assert wid == "paper-demo-wf"
    assert paper_next(config, "2026-pub")["publish_recovery"]["status"] == "committed"

    # A5 & H4: Workflow with computational figures MUST be blocked from mark-ready when panel-manifest.yaml is missing!
    assert paper_next(config, "2026-pub")["pre_ready"]["ok"] is False
    with pytest.raises(WikiError, match="panel-manifest.yaml"):
        mark_ready(config, "paper-demo-wf")
    with pytest.raises(WikiError, match="panel-manifest.yaml"):
        mark_ready_many(config, ["paper-demo-wf", "draft-variant-tpl"])

    # Now test 0-figure signed-off workflow -> exempt from panel-manifest and CAN mark-ready!
    trace_paper(config, paper_id="2026-zero", query="Zero Fig Paper", offline=True)
    zpdf = _make_pdf(tmp_path / "z.pdf", with_figures=False)
    fetch_paper(config, "2026-zero", pdf_path=zpdf, clone_repo=False)
    parse_paper_pdf(config, "2026-zero", render_pages=False)
    build_plan(config, "2026-zero")
    approve_gate(config, "2026-zero", gate="plan", by="author")
    review_figure(config, "2026-zero", by="author", skip_empty_reason="纯理论综述无计算图")
    zwid = publish_paper_workflow(
        config, "2026-zero", workflow_id="paper-zero-wf", title="零图纯理论综述流程",
        derived_methods=["differential-expression"],
    )
    assert paper_next(config, "2026-zero")["pre_ready"]["ok"] is True
    mark_ready(config, zwid)
    assert paper_next(config, "2026-zero")["stage"] == "ready"


def test_pack_paper_blocks_revision_rules_traversal(tmp_path: Path):
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-pack", query="Pack Paper", offline=True)
    pdf = _make_pdf(tmp_path / "pk.pdf")
    fetch_paper(config, "2026-pack", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-pack", render_pages=False)
    build_plan(config, "2026-pack")

    # H9: Tamper revision_rules_file to point to a secret file outside workspace -> pack MUST ignore it!
    secret = tmp_path / "top_secret.txt"
    secret.write_text("TOP_SECRET_LEAK_TOKEN_XYZ", encoding="utf-8")
    pdir, meta = _load_paper(config, "2026-pack")
    meta["workflow"] = {
        "schema_version": 1,
        "approvals": [],
        "figure_reviews": {
            "fig01": {
                "fig_id": "fig01",
                "rubric_version": pw.RUBRIC_VERSION,
                "verdict": "fail",
                "round": 1,
                "failed_dims": ["d1"],
                "revision_rules_file": str(secret),
            }
        },
    }
    _save_paper(pdir, meta)

    pack_f = build_context_pack(config, paper_id="2026-pack", role="figure", target="fig01", max_chars=2000)
    assert "TOP_SECRET_LEAK_TOKEN_XYZ" not in pack_f["markdown"]
    assert str(tmp_path) not in pack_f["markdown"]


def test_safe_csv_sniffer_hardening_m4_m5_m6(tmp_path: Path):
    proj = tmp_path / "my_project"
    proj.mkdir()

    # A8: Pure-text headerless CSV (`Alice,Control`) MUST NEVER leak row 1 under default has_header=False!
    pure_txt = proj / "pure_text_no_header.csv"
    pure_txt.write_text("Alice,Control\nBob,Treat\n", encoding="utf-8")
    pt_info = sniff_table_safe(pure_txt, project_root=proj)
    assert "Alice" not in json.dumps(pt_info, ensure_ascii=False)
    assert pt_info["has_header"] is False
    assert [c["name"] for c in pt_info["columns"]] == ["col_1", "col_2"]
    assert all(c["bindable"] is False for c in pt_info["columns"])

    # A8: Even with explicit has_header=True, single-segment POSIX path `/secret` is redacted!
    path_hdr = proj / "path_hdr.csv"
    path_hdr.write_text("gene,/secret\nTP53,1.2\n", encoding="utf-8")
    ph_info = sniff_table_safe(path_hdr, project_root=proj, has_header=True)
    assert "/secret" not in json.dumps(ph_info, ensure_ascii=False)

    # M5: Duplicate collision `a,a,a__dup2` (with has_header=True) produces unique names & marks them non-bindable!
    dup_csv = proj / "dup.csv"
    dup_csv.write_text("a,a,a__dup2,gene\n1,2,3,TP53\n", encoding="utf-8")
    dup_info = sniff_table_safe(dup_csv, project_root=proj, has_header=True)
    names = [c["name"] for c in dup_info["columns"]]
    assert len(names) == len(set(names))
    bind_map = {c["name"]: c["bindable"] for c in dup_info["columns"]}
    assert bind_map["gene"] is True
    assert bind_map["a"] is False

    # B4: Unclosed quote at non-truncated EOF raises WikiError!
    unclosed = proj / "unclosed.csv"
    unclosed.write_text('gene,note\nG1,"unclosed\n', encoding="utf-8")
    with pytest.raises(WikiError, match="未闭合引号"):
        sniff_table_safe(unclosed, project_root=proj, has_header=True)

    # B4: Truncated CSV with 1 complete row before cutoff + 1 partial row keeps rows_scanned == 1!
    part_csv = proj / "partial.csv"
    part_csv.write_text("gene,note\nG1,complete_row\nG2," + ("z" * 400) + "\n", encoding="utf-8")
    p_info = sniff_table_safe(part_csv, max_bytes=256, project_root=proj, has_header=True)
    assert p_info["bytes_truncated"] is True
    assert p_info["rows_scanned"] == 1

    # B4: Truncated quoted multiline record at 256-byte cap commits 0 rows!
    ml_csv = proj / "multiline.csv"
    ml_csv.write_text('gene,note\nG1,"' + ("x\n" * 200) + '"\n', encoding="utf-8")
    ml_info = sniff_table_safe(ml_csv, max_bytes=256, project_root=proj, has_header=True)
    assert ml_info["bytes_truncated"] is True
    assert ml_info["rows_scanned"] == 0

    # B4: Classic CR-only line endings work cleanly!
    cr_csv = proj / "cr_only.csv"
    cr_csv.write_bytes(b"gene,val\rG1,1\rG2,2\r")
    cr_info = sniff_table_safe(cr_csv, project_root=proj, has_header=True)
    assert cr_info["rows_scanned"] == 2

    # M6: Long digit prefix + non-digit suffix finishes in < 0.5s (zero ReDoS)!
    redos_csv = proj / "redos.csv"
    redos_csv.write_text("col1\n" + ("1" * 10000 + "a\n") * 5, encoding="utf-8")
    t0 = time.perf_counter()
    r_info = sniff_table_safe(redos_csv, project_root=proj, has_header=True)
    assert (time.perf_counter() - t0) < 0.5
    assert r_info["columns"][0]["inferred_type"] == "string"


def test_flow_route_hardening_m7_m8_l1_and_mcp_m9(tmp_path: Path):
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)

    # M8: Multi-stage intent with unbalanced keyword counts (5 plot vs 2 analyze) MUST stop & ask, BEFORE reading bad data_path!
    multi = route_flow(
        config,
        mode="auto",
        intent="先做差异分析，再画图、出图，绘图要有火山图和热图",
        data_path=tmp_path / "does_not_exist.csv",
    )
    assert multi["needs_clarification"] is True
    assert multi["resolved_mode"] is None
    assert multi["actions"] == []

    # M7: If default template is draft while variant is ready, plot MUST NOT promote draft default!
    def_page = config.wiki_root / "templates" / "deg-volcano.md"
    dmeta, dbody = read_page(def_page)
    dmeta["status"] = "draft"
    write_page(def_page, dmeta, dbody)
    save(config, "demote default to draft")
    plt = route_flow(config, mode="plot", intent="火山图")
    assert plt["slots"][0]["default_template"]["id"] == "deg-volcano-cell"
    assert plt["slots"][0]["default_template"]["status"] == "ready"

    # L1: closeout with project_root includes --project-root placeholder in dream argv!
    proj = tmp_path / "proj_close"
    proj.mkdir()
    cls = route_flow(config, mode="closeout", project_root=proj)
    dream_act = next(a for a in cls["actions"] if a["argv"][1] == "dream")
    assert "--project-root" in dream_act["argv"]
    assert str(proj) not in json.dumps(cls, ensure_ascii=False)

    # M9: MCP rejects non-dict arguments container & extreme since_days cleanly as isError: True (never -32603)
    bad_container = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": []},
    })
    assert "error" not in bad_container
    assert bad_container["result"]["isError"] is True

    huge_days = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 11, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "closeout", "since_days": 10**9}},
    })
    assert "error" not in huge_days
    assert huge_days["result"]["isError"] is True

    # A8: MCP rwiki_flow validates has_header strictly as boolean
    bad_hdr = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 12, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "plot", "has_header": "yes"}},
    })
    assert "error" not in bad_hdr
    assert bad_hdr["result"]["isError"] is True


def test_codex_round3_c1_to_c13_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 3 finding (C1-C13)."""
    import os
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)

    # --- C1: Missing extracted/captions.json MUST block build_plan & route next -> parse ---
    trace_paper(config, paper_id="2026-c1", query="C1 Paper", offline=True)
    pdf1 = _make_pdf(tmp_path / "c1.pdf", with_figures=True)
    fetch_paper(config, "2026-c1", pdf_path=pdf1, clone_repo=False)
    parse_paper_pdf(config, "2026-c1", render_pages=False)
    pdir1 = config.sources_root / "papers" / "2026-c1"
    (pdir1 / "extracted" / "captions.json").unlink()
    with pytest.raises(WikiError, match="解析产物不完整"):
        build_plan(config, "2026-c1")
    nxt_c1 = paper_next(config, "2026-c1")
    assert nxt_c1["stage"] == "parse"
    assert nxt_c1["next_action"]["argv"][2] == "parse"

    # --- C9: After --force-reinit, paper_next MUST route directly to fetch (Stage 2), NOT plan! ---
    parse_paper_pdf(config, "2026-c1", render_pages=False)
    build_plan(config, "2026-c1")
    trace_paper(config, paper_id="2026-c1", query="C1 Reset", offline=True, force_reinit=True)
    nxt_reinit = paper_next(config, "2026-c1")
    assert nxt_reinit["stage"] == "fetch"
    assert nxt_reinit["next_action"]["argv"][2] == "fetch"
    with pytest.raises(WikiError, match="fetch"):
        build_plan(config, "2026-c1")

    # --- C2 + C3 + C11: Real PDF/SVG parsing, base R plot() detection, stable source-qualified supp IDs, strict list language ---
    trace_paper(config, paper_id="2026-c23", query="C23 Paper", offline=True)
    pdf23 = _make_pdf(tmp_path / "c23.pdf", with_figures=True)
    supp_z = tmp_path / "z.txt"
    supp_z.write_text("Figure 1: Z supplementary single-cell pathway plot.\n", encoding="utf-8")
    fetch_paper(config, "2026-c23", pdf_path=pdf23, supp_paths=[supp_z], clone_repo=False)
    parse_paper_pdf(config, "2026-c23", render_pages=False)
    build_plan(config, "2026-c23", include_supp=True)
    approve_gate(config, "2026-c23", gate="plan", by="author")

    pdir23 = config.sources_root / "papers" / "2026-c23"
    # C11: List-form runtime.json with misspelled language="Pyhton" MUST raise WikiError!
    (pdir23 / "src" / "runtime.json").write_text(
        json.dumps({"language": "Pyhton", "required_packages": ["pandas"]}), encoding="utf-8"
    )
    with pytest.raises(WikiError, match="合法 language"):
        deps_check(config, "2026-c23", record=False)
    (pdir23 / "src" / "runtime.json").unlink()

    # C2: Fake PDF stub and malformed SVG stub MUST be rejected by review-figure!
    sbs = pdir23 / "review" / "sbs.png"
    out_png = pdir23 / "runs" / "ok.png"
    fake_pdf = pdir23 / "runs" / "fake.pdf"
    fake_svg = pdir23 / "runs" / "fake.svg"
    real_svg = pdir23 / "runs" / "real.svg"
    scr = pdir23 / "src" / "figures" / "fig01.R"
    sbs.write_bytes(PNG_REAL_A)
    out_png.write_bytes(PNG_REAL_A)
    fake_pdf.write_bytes(b"%PDF-1.4\nnot actually a pdf\n%%EOF\n")
    fake_svg.write_text("<svg broken not xml", encoding="utf-8")
    real_svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>', encoding="utf-8")
    scr.write_text("# fig01\n", encoding="utf-8")

    with pytest.raises(WikiError, match="PDF"):
        review_figure(
            config, "2026-c23", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/fake.pdf"], scripts=["src/figures/fig01.R"],
        )
    with pytest.raises(WikiError, match="SVG"):
        review_figure(
            config, "2026-c23", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/fake.svg"], scripts=["src/figures/fig01.R"],
        )

    # Valid SVG & valid PDF pass!
    review_figure(
        config, "2026-c23", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/real.svg"], scripts=["src/figures/fig01.R"],
    )

    # C3: Pass z.txt's supplementary figure, then insert earlier-sorted a.txt -> z.txt PASS stays on z.txt, a.txt is pending!
    targets_before = paper_next(config, "2026-c23")["gates"]["visual"]["target_figures"]
    z_fid = next(fid for fid in targets_before if "z-txt" in fid)
    review_figure(
        config, "2026-c23", fig_id=z_fid,
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/ok.png"], scripts=["src/figures/fig01.R"],
    )
    supp_a = tmp_path / "a.txt"
    supp_a.write_text("Figure 1: A supplementary completely different heatmap.\n", encoding="utf-8")
    fetch_paper(config, "2026-c23", supp_paths=[supp_a], clone_repo=False)
    parse_paper_pdf(config, "2026-c23", render_pages=False)
    build_plan(config, "2026-c23", include_supp=True)
    approve_gate(config, "2026-c23", gate="plan", by="author")
    g3_after = paper_next(config, "2026-c23")["gates"]["visual"]
    a_fid = next(fid for fid in g3_after["target_figures"] if "a-txt" in fid)
    assert g3_after["per_figure"][z_fid]["status"] == "passed"
    assert g3_after["per_figure"][a_fid]["status"] == "pending"

    # C2: Base R plotting script in src/ root (not named plot/fig) MUST be detected as unreviewed!
    for fid in g3_after["target_figures"]:
        if not g3_after["per_figure"][fid]["passed"]:
            review_figure(
                config, "2026-c23", fig_id=fid,
                dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
                side_by_side="review/sbs.png", outputs=["runs/ok.png"], scripts=["src/figures/fig01.R"],
            )
    assert paper_next(config, "2026-c23")["gates"]["visual"]["passed"] is True
    base_r = pdir23 / "src" / "03_summary.R"
    base_r.write_text("png('out.png')\nplot(1:10)\ndev.off()\n", encoding="utf-8")
    assert paper_next(config, "2026-c23")["gates"]["visual"]["passed"] is False
    base_r.unlink()

    # --- C4 + C5 + C6 + C7 + C13 ---
    trace_paper(config, paper_id="2026-c47", query="C47 Paper", offline=True)
    pdf47 = _make_pdf(tmp_path / "c47.pdf", with_figures=True)
    fetch_paper(config, "2026-c47", pdf_path=pdf47, clone_repo=False)
    parse_paper_pdf(config, "2026-c47", render_pages=False)
    build_plan(config, "2026-c47", include_supp=False)
    approve_gate(config, "2026-c47", gate="plan", by="author")
    pdir47 = config.sources_root / "papers" / "2026-c47"
    (pdir47 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir47 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir47 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-c47", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    # C13: Root directory `/reports` and Windows drive-root with space `\Private Folder\report.csv` MUST be flagged!
    (pdir47 / "src" / "01_dir.py").write_text("from pathlib import Path\np = Path('/reports')\n", encoding="utf-8")
    (pdir47 / "src" / "02_winsp.py").write_text("p = r'\\Private Folder\\report.csv'\n", encoding="utf-8")
    rep13 = check_publish_readiness(config, "2026-c47", workflow_id="paper-c47-wf", title="C47测试流程")
    assert rep13["ok"] is False
    assert any("01_dir.py" in e for e in rep13["errors"])
    assert any("02_winsp.py" in e for e in rep13["errors"])
    (pdir47 / "src" / "01_dir.py").unlink()
    (pdir47 / "src" / "02_winsp.py").unlink()

    # C5: Pre-existing code/preexisting.py MUST survive --no-sync-code save() failure!
    wf_dir = config.wiki_root / "methods" / "paper-c47-wf"
    (wf_dir / "code").mkdir(parents=True, exist_ok=True)
    (wf_dir / "code" / "preexisting.py").write_text("# must survive\n", encoding="utf-8")
    real_save = paper_mod.save
    monkeypatch.setattr(paper_mod, "save", lambda *a, **kw: (_ for _ in ()).throw(WikiError("no-sync save boom")))
    with pytest.raises(WikiError, match="no-sync save boom"):
        publish_paper_workflow(
            config, "2026-c47", workflow_id="paper-c47-wf", title="C47测试流程",
            derived_methods=["differential-expression"], sync_code=False,
        )
    assert (wf_dir / "code" / "preexisting.py").read_text(encoding="utf-8") == "# must survive\n"
    monkeypatch.setattr(paper_mod, "save", real_save)

    # C6: Successful publish replacing preexisting code MUST NEVER commit `.backup-sync-*` into Git!
    wid47 = publish_paper_workflow(
        config, "2026-c47", workflow_id="paper-c47-wf", title="C47测试流程",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert wid47 == "paper-c47-wf"
    ls_tree = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD"],
        text=True, encoding="utf-8",
    )
    assert ".backup-sync-" not in ls_tree
    assert ".stage-sync-" not in ls_tree
    assert not list(wf_dir.glob(".backup-sync-*"))

    # C4: --no-sync-code publish STILL writes workflow-publish-receipt.json and blocks mark-ready without panel-manifest!
    trace_paper(config, paper_id="2026-nosync", query="NoSync Paper", offline=True)
    fetch_paper(config, "2026-nosync", pdf_path=pdf47, clone_repo=False)
    parse_paper_pdf(config, "2026-nosync", render_pages=False)
    build_plan(config, "2026-nosync", include_supp=False)
    approve_gate(config, "2026-nosync", gate="plan", by="author")
    pdir_ns = config.sources_root / "papers" / "2026-nosync"
    (pdir_ns / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir_ns / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir_ns / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-nosync", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    # C7: Simulate crash after Wiki save, tamper page BODY while preserving frontmatter -> reconciliation MUST reject!
    real_sp = paper_mod._save_paper
    def fail_pub_final(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash c7")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_pub_final)
    with pytest.raises(WikiError, match="post-save crash c7"):
        publish_paper_workflow(
            config, "2026-nosync", workflow_id="paper-nosync-wf", title="NoSync流程",
            derived_methods=["differential-expression"], sync_code=False,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)

    ns_page = config.wiki_root / "methods" / "paper-nosync-wf.md"
    orig_page_bytes = ns_page.read_bytes()
    pmeta, pbody = read_page(ns_page)
    write_page(ns_page, pmeta, pbody.replace("各阶段分析中间表与复刻图表产物。", "被篡改的正文！"))
    rep_body_tamper = check_publish_readiness(
        config, "2026-nosync", workflow_id="paper-nosync-wf", title="NoSync流程",
        derived_methods=["differential-expression"], sync_code=False,
    )
    assert rep_body_tamper["reconcilable_recovery"] is False

    # Restore exact page -> reconciles, AND mark-ready MUST still be blocked without panel-manifest!
    ns_page.write_bytes(orig_page_bytes)
    assert publish_paper_workflow(
        config, "2026-nosync", workflow_id="paper-nosync-wf", title="NoSync流程",
        derived_methods=["differential-expression"], sync_code=False,
    ) == "paper-nosync-wf"
    assert (config.wiki_root / "methods" / "paper-nosync-wf" / "verification" / "workflow-publish-receipt.json").is_file()
    with pytest.raises(WikiError, match="panel-manifest.yaml"):
        mark_ready(config, "paper-nosync-wf")

    # --- C8: review/ directory junction MUST be rejected BEFORE touching external file (zero mtime change!) ---
    if os.name == "nt":
        trace_paper(config, paper_id="2026-c8", query="C8 Paper", offline=True)
        fetch_paper(config, "2026-c8", pdf_path=pdf47, clone_repo=False)
        parse_paper_pdf(config, "2026-c8", render_pages=False)
        build_plan(config, "2026-c8", include_supp=False)
        pdir8 = config.sources_root / "papers" / "2026-c8"
        outside = tmp_path / "outside_review"
        outside.mkdir()
        ext_rule = outside / "revision_rules_round1.md"
        ext_rule.write_text("# external file\n", encoding="utf-8")
        old_mtime = ext_rule.stat().st_mtime_ns
        (pdir8 / "review").rmdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(pdir8 / "review"), str(outside)], check=True, capture_output=True)
        with pytest.raises(WikiError, match="符号链接|目录联接|越界"):
            review_figure(
                config, "2026-c8", fig_id="fig01",
                dims={"d1": "fail", "d2": "pass", "d3": "pass", "d4": "pass", "d5": "pass", "d6": "pass"},
                by="coord", round_num=1, note="junction test",
            )
        assert ext_rule.stat().st_mtime_ns == old_mtime
        assert ext_rule.read_text(encoding="utf-8") == "# external file\n"

    # --- C10 & C12: Embedded path in confirmed header + trailing garbage after closing quote ---
    proj_c = tmp_path / "proj_c10_c12"
    proj_c.mkdir()
    emb_csv = proj_c / "embedded_path_hdr.csv"
    emb_csv.write_text("gene,Sample output /opt/project,mg/mL\nTP53,1.2,5.0\n", encoding="utf-8")
    emb_info = sniff_table_safe(emb_csv, project_root=proj_c, has_header=True)
    assert "/opt/project" not in json.dumps(emb_info, ensure_ascii=False)
    col_by_idx = emb_info["columns"]
    assert col_by_idx[0]["name"] == "gene" and col_by_idx[0]["bindable"] is True
    assert col_by_idx[1]["name"] == "col_2" and col_by_idx[1]["bindable"] is False
    assert col_by_idx[2]["name"] == "mg/mL" and col_by_idx[2]["bindable"] is True

    bad_q = proj_c / "bad_quote.csv"
    bad_q.write_text('gene,val\n"x"garbage,1\n', encoding="utf-8")
    with pytest.raises(WikiError, match="引号闭合后"):
        sniff_table_safe(bad_q, project_root=proj_c, has_header=True)


def test_codex_round4_d1_to_d8_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 4 finding (D1-D8)."""
    import builtins
    import shutil
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)

    # --- D1: Replacing PDF graphics while keeping IDENTICAL figure captions MUST invalidate Gate 3 PASS! ---
    trace_paper(config, paper_id="2026-d1", query="D1 Paper", offline=True)
    pdf_a = _make_pdf(tmp_path / "d1_a.pdf", with_figures=True)
    # Create PDF B with IDENTICAL text/captions, plus a drawn red rectangle changing the visual graphic!
    pdf_b = tmp_path / "d1_b.pdf"
    doc_b = pymupdf.open(str(pdf_a))
    doc_b[0].draw_rect(pymupdf.Rect(300, 300, 420, 420), color=(1, 0, 0), fill=(1, 0, 0))
    doc_b.save(str(pdf_b))
    doc_b.close()

    fetch_paper(config, "2026-d1", pdf_path=pdf_a, clone_repo=False)
    parse_paper_pdf(config, "2026-d1", render_pages=False)
    build_plan(config, "2026-d1", include_supp=False)
    approve_gate(config, "2026-d1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-d1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-d1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert paper_next(config, "2026-d1")["gates"]["visual"]["passed"] is True

    # Import new PDF with identical caption text but different graphic -> Gate 3 MUST become stale!
    fetch_paper(config, "2026-d1", pdf_path=pdf_b, clone_repo=False)
    parse_paper_pdf(config, "2026-d1", render_pages=False)
    build_plan(config, "2026-d1", include_supp=False)
    approve_gate(config, "2026-d1", gate="plan", by="author")
    g3_d1 = paper_next(config, "2026-d1")["gates"]["visual"]
    assert g3_d1["passed"] is False
    assert g3_d1["per_figure"]["fig01"]["status"] == "stale"

    # --- D6: Missing PyMuPDF MUST fail closed (never fall back to substring markers!) ---
    fake_pdf = pdir1 / "runs" / "marker_only.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n/Type /Page\nendobj\n%%EOF\n")
    real_import = builtins.__import__
    def block_pymupdf(name, *args, **kwargs):
        if name == "pymupdf":
            raise ImportError("simulated missing pymupdf")
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", block_pymupdf)
    with pytest.raises(WikiError, match="PyMuPDF|pymupdf"):
        pw._validate_pdf_file(fake_pdf, "output (runs/marker_only.pdf)")
    monkeypatch.setattr(builtins, "__import__", real_import)

    # --- D2: Conflicting panel entry (figure: Figure 2 + figure_slug: fig01 + panel_key: fig01/A) MUST be rejected! ---
    trace_paper(config, paper_id="2026-d2", query="D2 Paper", offline=True)
    doc_two = pymupdf.open()
    pg = doc_two.new_page()
    pg.insert_text(
        (50, 50),
        "Two-fig paper\n\nMethods\n\nSingle-cell RNA-seq Seurat UMAP analysis.\n\n"
        "Figure 1: Single-cell UMAP clustering.\n"
        "Figure 2: Differential expression volcano plot.\n",
        fontsize=9,
    )
    pdf_two = tmp_path / "two_figs.pdf"
    doc_two.save(str(pdf_two))
    doc_two.close()
    fetch_paper(config, "2026-d2", pdf_path=pdf_two, clone_repo=False)
    parse_paper_pdf(config, "2026-d2", render_pages=False)
    build_plan(config, "2026-d2", include_supp=False)
    approve_gate(config, "2026-d2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-d2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    for fid in ("fig01", "fig02"):
        review_figure(
            config, "2026-d2", fig_id=fid,
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
        )
    publish_paper_workflow(
        config, "2026-d2", workflow_id="paper-d2-wf", title="双图冲突面板测试流程",
        derived_methods=["differential-expression"], sync_code=True,
    )
    wf2_dir = config.wiki_root / "methods" / "paper-d2-wf"
    scr_sha = pw.sha256_bytes_strict(wf2_dir / "code" / "figures" / "fig01.R")
    (wf2_dir / "panel-manifest.yaml").write_text(
        "schema_version: 2\n"
        "panels:\n"
        "  - panel_key: fig01/A\n"
        "    figure: Figure 2\n"
        "    panel: A\n"
        "    figure_slug: fig01\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n",
        encoding="utf-8",
    )
    (wf2_dir / "panel-receipts.json").write_text(
        json.dumps({"panels": {"fig01/A": {"state": "passed", "script_sha256": scr_sha}}}),
        encoding="utf-8",
    )
    pre2 = pw.workflow_pre_ready_errors(config, "paper-d2-wf", include_global_lint=False)
    assert pre2["ok"] is False
    assert any("冲突" in e for e in pre2["panel_manifest_errors"])
    assert any("fig02" in e for e in pre2["panel_manifest_errors"])

    # --- D3: Rollback PermissionError MUST preserve tx_root backup on disk & record preserved_backup_dir! ---
    trace_paper(config, paper_id="2026-d3", query="D3 Paper", offline=True)
    fetch_paper(config, "2026-d3", pdf_path=pdf_a, clone_repo=False)
    parse_paper_pdf(config, "2026-d3", render_pages=False)
    build_plan(config, "2026-d3", include_supp=False)
    approve_gate(config, "2026-d3", gate="plan", by="author")
    pdir3 = config.sources_root / "papers" / "2026-d3"
    (pdir3 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir3 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir3 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-d3", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    wf3_dir = config.wiki_root / "methods" / "paper-d3-wf"
    (wf3_dir / "code").mkdir(parents=True)
    (wf3_dir / "code" / "precious.py").write_text("# precious old code\n", encoding="utf-8")

    real_save = paper_mod.save
    real_move = shutil.move
    def fail_save(*a, **kw):
        raise WikiError("save boom d3")
    def fail_restore_move(src, dst, *a, **kw):
        if ".publish-tx-" in str(src) and "backup" in str(src):
            raise PermissionError("simulated Windows sharing violation")
        return real_move(src, dst, *a, **kw)
    monkeypatch.setattr(paper_mod, "save", fail_save)
    monkeypatch.setattr(shutil, "move", fail_restore_move)
    with pytest.raises(WikiError, match="save boom d3"):
        publish_paper_workflow(
            config, "2026-d3", workflow_id="paper-d3-wf", title="D3备份保留测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "save", real_save)
    monkeypatch.setattr(shutil, "move", real_move)
    _, meta3 = _load_paper(config, "2026-d3")
    rec3 = meta3["workflow"]["publish_recovery"]
    assert rec3.get("rollback_incomplete") is True
    preserved = pdir3 / rec3["preserved_backup_dir"] / "backup" / "code" / "precious.py"
    assert preserved.is_file()
    assert preserved.read_text(encoding="utf-8") == "# precious old code\n"

    # --- D4: Nested sources_root inside wiki_root MUST be rejected BEFORE any write! ---
    bad_cfg = Config(
        config.wiki_root, config.gallery_root, config.taxonomy,
        config.python_exe, config.rscript_exe, 8765,
        r_libs=config.r_libs, sources_root=config.wiki_root / "nested_sources", work_root=config.work_root,
    )
    trace_paper(bad_cfg, paper_id="2026-d4", query="D4 Paper", offline=True)
    fetch_paper(bad_cfg, "2026-d4", pdf_path=pdf_a, clone_repo=False)
    parse_paper_pdf(bad_cfg, "2026-d4", render_pages=False)
    build_plan(bad_cfg, "2026-d4", include_supp=False)
    approve_gate(bad_cfg, "2026-d4", gate="plan", by="author")
    pdir4 = bad_cfg.sources_root / "papers" / "2026-d4"
    (pdir4 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir4 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir4 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        bad_cfg, "2026-d4", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    rep_d4 = check_publish_readiness(bad_cfg, "2026-d4", workflow_id="paper-d4-wf", title="嵌套拓扑测试")
    assert rep_d4["ok"] is False
    assert any("目录拓扑" in e for e in rep_d4["errors"])
    shutil.rmtree(bad_cfg.sources_root, ignore_errors=True)

    # --- D5: Crash AFTER write_page BEFORE save() (uncommitted in Git HEAD) -> retry MUST commit into Git HEAD! ---
    trace_paper(config, paper_id="2026-d5", query="D5 Paper", offline=True)
    fetch_paper(config, "2026-d5", pdf_path=pdf_a, clone_repo=False)
    parse_paper_pdf(config, "2026-d5", render_pages=False)
    build_plan(config, "2026-d5", include_supp=False)
    approve_gate(config, "2026-d5", gate="plan", by="author")
    pdir5 = config.sources_root / "papers" / "2026-d5"
    (pdir5 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir5 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir5 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-d5", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    # Simulate real hard process kill (os._exit) right after write_page() BEFORE git commit in save()!
    class _SimKill(BaseException):
        pass
    saved_uncommitted_page: list[bytes] = []
    def kill_before_git_commit(*a, **kw):
        p = config.wiki_root / "methods" / "paper-d5-wf.md"
        saved_uncommitted_page.append(p.read_bytes())
        raise _SimKill("SIGKILL before git commit")
    monkeypatch.setattr(paper_mod, "save", kill_before_git_commit)
    with pytest.raises(_SimKill):
        publish_paper_workflow(
            config, "2026-d5", workflow_id="paper-d5-wf", title="D5未提交恢复测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "save", real_save)
    # guarded() runs in-process cleanup on BaseException; restore the exact bytes that os._exit would have left on disk!
    assert saved_uncommitted_page
    (config.wiki_root / "methods" / "paper-d5-wf.md").write_bytes(saved_uncommitted_page[0])
    # Working tree has the page, but HEAD does NOT yet!
    ls_before = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD"],
        text=True, encoding="utf-8",
    )
    assert "methods/paper-d5-wf.md" not in ls_before
    pre_d5 = check_publish_readiness(
        config, "2026-d5", workflow_id="paper-d5-wf", title="D5未提交恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert pre_d5["reconcilable_recovery"] is True
    assert pre_d5["recovery_git_committed"] is False
    # Retry completes Git commit AND verifies HEAD before recording committed!
    assert publish_paper_workflow(
        config, "2026-d5", workflow_id="paper-d5-wf", title="D5未提交恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-d5-wf"
    ls_after = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD"],
        text=True, encoding="utf-8",
    )
    assert "methods/paper-d5-wf.md" in ls_after
    assert "methods/paper-d5-wf/verification/workflow-publish-receipt.json" in ls_after

    # --- D7: Embedded Windows drive-root path WITH spaces in confirmed header MUST be redacted & non-bindable! ---
    proj_d = tmp_path / "proj_d7"
    proj_d.mkdir()
    d7_csv = proj_d / "d7.csv"
    d7_csv.write_text("gene,Input \\Private Folder\\report.csv,Ro/e\nTP53,1.2,0.8\n", encoding="utf-8")
    d7_info = sniff_table_safe(d7_csv, project_root=proj_d, has_header=True)
    assert "Private Folder" not in json.dumps(d7_info, ensure_ascii=False)
    assert d7_info["columns"][0]["name"] == "gene" and d7_info["columns"][0]["bindable"] is True
    assert d7_info["columns"][1]["name"] == "col_2" and d7_info["columns"][1]["bindable"] is False
    assert d7_info["columns"][2]["name"] == "Ro/e" and d7_info["columns"][2]["bindable"] is True

    # --- D8: Legitimate pandas regex cleaning `df["col"].str.replace("/+", "-", regex=True)` MUST NOT be flagged! ---
    (pdir5 / "src" / "01_clean.py").write_text(
        'import pandas as pd\ndef clean(df):\n    return df["col"].str.replace("/+", "-", regex=True)\n',
        encoding="utf-8",
    )
    assert paper_mod._src_hygiene_errors(pdir5) == []


def test_codex_round5_e1_to_e7_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 5 finding (E1-E7)."""
    import shutil
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "e_base.pdf", with_figures=True)

    # --- E1: Shared prefix targets (`sfig01` & `sfig01-a-txt`) — panel with figure_slug=sfig01 + panel_key=sfig01-a-txt/B MUST be rejected! ---
    trace_paper(config, paper_id="2026-e1", query="E1 Paper", offline=True)
    supp_a = tmp_path / "a.txt"
    supp_a.write_text("Figure 1: Supplementary A heatmap.\n", encoding="utf-8")
    fetch_paper(config, "2026-e1", pdf_path=pdf_base, supp_paths=[supp_a], clone_repo=False)
    parse_paper_pdf(config, "2026-e1", render_pages=False)
    build_plan(config, "2026-e1", include_supp=True)
    approve_gate(config, "2026-e1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-e1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    for fid in paper_next(config, "2026-e1")["gates"]["visual"]["target_figures"]:
        review_figure(
            config, "2026-e1", fig_id=fid,
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
        )
    publish_paper_workflow(
        config, "2026-e1", workflow_id="paper-e1-wf", title="同前缀附图冲突测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    wf1_dir = config.wiki_root / "methods" / "paper-e1-wf"
    scr_sha = pw.sha256_bytes_strict(wf1_dir / "code" / "figures" / "fig01.R")
    (wf1_dir / "panel-manifest.yaml").write_text(
        "schema_version: 2\n"
        "panels:\n"
        "  - panel_key: fig01/A\n"
        "    figure: Figure 1\n"
        "    panel: A\n"
        "    figure_slug: fig01\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n"
        "  - panel_key: sfig01/A\n"
        "    figure: Supplementary Figure 1\n"
        "    panel: A\n"
        "    figure_slug: sfig01\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n"
        "  - panel_key: sfig01-a-txt/B\n"
        "    figure: Supplementary Figure 1\n"
        "    panel: B\n"
        "    figure_slug: sfig01\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n",
        encoding="utf-8",
    )
    (wf1_dir / "panel-receipts.json").write_text(
        json.dumps({
            "panels": {
                "fig01/A": {"state": "passed", "script_sha256": scr_sha},
                "sfig01/A": {"state": "passed", "script_sha256": scr_sha},
                "sfig01-a-txt/B": {"state": "passed", "script_sha256": scr_sha},
            }
        }),
        encoding="utf-8",
    )
    pre_e1 = pw.workflow_pre_ready_errors(config, "paper-e1-wf", include_global_lint=False)
    assert pre_e1["ok"] is False
    assert any("冲突" in e for e in pre_e1["panel_manifest_errors"])

    # --- E2: Mid-write failure on workflow-publish-receipt.json MUST NOT corrupt pre-existing receipt! ---
    trace_paper(config, paper_id="2026-e2", query="E2 Paper", offline=True)
    fetch_paper(config, "2026-e2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-e2", render_pages=False)
    build_plan(config, "2026-e2", include_supp=False)
    approve_gate(config, "2026-e2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-e2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        config, "2026-e2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    wf2_rec = config.wiki_root / "methods" / "paper-e2-wf" / "verification" / "workflow-publish-receipt.json"
    wf2_rec.parent.mkdir(parents=True, exist_ok=True)
    old_rec_txt = json.dumps({"paper_id": "2026-e2", "marker": "original-receipt-intact"}) + "\n"
    wf2_rec.write_text(old_rec_txt, encoding="utf-8")

    real_replace = paper_mod._atomic_replace_file
    def fail_first_replace(src, dst):
        if Path(dst).name == "workflow-publish-receipt.json":
            raise OSError("simulated disk error during receipt replace")
        return real_replace(src, dst)
    monkeypatch.setattr(paper_mod, "_atomic_replace_file", fail_first_replace)
    with pytest.raises(OSError, match="receipt replace"):
        publish_paper_workflow(
            config, "2026-e2", workflow_id="paper-e2-wf", title="E2凭证保护测试",
            derived_methods=["differential-expression"], sync_code=False,
        )
    monkeypatch.setattr(paper_mod, "_atomic_replace_file", real_replace)
    assert wf2_rec.read_text(encoding="utf-8") == old_rec_txt

    # --- E3: Git-excluded target paths MUST be rejected (never marked committed when absent from HEAD)! ---
    excl = config.wiki_root / ".git" / "info" / "exclude"
    orig_excl = excl.read_text(encoding="utf-8") if excl.is_file() else ""
    excl.write_text(orig_excl + "\nmethods/paper-e3-wf.md\nmethods/paper-e3-wf/\n", encoding="utf-8")
    with pytest.raises(WikiError, match="Git ignore|HEAD"):
        publish_paper_workflow(
            config, "2026-e2", workflow_id="paper-e3-wf", title="E3忽略路径测试",
            derived_methods=["differential-expression"], sync_code=False,
        )
    excl.write_text(orig_excl, encoding="utf-8")

    # --- E4: Unicode filename `src/分析.py` with core.quotePath=true MUST reconcile cleanly after Git commit! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.quotePath", "true"], check=True)
    trace_paper(config, paper_id="2026-e4", query="E4 Paper", offline=True)
    fetch_paper(config, "2026-e4", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-e4", render_pages=False)
    build_plan(config, "2026-e4", include_supp=False)
    approve_gate(config, "2026-e4", gate="plan", by="author")
    pdir4 = config.sources_root / "papers" / "2026-e4"
    (pdir4 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir4 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir4 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir4 / "src" / "分析.py").write_text("print('ok')\n", encoding="utf-8")
    review_figure(
        config, "2026-e4", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    real_sp = paper_mod._save_paper
    def fail_final_e4(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash e4")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_e4)
    with pytest.raises(WikiError, match="post-save crash e4"):
        publish_paper_workflow(
            config, "2026-e4", workflow_id="paper-e4-wf", title="E4中文脚本恢复测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)
    rep_e4 = check_publish_readiness(
        config, "2026-e4", workflow_id="paper-e4-wf", title="E4中文脚本恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_e4["reconcilable_recovery"] is True
    assert rep_e4["recovery_git_committed"] is True
    assert publish_paper_workflow(
        config, "2026-e4", workflow_id="paper-e4-wf", title="E4中文脚本恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-e4-wf"

    # --- E5: Nested topology rejected BEFORE creating `.paper.lock` inside wiki_root! ---
    bad_cfg = Config(
        config.wiki_root, config.gallery_root, config.taxonomy,
        config.python_exe, config.rscript_exe, 8765,
        r_libs=config.r_libs, sources_root=config.wiki_root / "nested_e5", work_root=config.work_root,
    )
    pdir5 = bad_cfg.sources_root / "papers" / "2026-e5"
    pdir5.mkdir(parents=True, exist_ok=True)
    lock_file = pdir5 / ".paper.lock"
    assert not lock_file.exists()
    with pytest.raises(WikiError, match="目录拓扑"):
        publish_paper_workflow(bad_cfg, "2026-e5", workflow_id="paper-e5-wf", title="E5锁顺序测试")
    assert not lock_file.exists()
    shutil.rmtree(bad_cfg.sources_root, ignore_errors=True)

    # --- E6: Embedded mixed-separator Windows drive-root path in confirmed header MUST be redacted! ---
    proj_e = tmp_path / "proj_e6"
    proj_e.mkdir()
    e6_csv = proj_e / "e6.csv"
    e6_csv.write_text("gene,Input \\Private Folder/report.csv,mg/mL\nTP53,1.2,3.4\n", encoding="utf-8")
    e6_info = sniff_table_safe(e6_csv, project_root=proj_e, has_header=True)
    assert "Private Folder" not in json.dumps(e6_info, ensure_ascii=False)
    assert e6_info["columns"][1]["name"] == "col_2" and e6_info["columns"][1]["bindable"] is False
    assert e6_info["columns"][2]["name"] == "mg/mL" and e6_info["columns"][2]["bindable"] is True

    # --- E7: `Path("current").rename(r"\reports")` & tracked `p = Path("a"); p.replace(r"\reports")` MUST be caught! ---
    (pdir4 / "src" / "02_pathlib_call.py").write_text(
        'from pathlib import Path\nPath("current").rename(r"\\reports")\n', encoding="utf-8"
    )
    (pdir4 / "src" / "03_pathlib_var.py").write_text(
        'from pathlib import Path\np = Path("current")\np.replace(r"\\reports")\n', encoding="utf-8"
    )
    e7_errs = paper_mod._src_hygiene_errors(pdir4)
    assert any("02_pathlib_call.py" in e for e in e7_errs)
    assert any("03_pathlib_var.py" in e for e in e7_errs)


def test_codex_round6_f1_to_f4_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 6 finding (F1-F4)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "f_base.pdf", with_figures=True)

    # --- F1: Omitting optional `figure_slug` when `panel_key: sfig01-a-txt/B` & `figure: Supplementary Figure 1` MUST be rejected! ---
    trace_paper(config, paper_id="2026-f1", query="F1 Paper", offline=True)
    supp_a = tmp_path / "a.txt"
    supp_a.write_text("Figure 1: Supplementary A heatmap.\n", encoding="utf-8")
    fetch_paper(config, "2026-f1", pdf_path=pdf_base, supp_paths=[supp_a], clone_repo=False)
    parse_paper_pdf(config, "2026-f1", render_pages=False)
    build_plan(config, "2026-f1", include_supp=True)
    approve_gate(config, "2026-f1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-f1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    for fid in paper_next(config, "2026-f1")["gates"]["visual"]["target_figures"]:
        review_figure(
            config, "2026-f1", fig_id=fid,
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
        )
    publish_paper_workflow(
        config, "2026-f1", workflow_id="paper-f1-wf", title="F1省略figure_slug测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    wf1_dir = config.wiki_root / "methods" / "paper-f1-wf"
    scr_sha = pw.sha256_bytes_strict(wf1_dir / "code" / "figures" / "fig01.R")
    (wf1_dir / "panel-manifest.yaml").write_text(
        "schema_version: 2\n"
        "panels:\n"
        "  - panel_key: fig01/A\n"
        "    figure: Figure 1\n"
        "    panel: A\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n"
        "  - panel_key: sfig01/A\n"
        "    figure: Supplementary Figure 1\n"
        "    panel: A\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n"
        "  - panel_key: sfig01-a-txt/B\n"
        "    figure: Supplementary Figure 1\n"
        "    panel: B\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    script_path: code/figures/fig01.R\n",
        encoding="utf-8",
    )
    (wf1_dir / "panel-receipts.json").write_text(
        json.dumps({
            "panels": {
                "fig01/A": {"state": "passed", "script_sha256": scr_sha},
                "sfig01/A": {"state": "passed", "script_sha256": scr_sha},
                "sfig01-a-txt/B": {"state": "passed", "script_sha256": scr_sha},
            }
        }),
        encoding="utf-8",
    )
    pre_f1 = pw.workflow_pre_ready_errors(config, "paper-f1-wf", include_global_lint=False)
    assert pre_f1["ok"] is False
    assert any("figure_slug" in e for e in pre_f1["panel_manifest_errors"])

    # --- F2: Ignoring ONLY a single archived code script (`methods/<id>/code/01_analysis.py`) MUST be caught in pre-check! ---
    trace_paper(config, paper_id="2026-f2", query="F2 Paper", offline=True)
    fetch_paper(config, "2026-f2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-f2", render_pages=False)
    build_plan(config, "2026-f2", include_supp=False)
    approve_gate(config, "2026-f2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-f2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "01_analysis.py").write_text("x = 1\n", encoding="utf-8")
    review_figure(
        config, "2026-f2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    excl = config.wiki_root / ".git" / "info" / "exclude"
    orig_excl = excl.read_text(encoding="utf-8") if excl.is_file() else ""
    excl.write_text(orig_excl + "\nmethods/paper-f2-wf/code/01_analysis.py\n", encoding="utf-8")
    rep_f2 = check_publish_readiness(
        config, "2026-f2", workflow_id="paper-f2-wf", title="F2单脚本忽略测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_f2["ok"] is False
    assert any("01_analysis.py" in e for e in rep_f2["errors"])
    excl.write_text(orig_excl, encoding="utf-8")

    # --- F3: Process crash right before receipt replace leaves ZERO .tmp in verification/ AND retries commit zero .tmp! ---
    class _SimExit(BaseException):
        pass
    real_replace = paper_mod._atomic_replace_file
    def kill_before_receipt_replace(src, dst):
        if Path(dst).name == "workflow-publish-receipt.json":
            raise _SimExit("simulated os._exit(73) before receipt replace")
        return real_replace(src, dst)
    monkeypatch.setattr(paper_mod, "_atomic_replace_file", kill_before_receipt_replace)
    with pytest.raises(_SimExit):
        publish_paper_workflow(
            config, "2026-f2", workflow_id="paper-f2-wf", title="F3临时凭证清理测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_atomic_replace_file", real_replace)
    vdir2 = config.wiki_root / "methods" / "paper-f2-wf" / "verification"
    assert not list(vdir2.glob(".workflow-publish-receipt*.tmp"))
    # Even if a cross-drive crash left an orphan .tmp behind, retry sweeps it before Git commit!
    (vdir2 / ".workflow-publish-receipt.orphan.tmp").write_text("stale", encoding="utf-8")
    assert publish_paper_workflow(
        config, "2026-f2", workflow_id="paper-f2-wf", title="F3临时凭证清理测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-f2-wf"
    ls_f3 = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD"],
        text=True, encoding="utf-8",
    )
    assert ".workflow-publish-receipt." not in ls_f3

    # --- F4: Cross-function same-name variable (`value = Path("local")` vs `def clean(value): value.replace("/+", "")`) MUST NOT false-flag! ---
    (pdir2 / "src" / "02_scoped.py").write_text(
        'from pathlib import Path\n'
        'def file_lookup():\n'
        '    value = Path("local")\n'
        '    return value\n'
        'def clean(value):\n'
        '    return value.replace("/+", "")\n',
        encoding="utf-8",
    )
    assert paper_mod._src_hygiene_errors(pdir2) == []
    # Meanwhile real Path instance in its own scope IS still caught!
    (pdir2 / "src" / "03_scoped_real.py").write_text(
        'from pathlib import Path\n'
        'def bad_move():\n'
        '    value = Path("local")\n'
        '    value.replace(r"\\reports")\n',
        encoding="utf-8",
    )
    f4_errs = paper_mod._src_hygiene_errors(pdir2)
    assert any("03_scoped_real.py" in e for e in f4_errs)
    assert not any("02_scoped.py" in e for e in f4_errs)


def test_codex_round7_g1_to_g3_regressions(tmp_path: Path):
    """Explicit regression coverage for every Codex Round 7 finding (G1-G3)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "g_base.pdf", with_figures=True)

    trace_paper(config, paper_id="2026-g1", query="G1 Paper", offline=True)
    fetch_paper(config, "2026-g1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-g1", render_pages=False)
    build_plan(config, "2026-g1", include_supp=False)
    approve_gate(config, "2026-g1", gate="plan", by="author")
    pdir = config.sources_root / "papers" / "2026-g1"
    (pdir / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir / "src" / "01_analysis.py").write_text("NEW_VERSION = 2\n", encoding="utf-8")
    review_figure(
        config, "2026-g1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    # --- G1: Tracked old code/01_analysis.py with `git update-index --skip-worktree` MUST be rejected BEFORE save! ---
    wf_code = config.wiki_root / "methods" / "paper-g1-wf" / "code" / "01_analysis.py"
    wf_code.parent.mkdir(parents=True, exist_ok=True)
    wf_code.write_text("OLD_VERSION = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", "methods/paper-g1-wf/code/01_analysis.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "precommit old code"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "update-index", "--skip-worktree", "methods/paper-g1-wf/code/01_analysis.py"],
        check=True,
    )
    rep_g1 = check_publish_readiness(
        config, "2026-g1", workflow_id="paper-g1-wf", title="G1跳过工作树测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_g1["ok"] is False
    assert any("skip-worktree" in e for e in rep_g1["errors"])
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "update-index", "--no-skip-worktree", "methods/paper-g1-wf/code/01_analysis.py"],
        check=True,
    )

    # --- G2: Locked orphan `.workflow-publish-receipt.fixture.tmp` MUST fail closed BEFORE save() commits it to HEAD! ---
    vdir_g2 = config.wiki_root / "methods" / "paper-g2-wf" / "verification"
    vdir_g2.mkdir(parents=True, exist_ok=True)
    locked_tmp = vdir_g2 / ".workflow-publish-receipt.fixture.tmp"
    locked_tmp.write_text("orphan locked", encoding="utf-8")
    with locked_tmp.open("rb") as _held_handle:
        with pytest.raises(WikiError, match="无法清理残留事务临时文件"):
            publish_paper_workflow(
                config, "2026-g1", workflow_id="paper-g2-wf", title="G2占用临时凭证测试",
                derived_methods=["differential-expression"], sync_code=False,
            )
    ls_g2 = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD"],
        text=True, encoding="utf-8",
    )
    assert ".workflow-publish-receipt.fixture.tmp" not in ls_g2
    locked_tmp.unlink()

    # --- G3: Comprehension scope shadows module Path AND call-time deferred module Path IS caught! ---
    (pdir / "src" / "02_comp_ok.py").write_text(
        'from pathlib import Path\n'
        'value = Path("local")\n'
        'def clean_list(labels):\n'
        '    return [value.replace("/+", "") for value in labels]\n',
        encoding="utf-8",
    )
    assert paper_mod._src_hygiene_errors(pdir) == []

    (pdir / "src" / "03_deferred_global.py").write_text(
        'from pathlib import Path\n'
        'def move():\n'
        '    target.rename(r"\\reports")\n'
        'target = Path("local")\n'
        'move()\n',
        encoding="utf-8",
    )
    g3_errs = paper_mod._src_hygiene_errors(pdir)
    assert any("03_deferred_global.py" in e for e in g3_errs)
    assert not any("02_comp_ok.py" in e for e in g3_errs)


def test_codex_round8_h1_to_h3_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 8 finding (H1-H3)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "h_base.pdf", with_figures=True)

    # --- H1: CRLF source + Git `text eol=lf` + `git restore --worktree` -> LF working tree MUST still reconcile! ---
    (config.wiki_root / ".gitattributes").write_text("*.py text eol=lf\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "add gitattributes"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-h1", query="H1 Paper", offline=True)
    fetch_paper(config, "2026-h1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-h1", render_pages=False)
    build_plan(config, "2026-h1", include_supp=False)
    approve_gate(config, "2026-h1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-h1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_crlf.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    review_figure(
        config, "2026-h1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    real_sp = paper_mod._save_paper
    def fail_final_h1(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash h1")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_h1)
    with pytest.raises(WikiError, match="post-save crash h1"):
        publish_paper_workflow(
            config, "2026-h1", workflow_id="paper-h1-wf", title="H1换行规范化恢复测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)

    # Restore working-tree script from Git HEAD (now LF instead of original CRLF!)
    arch_py = config.wiki_root / "methods" / "paper-h1-wf" / "code" / "01_crlf.py"
    arch_py.unlink()
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "restore", "--worktree", "methods/paper-h1-wf/code/01_crlf.py"],
        check=True,
    )
    assert b"\r\n" not in arch_py.read_bytes()
    rep_h1 = check_publish_readiness(
        config, "2026-h1", workflow_id="paper-h1-wf", title="H1换行规范化恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_h1["reconcilable_recovery"] is True
    assert rep_h1["recovery_git_committed"] is True
    assert publish_paper_workflow(
        config, "2026-h1", workflow_id="paper-h1-wf", title="H1换行规范化恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-h1-wf"

    # --- H2: Wiki subdirectory with leading space (` wiki`) MUST preserve leading space in Git blob check! ---
    outer_repo = tmp_path / "outer_space_repo"
    outer_repo.mkdir()
    subprocess.run(["git", "-C", str(outer_repo), "init", "-q"], check=True)
    spaced_wiki = outer_repo / " wiki"
    spaced_wiki.mkdir()
    spaced_cfg = Config(
        spaced_wiki, config.gallery_root, config.taxonomy,
        config.python_exe, config.rscript_exe, 8765,
        r_libs=config.r_libs, sources_root=tmp_path / "spaced_sources", work_root=tmp_path / "spaced_work",
    )
    init(spaced_cfg)
    save(spaced_cfg, "init spaced wiki")
    trace_paper(spaced_cfg, paper_id="2026-h2", query="H2 Paper", offline=True)
    fetch_paper(spaced_cfg, "2026-h2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(spaced_cfg, "2026-h2", render_pages=False)
    build_plan(spaced_cfg, "2026-h2", include_supp=False)
    approve_gate(spaced_cfg, "2026-h2", gate="plan", by="author")
    pdir2 = spaced_cfg.sources_root / "papers" / "2026-h2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    review_figure(
        spaced_cfg, "2026-h2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        spaced_cfg, "2026-h2", workflow_id="paper-h2-wf", title="H2前导空格目录测试",
        sync_code=True,
    ) == "paper-h2-wf"
    assert paper_next(spaced_cfg, "2026-h2")["publish_recovery"]["status"] == "committed"

    # --- H3: Call-time bindings — rebinding AFTER call MUST NOT cause false-negative OR false-positive! ---
    (pdir1 / "src" / "02_rebind_leak.py").write_text(
        'from pathlib import Path\n'
        'target = Path("local")\n'
        'def move():\n'
        '    target.rename(r"\\reports")\n'
        'move()\n'
        'target = None\n',
        encoding="utf-8",
    )
    (pdir1 / "src" / "03_rebind_clean.py").write_text(
        'from pathlib import Path\n'
        'value = "/+"\n'
        'def clean():\n'
        '    return value.replace("/+", "")\n'
        'clean()\n'
        'value = Path("local")\n',
        encoding="utf-8",
    )
    h3_errs = paper_mod._src_hygiene_errors(pdir1)
    assert any("02_rebind_leak.py" in e for e in h3_errs)
    assert not any("03_rebind_clean.py" in e for e in h3_errs)


def test_codex_round9_i1_to_i3_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 9 finding (I1-I3)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "i_base.pdf", with_figures=True)

    # --- I1: Under `-text`, independent CRLF->LF rewrite & commit MUST BE REJECTED during recovery! ---
    (config.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "set -text"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-i1", query="I1 Paper", offline=True)
    fetch_paper(config, "2026-i1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-i1", render_pages=False)
    build_plan(config, "2026-i1", include_supp=False)
    approve_gate(config, "2026-i1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-i1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_bin_crlf.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    review_figure(
        config, "2026-i1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    real_sp = paper_mod._save_paper
    def fail_final_i1(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash i1")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_i1)
    with pytest.raises(WikiError, match="post-save crash i1"):
        publish_paper_workflow(
            config, "2026-i1", workflow_id="paper-i1-wf", title="I1字节保全测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)

    # Independently rewrite archived script to LF and commit it -> recovery MUST REJECT (not treat as Git normalization!)
    arch_i1 = config.wiki_root / "methods" / "paper-i1-wf" / "code" / "01_bin_crlf.py"
    arch_i1.write_bytes(b"a = 1\nb = 2\n")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", "methods/paper-i1-wf/code/01_bin_crlf.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "tamper crlf to lf"],
        check=True, capture_output=True,
    )
    rep_i1 = check_publish_readiness(
        config, "2026-i1", workflow_id="paper-i1-wf", title="I1字节保全测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_i1["reconcilable_recovery"] is False
    assert rep_i1["ok"] is False

    # --- I2: Deep 300-level flat call chain `f0 -> ... -> f300` MUST NOT hit RecursionError AND still detects terminal path! ---
    chain_clean = "\n".join(
        [f"def f{i}():\n    return f{i + 1}()" for i in range(300)]
        + ["def f300():\n    return 1", "f0()"]
    )
    (pdir1 / "src" / "02_chain_clean.py").write_text(chain_clean + "\n", encoding="utf-8")
    assert paper_mod._src_hygiene_errors(pdir1) == []

    chain_bad = "\n".join(
        ["from pathlib import Path", 'p = Path("local")']
        + [f"def f{i}():\n    return f{i + 1}()" for i in range(300)]
        + ['def f300():\n    p.rename(r"\\reports")', "f0()"]
    )
    (pdir1 / "src" / "03_chain_bad.py").write_text(chain_bad + "\n", encoding="utf-8")
    i2_errs = paper_mod._src_hygiene_errors(pdir1)
    assert any("03_chain_bad.py" in e for e in i2_errs)
    assert not any("02_chain_clean.py" in e for e in i2_errs)
    (pdir1 / "src" / "03_chain_bad.py").unlink()

    # --- I3: Caller parameter `wrapper(base)` MUST NOT shadow callee `move()`'s lexical module `base = Path(...)` (and inverse)! ---
    (pdir1 / "src" / "04_lex_leak.py").write_text(
        'from pathlib import Path\n'
        'base = Path("local")\n'
        'def move():\n'
        '    base.rename(r"\\reports")\n'
        'def wrapper(base):\n'
        '    move()\n'
        'wrapper("plain")\n',
        encoding="utf-8",
    )
    (pdir1 / "src" / "05_lex_clean.py").write_text(
        'from pathlib import Path\n'
        'base = "/+"\n'
        'def clean():\n'
        '    return base.replace("/+", "")\n'
        'def wrapper(base):\n'
        '    clean()\n'
        'wrapper(Path("local"))\n',
        encoding="utf-8",
    )
    i3_errs = paper_mod._src_hygiene_errors(pdir1)
    assert any("04_lex_leak.py" in e for e in i3_errs)
    assert not any("05_lex_clean.py" in e for e in i3_errs)


def test_codex_round10_j1_to_j3_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 10 finding (J1-J3)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "j_base.pdf", with_figures=True)

    # --- J1: LF source under `*.py text eol=crlf` + `git restore --worktree` -> CRLF worktree MUST reconcile! ---
    (config.wiki_root / ".gitattributes").write_text("*.py text eol=crlf\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "set eol=crlf"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-j1", query="J1 Paper", offline=True)
    fetch_paper(config, "2026-j1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-j1", render_pages=False)
    build_plan(config, "2026-j1", include_supp=False)
    approve_gate(config, "2026-j1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-j1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_lf_src.py").write_bytes(b"x = 1\nx += 1\n")
    review_figure(
        config, "2026-j1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    real_sp = paper_mod._save_paper
    def fail_final_j1(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash j1")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_j1)
    with pytest.raises(WikiError, match="post-save crash j1"):
        publish_paper_workflow(
            config, "2026-j1", workflow_id="paper-j1-wf", title="J1CRLF还原恢复测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)

    arch_j1 = config.wiki_root / "methods" / "paper-j1-wf" / "code" / "01_lf_src.py"
    arch_j1.unlink()
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "restore", "--worktree", "methods/paper-j1-wf/code/01_lf_src.py"],
        check=True,
    )
    assert b"\r\n" in arch_j1.read_bytes()
    rep_j1 = check_publish_readiness(
        config, "2026-j1", workflow_id="paper-j1-wf", title="J1CRLF还原恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_j1["reconcilable_recovery"] is True
    assert rep_j1["recovery_git_committed"] is True
    assert publish_paper_workflow(
        config, "2026-j1", workflow_id="paper-j1-wf", title="J1CRLF还原恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-j1-wf"

    # --- J2: Two-level wrapper call `wrapper() -> move()` MUST preserve call-site bindings (both leak & clean)! ---
    (pdir1 / "src" / "02_wrap_leak.py").write_text(
        'from pathlib import Path\n'
        'def move():\n'
        '    base.rename(r"\\reports")\n'
        'def wrapper():\n'
        '    move()\n'
        'base = Path("local")\n'
        'wrapper()\n'
        'base = None\n',
        encoding="utf-8",
    )
    (pdir1 / "src" / "03_wrap_clean.py").write_text(
        'from pathlib import Path\n'
        'def clean():\n'
        '    return base.replace("/+", "")\n'
        'def wrapper():\n'
        '    clean()\n'
        'base = "/+"\n'
        'wrapper()\n'
        'base = Path("local")\n',
        encoding="utf-8",
    )
    # --- J3: Uncalled outer function with 2- and 3-level nested callbacks MUST still be scanned! ---
    (pdir1 / "src" / "04_nested_unused.py").write_text(
        'from pathlib import Path\n'
        'def register():\n'
        '    def make_cb():\n'
        '        def plot():\n'
        '            Path("local").rename(r"\\reports")\n'
        '        return plot\n'
        '    return make_cb\n',
        encoding="utf-8",
    )
    j23_errs = paper_mod._src_hygiene_errors(pdir1)
    assert any("02_wrap_leak.py" in e for e in j23_errs)
    assert any("04_nested_unused.py" in e for e in j23_errs)
    assert not any("03_wrap_clean.py" in e for e in j23_errs)


def test_codex_round11_k1_to_k3_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 11 finding (K1-K3)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "k_base.pdf", with_figures=True)

    # --- K1: Repo-level `core.eol=crlf` + `core.autocrlf=false` + `*.py text` MUST reconcile after `git restore`! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.eol", "crlf"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py text\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "set text with core.eol=crlf"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-k1", query="K1 Paper", offline=True)
    fetch_paper(config, "2026-k1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-k1", render_pages=False)
    build_plan(config, "2026-k1", include_supp=False)
    approve_gate(config, "2026-k1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-k1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_core_eol.py").write_bytes(b"y = 1\ny += 2\n")
    review_figure(
        config, "2026-k1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    real_sp = paper_mod._save_paper
    def fail_final_k1(pd, payload, **kw):
        if payload.get("status") == "published":
            raise WikiError("post-save crash k1")
        return real_sp(pd, payload, **kw)
    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_k1)
    with pytest.raises(WikiError, match="post-save crash k1"):
        publish_paper_workflow(
            config, "2026-k1", workflow_id="paper-k1-wf", title="K1仓库级EOL恢复测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_sp)

    arch_k1 = config.wiki_root / "methods" / "paper-k1-wf" / "code" / "01_core_eol.py"
    arch_k1.unlink()
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "restore", "--worktree", "methods/paper-k1-wf/code/01_core_eol.py"],
        check=True,
    )
    assert b"\r\n" in arch_k1.read_bytes()
    rep_k1 = check_publish_readiness(
        config, "2026-k1", workflow_id="paper-k1-wf", title="K1仓库级EOL恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_k1["reconcilable_recovery"] is True
    assert rep_k1["recovery_git_committed"] is True
    assert publish_paper_workflow(
        config, "2026-k1", workflow_id="paper-k1-wf", title="K1仓库级EOL恢复测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-k1-wf"

    # --- K2: Finite recursion with nested helper `count(n)` MUST memoize cleanly (ZERO budget exhaustion!) ---
    (pdir1 / "src" / "02_countdown.py").write_text(
        "def count(n):\n"
        "    def decrement(value):\n"
        "        return value - 1\n"
        "    return 0 if n == 0 else count(decrement(n))\n"
        "assert count(6) == 0\n",
        encoding="utf-8",
    )
    assert paper_mod._src_hygiene_errors(pdir1) == []

    # --- K3: Redefining `move()` AFTER `wrapper()` call MUST NOT hide original `move()`'s Path call (and inverse)! ---
    (pdir1 / "src" / "03_redef_leak.py").write_text(
        'from pathlib import Path\n'
        'def move():\n'
        '    base.rename(r"\\reports")\n'
        'def wrapper():\n'
        '    move()\n'
        'base = Path("local")\n'
        'wrapper()\n'
        'base = None\n'
        'def move():\n'
        '    return None\n',
        encoding="utf-8",
    )
    (pdir1 / "src" / "04_redef_clean.py").write_text(
        'from pathlib import Path\n'
        'def clean():\n'
        '    return base.replace("/+", "")\n'
        'def wrapper():\n'
        '    clean()\n'
        'base = "/+"\n'
        'wrapper()\n'
        'base = Path("local")\n'
        'def clean():\n'
        '    return None\n',
        encoding="utf-8",
    )
    k3_errs = paper_mod._src_hygiene_errors(pdir1)
    assert any("03_redef_leak.py" in e for e in k3_errs)
    assert not any("04_redef_clean.py" in e for e in k3_errs)


def test_codex_round12_l1_and_l2_regressions(tmp_path: Path):
    """Explicit regression coverage for every Codex Round 12 finding (L1-L2)."""
    import ast
    import subprocess
    import tracemalloc
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "l_base.pdf", with_figures=True)

    # --- L1a: `*.py text=auto` + `core.autocrlf=false` with lone CR `b"x = 1\r\ny = 2\rz = 3\n"` MUST publish & commit cleanly! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "set text=auto"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-l1", query="L1 Paper", offline=True)
    fetch_paper(config, "2026-l1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-l1", render_pages=False)
    build_plan(config, "2026-l1", include_supp=False)
    approve_gate(config, "2026-l1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-l1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    lone_cr_bytes = b"x = 1\r\ny = 2\rz = 3\n"
    (pdir1 / "src" / "01_lone_cr.py").write_bytes(lone_cr_bytes)
    review_figure(
        config, "2026-l1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-l1", workflow_id="paper-l1-wf", title="L1孤立CR自动检测发布",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-l1-wf"
    assert paper_next(config, "2026-l1")["publish_recovery"]["status"] == "committed"

    # --- L1b: Boolean alias `core.autocrlf=yes` AND `core.autocrlf=input` + `core.eol=crlf` match Git EXACTLY! ---
    tx_probe = tmp_path / "tx_l1b"
    tx_probe.mkdir()
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "yes"], check=True)
    (config.wiki_root / ".gitattributes").unlink()
    _, blobs_yes, wt_yes = paper_mod._git_expected_file_evidence(
        config.wiki_root, "paper-l1b", {"code/a.py": b"a = 1\r\nb = 2\r\n"}, tx_root=tx_probe
    )
    import hashlib
    lf_sha = hashlib.sha256(b"a = 1\nb = 2\n").hexdigest()
    crlf_sha = hashlib.sha256(b"a = 1\r\nb = 2\r\n").hexdigest()
    assert blobs_yes["code/a.py"] == lf_sha

    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "input"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.eol", "crlf"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py text\n", encoding="utf-8")
    _, blobs_inp, wt_inp = paper_mod._git_expected_file_evidence(
        config.wiki_root, "paper-l1b", {"code/a.py": b"a = 1\nb = 2\n"}, tx_root=tx_probe
    )
    assert blobs_inp["code/a.py"] == lf_sha
    assert wt_inp["code/a.py"] == [lf_sha]
    assert crlf_sha not in wt_inp["code/a.py"]

    # --- L2: 1,200 top-level functions MUST stay strictly linear in memory (< 10 MiB peak, NOT 140+ MiB quadratic!) ---
    big_src = "\n".join(f"def f{i}():\n    return {i}" for i in range(1200)) + "\n"
    tree = ast.parse(big_src)
    tracemalloc.start()
    try:
        collector = paper_mod._ScopedPyLiteralCollector(id(tree))
        collector.analyze_module(tree)
        _cur_mem, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert collector.budget_exceeded is False
    assert peak_mem < 10 * 1024 * 1024, f"quadratic memory regression: peak={peak_mem}"


def test_codex_round13_m1_and_m2_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for every Codex Round 13 finding (M1-M2)."""
    import ast
    import subprocess
    import tracemalloc
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "m_base.pdf", with_figures=True)

    # --- M1: Index-only `.gitattributes` (worktree file removed under `--skip-worktree`) MUST still match real `git add`! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py text eol=lf\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "commit gitattributes"],
        check=True, capture_output=True,
    )
    subprocess.run(["git", "-C", str(config.wiki_root), "update-index", "--skip-worktree", ".gitattributes"], check=True)
    (config.wiki_root / ".gitattributes").unlink()

    trace_paper(config, paper_id="2026-m1", query="M1 Paper", offline=True)
    fetch_paper(config, "2026-m1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-m1", render_pages=False)
    build_plan(config, "2026-m1", include_supp=False)
    approve_gate(config, "2026-m1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-m1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_idx_attr.py").write_bytes(b"x = 1\r\n")
    review_figure(
        config, "2026-m1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-m1", workflow_id="paper-m1-wf", title="M1索引属性发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-m1-wf"
    assert paper_next(config, "2026-m1")["publish_recovery"]["status"] == "committed"

    # --- M2: 1,200 interleaved `def f_i(); f_i() x 4` MUST stay strictly sub-quadratic (< 12 MiB peak, NOT 58+ MiB)! ---
    interleaved_src = "\n".join(
        f"def f{i}():\n    return {i}\nf{i}()\nf{i}()\nf{i}()\nf{i}()"
        for i in range(1200)
    ) + "\n"
    tree = ast.parse(interleaved_src)
    tracemalloc.start()
    try:
        collector = paper_mod._ScopedPyLiteralCollector(id(tree))
        collector.analyze_module(tree)
        _cur_mem, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert collector.budget_exceeded is False
    assert peak_mem < 12 * 1024 * 1024, f"interleaved quadratic cache regression: peak={peak_mem}"


def test_codex_round14_n1_and_n2_regressions(tmp_path: Path):
    """Explicit regression coverage for every Codex Round 14 finding (N1-N2)."""
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "n_base.pdf", with_figures=True)

    # --- N1: Split-index (`sharedIndexExpire=now`) + existing staged change + duplicate blob object mtime MUST stay 100% untouched! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.splitIndex", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "splitIndex.maxPercentChange", "0"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "splitIndex.sharedIndexExpire", "now"], check=True)
    tracked = config.wiki_root / "tracked_n1.txt"
    tracked.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", "tracked_n1.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "v1"],
        check=True, capture_output=True,
    )
    tracked.write_text("v2-staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", "tracked_n1.txt"], check=True)

    git_dir = config.wiki_root / ".git"
    shared_before = sorted(p.name for p in git_dir.glob("sharedindex.*"))
    obj_mtimes_before = {str(p): p.stat().st_mtime_ns for p in (git_dir / "objects").rglob("*") if p.is_file()}

    probe_file = config.wiki_root / "methods" / "paper-n1-probe" / "code" / "dup.py"
    probe_file.parent.mkdir(parents=True, exist_ok=True)
    probe_file.write_text("v2-staged\n", encoding="utf-8")  # Exact duplicate blob content!
    tx_n1 = tmp_path / "tx_n1"
    tx_n1.mkdir()
    paper_mod._git_expected_file_evidence(
        config.wiki_root, "paper-n1-probe", {"code/dup.py": b"v2-staged\n"}, tx_root=tx_n1
    )
    shared_after = sorted(p.name for p in git_dir.glob("sharedindex.*"))
    obj_mtimes_after = {str(p): p.stat().st_mtime_ns for p in (git_dir / "objects").rglob("*") if p.is_file()}
    assert shared_after == shared_before
    assert obj_mtimes_after == obj_mtimes_before
    # Real index MUST remain fully readable with staged v2 intact!
    staged_content = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "show", ":tracked_n1.txt"], text=True, encoding="utf-8"
    )
    assert staged_content == "v2-staged\n"
    # Clean up temp probe dir & unstage tracked_n1 for N2 test
    import shutil
    shutil.rmtree(config.wiki_root / "methods" / "paper-n1-probe")
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.splitIndex", "false"], check=True)

    # --- N2: 450 valid Python scripts (~50 KB total path args > Windows 32 KB CreateProcess limit) MUST publish cleanly! ---
    trace_paper(config, paper_id="2026-n2", query="N2 Many Files Paper", offline=True)
    fetch_paper(config, "2026-n2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-n2", render_pages=False)
    build_plan(config, "2026-n2", include_supp=False)
    approve_gate(config, "2026-n2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-n2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    for idx in range(450):
        fname = f"{idx:03d}_" + ("a" * 72) + ".py"
        (pdir2 / "src" / fname).write_text("x = 1\n", encoding="utf-8")
    review_figure(
        config, "2026-n2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-n2", workflow_id="paper-n2-wf", title="N2大批量归档路径发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-n2-wf"
    assert paper_next(config, "2026-n2")["publish_recovery"]["status"] == "committed"
    ls_n2 = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "ls-tree", "-r", "--name-only", "HEAD", "--", "methods/paper-n2-wf/code"],
        text=True, encoding="utf-8",
    )
    assert len([ln for ln in ls_n2.splitlines() if ln.endswith(".py")]) == 450


def test_codex_round15_o1_to_o3_regressions(tmp_path: Path):
    """Explicit regression coverage for every Codex Round 15 finding (O1-O3)."""
    import os
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "o_base.pdf", with_figures=True)

    # --- O1: Worktree-specific `config.worktree` override (both false->true AND true->false) MUST match real commit! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "extensions.worktreeConfig", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--worktree", "core.autocrlf", "true"], check=True)
    trace_paper(config, paper_id="2026-o1", query="O1 Paper", offline=True)
    fetch_paper(config, "2026-o1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-o1", render_pages=False)
    build_plan(config, "2026-o1", include_supp=False)
    approve_gate(config, "2026-o1", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-o1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_wt.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config, "2026-o1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-o1", workflow_id="paper-o1-wf", title="O1工作树配置发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-o1-wf"
    assert paper_next(config, "2026-o1")["publish_recovery"]["status"] == "committed"

    # Reverse direction: shared true, worktree false -> preserves CRLF!
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--worktree", "core.autocrlf", "false"], check=True)
    assert publish_paper_workflow(
        config, "2026-o1", workflow_id="paper-o1b-wf", title="O1反向工作树配置测试",
        derived_methods=["differential-expression"], sync_code=True, dedup_note="反向工作树配置对比测试",
    ) == "paper-o1b-wf"
    assert paper_next(config, "2026-o1")["publish_recovery"]["status"] == "committed"

    # --- O2: Pre-existing tracked CRLF & LF files under `*.py text=auto` MUST match real Git clean behavior! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--worktree", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    o2_dir = config.wiki_root / "methods" / "paper-o2-wf" / "code"
    o2_dir.mkdir(parents=True, exist_ok=True)
    (o2_dir / "01_existing_crlf.py").write_bytes(b"x = 1\r\n")
    (o2_dir / "02_existing_lf.py").write_bytes(b"y = 1\n")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes", "methods/paper-o2-wf/code"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "pretrack crlf and lf"],
        check=True, capture_output=True,
    )
    (config.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "add", ".gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "switch to text=auto"],
        check=True, capture_output=True,
    )
    trace_paper(config, paper_id="2026-o2", query="O2 Paper", offline=True)
    fetch_paper(config, "2026-o2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-o2", render_pages=False)
    build_plan(config, "2026-o2", include_supp=False)
    approve_gate(config, "2026-o2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-o2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "01_existing_crlf.py").write_bytes(b"x = 2\r\n")
    (pdir2 / "src" / "02_existing_lf.py").write_bytes(b"y = 2\r\n")
    (pdir2 / "src" / "03_new_crlf.py").write_bytes(b"z = 2\r\n")
    review_figure(
        config, "2026-o2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-o2", workflow_id="paper-o2-wf", title="O2预跟踪文件clean一致性测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-o2-wf"
    assert paper_next(config, "2026-o2")["publish_recovery"]["status"] == "committed"

    # --- O3: Real split-index `sharedindex.*` mtime MUST remain 100% UNCHANGED across `_git_expected_file_evidence`! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.splitIndex", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "splitIndex.maxPercentChange", "0"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "update-index", "--split-index"], check=True)
    git_dir = config.wiki_root / ".git"
    shared_files = sorted(git_dir.glob("sharedindex.*"))
    assert shared_files
    old_ts = 1_700_000_000
    for sf in shared_files:
        os.utime(sf, (old_ts, old_ts))
    mtimes_before = {sf.name: sf.stat().st_mtime_ns for sf in shared_files}
    tx_o3 = tmp_path / "tx_o3"
    tx_o3.mkdir()
    paper_mod._git_expected_file_evidence(
        config.wiki_root, "paper-o2-wf", {"code/03_new_crlf.py": b"z = 2\r\n"}, tx_root=tx_o3
    )
    mtimes_after = {sf.name: sf.stat().st_mtime_ns for sf in sorted(git_dir.glob("sharedindex.*"))}
    assert mtimes_after == mtimes_before


def test_codex_round16_p1_and_p2_regressions(tmp_path: Path):
    """Explicit regression coverage for every Codex Round 16 finding (P1-P2)."""
    import os
    import subprocess
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "p_base.pdf", with_figures=True)

    # --- P1a: Relative `include.path=rules.cfg` inside `config.worktree` MUST resolve identically in probe! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "extensions.worktreeConfig", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    (config.wiki_root / ".git" / "rules.cfg").write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--worktree", "include.path", "rules.cfg"], check=True)

    trace_paper(config, paper_id="2026-p1a", query="P1a Paper", offline=True)
    fetch_paper(config, "2026-p1a", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-p1a", render_pages=False)
    build_plan(config, "2026-p1a", include_supp=False)
    approve_gate(config, "2026-p1a", gate="plan", by="author")
    pdir1 = config.sources_root / "papers" / "2026-p1a"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_inc.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config, "2026-p1a", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    assert publish_paper_workflow(
        config, "2026-p1a", workflow_id="paper-p1a-wf", title="P1a相对Include发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-p1a-wf"
    assert paper_next(config, "2026-p1a")["publish_recovery"]["status"] == "committed"
    head_p1a = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "cat-file", "-p", "HEAD:methods/paper-p1a-wf/code/01_inc.py"]
    )
    assert head_p1a == b"x = 2\n"

    # --- P1b: Branch-conditional `includeIf.onbranch:release.path` MUST resolve identically in probe! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--worktree", "--unset-all", "include.path"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "checkout", "-q", "-b", "release"], check=True)
    branch_cfg = tmp_path / "release_rules.cfg"
    branch_cfg.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "config", "includeIf.onbranch:release.path", str(branch_cfg)],
        check=True,
    )
    assert publish_paper_workflow(
        config, "2026-p1a", workflow_id="paper-p1b-wf", title="P1b分支条件Include发布测试",
        derived_methods=["differential-expression"], sync_code=True, dedup_note="分支条件包含测试",
    ) == "paper-p1b-wf"
    assert paper_next(config, "2026-p1a")["publish_recovery"]["status"] == "committed"
    head_p1b = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "cat-file", "-p", "HEAD:methods/paper-p1b-wf/code/01_inc.py"]
    )
    assert head_p1b == b"x = 2\n"

    # --- P2: Pre-existing staged-only archive file (index != HEAD) under `-text` -> `text=auto` MUST be rejected BEFORE install/commit! ---
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "--unset-all", "includeIf.onbranch:release.path"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)
    (config.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    p2_code = config.wiki_root / "methods" / "paper-p2-wf" / "code"
    p2_code.mkdir(parents=True, exist_ok=True)
    (p2_code / "01_staged_only.py").write_bytes(b"x = 1\r\n")
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "add", "methods/paper-p2-wf/code/01_staged_only.py"],
        check=True,
    )
    (config.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    trace_paper(config, paper_id="2026-p2", query="P2 Paper", offline=True)
    fetch_paper(config, "2026-p2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-p2", render_pages=False)
    build_plan(config, "2026-p2", include_supp=False)
    approve_gate(config, "2026-p2", gate="plan", by="author")
    pdir2 = config.sources_root / "papers" / "2026-p2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "01_staged_only.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config, "2026-p2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    # Also verify preflight check (`check_publish_readiness`) leaves split-index `sharedindex.*` mtime untouched!
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.splitIndex", "true"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "splitIndex.maxPercentChange", "0"], check=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "update-index", "--split-index"], check=True)
    git_dir = config.wiki_root / ".git"
    shared_files = sorted(git_dir.glob("sharedindex.*"))
    for sf in shared_files:
        os.utime(sf, (1_700_000_000, 1_700_000_000))
    mtimes_before = {sf.name: sf.stat().st_mtime_ns for sf in shared_files}

    rep_p2 = check_publish_readiness(
        config, "2026-p2", workflow_id="paper-p2-wf", title="P2暂存冲突阻断测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    mtimes_after = {sf.name: sf.stat().st_mtime_ns for sf in sorted(git_dir.glob("sharedindex.*"))}
    assert mtimes_after == mtimes_before
    assert rep_p2["ok"] is False
    assert any("index 与 HEAD 不一致" in e for e in rep_p2["errors"])
    with pytest.raises(WikiError, match="index 与 HEAD 不一致"):
        publish_paper_workflow(
            config, "2026-p2", workflow_id="paper-p2-wf", title="P2暂存冲突阻断测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    # Nothing installed or committed on rejection!
    assert not (config.wiki_root / "methods" / "paper-p2-wf.md").exists()

    # Once unstaged, publish succeeds cleanly with LF in HEAD and clean status!
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.splitIndex", "false"], check=True)
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "reset", "-q", "HEAD", "--", "methods/paper-p2-wf/code/01_staged_only.py"],
        check=True,
    )
    assert publish_paper_workflow(
        config, "2026-p2", workflow_id="paper-p2-wf", title="P2解除暂存后发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-p2-wf"
    assert paper_next(config, "2026-p2")["publish_recovery"]["status"] == "committed"
    head_p2 = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "cat-file", "-p", "HEAD:methods/paper-p2-wf/code/01_staged_only.py"]
    )
    assert head_p2 == b"x = 2\n"
    st_p2 = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "status", "--porcelain", "--", "methods/paper-p2-wf"],
        text=True, encoding="utf-8",
    )
    assert st_p2.strip() == ""


def test_codex_round17_q1_alt_index_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for Codex Round 17 finding (Q1: active `GIT_INDEX_FILE` resolution & fail-closed inspection)."""
    import shutil
    import subprocess

    config, _, _ = _setup_v59_workspace(tmp_path)
    pdf_base = _make_pdf(tmp_path / "q_base.pdf", with_figures=True)
    subprocess.run(["git", "-C", str(config.wiki_root), "config", "core.autocrlf", "false"], check=True)

    trace_paper(config, paper_id="2026-q1", query="Q1 Paper", offline=True)
    fetch_paper(config, "2026-q1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config, "2026-q1", render_pages=False)
    build_plan(config, "2026-q1", include_supp=False)
    approve_gate(config, "2026-q1", gate="plan", by="author")
    pdir = config.sources_root / "papers" / "2026-q1"
    (pdir / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir / "src" / "01_alt.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config, "2026-q1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    # --- Q1a: Conflict staged ONLY in active alternate `GIT_INDEX_FILE` MUST be rejected, preserving active index & HEAD! ---
    alt_idx = tmp_path / "alt_dirty.index"
    shutil.copy2(config.wiki_root / ".git" / "index", alt_idx)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alt_idx))

    (config.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    q1_code = config.wiki_root / "methods" / "paper-q1-wf" / "code"
    q1_code.mkdir(parents=True, exist_ok=True)
    (q1_code / "01_alt.py").write_bytes(b"x = 1\r\n")
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "add", "methods/paper-q1-wf/code/01_alt.py"],
        check=True,
    )
    (config.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    head_before = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()
    alt_bytes_before = alt_idx.read_bytes()

    rep_q1a = check_publish_readiness(
        config, "2026-q1", workflow_id="paper-q1-wf", title="Q1外部索引冲突测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_q1a["ok"] is False
    assert any("index 与 HEAD 不一致" in e for e in rep_q1a["errors"])
    with pytest.raises(WikiError, match="index 与 HEAD 不一致"):
        publish_paper_workflow(
            config, "2026-q1", workflow_id="paper-q1-wf", title="Q1外部索引冲突测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    assert alt_idx.read_bytes() == alt_bytes_before
    assert subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip() == head_before
    assert not (config.wiki_root / "methods" / "paper-q1-wf.md").exists()

    # --- Q1b (Control): Conflict staged ONLY in default `.git/index` while active `GIT_INDEX_FILE` is clean MUST publish cleanly! ---
    alt_clean = tmp_path / "alt_clean.index"
    shutil.copy2(config.wiki_root / ".git" / "index", alt_clean)
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    q1b_code = config.wiki_root / "methods" / "paper-q1b-wf" / "code"
    q1b_code.mkdir(parents=True, exist_ok=True)
    (q1b_code / "01_alt.py").write_bytes(b"x = 1\r\n")
    (config.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(config.wiki_root), "add", "methods/paper-q1b-wf/code/01_alt.py"],
        check=True,
    )
    (config.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    # Switch to clean active alternate index: preflight MUST pass and publish MUST commit LF with clean status!
    monkeypatch.setenv("GIT_INDEX_FILE", str(alt_clean))
    rep_q1b = check_publish_readiness(
        config, "2026-q1", workflow_id="paper-q1b-wf", title="Q1对照干净外部索引发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_q1b["ok"] is True
    assert publish_paper_workflow(
        config, "2026-q1", workflow_id="paper-q1b-wf", title="Q1对照干净外部索引发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-q1b-wf"
    assert paper_next(config, "2026-q1")["publish_recovery"]["status"] == "committed"
    head_q1b = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "cat-file", "-p", "HEAD:methods/paper-q1b-wf/code/01_alt.py"]
    )
    assert head_q1b == b"x = 2\n"
    st_q1b = subprocess.check_output(
        ["git", "-C", str(config.wiki_root), "status", "--porcelain", "--", "methods/paper-q1b-wf"],
        text=True, encoding="utf-8",
    )
    assert st_q1b.strip() == ""

    # --- Q1c (Fail-closed): Corrupt active `GIT_INDEX_FILE` MUST fail preflight BEFORE installing files! ---
    bad_idx = tmp_path / "corrupt.index"
    bad_idx.write_bytes(b"NOT_A_VALID_GIT_INDEX")
    monkeypatch.setenv("GIT_INDEX_FILE", str(bad_idx))
    rep_q1c = check_publish_readiness(
        config, "2026-q1", workflow_id="paper-q1c-wf", title="Q1损坏索引阻断测试",
        derived_methods=["differential-expression"], sync_code=True, dedup_note="损坏索引测试",
    )
    assert rep_q1c["ok"] is False
    assert any("索引" in e for e in rep_q1c["errors"])
    with pytest.raises(WikiError, match="索引"):
        publish_paper_workflow(
            config, "2026-q1", workflow_id="paper-q1c-wf", title="Q1损坏索引阻断测试",
            derived_methods=["differential-expression"], sync_code=True, dedup_note="损坏索引测试",
        )
    assert not (config.wiki_root / "methods" / "paper-q1c-wf.md").exists()


def test_codex_round18_r1_and_r2_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for Codex Round 18 findings (R1: Windows case aliases; R2: sparse-index inspection)."""
    import shutil
    import subprocess

    # --- R1: Case-aliased staged entry in alternate `GIT_INDEX_FILE` under `core.ignorecase=true` MUST be rejected BEFORE install! ---
    r1_ws = tmp_path / "r1_ws"
    r1_ws.mkdir()
    config1, _, _ = _setup_v59_workspace(r1_ws)
    pdf_base = _make_pdf(tmp_path / "r_base.pdf", with_figures=True)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.ignorecase", "true"], check=True)

    trace_paper(config1, paper_id="2026-r1", query="R1 Paper", offline=True)
    fetch_paper(config1, "2026-r1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config1, "2026-r1", render_pages=False)
    build_plan(config1, "2026-r1", include_supp=False)
    approve_gate(config1, "2026-r1", gate="plan", by="author")
    pdir1 = config1.sources_root / "papers" / "2026-r1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_analysis.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config1, "2026-r1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    alt_r1 = tmp_path / "alt_r1.index"
    shutil.copy2(config1.wiki_root / ".git" / "index", alt_r1)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alt_r1))
    (config1.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    upper_dir = config1.wiki_root / "methods" / "PAPER-R1-CASE" / "code"
    upper_dir.mkdir(parents=True, exist_ok=True)
    (upper_dir / "01_analysis.py").write_bytes(b"x = 1\r\n")
    subprocess.run(
        ["git", "-C", str(config1.wiki_root), "add", "methods/PAPER-R1-CASE/code/01_analysis.py"],
        check=True,
    )
    (config1.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    head_r1_before = subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()
    staged_blob_before = subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "show", ":methods/PAPER-R1-CASE/code/01_analysis.py"]
    )
    assert staged_blob_before == b"x = 1\r\n"

    rep_r1 = check_publish_readiness(
        config1, "2026-r1", workflow_id="paper-r1-case", title="R1大小写别名暂存阻断测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_r1["ok"] is False
    assert any("index 与 HEAD 不一致" in e and "PAPER-R1-CASE" in e for e in rep_r1["errors"])
    with pytest.raises(WikiError, match="index 与 HEAD 不一致"):
        publish_paper_workflow(
            config1, "2026-r1", workflow_id="paper-r1-case", title="R1大小写别名暂存阻断测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    # Active index staged bytes AND HEAD MUST remain 100% intact!
    assert subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "show", ":methods/PAPER-R1-CASE/code/01_analysis.py"]
    ) == b"x = 1\r\n"
    assert subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip() == head_r1_before
    assert not (config1.wiki_root / "methods" / "paper-r1-case.md").exists()
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)

    # --- R2: Clean sparse index (`--cone --sparse-index`) with committed out-of-cone `outside/.gitattributes` MUST NOT false-conflict,
    #         while a genuine staged difference inside `methods/` MUST still block publish! ---
    r2_ws = tmp_path / "r2_ws"
    r2_ws.mkdir()
    config2, _, _ = _setup_v59_workspace(r2_ws)
    subprocess.run(["git", "-C", str(config2.wiki_root), "config", "core.autocrlf", "false"], check=True)
    out_dir = config2.wiki_root / "outside"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(config2.wiki_root), "add", "outside/.gitattributes"], check=True)
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "add out-of-cone attributes"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "sparse-checkout", "set", "--cone", "--sparse-index", "methods", "templates", "interfaces", "chart-types", "layouts", "projects"],
        check=True,
    )
    assert not (config2.wiki_root / "outside" / ".gitattributes").exists()

    trace_paper(config2, paper_id="2026-r2", query="R2 Sparse Paper", offline=True)
    fetch_paper(config2, "2026-r2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config2, "2026-r2", render_pages=False)
    build_plan(config2, "2026-r2", include_supp=False)
    approve_gate(config2, "2026-r2", gate="plan", by="author")
    pdir2 = config2.sources_root / "papers" / "2026-r2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "01_sparse.py").write_bytes(b"z = 2\n")
    review_figure(
        config2, "2026-r2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    import rwiki.asset_checkout as ac_mod
    import rwiki.paper as paper_mod

    assert paper_mod._git_staged_target_conflicts(config2.wiki_root, "paper-r2-wf") == []
    assert paper_mod._git_suppressed_index_paths(config2.wiki_root, "paper-r2-wf") == []
    rep_r2_clean = check_publish_readiness(
        config2, "2026-r2", workflow_id="paper-r2-wf", title="R2稀疏索引正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_r2_clean["ok"] is True, rep_r2_clean["errors"]
    # Bypass rwiki's light-checkout write guard solely to verify end-to-end sparse-index commit & evidence parity
    monkeypatch.setattr(ac_mod, "assert_writable", lambda _cfg: None)
    assert publish_paper_workflow(
        config2, "2026-r2", workflow_id="paper-r2-wf", title="R2稀疏索引正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-r2-wf"
    assert paper_next(config2, "2026-r2")["publish_recovery"]["status"] == "committed"

    # Genuine staged conflict inside sparse-index repo MUST still block publication!
    r2b_code = config2.wiki_root / "methods" / "paper-r2b-wf" / "code"
    r2b_code.mkdir(parents=True, exist_ok=True)
    (r2b_code / "01_sparse.py").write_bytes(b"z = 1\r\n")
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "add", "methods/paper-r2b-wf/code/01_sparse.py"],
        check=True,
    )
    rep_r2_dirty = check_publish_readiness(
        config2, "2026-r2", workflow_id="paper-r2b-wf", title="R2稀疏索引真实冲突阻断测试",
        derived_methods=["differential-expression"], sync_code=True, dedup_note="稀疏索引冲突测试",
    )
    assert rep_r2_dirty["ok"] is False
    assert any("index 与 HEAD 不一致" in e for e in rep_r2_dirty["errors"])
    with pytest.raises(WikiError, match="index 与 HEAD 不一致"):
        publish_paper_workflow(
            config2, "2026-r2", workflow_id="paper-r2b-wf", title="R2稀疏索引真实冲突阻断测试",
            derived_methods=["differential-expression"], sync_code=True, dedup_note="稀疏索引冲突测试",
        )
    assert not (config2.wiki_root / "methods" / "paper-r2b-wf.md").exists()


def test_codex_round19_s1_and_s2_regressions(tmp_path: Path, monkeypatch):
    """Explicit regression coverage for Codex Round 19 findings (S1: tracked descendant file/subdir case alias; S2: core.ignorecase=false on CI filesystem)."""
    import shutil
    import subprocess

    pdf_base = _make_pdf(tmp_path / "s_base.pdf", with_figures=True)

    # --- S1: Cleanly committed (index == HEAD) descendant filename alias `01_ANALYSIS.py` vs planned `01_analysis.py` MUST be rejected BEFORE install! ---
    s1_ws = tmp_path / "s1_ws"
    s1_ws.mkdir()
    config1, _, _ = _setup_v59_workspace(s1_ws)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.ignorecase", "true"], check=True)

    (config1.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    s1_code = config1.wiki_root / "methods" / "paper-s1-alias" / "code"
    s1_code.mkdir(parents=True, exist_ok=True)
    (s1_code / "01_ANALYSIS.py").write_bytes(b"x = 1\r\n")
    subprocess.run(["git", "-C", str(config1.wiki_root), "add", ".gitattributes", "methods/paper-s1-alias/code/01_ANALYSIS.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config1.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "commit uppercase filename alias"],
        check=True, capture_output=True,
    )
    (config1.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    trace_paper(config1, paper_id="2026-s1", query="S1 Paper", offline=True)
    fetch_paper(config1, "2026-s1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config1, "2026-s1", render_pages=False)
    build_plan(config1, "2026-s1", include_supp=False)
    approve_gate(config1, "2026-s1", gate="plan", by="author")
    pdir1 = config1.sources_root / "papers" / "2026-s1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_analysis.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config1, "2026-s1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    head_s1_before = subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()
    rep_s1 = check_publish_readiness(
        config1, "2026-s1", workflow_id="paper-s1-alias", title="S1已提交文件大小写别名阻断测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_s1["ok"] is False
    assert any("01_ANALYSIS.py" in e for e in rep_s1["errors"])
    with pytest.raises(WikiError, match="01_ANALYSIS.py"):
        publish_paper_workflow(
            config1, "2026-s1", workflow_id="paper-s1-alias", title="S1已提交文件大小写别名阻断测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    assert subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip() == head_s1_before
    assert not (config1.wiki_root / "methods" / "paper-s1-alias.md").exists()

    # --- S2: Explicit `core.ignorecase=false` on case-insensitive Windows worktree MUST still reject colliding staged alias! ---
    s2_ws = tmp_path / "s2_ws"
    s2_ws.mkdir()
    config2, _, _ = _setup_v59_workspace(s2_ws)
    subprocess.run(["git", "-C", str(config2.wiki_root), "config", "core.autocrlf", "false"], check=True)
    subprocess.run(["git", "-C", str(config2.wiki_root), "config", "core.ignorecase", "false"], check=True)

    trace_paper(config2, paper_id="2026-s2", query="S2 Paper", offline=True)
    fetch_paper(config2, "2026-s2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config2, "2026-s2", render_pages=False)
    build_plan(config2, "2026-s2", include_supp=False)
    approve_gate(config2, "2026-s2", gate="plan", by="author")
    pdir2 = config2.sources_root / "papers" / "2026-s2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "01_analysis.py").write_bytes(b"x = 2\r\n")
    review_figure(
        config2, "2026-s2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    alt_s2 = tmp_path / "alt_s2.index"
    shutil.copy2(config2.wiki_root / ".git" / "index", alt_s2)
    monkeypatch.setenv("GIT_INDEX_FILE", str(alt_s2))
    (config2.wiki_root / ".gitattributes").write_text("*.py -text\n", encoding="utf-8")
    s2_upper = config2.wiki_root / "methods" / "PAPER-S2-ICFALSE" / "code"
    s2_upper.mkdir(parents=True, exist_ok=True)
    (s2_upper / "01_analysis.py").write_bytes(b"x = 1\r\n")
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "add", "methods/PAPER-S2-ICFALSE/code/01_analysis.py"],
        check=True,
    )
    (config2.wiki_root / ".gitattributes").write_text("*.py text=auto\n", encoding="utf-8")

    head_s2_before = subprocess.check_output(
        ["git", "-C", str(config2.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()
    rep_s2 = check_publish_readiness(
        config2, "2026-s2", workflow_id="paper-s2-icfalse", title="S2忽略大小写关闭覆盖阻断测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_s2["ok"] is False
    assert any("PAPER-S2-ICFALSE" in e for e in rep_s2["errors"])
    with pytest.raises(WikiError, match="PAPER-S2-ICFALSE"):
        publish_paper_workflow(
            config2, "2026-s2", workflow_id="paper-s2-icfalse", title="S2忽略大小写关闭覆盖阻断测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    # Active index staged entry AND HEAD MUST remain 100% preserved!
    assert subprocess.check_output(
        ["git", "-C", str(config2.wiki_root), "show", ":methods/PAPER-S2-ICFALSE/code/01_analysis.py"]
    ) == b"x = 1\r\n"
    assert subprocess.check_output(
        ["git", "-C", str(config2.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip() == head_s2_before
    assert not (config2.wiki_root / "methods" / "paper-s2-icfalse.md").exists()


def test_codex_round20_t1_and_t2_regressions(tmp_path: Path):
    """Explicit regression coverage for Codex Round 20 findings (T1: untracked descendant disk alias; T2: Unicode non-alias strasse/straße)."""
    import subprocess

    pdf_base = _make_pdf(tmp_path / "t_base.pdf", with_figures=True)

    # --- T1: Untracked descendant file alias `code/01_ANALYSIS.py` on disk MUST be rejected BEFORE install, preserving bytes & HEAD! ---
    t1_ws = tmp_path / "t1_ws"
    t1_ws.mkdir()
    config1, _, _ = _setup_v59_workspace(t1_ws)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.ignorecase", "true"], check=True)

    untracked_alias = config1.wiki_root / "methods" / "paper-t1-disk" / "code" / "01_ANALYSIS.py"
    untracked_alias.parent.mkdir(parents=True, exist_ok=True)
    orig_local_bytes = b"x = 1  # local only\n"
    untracked_alias.write_bytes(orig_local_bytes)

    trace_paper(config1, paper_id="2026-t1", query="T1 Disk Alias Paper", offline=True)
    fetch_paper(config1, "2026-t1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config1, "2026-t1", render_pages=False)
    build_plan(config1, "2026-t1", include_supp=False)
    approve_gate(config1, "2026-t1", gate="plan", by="author")
    pdir1 = config1.sources_root / "papers" / "2026-t1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir1 / "src" / "01_analysis.py").write_bytes(b"x = 2\n")
    review_figure(
        config1, "2026-t1", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    head_t1_before = subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip()
    rep_t1 = check_publish_readiness(
        config1, "2026-t1", workflow_id="paper-t1-disk", title="T1未跟踪磁盘别名阻断测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_t1["ok"] is False
    assert any("01_ANALYSIS.py" in e for e in rep_t1["errors"])
    with pytest.raises(WikiError, match="01_ANALYSIS.py"):
        publish_paper_workflow(
            config1, "2026-t1", workflow_id="paper-t1-disk", title="T1未跟踪磁盘别名阻断测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
    assert untracked_alias.read_bytes() == orig_local_bytes
    assert subprocess.check_output(
        ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
    ).strip() == head_t1_before
    assert not (config1.wiki_root / "methods" / "paper-t1-disk.md").exists()

    # --- T2: Distinct Unicode filenames `strasse.py` (committed) vs `straße.py` (planned) MUST NOT false-conflict! ---
    t2_ws = tmp_path / "t2_ws"
    t2_ws.mkdir()
    config2, _, _ = _setup_v59_workspace(t2_ws)
    subprocess.run(["git", "-C", str(config2.wiki_root), "config", "core.ignorecase", "true"], check=True)

    t2_code = config2.wiki_root / "methods" / "paper-t2-unicode" / "code"
    t2_code.mkdir(parents=True, exist_ok=True)
    (t2_code / "strasse.py").write_bytes(b"street = 1\n")
    subprocess.run(["git", "-C", str(config2.wiki_root), "add", "methods/paper-t2-unicode/code/strasse.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "commit strasse.py"],
        check=True, capture_output=True,
    )

    trace_paper(config2, paper_id="2026-t2", query="T2 Unicode NonAlias Paper", offline=True)
    fetch_paper(config2, "2026-t2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config2, "2026-t2", render_pages=False)
    build_plan(config2, "2026-t2", include_supp=False)
    approve_gate(config2, "2026-t2", gate="plan", by="author")
    pdir2 = config2.sources_root / "papers" / "2026-t2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "straße.py").write_bytes(b"street = 2\n")
    review_figure(
        config2, "2026-t2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    rep_t2 = check_publish_readiness(
        config2, "2026-t2", workflow_id="paper-t2-unicode", title="T2Unicode非别名正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_t2["ok"] is True, rep_t2["errors"]
    assert publish_paper_workflow(
        config2, "2026-t2", workflow_id="paper-t2-unicode", title="T2Unicode非别名正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-t2-unicode"
    assert paper_next(config2, "2026-t2")["publish_recovery"]["status"] == "committed"


def test_codex_round21_u1_and_u2_regressions(tmp_path: Path):
    """Explicit regression coverage for Codex Round 21 findings (U1: planned-path self-collision; U2: absent-path Unicode σ/ς non-alias)."""
    import os
    import subprocess

    pdf_base = _make_pdf(tmp_path / "u_base.pdf", with_figures=True)

    # --- U1: Mixed case-sensitivity source dir (`src/step` NTFS case-sensitive) with BOTH `01_ANALYSIS.py` and `01_analysis.py`
    #         MUST be rejected in preflight BEFORE install, preserving both source files and HEAD! ---
    u1_ws = tmp_path / "u1_ws"
    u1_ws.mkdir()
    config1, _, _ = _setup_v59_workspace(u1_ws)
    subprocess.run(["git", "-C", str(config1.wiki_root), "config", "core.ignorecase", "true"], check=True)

    trace_paper(config1, paper_id="2026-u1", query="U1 Self Collision Paper", offline=True)
    fetch_paper(config1, "2026-u1", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config1, "2026-u1", render_pages=False)
    build_plan(config1, "2026-u1", include_supp=False)
    approve_gate(config1, "2026-u1", gate="plan", by="author")
    pdir1 = config1.sources_root / "papers" / "2026-u1"
    (pdir1 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir1 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir1 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    step_dir = pdir1 / "src" / "step"
    step_dir.mkdir(parents=True, exist_ok=True)
    cs_proc = subprocess.run(
        ["fsutil", "file", "setCaseSensitiveInfo", str(step_dir), "enable"],
        capture_output=True, text=True,
    )
    if cs_proc.returncode == 0:
        f_upper = step_dir / "01_ANALYSIS.py"
        f_lower = step_dir / "01_analysis.py"
        f_upper.write_bytes(b"v = 1\n")
        f_lower.write_bytes(b"v = 2\n")
        assert not os.path.samefile(f_upper, f_lower)
        review_figure(
            config1, "2026-u1", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
        )
        head_u1_before = subprocess.check_output(
            ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
        ).strip()
        rep_u1 = check_publish_readiness(
            config1, "2026-u1", workflow_id="paper-u1-self", title="U1归档目标自身大小写碰撞测试",
            derived_methods=["differential-expression"], sync_code=True,
        )
        assert rep_u1["ok"] is False
        assert any("01_ANALYSIS.py" in e and "01_analysis.py" in e for e in rep_u1["errors"])
        with pytest.raises(WikiError, match="01_ANALYSIS.py"):
            publish_paper_workflow(
                config1, "2026-u1", workflow_id="paper-u1-self", title="U1归档目标自身大小写碰撞测试",
                derived_methods=["differential-expression"], sync_code=True,
            )
        assert f_upper.read_bytes() == b"v = 1\n"
        assert f_lower.read_bytes() == b"v = 2\n"
        assert subprocess.check_output(
            ["git", "-C", str(config1.wiki_root), "rev-parse", "HEAD"], text=True, encoding="utf-8"
        ).strip() == head_u1_before
        assert not (config1.wiki_root / "methods" / "paper-u1-self.md").exists()

    # --- U2: Absent committed `σ.py` (deleted from worktree, index == HEAD) vs planned `ς.py` MUST NOT false-conflict,
    #         while absent committed `σ.py` vs true NTFS alias `Σ.py` MUST still be rejected! ---
    u2_ws = tmp_path / "u2_ws"
    u2_ws.mkdir()
    config2, _, _ = _setup_v59_workspace(u2_ws)
    subprocess.run(["git", "-C", str(config2.wiki_root), "config", "core.ignorecase", "true"], check=True)

    u2_code = config2.wiki_root / "methods" / "paper-u2-sigma" / "code"
    u2_code.mkdir(parents=True, exist_ok=True)
    sigma_path = u2_code / "σ.py"
    sigma_path.write_bytes(b"s = 1\n")
    subprocess.run(["git", "-C", str(config2.wiki_root), "add", "methods/paper-u2-sigma/code/σ.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "commit sigma"],
        check=True, capture_output=True,
    )
    sigma_path.unlink()  # Both σ.py and ς.py are now absent from worktree while index == HEAD!

    trace_paper(config2, paper_id="2026-u2", query="U2 Absent Unicode Paper", offline=True)
    fetch_paper(config2, "2026-u2", pdf_path=pdf_base, clone_repo=False)
    parse_paper_pdf(config2, "2026-u2", render_pages=False)
    build_plan(config2, "2026-u2", include_supp=False)
    approve_gate(config2, "2026-u2", gate="plan", by="author")
    pdir2 = config2.sources_root / "papers" / "2026-u2"
    (pdir2 / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir2 / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir2 / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir2 / "src" / "ς.py").write_bytes(b"s = 2\n")
    review_figure(
        config2, "2026-u2", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )

    rep_u2 = check_publish_readiness(
        config2, "2026-u2", workflow_id="paper-u2-sigma", title="U2缺席Unicode非别名正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    )
    assert rep_u2["ok"] is True, rep_u2["errors"]
    assert publish_paper_workflow(
        config2, "2026-u2", workflow_id="paper-u2-sigma", title="U2缺席Unicode非别名正常发布测试",
        derived_methods=["differential-expression"], sync_code=True,
    ) == "paper-u2-sigma"
    assert paper_next(config2, "2026-u2")["publish_recovery"]["status"] == "committed"

    # Control: true NTFS alias `Σ.py` against absent committed `σ.py` MUST still be rejected!
    u2c_code = config2.wiki_root / "methods" / "paper-u2c-alias" / "code"
    u2c_code.mkdir(parents=True, exist_ok=True)
    sigma_c = u2c_code / "σ.py"
    sigma_c.write_bytes(b"s = 1\n")
    subprocess.run(["git", "-C", str(config2.wiki_root), "add", "methods/paper-u2c-alias/code/σ.py"], check=True)
    subprocess.run(
        ["git", "-C", str(config2.wiki_root), "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "commit sigma control"],
        check=True, capture_output=True,
    )
    sigma_c.unlink()
    (pdir2 / "src" / "ς.py").unlink()
    (pdir2 / "src" / "Σ.py").write_bytes(b"s = 3\n")
    rep_u2c = check_publish_readiness(
        config2, "2026-u2", workflow_id="paper-u2c-alias", title="U2真NTFS别名阻断对照测试",
        derived_methods=["differential-expression"], sync_code=True, dedup_note="NTFS大写希腊字母别名对照",
    )
    assert rep_u2c["ok"] is False
    assert any("σ.py" in e for e in rep_u2c["errors"])


def test_agents_md_budget_and_byte_parity():
    repo_root = Path(__file__).resolve().parents[4]
    wiki_agents = repo_root / "wiki" / "AGENTS.md"
    asset_agents = Path(__file__).resolve().parents[1] / "assets" / "AGENTS.md"
    if wiki_agents.is_file() and asset_agents.is_file():
        b_wiki = wiki_agents.read_bytes()
        b_asset = asset_agents.read_bytes()
        assert b_wiki == b_asset
        assert len(b_asset) < 11000
