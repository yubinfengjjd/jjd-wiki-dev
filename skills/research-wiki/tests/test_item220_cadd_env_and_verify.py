"""Item #220: isolated Python environments and portable verification/dependency receipts."""
from __future__ import annotations

import json
import os
import sys
import venv
from pathlib import Path, PureWindowsPath

import pytest

from rwiki import config as config_mod
from rwiki import method_verify, paper_deps, templates
from rwiki.config import Config
from rwiki.errors import WikiError
from rwiki.pages import write_page
from rwiki.paper_workflow import paper_next
from rwiki.push_guard import find_abs_paths
from rwiki.verification import record_preview

CADD_PACKAGES = ("rdkit", "meeko", "openbabel", "openmm", "pdbfixer", "prolif")


def _env_python(env_dir: Path) -> Path:
    if os.name == "nt":
        return env_dir / "Scripts" / "python.exe"
    return env_dir / "bin" / "python"


def _touch_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def _make_config(tmp_path: Path, python_exe: Path) -> Config:
    wiki = tmp_path / "wiki"
    gallery = tmp_path / "gallery"
    taxonomy = tmp_path / "taxonomy.json"
    wiki.mkdir(parents=True, exist_ok=True)
    gallery.mkdir(parents=True, exist_ok=True)
    taxonomy.write_text(json.dumps({"scenarios": {}}), encoding="utf-8")
    return Config(
        wiki,
        gallery,
        taxonomy,
        python_exe,
        Path("Rscript"),
        8765,
        sources_root=tmp_path / "sources",
        work_root=tmp_path / "work",
    )


def _write_template(config: Config, template_id: str = "item220-template", runtime: dict | None = None) -> Path:
    target = config.wiki_root / "templates" / template_id
    (target / "code").mkdir(parents=True, exist_ok=True)
    (target / "example").mkdir(parents=True, exist_ok=True)
    (target / "code" / "__init__.py").write_text("", encoding="utf-8")
    (target / "code" / "panel.py").write_text("def draw():\n    return None\n", encoding="utf-8")
    (target / "code" / "render.py").write_text("# render entry is supplied by the monkeypatched runner\n", encoding="utf-8")
    (target / "example" / "values.csv").write_text("value\n1\n", encoding="utf-8")
    spec = {
        "entry": "code/render.py",
        "panel": "code/panel.py",
        "language": "python",
        "tables": {"values": {"description": "测试输入", "filename": "values.csv", "columns": {}}},
        "style": {},
    }
    (target / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    if runtime is not None:
        (target / "runtime.json").write_text(json.dumps(runtime, ensure_ascii=False), encoding="utf-8")
    return target


def _capture_render_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []

    def fake_run(command, cwd, env=None):
        calls.append({"command": list(command), "cwd": cwd, "env": dict(env or {})})
        out = Path(command[command.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        for ext in ("png", "pdf", "svg"):
            (out / f"figure.{ext}").write_bytes(b"item220")

    monkeypatch.setattr(templates, "run", fake_run)
    return calls


def _verify_outputs(target: Path) -> None:
    out = target / "verify"
    out.mkdir(parents=True, exist_ok=True)
    for ext in ("png", "pdf", "svg"):
        (out / f"figure.{ext}").write_bytes(b"item220")


def _venv_site_packages(env_dir: Path) -> Path:
    if os.name == "nt":
        return env_dir / "Lib" / "site-packages"
    matches = sorted((env_dir / "lib").glob("python*/site-packages"))
    if matches:
        return matches[0]
    return env_dir / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"


def _create_venv(env_dir: Path, modules: tuple[str, ...] = ()) -> Path:
    venv.create(env_dir, with_pip=False, clear=True)
    exe = _env_python(env_dir)
    assert exe.is_file()
    site_packages = _venv_site_packages(env_dir)
    site_packages.mkdir(parents=True, exist_ok=True)
    for module in modules:
        (site_packages / f"{module}.py").write_text("VALUE = 1\n", encoding="utf-8")
    return exe


@pytest.fixture(scope="module")
def dual_python_envs(tmp_path_factory):
    root = tmp_path_factory.mktemp("item220-dual-envs") / "envs"
    bio_exe = _create_venv(root / "bio-python", ("bioonly",))
    cadd_exe = _create_venv(root / "cadd-python", CADD_PACKAGES)
    return {"root": root, "bio": bio_exe, "cadd": cadd_exe}


def _write_hybrid_paper(config: Config, paper_id: str, *, extra_cadd_import: str = "") -> Path:
    pdir = config.sources_root / "papers" / paper_id
    (pdir / "src" / "cadd").mkdir(parents=True, exist_ok=True)
    (pdir / "paper.json").write_text(
        json.dumps({"schema_version": 1, "paper_id": paper_id, "title": "Dual env fixture"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (pdir / "src" / "01_bio.py").write_text("import json\nimport bioonly\n", encoding="utf-8")
    imports = "".join(f"import {name}\n" for name in CADD_PACKAGES)
    if extra_cadd_import:
        imports += f"import {extra_cadd_import}\n"
    (pdir / "src" / "cadd" / "01_dock.py").write_text(imports, encoding="utf-8")
    return pdir


def test_runtime_json_cadd_env_resolution_and_template_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_root = tmp_path / "envs"
    bio_exe = _touch_file(_env_python(env_root / "bio-python"))
    cadd_exe = _touch_file(_env_python(env_root / "cadd-python"))
    library_bin = env_root / "cadd-python" / "Library" / "bin"
    library_bin.mkdir(parents=True, exist_ok=True)
    config = _make_config(tmp_path, bio_exe)

    assert config_mod.read_declared_python_env({"python_env": " CADD-Python "}) == "cadd-python"
    assert config_mod.read_declared_python_env({"env": "cadd-python"}) == "cadd-python"
    assert config_mod.read_declared_python_env({"env": {"NOT_AN_ENV_NAME": "1"}}) is None
    assert config_mod.read_declared_python_env(None) is None

    target = _write_template(config, runtime={"python_env": "cadd-python"})
    calls = _capture_render_calls(monkeypatch)
    templates.render(config, target.name, target / "example", tmp_path / "render-out")
    assert len(calls) == 1
    assert Path(calls[0]["command"][0]) == cadd_exe
    child_env = calls[0]["env"]
    assert child_env["PYTHONUTF8"] == "1"
    assert child_env["QT_QPA_PLATFORM"] == "offscreen"
    path_parts = [Path(item) for item in child_env["PATH"].split(os.pathsep) if item]
    assert library_bin in path_parts[:2]

    monkeypatch.setattr(templates, "save", lambda *args, **kwargs: None)
    templates.verify_template(config, target.name)
    receipt_text = (target / "verify" / "verify.json").read_text(encoding="utf-8")
    receipt = json.loads(receipt_text)
    assert receipt["environment"]["executable"] == "cadd-python"
    assert find_abs_paths(receipt_text) == []

    (target / "runtime.json").write_text(json.dumps({"env": "cadd-python"}), encoding="utf-8")
    assert config_mod.read_declared_python_env(target) == "cadd-python"

    override_exe = _touch_file(tmp_path / "override-python.exe")
    monkeypatch.setenv("RWIKI_CADD_PYTHON", str(override_exe))
    resolved, label = config_mod.resolve_python_env(config, "cadd-python")
    assert resolved == Path(os.path.abspath(str(override_exe)))
    assert label == "cadd-python"


def test_declared_python_env_negative_counterexamples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_root = tmp_path / "envs"
    bio_exe = _touch_file(_env_python(env_root / "bio-python"))
    config = _make_config(tmp_path, bio_exe)

    with pytest.raises(WikiError, match="不支持的 python_env"):
        config_mod.read_declared_python_env({"python_env": "evil-unknown-env"})

    target = _write_template(config, "missing-cadd-template", runtime={"python_env": "cadd-python"})
    assert config_mod.read_declared_python_env(target) == "cadd-python"
    with pytest.raises(WikiError, match="未找到隔离 Python 环境"):
        config_mod.resolve_python_env(config, "cadd-python")

    missing_override = tmp_path / "missing-python.exe"
    monkeypatch.setenv("RWIKI_CADD_PYTHON", str(missing_override))
    with pytest.raises(WikiError, match="指向的 Python 解释器不存在"):
        config_mod.resolve_python_env(config, "cadd-python")


def test_python_subprocess_env_injects_env_library_and_qt_offscreen(tmp_path: Path):
    env_dir = tmp_path / "envs" / "cadd-python"
    exe = _touch_file(env_dir / "python.exe")
    library_bin = env_dir / "Library" / "bin"
    library_bin.mkdir(parents=True, exist_ok=True)
    base_path = tmp_path / "base-bin"
    base_path.mkdir()
    env = config_mod.python_subprocess_env(exe, "cadd-python", base_env={"PATH": str(base_path)})
    parts = env["PATH"].split(os.pathsep)
    assert parts[0] == str(library_bin)
    assert str(base_path) in parts
    assert len({os.path.normcase(os.path.normpath(item)) for item in parts}) == len(parts)
    assert env["QT_QPA_PLATFORM"] == "offscreen"
    assert env["PYTHONUTF8"] == "1"


def test_record_preview_normalizes_windows_and_unix_executable_paths(tmp_path: Path):
    bio_exe = _touch_file(_env_python(tmp_path / "envs" / "bio-python"))
    config = _make_config(tmp_path, bio_exe)
    target = _write_template(config)
    _verify_outputs(target)

    drive_x = chr(88)
    drive_y = chr(89)
    unix_home = "/" + "Users" + "/alice/venv/bin/python3"
    cases = (
        (PureWindowsPath(drive_x + ":/fake/cadd-python/python.exe"), "cadd-python"),
        (PureWindowsPath(drive_x + ":/fake/bio-python/Scripts/python.exe"), "bio-python"),
        (PureWindowsPath(drive_x + ":/fake/wiki-python/Scripts/python.exe"), "wiki-python"),
        (PureWindowsPath(drive_y + ":/R-4.5.0/bin/Rscript.exe"), "Rscript"),
        (unix_home, "python3"),
    )
    for raw, expected in cases:
        record_preview(target, executable=raw)
        text = (target / "verify" / "verify.json").read_text(encoding="utf-8")
        assert json.loads(text)["environment"]["executable"] == expected
        assert find_abs_paths(text) == []


def test_verify_template_default_bio_env_writes_logical_label(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bio_exe = _touch_file(_env_python(tmp_path / "envs" / "bio-python"))
    config = _make_config(tmp_path, bio_exe)
    target = _write_template(config, "bio-template")
    _capture_render_calls(monkeypatch)
    monkeypatch.setattr(templates, "save", lambda *args, **kwargs: None)
    templates.verify_template(config, target.name)
    text = (target / "verify" / "verify.json").read_text(encoding="utf-8")
    assert json.loads(text)["environment"]["executable"] == "bio-python"
    assert find_abs_paths(text) == []


def _seed_cadd_method(config: Config, method_id: str = "item220-cadd-method", impl_id: str = "dock-py") -> Path:
    asset = config.wiki_root / "methods" / method_id
    (asset / "code").mkdir(parents=True, exist_ok=True)
    (asset / "example").mkdir(parents=True, exist_ok=True)
    (asset / "code" / "algo.py").write_text("def run(x):\n    return x\n", encoding="utf-8")
    (asset / "example" / f"verify_{impl_id}.py").write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
        "out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'result.txt').write_text('ok\\n', encoding='utf-8')\n"
        "(out / 'checks.json').write_text(json.dumps({'checks': ['cadd verification ran'], 'scope': 'item220 fixture'}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    write_page(
        config.wiki_root / "methods" / f"{method_id}.md",
        {
            "type": "method",
            "id": method_id,
            "title": "CADD verification fixture",
            "status": "draft",
            "method_kind": "analysis",
            "purposes": ["注释与参考映射"],
            "tags": [],
            "inputs": [],
            "outputs": [],
            "source": {"kind": "written"},
            "license": "MIT",
            "cite": ["Fixture 2026"],
            "favorite": False,
            "summary": "Isolated fixture.",
            "data_contract": {"input": "x", "output": "y"},
            "implementations": [{
                "id": impl_id,
                "title": "CADD Python implementation",
                "language": "Python",
                "impl_tier": "default",
                "modality": "structure",
                "entrypoint": "code/algo.py:run",
                "dependencies": [],
            }],
        },
        f"# {method_id}\n\n<!-- facts:start -->\n<!-- facts:end -->\n\n<!-- user:start -->\n<!-- user:end -->\n",
    )
    (asset / "runtime.json").write_text(
        json.dumps({
            "schema_version": 1,
            "kind": "method",
            "id": method_id,
            "implementations": [{
                "id": impl_id,
                "entry": "code/algo.py",
                "entry_function": "run",
                "language": "Python",
                "runtime_mode": "standalone",
                "files": ["code/algo.py"],
                "required_packages": {},
                "python_env": "cadd-python",
            }],
        }),
        encoding="utf-8",
    )
    return asset


def test_verify_method_cadd_env_receipt_is_portable(tmp_path: Path, dual_python_envs):
    config = _make_config(tmp_path, dual_python_envs["bio"])
    asset = _seed_cadd_method(config)
    result = method_verify.verify_method(config, "item220-cadd-method", "dock-py")
    assert result["environment"]["executable"] == "cadd-python"
    receipt_path = asset / "verification" / "dock-py.json"
    receipt_text = receipt_path.read_text(encoding="utf-8")
    receipt = json.loads(receipt_text)
    assert receipt["environment"]["executable"] == "cadd-python"
    assert find_abs_paths(receipt_text) == []


def test_collect_paper_dependencies_routes_runtime_cadd_declarations(tmp_path: Path):
    pdir = tmp_path / "paper"
    (pdir / "src").mkdir(parents=True)
    runtime = {
        "language": "Python",
        "required_packages": {
            "Python": ["bio_rt"],
            "cadd-python": ["rt_cadd"],
            "cadd_python": ["rt_cadd_alias"],
        },
        "cadd_python_packages": ["top_cadd"],
        "python_envs": {"bio-python": ["env_bio"], "cadd-python": ["env_cadd"]},
        "implementations": [
            {"language": "Python", "python_env": "cadd-python", "required_packages": {"Python": ["impl_cadd"]}},
            {"language": "Python", "env": "cadd-python", "required_packages": ["impl_cadd_list"]},
            {"language": "Python", "required_packages": {"Python": ["impl_bio"]}},
        ],
    }
    (pdir / "src" / "runtime.json").write_text(json.dumps(runtime), encoding="utf-8")
    collected = paper_deps._collect_paper_dependencies(pdir)
    assert set(collected["bio_python_required"]) == {"bio_rt", "env_bio", "impl_bio"}
    assert set(collected["cadd_python_required"]) == {"rt_cadd", "rt_cadd_alias", "top_cadd", "env_cadd", "impl_cadd", "impl_cadd_list"}
    assert set(collected["python_required"]) == set(collected["bio_python_required"]) | set(collected["cadd_python_required"])
    assert collected["uses_cadd_python"] is True


def test_collect_paper_dependencies_paper_json_cadd_hints(tmp_path: Path):
    for idx, meta in enumerate((
        {"cadd_python": True},
        {"cadd_env": "cadd-python"},
        {"python_envs": {"cadd-python": []}},
    )):
        pdir = tmp_path / f"paper{idx}"
        (pdir / "src").mkdir(parents=True)
        payload = {"schema_version": 1, "paper_id": f"paper{idx}", **meta}
        (pdir / "paper.json").write_text(json.dumps(payload), encoding="utf-8")
        collected = paper_deps._collect_paper_dependencies(pdir)
        assert collected["uses_cadd_python"] is True


def test_deps_check_dual_env_positive_record_and_paper_next(tmp_path: Path, dual_python_envs):
    config = _make_config(tmp_path, dual_python_envs["bio"])
    paper_id = "2026-cadd-positive"
    pdir = _write_hybrid_paper(config, paper_id)
    report = paper_deps.deps_check(config, paper_id, record=True)

    assert report["missing"] == []
    assert report["unknown"] == []
    assert set(report["python_environments"]) == {"bio-python", "cadd-python"}
    bio_installed = {item["name"] for item in report["python_environments"]["bio-python"]["installed"]}
    cadd_installed = {item["name"] for item in report["python_environments"]["cadd-python"]["installed"]}
    assert "bioonly" in bio_installed
    assert set(CADD_PACKAGES).issubset(cadd_installed)
    assert paper_next(config, paper_id)["gates"]["deps"]["passed"] is True

    report_text = (pdir / "review" / "deps_report.json").read_text(encoding="utf-8")
    assert find_abs_paths(report_text) == []


def test_deps_check_cadd_missing_package_is_never_false_green(tmp_path: Path, dual_python_envs):
    config = _make_config(tmp_path, dual_python_envs["bio"])
    paper_id = "2026-cadd-missing"
    _write_hybrid_paper(config, paper_id, extra_cadd_import="nonexistent_cadd_ghost_pkg")
    report = paper_deps.deps_check(config, paper_id, record=True)
    missing_keys = {item["key"] for item in report["missing"]}
    assert "python:nonexistent_cadd_ghost_pkg" in missing_keys
    assert paper_next(config, paper_id)["gates"]["deps"]["passed"] is False


def test_deps_check_without_cadd_env_reports_cadd_import_missing(tmp_path: Path):
    env_root = tmp_path / "envs"
    bio_exe = _create_venv(env_root / "bio-python", ("bioonly",))
    config = _make_config(tmp_path, bio_exe)
    paper_id = "2026-cadd-unavailable"
    _write_hybrid_paper(config, paper_id)
    report = paper_deps.deps_check(config, paper_id)
    missing = {item["name"]: item for item in report["missing"]}
    assert "rdkit" in missing
    assert missing["rdkit"].get("env") == "cadd-python"
    assert paper_next(config, paper_id)["gates"]["deps"]["passed"] is False


def test_deps_check_broken_cadd_override_marks_unknown_and_needs_recheck(tmp_path: Path, dual_python_envs, monkeypatch: pytest.MonkeyPatch):
    config = _make_config(tmp_path, dual_python_envs["bio"])
    paper_id = "2026-cadd-broken-override"
    _write_hybrid_paper(config, paper_id)
    monkeypatch.setenv("RWIKI_CADD_PYTHON", str(tmp_path / "missing-cadd-python.exe"))
    report = paper_deps.deps_check(config, paper_id)
    assert report["unknown"]
    assert any(item.get("env") == "cadd-python" for item in report["unknown"])
    assert paper_next(config, paper_id)["gates"]["deps"]["status"] == "needs_recheck"
