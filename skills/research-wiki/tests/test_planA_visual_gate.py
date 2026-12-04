"""Plan A architectural anti-leakage gate engine tests (Item #169)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml
from PIL import Image, ImageDraw

pymupdf = pytest.importorskip("pymupdf")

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

    prose = generated + "\nfig06 缺口重排：外部队列不可得，保留单卡比例紧凑排版。\n"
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

    assert res["schema_version"] == 2
    assert res["passed"] is True
    assert res["checks"]["static_stat_test_scan"]["passed"] is True
    assert res["checks"]["cross_fig_scatter_dots"]["passed"] is True
    report_path = paper_dir / "runs" / "visual_fidelity_gate.json"
    assert report_path.is_file()
    assert json.loads(report_path.read_text(encoding="utf-8"))["passed"] is True


def test_cli_visual_gate_rejects_empty_evidence_and_exits_zero_only_when_verified(tmp_path: Path):
    cfg = _write_cli_config(tmp_path)
    paper_dir = tmp_path / "sources" / "papers" / "demo-paper"
    # Empty workspace with no geometry config / no PDFs MUST fail (no silent exit 0)
    assert cli_main(["--config", str(cfg), "paper", "visual-gate", "demo-paper", "--json"]) == 1
    rep_empty = json.loads((paper_dir / "runs" / "visual_fidelity_gate.json").read_text(encoding="utf-8"))
    assert rep_empty["passed"] is False
    assert rep_empty["checks"]["annotation_text_primitive_overlap"]["status"] == "missing_evidence"

    # Provide real PDF evidence -> exit 0
    _write_scatter_pdf(paper_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf", diameter_pt=8.0)
    assert cli_main(["--config", str(cfg), "paper", "visual-gate", "demo-paper", "--json"]) == 0

    # Introduce forbidden stat call -> exit 1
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


# ---- T4 Round 2/2 Regression Tests (All 6 Reviewer-QA Blocking Findings) ----


def test_blocker1_requirements_lock_and_lazy_imports():
    import ast

    skill_root = Path(__file__).resolve().parents[1]
    lock_text = (skill_root / "requirements.lock.txt").read_text(encoding="utf-8")
    assert "numpy==" in lock_text
    assert "PyMuPDF==" in lock_text

    for mod_name in ("visual_gate.py", "slice_orig.py"):
        tree = ast.parse((skill_root / "rwiki" / mod_name).read_text(encoding="utf-8"))
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_imports.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_imports.add(node.module.split(".")[0])
        assert "numpy" not in top_imports, f"{mod_name} should lazy-import numpy"
        assert "pymupdf" not in top_imports, f"{mod_name} should lazy-import pymupdf"
        assert "fitz" not in top_imports, f"{mod_name} should lazy-import fitz"


def test_blocker2_rejects_unknown_keys_missing_anchors_empty_lists_and_bad_numbers(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    pdf = _write_scatter_pdf(paper_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf", diameter_pt=8.0)

    # 1. Unknown config key -> exit 1 / passed False
    cfg_unknown = paper_dir / "src" / "figures" / "vg_unknown.yaml"
    cfg_unknown.parent.mkdir(parents=True, exist_ok=True)
    cfg_unknown.write_text(yaml.safe_dump({"bogus_check": True}), encoding="utf-8")
    rep = run_visual_gate_on_dir(paper_dir, gate_config_path=cfg_unknown, no_write=True)
    assert rep["passed"] is False
    assert "bogus_check" in rep["checks"]["config_validation"]["unknown_keys"]

    # 2. Scatter panel omitting anchor_diameter_pt -> missing_evidence / passed False
    cfg_no_anchor = paper_dir / "src" / "figures" / "vg_no_anchor.yaml"
    cfg_no_anchor.write_text(yaml.safe_dump({
        "cross_fig_scatter_dots": {"panels": [{"id": "fig01_A", "pdf": str(pdf)}]},
    }), encoding="utf-8")
    rep_na = run_visual_gate_on_dir(paper_dir, gate_config_path=cfg_no_anchor, no_write=True)
    assert rep_na["passed"] is False
    assert rep_na["checks"]["cross_fig_scatter_dots"]["status"] == "missing_evidence"

    # 3. Invalid numeric parameter (max_spread: "five") -> structured JSON passed=False (NO uncaught ValueError)
    cfg_bad_num = paper_dir / "src" / "figures" / "vg_bad_num.yaml"
    cfg_bad_num.write_text(yaml.safe_dump({
        "cross_fig_scatter_dots": {
            "max_spread": "five",
            "panels": [{"id": "fig01_A", "pdf": str(pdf), "anchor_diameter_pt": 8.0}],
        },
    }), encoding="utf-8")
    rep_bn = run_visual_gate_on_dir(paper_dir, gate_config_path=cfg_bad_num, no_write=True)
    assert rep_bn["passed"] is False
    assert "max_spread" in rep_bn["checks"]["cross_fig_scatter_dots"]["error"]

    # 4. Explicit not_applicable with reason passes cleanly
    cfg_explicit_na = paper_dir / "src" / "figures" / "vg_na.yaml"
    cfg_explicit_na.write_text(yaml.safe_dump({
        "annotation_text_primitive_overlap": {"status": "not_applicable", "reason": "pure schematic"},
    }), encoding="utf-8")
    rep_ok = run_visual_gate_on_dir(paper_dir, gate_config_path=cfg_explicit_na, no_write=True)
    assert rep_ok["passed"] is True
    assert rep_ok["checks"]["annotation_text_primitive_overlap"]["status"] == "not_applicable"


def test_blocker2_gate3_receipt_consumption_and_backward_compatibility(tmp_path: Path):
    from rwiki.visual_gate import evaluate_gate3_visual_receipt

    # Legacy workspace without Plan A files -> enabled=False, passed=True
    legacy_dir = tmp_path / "legacy_paper"
    legacy_dir.mkdir()
    res_legacy = evaluate_gate3_visual_receipt(legacy_dir)
    assert res_legacy["enabled"] is False
    assert res_legacy["passed"] is True

    # Plan A workspace with failing receipt -> blocks Gate 3
    pa_dir = tmp_path / "plana_paper"
    (pa_dir / "runs").mkdir(parents=True)
    (pa_dir / "runs" / "visual_fidelity_gate.json").write_text(json.dumps({
        "schema_version": 2,
        "passed": False,
        "checks": {"cross_fig_scatter_dots": {"status": "missing_evidence", "passed": False}},
        "tooling_only_notes": ["contact sheet corner trim"],
    }), encoding="utf-8")
    res_fail = evaluate_gate3_visual_receipt(pa_dir)
    assert res_fail["enabled"] is True
    assert res_fail["passed"] is False
    assert res_fail["tooling_only_notes"] == ["contact sheet corner trim"]

    # Passing receipt + passing 5-prototype calibration (with primitives + sheet) + valid crop_manifest -> passes Gate 3
    (pa_dir / "src" / "figures").mkdir(parents=True)
    (pa_dir / "src" / "figures" / "primitives.R").write_text("# ok\n", encoding="utf-8")
    (pa_dir / "review" / "calibration_sheet.png").parent.mkdir(parents=True, exist_ok=True)
    (pa_dir / "review" / "calibration_sheet.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (pa_dir / "runs" / "prototype_calibration.json").write_text(json.dumps({
        "passed": True,
        "primitives_script": "src/figures/primitives.R",
        "calibration_sheet": "review/calibration_sheet.png",
    }), encoding="utf-8")
    (pa_dir / "review" / "orig_panels").mkdir(parents=True)
    (pa_dir / "review" / "orig_panels" / "crop_manifest.json").write_text(json.dumps({
        "schema_version": 1, "figures": {"fig01": {"panels": {"A": {}}}},
    }), encoding="utf-8")
    (pa_dir / "runs" / "visual_fidelity_gate.json").write_text(json.dumps({
        "schema_version": 2,
        "passed": True,
        "checks": {"static_stat_test_scan": {"status": "checked", "passed": True}},
        "tooling_only_notes": ["contact sheet corner artifact (non-blocking)"],
    }), encoding="utf-8")
    res_pass = evaluate_gate3_visual_receipt(pa_dir)
    assert res_pass["enabled"] is True
    assert res_pass["passed"] is True
    assert res_pass["orig_crop_manifest"]["available"] is True
    assert res_pass["orig_crop_manifest"]["total_panels"] == 1
    assert res_pass["tooling_only_notes"] == ["contact sheet corner artifact (non-blocking)"]


def test_major3_r_static_scanner_four_boundary_cases(tmp_path: Path):
    panels = tmp_path / "src" / "panels" / "fig01"
    panels.mkdir(parents=True)

    # 1. Safe custom helpers + multiline string + R 4.0 raw string -> 0 hits
    safe_script = panels / "fig01_safe.R"
    safe_script.write_text(
        'my.wilcox.test <- function(x) x\n'
        'foo_t.test <- function(x) x\n'
        'res1 <- my.wilcox.test(1:5)\n'
        'res2 <- foo_t.test(1:5)\n'
        'txt1 <- "line1\n'
        'wilcox.test(a, b)\n'
        'line3"\n'
        "txt2 <- 'line1\n"
        "t.test(a, b)\n"
        "line3'\n"
        'txt3 <- r"(cor.test(a, b) and fisher.test(m))"\n'
        'txt4 <- R"--[kruskal.test(v ~ g)]--"\n',
        encoding="utf-8",
    )
    res_safe = scan_static_stat_tests(tmp_path)
    assert res_safe["passed"] is True
    assert res_safe["per_file_inventory"]["src/panels/fig01/fig01_safe.R"] == []

    # 2. Namespace-qualified & multiline calls -> caught with exact starting line numbers
    bad_script = panels / "fig01_bad.R"
    bad_script.write_text(
        "x <- 1\n"
        "res1 <- stats::wilcox.test(a, b)\n"       # line 2
        "res2 <- (stats::wilcox.test\n"            # line 3
        "  (a, b))\n"
        "res3 <- t.test\n"                         # line 5
        "  (a, b)\n",
        encoding="utf-8",
    )
    res_bad = scan_static_stat_tests(tmp_path)
    assert res_bad["passed"] is False
    hits = res_bad["per_file_inventory"]["src/panels/fig01/fig01_bad.R"]
    assert [(h["fn"], h["line"]) for h in hits] == [
        ("wilcox.test", 2),
        ("wilcox.test", 3),
        ("t.test", 5),
    ]


def test_major4_heatmap_exact_word_boundary_and_no_plotted_elements_bypass(tmp_path: Path):
    pdf_path = tmp_path / "hm_boundary.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=240, height=200)
    for row in range(3):
        for col in range(3):
            x0, y0 = 20 + col * 24, 20 + row * 24
            page.draw_rect(pymupdf.Rect(x0, y0, x0 + 20, y0 + 20), fill=(0.2, 0.4, 0.7), color=(0, 0, 0), width=0.3)
    # PDF only contains CD4A, CD8A, NFKB1 — NOT CD4, CD8, NFKB!
    page.insert_text((110, 40), "CD4A  CD8A  NFKB1", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    res = check_heatmap_cell_and_coverage(
        pdf_path,
        orig_aspect=1.0,
        expected_elements=["CD4", "CD8", "NFKB"],
        plotted_elements=["CD4", "CD8", "NFKB"],  # must NOT bypass real PDF text!
        min_coverage=0.80,
    )
    assert res["passed"] is False
    assert res["element_coverage"] == 0.0
    assert res["missing_elements"] == ["CD4", "CD8", "NFKB"]


def test_major4_per_card_pdf_aspect_catches_asymmetric_cards(tmp_path: Path):
    pdf_path = tmp_path / "two_asym_cards.pdf"
    doc = pymupdf.open()
    # Page width=324pt (4.5in), height=144pt (2.0in) -> naive grid division gives 2.25/2.0 = 1.125 (would falsely pass 1.18!)
    # Actual two cards inside: Card 1 is 90x120pt (AR=0.75), Card 2 is 180x120pt (AR=1.50) -> BOTH deviate >20% from 1.18!
    page = doc.new_page(width=324, height=144)
    page.draw_rect(pymupdf.Rect(12, 12, 102, 132), color=(0, 0, 0), width=1.0)
    page.draw_rect(pymupdf.Rect(120, 12, 300, 132), color=(0, 0, 0), width=1.0)
    doc.save(str(pdf_path))
    doc.close()

    res = check_card_aspect_and_canvas_gap(
        card_checks=[{"id": "fig08_A", "pdf": str(pdf_path), "cards_x": 2, "cards_y": 1, "orig_aspect": 1.18}],
        base_dir=tmp_path,
    )
    assert res["passed"] is False
    card_rep = res["card_checks"]["fig08_A"]
    assert card_rep["measurement_mode"] == "per_card_pdf_geometry"
    aspects = [c["aspect"] for c in card_rep["measured_cards"]]
    assert aspects == [0.75, 1.5]
    assert card_rep["passed"] is False


def test_major4_canvas_union_area_and_negative_dimensions(tmp_path: Path):
    # Two identical overlapping 6x6 panels at (0,0) on a 10x10 canvas: union area = 36 -> gap = 64% (> 25% -> FAIL!)
    res_overlap = check_card_aspect_and_canvas_gap(
        canvas_checks=[{
            "id": "overlap_fig",
            "canvas_width_in": 10.0,
            "canvas_height_in": 10.0,
            "panels": {
                "A": {"x_in": 0.0, "y_in": 0.0, "width_in": 6.0, "height_in": 6.0},
                "B": {"x_in": 0.0, "y_in": 0.0, "width_in": 6.0, "height_in": 6.0},
            },
        }],
        base_dir=tmp_path,
    )
    assert res_overlap["passed"] is False
    c_ov = res_overlap["canvas_checks"]["overlap_fig"]
    assert c_ov["area_calculation_mode"] == "union_clipped"
    assert abs(c_ov["gap_and_placeholder_area_ratio"] - 0.64) < 1e-4

    # Negative canvas dimensions (-5 x -5 has positive product 25!) MUST fail
    res_neg = check_card_aspect_and_canvas_gap(
        canvas_checks=[{
            "id": "neg_fig",
            "canvas_width_in": -5.0,
            "canvas_height_in": -5.0,
            "panels": {"A": {"width_in": 5.0, "height_in": 5.0}},
        }],
        base_dir=tmp_path,
    )
    assert res_neg["passed"] is False


def test_major4_diagonal_segment_exact_intersection(tmp_path: Path):
    # Diagonal line from (20, 180) to (180, 20): top-left text at (20, 30) is FAR from line -> MUST PASS
    far_pdf = tmp_path / "diag_far.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.draw_line((20, 180), (180, 20), color=(0.1, 0.2, 0.6), width=1.2)
    page.insert_text((20, 30), "P = 0.05", fontsize=10)
    doc.save(str(far_pdf))
    doc.close()

    res_far = check_annotation_text_primitive_overlap([far_pdf])
    assert res_far["passed"] is True
    assert res_far["collisions"] == []

    # Text placed directly ON the diagonal at (90, 100) -> MUST FAIL
    hit_pdf = tmp_path / "diag_hit.pdf"
    doc2 = pymupdf.open()
    page2 = doc2.new_page(width=200, height=200)
    page2.draw_line((20, 180), (180, 20), color=(0.1, 0.2, 0.6), width=1.2)
    page2.insert_text((85, 105), "P = 0.05", fontsize=10)
    doc2.save(str(hit_pdf))
    doc2.close()

    res_hit = check_annotation_text_primitive_overlap([hit_pdf])
    assert res_hit["passed"] is False
    assert len(res_hit["collisions"]) >= 1


def test_major4_blank_pdf_min_count_zero_and_isotropic_pca_indeterminate(tmp_path: Path):
    blank = tmp_path / "blank.pdf"
    doc = pymupdf.open()
    doc.new_page(width=200, height=200)
    doc.save(str(blank))
    doc.close()

    res_zero = measure_pdf_vector_circles(blank, min_count=0)
    assert res_zero["passed"] is False
    assert res_zero["status"] == "missing_evidence"

    # Symmetric 4x4 grid -> isotropic (λ1/λ2 == 1.0 < 1.15) -> indeterminate, passed=False
    xs = [float(i) for i in range(4) for _ in range(4)]
    ys = [float(j) for _ in range(4) for j in range(4)]
    res_iso = check_spatial_orientation(x=xs, y=ys, expected_angle_deg=0.0)
    assert res_iso["passed"] is False
    assert res_iso["status"] == "indeterminate"


def test_major5_slice_orig_transactional_rollback_and_unit_and_label_mismatch(tmp_path: Path):
    paper_dir = tmp_path / "paper"
    img_path = paper_dir / "extracted" / "pages" / "fig01.png"
    _write_two_panel_png(img_path)

    # First valid slice
    spec1 = paper_dir / "review" / "orig_panels" / "crop_spec.yaml"
    spec1.parent.mkdir(parents=True, exist_ok=True)
    spec1.write_text(yaml.safe_dump({
        "unit": "px",
        "figures": {
            "fig01": {
                "source_image": "extracted/pages/fig01.png",
                "panels": {"A": [0, 0, 50, 60], "B": [50, 0, 100, 60]},
            },
        },
    }), encoding="utf-8")
    slice_original_panels(paper_dir, paper_id="paper", spec_path=spec1)
    a_png = paper_dir / "review" / "orig_panels" / "fig01" / "A.png"
    manifest_p = paper_dir / "review" / "orig_panels" / "crop_manifest.json"
    old_a_sha = hashlib.sha256(a_png.read_bytes()).hexdigest()
    old_manifest_sha = hashlib.sha256(manifest_p.read_bytes()).hexdigest()

    # Second slice: A has a NEW box, B is OUT OF BOUNDS -> must roll back completely!
    spec2 = paper_dir / "review" / "orig_panels" / "crop_spec_bad.yaml"
    spec2.write_text(yaml.safe_dump({
        "unit": "px",
        "figures": {
            "fig01": {
                "source_image": "extracted/pages/fig01.png",
                "panels": {"A": [5, 5, 45, 55], "B": [50, 0, 999, 60]},
            },
        },
    }), encoding="utf-8")
    with pytest.raises(WikiError, match="越界"):
        slice_original_panels(paper_dir, paper_id="paper", spec_path=spec2)

    assert hashlib.sha256(a_png.read_bytes()).hexdigest() == old_a_sha
    assert hashlib.sha256(manifest_p.read_bytes()).hexdigest() == old_manifest_sha
    assert not list((paper_dir / "review" / "orig_panels").glob(".slice_stage_*"))

    # Auto-split label count mismatch -> explicit WikiError (no silent drop)
    with pytest.raises(WikiError, match="数量不匹配"):
        slice_original_panels(
            paper_dir, paper_id="paper", fig_id="fig01", image_path=img_path,
            auto_split=True, labels=["A"],
        )


def test_major6_validate_plan_strict_target_alignment_and_bound_compact_notes():
    # Empty table rejected
    empty_table = "# Plan\n\n## 4. Figs\n| fig_id | replicated_panels | total_panels | layout_note |\n|---|---:|---:|---|\n"
    with pytest.raises(WikiError, match="为空"):
        validate_plan_markdown(empty_table)

    # Duplicate fig_id rejected
    dup_table = (
        "# Plan\n\n## 4. Figs\n"
        "| fig_id | replicated_panels | total_panels | layout_note |\n"
        "|---|---:|---:|---|\n"
        "| fig01 | 2 | 2 | ok |\n"
        "| fig01 | 2 | 2 | ok |\n"
    )
    with pytest.raises(WikiError, match="重复"):
        validate_plan_markdown(dup_table)

    # Missing target figure rejected when target_fig_ids provided
    one_row = (
        "# Plan\n\n## 4. Figs\n"
        "| fig_id | replicated_panels | total_panels | layout_note |\n"
        "|---|---:|---:|---|\n"
        "| fig01 | 2 | 2 | ok |\n"
    )
    with pytest.raises(WikiError, match="1:1 对齐"):
        validate_plan_markdown(one_row, target_fig_ids=["fig01", "fig02"])

    # Generic unrelated prose ("其他统计缺口另记") must NOT satisfy fig06 partial gap
    unbound_prose = (
        "# Plan\n\n## 4. Figs\n"
        "| fig_id | replicated_panels | total_panels | layout_note |\n"
        "|---|---:|---:|---|\n"
        "| fig06 | 5 | 11 | 待补充 |\n\n"
        "其他统计缺口另记。\n"
    )
    with pytest.raises(WikiError, match="绑定到对应图 ID"):
        validate_plan_markdown(unbound_prose, target_fig_ids=["fig06"])

    # Legacy tableless plan remains 100% backward-compatible even when target_fig_ids is passed
    legacy_plan = "# Legacy Plan\n\n## 1. Overview\nNo table here.\n"
    assert validate_plan_markdown(legacy_plan, target_fig_ids=["fig01", "fig02"])["legacy_compatible"] is True


# ---- Boss e1484 Triage 3-Defect Final Regression Tests ----


def test_e1484_defect1_requirements_lock_preserves_pydantic_core_and_pins_planA():
    skill_root = Path(__file__).resolve().parents[1]
    lock_lines = {
        line.strip()
        for line in (skill_root / "requirements.lock.txt").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert "pydantic_core==2.50.1" in lock_lines
    assert "numpy==2.5.5" in lock_lines
    assert "PyMuPDF==2.1" in lock_lines


def test_e1484_defect2_empty_config_blank_pdf_sha256_staleness_and_mandatory_calibration(tmp_path: Path):
    from rwiki.visual_gate import evaluate_gate3_visual_receipt

    # 1. Explicit empty config `{}` even with a blank PDF in runs/panels/ MUST fail (exit 1)
    empty_dir = tmp_path / "empty_cfg_paper"
    blank_pdf = empty_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf"
    blank_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    doc.new_page(width=200, height=200)
    doc.save(str(blank_pdf))
    doc.close()
    vg_empty = empty_dir / "src" / "figures" / "visual_gate.yaml"
    vg_empty.parent.mkdir(parents=True, exist_ok=True)
    vg_empty.write_text("{}\n", encoding="utf-8")
    rep_empty = run_visual_gate_on_dir(empty_dir, paper_id="empty_cfg_paper")
    assert rep_empty["passed"] is False
    assert rep_empty["checks"]["config_validation"]["status"] == "missing_evidence"

    # 2. Reviewer-QA exact counterexample: 10-dot PDF passes -> swap same path to blank PDF -> Gate 3 MUST fail!
    stale_dir = tmp_path / "stale_paper"
    target_pdf = stale_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf"
    _write_scatter_pdf(target_pdf, diameter_pt=8.0, count=10)
    vg_cfg = stale_dir / "src" / "figures" / "visual_gate.yaml"
    vg_cfg.parent.mkdir(parents=True, exist_ok=True)
    vg_cfg.write_text(yaml.safe_dump({
        "cross_fig_scatter_dots": {"panels": [
            {"id": "fig01_A", "pdf": "runs/panels/fig01/fig01_A.pdf", "anchor_diameter_pt": 8.0},
        ]},
    }), encoding="utf-8")
    rep_ok = run_visual_gate_on_dir(stale_dir, paper_id="stale_paper")
    assert rep_ok["passed"] is True
    assert "runs/panels/fig01/fig01_A.pdf" in rep_ok["file_digests"]
    assert evaluate_gate3_visual_receipt(stale_dir)["passed"] is True

    # Overwrite the exact same PDF with a blank page
    doc_blank = pymupdf.open()
    doc_blank.new_page(width=200, height=200)
    doc_blank.save(str(target_pdf))
    doc_blank.close()
    res_stale = evaluate_gate3_visual_receipt(stale_dir)
    assert res_stale["passed"] is False
    assert any("SHA-256" in r for r in res_stale["reasons"])

    # 3. Mandatory prototype_calibration: fake `{"passed": true}` without real sheet fails,
    #    and deleting prototype_calibration.json when declared in visual_gate.yaml MUST block Gate 3!
    proto_dir = tmp_path / "proto_paper"
    p_pdf = proto_dir / "runs" / "panels" / "fig01" / "fig01_A.pdf"
    _write_scatter_pdf(p_pdf, diameter_pt=8.0, count=10)
    (proto_dir / "src" / "figures").mkdir(parents=True, exist_ok=True)
    (proto_dir / "src" / "figures" / "primitives.R").write_text("# primitives\n", encoding="utf-8")
    sheet = proto_dir / "review" / "calibration_sheet.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.write_bytes(b"\x89PNG\r\n\x1a\n")
    proto_json = proto_dir / "runs" / "prototype_calibration.json"
    proto_json.write_text(json.dumps({"passed": True}), encoding="utf-8")  # missing primitives & sheet!
    (proto_dir / "src" / "figures" / "visual_gate.yaml").write_text(yaml.safe_dump({
        "cross_fig_scatter_dots": {"panels": [
            {"id": "fig01_A", "pdf": "runs/panels/fig01/fig01_A.pdf", "anchor_diameter_pt": 8.0},
        ]},
        "prototype_calibration": {"required": True},
    }), encoding="utf-8")
    assert run_visual_gate_on_dir(proto_dir, paper_id="proto_paper")["passed"] is False

    # Provide real primitives & calibration sheet -> passes
    proto_json.write_text(json.dumps({
        "passed": True,
        "primitives_script": "src/figures/primitives.R",
        "calibration_sheet": "review/calibration_sheet.png",
    }), encoding="utf-8")
    assert run_visual_gate_on_dir(proto_dir, paper_id="proto_paper")["passed"] is True
    assert evaluate_gate3_visual_receipt(proto_dir)["passed"] is True

    # Delete runs/prototype_calibration.json -> Gate 3 MUST block (not silently skip)
    proto_json.unlink()
    res_deleted = evaluate_gate3_visual_receipt(proto_dir)
    assert res_deleted["passed"] is False


def test_e1484_defect3_plan_a_marker_requires_table_while_legacy_remains_compatible():
    # Plan A marker present but table omitted -> strict error
    marked_no_table = "# New Plan\n\n## 4. Target Figures\n<!-- plan-a-gate1-schema: v1 -->\n- Fig 1\n"
    with pytest.raises(WikiError, match="Plan A 新计划"):
        validate_plan_markdown(marked_no_table)

    # Plan A marker present with empty table -> strict error
    marked_empty = (
        "# New Plan\n\n## 4. Target Figures\n<!-- plan-a-gate1-schema: v1 -->\n"
        "| fig_id | replicated_panels | total_panels | compact_layout_note |\n|---|---:|---:|---|\n"
    )
    with pytest.raises(WikiError, match="为空"):
        validate_plan_markdown(marked_empty)

    # Historical plan without marker and without table -> 100% compatible
    legacy = "# 2026-wang-arthritis-cnbp\n\n## 1. Overview\nLegacy plan without Plan A marker.\n"
    res = validate_plan_markdown(legacy, target_fig_ids=["fig01", "fig06"])
    assert res["ok"] is True
    assert res["legacy_compatible"] is True


def test_e1484_defect3_build_plan_todo_placeholder_blocks_until_filled(tmp_path: Path):
    from rwiki.config import Config
    from rwiki.paper import build_plan, fetch_paper, parse_paper_pdf, trace_paper
    from rwiki.paper_workflow import approve_gate

    wiki_root = tmp_path / "wiki"
    (wiki_root / "methods").mkdir(parents=True)
    sources_root = tmp_path / "sources"
    config = Config(
        wiki_root=wiki_root,
        gallery_root=tmp_path / "gallery",
        taxonomy=tmp_path / "taxonomy.yaml",
        python_exe=Path(sys.executable),
        rscript_exe=Path("Rscript"),
        port=8765,
        sources_root=sources_root,
        work_root=tmp_path / "work",
    )
    trace_paper(config, paper_id="2026-todo-test", query="ABC Panels Paper", offline=True)
    pdf_path = tmp_path / "abc.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (50, 72),
        "Methods\nDifferential expression Wilcoxon analysis.\n"
        "Figure 1: Multi-panel analysis showing (A) UMAP embedding, (B) volcano plot, and (C) pathway dotplot.\n",
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()

    fetch_paper(config, "2026-todo-test", pdf_path=pdf_path, clone_repo=False)
    parse_paper_pdf(config, "2026-todo-test", render_pages=False)
    build_plan(config, "2026-todo-test", include_supp=False)

    pdir = sources_root / "papers" / "2026-todo-test"
    plan_path = pdir / "plan.md"
    raw_plan = plan_path.read_text(encoding="utf-8")
    assert "<!-- plan-a-gate1-schema: v1 -->" in raw_plan
    assert "| fig01 | <TODO> | <TODO> |" in raw_plan

    # Unfilled <TODO> placeholder MUST be rejected by Gate 1 approve
    with pytest.raises(WikiError, match="TODO"):
        approve_gate(config, "2026-todo-test", gate="plan", by="author")

    # Filling real panel counts (3 / 3) passes Gate 1 approve cleanly
    filled = raw_plan.replace("| fig01 | <TODO> | <TODO> | 待核实面板数与缺口说明 |", "| fig01 | 3 | 3 | 全量复刻 A/B/C |")
    plan_path.write_text(filled, encoding="utf-8")
    res = approve_gate(config, "2026-todo-test", gate="plan", by="author")
    assert res["record"]["gate"] == "plan"
