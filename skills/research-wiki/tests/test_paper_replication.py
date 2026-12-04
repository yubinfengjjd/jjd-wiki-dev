"""Tests for rwiki paper replication pipeline (trace -> fetch -> parse -> plan -> publish)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf
import pytest

from rwiki.acceptance import record_acceptance
from rwiki.cli import main as cli_main
from rwiki.config import Config
from rwiki.errors import WikiError
from rwiki.lint import lint
from rwiki.pages import read_page, write_page
from rwiki.paper import (
    _extract_captions,
    build_plan,
    extract_identifiers,
    fetch_paper,
    paper_status,
    parse_paper_pdf,
    publish_paper_workflow,
    trace_paper,
)
from rwiki.store import init, save


def _setup_workspace(tmp_path: Path):
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    gallery.mkdir()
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
        Path("Rscript"),
        8765,
        sources_root=tmp_path / "sources",
        work_root=tmp_path / "work",
    )
    init(config)
    write_page(
        wiki / "methods" / "differential-expression.md",
        {
            "type": "method",
            "id": "differential-expression",
            "title": "差异表达分析",
            "status": "ready",
            "method_kind": "analysis",
            "tags": ["single-cell"],
            "data_domains": ["single-cell"],
            "purposes": ["差异与功能分析"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test Ref 2026"],
            "favorite": False,
            "summary": "差异表达检验。",
            "data_contract": {"input": "矩阵", "output": "deg"},
        },
        "# 差异表达分析\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
        "## 用途\n测试。\n\n## 适用\n单细胞。\n\n## 不适用\n无。\n\n"
        "## 输入\n无。\n\n## 怎么做\n步骤。\n\n## 代码\n无。\n\n"
        "## 输出\n无。\n\n## 知识关联检查\n无图原因：测试。\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    save(config, "init paper workspace")
    record_acceptance(config, wiki / "methods" / "differential-expression.md")
    save(config, "record method acceptance")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "wiki_root": str(wiki),
                "gallery_root": str(gallery),
                "taxonomy": str(taxonomy),
                "python_exe": sys.executable,
                "rscript_exe": "Rscript",
                "port": 8765,
                "sources_root": str(tmp_path / "sources"),
                "work_root": str(tmp_path / "work"),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return config, cfg_path


def _create_sample_paper_pdf(dest: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    text = (
        "Single-cell co-expression atlas in hypothalamic neurons\n\n"
        "Methods\n\n"
        "Mice were housed in groups and xenograft tumors were measured for\n"
        "Western blot and IHC validation.\n\n"
        "For single-cell RNA-seq analysis, raw counts from GSE212345 were processed\n"
        "with Seurat v4 using NormalizeData, PCA, UMAP, and FindClusters.\n\n"
        "Co-expression modules were identified via hdWGCNA and WGCNA soft power\n"
        "thresholding, followed by enrichR pathway enrichment and Wilcoxon\n"
        "differential expression testing.\n\n"
        "Data and Code Availability\n\n"
        "Analysis scripts are publicly available at\n"
        "https://github.com/example-lab/scrna-hdwgcna-paper and GSE212345.\n\n"
        "Figure 1: Single-cell UMAP clustering and hdWGCNA sphere network of modules.\n"
        "Figure 2: Western blot validation and mouse tumor growth curves.\n"
        "Supplementary Figure 1: Pathway enrichment comparison across modules.\n"
    )
    page.insert_text((50, 50), text, fontsize=9)
    doc.save(str(dest))
    doc.close()
    return dest


def test_extract_identifiers():
    found = extract_identifiers(
        "Reference DOI 10.1038/s41467-021-21246-9 PMID: 33589633 PMC7884775 "
        "code at https://github.com/sqjin/CellChat and data GSE123456."
    )
    assert found["dois"] == ["10.1038/s41467-021-21246-9"]
    assert found["pmids"] == ["33589633"]
    assert found["pmcids"] == ["PMC7884775"]
    assert found["repo_urls"] == ["https://github.com/sqjin/CellChat"]
    assert found["data_accessions"] == ["GSE123456"]


def test_extract_identifiers_strips_zero_width_chars_in_repo_urls():
    raw = (
        "The R and python codes used in this study are available in GitHub ("
        "\u200bh\u200bt\u200bt\u200bp\u200bs\u200b:\u200b/\u200b/\u200bg\u200bi\u200bt\u200bh\u200b\n"
        "u\u200bb\u200b.\u200bc\u200bo\u200bm\u200b/\u200bh\u200bm\u200bu\u200bd\u200bd\u200b3\u200b3\u200b-"
        "\u200bl\u200ba\u200bb\u200b/\u200ba\u200br\u200bt\u200bh\u200br\u200bi\u200bt\u200bi\u200bs). "
        "Mirror: \ufeffhttps://git\u200chub\u200d.com/example-lab/mirror-repo."
    )
    found = extract_identifiers(raw)
    assert found["repo_urls"] == [
        "https://github.com/hmudd33-lab/arthritis",
        "https://github.com/example-lab/mirror-repo",
    ]


def test_extract_captions_bmc_unicode_space_and_no_prose_false_positive():
    lines = [
        "as shown in Fig. 1A, myeloid clusters separate cleanly.",
        "Fig. 1A shows the UMAP distribution of peripheral blood cells.",
        "Fig. 2B, C confirm the differential expression trend.",
        "Fig. 1 (See legend on next page.)",
        "Fig. 1\u2002 A single-cell atlas of peripheral blood and synovium in arthritis.",
        "Fig. 2\u2003Transcriptional diversity of peripheral blood myeloid cells.",
        "Fig. 3\u00a0Spatial profiling of arthritis synovial tissue.",
        "Figure 4: Classical punctuated caption still works.",
        "Supplementary Figure 1: Pathway enrichment comparison.",
    ]
    caps = _extract_captions(lines, source_kind="main", source_file="paper.pdf")
    assert [(c["figure"], c["kind"]) for c in caps] == [
        ("Fig. 1", "main"),
        ("Fig. 2", "main"),
        ("Fig. 3", "main"),
        ("Figure 4", "main"),
        ("Supplementary Figure 1", "supplementary"),
    ]
    assert "A single-cell atlas" in caps[0]["text"]


def test_paywall_fetch_blocks_honestly_and_user_pdf_flow_succeeds(tmp_path: Path, monkeypatch):
    config, cfg_path = _setup_workspace(tmp_path)

    post_file = tmp_path / "wechat_post.md"
    post_file.write_text(
        "本文解读经典单细胞研究 https://github.com/example-lab/scrna-hdwgcna-paper DOI: 10.1016/j.crmeth.2023.100511",
        encoding="utf-8",
    )
    meta = trace_paper(
        config,
        paper_id="2023-example-hdwgcna",
        query="Single-cell co-expression atlas",
        source_text_path=post_file,
        offline=True,
    )
    assert meta["paper_id"] == "2023-example-hdwgcna"
    assert meta["doi"] == "10.1016/j.crmeth.2023.100511"
    assert "https://github.com/example-lab/scrna-hdwgcna-paper" in meta["repo_urls"]

    # Attempting remote OA fetch with no OA link or blocked HTTP must raise WikiError & mark blocked_paywall
    with pytest.raises(WikiError, match="无法直接下载公开 OA PDF"):
        fetch_paper(config, "2023-example-hdwgcna", clone_repo=False)
    blocked = paper_status(config, "2023-example-hdwgcna")
    assert blocked["status"] == "blocked_paywall"

    # Provide valid local PDF + supplementary file (skip network git clone in offline test)
    sample_pdf = _create_sample_paper_pdf(tmp_path / "source_paper.pdf")
    supp_doc = tmp_path / "supp_methods.txt"
    supp_doc.write_text(
        "Supplementary Methods\n\n"
        "Differential expression Wilcoxon parameters and enrichR pathway database setup.\n"
        "Supplementary Figure 2: Mouse subcutaneous xenograft growth (excluded wet-lab).\n",
        encoding="utf-8",
    )
    fetched = fetch_paper(
        config,
        "2023-example-hdwgcna",
        pdf_path=sample_pdf,
        supp_paths=[supp_doc],
        clone_repo=False,
    )
    assert fetched["status"] == "fetched"
    assert fetched["pdf_sha256"]
    assert len(fetched["supp_files"]) == 1

    # Add a local replication script into src/ to test dual local+wiki archival
    paper_dir = config.sources_root / "papers" / "2023-example-hdwgcna"
    (paper_dir / "src" / "01_hdwgcna_step.R").write_text("# step 1\n", encoding="utf-8")

    # Parse PDF + supp: separates wet-lab vs computational, detects GSE212345, renders pages, builds step_supp_map.json
    parsed = parse_paper_pdf(config, "2023-example-hdwgcna", render_pages=True)
    assert parsed["status"] == "parsed"
    assert "GSE212345" in parsed["data_accessions"]
    assert parsed["parsed_summary"]["excluded_wet_lab_chunks"] >= 1
    assert parsed["parsed_summary"]["computational_chunks"] >= 1
    assert parsed["parsed_summary"]["supp_files_parsed"] == 1
    assert parsed["parsed_summary"]["rendered_pages"] == 1
    assert (paper_dir / "extracted" / "step_supp_map.json").is_file()

    # Default plan now includes Main + Supplementary bioinfo figures (only excluding wet-lab figures)
    assert cli_main([
        "--config", str(cfg_path),
        "paper", "plan", "2023-example-hdwgcna",
        "--max-cells", "2000", "--json",
    ]) == 0
    planned = paper_status(config, "2023-example-hdwgcna")
    assert planned["status"] == "planned"
    assert Path(planned["plan_path"]).is_file()
    step_ids = {s["step_id"] for s in planned["steps"]}
    assert "differential-expression" in step_ids
    assert "coexpression-ppi-network" in step_ids
    fig_names = [f["figure"] for f in planned["figures"]]
    assert "Figure 1" in fig_names
    assert "Figure 2" not in fig_names
    assert "Supplementary Figure 1" in fig_names

    # Explicit --main-only excludes supplementary figures
    assert cli_main([
        "--config", str(cfg_path),
        "paper", "plan", "2023-example-hdwgcna",
        "--main-only", "--json",
    ]) == 0
    planned_main = paper_status(config, "2023-example-hdwgcna")
    assert "Supplementary Figure 1" not in [f["figure"] for f in planned_main["figures"]]

    # Fill Gate 1 Plan A replicability counts before approving plan
    plan_file = paper_dir / "plan.md"
    plan_file.write_text(
        plan_file.read_text(encoding="utf-8").replace("| <TODO> | <TODO> | 待核实面板数与缺口说明 |", "| 1 | 1 | 全量复刻 |"),
        encoding="utf-8",
    )
    # v5.9 Gates 1-3: approve plan, verify deps (0 missing -> not_required), review Figure 1 (D1-D6)
    assert cli_main([
        "--config", str(cfg_path),
        "paper", "approve", "2023-example-hdwgcna",
        "--gate", "plan", "--by", "author", "--json",
    ]) == 0
    from PIL import Image
    sbs_png = paper_dir / "review" / "fig01_side_by_side.png"
    out_png = paper_dir / "runs" / "fig01.png"
    fig_script = paper_dir / "src" / "figures" / "fig01.R"
    Image.new("RGB", (4, 4), color=(255, 0, 0)).save(sbs_png, format="PNG")
    Image.new("RGB", (4, 4), color=(0, 255, 0)).save(out_png, format="PNG")
    fig_script.write_text("# fig01 plot\n", encoding="utf-8")
    assert cli_main([
        "--config", str(cfg_path),
        "paper", "review-figure", "2023-example-hdwgcna",
        "--fig", "Figure 1",
        "--d1", "pass", "--d2", "pass", "--d3", "pass",
        "--d4", "pass", "--d5", "pass", "--d6", "pass",
        "--side-by-side", "review/fig01_side_by_side.png",
        "--outputs", "runs/fig01.png",
        "--scripts", "src/figures/fig01.R",
        "--by", "coordinator", "--json",
    ]) == 0

    # Publish workflow into Wiki with code sync & validate lint passes cleanly
    wid = publish_paper_workflow(
        config,
        "2023-example-hdwgcna",
        workflow_id="paper-hdwgcna-hypothalamus-workflow",
        title="下丘脑单细胞共表达文献复刻流程",
        derived_methods=["differential-expression"],
    )
    assert wid == "paper-hdwgcna-hypothalamus-workflow"
    wmeta, wbody = read_page(config.wiki_root / "methods" / f"{wid}.md")
    assert wmeta["method_kind"] == "workflow"
    assert "GSE212345" in wbody
    assert (config.wiki_root / "methods" / wid / "source" / "source-manifest.json").is_file()
    assert (config.wiki_root / "methods" / wid / "code" / "01_hdwgcna_step.R").is_file()
    assert not [line for line in lint(config) if line.startswith("ERROR ")]
