"""Tests for Item #209 P0+P1 hardening: isolated cwd, real artifact gate, determinism check, LC_COLLATE, paper_deps."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import write_config
from rwiki import paper_deps, paper_workflow
from rwiki.cli import main as cli_main
from rwiki.config import Config
from rwiki.pages import write_page
from rwiki.recipes import _r_env
from rwiki.store import init


def _make_wiki(tmp_path: Path) -> tuple[Config, Path]:
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    gallery.mkdir(parents=True, exist_ok=True)
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({"scenarios": {"single-cell": {"label": "单细胞分析"}}}), encoding="utf-8")
    cfg = Config(
        wiki,
        gallery,
        taxonomy,
        Path(sys.executable),
        Path("Rscript"),
        8765,
        sources_root=tmp_path / "sources",
        work_root=tmp_path / "work",
    )
    init(cfg)
    return cfg, write_config(tmp_path / "config.json", wiki)


def _seed_method(cfg: Config, mid: str, impl_id: str, verify_body: str) -> Path:
    asset = cfg.wiki_root / f"methods/{mid}"
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "example").mkdir(parents=True, exist_ok=True)
    (asset / "code/algo.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
    (asset / f"example/verify_{impl_id}.py").write_text(verify_body, encoding="utf-8")
    write_page(
        cfg.wiki_root / f"methods/{mid}.md",
        {
            "type": "method",
            "id": mid,
            "title": f"方法 {mid}",
            "status": "draft",
            "method_kind": "analysis",
            "purposes": ["注释与参考映射"],
            "tags": ["single-cell"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": f"{mid} 摘要。",
            "data_contract": {"input": "counts", "output": "table"},
            "implementations": [
                {
                    "id": impl_id,
                    "title": f"实现 {impl_id}",
                    "language": "Python",
                    "impl_tier": "default",
                    "modality": "scRNA-seq",
                    "entrypoint": "code/algo.py:run",
                    "dependencies": [],
                }
            ],
        },
        f"# 方法 {mid}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    (asset / "runtime.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "method",
                "id": mid,
                "implementations": [
                    {
                        "id": impl_id,
                        "entry": "code/algo.py",
                        "entry_function": "run",
                        "language": "Python",
                        "runtime_mode": "standalone",
                        "files": ["code/algo.py"],
                        "required_packages": {},
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return asset


# ------------------------------------------------------------------ P0-1a: Isolated temp cwd


def test_verify_method_runs_in_isolated_temp_cwd_without_polluting_asset(tmp_path: Path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    script = (
        "import argparse, json\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
        "junk = Path.cwd() / '-p'\n"
        "junk.mkdir(parents=True, exist_ok=True)\n"
        "(junk / 'pollute.txt').write_text('should not enter asset or out', encoding='utf-8')\n"
        "(a.out / 'result.csv').write_text('x\\n1\\n', encoding='utf-8')\n"
        "(a.out / 'params_used.json').write_text(json.dumps({'python_version': '3.12', 'estimator': 'demo'}), encoding='utf-8')\n"
        "(a.out / 'checks.json').write_text(json.dumps({'scope': 'cwd isolation', 'checks': ['ok=true']}), encoding='utf-8')\n"
    )
    asset = _seed_method(cfg, "m-cwd", "impl-cwd", script)
    rc = cli_main(["--config", str(cfg_path), "verify-method", "m-cwd", "--impl", "impl-cwd", "--require-params-used"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert not (asset / "-p").exists(), "verify_* cwd writes must never pollute method asset directory"
    assert "pollute.txt" not in out["output_sha256"]
    assert "result.csv" in out["output_sha256"]


# ------------------------------------------------------------------ P0-1b: >= 1 real data/chart artifact under --require-params-used


@pytest.mark.parametrize(
    ("case_id", "extra_writes"),
    [
        ("meta_only", ""),
        (
            "upper_meta_only",
            "(a.out / 'params_used.JSON').write_text(json.dumps({'r_version': '4.5.0', 'estimator': 'ols'}), encoding='utf-8')\n"
            "(a.out / 'checks.JSON').write_text(json.dumps({'scope': 'upper meta only', 'checks': ['ok=true']}), encoding='utf-8')\n",
        ),
        ("zero_byte_csv", "(a.out / 'result.csv').write_bytes(b'')\n"),
        ("log_only", "(a.out / 'run.log').write_text('info: done\\n', encoding='utf-8')\n"),
    ],
)
def test_require_params_used_blocks_non_artifact_outputs_and_preserves_receipt(
    tmp_path: Path, capsys, case_id: str, extra_writes: str
):
    cfg, cfg_path = _make_wiki(tmp_path)
    base_header = (
        "import argparse, json\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
    )
    if case_id == "upper_meta_only":
        body = base_header + extra_writes
    else:
        body = (
            base_header
            + "(a.out / 'params_used.json').write_text(json.dumps({'r_version': '4.5.0', 'estimator': 'ols'}), encoding='utf-8')\n"
            + "(a.out / 'checks.json').write_text(json.dumps({'scope': 'meta only', 'checks': ['ok=true']}), encoding='utf-8')\n"
            + extra_writes
        )
    mid = f"m-{case_id.replace('_', '-')}"
    asset = _seed_method(cfg, mid, "impl-meta", body)
    rec_path = asset / "verification/impl-meta.json"
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    sentinel = b'{"schema_version": 1, "state": "prior_sentinel"}\n'
    rec_path.write_bytes(sentinel)

    rc = cli_main(["--config", str(cfg_path), "verify-method", mid, "--impl", "impl-meta", "--require-params-used"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "真实数据或图表产物" in captured.err
    assert rec_path.read_bytes() == sentinel, "Must preserve prior receipt byte-for-byte on failure"

    # Once a non-empty real artifact is produced, --require-params-used succeeds
    with_artifact_script = body + "(a.out / 'scores.csv').write_text('id,s\\na,1.0\\n', encoding='utf-8')\n"
    (asset / "example/verify_impl-meta.py").write_text(with_artifact_script, encoding="utf-8")
    rc_ok = cli_main(["--config", str(cfg_path), "verify-method", mid, "--impl", "impl-meta", "--require-params-used"])
    assert rc_ok == 0
    out_ok = json.loads(capsys.readouterr().out)
    assert "scores.csv" in out_ok["output_sha256"]


# ------------------------------------------------------------------ P0-1c: --check-determinism


def test_verify_method_check_determinism_pass_and_drift_rejection(tmp_path: Path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)

    # 1. Deterministic script passes --check-determinism
    det_script = (
        "import argparse, json\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
        "(a.out / 'scores.csv').write_text('gene,val\\nA,1.25\\nB,2.50\\n', encoding='utf-8')\n"
        "(a.out / 'params_used.json').write_text(json.dumps({'python_version': '3.12', 'estimator': 'det'}), encoding='utf-8')\n"
        "(a.out / 'checks.json').write_text(json.dumps({'scope': 'det pass', 'checks': ['ok=true']}), encoding='utf-8')\n"
    )
    _seed_method(cfg, "m-det-ok", "impl-det", det_script)
    rc_ok = cli_main([
        "--config", str(cfg_path), "verify-method", "m-det-ok", "--impl", "impl-det",
        "--require-params-used", "--check-determinism",
    ])
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["state"] == "verified"

    # 2. Script sensitive to PYTHONHASHSEED fails --check-determinism and preserves prior receipt
    nondet_script = (
        "import argparse, json, os\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
        "seed_val = os.environ.get('PYTHONHASHSEED', 'none')\n"
        "(a.out / 'scores.csv').write_text(f'seed,{seed_val}\\n', encoding='utf-8')\n"
        "(a.out / 'params_used.json').write_text(json.dumps({'python_version': '3.12', 'estimator': 'nondet'}), encoding='utf-8')\n"
        "(a.out / 'checks.json').write_text(json.dumps({'scope': 'nondet', 'checks': ['ok=true']}), encoding='utf-8')\n"
    )
    asset_bad = _seed_method(cfg, "m-det-bad", "impl-nd", nondet_script)
    rec_bad = asset_bad / "verification/impl-nd.json"
    rec_bad.parent.mkdir(parents=True, exist_ok=True)
    sentinel = b'{"schema_version": 1, "state": "keep_me"}\n'
    rec_bad.write_bytes(sentinel)

    rc_bad = cli_main([
        "--config", str(cfg_path), "verify-method", "m-det-bad", "--impl", "impl-nd",
        "--check-determinism",
    ])
    captured = capsys.readouterr()
    assert rc_bad == 1
    assert "scores.csv" in captured.err
    assert rec_bad.read_bytes() == sentinel, "Drifted --check-determinism must preserve prior receipt byte-for-byte"


# ------------------------------------------------------------------ P0-2: recipes._r_env LC_COLLATE=C (clears LC_ALL)


def test_r_env_clears_lc_all_and_determinism_restores_parent(tmp_path: Path, monkeypatch, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    parent_lc = "English_United States.utf8"
    monkeypatch.setenv("LC_ALL", parent_lc)

    env = _r_env(cfg)
    assert "LC_ALL" not in env, "_r_env must drop parent LC_ALL so LC_COLLATE=C takes effect"
    assert env["LC_COLLATE"] == "C"
    assert env["LANGUAGE"] == "en"

    # --check-determinism Pass 2 must restore parent LC_ALL (Pass 1 sees "C", Pass 2 sees parent_lc -> drift detected)
    lc_probe_script = (
        "import argparse, json, os\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
        "(a.out / 'lc_probe.txt').write_text(os.environ.get('LC_ALL', ''), encoding='utf-8')\n"
        "(a.out / 'params_used.json').write_text(json.dumps({'python_version': '3.12', 'estimator': 'lc'}), encoding='utf-8')\n"
        "(a.out / 'checks.json').write_text(json.dumps({'scope': 'lc probe', 'checks': ['ok=true']}), encoding='utf-8')\n"
    )
    _seed_method(cfg, "m-lc-probe", "impl-lc", lc_probe_script)
    rc = cli_main(["--config", str(cfg_path), "verify-method", "m-lc-probe", "--impl", "impl-lc", "--check-determinism"])
    assert rc == 1
    assert "lc_probe.txt" in capsys.readouterr().err


@pytest.mark.r
def test_r_env_real_rscript_lc_collate_c(tmp_path: Path, monkeypatch):
    raw_r = os.environ.get("RWIKI_RSCRIPT") or shutil.which("Rscript")
    rscript = Path(raw_r) if raw_r else None
    if rscript is None or not rscript.is_file():
        pytest.skip("Rscript not installed")

    cfg = Config(
        tmp_path / "wiki",
        tmp_path / "gallery",
        tmp_path / "taxonomy.json",
        Path(sys.executable),
        rscript,
        8765,
        work_root=tmp_path / "work",
    )
    monkeypatch.setenv("LC_ALL", "English_United States.utf8")
    env = _r_env(cfg)
    assert "LC_ALL" not in env
    assert env["LC_COLLATE"] == "C"

    proc = subprocess.run(
        [str(rscript), "--vanilla", "-e", 'cat(Sys.getlocale("LC_COLLATE"))'],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        shell=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "C"


# ------------------------------------------------------------------ P0-3: paper_deps relocation + quietly=TRUE optional hints


def test_extract_r_packages_static_quietly_optional_and_paper_deps_relocation(tmp_path: Path):
    assert paper_workflow.deps_check is paper_deps.deps_check
    assert paper_workflow._extract_r_packages_static is paper_deps._extract_r_packages_static
    assert paper_workflow._extract_r_packages_static_split is paper_deps._extract_r_packages_static_split
    pw_lines = len(Path(paper_workflow.__file__).read_text(encoding="utf-8").splitlines())
    assert pw_lines <= 2200, f"paper_workflow.py should stay <= 2200 lines (got {pw_lines})"

    # Backward-compatible single-set return contract
    single = paper_workflow._extract_r_packages_static("library(ggplot2)")
    assert isinstance(single, set)
    assert single == {"ggplot2"}

    r_code = """
    library(Seurat)
    require("limma")
    x <- Seurat::CreateSeuratObject(counts)
    if (requireNamespace("OmnipathR", quietly = TRUE)) {
      message("optional probe")
    }
    if (requireNamespace("BiocStyle", quietly = T)) {
      message("optional short T")
    }
    if (requireNamespace(quietly = TRUE, package = "Liana")) {
      message("reordered named args")
    }
    if (requireNamespace("Seurat", quietly = TRUE)) {
      message("already required above")
    }
    requireNamespace("BiocParallel")
    requireNamespace("edgeR", quietly = FALSE)
    """
    assert paper_workflow._extract_r_packages_static(r_code) == {"Seurat", "limma", "BiocParallel", "edgeR"}
    req, opt = paper_deps._extract_r_packages_static_split(r_code)
    assert req == {"Seurat", "limma", "BiocParallel", "edgeR"}
    assert opt == {"OmnipathR", "BiocStyle", "Liana"}

    # End-to-end deps_check: OmnipathR with quietly=TRUE goes to optional_static_hints, never blocks missing
    cfg, _ = _make_wiki(tmp_path)
    pdir = cfg.sources_root / "papers" / "2026-quiet-opt"
    (pdir / "src").mkdir(parents=True, exist_ok=True)
    (pdir / "paper.json").write_text(
        json.dumps({"schema_version": 1, "paper_id": "2026-quiet-opt", "title": "Quiet Probe Test"}),
        encoding="utf-8",
    )
    (pdir / "src" / "01_probe.R").write_text(
        'if (requireNamespace("OmnipathR", quietly = TRUE)) message("probe")\n',
        encoding="utf-8",
    )
    rep = paper_workflow.deps_check(cfg, "2026-quiet-opt", record=False)
    assert rep["missing"] == []
    assert rep["unknown"] == []
    assert "OmnipathR" in rep["optional_static_hints"]["r"]
