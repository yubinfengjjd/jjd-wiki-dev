"""Deterministic first-principles engineering guard for Research Wiki.

Enforces three repository-level structural invariants:
1. Zero Dead Modules: Every `rwiki/*.py` (excluding `__init__.py`) is imported by at least one live module reachable from `wiki.py` or `mcp_server.py`.
2. Zero Ghost CLI Commands in Docs: Every `rwiki <subcommand>` / `wiki.py <subcommand>` documented in repo-root `AGENTS.md`, `SKILL.md`, `assets/AGENTS.md`, `references/*.md`, `paper-replication/SKILL.md`, and `paper-replication/references/*.md` exists in `rwiki.cli.build_parser()`.
3. Module Complexity Ceiling: Every `rwiki/*.py` stays `<= 2,500` lines.
"""
from __future__ import annotations

import argparse
import ast
import re
from collections import deque
from pathlib import Path
from typing import Any

MAX_MODULE_LINES = 2500

_PROSE_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "cli", "does", "for",
    "from", "has", "in", "into", "is", "it", "mcp", "must", "not", "of", "on", "only",
    "or", "server", "skill", "studio", "that", "the", "this", "to", "tool", "tools",
    "ui", "via", "was", "web", "when", "will", "with",
})

_CMD_INVOCATION_RE = re.compile(
    r"(?P<quote>`?)(?:^|(?<=[\s`'\"(\[|]))(?:\$wiki|rwiki(?:\.cmd)?|wiki\.py)"
    r"(?:\s+--(?:config|wiki-root)(?:=\S+|\s+\S+))*"
    r"\s+(?P<first>\{[a-z0-9_,-]+\}|[a-z][a-z0-9_-]*(?:\|[a-z][a-z0-9_-]*)*)"
    r"(?:\s+(?P<second>\{[a-z0-9_,-]+\}|[a-z][a-z0-9_-]*(?:\|[a-z][a-z0-9_-]*)*))?"
)

_SHORTHAND_SUBCMD_RE = re.compile(
    r"`(?P<first>project|paper|flow|gh|source)\s+"
    r"(?P<second>\{[a-z0-9_,-]+\}|[a-z][a-z0-9_-]*(?:\|[a-z][a-z0-9_-]*)*)"
    r"(?=[\s`])"
)

# Real GitHub CLI top-level commands: `` `gh pr ...` `` in docs is the GitHub
# CLI, never an `rwiki gh` shorthand. Unknown `gh` subs still count as ghosts.
_GH_CLI_SUBCOMMANDS = frozenset({
    "alias", "api", "attestation", "auth", "browse", "cache", "codespace",
    "completion", "config", "extension", "gist", "gpg-key", "issue", "label",
    "org", "pr", "project", "release", "repo", "ruleset", "run", "search",
    "secret", "ssh-key", "status", "variable", "workflow",
})


def default_skill_root() -> Path:
    return Path(__file__).resolve().parents[1]


def introspect_cli_commands(parser_obj: argparse.ArgumentParser | None = None) -> tuple[set[str], dict[str, set[str]]]:
    """Return `(top_commands, subcommands_by_top)` from `rwiki.cli.build_parser()`."""
    if parser_obj is None:
        from .cli import build_parser

        parser_obj = build_parser()

    top_commands: set[str] = set()
    subcommands: dict[str, set[str]] = {}

    for action in parser_obj._actions:
        if isinstance(action, argparse._SubParsersAction):
            for top_name, sub_ap in action.choices.items():
                top_commands.add(top_name)
                nested = [
                    a for a in sub_ap._actions if isinstance(a, argparse._SubParsersAction)
                ]
                if nested:
                    subcommands[top_name] = set()
                    for na in nested:
                        subcommands[top_name].update(na.choices.keys())
    return top_commands, subcommands


def _call_func_name(func: ast.expr) -> str:
    parts: list[str] = []
    cur = func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return ".".join(reversed(parts))


_SPAWN_CALL_NAMES = frozenset({
    "run", "Popen", "call", "check_call", "check_output", "system", "popen",
    "spawnl", "spawnlp", "spawnv", "spawnvp", "execl", "execv", "execvp", "execvpe",
})
_PATH_BUILD_CALL_NAMES = frozenset({"with_name", "with_suffix", "joinpath"})


def _match_py_literal(node: ast.AST, rwiki_modules: set[str], imported: set[str]) -> None:
    """Add stems of bare `xxx.py` string literals inside a genuine script-execution/path-construction site."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        val = node.value.strip()
        if val.endswith(".py") and "/" not in val and "\\" not in val:
            stem = val[:-3]
            if stem in rwiki_modules:
                imported.add(stem)


def _extract_rwiki_imports_from_file(py_path: Path, is_inside_rwiki: bool, rwiki_modules: set[str]) -> set[str]:
    """Extract referenced `rwiki.<mod>` module stems from Python AST imports.

    `.py` string literals count only inside genuine script-execution/path-construction
    sites (`Path(__file__).with_name(...)`, `pdir / "x.py"`, `os.path.join(...)`, or an
    explicit argv passed to a subprocess-style call) — an arbitrary `TEXT = "x.py"`
    constant never rescues a dead module.
    """
    source = py_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(py_path))
    imported: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if len(parts) >= 2 and parts[0] == "rwiki" and parts[1] in rwiki_modules:
                    imported.add(parts[1])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 0:
                parts = mod.split(".")
                if parts[0] == "rwiki":
                    if len(parts) >= 2 and parts[1] in rwiki_modules:
                        imported.add(parts[1])
                    for alias in node.names:
                        if alias.name in rwiki_modules:
                            imported.add(alias.name)
            elif is_inside_rwiki and node.level == 1:
                if mod:
                    head = mod.split(".", 1)[0]
                    if head in rwiki_modules:
                        imported.add(head)
                else:
                    for alias in node.names:
                        if alias.name in rwiki_modules:
                            imported.add(alias.name)
        elif is_inside_rwiki and isinstance(node, ast.Call):
            fname = _call_func_name(node.func)
            short = fname.rsplit(".", 1)[-1]
            if short in _PATH_BUILD_CALL_NAMES or fname == "os.path.join" or short in _SPAWN_CALL_NAMES:
                for arg in (*node.args, *(kw.value for kw in node.keywords)):
                    for sub in ast.walk(arg):
                        _match_py_literal(sub, rwiki_modules, imported)
        elif is_inside_rwiki and isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.MatMult)):
            _match_py_literal(node.right, rwiki_modules, imported)
    return imported


def check_zero_dead_modules(skill_root: Path | None = None) -> list[str]:
    """Check 1: Every `rwiki/*.py` (excluding `__init__.py`) is reachable from live entrypoints `wiki.py` or `mcp_server.py`."""
    sroot = (skill_root or default_skill_root()).resolve()
    rwiki_dir = sroot / "rwiki"
    if not rwiki_dir.is_dir():
        return [f"rwiki 目录不存在: {rwiki_dir}"]

    all_modules = {
        p.stem for p in rwiki_dir.glob("*.py") if p.is_file() and p.name != "__init__.py"
    }
    graph: dict[str, set[str]] = {m: set() for m in all_modules}
    direct_imported_by: dict[str, set[str]] = {m: set() for m in all_modules}

    seed_modules: set[str] = set()
    for entry_name in ("wiki.py", "mcp_server.py"):
        entry_path = sroot / entry_name
        if entry_path.is_file():
            refs = _extract_rwiki_imports_from_file(entry_path, False, all_modules)
            seed_modules.update(refs)
            for target in refs:
                direct_imported_by[target].add(entry_name)

    init_py = rwiki_dir / "__init__.py"
    if init_py.is_file():
        for target in _extract_rwiki_imports_from_file(init_py, True, all_modules):
            seed_modules.add(target)
            direct_imported_by[target].add("rwiki/__init__.py")

    for mod in sorted(all_modules):
        mod_path = rwiki_dir / f"{mod}.py"
        refs = _extract_rwiki_imports_from_file(mod_path, True, all_modules) - {mod}
        graph[mod] = refs
        for target in refs:
            direct_imported_by[target].add(f"rwiki/{mod}.py")

    reachable: set[str] = set()
    queue: deque[str] = deque(sorted(seed_modules))
    while queue:
        cur = queue.popleft()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in sorted(graph.get(cur, ())):
            if nxt not in reachable:
                queue.append(nxt)

    errors: list[str] = []
    for mod in sorted(all_modules):
        if not direct_imported_by[mod]:
            errors.append(f"rwiki/{mod}.py 未被任何模块导入（dead module）")
        elif mod not in reachable:
            errors.append(f"rwiki/{mod}.py 仅被孤立死模块引用，无法从 wiki.py / mcp_server.py 到达")
    return errors


def _expand_token_group(token: str) -> list[str]:
    if token.startswith("{") and token.endswith("}"):
        return [part.strip() for part in token[1:-1].split(",") if part.strip()]
    if "|" in token:
        return [part.strip() for part in token.split("|") if part.strip()]
    return [token]


def default_doc_paths(skill_root: Path | None = None) -> list[Path]:
    sroot = (skill_root or default_skill_root()).resolve()
    docs: list[Path] = []
    repo_agents = sroot.parents[1] / "AGENTS.md" if len(sroot.parents) > 1 else None
    if repo_agents is not None and repo_agents.is_file():
        docs.append(repo_agents)
    for rel in ("SKILL.md", "assets/AGENTS.md"):
        cand = sroot / rel
        if cand.is_file():
            docs.append(cand)
    ref_dir = sroot / "references"
    if ref_dir.is_dir():
        docs.extend(sorted(ref_dir.glob("*.md")))
    sibling_paper = sroot.parent / "paper-replication" / "SKILL.md"
    if sibling_paper.is_file():
        docs.append(sibling_paper)
    sibling_ref_dir = sroot.parent / "paper-replication" / "references"
    if sibling_ref_dir.is_dir():
        docs.extend(sorted(sibling_ref_dir.glob("*.md")))
    return docs


def check_zero_ghost_cli_commands(
    skill_root: Path | None = None,
    *,
    doc_paths: list[Path] | None = None,
    parser_obj: argparse.ArgumentParser | None = None,
) -> list[str]:
    """Check 2: Every `rwiki <subcommand>` / `wiki.py <subcommand>` in docs exists in `rwiki.cli.build_parser()`."""
    sroot = (skill_root or default_skill_root()).resolve()
    top_commands, subcommands = introspect_cli_commands(parser_obj)
    targets = doc_paths if doc_paths is not None else default_doc_paths(sroot)
    errors: list[str] = []

    for doc in targets:
        if not doc.is_file():
            continue
        try:
            rel_label = doc.resolve().relative_to(sroot.parent).as_posix()
        except ValueError:
            rel_label = doc.name
        text = doc.read_text(encoding="utf-8")
        in_fence = False
        for line_no, raw_line in enumerate(text.splitlines(), 1):
            stripped = raw_line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            for match in _CMD_INVOCATION_RE.finditer(raw_line):
                in_code = in_fence or bool(match.group("quote")) or ("`" in raw_line[: match.start()] and "`" in raw_line[match.end() :])
                raw_first = match.group("first")
                raw_second = match.group("second")
                for cmd1 in _expand_token_group(raw_first):
                    if not in_code and cmd1 in _PROSE_STOPWORDS:
                        continue
                    if cmd1 not in top_commands:
                        errors.append(f"{rel_label}:{line_no}: 文档引用了不存在的 CLI 顶层命令 `rwiki {cmd1}`")
                        continue
                    if cmd1 in subcommands and raw_second:
                        for cmd2 in _expand_token_group(raw_second):
                            if not in_code and cmd2 in _PROSE_STOPWORDS:
                                continue
                            if cmd2 not in subcommands[cmd1]:
                                errors.append(
                                    f"{rel_label}:{line_no}: 文档引用了不存在的 CLI 子命令 `rwiki {cmd1} {cmd2}`"
                                    f"（合法子命令: {', '.join(sorted(subcommands[cmd1]))}）"
                                )
            if not in_fence:
                for smatch in _SHORTHAND_SUBCMD_RE.finditer(raw_line):
                    cmd1 = smatch.group("first")
                    if cmd1 not in subcommands:
                        continue
                    for cmd2 in _expand_token_group(smatch.group("second")):
                        if cmd2 not in subcommands[cmd1] and not (
                            cmd1 == "gh" and cmd2 in _GH_CLI_SUBCOMMANDS
                        ):
                            errors.append(
                                f"{rel_label}:{line_no}: 文档引用了不存在的 CLI 简写子命令 `{cmd1} {cmd2}`"
                                f"（合法子命令: {', '.join(sorted(subcommands[cmd1]))}）"
                            )
    return errors


def check_module_complexity_ceiling(
    skill_root: Path | None = None,
    *,
    max_lines: int = MAX_MODULE_LINES,
) -> list[str]:
    """Check 3: Every `rwiki/*.py` file stays `<= max_lines` lines."""
    sroot = (skill_root or default_skill_root()).resolve()
    rwiki_dir = sroot / "rwiki"
    errors: list[str] = []
    if not rwiki_dir.is_dir():
        return [f"rwiki 目录不存在: {rwiki_dir}"]
    for py_file in sorted(rwiki_dir.glob("*.py")):
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        if line_count > max_lines:
            errors.append(
                f"rwiki/{py_file.name} 行数为 {line_count}，超过工程上限 {max_lines} 行"
            )
    return errors


def run_engineering_guard(
    skill_root: Path | None = None,
    *,
    max_lines: int = MAX_MODULE_LINES,
) -> dict[str, Any]:
    """Run all 3 first-principles engineering guard checks and return a structured report."""
    sroot = (skill_root or default_skill_root()).resolve()
    dead_mod_errors = check_zero_dead_modules(sroot)
    ghost_cli_errors = check_zero_ghost_cli_commands(sroot)
    complexity_errors = check_module_complexity_ceiling(sroot, max_lines=max_lines)
    all_errors = [*dead_mod_errors, *ghost_cli_errors, *complexity_errors]
    return {
        "ok": not all_errors,
        "max_module_lines": max_lines,
        "dead_module_errors": dead_mod_errors,
        "ghost_cli_errors": ghost_cli_errors,
        "complexity_errors": complexity_errors,
        "errors": all_errors,
    }


def engineering_guard_errors(skill_root: Path | None = None) -> list[str]:
    """Return formatted `ERROR engineering-guard: ...` lines for `rwiki lint --ci`."""
    rep = run_engineering_guard(skill_root)
    return [f"ERROR engineering-guard: {msg}" for msg in rep["errors"]]
