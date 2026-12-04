"""Tests for Item #144 lightweight deterministic params_used & lint CLI gates."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from conftest import write_config
from rwiki.cli import main as cli_main
from rwiki.config import Config
from rwiki.errors import WikiError
from rwiki.lint import lint
from rwiki.method_verify import verify_method
from rwiki.pages import write_page
from rwiki.push_guard import ABS_RE
from rwiki.store import init


def _make_wiki(tmp_path: Path) -> tuple[Config, Path]:
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    gallery.mkdir(parents=True, exist_ok=True)
    taxonomy = tmp_path / "taxonomy.json"
    taxonomy.write_text(json.dumps({"scenarios": {"single-cell": {"label": "单细胞分析"}}}), encoding="utf-8")
    cfg = Config(wiki, gallery, taxonomy, Path(sys.executable), Path("Rscript"), 8765, work_root=tmp_path / "work")
    init(cfg)
    return cfg, write_config(tmp_path / "config.json", wiki)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_method(
    cfg: Config,
    mid: str,
    impl_id: str,
    verify_body: str,
    *,
    method_kind: str = "analysis",
    status: str = "draft",
) -> Path:
    asset = cfg.wiki_root / f"methods/{mid}"
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "example").mkdir(parents=True, exist_ok=True)
    (asset / "code/algo.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
    (asset / f"example/verify_{impl_id}.py").write_text(verify_body, encoding="utf-8")
    meta = {
        "type": "method",
        "id": mid,
        "title": f"方法 {mid}",
        "status": status,
        "method_kind": method_kind,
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
    }
    if method_kind == "analysis":
        meta["purposes"] = ["注释与参考映射"]
    if status == "archived":
        meta["archived_from"] = "draft"
    page = cfg.wiki_root / f"methods/{mid}.md"
    write_page(
        page,
        meta,
        f"# 方法 {mid}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n## 用途\n测试。\n\n<!-- user:start -->\n<!-- user:end -->\n",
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


def _verify_script(checks_expr: str, params_write: str = "") -> str:
    return (
        "import argparse, json\n"
        "from pathlib import Path\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--code', type=Path, required=True)\n"
        "p.add_argument('--example', type=Path, required=True)\n"
        "p.add_argument('--out', type=Path, required=True)\n"
        "a = p.parse_args()\n"
        f"{params_write}\n"
        f"(a.out / 'checks.json').write_text(json.dumps({checks_expr}), encoding='utf-8')\n"
    )


# ------------------------------------------------------------------ Module A: verify-method params_used


def test_verify_method_params_used_json_and_checks_fallback(tmp_path: Path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)
    params_obj = {
        "package_versions": {"numpy": "1.26.4", "Seurat": "5.1.0"},
        "estimator": "ols_hc3",
        "repo_url": "https://github.com/org/repo",
        "ratio": "10/20",
        "seed": 42,
    }
    asset1 = _seed_method(
        cfg,
        "m-json",
        "impl-a",
        _verify_script(
            "{'scope': 'params_used.json happy path', 'checks': ['ok=true']}",
            f"(a.out / 'params_used.json').write_text(json.dumps({params_obj!r}), encoding='utf-8')",
        ),
    )
    rc = cli_main(["--config", str(cfg_path), "verify-method", "m-json", "--impl", "impl-a", "--require-params-used"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["params_used_verified"] is True
    assert out["params_used_source"] == "params_used.json"
    assert out["params_used_keys"] == ["estimator", "package_versions", "ratio", "repo_url", "seed"]
    assert out["has_version_field"] is True
    assert out["has_estimator_field"] is True
    assert out["params_used_has_abs_path"] is False
    raw_receipt = (asset1 / "verification/impl-a.json").read_text(encoding="utf-8")
    assert ABS_RE.search(raw_receipt) is None
    rec = json.loads(raw_receipt)
    assert rec["params_used_verified"] is True
    assert rec["params_used_source"] == "params_used.json"

    # Fallback to checks.json["params_used"] with estimator_scope + python_version
    fallback_checks = {
        "scope": "checks.json fallback path",
        "checks": ["ok=true"],
        "params_used": {"python_version": "3.12.0", "estimator_scope": "within_slice"},
    }
    asset2 = _seed_method(cfg, "m-fallback", "impl-b", _verify_script(repr(fallback_checks)))
    rc2 = cli_main(["--config", str(cfg_path), "verify-method", "m-fallback", "--impl", "impl-b", "--require-params-used"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["params_used_verified"] is True
    assert out2["params_used_source"] == "checks.json"
    assert out2["has_version_field"] is True
    assert out2["has_estimator_field"] is True
    assert json.loads((asset2 / "verification/impl-b.json").read_text(encoding="utf-8"))["params_used_source"] == "checks.json"


@pytest.mark.parametrize(
    ("case_id", "params_write", "expect_substr"),
    [
        ("missing", "", "缺少 params_used.json"),
        ("empty_dict", "(a.out / 'params_used.json').write_text('{}', encoding='utf-8')", "非空 JSON 对象"),
        ("non_dict", "(a.out / 'params_used.json').write_text('[1, 2]', encoding='utf-8')", "非空 JSON 对象"),
        ("bad_json", "(a.out / 'params_used.json').write_text('{broken', encoding='utf-8')", "解析失败"),
        (
            "win_abs_path",
            "(a.out / 'params_used.json').write_text(json.dumps({'r_version': '4.5.0', 'estimator': 'x', 'in': r'E:\\secret\\data.csv'}), encoding='utf-8')",
            "本机绝对路径",
        ),
        (
            "unix_abs_path",
            "(a.out / 'params_used.json').write_text(json.dumps({'r_version': '4.5.0', 'estimator': 'x', 'nested': ['/Users/alice/private.rds']}), encoding='utf-8')",
            "本机绝对路径",
        ),
        (
            "home_abs_path",
            "(a.out / 'params_used.json').write_text(json.dumps({'r_version': '4.5.0', 'estimator': 'x', 'p': '/home/bob/run'}), encoding='utf-8')",
            "本机绝对路径",
        ),
        (
            "missing_version",
            "(a.out / 'params_used.json').write_text(json.dumps({'seed': 1, 'estimator': 'ols', 'package_versions': {}}), encoding='utf-8')",
            "version",
        ),
        (
            "missing_estimator",
            "(a.out / 'params_used.json').write_text(json.dumps({'r_version': '4.5.0', 'estimator': '   '}), encoding='utf-8')",
            "estimator",
        ),
    ],
)
def test_verify_method_require_params_used_blocks_invalid_cases(
    tmp_path: Path, capsys, case_id: str, params_write: str, expect_substr: str
):
    cfg, cfg_path = _make_wiki(tmp_path)
    mid = f"m-{case_id.replace('_', '-')}"
    asset = _seed_method(
        cfg,
        mid,
        "impl-neg",
        _verify_script("{'scope': 'neg case', 'checks': ['ok=true']}", params_write),
    )
    rc = cli_main(["--config", str(cfg_path), "verify-method", mid, "--impl", "impl-neg", "--require-params-used"])
    captured = capsys.readouterr()
    assert rc == 1
    assert expect_substr in captured.err
    assert not (asset / "verification/impl-neg.json").exists(), "Failed --require-params-used must not write passed receipt"

    # Without --require-params-used (default legacy mode), verification succeeds and records audit fields safely
    res = verify_method(cfg, mid, "impl-neg", require_params_used=False)
    assert res["state"] == "verified"
    raw_receipt = (asset / "verification/impl-neg.json").read_text(encoding="utf-8")
    assert ABS_RE.search(raw_receipt) is None
    if "abs_path" in case_id:
        assert res["params_used_has_abs_path"] is True
        assert res["params_used_verified"] is False
    elif case_id in ("missing", "empty_dict", "non_dict", "bad_json"):
        assert res["params_used_verified"] is False
    elif case_id == "missing_version":
        assert res["params_used_verified"] is True
        assert res["has_version_field"] is False
    elif case_id == "missing_estimator":
        assert res["params_used_verified"] is True
        assert res["has_estimator_field"] is False


# ------------------------------------------------------------------ Module B: lint.py tier-2 warnings


def test_lint_tier2_warnings_precision_and_workflow_exclusion(tmp_path: Path, capsys):
    cfg, cfg_path = _make_wiki(tmp_path)

    # 1. Active analysis method with: registered helper (via runtime.json + code meta), 1 orphan code, 1 missing verify, 1 missing receipt, 1 unverified receipt, 1 compliant impl
    mid = "active-analysis"
    asset = cfg.wiki_root / f"methods/{mid}"
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "example").mkdir(parents=True, exist_ok=True)
    (asset / "verification").mkdir(parents=True, exist_ok=True)
    f_ok = asset / "code/ok_impl.py"
    f_helper = asset / "code/helper_rt.py"
    f_meta_code = asset / "code/helper_meta.R"
    f_legacy = asset / "code/legacy_impl.R"
    f_orphan = asset / "code/orphan_unused.py"
    for f in (f_ok, f_helper, f_meta_code, f_legacy, f_orphan):
        f.write_text("# code\n", encoding="utf-8")
    (asset / "example/verify_ok-impl.py").write_text("print('ok')\n", encoding="utf-8")
    # Note: intentionally NO example/verify_legacy-impl.R
    (asset / "verification/ok-impl.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "implementation": "ok-impl",
                "state": "passed",
                "scope": "ok",
                "command": "<PYTHON>",
                "checks": ["ok"],
                "environment": {"runtime": "Python"},
                "files": {"code/ok_impl.py": _sha256(f_ok), "code/helper_rt.py": _sha256(f_helper)},
                "params_used_verified": True,
            }
        ),
        encoding="utf-8",
    )
    (asset / "verification/legacy-impl.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "implementation": "legacy-impl",
                "state": "passed",
                "scope": "legacy",
                "command": "<RSCRIPT>",
                "checks": ["ok"],
                "environment": {"runtime": "R"},
                "files": {"code/legacy_impl.R": _sha256(f_legacy)},
            }
        ),
        encoding="utf-8",
    )
    (asset / "runtime.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "method",
                "id": mid,
                "implementations": [
                    {
                        "id": "ok-impl",
                        "entry": "code/ok_impl.py",
                        "entry_function": "run",
                        "language": "Python",
                        "runtime_mode": "standalone",
                        "files": ["code/ok_impl.py", "code/helper_rt.py"],
                        "required_packages": {},
                    },
                    {
                        "id": "legacy-impl",
                        "entry": "code/legacy_impl.R",
                        "entry_function": "run",
                        "language": "R",
                        "runtime_mode": "standalone",
                        "files": ["code/legacy_impl.R"],
                        "required_packages": {},
                    },
                    {
                        "id": "noreceipt-impl",
                        "entry": "code/ok_impl.py",
                        "entry_function": "run",
                        "language": "Python",
                        "runtime_mode": "standalone",
                        "files": ["code/ok_impl.py"],
                        "required_packages": {},
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    write_page(
        cfg.wiki_root / f"methods/{mid}.md",
        {
            "type": "method",
            "id": mid,
            "title": "活跃分析方法",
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
            "summary": "摘要。",
            "data_contract": {"input": "counts", "output": "table"},
            "code": ["code/helper_meta.R"],
            "implementations": [
                {
                    "id": "ok-impl",
                    "title": "已达标实现",
                    "language": "Python",
                    "impl_tier": "default",
                    "modality": "scRNA-seq",
                    "entrypoint": "code/ok_impl.py:run",
                    "dependencies": [],
                    "verification": "verification/ok-impl.json",
                },
                {
                    "id": "legacy-impl",
                    "title": "历史实现",
                    "language": "R",
                    "impl_tier": "variant",
                    "modality": "Bulk RNA-seq",
                    "entrypoint": "code/legacy_impl.R:run",
                    "dependencies": [],
                    "verification": "verification/legacy-impl.json",
                },
                {
                    "id": "noreceipt-impl",
                    "title": "缺收据实现",
                    "language": "Python",
                    "impl_tier": "variant",
                    "modality": "Visium ST",
                    "entrypoint": "code/ok_impl.py:run",
                    "dependencies": [],
                },
            ],
        },
        "# 活跃分析方法\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # 2. Workflow method (MUST be strictly skipped)
    wf = cfg.wiki_root / "methods/paper-wf"
    (wf / "code").mkdir(parents=True, exist_ok=True)
    (wf / "code/01_step.py").write_text("print(1)\n", encoding="utf-8")
    write_page(
        cfg.wiki_root / "methods/paper-wf.md",
        {
            "type": "method",
            "id": "paper-wf",
            "title": "文献流程",
            "status": "draft",
            "method_kind": "workflow",
            "tags": ["single-cell"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": "流程摘要。",
            "data_contract": {"input": "raw", "output": "figs"},
            "implementations": [],
        },
        "# 文献流程\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    # 3. Archived analysis method (MUST be strictly skipped)
    arch = cfg.wiki_root / "methods/old-analysis"
    (arch / "code").mkdir(parents=True, exist_ok=True)
    (arch / "code/old_orphan.R").write_text("# old\n", encoding="utf-8")
    write_page(
        cfg.wiki_root / "methods/old-analysis.md",
        {
            "type": "method",
            "id": "old-analysis",
            "title": "归档分析方法",
            "status": "archived",
            "archived_from": "draft",
            "method_kind": "analysis",
            "purposes": ["注释与参考映射"],
            "tags": ["single-cell"],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Test 2026"],
            "favorite": False,
            "summary": "归档。",
            "data_contract": {"input": "x", "output": "y"},
            "implementations": [],
        },
        "# 归档分析方法\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )

    diags = lint(cfg)
    assert not [d for d in diags if d.startswith("ERROR ")]

    # Orphan detection: ONLY code/orphan_unused.py (never helper_rt.py or helper_meta.R)
    orphan_warns = [d for d in diags if "孤立源码文件" in d]
    assert len(orphan_warns) == 1
    assert "code/orphan_unused.py" in orphan_warns[0]

    # Missing verify driver: legacy-impl & noreceipt-impl, NOT ok-impl
    verify_warns = [d for d in diags if "缺少验证脚本" in d]
    assert len(verify_warns) == 2
    assert any("legacy-impl" in w for w in verify_warns)
    assert any("noreceipt-impl" in w for w in verify_warns)
    assert not any("ok-impl" in w for w in verify_warns)

    # Missing params_used_verified: legacy-impl (missing key) & noreceipt-impl (missing file), NOT ok-impl
    params_warns = [d for d in diags if "params_used" in d]
    assert len(params_warns) == 2
    assert any("legacy-impl" in w for w in params_warns)
    assert any("noreceipt-impl" in w for w in params_warns)
    assert not any("ok-impl" in w for w in params_warns)

    # Workflow and archived methods produce ZERO tier-2 warnings
    assert not any("methods/paper-wf.md" in d and ("孤立源码" in d or "验证脚本" in d or "params_used" in d) for d in diags)
    assert not any("methods/old-analysis.md" in d and ("孤立源码" in d or "验证脚本" in d or "params_used" in d) for d in diags)

    # lint --ci remains non-blocking (exit 0)
    assert cli_main(["--config", str(cfg_path), "lint", "--ci"]) == 0
    assert "OK" in capsys.readouterr().out
