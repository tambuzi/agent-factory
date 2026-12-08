# agent-factory

An issue-driven agent factory for Claude Code and Kiro. This repo is the **kit**:
`bin/agent-factory` installs `template/` into a project. Read `README.md` and
`DESIGN.md` before changing behaviour.

## Layout

- `template/factory/lib/factory_core/`: the core (job state machine in `jobs.py`,
  headless driver in `driver.py`, runtimes, integrations, task sources).
- `template/factory/bin/`: the scripts (`job`, `gate`, `run`, `agent`, `dashboard`...).
  Each is a thin CLI over `factory_core`.
- `template/factory/roles/*.md`: one file per agent, rendered for Claude and Kiro by
  `render.py`. Keep frontmatter flat; keep each role's file name, first-line format and
  one-line reply.
- `template/.claude/skills/factory/SKILL.md` (Claude orchestrator) and
  `template/.kiro/steering/factory.md` (Kiro): keep both in step with the scripts.
- `template/factory/dashboard.html`: the web view, one self-contained file.
- `tests/`: end-to-end tests that install the kit into a throwaway repo with a fake
  `gh` (`tests/fakes/gh`) and a fake agent runtime (`tests/fakes/agent.py`).
- A root-level `factory/`, `.claude/` or `.kiro/` in a checkout is a local install of
  the factory running on this repo. It isn't part of the kit: never edit it.

## Rules

- Python 3.9+, standard library only. No new dependencies, in the kit or the tests
  (tests use only pytest).
- Scripts own state; agents judge. Every stage change goes through
  `jobs.advance`, and `TRANSITIONS` lists the legal moves.
- Anything that acts on text from a task, a comment or a web request treats it as
  data and checks who sent it. Say how in DESIGN.md.
- New behaviour needs a test in `tests/`. Extend the fakes when a test needs a `gh`
  call they don't support; keep them small.
- Update the docs a change affects: `README.md`, `DESIGN.md`, `INSTALL.md`,
  `docs/PLAN.md` (status table), the skill and the Kiro steering file.
- Config keys added to `template/factory/config.json` need a sensible default that
  keeps today's behaviour, and a line in INSTALL.md.
- This is a fresh project: don't mention or link other factories or where ideas
  came from.
- Commit messages: one short line, imperative.

## Validation

```bash
python3 -m venv .venv && .venv/bin/pip install "pytest>=8"   # once
python3 -m compileall -q template/factory/lib docs/assets tests
.venv/bin/python -m pytest -q                                 # about 4 minutes
```

CI (`.github/workflows/tests.yml`) runs the same on Python 3.9 and 3.13.
