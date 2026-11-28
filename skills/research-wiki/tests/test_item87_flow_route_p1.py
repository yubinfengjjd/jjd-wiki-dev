# -*- coding: utf-8 -*-
"""Item #87 P1 engine fixes for ``rwiki flow route``.

Bug 1 — ``sniff_table_safe``: removed the erroneous ``patientname`` schema
token, enforces a strict ``_PHI_HEADER_TOKENS`` denylist (PHI cells degrade to
``col_N`` in auto AND explicit ``--has-header`` modes), and trusts live
``interfaces/*.md`` column names as schema tokens with graceful fallback.

Bug 2 — ``_route_plot`` / ``_route_analyze``: unified candidate pool of
``suggest``/``suggest_methods`` hits UNION ``rwiki find`` BM25 hits, chart-type
inference with spatial-map anti-hijack, bounded craft_tier/style_tier
multipliers, continuous BM25 scores, and verified/opportunity separation.

Synthetic fixture wikis live entirely under tmp_path; the live-vault test is
read-only against ``E:\\research-wiki\\wiki`` with a disposable work_root.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import rwiki.agent_flow as agent_flow_mod
import rwiki.discovery as discovery_mod
import rwiki.method_implementations as method_impl_mod
import rwiki.suggest as suggest_mod
from rwiki.agent_flow import (
    _PHI_HEADER_TOKENS,
    _SCHEMA_HEADER_TOKENS,
    _infer_chart_types_from_intent,
    _load_interface_header_tokens,
    route_flow,
    sniff_table_safe,
)
from rwiki.config import Config
from rwiki.pages import write_page

SKILL_ROOT = Path(__file__).resolve().parents[1]
LIVE_WIKI = Path(r"E:\research-wiki\wiki")
LIVE_GALLERY = Path(r"E:\research-wiki\gallery")
LIVE_SOURCES = Path(r"E:\research-wiki-env\sources")
LIVE_TAXONOMY = SKILL_ROOT / "assets" / "scenario_taxonomy.json"

# Mirrors wiki/interfaces/cellchat-lr-table.md in the live vault.
CELLCHAT_COLUMNS = {
    "source": {"type": "str", "description": "信号发出细胞类型（Sender）", "required": True},
    "target": {"type": "str", "description": "信号接收细胞类型（Receiver）", "required": True},
    "ligand": {"type": "str", "description": "配体基因或复合物名称", "required": True},
    "receptor": {"type": "str", "description": "受体基因或复合物名称", "required": True},
    "pathway_name": {"type": "str", "description": "所属信号通路名称", "required": True},
    "prob": {"type": "float", "description": "通讯互作概率或强度值", "required": True},
    "pval": {"type": "float", "description": "置换检验 P 值", "required": True},
    "group": {"type": "str", "description": "比较条件或分组", "required": False},
}

_TEMPLATE_BODY = (
    "# {title}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
    "## 适用\n\n{applicable}\n\n"
    "## 不适用\n\n不适合输入结构不符的场景。\n\n"
    "## 知识关联检查\n\n隔离软件夹具页；不代表科学有效性，无其他关联。\n\n"
    "## 使用记录\n\n<!-- user:start -->\n<!-- user:end -->\n"
)

_METHOD_BODY = (
    "# {title}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
    "## 用途\n\n{purpose}\n\n"
    "## 适用\n\n{applicable}\n\n"
    "## 不适用\n\n不适用无对应数据结构的场景。\n\n"
    "## 输入\n\n见方法页声明的输入接口。\n\n"
    "## 怎么做\n\n夹具实现说明。\n\n"
    "## 代码\n\n无。\n\n"
    "## 输出\n\n夹具输出表。\n\n"
    "## 知识关联检查\n\n隔离软件夹具页；不代表科学有效性。\n\n"
    "## 使用记录\n\n<!-- user:start -->\n<!-- user:end -->\n"
)


def _config(tmp_path: Path, wiki: Path) -> Config:
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({
        "scenarios": {"single-cell": "单细胞", "transcriptomics": "转录组"},
    }, ensure_ascii=False), encoding="utf-8")
    return Config(wiki, tmp_path / "gallery", taxonomy, Path(sys.executable),
                  tmp_path / "Rscript.exe", 8765, work_root=tmp_path / "work")


def _fixture_wiki(tmp_path: Path) -> Path:
    wiki = tmp_path / "wiki"
    for directory in ("templates", "methods", "interfaces", "scenarios",
                      "chart-types", "layouts", "projects", "recipes", "sources"):
        (wiki / directory).mkdir(parents=True, exist_ok=True)
    return wiki


def _write_interface(wiki: Path, slug: str, columns: dict, title: str = "夹具接口", status=None):
    meta = {"type": "interface", "slug": slug, "title": title, "columns": columns}
    if status is not None:
        meta["status"] = status
    write_page(wiki / "interfaces" / f"{slug}.md", meta,
               f"# {title}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
               "## 含义\n\n隔离夹具接口；不代表科学契约。\n\n"
               "<!-- user:start -->\n<!-- user:end -->\n")


def _write_template(wiki: Path, tid: str, *, title: str, chart_types: list,
                    primary_method: str, craft_tier=None, style_tier: str = "default",
                    journal_style: str = "fixture", keywords=(), tags=("transcriptomics",),
                    applicable: str = "夹具适用场景。", spec_tables=None,
                    status: str = "ready"):
    meta = {
        "type": "template", "id": tid, "title": title, "status": status,
        "language": "r", "tags": list(tags), "keywords": list(keywords),
        "chart_types": list(chart_types), "panels": [], "favorite": False,
        "sources": [f"methods/{primary_method}"], "primary_method": primary_method,
        "style_tier": style_tier, "journal_style": journal_style,
        "summary": "隔离软件夹具模板。",
    }
    if craft_tier is not None:
        meta["craft_tier"] = craft_tier
    write_page(wiki / "templates" / f"{tid}.md", meta,
               _TEMPLATE_BODY.format(title=title, applicable=applicable))
    asset = wiki / "templates" / tid
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "code" / "render.R").write_text("# fixture\n", encoding="utf-8")
    spec = {
        "entry": "code/render.R", "language": "r",
        "tables": spec_tables or {
            "main": {"filename": "main.csv", "description": "夹具输入表",
                     "columns": {"value": {"type": "float", "description": "数值"}}},
        },
        "style": {},
    }
    (asset / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return wiki / "templates" / f"{tid}.md"


def _write_method(wiki: Path, mid: str, *, title: str, keywords=(), tags=("single-cell",),
                  summary: str = "隔离软件夹具方法页。", applicable: str = "夹具适用范围。",
                  purpose: str = "夹具用途说明。", status: str = "ready",
                  method_kind: str = "analysis", implementations=None):
    meta = {
        "type": "method", "id": mid, "title": title, "status": status,
        "method_kind": method_kind, "summary": summary, "keywords": list(keywords),
        "data_contract": {"input": "输入表", "output": "输出表"},
        "tags": list(tags), "inputs": [], "outputs": [],
        "source": {"kind": "written"}, "license": "MIT",
        "cite": ["夹具引用 2026"], "favorite": False,
        "implementations": implementations if implementations is not None else [
            {"id": "run", "title": "夹具实现", "language": "Python",
             "entrypoint": "code/run.py:run", "dependencies": []},
        ],
    }
    write_page(wiki / "methods" / f"{mid}.md", meta,
               _METHOD_BODY.format(title=title, purpose=purpose, applicable=applicable))
    return wiki / "methods" / f"{mid}.md"


def _write_scenario(wiki: Path, sid: str, steps, *, title: str, keywords=(), summary=""):
    meta = {"type": "scenario", "id": sid, "title": title, "steps": steps,
            "keywords": list(keywords), "summary": summary, "picks": []}
    write_page(wiki / "scenarios" / f"{sid}.md", meta,
               f"# {title}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n"
               "## 说明\n\n隔离夹具场景。\n\n<!-- user:start -->\n<!-- user:end -->\n")


@pytest.fixture
def evidence_gates(monkeypatch):
    """Treat ready fixture pages as ready/verified; receipts are covered by their own tests."""
    def _ready(config, path, meta=None):
        try:
            cur = meta if meta is not None else {}
            return cur.get("status") == "ready"
        except AttributeError:
            return False

    monkeypatch.setattr(suggest_mod, "ready_for_use", _ready)
    monkeypatch.setattr(discovery_mod, "ready_for_use", _ready)
    monkeypatch.setattr(agent_flow_mod, "ready_for_use", _ready)
    monkeypatch.setattr(discovery_mod, "implementation_status",
                        lambda *a, **k: [{"id": "run", "title": "夹具实现", "state": "verified"}])
    monkeypatch.setattr(method_impl_mod, "verified_implementations",
                        lambda *a, **k: [{"id": "run", "title": "夹具实现",
                                          "entrypoint": "code/run.py:run"}])


def _cellchat_wiki(tmp_path: Path) -> Path:
    wiki = _fixture_wiki(tmp_path)
    _write_interface(wiki, "cellchat-lr-table", CELLCHAT_COLUMNS, title="细胞通讯配受体互作表")
    _write_method(wiki, "cell-cell-communication", title="细胞通讯与配受体网络分析",
                  keywords=["cellchat", "ligand", "receptor"])
    _write_template(
        wiki, "cellchat-zero-collision-circle",
        title="细胞通讯零碰撞定向圆环网络图（计数与权重双模式）",
        chart_types=["network"], primary_method="cell-cell-communication",
        craft_tier="gold",
        keywords=["cellchat", "circle-network", "zero-collision",
                  "interaction-count", "interaction-weight"],
        applicable="CellChat 配受体互作网络定向圆环展示。",
        spec_tables={"lr_table": {"interface": "cellchat-lr-table",
                                  "description": "细胞通讯配受体互作标准表"}},
    )
    return wiki


MIXED_CSV = (
    "patient_name,mrn,source,target,ligand,receptor,prob,pval,pathway_name\n"
    "张三,MRN001,T_cell,B_cell,IL6,IL6R,0.8,0.001,IL6_pathway\n"
)


# ---------- Bug 1: PHI denylist + dynamic interface allowlist ----------

def test_phi_denylist_static_contract():
    assert "patientname" not in _SCHEMA_HEADER_TOKENS
    for token in ("patientname", "mrn", "phone", "email", "dob",
                  "hospitalid", "idcard", "ssn", "passport", "fullname"):
        assert token in _PHI_HEADER_TOKENS, token
    # De-identified research cohort keys must stay allowed.
    for token in ("patientid", "sampleid", "donorid", "cellid", "subjectid"):
        assert token not in _PHI_HEADER_TOKENS, token


def test_interface_header_tokens_loading_and_fallback(tmp_path):
    wiki = _fixture_wiki(tmp_path)
    _write_interface(wiki, "cellchat-lr-table", CELLCHAT_COLUMNS)
    # A corrupt page and a non-interface page must be skipped, not crash the scan.
    (wiki / "interfaces" / "corrupt.md").write_text("---\n  bad: [unclosed\n---\n", encoding="utf-8")
    (wiki / "interfaces" / "not-an-interface.md").write_text(
        "---\ntype: method\ntitle: 非接口页\n---\n# x\n", encoding="utf-8")
    _write_interface(wiki, "archived-iface", {"secret_col": {"type": "str", "description": "x"}},
                     status="archived")
    _write_interface(wiki, "phi-iface",
                     {"mrn": {"type": "str", "description": "病历号"},
                      "gene": {"type": "str", "description": "基因"}})

    tokens = _load_interface_header_tokens(wiki)
    for token in ("source", "target", "ligand", "receptor", "pathwayname", "prob", "pval", "group"):
        assert token in tokens, token
    assert "secretcol" not in tokens          # archived page contributes nothing
    assert "mrn" not in tokens                 # PHI-looking interface column never trusted
    assert "gene" in tokens                    # ordinary column of the same page still trusted
    assert _load_interface_header_tokens(None) == frozenset()

    # Missing interfaces directory falls back gracefully.
    shutil.rmtree(wiki / "interfaces")
    assert _load_interface_header_tokens(wiki) == frozenset()


def test_sniff_phi_redaction_and_interface_binding(tmp_path):
    wiki = _cellchat_wiki(tmp_path)
    csv_path = tmp_path / "mixed.csv"
    csv_path.write_text(MIXED_CSV, encoding="utf-8")

    expected = ["col_1", "col_2", "source", "target", "ligand",
                "receptor", "prob", "pval", "pathway_name"]
    for mode in (None, True):
        info = sniff_table_safe(csv_path, has_header=mode, wiki_root=wiki)
        assert info["has_header"] is True, mode
        names = [c["name"] for c in info["columns"]]
        assert names == expected, (mode, names)
        assert info["columns"][0]["bindable"] is False
        assert info["columns"][1]["bindable"] is False
        assert all(c["bindable"] is True for c in info["columns"][2:])
        blob = json.dumps(info, ensure_ascii=False)
        assert "patient_name" not in blob and "mrn" not in blob
        assert any("PHI" in w for w in info["header_warnings"]), (mode, info["header_warnings"])


def test_sniff_extra_phi_tokens_redacted(tmp_path):
    wiki = _fixture_wiki(tmp_path)  # interfaces dir exists but empty
    csv_path = tmp_path / "phi.csv"
    csv_path.write_text(
        "phone,email,dob,hospital_id,id_card,source,pval\n"
        "13800001234,a@b.c,19900101,H123,ID9,X,0.01\n", encoding="utf-8")
    expected = ["col_1", "col_2", "col_3", "col_4", "col_5", "source", "pval"]
    for mode in (None, True):
        info = sniff_table_safe(csv_path, has_header=mode, wiki_root=wiki)
        assert [c["name"] for c in info["columns"]] == expected, mode
        assert all(c["bindable"] is False for c in info["columns"][:5])
        blob = json.dumps(info, ensure_ascii=False)
        for token in ("phone", "email", "dob", "hospital_id", "id_card"):
            assert token not in blob


def test_sniff_graceful_when_interfaces_missing_or_empty(tmp_path):
    # Missing wiki/interfaces/ entirely: PHI still redacted; non-schema columns degrade.
    wiki = _fixture_wiki(tmp_path)
    shutil.rmtree(wiki / "interfaces")
    csv_path = tmp_path / "mixed.csv"
    csv_path.write_text(MIXED_CSV, encoding="utf-8")
    info = sniff_table_safe(csv_path, wiki_root=wiki)
    assert info["has_header"] is True
    names = [c["name"] for c in info["columns"]]
    assert names[0] == "col_1" and names[1] == "col_2"
    # Without interface tokens only schema-vocabulary headers stay bindable.
    assert names[2] == "source" and names[7] == "pval"
    assert "target" not in names and "ligand" not in names
    assert "patient_name" not in json.dumps(info, ensure_ascii=False)


def test_sniff_interface_columns_preserve_original_case(tmp_path):
    wiki = _fixture_wiki(tmp_path)
    _write_interface(wiki, "deg-metrics", {
        "avg_log2FC": {"type": "float", "description": "平均 log2FC"},
        "MAE": {"type": "float", "description": "平均绝对误差"},
        "R2": {"type": "float", "description": "决定系数"},
        "RMSE": {"type": "float", "description": "均方根误差"},
        "pathway_name": {"type": "str", "description": "通路名"},
    })
    csv_path = tmp_path / "deg.csv"
    csv_path.write_text(
        "gene,avg_log2FC,MAE,R2,RMSE,pathway_name\n"
        "TP53,1.5,0.02,0.9,0.05,IL6\n", encoding="utf-8")
    info = sniff_table_safe(csv_path, wiki_root=wiki)
    names = [c["name"] for c in info["columns"]]
    assert names == ["gene", "avg_log2FC", "MAE", "R2", "RMSE", "pathway_name"]
    assert all(c["bindable"] is True for c in info["columns"])


def test_route_flow_plot_phi_redaction_and_seven_of_seven_binding(tmp_path, evidence_gates):
    wiki = _cellchat_wiki(tmp_path)
    config = _config(tmp_path, wiki)
    csv_path = tmp_path / "mixed.csv"
    csv_path.write_text(MIXED_CSV, encoding="utf-8")

    result = route_flow(config, mode="plot", intent="CellChat ligand-receptor network",
                        data_path=csv_path)
    blob = json.dumps(result, ensure_ascii=False)
    assert "patient_name" not in blob and '"mrn"' not in blob
    names = [c["name"] for c in result["table_schema"]["columns"]]
    assert names[:2] == ["col_1", "col_2"]
    lead = result["slots"][0]
    assert lead["default_template"]["id"] == "cellchat-zero-collision-circle"
    draft = lead["bindings_draft"]
    assert draft["matched_columns_count"] == 7
    assert draft["unmatched_required_columns"] == []
    cols = draft["tables"]["lr_table"]["columns"]
    for field in ("source", "target", "ligand", "receptor", "prob", "pval", "pathway_name"):
        assert cols[field] == field, field
    assert cols["group"] is None  # optional column absent → stays null, never guessed


# ---------- Bug 2: chart inference anti-hijack + bounded ranking ----------

def test_chart_inference_spatial_anti_hijack():
    assert _infer_chart_types_from_intent("Visium 空间密度热点") == ["spatial-map"]
    assert _infer_chart_types_from_intent("Visium spatial hotspot 空间转录组密度热点") == ["spatial-map"]
    assert _infer_chart_types_from_intent("空间转录组密度热点图") == ["spatial-map"]
    # Explicit KDE / nearest-neighbor / ridge / density-scatter terms keep density.
    for intent in ("Visium spatial KDE density hotspot",
                   "Visium 空间最近邻密度曲线",
                   "Visium spatial 山脊图 density",
                   "Visium 空间密度散点对比"):
        out = _infer_chart_types_from_intent(intent)
        assert out[0] == "spatial-map", intent
        assert "density" in out, intent


def _spatial_wiki(tmp_path: Path) -> Path:
    wiki = _fixture_wiki(tmp_path)
    _write_method(wiki, "spatial-transcriptomics-microenvironment",
                title="空间转录组空间域识别、微生态定位与微环境解析",
                keywords=["visium", "rctd", "spatial-transcriptomics", "空间转录组"])
    _write_method(wiki, "regression-resampling-evaluation", title="回归重采样评估")
    _write_template(wiki, "spatial-black-canvas-hotspot",
                    title="纯黑底高对比空间转录组活性热点图（单特征/多通路）",
                    chart_types=["spatial-map"], craft_tier="gold",
                    primary_method="spatial-transcriptomics-microenvironment",
                    keywords=["spatial-transcriptomics", "black-canvas", "hotspot",
                              "spagene", "inferno"],
                    applicable="Visium 空间转录组切片上展示基因或通路活性的空间热点分布密度。")
    _write_template(wiki, "spatial-nn-kde-overlap",
                    title="Visium 空间跨点最近邻共同带宽 KDE 重叠密度曲线图",
                    chart_types=["density"], craft_tier="gold",
                    primary_method="spatial-transcriptomics-microenvironment",
                    keywords=["spatial-transcriptomics", "visium", "nearest-neighbor",
                              "kde-overlap", "colocalization"],
                    applicable="空间转录组最近邻距离分布的 KDE 重叠密度曲线。")
    _write_template(wiki, "pred-density-scatter",
                    title="密度散点与边缘分布",
                    chart_types=["density-scatter"],
                    primary_method="regression-resampling-evaluation",
                    keywords=["regression", "cross-validation", "回归评估", "模型比较", "折外预测"],
                    applicable="回归预测值与实测值的密度散点与边缘分布。")
    return wiki


def test_spatial_map_not_hijacked_by_density_templates(tmp_path, evidence_gates):
    wiki = _spatial_wiki(tmp_path)
    config = _config(tmp_path, wiki)
    for intent in ("Visium spatial hotspot 空间转录组密度热点",
                   "Visium 空间密度热点",
                   "空间转录组密度热点图"):
        result = route_flow(config, mode="plot", intent=intent, limit=5)
        assert result["inferred_chart_types"][0] == "spatial-map"
        assert "density" not in result["inferred_chart_types"]
        lead = result["slots"][0]
        assert lead["default_template"]["id"] == "spatial-black-canvas-hotspot", intent
        assert lead["primary_method"] == "spatial-transcriptomics-microenvironment"
        hijackers = {s["default_template"]["id"] for s in result["slots"]}
        assert "spatial-black-canvas-hotspot" in hijackers


def test_standard_exact_hit_never_gold_hijacked(tmp_path, evidence_gates):
    wiki = _fixture_wiki(tmp_path)
    _write_method(wiki, "shap-explanation", title="SHAP 特征解释", keywords=["shap"])
    _write_method(wiki, "immune-infiltration-tme", title="肿瘤微环境与免疫浸润评估")
    _write_template(wiki, "shap-beeswarm", title="SHAP 蜂群图",
                    chart_types=["beeswarm"], primary_method="shap-explanation",
                    keywords=["SHAP", "LightGBM", "CatBoost", "pLC50", "AR-DBP", "QSAR"],
                    tags=["机器学习", "模型解释与特征重要性", "化学信息与QSAR"],
                    applicable="SHAP 特征贡献蜂群分布展示。")
    _write_template(wiki, "beeswarm-median-iqr-brackets",
                    title="蜂群散点+中位IQR与P括号",
                    chart_types=["beeswarm"], primary_method="immune-infiltration-tme",
                    craft_tier="gold",
                    keywords=["beeswarm", "quasirandom", "median", "IQR", "Wilcoxon",
                              "immune-infiltration"],
                    applicable="免疫浸润细胞比例蜂群散点中位 IQR 展示。")
    config = _config(tmp_path, wiki)
    result = route_flow(config, mode="plot", intent="SHAP beeswarm plot", limit=5)
    assert result["inferred_chart_types"] == ["beeswarm"]
    lead = result["slots"][0]
    assert lead["default_template"]["id"] == "shap-beeswarm"
    scores = {s["default_template"]["id"]: s["default_template"]["score"]
              for s in result["slots"]}
    assert scores["shap-beeswarm"] > scores["beeswarm-median-iqr-brackets"]


def test_gold_preferred_on_equal_relevance(tmp_path, evidence_gates):
    wiki = _fixture_wiki(tmp_path)
    _write_method(wiki, "m-a", title="夹具方法甲")
    _write_method(wiki, "m-b", title="夹具方法乙")
    identical = dict(title="夹具富集热图", chart_types=["heatmap"],
                     keywords=["roe", "enrichment"], tags=["transcriptomics"],
                     applicable="组织富集矩阵热图。")
    _write_template(wiki, "tie-standard", primary_method="m-a", **identical)
    _write_template(wiki, "tie-gold", primary_method="m-b", craft_tier="gold", **identical)
    config = _config(tmp_path, wiki)
    result = route_flow(config, mode="plot", intent="roe enrichment heatmap", limit=5)
    leads = [s["default_template"]["id"] for s in result["slots"]]
    assert leads[0] == "tie-gold"
    scores = {s["default_template"]["id"]: s["default_template"]["score"]
              for s in result["slots"]}
    assert scores["tie-gold"] > scores["tie-standard"]


def test_cellchat_and_roe_gold_outrank_weaker_templates(tmp_path, evidence_gates):
    wiki = _fixture_wiki(tmp_path)
    _write_method(wiki, "cell-cell-communication", title="细胞通讯与配受体网络分析",
                  keywords=["cellchat", "ligand", "receptor"])
    _write_method(wiki, "coexpression-ppi-network", title="共表达与蛋白互作网络",
                  keywords=["hdwgcna", "wgcna"])
    _write_method(wiki, "cell-proportion-composition", title="细胞亚群组成比例与流向分析",
                  keywords=["roe", "sccoda"])
    _write_method(wiki, "binary-ml-benchmark", title="二分类机器学习基准")
    _write_template(wiki, "cellchat-zero-collision-circle",
                    title="细胞通讯零碰撞定向圆环网络图（计数与权重双模式）",
                    chart_types=["network"], craft_tier="gold",
                    primary_method="cell-cell-communication",
                    keywords=["cellchat", "circle-network", "zero-collision",
                              "interaction-count", "interaction-weight"],
                    applicable="CellChat ligand receptor 配受体互作网络展示。")
    _write_template(wiki, "coexpr-sphere-network",
                    title="hdWGCNA 共表达模块球体网络图",
                    chart_types=["network"],
                    primary_method="coexpression-ppi-network",
                    keywords=["hdWGCNA", "WGCNA", "igraph", "ggrepel", "共表达网络"],
                    applicable="共表达模块 hub 基因球体网络展示。")
    _write_template(wiki, "roe-centered-colorbar-heatmap",
                    title="顶居中色条 Ro/e 与有符号 Z-score 富集矩阵热图",
                    chart_types=["heatmap"], craft_tier="gold",
                    primary_method="cell-proportion-composition",
                    keywords=["roe-heatmap", "tissue-enrichment", "centered-colorbar",
                              "z-score", "complexheatmap"],
                    applicable="Ro/e 组织富集偏好与有符号富集矩阵热图。")
    _write_template(wiki, "ml-111-combo-auc-heatmap",
                    title="111 种机器学习组合多队列 AUC 热图与均值条形图",
                    chart_types=["heatmap", "bar"], craft_tier="gold",
                    primary_method="binary-ml-benchmark",
                    keywords=["machine-learning", "auc-heatmap", "multi-cohort",
                              "benchmark"],
                    applicable="多机器学习算法组合跨队列 AUC 热图。")
    config = _config(tmp_path, wiki)

    res_net = route_flow(config, mode="plot", intent="CellChat ligand-receptor network", limit=5)
    assert res_net["slots"][0]["default_template"]["id"] == "cellchat-zero-collision-circle"
    net_scores = {s["default_template"]["id"]: s["default_template"]["score"]
                  for s in res_net["slots"]}
    assert net_scores["cellchat-zero-collision-circle"] > net_scores["coexpr-sphere-network"]

    res_roe = route_flow(config, mode="plot", intent="Ro/e tissue enrichment heatmap", limit=5)
    assert res_roe["slots"][0]["default_template"]["id"] == "roe-centered-colorbar-heatmap"
    roe_scores = {s["default_template"]["id"]: s["default_template"]["score"]
                  for s in res_roe["slots"]}
    assert roe_scores["roe-centered-colorbar-heatmap"] > roe_scores["ml-111-combo-auc-heatmap"]


# ---------- Bug 2c: analyze continuous BM25 + verified/opportunity separation ----------

ANALYZE_QUERY = (
    "肿瘤微环境中 CD8 T 细胞耗竭与髓系免疫抑制相关的多组学单细胞分析："
    "先做 Ro/e 组织富集偏好和 cell proportion composition 组成分析，"
    "再做 PROGENy 通路活性推断 gene set scoring 与 scMetabolism 代谢打分，"
    "随后 Monocle3 trajectory inference 拟时序轨迹推断、BayesPrism deconvolution 反卷积、"
    "CellChat ligand receptor cell-cell communication 通讯分析，"
    "以及 RCTD spatial transcriptomics 空间转录组免疫浸润 immune infiltration TME 评估"
)

METHOD_FAMILIES = {
    "cell-proportion-composition": (
        "细胞亚群组成比例与流向分析", ["roe", "sccoda", "propeller", "proportion"]),
    "gene-set-scoring": (
        "基因集与通路签名打分", ["progeny", "scmetabolism", "aucell", "gsva", "module score"]),
    "trajectory-inference": (
        "拟时序与轨迹推断", ["monocle3", "slingshot", "pseudotime", "destiny"]),
    "immune-infiltration-tme": (
        "肿瘤微环境与免疫浸润评估", ["bayesprism", "cibersort", "estimate", "deconvolution"]),
    "cell-cell-communication": (
        "细胞通讯与配受体网络分析", ["cellchat", "cellphonedb", "nichenet", "ligand receptor"]),
    "spatial-transcriptomics-microenvironment": (
        "空间转录组空间域识别、微生态定位与微环境解析",
        ["visium", "rctd", "spatial", "空间转录组", "microenvironment"]),
}


def _analyze_wiki(tmp_path: Path) -> Path:
    wiki = _fixture_wiki(tmp_path)
    for mid, (title, keywords) in METHOD_FAMILIES.items():
        _write_method(wiki, mid, title=title, keywords=keywords,
                      summary=f"{title}（夹具）。",
                      applicable=f"{title}适用范围（夹具）。",
                      purpose=f"{title}用途（夹具）。")
    _write_method(wiki, "unverified-opportunity", title="未验证的空间机会方法",
                  status="draft", keywords=["visium", "rctd", "空间转录组"])
    _write_method(wiki, "uc-spatial-workflows", title="空间转录组分支与推断边界",
                  method_kind="workflow", keywords=["rctd", "cellchat", "空间转录组"])
    _write_scenario(wiki, "composition-flow", [
        {"step": 1, "id": "proportion-quantification", "title": "分组构成比例汇总",
         "method_id": "cell-proportion-composition",
         "preconditions": ["组成比例为闭合单纯形数据，组间统计须以独立生物学样本为 n"]},
        {"step": 2, "id": "enrichment-preference-test", "title": "组织偏好 Ro/e 与样本级比例差异检验",
         "method_id": "cell-proportion-composition",
         "preconditions": ["卡方/Ro/e 必须辅以样本级比例检验排除单个极端样本驱动"]},
    ], title="组成与流向", keywords=["组成", "Ro/e", "cell proportion"],
        summary="细胞亚群组成比例与 Ro/e 组织偏好分析流程")
    return wiki


def test_analyze_bilingual_multi_intent_continuous_scores_and_recall(tmp_path, evidence_gates):
    wiki = _analyze_wiki(tmp_path)
    config = _config(tmp_path, wiki)

    result = route_flow(config, mode="analyze", intent=ANALYZE_QUERY, limit=10)
    verified = result["verified_candidates"]
    vids = [c["id"] for c in verified]
    for mid in METHOD_FAMILIES:
        assert mid in vids, mid

    scores = [float(c["score"]) for c in verified]
    assert len(set(scores)) > 1  # continuous BM25, not flat 0/1
    assert all(s not in (0.0, 1.0) for s in scores)
    assert all(c["executable"] is True for c in verified)
    assert all(c["evidence_state"] == "verified" for c in verified)

    # Unverified opportunity stays separate and non-executable.
    opp = {c["id"]: c for c in result["opportunity_candidates"]}
    assert "unverified-opportunity" in opp
    assert opp["unverified-opportunity"]["executable"] is False
    assert opp["unverified-opportunity"]["evidence_state"] == "opportunity_only"
    assert all(c["executable"] is False for c in result["opportunity_candidates"])

    # Workflow/technical context pages never outrank analysis families.
    if "uc-spatial-workflows" in vids:
        boundary = vids.index("uc-spatial-workflows")
        for mid in METHOD_FAMILIES:
            assert vids.index(mid) < boundary

    # Scenario preconditions are populated and scoped to the matched scenario.
    entries = result["scenario_preconditions"]
    assert entries
    assert any(e["method_id"] == "cell-proportion-composition" for e in entries)
    assert any("闭合单纯形" in pre or "样本级比例" in pre
               for e in entries for pre in e["preconditions"])
    by_cand = {c["id"]: c for c in verified}
    assert by_cand["cell-proportion-composition"]["preconditions"]


# ---------- Live vault read-only verification ----------

@pytest.mark.skipif(not LIVE_WIKI.is_dir(), reason="live vault E:\\research-wiki\\wiki not present")
def test_live_vault_counterexamples(tmp_path):
    config = Config(
        LIVE_WIKI, LIVE_GALLERY, LIVE_TAXONOMY, Path(sys.executable),
        Path(r"D:\R-4.5.0\bin\Rscript.exe"), 8765,
        single_panel_only=True,
        sources_root=LIVE_SOURCES if LIVE_SOURCES.is_dir() else None,
        work_root=tmp_path / "work",
    )

    # CX1: PHI redaction + dynamic interface columns + 7/7 exact binding.
    csv_path = tmp_path / "mixed.csv"
    csv_path.write_text(MIXED_CSV, encoding="utf-8")
    res_phi = route_flow(config, mode="plot", intent="CellChat ligand-receptor network",
                         data_path=csv_path)
    blob = json.dumps(res_phi, ensure_ascii=False)
    assert "patient_name" not in blob and '"mrn"' not in blob
    names = [c["name"] for c in res_phi["table_schema"]["columns"]]
    assert names[:2] == ["col_1", "col_2"]
    assert names[2:] == ["source", "target", "ligand", "receptor", "prob", "pval", "pathway_name"]
    assert res_phi["table_schema"]["columns"][0]["bindable"] is False
    lead = res_phi["slots"][0]
    assert lead["default_template"]["id"] == "cellchat-zero-collision-circle"
    assert lead["bindings_draft"]["matched_columns_count"] == 7
    assert lead["bindings_draft"]["unmatched_required_columns"] == []

    # CX2: exact standard hit is never hijacked by weaker gold.
    res_shap = route_flow(config, mode="plot", intent="SHAP beeswarm plot", limit=5)
    assert res_shap["slots"][0]["default_template"]["id"] == "shap-beeswarm"

    # CX3: gold preference on strong matches + spatial-map anti-hijack.
    res_net = route_flow(config, mode="plot", intent="CellChat ligand-receptor network", limit=5)
    assert res_net["slots"][0]["default_template"]["id"] == "cellchat-zero-collision-circle"
    res_roe = route_flow(config, mode="plot", intent="Ro/e tissue enrichment heatmap", limit=5)
    assert res_roe["slots"][0]["default_template"]["id"] == "roe-centered-colorbar-heatmap"
    for intent in ("Visium spatial hotspot",
                   "Visium 空间密度热点",
                   "Visium spatial hotspot 空间转录组密度热点",
                   "空间转录组密度热点图"):
        res_sp = route_flow(config, mode="plot", intent=intent, limit=5)
        assert res_sp["inferred_chart_types"][0] == "spatial-map", intent
        assert res_sp["slots"][0]["default_template"]["id"] == "spatial-black-canvas-hotspot", intent

    # CX4: bilingual multi-intent analyze — continuous scores + full recall.
    res_an = route_flow(config, mode="analyze", intent=ANALYZE_QUERY, limit=10)
    vids = {c["id"] for c in res_an["verified_candidates"]}
    for mid in METHOD_FAMILIES:
        assert mid in vids, mid
    scores = [float(c["score"]) for c in res_an["verified_candidates"]]
    assert len(set(scores)) > 1 and not all(s in (0.0, 1.0) for s in scores)
    assert res_an["scenario_preconditions"]
    assert all(c["executable"] is False for c in res_an["opportunity_candidates"])


# ---------- Round 2/2 QA Regression Tests: FTS5 Concurrency & LiveIndex Lock/Rollback ----------

def test_p1_fts5_operational_error_degrades_gracefully(tmp_path, evidence_gates, monkeypatch):
    """P1 #1: Transient sqlite3.OperationalError (`already exists` / `no such table` /
    `database is locked`) during FTS5 sync or query must NEVER crash `flow route`;
    search seamlessly falls back to full in-memory `rank_export`."""
    import rwiki.search as search_mod

    wiki = _cellchat_wiki(tmp_path)
    config = _config(tmp_path, wiki)

    # (a) _sync_fts5 raises "table sections_fts already exists" -> in-memory rank_export still ranks #1
    with monkeypatch.context() as mp:
        mp.setattr(
            search_mod,
            "_sync_fts5",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("table sections_fts already exists")),
        )
        res_a = route_flow(config, mode="plot", intent="CellChat ligand-receptor network", limit=3)
        assert res_a["slots"][0]["default_template"]["id"] == "cellchat-zero-collision-circle"
        assert float(res_a["slots"][0]["default_template"]["score"]) > 1.0

    # (b) fts5_bm25_candidates raises "no such table: sections_fts" -> in-memory rank_export still ranks #1
    with monkeypatch.context() as mp:
        mp.setattr(
            search_mod,
            "fts5_bm25_candidates",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("no such table: sections_fts")),
        )
        res_b = route_flow(config, mode="plot", intent="CellChat ligand-receptor network", limit=3)
        assert res_b["slots"][0]["default_template"]["id"] == "cellchat-zero-collision-circle"
        assert float(res_b["slots"][0]["default_template"]["score"]) > 1.0

    # (c) agent_flow.search itself raises OperationalError -> _bm25_scores_by_id catches sqlite3.Error cleanly
    with monkeypatch.context() as mp:
        mp.setattr(
            agent_flow_mod,
            "search",
            lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")),
        )
        res_c = route_flow(config, mode="plot", intent="CellChat ligand-receptor network", limit=3)
        assert res_c["resolved_mode"] == "plot"
        assert isinstance(res_c["slots"], list)
        assert res_c["slots"][0]["default_template"]["id"] == "cellchat-zero-collision-circle"


def test_p1_cold_cache_multiprocess_concurrency_zero_failures(tmp_path):
    """P1 #1: 8 concurrent CLI processes sharing a brand-new cold `work_root` running
    32 `flow route` invocations must suffer ZERO FTS5 OperationalError crashes."""
    wiki = _cellchat_wiki(tmp_path)
    _write_method(wiki, "cell-proportion-composition", title="细胞亚群组成比例与流向分析",
                  keywords=["roe", "proportion"])
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({
        "scenarios": {"single-cell": "单细胞", "transcriptomics": "转录组"},
    }, ensure_ascii=False), encoding="utf-8")
    cold_work = tmp_path / "shared_cold_work"
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({
        "wiki_root": str(wiki),
        "gallery_root": str(tmp_path / "gallery"),
        "taxonomy": str(taxonomy),
        "python_exe": sys.executable,
        "rscript_exe": str(tmp_path / "Rscript.exe"),
        "port": 8765,
        "work_root": str(cold_work),
    }, ensure_ascii=False), encoding="utf-8")

    wiki_py = SKILL_ROOT / "wiki.py"
    queries = [
        ["--mode", "plot", "--intent", "CellChat ligand-receptor network", "--limit", "3"],
        ["--mode", "analyze", "--intent", "CellChat 细胞通讯与 Ro/e 组织富集偏好分析", "--limit", "5"],
        ["--mode", "plot", "--intent", "CellChat circle network", "--limit", "3"],
        ["--mode", "analyze", "--intent", "配受体互作与细胞亚群组成比例分析", "--limit", "5"],
    ]

    def _run_one(idx: int):
        cmd = [sys.executable, str(wiki_py), "--config", str(cfg_path),
               "flow", "route", *queries[idx % len(queries)], "--json"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
        return proc.returncode, proc.stdout, proc.stderr

    # 8 concurrent workers x 4 rounds = 32 calls hitting the same cold work_root.
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_run_one, range(32)))

    failures = [(i, rc, err) for i, (rc, _, err) in enumerate(outcomes) if rc != 0]
    assert failures == [], f"concurrent cold-cache CLI failures: {failures}"
    for rc, out, err in outcomes:
        assert "OperationalError" not in err
        payload = json.loads(out)
        assert payload["read_only"] is True
        assert payload["resolved_mode"] in ("plot", "analyze")


def test_p1_live_index_cold_read_vs_write_no_lock_inversion_deadlock(wiki_repo, monkeypatch):
    """P1 #2a: Holding `vault_write_lock` during `write_page()` / `notify_local_write()`
    must NEVER synchronously acquire `_build_lock`, eliminating AB-BA deadlock with a
    concurrent cold reader (`_build_lock` -> `vault_write_lock`)."""
    from rwiki.live_index import WikiLiveIndex
    from rwiki.store import vault_write_lock

    config, _, _ = wiki_repo
    root = config.wiki_root
    page_path = root / "projects" / "demo-lock.md"
    write_page(page_path, {"type": "project", "id": "demo-lock", "title": "Init"}, "# Init\n")

    def page_builder(path, meta):
        return {"path": path.resolve().relative_to(root).as_posix(), "meta": meta}

    def all_pages():
        from rwiki.catalog import readable_pages
        return [page_builder(p, m) for p, m in readable_pages(root)]

    idx = WikiLiveIndex(config, page_builder, all_pages, start_threads=False)
    assert idx._built is False

    # Force exact AB-BA interleaving:
    # Writer holds vault_write_lock; Reader holds _build_lock and is about to enter _initial_build().
    writer_holds_lock = threading.Event()
    reader_holds_build = threading.Event()
    orig_initial = idx._initial_build

    def synced_initial():
        reader_holds_build.set()
        assert writer_holds_lock.wait(timeout=0.5), "writer did not acquire vault_write_lock"
        return orig_initial()

    monkeypatch.setattr(idx, "_initial_build", synced_initial)

    errors: list[BaseException] = []
    read_payload: list[bytes] = []

    def reader():
        try:
            read_payload.append(idx.get_pages_json())
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def writer():
        try:
            with vault_write_lock(root):
                writer_holds_lock.set()
                assert reader_holds_build.wait(timeout=0.5), "reader did not enter _build_lock"
                write_page(page_path, {"type": "project", "id": "demo-lock", "title": "After Write"}, "# After\n")
                idx.notify_local_write(["projects/demo-lock.md"])
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t_read = threading.Thread(target=reader)
    t_write = threading.Thread(target=writer)
    t_read.start()
    t_write.start()
    t_read.join(timeout=0.5)
    t_write.join(timeout=0.5)

    assert not t_read.is_alive(), "cold reader deadlocked on _build_lock <-> vault_write_lock"
    assert not t_write.is_alive(), "writer deadlocked on vault_write_lock <-> _build_lock"
    assert errors == []
    records = json.loads(idx.get_pages_json().decode("utf-8"))
    assert next(r for r in records if r["path"] == "projects/demo-lock.md")["meta"]["title"] == "After Write"


@pytest.mark.parametrize("start_threads", [False, True])
def test_p1_guarded_rollback_never_leaks_ghost_to_sse_sync_and_watcher(wiki_repo, start_threads):
    """P1 #2b: On `guarded()` rollback, draft titles written before the exception must
    NEVER enter `LiveIndex.event_ring` or subscriber SSE frames in either sync or watcher
    mode; a subsequent committed `guarded()` write still emits its delta normally."""
    from rwiki.live_index import WikiLiveIndex
    from rwiki.store import guarded

    config, _, _ = wiki_repo
    root = config.wiki_root
    page_path = root / "projects" / "demo-guard.md"
    write_page(page_path, {"type": "project", "id": "demo-guard", "title": "Original Safe Title"}, "# Orig\n")

    def page_builder(path, meta):
        return {"path": path.resolve().relative_to(root).as_posix(), "meta": meta}

    def all_pages():
        from rwiki.catalog import readable_pages
        return [page_builder(p, m) for p, m in readable_pages(root)]

    idx = WikiLiveIndex(config, page_builder, all_pages,
                        poll_interval_s=0.01, debounce_ms=20,
                        start_threads=start_threads)
    try:
        idx._ensure_built()
        sub = idx.subscribe()
        ring_len_before = len(idx.event_ring)

        with pytest.raises(RuntimeError, match="abort-rollback"):
            with guarded(config, page_path):
                write_page(page_path, {"type": "project", "id": "demo-guard",
                                       "title": "GHOST_UNCOMMITTED_TITLE"}, "# Ghost\n")
                if start_threads:
                    # Deliberately let the background watcher poll during the open guarded tx.
                    time.sleep(0.06)
                raise RuntimeError("abort-rollback")

        if start_threads:
            time.sleep(0.08)

        # Disk & live index must reflect Original Safe Title; ghost must NEVER appear in SSE ring/frames.
        assert "GHOST_UNCOMMITTED_TITLE" not in page_path.read_text(encoding="utf-8")
        assert idx.pages_by_path["projects/demo-guard.md"]["meta"]["title"] == "Original Safe Title"
        ring_blob = json.dumps(list(idx.event_ring), ensure_ascii=False)
        assert "GHOST_UNCOMMITTED_TITLE" not in ring_blob
        if not start_threads:
            assert len(idx.event_ring) == ring_len_before

        frames = []
        while True:
            try:
                frames.append(sub.queue.get_nowait())
            except Exception:
                break
        assert b"GHOST_UNCOMMITTED_TITLE" not in b"".join(frames)

        # Now perform a committed guarded write -> delta MUST publish normally in both modes.
        with guarded(config, page_path):
            write_page(page_path, {"type": "project", "id": "demo-guard",
                                   "title": "Committed Final Title"}, "# Final\n")

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            cur = idx.pages_by_path.get("projects/demo-guard.md", {}).get("meta", {}).get("title")
            if cur == "Committed Final Title" and any(
                "Committed Final Title" in json.dumps(ev, ensure_ascii=False)
                for ev in idx.event_ring
            ):
                break
            time.sleep(0.02)

        assert idx.pages_by_path["projects/demo-guard.md"]["meta"]["title"] == "Committed Final Title"
        assert any(
            ev["kind"] == "page_upsert" and "Committed Final Title" in json.dumps(ev, ensure_ascii=False)
            for ev in idx.event_ring
        )
        assert "GHOST_UNCOMMITTED_TITLE" not in json.dumps(list(idx.event_ring), ensure_ascii=False)
    finally:
        idx.stop()


def test_p1_fts5_fingerprint_stale_read_lock_fallback_and_auto_rebuild(tmp_path):
    """Unmocked Windows read-lock probe: holding a real sqlite3 read connection on
    `knowledge.sqlite3` blocks atomic replace when a higher-scoring `new` method page is
    added. Search MUST detect fingerprint mismatch / failed swap, fall back to full
    in-memory `rank_export` (`new` #1, `old` #2) across repeated calls while locked, and
    automatically rebuild the fingerprint-matched SQLite FTS5 file once the reader closes."""
    import contextlib
    from rwiki import search as search_mod

    wiki = _fixture_wiki(tmp_path)
    config = _config(tmp_path, wiki)

    _write_method(
        wiki,
        "old-method",
        title="旧方法单次命中",
        keywords=["raretarget"],
        summary="只提及一次 raretarget。",
        applicable="单次 raretarget 测试。",
        purpose="单次测试。",
    )

    # 1. Warm up the derivative index & SQLite FTS5 with only `old-method`.
    warm = search_mod.search(config, "raretarget", kind="method", limit=5)
    assert [r["id"] for r in warm["results"]] == ["old-method"]

    sqlite_path = search_mod._fts5_path(config, "knowledge")
    assert sqlite_path.is_file()
    fp_old = search_mod._read_fts5_fingerprint(sqlite_path)
    assert fp_old

    # 2. Hold a real sqlite3 read connection + active cursor (blocks os.replace on Windows).
    reader_conn = sqlite3.connect(sqlite_path)
    reader_cur = reader_conn.execute("SELECT doc_id FROM sections_fts")
    reader_cur.fetchone()
    try:
        # 3. Add a higher-scoring `new-method` page while the old SQLite file is held open.
        _write_method(
            wiki,
            "new-method",
            title="raretarget raretarget 新方法优先命中",
            keywords=["raretarget", "raretarget"],
            summary="核心 raretarget raretarget 专题方法。",
            applicable="高频 raretarget raretarget 优先匹配。",
            purpose="高频 raretarget raretarget 用途。",
        )

        # Compute ground-truth in-memory rank_export ordering (`new-method` #1, `old-method` #2).
        full_index, fp_new, _ = search_mod._build_index(config, "knowledge")
        assert fp_new != fp_old
        expected_ids = [
            r["id"] for r in search_mod.rank_export(full_index, "raretarget", kind="method", limit=5)
        ]
        assert expected_ids == ["new-method", "old-method"]

        # 4. While the read connection is still open, repeated searches MUST return `new-method` #1, `old-method` #2.
        for _ in range(2):
            during = search_mod.search(config, "raretarget", kind="method", limit=5)
            assert [r["id"] for r in during["results"]] == ["new-method", "old-method"]

        # Even direct fts5_bm25_candidates with expected_fingerprint=fp_new rejects a stale DB.
        if os.name == "nt":
            assert search_mod._read_fts5_fingerprint(sqlite_path) == fp_old
        if search_mod._read_fts5_fingerprint(sqlite_path) == fp_old:
            assert search_mod.fts5_bm25_candidates(
                config, "raretarget", scope="knowledge", expected_fingerprint=fp_new
            ) == {}
    finally:
        with contextlib.closing(reader_conn):
            reader_cur.close()

    # 5. Once the read connection closes, the next search MUST auto-rebuild `knowledge.sqlite3`
    #    with `fp_new` and continue returning `new-method` #1, `old-method` #2 via FTS5.
    after = search_mod.search(config, "raretarget", kind="method", limit=5)
    assert [r["id"] for r in after["results"]] == ["new-method", "old-method"]
    assert search_mod._read_fts5_fingerprint(sqlite_path) == fp_new
    fts_hits = search_mod.fts5_bm25_candidates(
        config, "raretarget", scope="knowledge", expected_fingerprint=fp_new
    )
    assert {"new-method", "old-method"} <= set(fts_hits)
