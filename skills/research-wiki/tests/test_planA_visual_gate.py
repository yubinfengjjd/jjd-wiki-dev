"""Plan A architectural anti-leakage gate engine tests (Item #169)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pymupdf
import pytest
import yaml
from PIL import Image, ImageDraw

from rwiki.cli import main as cli_main
from rwiki.errors import WikiError
from rwiki.slice_orig import detect_whitespace_panels, slice_original_panels, trim_outer_whitespace
from rwiki.validate_plan import parse_replicability_table, validate_plan_markdown
from rwiki.visual_gate import (
    check_annotation_text_primitive_overlap,
    check_card_aspect_and_canvas_gap,
    check_cross_fig_scatter_dots,
    check_heatmap_cell_and_coverage,
    check_spatial_orientation,
    measure_pdf_vector_circles,
    run_visual_gate_on_dir,
    scan_static_stat_tests,
)


def _write_scatter_pdf(path: Path, *, diameter_pt: float = 8.0, count: int = 6) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=220, height=120)
    for idx in range(count):
        page.draw_circle((28 + idx * 28, 60), diameter_pt / 2.0,
                         color=(0.05, 0.05, 0.05), fill=(0.2, 0.45, 0.8), width=0.4)
    doc.save(str(path))
    doc.close()
    return path


def _write_overlap_pdf(path: Path, *, label: str = "P = 0.002", primitive: str = "circle", clean: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=180, height=130)
    if primitive == "circle":
        page.draw_circle((61, 46), 5, color=(0, 0, 0), fill=(0.8, 0.2, 0.2), width=0.5)
    elif primitive == "bar":
        page.draw_rect(pymupdf.Rect(52, 34, 78, 60), color=(0, 0, 0), fill=(0.2, 0.5, 0.8), width=0.5)
    else:
        page.draw_line((45, 60), (65, 42), color=(0, 0, 0), width=1.2)
        page.draw_line((65, 42), (85, 52), color=(0, 0, 0), width=1.2)
    page.insert_text((50, 25 if clean else 50), label, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def _write_heatmap_pdf(path: Path, *, cell_w: float = 12.0, cell_h: float = 12.0,
                       labels: tuple[str, ...] = ("IL6", "TNF", "NK", "SPP1")) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=220, height=160)
    colors = [(0.8, 0.2, 0.2), (0.95, 0.7, 0.2), (0.2, 0.5, 0.8), (0.3, 0.7, 0.35)]
    for row in range(2):
        for col in range(2):
            x0 = 25 + col * (cell_w + 2)
            y0 = 25 + row * (cell_h + 2)
            page.draw_rect(pymupdf.Rect(x0, y0, x0 + cell_w, y0 + cell_h), fill=colors[(row * 2 + col) % 4])
    page.insert_text((90, 32), " ".join(labels), fontsize=8)
    doc.save(str(path))
    doc.close()
    return path


def _write_two_panel_png(path: Path, *, size: tuple[int, int] = (100, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 29, 29), fill=(20, 20, 20))
    draw.rectangle((60, 10, 79, 29), fill=(30, 30, 30))
    img.save(path, format="PNG")
    return path


def _write_cli_config(tmp_path: Path) -> Path:
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    wiki.mkdir(exist_ok=True)
    gallery.mkdir(exist_ok=True)
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({"scenarios": {}}), encoding="utf-8")
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "wiki_root": str(wiki), "gallery_root": str(gallery), "taxonomy": str(taxonomy),
        "python_exe": sys.executable, "rscript_exe": "Rscript", "port": 8765,
        "sources_root": str(tmp_path / "sources"), "work_root": str(tmp_path / "work"),
    }), encoding="utf-8")
    return cfg


def test_static_stat_scan_catches_executable_calls_and_ignores_comments_strings(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    panel = paper_dir / "src" / "panels" / "fig04" / "fig04_A.R"
    panel.parent.mkdir(parents=True)
    panel.write_text(
        "# wilcox.test(x, y) is only a comment\n"
        "lab <- \"cor.test(a, b) in a plot label\"\n"
        "note <- 't.test(x, y) in single quotes'\n"
        "stats::wilcox.test(x, y)\nkruskal.test(v ~ g)\nt.test(a, b)\n"
        "cor.test(a, b)\nchisq.test(tab)\nfisher.test(tab)\n",
        encoding="utf-8",
    )
    clean = paper_dir / "src" / "panels" / "fig01" / "fig01_A.R"
    clean.parent.mkdir(parents=True)
    clean.write_text("plot(x, y) # fisher.test(tab) comment only\n", encoding="utf-8")

    res = scan_static_stat_tests(paper_dir)

    rel = "src/panels/fig04/fig04_A.R"
    assert res["total_panel_scripts_scanned"] == 2
    assert res["scripts_with_stat_calls_count"] == 1
    assert len(res["per_file_inventory"][rel]) == 6
    assert {hit["fn"] for hit in res["per_file_inventory"][rel]} == {
        "wilcox.test", "kruskal.test", "t.test", "cor.test", "chisq.test", "fisher.test",
    }
    assert res["violations"][0]["script"] == rel
    assert res["violations"][0]["actual"] == 6
    assert res["violations"][0]["allowed"] == 0
    assert res["per_file_inventory"]["src/panels/fig01/fig01_A.R"] == []
    assert res["passed"] is False


def test_static_stat_scan_honors_whitelist_counts_and_rejects_excess(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    panel = paper_dir / "src" / "panels" / "fig04" / "fig04_A.R"
    panel.parent.mkdir(parents=True)
    panel.write_text("wilcox.test(x, y)\n", encoding="utf-8")

    assert scan_static_stat_tests(paper_dir, whitelist={"src/panels/fig04/fig04_A.R": 1})["passed"] is True
    whitelist_path = paper_dir / "src" / "figures" / "stat_whitelist.json"
    whitelist_path.parent.mkdir(parents=True, exist_ok=True)
    whitelist_path.write_text(json.dumps({"allowed_stat_counts": {"src/panels/fig04/fig04_A.R": 0}}), encoding="utf-8")
    denied = scan_static_stat_tests(paper_dir, whitelist_path=whitelist_path)
    assert denied["passed"] is False
    assert denied["violations"][0]["actual"] == 1
    yaml_whitelist = paper_dir / "src" / "figures" / "stat_whitelist.yaml"
    yaml_whitelist.write_text(yaml.safe_dump({"src/panels/fig04/fig04_A.R": 1}), encoding="utf-8")
    assert scan_static_stat_tests(paper_dir, whitelist_path=yaml_whitelist)["passed"] is True

    panel.write_text("wilcox.test(x, y)\nwilcox.test(x2, y2)\n", encoding="utf-8")
    exceeded = scan_static_stat_tests(paper_dir, whitelist={"src/panels/fig04/fig04_A.R": 1})
    assert exceeded["passed"] is False
    assert exceeded["violations"][0]["actual"] == 2
    assert exceeded["violations"][0]["allowed"] == 1


def test_vector_scatter_dot_diameter_and_cross_figure_spread(tmp_path: Path):
    _write_scatter_pdf(tmp_path / "a.pdf", diameter_pt=8.0)
    _write_scatter_pdf(tmp_path / "b.pdf", diameter_pt=8.2)
    measured = measure_pdf_vector_circles(tmp_path / "a.pdf", anchor_diameter_pt=8.0)
    assert measured["vector_circles_detected"] == 6
    assert measured["median_diameter_pt"] == pytest.approx(8.0, abs=0.05)
    assert measured["passed"] is True

    cross = check_cross_fig_scatter_dots([
        {"id": "A", "pdf": "a.pdf", "anchor_diameter_pt": 8.0},
        {"id": "B", "pdf": "b.pdf", "anchor_diameter_pt": 8.2},
    ], base_dir=tmp_path)
    assert cross["cross_figure_relative_spread"] == pytest.approx(0.025, abs=0.01)
    assert cross["passed"] is True

    _write_scatter_pdf(tmp_path / "off.pdf", diameter_pt=10.0)
    bad = measure_pdf_vector_circles(tmp_path / "off.pdf", anchor_diameter_pt=8.0)
    assert bad["relative_deviation"] > 0.15
    assert bad["passed"] is False
    spread = check_cross_fig_scatter_dots([
        {"id": "A", "pdf": "a.pdf", "anchor_diameter_pt": 8.0},
        {"id": "off", "pdf": "off.pdf", "anchor_diameter_pt": 10.0},
    ], base_dir=tmp_path)
    assert spread["cross_figure_relative_spread"] > 0.05
    assert spread["passed"] is False


def test_annotation_overlap_fails_on_data_primitives_and_passes_when_clean(tmp_path: Path):
    overlapping = _write_overlap_pdf(tmp_path / "overlap.pdf")
    res = check_annotation_text_primitive_overlap([overlapping])
    assert res["stat_annotations_found"] == 1
    assert len(res["collisions"]) == 1
    assert res["collisions"][0]["text"] == "P = 0.002"
    assert res["passed"] is False

    clean = _write_overlap_pdf(tmp_path / "clean.pdf", clean=True)
    ok = check_annotation_text_primitive_overlap([clean])
    assert ok["stat_annotations_found"] == 1
    assert ok["collisions"] == []
    assert ok["passed"] is True

    fdr_bar = _write_overlap_pdf(tmp_path / "fdr_bar.pdf", label="FDR = 0.01", primitive="bar")
    r_curve = _write_overlap_pdf(tmp_path / "r_curve.pdf", label="R = 0.62", primitive="curve")
    multi = check_annotation_text_primitive_overlap([fdr_bar, r_curve])
    assert multi["stat_annotations_found"] == 2
    assert len(multi["collisions"]) >= 2
    assert multi["passed"] is False


def test_heatmap_cell_aspect_and_element_coverage(tmp_path: Path):
    good = _write_heatmap_pdf(tmp_path / "hm_good.pdf")
    res = check_heatmap_cell_and_coverage(good, orig_aspect=1.0,
                                          expected_elements=["IL6", "TNF", "NK", "SPP1"])
    assert res["heatmap_cells_detected"] == 4
    assert res["cell_aspect_w_over_h"] == pytest.approx(1.0, abs=0.02)
    assert res["element_coverage"] == pytest.approx(1.0)
    assert res["passed"] is True

    stretched = _write_heatmap_pdf(tmp_path / "hm_stretched.pdf", cell_w=20.0, cell_h=10.0)
    bad_aspect = check_heatmap_cell_and_coverage(stretched, orig_aspect=1.0)
    assert bad_aspect["relative_deviation"] > 0.25
    assert bad_aspect["passed"] is False

    low_cov = check_heatmap_cell_and_coverage(good, orig_aspect=1.0,
                                              expected_elements=["IL6", "TNF", "NK", "SPP1", "MISSING"])
    assert low_cov["element_coverage"] == pytest.approx(0.8)
    assert low_cov["passed"] is True
    lower_cov = check_heatmap_cell_and_coverage(good, orig_aspect=1.0,
                                                expected_elements=["IL6", "TNF", "M1", "M2", "M3"])
    assert lower_cov["element_coverage"] == pytest.approx(0.4)
    assert lower_cov["passed"] is False


def test_card_aspect_and_canvas_gap_compactness(tmp_path: Path):
    card_pdf = tmp_path / "card.pdf"
    doc = pymupdf.open()
    doc.new_page(width=200, height=100)
    doc.save(str(card_pdf))
    doc.close()

    ok = check_card_aspect_and_canvas_gap(
        card_checks=[{"id": "card", "pdf": "card.pdf", "cards_x": 2, "orig_aspect": 1.0}],
        canvas_checks=[{"id": "compact", "canvas_width_in": 10.0, "canvas_height_in": 10.0,
                        "panels": {"A": {"width_in": 9.0, "height_in": 9.0, "wiki_skeleton": "fresh_1to1"}}}],
        base_dir=tmp_path,
    )
    assert ok["card_checks"]["card"]["single_card_aspect"] == pytest.approx(1.0)
    assert ok["canvas_checks"]["compact"]["gap_and_placeholder_area_ratio"] == pytest.approx(0.19)
    assert ok["passed"] is True

    bad = check_card_aspect_and_canvas_gap(
        card_checks=[{"id": "wide", "width_in": 4.0, "height_in": 2.0, "orig_aspect": 1.0}],
        canvas_checks=[{"id": "gappy", "canvas_width_in": 10.0, "canvas_height_in": 10.0,
                        "panels": {"A": {"width_in": 5.0, "height_in": 5.0, "wiki_skeleton": "fresh_1to1"},
                                   "B": {"width_in": 2.0, "height_in": 2.0, "native_fn": "make_minimal_gap_panel"}}}],
        base_dir=tmp_path,
    )
    assert bad["card_checks"]["wide"]["passed"] is False
    assert bad["canvas_checks"]["gappy"]["placeholder_panels"] == ["B"]
    assert bad["canvas_checks"]["gappy"]["gap_and_placeholder_area_ratio"] > 0.25
    assert bad["passed"] is False


def test_spatial_orientation_horizontal_passes_and_90_degree_rotation_fails():
    x = [0, 2, 4, 6, 8, 10, 12, 14]
    y = [0.0, 0.2, -0.1, 0.15, -0.2, 0.1, 0.0, 0.05]
    ok = check_spatial_orientation(x=x, y=y, expected_angle_deg=0.0, expected_orientation="horizontal")
    assert ok["bbox_w"] > ok["bbox_h"]
    assert ok["angle_diff_deg"] <= 30.0
    assert ok["passed"] is True

    rotated = check_spatial_orientation(x=y, y=x, expected_angle_deg=0.0, expected_orientation="horizontal")
    assert rotated["angle_diff_deg"] > 30.0
    assert rotated["passed"] is False
    swapped = check_spatial_orientation(x=y, y=x, transform="swap_neg", expected_angle_deg=0.0)
    assert swapped["angle_diff_deg"] <= 30.0
    assert swapped["passed"] is True


def test_spatial_orientation_reads_table_and_pdf_vector_centers(tmp_path: Path):
    table = tmp_path / "spots.tsv"
    table.write_text(
        "sample\tspatial_x\tspatial_y\nS1\t0\t0\nS1\t5\t0.1\nS1\t10\t0\nS2\t0\t0\nS2\t0.1\t10\n",
        encoding="utf-8",
    )
    res = check_spatial_orientation(table_path=table, sample_col="sample", sample_value="S1", expected_orientation="horizontal")
    assert res["n_points"] == 3
    assert res["passed"] is True

    pdf = _write_scatter_pdf(tmp_path / "dots.pdf", diameter_pt=5.0, count=5)
    from_pdf = check_spatial_orientation(pdf_path=pdf, expected_orientation="horizontal")
    assert from_pdf["n_points"] == 5
    assert from_pdf["bbox_w"] > from_pdf["bbox_h"]
    assert from_pdf["passed"] is True


def test_trim_outer_whitespace_and_detect_whitespace_panels(tmp_path: Path):
    img = Image.new("RGB", (50, 40), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 15, 25, 20), fill=(0, 0, 0))
    trimmed, box = trim_outer_whitespace(img, margin_px=2)
    assert box == (18, 13, 28, 23)
    assert trimmed.size == (10, 10)

    png = _write_two_panel_png(tmp_path / "twopanels.png")
    boxes = detect_whitespace_panels(Image.open(png), min_gutter_px=6, min_panel_px=10)
    assert boxes == [(10, 10, 30, 30), (60, 10, 80, 30)]


def test_slice_orig_config_driven_normalized_and_pixel_boxes_with_sha256(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    src = paper_dir / "extracted" / "pages" / "fig06.png"
    src.parent.mkdir(parents=True)
    img = Image.new("RGB", (100, 80), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((5, 5, 30, 25), fill=(255, 0, 0))
    draw.rectangle((60, 5, 90, 25), fill=(0, 255, 0))
    img.save(src, format="PNG")
    spec = paper_dir / "review" / "orig_panels" / "crop_spec.yaml"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(yaml.safe_dump({"figures": {"fig06": {
        "source_image": "extracted/pages/fig06.png",
        "panels": {"A": [0.0, 0.0, 0.5, 0.5], "B": [50, 0, 100, 40]},
    }}}), encoding="utf-8")

    manifest = slice_original_panels(paper_dir, paper_id="paper")

    fig_meta = manifest["figures"]["fig06"]
    assert set(fig_meta["panels"]) == {"A", "B"}
    pa = paper_dir / "review" / "orig_panels" / "fig06" / "A.png"
    pb = paper_dir / "review" / "orig_panels" / "fig06" / "B.png"
    assert Image.open(pa).size == (50, 40)
    assert Image.open(pb).size == (50, 40)
    assert fig_meta["source_sha256"] == hashlib.sha256(src.read_bytes()).hexdigest()
    assert fig_meta["panels"]["A"]["sha256"] == hashlib.sha256(pa.read_bytes()).hexdigest()
    assert fig_meta["panels"]["B"]["sha256"] == hashlib.sha256(pb.read_bytes()).hexdigest()
    disk = json.loads((paper_dir / "review" / "orig_panels" / "crop_manifest.json").read_text(encoding="utf-8"))
    assert disk["figures"]["fig06"]["panels"]["A"]["sha256"] == fig_meta["panels"]["A"]["sha256"]


def test_slice_orig_whitespace_auto_split_labels_and_trimming(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    _write_two_panel_png(paper_dir / "extracted" / "pages" / "fig01.png")
    manifest = slice_original_panels(
        paper_dir, paper_id="paper", fig_id="fig01", image_path=Path("extracted/pages/fig01.png"),
        auto_split=True, labels=["A", "B"], trim_whitespace=True, margin_px=1,
    )
    panels = manifest["figures"]["fig01"]["panels"]
    assert list(panels) == ["A", "B"]
    assert (paper_dir / "review" / "orig_panels" / "fig01" / "A.png").is_file()
    assert panels["A"]["sha256"] == hashlib.sha256((paper_dir / "review" / "orig_panels" / "fig01" / "A.png").read_bytes()).hexdigest()
    assert panels["A"]["width"] <= 22
    assert panels["B"]["height"] <= 22


def test_slice_orig_panel_spec_fallback_prefers_orig_boxes_over_layout_panels(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    src = paper_dir / "extracted" / "pages" / "fig03.png"
    src.parent.mkdir(parents=True)
    Image.new("RGB", (100, 50), "white").save(src, format="PNG")
    panel_spec = paper_dir / "src" / "figures" / "panel_spec.yaml"
    panel_spec.parent.mkdir(parents=True)
    panel_spec.write_text(yaml.safe_dump({"figures": {"fig03": {
        "source_image": "extracted/pages/fig03.png",
        "panels": {"A": {"x_in": 0.1, "y_in": 0.1, "width_in": 2.0, "height_in": 2.0}},
        "orig_boxes": {"A": [0, 0, 50, 50]},
    }}}), encoding="utf-8")

    manifest = slice_original_panels(paper_dir, paper_id="paper", fig_id="fig03")

    assert manifest["figures"]["fig03"]["panels"]["A"]["width"] == 50
    assert manifest["figures"]["fig03"]["panels"]["A"]["height"] == 50


def test_slice_orig_rejects_path_traversal_outside_paper_dir(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    Image.new("RGB", (20, 20), "white").save(tmp_path / "outside.png")
    spec = paper_dir / "crop.yaml"
    spec.parent.mkdir(parents=True)
    spec.write_text(yaml.safe_dump({"figures": {"fig01": {
        "source_image": "../outside.png", "panels": {"A": [0, 0, 10, 10]}}}}), encoding="utf-8")
    with pytest.raises(WikiError, match="escape|outside|paper_dir|越界|路径"):
        slice_original_panels(paper_dir, spec_path=spec)
    with pytest.raises(WikiError):
        slice_original_panels(paper_dir, fig_id="fig01", image_path=Path("../outside.png"), auto_split=True)


def test_parse_replicability_table_separate_and_fraction_columns():
    text = """# Plan

## 4. Figures

| fig_id | replicated_panels | total_panels | layout_note |
|---|---:|---:|---|
| fig06 | 5 | 11 | 紧凑排版（单卡比例锁死，排除外部队列 G/H/I/J/K） |
| fig07 | 3 | 3 | 完整复刻 |

| 图号 | 可复刻/总面板 | 可复刻率 | 排版说明 |
|---|---:|---:|---|
| sfig01 | 2/4 | 50.0% | compact external gap 重排 |
"""
    res = parse_replicability_table(text)
    assert res["has_table"] is True
    assert len(res["rows"]) == 3
    assert res["rows"][0]["fig_id"] == "fig06"
    assert res["rows"][0]["replicated_panels"] == 5
    assert res["rows"][0]["total_panels"] == 11
    assert res["rows"][0]["replicability_rate"] == pytest.approx(5 / 11)
    assert res["rows"][2]["replicated_panels"] == 2
    assert res["rows"][2]["total_panels"] == 4
    assert res["rows"][2]["replicability_rate"] == pytest.approx(0.5)
    assert res["overall_replicated"] == 10
    assert res["overall_total"] == 18


def test_validate_plan_backward_compatible_legacy_plan_without_table():
    legacy = "# Legacy plan\n\n## 1. Decision\n\nLegacy content without replicability table.\n"
    res = validate_plan_markdown(legacy)
    assert res["ok"] is True
    assert res["legacy_compatible"] is True
    assert res["replicability"]["has_table"] is False
    with pytest.raises(WikiError):
        validate_plan_markdown(legacy, require_replicability=True)


def test_validate_plan_replicability_valid_invalid_and_compact_gap_rules():
    valid = """# Plan

## 4. Figures

| fig_id | replicated_panels | total_panels | layout_note |
|---|---:|---:|---|
| fig06 | 5 | 11 | 紧凑排版，单卡比例锁死，external gap 重排 |
| fig07 | 3 | 3 | 完整复刻 |
"""
    res = validate_plan_markdown(valid, require_replicability=True)
    assert res["ok"] is True
    assert res["legacy_compatible"] is False
    assert res["replicability"]["overall_rate"] == pytest.approx(8 / 14)

    invalid = valid.replace("| fig06 | 5 | 11 |", "| fig06 | 12 | 11 |")
    with pytest.raises(WikiError, match="replicated_panels|可复刻"):
        validate_plan_markdown(invalid, require_replicability=True)
    missing_note = valid.replace("紧凑排版，单卡比例锁死，external gap 重排", "待补充")
    with pytest.raises(WikiError, match="紧凑|compact|单卡比例|原生比例|缺口|重排"):
        validate_plan_markdown(missing_note, require_replicability=True)


def test_validate_plan_template_comments_and_table_headers_are_not_gap_declarations():
    generated = """# Plan

## 4. Figures

### Gate 1 逐图可复刻率披露（replicated_panels / total_panels，审批前必填）
| fig_id | replicated_panels | total_panels | compact_layout_note |
|---|---:|---:|---|
<!-- 每张目标图一行；replicated < total 时必须写明紧凑/单卡比例/原生比例/缺口重排。 -->
| fig06 | 5 | 11 | 待补充 |
"""
    with pytest.raises(WikiError, match="缺少.*声明"):
        validate_plan_markdown(generated, require_replicability=True)

    prose = generated + "\n缺口重排：外部队列不可得，保留单卡比例紧凑排版。\n"
    assert validate_plan_markdown(prose, require_replicability=True)["ok"] is True
    filled = generated.replace("待补充", "紧凑排版，单卡比例锁死")
    assert validate_plan_markdown(filled, require_replicability=True)["ok"] is True


def test_run_visual_gate_on_dir_writes_report_and_composes_checks(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    _write_scatter_pdf(paper_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf", diameter_pt=8.0)
    panel = paper_dir / "src" / "panels" / "fig01" / "fig01_A.R"
    panel.parent.mkdir(parents=True, exist_ok=True)
    panel.write_text("plot(x, y)\n", encoding="utf-8")
    gate_cfg = paper_dir / "src" / "figures" / "visual_gate.yaml"
    gate_cfg.parent.mkdir(parents=True, exist_ok=True)
    gate_cfg.write_text(yaml.safe_dump({
        "cross_fig_scatter_dots": {"panels": [
            {"id": "fig01_A", "pdf": "runs/panels/fig01/fig01_A.pdf", "anchor_diameter_pt": 8.0},
        ]},
        "spatial_orientation_checks": [
            {"id": "dots", "pdf_path": "runs/panels/fig01/fig01_A.pdf", "expected_orientation": "horizontal"},
        ],
    }), encoding="utf-8")

    res = run_visual_gate_on_dir(paper_dir, paper_id="paper")

    assert res["schema_version"] == 1
    assert res["passed"] is True
    assert res["checks"]["static_stat_test_scan"]["passed"] is True
    assert res["checks"]["cross_fig_scatter_dots"]["passed"] is True
    report_path = paper_dir / "runs" / "visual_fidelity_gate.json"
    assert report_path.is_file()
    assert json.loads(report_path.read_text(encoding="utf-8"))["passed"] is True


def test_cli_visual_gate_exit_zero_on_pass_and_one_on_fail(tmp_path: Path):
    cfg = _write_cli_config(tmp_path)
    paper_dir = tmp_path / "sources" / "papers" / "demo-paper"
    assert cli_main(["--config", str(cfg), "paper", "visual-gate", "demo-paper", "--json"]) == 0
    assert (paper_dir / "runs" / "visual_fidelity_gate.json").is_file()

    bad = paper_dir / "src" / "panels" / "fig01" / "fig01_A.R"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("wilcox.test(x, y)\n", encoding="utf-8")
    assert cli_main(["--config", str(cfg), "paper", "visual-gate", "demo-paper", "--json"]) == 1


def test_cli_slice_orig_exit_zero(tmp_path: Path):
    cfg = _write_cli_config(tmp_path)
    paper_dir = tmp_path / "sources" / "papers" / "demo-paper"
    _write_two_panel_png(paper_dir / "extracted" / "pages" / "fig01.png")
    rc = cli_main([
        "--config", str(cfg), "paper", "slice-orig", "demo-paper",
        "--fig", "fig01", "--image", "extracted/pages/fig01.png",
        "--auto-split", "--labels", "A", "B", "--json",
    ])
    assert rc == 0
    assert (paper_dir / "review" / "orig_panels" / "fig01" / "A.png").is_file()
    assert (paper_dir / "review" / "orig_panels" / "crop_manifest.json").is_file()
