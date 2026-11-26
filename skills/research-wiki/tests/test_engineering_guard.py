"""Tests for first-principles engineering guard (dead modules, ghost CLI docs, complexity ceiling)."""
from __future__ import annotations

from pathlib import Path

from rwiki.cli import build_parser
from rwiki.engineering_guard import (
    MAX_MODULE_LINES,
    check_module_complexity_ceiling,
    check_zero_dead_modules,
    check_zero_ghost_cli_commands,
    engineering_guard_errors,
    run_engineering_guard,
)


def test_live_repository_passes_all_engineering_guard_checks():
    rep = run_engineering_guard()
    assert rep["dead_module_errors"] == [], rep["dead_module_errors"]
    assert rep["ghost_cli_errors"] == [], rep["ghost_cli_errors"]
    assert rep["complexity_errors"] == [], rep["complexity_errors"]
    assert rep["ok"] is True
    assert engineering_guard_errors() == []


def test_check1_catches_unimported_and_unreachable_island_modules(tmp_path: Path):
    sroot = tmp_path / "skills" / "research-wiki"
    rdir = sroot / "rwiki"
    rdir.mkdir(parents=True)
    (sroot / "wiki.py").write_text("from rwiki.cli import main\n", encoding="utf-8")
    (sroot / "mcp_server.py").write_text("from rwiki import live_mod\n", encoding="utf-8")
    (rdir / "__init__.py").write_text("", encoding="utf-8")
    (rdir / "cli.py").write_text(
        "from . import live_mod\n"
        "TEXT = \"dead_leaf.py\"\n"  # arbitrary string constant must NOT rescue the dead module
        "def main(): return 0\n",
        encoding="utf-8",
    )
    (rdir / "live_mod.py").write_text("X = 1\n", encoding="utf-8")
    (rdir / "dead_leaf.py").write_text("Y = 2\n", encoding="utf-8")
    # Mutual-import island unreachable from wiki.py / mcp_server.py
    (rdir / "island_a.py").write_text("from . import island_b\n", encoding="utf-8")
    (rdir / "island_b.py").write_text("from . import island_a\n", encoding="utf-8")

    errs = check_zero_dead_modules(sroot)
    assert any("dead_leaf.py" in e for e in errs)
    assert any("island_a.py" in e for e in errs)
    assert any("island_b.py" in e for e in errs)
    assert not any("live_mod.py" in e or "cli.py" in e for e in errs)


def test_check1_string_literal_never_rescues_dead_module_but_exec_sites_do(tmp_path: Path):
    """`TEXT = "dead_leaf.py"` must not create a reachability edge, while genuine
    script-execution/path-construction sites (`with_name`, `Path /`, `os.path.join`,
    subprocess argv) keep runner modules alive."""
    sroot = tmp_path / "skills" / "research-wiki"
    rdir = sroot / "rwiki"
    rdir.mkdir(parents=True)
    (sroot / "wiki.py").write_text("from rwiki.cli import main\n", encoding="utf-8")
    (rdir / "__init__.py").write_text("", encoding="utf-8")
    (rdir / "cli.py").write_text(
        "import os\n"
        "import subprocess\n"
        "from pathlib import Path\n"
        "TEXT = \"dead_leaf.py\"\n"          # not an execution site -> dead
        "NOTE = 'report dead_leaf.py'\n"      # prose mention -> dead
        "RUNNER_A = Path(__file__).with_name(\"runner_a.py\")\n"
        "RUNNER_B = Path(__file__).parent / \"runner_b.py\"\n"
        "RUNNER_C = os.path.join('x', \"runner_c.py\")\n"
        "def main():\n"
        "    subprocess.run([\"python\", \"runner_d.py\"], check=False)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    for name in ("runner_a", "runner_b", "runner_c", "runner_d", "dead_leaf"):
        (rdir / f"{name}.py").write_text("X = 1\n", encoding="utf-8")

    errs = check_zero_dead_modules(sroot)
    assert any("dead_leaf.py" in e for e in errs), errs
    for alive in ("runner_a", "runner_b", "runner_c", "runner_d"):
        assert not any(f"{alive}.py" in e for e in errs), (alive, errs)


def test_check2_catches_ghost_top_and_nested_cli_commands_in_docs(tmp_path: Path):
    sroot = tmp_path / "skills" / "research-wiki"
    sroot.mkdir(parents=True)
    doc = sroot / "SKILL.md"
    doc.write_text(
        "# Test Skill\n\n"
        "- Valid: `rwiki project {list,show,add-step}` and `rwiki flow route --mode plot`\n"
        "- Valid: `rwiki gh guard` and `rwiki paper approve id --gate plan`\n"
        "- Ghost top: `rwiki nonexistent-top-cmd --json`\n"
        "- Ghost sub 1: `rwiki project record-run --run r1`\n"
        "- Ghost sub 2: `wiki.py gh start-task batch P1 slug`\n"
        "- Ghost shorthand: | `project record-run` | `$wiki gh merge 12` |\n",
        encoding="utf-8",
    )
    errs = check_zero_ghost_cli_commands(sroot, doc_paths=[doc], parser_obj=build_parser())
    assert len(errs) == 5, errs
    assert any("nonexistent-top-cmd" in e for e in errs)
    assert any("rwiki project record-run" in e for e in errs)
    assert any("rwiki gh start-task" in e for e in errs)
    assert any("`project record-run`" in e for e in errs)
    assert any("rwiki gh merge" in e for e in errs)


def test_check2_doc_paths_include_repo_agents_and_paper_replication_references(tmp_path: Path):
    """default_doc_paths must scan repo-root AGENTS.md and paper-replication/references/*.md,
    and ghost commands planted in them are caught."""
    from rwiki.engineering_guard import default_doc_paths

    repo = tmp_path / "repo"
    sroot = repo / "skills" / "research-wiki"
    sroot.mkdir(parents=True)
    (sroot / "SKILL.md").write_text("# ok\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("- Good: `rwiki lint --ci`\n- Ghost: `rwiki phantom-cmd`\n", encoding="utf-8")
    pref = repo / "skills" / "paper-replication" / "references"
    pref.mkdir(parents=True)
    (pref / "notes.md").write_text("- Ghost: `rwiki paper teleport`\n", encoding="utf-8")

    docs = {d.resolve() for d in default_doc_paths(sroot)}
    assert (repo / "AGENTS.md").resolve() in docs
    assert (pref / "notes.md").resolve() in docs

    errs = check_zero_ghost_cli_commands(sroot, parser_obj=build_parser())
    assert any("phantom-cmd" in e for e in errs), errs
    assert any("rwiki paper teleport" in e for e in errs), errs
    assert not any("lint" in e for e in errs), errs


def test_check3_enforces_2500_line_module_ceiling(tmp_path: Path):
    sroot = tmp_path / "skills" / "research-wiki"
    rdir = sroot / "rwiki"
    rdir.mkdir(parents=True)
    (rdir / "compact.py").write_text("x = 1\n" * 100, encoding="utf-8")
    (rdir / "bloated.py").write_text("x = 1\n" * (MAX_MODULE_LINES + 5), encoding="utf-8")

    errs = check_module_complexity_ceiling(sroot)
    assert len(errs) == 1
    assert "bloated.py" in errs[0]
