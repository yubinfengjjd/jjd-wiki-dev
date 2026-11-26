# Research Wiki Dev (`jjd-wiki-dev`) — Engineering Rules

This repository maintains the software engine (`skills/research-wiki/rwiki/`, `mcp_server.py`, `skills/paper-replication/`, and web/CI tooling) for Research Wiki. All human and AI contributors MUST follow these four first-principles rules:

## 1. Trusted Local Researcher Pokayoke Threat Model
- Primary users are trusted biomedical researchers and supervised local coding agents on their own workstation—not hostile kernel/filesystem adversaries.
- Guardrails exist as **pokayoke** against accidental mistakes: preventing private data/secret/hardcoded-local-path leaks (`push_guard.py`), preventing silent fabrication of results or receipts, and protecting `<!-- user:start --> ... <!-- user:end -->` author notes.
- **Forbidden over-defense**: Do NOT build custom persistent HAMT tries, shadow `GIT_DIR` / `splitIndex` clones, Win32 kernel case-table emulators, manual multi-thousand-digit framing parsers, or ancestor-drive reparse walks that break legitimate NTFS junction-mounted data drives and `/tmp`. Prefer Python stdlib (`csv`, `json`, `ast`, `pathlib`, `subprocess`) and native Git commands.

## 2. Lock Scientific Outcomes, Not Exploration Process
- Deterministic gates (`rwiki paper`, `rwiki lint`, `mark-ready`) MUST verify **scientific and deliverable outcomes**:
  - Gate 1 blesses the current structurally valid `plan.md` on disk upon `rwiki paper approve <id> --gate plan` without forcing overwrite of manual refinements.
  - Gate 3 verifies every planned target figure has explicit D1–D6 `pass`, decodable `side_by_side`, and matching SHA-256 on declared `--outputs` and `--scripts`—never blocking upstream QC scripts (`src/01_qc.R`) or shared plot helpers (`src/figures/theme_nature.R`).
  - Gate 4 (`mark-ready`) scopes pre-ready checks to the target workflow and its own derived templates/methods/panels (`include_global_lint=False`) so unrelated warnings in older Wiki pages never deadlock new work.
  - `rwiki flow route` auto-detects clean identifier headers over a bounded `<= 64 KB` `csv.reader` slice (with `--no-header` for headerless matrices) while leaking zero sample rows.

## 3. `WONTFIX_OVERDEFENSE` Triage & 2-Round Review Cap
- Code reviews are capped at **2 rounds** focused on genuine data-loss, privacy-leak, scientific-integrity, or public-contract regressions.
- Hypothetical red-team scenarios requiring root/filesystem-attacker assumptions or violating workflows above MUST be triaged as `WONTFIX_OVERDEFENSE` rather than inflating production modules or synthetic test suites.

## 4. Automated Spec–CLI–Deploy Parity
- Public CLI commands, flags, MCP tools (`mcp_server.py`), HTTP endpoints (`server.py` / `papers_api.py`), and workflow stages are strict contracts—never silently remove capabilities.
- `rwiki/engineering_guard.py` (invoked by `rwiki lint --ci` and `tests/test_engineering_guard.py`) deterministically enforces:
  1. **Zero dead modules** in `rwiki/*.py` (every module reachable from `wiki.py` or `mcp_server.py`);
  2. **Zero ghost CLI commands** across `SKILL.md`, `assets/AGENTS.md`, `references/*.md`, and `paper-replication/SKILL.md` against `rwiki.cli.build_parser()`;
  3. **Module complexity ceiling**: every `rwiki/*.py` file stays `<= 2,500` lines, and full `pytest` completes in `< 3 minutes` on both Wiki Python and Bio Python.
