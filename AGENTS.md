# Research Wiki Dev (`jjd-wiki-dev`) — Agent Governance (`AGENTS.md`)

All coding and review agents operating in this repository MUST adhere to the following engineering invariants (mirrored in `CLAUDE.md`):

## 1. Trusted Local Researcher Pokayoke Threat Model
- Optimize for a **trusted local biomedical researcher + supervised coding agent** workflow.
- Enforce hard invariants only where scientific credibility or data safety is at stake:
  - Block private data, credentials, and machine-specific absolute paths from entering Git (`rwiki gh guard` / `push_guard.py`).
  - Preserve `<!-- user:start --> ... <!-- user:end -->` author blocks (`rwiki gh protect-baseline`).
  - Require real execution/visual receipts rather than fabricated statuses.
- Never introduce hostile-OS sandbox machinery (shadow `GIT_DIR` index cloning, custom CSV/JSON state machines, custom HAMT tries, or root-to-leaf junction bans that reject mounted data volumes).

## 2. Lock Scientific Outcomes, Not Exploration Process
- Manual edits to `plan.md` Sections 1–4 are blessed in place when `rwiki paper approve <id> --gate plan` validates non-empty Markdown structure; `--expect-revision` and `--expect-digest` remain optional in interactive CLI use and enforced when supplied.
- Upstream QC plots (`src/01_qc.R`) and shared theme helpers (`src/figures/theme_nature.R`) are permitted alongside reviewed target figures in Gate 3; PNG-backed figure reviews do not require redundant `pymupdf` PDF rasterization.
- `rwiki mark-ready` validates the target workflow and its own derived assets (`include_global_lint=False`) without deadlocking on unrelated legacy pages.
- `rwiki record-method-use`, `rwiki dream`, and `rwiki pack` natively support `<project>/01_analysis/lessons.jsonl` and `01_analysis/runs/<run_id>/receipt.json` alongside legacy `wiki-use/_project/`.

## 3. `WONTFIX_OVERDEFENSE` Triage & 2-Round Review Cap
- Independent QA review is capped at **2 rounds**.
- Reject speculative adversarial edge cases that degrade researcher usability or bloat runtime/code size as `WONTFIX_OVERDEFENSE`.

## 4. Automated Spec–CLI–Deploy Parity (`rwiki/engineering_guard.py`)
- Before committing any change to `rwiki/`, `mcp_server.py`, or skill documentation, run `pytest` (including `tests/test_engineering_guard.py`) and `git diff --check`:
  - **Check 1**: Zero unimported/unreachable `.py` modules in `rwiki/`.
  - **Check 2**: Zero ghost `rwiki <subcommand>` / `wiki.py <subcommand>` references in `skills/research-wiki/{SKILL.md,assets/AGENTS.md,references/*.md}` and `skills/paper-replication/SKILL.md` vs `rwiki.cli.build_parser()`.
  - **Check 3**: Every `rwiki/*.py` file `<= 2,500` lines; full test suite `< 3 minutes`.
