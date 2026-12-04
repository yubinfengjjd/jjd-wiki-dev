"""Comprehensive tests for v5.9 workflows, gates, recovery, flow route, and Step 1 deadlock repairs."""
from __future__ import annotations

import builtins
import io
import json
import os
import shutil
import subprocess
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
from rwiki.cli import main as cli_main
from rwiki.config import Config
from rwiki.context_pack import build_context_pack
from rwiki.dream import consolidate_memory
from rwiki.errors import WikiError
from rwiki.pages import read_page, write_page
from rwiki.paper import (
    _load_paper,
    _save_paper,
    build_plan as _raw_build_plan,
    check_publish_readiness,
    fetch_paper,
    parse_paper_pdf,
    publish_paper_workflow,
    trace_paper,
)


def build_plan(config: Config, paper_id: str, **kwargs):
    """Fill Plan A Gate 1 <TODO> placeholders in pre-existing v5.9 workflow test fixtures."""
    res = _raw_build_plan(config, paper_id, **kwargs)
    plan_path = Path(res["plan_path"])
    if plan_path.is_file():
        text = plan_path.read_text(encoding="utf-8")
        if "| <TODO> | <TODO> |" in text:
            plan_path.write_text(
                text.replace("| <TODO> | <TODO> | 待核实面板数与缺口说明 |", "| 1 | 1 | 全量复刻 |"),
                encoding="utf-8",
            )
    return res
from rwiki.paper_workflow import approve_gate, deps_check, exclude_figure, paper_next, review_figure
from rwiki.store import init, save
from rwiki.templates import mark_ready, mark_ready_many
from rwiki.usage import record_method_use


def _real_png_bytes(color: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buf, format="PNG")
    return buf.getvalue()


PNG_REAL_A = _real_png_bytes((200, 40, 40))
PNG_REAL_B = _real_png_bytes((40, 200, 40))
_V59_SEED_CACHE: Path | None = None


def _build_v59_seed(seed_root: Path) -> None:
    wiki = seed_root / "wiki"
    gallery = seed_root / "gallery"
    gallery.mkdir()
    r_lib0 = seed_root / "r_lib0"
    r_lib0.mkdir()
    pkg_dir = r_lib0 / "ggplot2"
    (pkg_dir / "Meta").mkdir(parents=True)
    (pkg_dir / "DESCRIPTION").write_text("Package: ggplot2\nVersion: 3.5.1\n", encoding="utf-8")
    (pkg_dir / "Meta" / "package.rds").write_bytes(b"RDS")

    fake_rscript = seed_root / "r_home" / "bin" / "Rscript.exe"
    fake_rscript.parent.mkdir(parents=True)
    fake_rscript.write_text("", encoding="utf-8")

    taxonomy = seed_root / "taxonomy.json"
    taxonomy.write_text(
        json.dumps({"scenarios": {"single-cell": "单细胞分析", "transcriptomics": "转录组"}}),
        encoding="utf-8",
    )
    config = Config(
        wiki, gallery, taxonomy, Path(sys.executable), fake_rscript, 8765,
        r_libs=(r_lib0,), sources_root=seed_root / "sources", work_root=seed_root / "work",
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
            "schema_version": 1, "id": "differential-expression", "kind": "method",
            "implementations": [{
                "id": "wilcox-py", "entry": "code/wilcox.py", "entry_function": "run",
                "language": "Python", "runtime_mode": "standalone", "files": ["code/wilcox.py"],
                "resources": [], "required_packages": {"Python": []}, "optional_packages": {"Python": {}},
            }],
        }),
        encoding="utf-8",
    )
    write_page(
        wiki / "methods" / "differential-expression.md",
        {
            "type": "method", "id": "differential-expression", "title": "差异表达分析", "status": "ready",
            "method_kind": "analysis", "tags": ["single-cell", "transcriptomics"], "data_domains": ["single-cell"],
            "purposes": ["差异与功能分析"], "inputs": [], "outputs": [], "source": {"kind": "written"},
            "license": "MIT", "cite": ["Test 2026"], "favorite": False, "summary": "单细胞与转录组差异表达分析方法。",
            "implementations": [{
                "id": "wilcox-py", "title": "Wilcoxon Python 实现", "language": "Python",
                "entrypoint": "code/wilcox.py:run", "dependencies": [], "impl_tier": "default", "modality": "scRNA",
            }],
            "data_contract": {"input": "矩阵", "output": "deg"},
        },
        "# 差异表达分析\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
        "## 用途\n差异表达检验。\n\n## 适用\n单细胞与 bulk RNA-seq 差异表达分析。\n\n## 不适用\n无重复样本。\n\n"
        "## 输入\n基因表达矩阵。\n\n## 怎么做\nWilcoxon 或 DESeq2。\n\n## 代码\n无。\n\n"
        "## 输出\nDEG 表。\n\n## 知识关联检查\n测试。\n\n## 使用记录\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    write_page(
        wiki / "interfaces" / "deg-table.md",
        {
            "type": "interface", "slug": "deg-table", "title": "差异表达结果表",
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
                "entry": "code/render.py", "panel": "code/panel.py", "language": "python",
                "tables": {"deg": {"interface": "deg-table", "description": "差异表达结果表"}},
                "style": {"palette": "default"},
            }),
            encoding="utf-8",
        )
        write_page(
            wiki / "templates" / f"{tid}.md",
            {
                "type": "template", "id": tid, "title": title, "status": status, "panels": ["A"],
                "language": "python", "tags": ["single-cell", "transcriptomics"], "chart_types": ["volcano"],
                "primary_method": "differential-expression", "sources": ["methods/differential-expression"],
                "style_tier": tier, "journal_style": jstyle, "favorite": False,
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


@pytest.fixture(scope="module", autouse=True)
def _init_v59_seed(tmp_path_factory):
    global _V59_SEED_CACHE
    seed = tmp_path_factory.mktemp("v59_seed")
    _build_v59_seed(seed)
    _V59_SEED_CACHE = seed
    yield
    _V59_SEED_CACHE = None


def _setup_v59_workspace(tmp_path: Path):
    if _V59_SEED_CACHE is not None and _V59_SEED_CACHE.is_dir():
        for name in ("wiki", "gallery", "r_lib0", "r_home"):
            shutil.copytree(_V59_SEED_CACHE / name, tmp_path / name)
        shutil.copy2(_V59_SEED_CACHE / "taxonomy.json", tmp_path / "taxonomy.json")
    else:
        _build_v59_seed(tmp_path)
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    taxonomy = tmp_path / "taxonomy.json"
    r_lib0 = tmp_path / "r_lib0"
    fake_rscript = tmp_path / "r_home" / "bin" / "Rscript.exe"
    config = Config(
        wiki, gallery, taxonomy, Path(sys.executable), fake_rscript, 8765,
        r_libs=(r_lib0,), sources_root=tmp_path / "sources", work_root=tmp_path / "work",
    )
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({
            "wiki_root": str(wiki), "gallery_root": str(gallery), "taxonomy": str(taxonomy),
            "python_exe": sys.executable, "rscript_exe": str(fake_rscript), "port": 8765,
            "r_libs": [str(r_lib0)], "sources_root": str(tmp_path / "sources"), "work_root": str(tmp_path / "work"),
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

    post_file = tmp_path / "post.txt"
    post_file.write_text("should not be written on corrupt json", encoding="utf-8")
    (pdir / "paper.json").write_text("{corrupt truncated", encoding="utf-8")
    with pytest.raises(WikiError, match="JSON 损坏"):
        trace_paper(config, paper_id="2026-demo", source_text_path=post_file, offline=True)
    assert (pdir / "paper.json").read_text(encoding="utf-8") == "{corrupt truncated"
    assert not (pdir / "intake" / "post.txt").exists()

    (pdir / "plan.md").write_text("# stale old plan\n", encoding="utf-8")
    reset = trace_paper(config, paper_id="2026-demo", query="Fresh Title", offline=True, force_reinit=True)
    assert reset["steps"] == []
    assert reset["generation"] >= 2
    assert not (pdir / "plan.md").exists()
    assert reset.get("reinit_backup", "").startswith("paper.json.bak.")
    assert (pdir / reset["reinit_backup"]).read_text(encoding="utf-8") == "{corrupt truncated"


def test_step1_bug1_manual_plan_edits_and_optional_expect_flags(tmp_path: Path, monkeypatch):
    """Step 1 Bug 1: Manual edits to plan.md Sections 1-4 are blessed on approve without forcing overwrite,
    and --expect-revision / --expect-digest are optional in interactive CLI while enforced when supplied."""
    config, _, r_lib0 = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-g1", query="Gate1 Paper", offline=True)
    pdf_v1 = _make_pdf(tmp_path / "p_v1.pdf", extra_note="v1")
    fetch_paper(config, "2026-g1", pdf_path=pdf_v1, clone_repo=False)
    parse_paper_pdf(config, "2026-g1", render_pages=False)
    build_plan(config, "2026-g1", max_cells=2000)

    pdir = config.sources_root / "papers" / "2026-g1"
    orig_plan = (pdir / "plan.md").read_text(encoding="utf-8")

    # Author/Coordinator manually refines Sections 1-4 of plan.md
    refined_plan = orig_plan.replace("`2000`", "`1500`（手动精调分层抽样说明）")
    (pdir / "plan.md").write_text(refined_plan, encoding="utf-8")

    # paper_next MUST route to `approve --gate plan` rather than forcing `plan` overwrite!
    nxt = paper_next(config, "2026-g1")
    assert nxt["stage"] == "gate1_plan_approval"
    assert nxt["next_action"]["argv"][:4] == ["rwiki", "paper", "approve", "2026-g1"]

    # Empty or structurally invalid plan.md MUST be rejected on approve
    (pdir / "plan.md").write_text("   \n", encoding="utf-8")
    with pytest.raises(WikiError, match="为空|有效的 plan.md"):
        approve_gate(config, "2026-g1", gate="plan", by="author")
    (pdir / "plan.md").write_text(refined_plan, encoding="utf-8")

    # When --expect-digest IS supplied, mismatch is still enforced
    with pytest.raises(WikiError, match="TOCTOU"):
        approve_gate(config, "2026-g1", gate="plan", by="author", expect_digest="deadbeef")

    # When --expect-revision and --expect-digest are omitted, approve blesses current plan.md SHA-256!
    res = approve_gate(config, "2026-g1", gate="plan", by="author")
    assert res["record"]["plan_decision_block_sha256"] == pw.extract_plan_decision_sha256(refined_plan)
    assert _load_paper(config, "2026-g1")[1]["plan_decision_block_sha256"] == res["record"]["plan_decision_block_sha256"]
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # Manually edited structured scale params (2000 -> 1500) sync into meta + plan_projection + publish text
    meta_after = _load_paper(config, "2026-g1")[1]
    assert meta_after["scale_down_strategy"]["max_cells"] == 1500
    assert meta_after["plan_projection"]["scale_down_strategy"]["max_cells"] == 1500
    proj_now = pw.build_plan_projection(pdir, meta_after)
    assert proj_now["scale_down_strategy"]["max_cells"] == 1500
    live_digest = pw.compute_plan_digest(pdir, meta_after)[0]
    assert live_digest == res["record"]["plan_digest"]

    # Invalid structured edits (non-integer / non-positive) are rejected with a clear error
    marker_idx = refined_plan.find("\n## 5.")
    bad_abc = refined_plan[:marker_idx] + "\nmax_cells: abc\n" + refined_plan[marker_idx:]
    (pdir / "plan.md").write_text(bad_abc, encoding="utf-8")
    with pytest.raises(WikiError, match="max_cells"):
        approve_gate(config, "2026-g1", gate="plan", by="author")
    bad_zero = refined_plan[:marker_idx] + "\nmax_cells: 0\n" + refined_plan[marker_idx:]
    (pdir / "plan.md").write_text(bad_zero, encoding="utf-8")
    with pytest.raises(WikiError, match="max_cells"):
        approve_gate(config, "2026-g1", gate="plan", by="author")
    (pdir / "plan.md").write_text(refined_plan, encoding="utf-8")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # Checking Section 5 checkbox keeps Gate 1 passed
    (pdir / "plan.md").write_text(refined_plan.replace("- [ ]", "- [x]", 1), encoding="utf-8")
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is True

    # Replacing upstream PDF still invalidates Gate 1 and requires re-parse/re-plan
    pdf_v2 = _make_pdf(tmp_path / "p_v2.pdf", extra_note="v2-updated")
    fetch_paper(config, "2026-g1", pdf_path=pdf_v2, clone_repo=False)
    assert paper_next(config, "2026-g1")["gates"]["plan"]["passed"] is False
    with pytest.raises(WikiError, match="前置链路已失效"):
        approve_gate(config, "2026-g1", gate="plan", by="author")

    # Gate 2: with missing packages --expect-digest is REQUIRED; with zero missing it stays optional
    parse_paper_pdf(config, "2026-g1", render_pages=False)
    build_plan(config, "2026-g1")
    approve_gate(config, "2026-g1", gate="plan", by="author")
    (pdir / "src" / "01_step.R").write_text("library(ggplot2)\nCellChat::createCellChat()\n", encoding="utf-8")
    (pdir / "src" / "runtime.json").write_text(json.dumps({"required_packages": {"R": ["ggplot2", "CellChat"]}}), encoding="utf-8")
    dep_rep = deps_check(config, "2026-g1", record=False)
    assert dep_rep["missing"], dep_rep
    with pytest.raises(WikiError, match="expect-digest|expect_digest|必填"):
        approve_gate(config, "2026-g1", gate="deps", by="author")
    with pytest.raises(WikiError, match="TOCTOU"):
        approve_gate(config, "2026-g1", gate="deps", by="author", expect_digest="wrong_digest")
    dep_ok = approve_gate(config, "2026-g1", gate="deps", by="author", expect_digest=dep_rep["approval_digest"])
    assert dep_ok["record"]["approved_missing"] == ["r:CellChat"]
    assert paper_next(config, "2026-g1")["gates"]["deps"]["status"] == "approved_pending_install"


def test_step1_bug2_gate3_allows_qc_and_shared_helpers_and_skips_pymupdf_when_png_present(tmp_path: Path, monkeypatch):
    """Step 1 Bug 2: Upstream QC plots (`src/01_qc.R`) and shared helpers (`src/figures/theme_nature.R`)
    do NOT deadlock Gate 3, and PDF+PNG outputs succeed even when `pymupdf` is unavailable."""
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-g3", query="Gate3 Paper", offline=True)
    pdf = _make_pdf(tmp_path / "p3.pdf", with_figures=True)
    fetch_paper(config, "2026-g3", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-g3", render_pages=False)
    build_plan(config, "2026-g3", include_supp=False)
    approve_gate(config, "2026-g3", gate="plan", by="author")

    pdir = config.sources_root / "papers" / "2026-g3"
    # Upstream QC script calling VlnPlot()/pdf() + shared theme helper under src/figures/
    (pdir / "src" / "01_qc.R").write_text("pdf('runs/qc.pdf')\nVlnPlot(obj)\ndev.off()\n", encoding="utf-8")
    (pdir / "src" / "figures" / "theme_nature.R").write_text("theme_nature <- function() ggplot2::theme_classic()\n", encoding="utf-8")
    (pdir / "src" / "figures" / "fig01.R").write_text("source('src/figures/theme_nature.R')\n", encoding="utf-8")
    (pdir / "src" / "figures" / "fig02.R").write_text("# fig02 plotting\n", encoding="utf-8")
    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_A)
    # A REAL 1-page PDF is required even when a valid PNG skips rasterization
    real_out_pdf = _make_pdf(tmp_path / "fig01_out.pdf")
    (pdir / "runs" / "fig01.pdf").write_bytes(real_out_pdf.read_bytes())

    # Block pymupdf import to verify PNG+PDF outputs do not fail when fitz/pymupdf isn't loaded
    real_import = builtins.__import__

    def block_pymupdf(name, *args, **kwargs):
        if name in ("pymupdf", "fitz"):
            raise ImportError("simulated missing pymupdf")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_pymupdf)

    # Negative: 0-page/corrupt fake PDF is rejected even with a valid PNG + pymupdf unavailable
    (pdir / "runs" / "fig01_fake.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n")
    with pytest.raises(WikiError, match="xref|页面|PDF"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png",
            outputs=["runs/fig01.png", "runs/fig01_fake.pdf"],
            scripts=["src/figures/fig01.R"],
        )
    # Negative: binding ONLY a shared theme helper must not impersonate the fig01 entrypoint
    with pytest.raises(WikiError, match="绘图入口|专属绘图脚本|辅助"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png",
            outputs=["runs/fig01.png"],
            scripts=["src/figures/theme_nature.R"],
        )
    # Negative: another figure's dedicated script alone cannot stand in for fig01
    with pytest.raises(WikiError, match="其他目标图|绘图入口|专属绘图脚本"):
        review_figure(
            config, "2026-g3", fig_id="fig01",
            dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
            side_by_side="review/fig01_sbs.png",
            outputs=["runs/fig01.png"],
            scripts=["src/figures/fig02.R"],
        )

    review_figure(
        config, "2026-g3", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/fig01_sbs.png",
        outputs=["runs/fig01.png", "runs/fig01.pdf"],
        scripts=["src/figures/fig01.R", "src/figures/theme_nature.R"],
    )
    monkeypatch.setattr(builtins, "__import__", real_import)

    g3 = paper_next(config, "2026-g3")["gates"]["visual"]
    assert g3["passed"] is True
    assert check_publish_readiness(config, "2026-g3", workflow_id="paper-g3-wf", title="Gate3无死锁测试流程")["ok"] is True

    # Mutating declared output or side_by_side still invalidates Gate 3
    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_B)
    assert paper_next(config, "2026-g3")["gates"]["visual"]["passed"] is False


def test_step1_bug3_mark_ready_decoupled_from_unrelated_global_lint(tmp_path: Path):
    """Step 1 Bug 3: Unrelated lint error in an older Wiki page does NOT block `mark-ready` on a clean workflow,
    and reuse_identical notes with English chart words are not blocked by brittle substring heuristics."""
    config, _, _ = _setup_v59_workspace(tmp_path)

    # Plant an unrelated older Wiki page with a lint ERROR (missing required sections / bad metadata)
    write_page(
        config.wiki_root / "methods" / "legacy-unrelated-broken.md",
        {"type": "method", "id": "legacy-unrelated-broken", "title": "旧版无关损坏方法页", "status": "ready"},
        "# 旧版无关损坏方法页\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(config, "seed unrelated broken page")

    trace_paper(config, paper_id="2026-mr", query="MarkReady Paper", offline=True)
    pdf = _make_pdf(tmp_path / "mr.pdf", with_figures=True)
    fetch_paper(config, "2026-mr", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-mr", render_pages=False)
    build_plan(config, "2026-mr", include_supp=False)
    approve_gate(config, "2026-mr", gate="plan", by="author")

    pdir = config.sources_root / "papers" / "2026-mr"
    (pdir / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "f1.png").write_bytes(PNG_REAL_A)
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir / "src" / "01_deg.py").write_text("print('deg')\n", encoding="utf-8")
    review_figure(
        config, "2026-mr", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/sbs.png", outputs=["runs/f1.png"], scripts=["src/figures/fig01.R"],
    )
    wid = publish_paper_workflow(
        config, "2026-mr", workflow_id="paper-clean-wf", title="解耦全局Lint测试流程",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"], sync_code=True,
    )
    wf_dir = config.wiki_root / "methods" / wid
    scr_sha = pw.sha256_bytes_strict(wf_dir / "code" / "figures" / "fig01.R")
    gdir = config.gallery_root / "2026-mr-entry"
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / "fig01.png").write_bytes(PNG_REAL_A)
    (gdir / "meta.json").write_text(
        json.dumps({"figures": [{"slug": "fig01", "replica": "fig01.png", "panels": ["A"]}]}),
        encoding="utf-8",
    )
    (wf_dir / "panel-manifest.yaml").write_text(
        "schema_version: 2\n"
        "gallery_entry: 2026-mr-entry\n"
        "panels:\n"
        "  - panel_key: fig01/A\n"
        "    figure: Figure 1\n"
        "    panel: A\n"
        "    figure_slug: fig01\n"
        "    evidence_tier: local_recompute\n"
        "    template_disposition: reuse_identical\n"
        "    template_id: deg-volcano\n"
        "    disposition_note: Reused volcano layout (scatter points with slope reference)\n"
        "    description: Differential scatter volcano with forest cohort labels\n"
        "    script_path: code/figures/fig01.R\n",
        encoding="utf-8",
    )
    (wf_dir / "method-manifest.yaml").write_text(
        "schema_version: 1\n"
        "paper_id: 2026-mr\n"
        f"workflow_id: {wid}\n"
        "steps:\n"
        "  - step_id: deg\n"
        "    title: Differential expression\n"
        "    script_path: code/01_deg.py\n"
        "    method_disposition: reuse_impl\n"
        "    method_id: differential-expression\n"
        "    implementation_id: wilcox-py\n"
        "    disposition_note: Reused verified wilcoxon implementation\n",
        encoding="utf-8",
    )
    (wf_dir / "panel-receipts.json").write_text(
        json.dumps({"panels": {"fig01/A": {"state": "passed", "script_sha256": scr_sha}}}),
        encoding="utf-8",
    )
    save(config, "attach clean manifests")

    assert pw.workflow_pre_ready_errors(config, wid, include_global_lint=True)["ok"] is False
    pre = pw.workflow_pre_ready_errors(config, wid)
    assert pre["ok"] is True, pre

    # A broken wikilink injected into the TARGET workflow page blocks scoped mark-ready
    wf_md = config.wiki_root / "methods" / f"{wid}.md"
    orig_body = wf_md.read_text(encoding="utf-8")
    wf_md.write_text(
        orig_body.replace("<!-- user:end -->", "详见 [[methods/nonexistent-target]]\n<!-- user:end -->"),
        encoding="utf-8",
    )
    blocked = pw.workflow_pre_ready_errors(config, wid)
    assert blocked["ok"] is False
    assert any("nonexistent-target" in e for e in blocked["errors"]), blocked["errors"]
    wf_md.write_text(orig_body, encoding="utf-8")
    assert pw.workflow_pre_ready_errors(config, wid)["ok"] is True

    # A broken wikilink injected into a DERIVED page also blocks scoped mark-ready
    derived_md = config.wiki_root / "methods" / "differential-expression.md"
    derived_orig = derived_md.read_text(encoding="utf-8")
    derived_md.write_text(
        derived_orig.replace("<!-- user:end -->", "另见 [[methods/definitely-missing-page]]\n<!-- user:end -->"),
        encoding="utf-8",
    )
    blocked2 = pw.workflow_pre_ready_errors(config, wid)
    assert blocked2["ok"] is False
    assert any("definitely-missing-page" in e for e in blocked2["errors"]), blocked2["errors"]
    derived_md.write_text(derived_orig, encoding="utf-8")

    assert pw.workflow_pre_ready_errors(config, wid)["ok"] is True
    mark_ready(config, wid)
    assert paper_next(config, "2026-mr")["stage"] == "ready"


def test_step1_bug4_flow_route_auto_header_no_header_csv_reader_and_junction_mount(tmp_path: Path):
    """Step 1 Bug 4: `rwiki flow route --mode plot --data deg.csv` auto-detects headers & populates bindings_draft
    without extra flags, supports `--no-header`, uses <=64KB stdlib csv.reader, and works on NTFS junctions."""
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)

    real_drive_dir = tmp_path / "real_data_volume"
    real_drive_dir.mkdir()
    deg_csv = real_drive_dir / "deg.csv"
    deg_csv.write_text("gene,log2FC,padj\nTP53,2.35,0.0001\nEGFR,-1.8,0.004\n", encoding="utf-8")

    if os.name == "nt":
        mounted_dir = tmp_path / "mounted_junction_drive"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(mounted_dir), str(real_drive_dir)], check=True, capture_output=True)
        target_csv = mounted_dir / "deg.csv"
    else:
        mounted_dir = tmp_path / "mounted_symlink_drive"
        mounted_dir.symlink_to(real_drive_dir)
        target_csv = mounted_dir / "deg.csv"

    # Default auto-detect (no --has-header passed!) populates bindings_draft and leaks zero sample rows
    res = route_flow(config, mode="plot", intent="火山图", data_path=target_csv)
    raw_out = json.dumps(res, ensure_ascii=False)
    assert "TP53" not in raw_out and "EGFR" not in raw_out
    assert res["table_schema"]["has_header"] is True
    draft = res["slots"][0]["bindings_draft"]
    assert draft["matched_columns_count"] == 3
    assert draft["tables"]["deg"]["columns"]["gene"] == "gene"
    assert draft["tables"]["deg"]["columns"]["log2FC"] == "log2FC"
    assert draft["tables"]["deg"]["columns"]["padj"] == "padj"

    # CLI end-to-end without --has-header also succeeds
    assert cli_main(["--config", str(cfg_path), "flow", "route", "--mode", "plot", "--data", str(target_csv), "--json"]) == 0

    # Explicit --no-header forces synthetic col_1..col_N even on identifier strings
    no_hdr = sniff_table_safe(target_csv, has_header=False)
    assert no_hdr["has_header"] is False
    assert [c["name"] for c in no_hdr["columns"]] == ["col_1", "col_2", "col_3"]
    assert "gene" not in json.dumps(no_hdr, ensure_ascii=False)

    # Headerless numeric matrix auto-detects as headerless even without --no-header
    mat_csv = real_drive_dir / "matrix.csv"
    mat_csv.write_text("1.25,3.40,0.01\n2.10,0.55,0.20\n", encoding="utf-8")
    mat_info = sniff_table_safe(mat_csv)
    assert mat_info["has_header"] is False
    assert [c["name"] for c in mat_info["columns"]] == ["col_1", "col_2", "col_3"]

    # Large file > 64 KB is bounded cleanly without failing or leaking rows
    big_csv = real_drive_dir / "big_deg.csv"
    big_csv.write_text("gene,log2FC,padj\n" + ("GENE_SECRET_X,1.5,0.01\n" * 5000), encoding="utf-8")
    big_info = sniff_table_safe(big_csv)
    assert big_info["bytes_truncated"] is True
    assert big_info["has_header"] is True
    assert "GENE_SECRET_X" not in json.dumps(big_info, ensure_ascii=False)

    # A 2-row all-text HEADERLESS patient/sample list MUST NOT leak row-1 values as headers
    patients_csv = real_drive_dir / "patients.csv"
    patients_csv.write_text("Alice Smith,BRCA_stage_II\nBob Jones,LUAD_stage_I\n", encoding="utf-8")
    pinfo = sniff_table_safe(patients_csv)
    assert pinfo["has_header"] is False
    assert [c["name"] for c in pinfo["columns"]] == ["col_1", "col_2"]
    ptext = json.dumps(pinfo, ensure_ascii=False)
    assert "Alice" not in ptext and "Bob" not in ptext and "BRCA" not in ptext and "LUAD" not in ptext
    pres = route_flow(config, mode="plot", intent="火山图", data_path=patients_csv)
    pout = json.dumps(pres, ensure_ascii=False)
    assert "Alice" not in pout and "Bob" not in pout
    assert pres["table_schema"]["has_header"] is False
    assert [c["name"] for c in pres["table_schema"]["columns"]] == ["col_1", "col_2"]


def test_step1_bug5_record_method_use_and_lessons_jsonl_bridge(tmp_path: Path):
    """Step 1 Bug 5: `record-method-use` works with `01_analysis/runs`, legacy `wiki-use/_project/runs`,
    and verified project dir + run_id; `dream` & `pack` ingest `01_analysis/lessons.jsonl`."""
    config, _, _ = _setup_v59_workspace(tmp_path)

    # 1) Real research-jjd style project with `01_analysis/runs/<run_id>/receipt.json` + `01_analysis/lessons.jsonl`
    proj_a = tmp_path / "lung-sc-study"
    run_a = proj_a / "01_analysis" / "runs" / "run-001"
    run_a.mkdir(parents=True)
    (run_a / "receipt.json").write_text(
        json.dumps({"status": "completed", "method_id": "differential-expression", "implementation_id": "wilcox-py"}),
        encoding="utf-8",
    )
    (proj_a / "01_analysis" / "lessons.jsonl").write_text(
        json.dumps({
            "id": "L-001",
            "claim": "Pseudobulk avoids false positives in multi-donor lung scRNA-seq",
            "evidence_paths": ["01_analysis/runs/run-001/deg.csv"],
            "applies_to": "multi-donor scRNA-seq DEG",
            "status": "accepted",
        }) + "\n" + json.dumps({
            "id": "L-002",
            "claim": "Check ambient RNA before endothelial subclustering",
            "evidence_paths": ["01_analysis/qc_ambient.tsv"],
            "applies_to": "droplet scRNA-seq",
            "status": "pending",
        }) + "\n",
        encoding="utf-8",
    )

    record_method_use(
        config, "differential-expression", "lung-sc-study", "肺癌单细胞差异分析课题",
        project_root=proj_a, run_id="run-001", note="01_analysis 收据验证",
    )
    _, pbody_a = read_page(config.wiki_root / "projects" / "lung-sc-study.md")
    assert "run-001" in pbody_a and "01_analysis/runs" in pbody_a

    # 2) Legacy `wiki-use/_project/runs/<run_id>/receipt.json` provenance stays supported
    proj_b = tmp_path / "cohort-direct-study"
    legacy_run = proj_b / "wiki-use" / "_project" / "runs" / "step02-wilcox"
    legacy_run.mkdir(parents=True)
    (legacy_run / "receipt.json").write_text(
        json.dumps({
            "state": "succeeded", "family_id": "differential-expression",
            "implementation_id": "wilcox-py",
        }),
        encoding="utf-8",
    )
    record_method_use(
        config, "differential-expression", "cohort-direct-study", "历史路径收据课题",
        project_root=proj_b, run_id="step02-wilcox",
    )
    _, pbody_b = read_page(config.wiki_root / "projects" / "cohort-direct-study.md")
    assert "step02-wilcox" in pbody_b and "wiki-use/_project/runs" in pbody_b

    # Typo'd / missing run_id (no receipt file) MUST be rejected — no silent dir fallback
    with pytest.raises(WikiError, match="找不到 run|收据"):
        record_method_use(
            config, "differential-expression", "cohort-direct-study", "历史路径收据课题",
            project_root=proj_b, run_id="step02-typo",
        )
    proj_empty = tmp_path / "empty-dir-study"
    proj_empty.mkdir()
    with pytest.raises(WikiError, match="找不到 run|收据"):
        record_method_use(
            config, "differential-expression", "empty-dir-study", "空目录课题",
            project_root=proj_empty, run_id="run-001",
        )

    # Empty `{}` receipt and unbound method receipt MUST be rejected
    empty_run = proj_a / "01_analysis" / "runs" / "run-empty"
    empty_run.mkdir(parents=True)
    (empty_run / "receipt.json").write_text("{}", encoding="utf-8")
    with pytest.raises(WikiError, match="成功状态|status|exit_code"):
        record_method_use(
            config, "differential-expression", "lung-sc-study", "肺癌单细胞差异分析课题",
            project_root=proj_a, run_id="run-empty",
        )
    unbound_run = proj_a / "01_analysis" / "runs" / "run-unbound"
    unbound_run.mkdir(parents=True)
    (unbound_run / "receipt.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    with pytest.raises(WikiError, match="未绑定方法|family_id|method_id"):
        record_method_use(
            config, "differential-expression", "lung-sc-study", "肺癌单细胞差异分析课题",
            project_root=proj_a, run_id="run-unbound",
        )

    # exit_code=0 alone counts as explicit success (method still bound)
    exit_run = proj_a / "01_analysis" / "runs" / "run-exit0"
    exit_run.mkdir(parents=True)
    (exit_run / "receipt.json").write_text(
        json.dumps({"exit_code": 0, "method_id": "differential-expression", "implementation_id": "wilcox-py"}),
        encoding="utf-8",
    )
    record_method_use(
        config, "differential-expression", "lung-exit-study", "退出码收据课题",
        project_root=proj_a, run_id="run-exit0",
    )

    # Nonexistent project dir or failed receipt MUST still fail honestly
    with pytest.raises(WikiError, match="课题目录不存在"):
        record_method_use(
            config, "differential-expression", "missing-proj", "不存在目录",
            project_root=tmp_path / "nope", run_id="r1",
        )
    bad_run = proj_a / "01_analysis" / "runs" / "run-failed"
    bad_run.mkdir(parents=True)
    (bad_run / "receipt.json").write_text(json.dumps({"status": "failed"}), encoding="utf-8")
    with pytest.raises(WikiError, match="failed"):
        record_method_use(
            config, "differential-expression", "lung-sc-study", "肺癌单细胞差异分析课题",
            project_root=proj_a, run_id="run-failed",
        )

    # 3) `dream` and `pack` read `01_analysis/lessons.jsonl` with zero warnings
    dream_rep = consolidate_memory(config, project_roots=[proj_a])
    local_lessons = dream_rep["lesson_promotions"]["local_project_lessons"]
    assert local_lessons["scanned_roots"] == 1
    assert local_lessons["warnings"] == []
    assert any(x["id"] == "L-001" and x["evidence_count"] == 1 for x in local_lessons["accepted_candidates"])
    assert any(x["id"] == "L-002" for x in local_lessons["pending_review"])

    pack_rep = build_context_pack(config, project_id="lung-sc-study", project_root=proj_a, max_chars=4000)
    assert "Pseudobulk avoids false positives" in pack_rep["markdown"]
    assert pack_rep["warnings"] == []


def test_publish_hygiene_post_save_recovery_and_mark_ready_gate(tmp_path: Path, monkeypatch):
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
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

    # Hardcoded local paths caught in AST/R literals, while regex "/+" is NOT false-flagged
    (pdir / "src" / "00_clean_regex.py").write_text(
        'def clean(df):\n    return df["col"].str.replace("/+", "-", regex=True)\n', encoding="utf-8"
    )
    assert paper_mod._src_hygiene_errors(pdir) == []

    (pdir / "src" / "01_winroot.py").write_text("p = '\\\\synthetic\\\\raw.csv'\n", encoding="utf-8")
    (pdir / "src" / "02_unixroot.py").write_text("p = '/mnt/private/raw.csv'\n", encoding="utf-8")
    (pdir / "src" / "03_rootfile.py").write_text("p = '/report.csv'\n", encoding="utf-8")
    (pdir / "src" / "04_cnabs.py").write_text("p = '/用户/项目/数据.csv'\n", encoding="utf-8")
    (pdir / "src" / "05_home.R").write_text("df <- read.csv('C:/Users/demo/secret.csv')\n", encoding="utf-8")
    rep_abs = check_publish_readiness(config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程")
    assert rep_abs["ok"] is False
    for fn in ("01_winroot.py", "02_unixroot.py", "03_rootfile.py", "04_cnabs.py", "05_home.R"):
        assert any(fn in e for e in rep_abs["errors"]), f"missed {fn}"
        (pdir / "src" / fn).unlink()

    # Pre-existing code/existing.py preserved if save() fails before commit
    wf_dir = config.wiki_root / "methods" / "paper-demo-wf"
    (wf_dir / "code").mkdir(parents=True)
    (wf_dir / "code" / "existing.py").write_text("# pre-existing\n", encoding="utf-8")
    real_save = paper_mod.save
    monkeypatch.setattr(paper_mod, "save", lambda *a, **kw: (_ for _ in ()).throw(WikiError("pre-commit save crash")))
    with pytest.raises(WikiError, match="pre-commit save crash"):
        publish_paper_workflow(
            config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
            derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
        )
    assert (wf_dir / "code" / "existing.py").read_text(encoding="utf-8") == "# pre-existing\n"
    monkeypatch.setattr(paper_mod, "save", real_save)
    shutil.rmtree(wf_dir)

    # Post-save crash reconciliation
    real_save_paper = paper_mod._save_paper

    def fail_final_save_paper(pd, payload, **kwargs):
        if payload.get("status") == "published":
            raise WikiError("simulated post-save paper.json I/O crash")
        return real_save_paper(pd, payload, **kwargs)

    monkeypatch.setattr(paper_mod, "_save_paper", fail_final_save_paper)
    with pytest.raises(WikiError, match="post-save"):
        publish_paper_workflow(
            config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
            derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
        )
    monkeypatch.setattr(paper_mod, "_save_paper", real_save_paper)

    arch_script = wf_dir / "code" / "figures" / "fig01.R"
    orig_bytes = arch_script.read_bytes()
    arch_script.write_text("# tampered!\n", encoding="utf-8")
    assert check_publish_readiness(
        config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
    )["reconcilable_recovery"] is False

    arch_script.write_bytes(orig_bytes)
    assert publish_paper_workflow(
        config, "2026-pub", workflow_id="paper-demo-wf", title="示例文献复刻流程",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
    ) == "paper-demo-wf"
    assert paper_next(config, "2026-pub")["publish_recovery"]["status"] == "committed"

    # Missing panel-manifest.yaml blocks mark-ready on computational workflow
    with pytest.raises(WikiError, match="panel-manifest.yaml"):
        mark_ready(config, "paper-demo-wf")
    with pytest.raises(WikiError, match="panel-manifest.yaml"):
        mark_ready_many(config, ["paper-demo-wf", "draft-variant-tpl"])

    # Zero-figure signed-off workflow can mark-ready cleanly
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
    mark_ready(config, zwid)
    assert paper_next(config, "2026-zero")["stage"] == "ready"


def test_pack_paper_and_flow_route_mcp_contracts(tmp_path: Path):
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-pack", query="Pack Paper", offline=True)
    pdf = _make_pdf(tmp_path / "pk.pdf")
    fetch_paper(config, "2026-pack", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-pack", render_pages=False)
    build_plan(config, "2026-pack")

    secret = tmp_path / "top_secret.txt"
    secret.write_text("TOP_SECRET_LEAK_TOKEN_XYZ", encoding="utf-8")
    pdir, meta = _load_paper(config, "2026-pack")
    meta["workflow"] = {
        "schema_version": 1, "approvals": [],
        "figure_reviews": {"fig01": {"fig_id": "fig01", "rubric_version": pw.RUBRIC_VERSION, "verdict": "fail", "round": 1, "failed_dims": ["d1"], "revision_rules_file": str(secret)}},
    }
    _save_paper(pdir, meta)
    pack_f = build_context_pack(config, paper_id="2026-pack", role="figure", target="fig01", max_chars=2000)
    assert "TOP_SECRET_LEAK_TOKEN_XYZ" not in pack_f["markdown"]

    assert len(list_playbooks()["playbooks"]) == 3
    multi = route_flow(config, mode="auto", intent="先做差异分析，再画图出火山图", data_path=tmp_path / "missing.csv")
    assert multi["needs_clarification"] is True and multi["actions"] == []

    bad_hdr = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 12, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "plot", "has_header": "yes"}},
    })
    assert bad_hdr["result"]["isError"] is True
    conflict_hdr = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 13, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "plot", "has_header": True, "no_header": True}},
    })
    assert conflict_hdr["result"]["isError"] is True


def test_v59_deps_check_multi_round_review_and_cli_check_only(tmp_path: Path):
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-rounds", query="Multi Round Paper", offline=True)
    pdf = _make_pdf(tmp_path / "rounds.pdf", with_figures=True)
    fetch_paper(config, "2026-rounds", pdf_path=pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-rounds", render_pages=False)
    build_plan(config, "2026-rounds", include_supp=False)
    approve_gate(config, "2026-rounds", gate="plan", by="author")

    pdir = config.sources_root / "papers" / "2026-rounds"
    (pdir / "src" / "01_model.py").write_text("import json\nimport pathlib\n", encoding="utf-8")
    (pdir / "src" / "figures" / "fig01.R").write_text("library(ggplot2)\n", encoding="utf-8")
    dep_rep = deps_check(config, "2026-rounds")
    assert dep_rep["missing"] == [] and dep_rep["unknown"] == []

    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_A)

    # Round 1: fail D3 (color/encoding mismatch) -> Gate 3 remains blocked
    dims_r1 = {d: ("fail" if d == "d3" else "pass") for d in pw.RUBRIC_DIMS}
    r1 = review_figure(
        config, "2026-rounds", fig_id="fig01", dims=dims_r1, by="coord",
        side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
        note="Palette mismatch on cluster B",
    )
    assert r1["reviewed"][0]["verdict"] == "fail" and r1["reviewed"][0]["round"] == 1
    assert paper_next(config, "2026-rounds")["gates"]["visual"]["passed"] is False

    # Round 2: fix script & output, pass all D1-D6 -> Gate 3 passes and CLI publish --check-only returns 0
    (pdir / "src" / "figures" / "fig01.R").write_text("library(ggplot2)\n# fixed palette\n", encoding="utf-8")
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_B)
    r2 = review_figure(
        config, "2026-rounds", fig_id="fig01", dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
        round_num=2,
    )
    assert r2["reviewed"][0]["verdict"] == "pass" and r2["reviewed"][0]["round"] == 2
    assert cli_main([
        "--config", str(cfg_path), "paper", "publish", "2026-rounds",
        "--id", "paper-rounds-wf", "--title", "多轮视觉审查复刻流程", "--check-only", "--json",
    ]) == 0


def test_v59_mcp_paper_next_pack_dream_and_flow_auto_header(tmp_path: Path):
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-mcp", query="MCP Paper", offline=True)

    pnext = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 21, "method": "tools/call",
        "params": {"name": "rwiki_paper_next", "arguments": {"paper_id": "2026-mcp"}},
    })
    assert pnext["result"]["isError"] is False
    assert pnext["result"]["structuredContent"]["paper_id"] == "2026-mcp"

    proj_dir = tmp_path / "mcp-study"
    (proj_dir / "01_analysis").mkdir(parents=True)
    (proj_dir / "01_analysis" / "lessons.jsonl").write_text(
        json.dumps({"id": "L-MCP", "claim": "Batch-correct donor effect in harmony", "evidence_paths": ["01_analysis/umap.png"], "status": "accepted"}) + "\n",
        encoding="utf-8",
    )
    deg_csv = proj_dir / "01_analysis" / "deg.csv"
    deg_csv.write_text("gene,log2FC,padj\nMYC,3.1,0.0002\n", encoding="utf-8")

    flow_resp = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 22, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "plot", "intent": "火山图", "data_path": str(deg_csv)}},
    })
    assert flow_resp["result"]["isError"] is False
    sc = flow_resp["result"]["structuredContent"]
    assert sc["table_schema"]["has_header"] is True
    assert sc["slots"][0]["bindings_draft"]["matched_columns_count"] == 3
    assert "MYC" not in json.dumps(flow_resp, ensure_ascii=False)

    dream_resp = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 23, "method": "tools/call",
        "params": {"name": "rwiki_dream", "arguments": {"project_roots": [str(proj_dir)]}},
    })
    assert dream_resp["result"]["isError"] is False
    assert any(
        c["id"] == "L-MCP"
        for c in dream_resp["result"]["structuredContent"]["lesson_promotions"]["local_project_lessons"]["accepted_candidates"]
    )


def test_v59_headerless_mixed_na_numeric_never_leaks_row1(tmp_path: Path, capsys):
    """BLOCKER 1: A headerless clinical CSV like `Alice Smith,NA\nBob Jones,62` MUST NOT let
    typed column contrast expose row-1 strings; only the trusted-schema allowlist decides
    auto header detection, per column."""
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)

    mixed_csv = tmp_path / "mixed_clinical.csv"
    mixed_csv.write_text("Alice Smith,NA\nBob Jones,62\n", encoding="utf-8")

    info = sniff_table_safe(mixed_csv)
    assert info["has_header"] is False
    assert [c["name"] for c in info["columns"]] == ["col_1", "col_2"]
    blob = json.dumps(info, ensure_ascii=False)
    assert "Alice" not in blob and "Bob" not in blob

    res = route_flow(config, mode="plot", intent="火山图", data_path=mixed_csv)
    out = json.dumps(res, ensure_ascii=False)
    assert res["table_schema"]["has_header"] is False
    assert "Alice" not in out and "Bob" not in out

    # CLI path: exit 0 and zero row-1 text in stdout JSON
    assert cli_main(["--config", str(cfg_path), "flow", "route", "--mode", "plot",
                     "--data", str(mixed_csv), "--json"]) == 0
    cli_out = capsys.readouterr().out
    assert "Alice" not in cli_out and "Bob" not in cli_out

    # MCP path: same zero-leak guarantee
    mcp = dispatch_mcp_request(config, {
        "jsonrpc": "2.0", "id": 41, "method": "tools/call",
        "params": {"name": "rwiki_flow", "arguments": {"mode": "plot", "intent": "火山图", "data_path": str(mixed_csv)}},
    })
    mout = json.dumps(mcp, ensure_ascii=False)
    assert mcp["result"]["isError"] is False
    assert "Alice" not in mout and "Bob" not in mout
    assert mcp["result"]["structuredContent"]["table_schema"]["has_header"] is False

    # All-string headerless CSV also stays synthetic
    text_csv = tmp_path / "all_text.csv"
    text_csv.write_text("Carol White,Smith Street\nDan Black,Rose Avenue\n", encoding="utf-8")
    tinfo = sniff_table_safe(text_csv)
    assert tinfo["has_header"] is False
    assert "Carol" not in json.dumps(tinfo, ensure_ascii=False)

    # Standard DEG table still auto-detects and populates bindings_draft
    deg_csv = tmp_path / "deg.csv"
    deg_csv.write_text("gene,log2FC,padj\nTP53,2.35,0.0001\n", encoding="utf-8")
    dres = route_flow(config, mode="plot", intent="火山图", data_path=deg_csv)
    assert dres["table_schema"]["has_header"] is True
    assert dres["slots"][0]["bindings_draft"]["matched_columns_count"] == 3
    assert "TP53" not in json.dumps(dres, ensure_ascii=False)

    # Per-column allowlist: unrecognized header cell degrades to col_N, never auto-binds
    part_csv = tmp_path / "partial.csv"
    part_csv.write_text("gene,log2FC,mystery_field\nTP53,2.35,xx\n", encoding="utf-8")
    pinfo = sniff_table_safe(part_csv)
    assert pinfo["has_header"] is True
    assert [c["name"] for c in pinfo["columns"]] == ["gene", "log2FC", "col_3"]
    assert pinfo["columns"][2]["bindable"] is False
    assert "mystery_field" not in json.dumps(pinfo, ensure_ascii=False)

    # Explicit flags unchanged: --has-header keeps sanitized user-confirmed names, --no-header forces col_N
    assert sniff_table_safe(mixed_csv, has_header=True)["has_header"] is True
    nohdr = sniff_table_safe(mixed_csv, has_header=False)
    assert [c["name"] for c in nohdr["columns"]] == ["col_1", "col_2"]

    # NTFS junction / symlink-mounted data volumes still work
    real_dir = tmp_path / "real_volume"
    real_dir.mkdir()
    (real_dir / "mixed.csv").write_text("Alice Smith,NA\nBob Jones,62\n", encoding="utf-8")
    mount = tmp_path / "mounted_volume"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(mount), str(real_dir)], check=True, capture_output=True)
    else:
        mount.symlink_to(real_dir)
    jinfo = sniff_table_safe(mount / "mixed.csv")
    assert jinfo["has_header"] is False
    assert "Alice" not in json.dumps(jinfo, ensure_ascii=False)


def test_v59_gate3_rejects_repaired_and_midtruncated_pdf(tmp_path: Path, monkeypatch):
    """BLOCKER 2: Gate 3 rejects is_repaired / mid-truncated PDFs both via PyMuPDF and via the
    byte-level xref walk when pymupdf is missing; valid PDF+PNG passes without rasterization."""
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-pdf", query="PDF Gate Paper", offline=True)
    src_pdf = _make_pdf(tmp_path / "src.pdf", with_figures=True)
    fetch_paper(config, "2026-pdf", pdf_path=src_pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-pdf", render_pages=False)
    build_plan(config, "2026-pdf", include_supp=False)
    approve_gate(config, "2026-pdf", gate="plan", by="author")

    pdir = config.sources_root / "papers" / "2026-pdf"
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_A)
    good_pdf = _make_pdf(tmp_path / "fig01.pdf")
    (pdir / "runs" / "fig01.pdf").write_bytes(good_pdf.read_bytes())

    # Mid-truncated PDF: delete a mid-file slice so every xref object offset shifts
    raw = good_pdf.read_bytes()
    (pdir / "runs" / "fig01_trunc.pdf").write_bytes(raw[: len(raw) // 2] + raw[len(raw) // 2 + 200 :])
    dims = {d: "pass" for d in pw.RUBRIC_DIMS}

    # (a) PyMuPDF available: is_repaired / corrupt -> reject
    with pytest.raises(WikiError, match="PDF"):
        review_figure(
            config, "2026-pdf", fig_id="fig01", dims=dims, by="coord",
            side_by_side="review/fig01_sbs.png",
            outputs=["runs/fig01.png", "runs/fig01_trunc.pdf"],
            scripts=["src/figures/fig01.R"],
        )

    # (b) PyMuPDF unavailable + valid PNG present: byte-level xref walk still rejects
    real_import = builtins.__import__

    def block_pymupdf(name, *args, **kwargs):
        if name in ("pymupdf", "fitz"):
            raise ImportError("simulated missing pymupdf")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_pymupdf)
    with pytest.raises(WikiError, match="PDF"):
        review_figure(
            config, "2026-pdf", fig_id="fig01", dims=dims, by="coord",
            side_by_side="review/fig01_sbs.png",
            outputs=["runs/fig01.png", "runs/fig01_trunc.pdf"],
            scripts=["src/figures/fig01.R"],
        )
    # ...and the valid PDF still passes the byte-level walk without pymupdf
    review_figure(
        config, "2026-pdf", fig_id="fig01", dims=dims, by="coord",
        side_by_side="review/fig01_sbs.png",
        outputs=["runs/fig01.png", "runs/fig01.pdf"],
        scripts=["src/figures/fig01.R"],
        round_num=2,
    )
    monkeypatch.setattr(builtins, "__import__", real_import)

    # (c) valid PDF + valid PNG passes WITHOUT rasterizing (get_pixmap never called)
    monkeypatch.setattr(
        pymupdf.Page, "get_pixmap",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("get_pixmap must be skipped")),
    )
    review_figure(
        config, "2026-pdf", fig_id="fig01", dims=dims, by="coord",
        side_by_side="review/fig01_sbs.png",
        outputs=["runs/fig01.png", "runs/fig01.pdf"],
        scripts=["src/figures/fig01.R"],
        round_num=3,
    )
    assert paper_next(config, "2026-pdf")["gates"]["visual"]["passed"] is True


def test_v59_paper_next_and_approve_share_preparsed_projection(tmp_path: Path):
    """MAJOR 3: paper_next's emitted --expect-digest derives from the same pre-parsed plan.md
    projection as approve --gate plan, so the exact suggested command succeeds after manual
    scale edits; stale digests and invalid edits still fail honestly."""
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-dg", query="Digest Paper", offline=True)
    src_pdf = _make_pdf(tmp_path / "dg.pdf", with_figures=True)
    fetch_paper(config, "2026-dg", pdf_path=src_pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-dg", render_pages=False)
    build_plan(config, "2026-dg", include_supp=False)

    pdir = config.sources_root / "papers" / "2026-dg"
    plan = (pdir / "plan.md").read_text(encoding="utf-8")
    edited = plan.replace("`2500`", "`1500`")
    assert edited != plan
    (pdir / "plan.md").write_text(edited, encoding="utf-8")

    nxt = paper_next(config, "2026-dg")
    assert nxt["stage"] == "gate1_plan_approval"
    argv = list(nxt["next_action"]["argv"])
    assert argv[:4] == ["rwiki", "paper", "approve", "2026-dg"]
    cli_argv = ["--config", str(cfg_path), *argv[1:]]
    cli_argv[cli_argv.index("<作者署名>")] = "author"
    cli_argv.append("--json")
    assert cli_main(cli_argv) == 0

    meta = _load_paper(config, "2026-dg")[1]
    assert meta["scale_down_strategy"]["max_cells"] == 1500
    assert meta["plan_projection"]["scale_down_strategy"]["max_cells"] == 1500
    live_digest, _ = pw.compute_plan_digest(pdir, meta)
    assert live_digest == meta["workflow"]["approvals"][-1]["plan_digest"]
    assert paper_next(config, "2026-dg")["gates"]["plan"]["passed"] is True

    # Truly stale --expect-digest is still rejected
    with pytest.raises(WikiError, match="TOCTOU"):
        approve_gate(config, "2026-dg", gate="plan", by="author", expect_digest="deadbeef")

    # Invalid manual scale edit still raises on approve but must not crash read-only paper_next
    marker = edited.find("\n## 5.")
    bad = edited[:marker] + "\nmax_cells: abc\n" + edited[marker:]
    (pdir / "plan.md").write_text(bad, encoding="utf-8")
    assert isinstance(paper_next(config, "2026-dg"), dict)
    with pytest.raises(WikiError, match="max_cells"):
        approve_gate(config, "2026-dg", gate="plan", by="author")
    (pdir / "plan.md").write_text(edited, encoding="utf-8")
    approve_gate(config, "2026-dg", gate="plan", by="author")

    # Published workflow page default summary reflects the approved 1500 scale
    (pdir / "src" / "figures" / "fig01.R").write_text("# fig01\n", encoding="utf-8")
    (pdir / "review" / "fig01_sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig01.png").write_bytes(PNG_REAL_A)
    review_figure(
        config, "2026-dg", fig_id="fig01",
        dims={d: "pass" for d in pw.RUBRIC_DIMS}, by="coord",
        side_by_side="review/fig01_sbs.png", outputs=["runs/fig01.png"], scripts=["src/figures/fig01.R"],
    )
    wid = publish_paper_workflow(
        config, "2026-dg", workflow_id="paper-dg-wf", title="摘要统一测试流程",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
    )
    body = (config.wiki_root / "methods" / f"{wid}.md").read_text(encoding="utf-8")
    assert "1500" in body


def test_v59_paper_exclude_cli_and_gate_flow(tmp_path: Path, capsys, monkeypatch):
    """rwiki paper exclude writes workflow.exclusions atomically, shrinks target_figures with zero stale_reasons,
    flows cleanly into paper next -> approve --gate plan -> Gate 3, supports idempotent update & --undo, and rejects invalid args."""
    config, cfg_path, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-excl", query="Exclude CLI Paper", offline=True)
    src_pdf = tmp_path / "excl.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (50, 50),
        "Single-cell demo paper\n\nMethods\n\n"
        "For single-cell RNA-seq analysis, counts from GSE999999 were processed with Seurat, UMAP, "
        "and Wilcoxon differential expression.\n\n"
        "Figure 1: Single-cell UMAP clustering and differential expression volcano.\n"
        "Figure 2: External validation cohort ROC and survival analysis.\n"
        "Supplementary Figure 1: Pathway enrichment comparison.\n",
        fontsize=9,
    )
    doc.save(str(src_pdf))
    doc.close()
    fetch_paper(config, "2026-excl", pdf_path=src_pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-excl", render_pages=False)
    build_plan(config, "2026-excl", include_supp=True)

    before = paper_next(config, "2026-excl")
    assert before["stale_reasons"] == []
    assert before["gates"]["visual"]["target_figures"] == ["fig01", "fig02", "sfig01"]
    rev0 = before["revision"]
    digest0 = before["gates"]["plan"]["digest"]

    # 1. Negative checks: unknown fig_id, empty/missing --reason, empty --code, stale revision
    assert cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig99", "--reason", "missing"]) == 1
    assert cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig99", "--undo"]) == 1
    assert cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig02"]) == 1
    assert cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig02", "--reason", "   "]) == 1
    assert cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig02", "--reason", "ok", "--code", "  "]) == 1
    with pytest.raises(WikiError, match="revision"):
        exclude_figure(config, "2026-excl", fig_id="fig02", reason="bad rev", expect_revision=rev0 + 99)
    capsys.readouterr()

    # 2. Exclude fig02 via CLI -> revision bumps, target_figures 3 -> 2, stale_reasons == []
    rc = cli_main([
        "--config", str(cfg_path), "paper", "exclude", "2026-excl",
        "--fig", "fig02", "--reason", "Wet-lab western blot only", "--by", "author", "--json",
    ])
    assert rc == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["action"] == "excluded"
    assert out1["revision"] == rev0 + 1
    assert out1["record"]["fig_id"] == "fig02"
    assert out1["record"]["code"] == "excluded_unreproducible"
    assert out1["target_figures"] == ["fig01", "sfig01"]

    nxt1 = paper_next(config, "2026-excl")
    assert nxt1["stale_reasons"] == []
    assert nxt1["gates"]["visual"]["target_figures"] == ["fig01", "sfig01"]
    assert nxt1["gates"]["plan"]["digest"] != digest0

    # 3. Idempotent update on the same fig_id updates code/reason in place without duplicates
    rc2 = cli_main([
        "--config", str(cfg_path), "paper", "exclude", "2026-excl",
        "--fig", "fig02", "--reason", "Confirmed wet-lab IHC/WB", "--code", "excluded_wet_lab", "--by", "author", "--json",
    ])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["action"] == "updated"
    assert out2["revision"] == rev0 + 2
    assert len(out2["exclusions"]) == 1
    assert out2["exclusions"][0]["code"] == "excluded_wet_lab"

    # 4. Run exact approve --gate plan command emitted by paper next -> passes on first try
    nxt2 = paper_next(config, "2026-excl")
    assert nxt2["stale_reasons"] == []
    assert nxt2["stage"] == "gate1_plan_approval"
    argv = list(nxt2["next_action"]["argv"])
    assert argv[:4] == ["rwiki", "paper", "approve", "2026-excl"]
    assert "--expect-revision" in argv and "--expect-digest" in argv
    cli_argv = ["--config", str(cfg_path), *argv[1:]]
    cli_argv[cli_argv.index("<作者署名>")] = "author"
    cli_argv.append("--json")
    assert cli_main(cli_argv) == 0
    capsys.readouterr()

    after_g1 = paper_next(config, "2026-excl")
    assert after_g1["gates"]["plan"]["passed"] is True
    assert after_g1["stale_reasons"] == []

    # 4b. Identical retry across seconds after Gate 1 approval is a strict no-op (keeps at, revision, digest, Gate 1 approved)
    orig_at = out2["exclusions"][0]["at"]
    rev_g1 = after_g1["revision"]
    digest_g1 = after_g1["gates"]["plan"]["digest"]
    monkeypatch.setattr(pw, "_now_iso", lambda: "2099-01-01T00:00:00+00:00")
    rc_noop = cli_main([
        "--config", str(cfg_path), "paper", "exclude", "2026-excl",
        "--fig", "fig02", "--reason", "Confirmed wet-lab IHC/WB", "--code", "excluded_wet_lab", "--by", "author", "--json",
    ])
    assert rc_noop == 0
    out_noop = json.loads(capsys.readouterr().out)
    assert out_noop["changed"] is False
    assert out_noop["revision"] == rev_g1
    assert out_noop["record"]["at"] == orig_at
    after_noop = paper_next(config, "2026-excl")
    assert after_noop["gates"]["plan"]["status"] == "approved"
    assert after_noop["gates"]["plan"]["passed"] is True
    assert after_noop["gates"]["plan"]["digest"] == digest_g1
    assert after_noop["stale_reasons"] == []

    # 5. Gate 3 passes by reviewing only remaining target figures (fig01 & sfig01); fig02 is not required
    pdir = config.sources_root / "papers" / "2026-excl"
    dims = {d: "pass" for d in pw.RUBRIC_DIMS}
    for fid in ("fig01", "sfig01"):
        (pdir / "src" / "figures" / f"{fid}.R").write_text(f"# {fid}\n", encoding="utf-8")
        (pdir / "review" / f"{fid}_sbs.png").write_bytes(PNG_REAL_A)
        (pdir / "runs" / f"{fid}.png").write_bytes(PNG_REAL_A)
        review_figure(
            config, "2026-excl", fig_id=fid, dims=dims, by="coord",
            side_by_side=f"review/{fid}_sbs.png", outputs=[f"runs/{fid}.png"], scripts=[f"src/figures/{fid}.R"],
        )
    after_g3 = paper_next(config, "2026-excl")
    assert after_g3["gates"]["visual"]["passed"] is True
    assert after_g3["gates"]["visual"]["target_figures"] == ["fig01", "sfig01"]

    # 6. --undo restores fig02 into target_figures (and honestly invalidates Gate 1 & Gate 3)
    rc_undo = cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig02", "--undo", "--json"])
    assert rc_undo == 0
    undo_out = json.loads(capsys.readouterr().out)
    assert undo_out["action"] == "undo"
    assert undo_out["changed"] is True
    assert undo_out["exclusions"] == []
    assert undo_out["target_figures"] == ["fig01", "fig02", "sfig01"]

    after_undo = paper_next(config, "2026-excl")
    assert after_undo["gates"]["visual"]["target_figures"] == ["fig01", "fig02", "sfig01"]
    assert after_undo["gates"]["visual"]["passed"] is False
    assert after_undo["gates"]["plan"]["status"] == "stale"

    # Second --undo is an idempotent no-op
    rc_undo2 = cli_main(["--config", str(cfg_path), "paper", "exclude", "2026-excl", "--fig", "fig02", "--undo", "--json"])
    assert rc_undo2 == 0
    undo_out2 = json.loads(capsys.readouterr().out)
    assert undo_out2["changed"] is False
    assert undo_out2["revision"] == undo_out["revision"]


def test_v59_review_figure_sfig_short_prefix_binding_and_guards(tmp_path: Path):
    """Gate 3 accepts unambiguous short-prefix scripts (sfig01.R / sfig01_*.R) for source-qualified
    supplementary fig_ids (e.g. sfig01-41698-2026-1774-moesm1-e) while rejecting cross-figure binding,
    main/supp confusion, multi-source prefix ambiguity, and helper-only scripts."""
    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-sfig", query="Sfig Prefix Paper", offline=True)
    src_pdf = _make_pdf(tmp_path / "main.pdf", with_figures=True)
    fetch_paper(config, "2026-sfig", pdf_path=src_pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-sfig", render_pages=False)
    build_plan(config, "2026-sfig", include_supp=True)

    pdir, meta = _load_paper(config, "2026-sfig")
    sfig1_id = "sfig01-41698-2026-1774-moesm1-e"
    sfig2_id = "sfig02-41698-2026-1774-moesm1-e"
    meta["figures"] = [
        {"figure": "Figure 1", "kind": "main", "fig_id": "fig01", "source_file": "paper.pdf", "legend_excerpt": "Main 1"},
        {"figure": "Supplementary Figure 1", "kind": "supplementary", "fig_id": sfig1_id, "source_file": "41698_2026_1774_MOESM1_ESM.pdf", "legend_excerpt": "Supp 1"},
        {"figure": "Supplementary Figure 2", "kind": "supplementary", "fig_id": sfig2_id, "source_file": "41698_2026_1774_MOESM1_ESM.pdf", "legend_excerpt": "Supp 2"},
    ]
    _save_paper(pdir, meta, expected_revision=meta["revision"])
    (pdir / "plan.md").write_text(
        f"# Sfig Prefix Paper\n\n## 4. Target Figures\n<!-- plan-a-gate1-schema: v1 -->\n"
        f"| fig_id | replicated_panels | total_panels | compact_layout_note |\n|---|---:|---:|---|\n"
        f"| fig01 | 1 | 1 | ok |\n| {sfig1_id} | 1 | 1 | ok |\n| {sfig2_id} | 1 | 1 | ok |\n",
        encoding="utf-8",
    )
    approve_gate(config, "2026-sfig", gate="plan", by="author")

    fig_dir = pdir / "src" / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    for name in ("fig01.R", "sfig01.R", "sfig01_panels.R", "sfig02.R", "theme_npj_po.R", "sfig01-moesm1.R", "sfig01-moesm2.R"):
        (fig_dir / name).write_text(f"# {name}\n", encoding="utf-8")
    (pdir / "review" / "sbs.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "out.png").write_bytes(PNG_REAL_A)
    dims = {d: "pass" for d in pw.RUBRIC_DIMS}

    # Positive: unambiguous short prefix sfig01.R (with shared theme) and sfig01_panels.R pass
    review_figure(
        config, "2026-sfig", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        scripts=["src/figures/sfig01.R", "src/figures/theme_npj_po.R"],
    )
    review_figure(
        config, "2026-sfig", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        scripts=["src/figures/sfig01_panels.R"], round_num=2,
    )

    # Negative 1: cross-figure binding (sfig02.R -> sfig01-...) rejected
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-sfig", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/sfig02.R"], round_num=3,
        )

    # Negative 2: main/supp confusion (fig01.R -> sfig01-..., and sfig01.R -> fig01) both rejected
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-sfig", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/fig01.R"], round_num=3,
        )
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-sfig", fig_id="fig01", dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/sfig01.R"],
        )

    # Negative 4: shared theme helper only rejected
    with pytest.raises(WikiError, match="专属绘图脚本|共享主题"):
        review_figure(
            config, "2026-sfig", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/theme_npj_po.R"], round_num=3,
        )

    # Negative 3: two targets sharing sfig01 prefix (sfig01-moesm1 & sfig01-moesm2) -> generic sfig01.R rejected, disambiguated passes
    pdir, meta = _load_paper(config, "2026-sfig")
    meta["figures"] = [
        {"figure": "Supplementary Figure 1", "kind": "supplementary", "fig_id": "sfig01-moesm1", "source_file": "moesm1.pdf", "legend_excerpt": "M1"},
        {"figure": "Supplementary Figure 1", "kind": "supplementary", "fig_id": "sfig01-moesm2", "source_file": "moesm2.pdf", "legend_excerpt": "M2"},
    ]
    _save_paper(pdir, meta, expected_revision=meta["revision"])

    with pytest.raises(WikiError, match="歧义"):
        review_figure(
            config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/sfig01.R"],
        )
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/sfig01-moesm2.R"],
        )
    review_figure(
        config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        scripts=["src/figures/sfig01-moesm1.R"],
    )

    # T4-R2: Even after sfig01-moesm2 is excluded via paper exclude, binding sfig01-moesm2.R to
    # sfig01-moesm1 must still be rejected, while generic sfig01.R and sfig01-moesm1.R pass
    exclude_figure(config, "2026-sfig", fig_id="sfig01-moesm2", reason="Excluded duplicate source", by="author")
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
            side_by_side="review/sbs.png", outputs=["runs/out.png"],
            scripts=["src/figures/sfig01-moesm2.R"], round_num=2,
        )
    review_figure(
        config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        scripts=["src/figures/sfig01.R"], round_num=2,
    )
    review_figure(
        config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        scripts=["src/figures/sfig01-moesm1.R"], round_num=3,
    )
    # --no-scripts-reason reuses the same matcher: when only excluded sfig01-moesm2.R remains on disk, it does not falsely block sfig01-moesm1
    for nm in ("sfig01.R", "sfig01_panels.R", "sfig01-moesm1.R"):
        (fig_dir / nm).unlink()
    review_figure(
        config, "2026-sfig", fig_id="sfig01-moesm1", dims=dims, by="Reviewer-QA",
        side_by_side="review/sbs.png", outputs=["runs/out.png"],
        no_scripts_reason="only excluded peer script remains", round_num=4,
    )


def test_v59_panel_by_panel_workflow_unreviewed_scan_publish_and_unc_hygiene(tmp_path: Path):
    """Per-panel src/panels/<fig>/ workflow: scaffold creates src/panels & review/panels, Gate 3 binds
    atomic panel scripts + composer + theme, short-prefix sfig panels work while blocking excluded/cross-figure
    bindings, missing panel scripts populate unreviewed_figure_scripts, publish syncs src/panels/ -> code/panels/,
    and path hygiene avoids false positives on R regex/unicode escapes while still blocking real local/UNC paths."""
    import rwiki.paper as paper_mod

    config, _, _ = _setup_v59_workspace(tmp_path)
    trace_paper(config, paper_id="2026-pnl", query="Panel Workflow Paper", offline=True)
    pdir = config.sources_root / "papers" / "2026-pnl"
    assert (pdir / "src" / "panels").is_dir()
    assert (pdir / "review" / "panels").is_dir()

    src_pdf = _make_pdf(tmp_path / "pnl.pdf", with_figures=True)
    fetch_paper(config, "2026-pnl", pdf_path=src_pdf, clone_repo=False)
    parse_paper_pdf(config, "2026-pnl", render_pages=False)
    build_plan(config, "2026-pnl", include_supp=True)

    pdir, meta = _load_paper(config, "2026-pnl")
    sfig1_id = "sfig01-41698-2026-1774-moesm1-e"
    sfig1_excl = "sfig01-41698-2026-1774-moesm2-e"
    meta["figures"] = [
        {"figure": "Figure 3", "kind": "main", "fig_id": "fig03", "source_file": "paper.pdf", "legend_excerpt": "Fig 3"},
        {"figure": "Supplementary Figure 1", "kind": "supplementary", "fig_id": sfig1_id, "source_file": "moesm1.pdf", "legend_excerpt": "Supp 1A"},
        {"figure": "Supplementary Figure 1", "kind": "supplementary", "fig_id": sfig1_excl, "source_file": "moesm2.pdf", "legend_excerpt": "Supp 1B"},
    ]
    _save_paper(pdir, meta, expected_revision=meta["revision"])
    (pdir / "plan.md").write_text(
        f"# Panel Workflow Paper\n\n## 4. Target Figures\n<!-- plan-a-gate1-schema: v1 -->\n"
        f"| fig_id | replicated_panels | total_panels | compact_layout_note |\n|---|---:|---:|---|\n"
        f"| fig03 | 1 | 1 | ok |\n| {sfig1_id} | 1 | 1 | ok |\n| {sfig1_excl} | 1 | 1 | ok |\n",
        encoding="utf-8",
    )
    exclude_figure(config, "2026-pnl", fig_id=sfig1_excl, reason="Excluded duplicate supp source", by="author")
    approve_gate(config, "2026-pnl", gate="plan", by="author")

    # Populate src/panels/ + src/figures/ including R regex & unicode literals that must NOT false-trigger UNC check
    (pdir / "src" / "panels" / "fig03").mkdir(parents=True, exist_ok=True)
    (pdir / "src" / "panels" / "sfig01").mkdir(parents=True, exist_ok=True)
    (pdir / "src" / "panels" / sfig1_excl).mkdir(parents=True, exist_ok=True)
    (pdir / "src" / "panels" / "fig03" / "fig03_A.R").write_text(
        'lbl <- gsub("([a-z])", "\\\\1", x)\n'
        'lbl2 <- gsub("\\\\+", " ", lbl)\n'
        'ylab <- "\\u0394 log2FC"\n',
        encoding="utf-8",
    )
    (pdir / "src" / "panels" / "fig03" / "fig03_D.R").write_text("# fig03 panel D\n", encoding="utf-8")
    (pdir / "src" / "panels" / "sfig01" / "sfig01_C.R").write_text("# sfig01 panel C\n", encoding="utf-8")
    (pdir / "src" / "panels" / sfig1_excl / "sfig01_C.R").write_text("# excluded source panel C\n", encoding="utf-8")
    (pdir / "src" / "figures" / "compose_fig03.py").write_text("# lossless PyMuPDF composer\n", encoding="utf-8")
    (pdir / "src" / "figures" / "theme_tokens.R").write_text("# shared tokens\n", encoding="utf-8")
    (pdir / "src" / "figures" / "panel_spec.yaml").write_text("figure: fig03\npanels: [A, D]\n", encoding="utf-8")
    (pdir / "review" / "panels" / "fig03_contact_sheet.png").write_bytes(PNG_REAL_A)
    (pdir / "review" / "panels" / "sfig01_contact_sheet.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "fig03.png").write_bytes(PNG_REAL_A)
    (pdir / "runs" / "sfig01.png").write_bytes(PNG_REAL_A)
    dims = {d: "pass" for d in pw.RUBRIC_DIMS}

    # 1. UNC / escape hygiene: R regex "\\1", "\\+", "\u0394" clean; real E:/foo & \\server\share strictly rejected
    assert paper_mod._src_hygiene_errors(pdir) == []
    assert paper_mod._is_local_abs_path_literal(r"\\1") is False
    assert paper_mod._is_local_abs_path_literal(r"\\+") is False
    assert paper_mod._is_local_abs_path_literal(r"\u0394") is False
    assert paper_mod._is_local_abs_path_literal(r"\u0394 log2FC") is False
    assert paper_mod._is_local_abs_path_literal("https://example.org/share/data.csv") is False
    assert paper_mod._is_local_abs_path_literal("E:/foo") is True
    assert paper_mod._is_local_abs_path_literal(r"\\server\share") is True
    assert paper_mod._is_local_abs_path_literal(r"\\server\Lab Share\data.csv") is True
    assert paper_mod._is_local_abs_path_literal(r"\\\\server\\Lab Share\\data.csv") is True
    assert paper_mod._is_local_abs_path_literal("//server/share/data.csv") is True
    assert paper_mod._is_local_abs_path_literal("//server/Lab Share/data.csv") is True
    assert paper_mod._is_local_abs_path_literal(r"\\server\share\nested\dir\file.csv") is True
    assert paper_mod._is_local_abs_path_literal(r"\\\\server\\share\\nested\\data.csv") is True
    assert paper_mod._is_local_abs_path_literal(r"\Users\alice\project\data.csv") is True

    for fname, snippet in (
        ("fig03_bad_unc.R", 'p <- "\\\\\\\\server\\\\share\\\\data.csv"\n'),
        ("fig03_bad_unc_space.R", 'p <- "\\\\\\\\server\\\\Lab Share\\\\data.csv"\n'),
        ("fig03_bad_unc_slash.R", 'p <- "//server/share/data.csv"\n'),
        ("fig03_bad_unc_py.py", 'p = r"\\\\server\\Lab Share\\data.csv"\n'),
        ("fig03_bad_drv.R", 'p <- "E:/foo/bar.csv"\n'),
    ):
        fp_bad = pdir / "src" / "panels" / "fig03" / fname
        fp_bad.write_text(snippet, encoding="utf-8")
        assert any(fname in e for e in paper_mod._src_hygiene_errors(pdir)), f"missed {fname}"
        fp_bad.unlink()

    # 2. Binding excluded peer panel dir to active sfig01 is strictly rejected (alone or mixed)
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-pnl", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
            scripts=[f"src/panels/{sfig1_excl}/sfig01_C.R"],
        )
    with pytest.raises(WikiError, match="其他目标图"):
        review_figure(
            config, "2026-pnl", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
            scripts=["src/panels/sfig01/sfig01_C.R", f"src/panels/{sfig1_excl}/sfig01_C.R"],
        )
    # --no-scripts-reason cannot bypass existing src/panels/fig03/ scripts
    with pytest.raises(WikiError, match="专属绘图脚本"):
        review_figure(
            config, "2026-pnl", fig_id="fig03", dims=dims, by="Reviewer-QA",
            side_by_side="review/panels/fig03_contact_sheet.png", outputs=["runs/fig03.png"],
            no_scripts_reason="trying to skip",
        )

    # 3. Short-prefix panel script src/panels/sfig01/sfig01_C.R passes for unique active sfig01-41698-...
    review_figure(
        config, "2026-pnl", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
        side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
        scripts=["src/panels/sfig01/sfig01_C.R", "src/figures/theme_tokens.R"],
    )

    # 4. Omitting fig03_D.R triggers unreviewed_figure_scripts & blocks Gate 3
    review_figure(
        config, "2026-pnl", fig_id="fig03", dims=dims, by="Reviewer-QA",
        side_by_side="review/panels/fig03_contact_sheet.png", outputs=["runs/fig03.png"],
        scripts=["src/panels/fig03/fig03_A.R", "src/figures/compose_fig03.py", "src/figures/theme_tokens.R"],
    )
    g3_missing = paper_next(config, "2026-pnl")["gates"]["visual"]
    assert g3_missing["passed"] is False
    assert g3_missing["unreviewed_figure_scripts"] == ["src/panels/fig03/fig03_D.R"]
    assert g3_missing["per_figure"]["fig03"]["status"] == "stale"

    # 5. Binding all atomic panel scripts + composer + theme passes Gate 3 with zero unreviewed_figure_scripts
    review_figure(
        config, "2026-pnl", fig_id="fig03", dims=dims, by="Reviewer-QA",
        side_by_side="review/panels/fig03_contact_sheet.png", outputs=["runs/fig03.png"],
        scripts=[
            "src/panels/fig03/fig03_A.R",
            "src/panels/fig03/fig03_D.R",
            "src/figures/compose_fig03.py",
            "src/figures/theme_tokens.R",
        ],
        round_num=2,
    )
    g3_ok = paper_next(config, "2026-pnl")["gates"]["visual"]
    assert g3_ok["passed"] is True
    assert g3_ok["unreviewed_figure_scripts"] == []

    # 6. Publish auto-syncs src/panels/ -> methods/<wf>/code/panels/ plus composer, theme_tokens.R, panel_spec.yaml
    wid = publish_paper_workflow(
        config, "2026-pnl", workflow_id="paper-pnl-wf", title="逐面板无损矢量工作流测试",
        derived_methods=["differential-expression"], derived_templates=["deg-volcano"],
    )
    wf_dir = config.wiki_root / "methods" / wid
    assert (wf_dir / "code" / "panels" / "fig03" / "fig03_A.R").is_file()
    assert (wf_dir / "code" / "panels" / "fig03" / "fig03_D.R").is_file()
    assert (wf_dir / "code" / "panels" / "sfig01" / "sfig01_C.R").is_file()
    assert (wf_dir / "code" / "figures" / "compose_fig03.py").is_file()
    assert (wf_dir / "code" / "figures" / "theme_tokens.R").is_file()
    assert (wf_dir / "code" / "figures" / "panel_spec.yaml").is_file()
    sm = json.loads((wf_dir / "source" / "source-manifest.json").read_text(encoding="utf-8"))
    assert "panels/fig03/fig03_A.R" in sm["archived_panel_files"]
    assert "panels/fig03/fig03_D.R" in sm["archived_panel_files"]
    assert "panels/sfig01/sfig01_C.R" in sm["archived_panel_files"]

    # 7. T4-R2 MAJOR 1: When two active sfig01 sources coexist, ambiguous src/panels/sfig01/sfig01_B.R
    # must be rejected even when mixed with a disambiguated composer, AND flagged in unreviewed_figure_scripts!
    exclude_figure(config, "2026-pnl", fig_id=sfig1_excl, undo=True)
    approve_gate(config, "2026-pnl", gate="plan", by="author")
    (pdir / "src" / "figures" / f"compose_{sfig1_id}.py").write_text("# m1 composer\n", encoding="utf-8")
    (pdir / "src" / "figures" / f"compose_{sfig1_excl}.py").write_text("# m2 composer\n", encoding="utf-8")
    (pdir / "src" / "panels" / "sfig01" / "sfig01_B.R").write_text("# ambiguous panel B\n", encoding="utf-8")
    with pytest.raises(WikiError, match="歧义"):
        review_figure(
            config, "2026-pnl", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
            side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
            scripts=[f"src/figures/compose_{sfig1_id}.py", "src/panels/sfig01/sfig01_B.R"],
            round_num=2,
        )
    # Binding disambiguated composers while leaving ambiguous src/panels/sfig01/sfig01_B.R on disk blocks Gate 3
    review_figure(
        config, "2026-pnl", fig_id=sfig1_id, dims=dims, by="Reviewer-QA",
        side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
        scripts=[f"src/figures/compose_{sfig1_id}.py"], round_num=2,
    )
    review_figure(
        config, "2026-pnl", fig_id=sfig1_excl, dims=dims, by="Reviewer-QA",
        side_by_side="review/panels/sfig01_contact_sheet.png", outputs=["runs/sfig01.png"],
        scripts=[f"src/figures/compose_{sfig1_excl}.py", f"src/panels/{sfig1_excl}/sfig01_C.R"],
    )
    g3_ambig = paper_next(config, "2026-pnl")["gates"]["visual"]
    assert g3_ambig["passed"] is False
    assert "src/panels/sfig01/sfig01_B.R" in g3_ambig["unreviewed_figure_scripts"]
    assert g3_ambig["per_figure"][sfig1_id]["status"] == "stale"
    assert g3_ambig["per_figure"][sfig1_excl]["status"] == "stale"
    # Removing the ambiguous generic directory restores clean Gate 3 PASS for both disambiguated sources
    shutil.rmtree(pdir / "src" / "panels" / "sfig01")
    g3_clean = paper_next(config, "2026-pnl")["gates"]["visual"]
    assert g3_clean["passed"] is True
    assert g3_clean["unreviewed_figure_scripts"] == []
