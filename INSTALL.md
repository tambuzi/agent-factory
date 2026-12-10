# Install the agent factory

You are a coding agent (Claude Code or Kiro) installing this factory into the user's
project. Copy what's generic, adapt what's repo-specific, verify it, and report. Work
in the project's root. The kit lives in the folder the user pointed you at (for
example `~/Projects/agent-factory`); call it `<kit>`.

## 0. Check the project

Stop and tell the user if any of these fail:

- It's a git repo with an `origin` on GitHub, and `gh auth status` shows a user who
  can push to it and manage its labels. On GitLab instead: `glab auth status` shows a
  user who can push and open merge requests, and `origin` is the GitLab project's URL
  (`https://<host>/<group>/<project>.git` or `git@<host>:<group>/<project>.git`): every
  `glab` call is pinned to it. Install without `--labels` (the labels are
  GitHub-only), then set `sources.github.enabled` to `false` in `factory/config.json`.
- Its default branch exists on `origin`.
- `python3 --version` is 3.9 or later.
- At least one runtime: `claude --version` (Claude Code) or `kiro-cli --version` (Kiro).
- `python3 <kit>/bin/agent-factory files` lists what will be copied. If any of those
  paths already exist in the project, show the user the clash and ask before using
  `--force`.

## 1. Copy, render, wire

```bash
python3 <kit>/bin/agent-factory install . --wire --labels
```

This copies `factory/`, the `/factory` skill and the `#factory` steering file, renders
the agents for both runtimes, adds `/factory/jobs/`, `/factory/inbox/` and `/.worktrees/` to `.gitignore`,
sets `base_branch`, and finds graphskill, agenticOS (`aos`) and qa-review on PATH or
in their usual venvs. `--wire` runs `graphskill setup`, `qa-review init` and
`aos link` for the tools it found; `--labels` creates the GitHub labels. Use
`--no-kiro` or `--no-claude` when the team uses only one runtime.

Read what it prints. A tool reported as "exists but doesn't run" has a broken venv
(on macOS, usually a venv under iCloud-synced `~/Desktop` or `~/Documents`): tell the
user, and point them at that tool's README to reinstall outside those folders.

## 2. Adapt

**`factory/checks.sh`.** Replace the placeholder with the project's real checks:
install dependencies if a fresh worktree needs them, then lint, typecheck, tests and
build, whichever the project has. Find them in `AGENTS.md`, `CLAUDE.md`,
`package.json`, `composer.json`, `Makefile`, `pyproject.toml` and CI config. It runs
with a job's worktree as its working directory. It must be non-interactive, must not
rewrite files, and must exit non-zero on any failure. Keep `set -euo pipefail`.

**`factory/checks-quick.sh`** (optional; the kit doesn't ship one). The builder's Stop
hook runs the checks once before the gate runs them again, so with a slow suite every
build round pays for it twice. Add this file to give the hook a faster subset: only the
builder's hook runs it, while the gate (normal, merge and between sub-tasks) always runs
the full `checks.sh`. It must be executable (`chmod +x factory/checks-quick.sh`);
without the execute bit the hook runs `checks.sh`. It runs in the job's worktree like
`checks.sh` and also gets `FACTORY_BASE` (for example `origin/main`), the ref to diff
against. When it can't tell which tests apply, fall back to the full checks:

```bash
#!/usr/bin/env bash
set -euo pipefail
full() { exec bash "$(dirname "$0")/checks.sh"; }
[ -n "${FACTORY_BASE:-}" ] || full
changed=$(git diff --name-only "$FACTORY_BASE"...HEAD) || full
tests=$(printf '%s\n' "$changed" | grep -E '^tests/.*\.py$' || true)
[ -n "$tests" ] || full
python -m pytest -q $tests
```

Adapt the test selection to the project (for example map `src/foo.py` to
`tests/test_foo.py`, or use the test runner's own "changed since" option).

**`factory/serve.sh`** (only when the project has e2e, API or UAC tests that need the
app running). The gate starts the job's branch locally with it, runs qa-review against
`http://127.0.0.1:$PORT`, and stops it. Replace the placeholder with the command that
starts the app in the foreground on `$PORT`, bound to 127.0.0.1, against a test
database or seed data, never a shared one. Find it in `AGENTS.md`, `package.json`,
`composer.json`, `Makefile` or `docker-compose.yml`. For docker compose, publish the
app on `$PORT` and set `serve.stop` to `docker compose down -v`
(`COMPOSE_PROJECT_NAME` is already unique per job). Then set
`integrations.qa_review.mode: "full"`, `host: "local"`, and `serve.health` to a path
that answers once the app is ready. Check it by hand:
`PORT=5199 bash factory/serve.sh` from the repo root, then `curl http://127.0.0.1:5199/<health>`.

In `full` mode qa-review also runs every check it auto-detects (the whole test suite,
lint...), which `checks.sh` already ran. Avoid running them twice: give the project a
`.qa-review.yaml` whose `checks:` list only what needs the app, each taking `{host}`
(for example an API smoke script: `cmd: "bash tests/smoke/api-smoke.sh {host}"`,
`kind: api`), plus `qa.playwright` / `qa.openapi` if the project has them. Without at
least one such check, serving the app buys nothing: keep mode `rules`. Run the smoke
script on the base branch first; it must pass there. If backing services are shared
by all jobs, keep `concurrency: 1` or make sure jobs don't trip over each other's data.

**Running in the background.** `factory/bin/run --background [--poll S]` starts a
detached `run --poll S` (default 60s) that keeps picking up new tasks after the terminal
closes. `factory/bin/run --status` says whether it's alive; `factory/bin/run --stop` stops
it. Its pid file and log are `factory/run/run.pid` and `factory/run/run.log`; the folder
ignores itself in git. A usage limit doesn't end it: by default it waits 30 minutes,
logs the wait and when it polls again in `run.log`, and carries on (see `limit_wait_sec`).

**`factory/config.json`.**

- `"forge"` (default `"auto"`): where PRs live. `"auto"` picks GitLab when `origin`'s
  host is `gitlab.com` or `gitlab_host`, else GitHub; `"github"` or `"gitlab"` forces one.
  `factory/bin/doctor` prints which one it found and checks `gh auth` or `glab auth`.
- `gitlab_host` (default `null`): the host of a self-managed GitLab (for example
  `"git.acme.io"`), matched exactly against `origin`'s host when `forge` is `"auto"`.
- `merge_method`: one the repo allows
  (`gh api repos/{owner}/{repo} --jq '{allow_merge_commit, allow_squash_merge, allow_rebase_merge}'`).
- `sources`: GitHub and the local inbox are on by default. For Jira, re-run the
  installer with `--jira https://<site>.atlassian.net` (or set `sources.jira` by hand),
  then set its `jql` to the project and label the team will use, and `transitions` to
  the statuses their workflow has. `transport: "mcp"` needs someone signed in to the
  Atlassian MCP (`/mcp` in Claude Code); `"rest"` needs `JIRA_EMAIL` and
  `JIRA_API_TOKEN` (Cloud) or a bearer token (`auth: "bearer"`, `api: 2`, Server).
  `operators` lists the account ids of the people who run the factory (Cloud
  `accountId`, Server/Data Center username), never display names; their comments are
  trusted like the reporter's. After upgrading, run `factory/bin/sources sync` so the
  courier refreshes the account ids in the Jira cache. For
  any other tracker, point `sources.command` at a script (see `factory/lib/factory_core/sources/command.py`).
- `max_rounds` (default 3): the build rounds a job gets before a human is asked. When a
  spec splits the work under `## Sub-tasks`, it also limits the gate failures per
  sub-task; the review phase after the last sub-task gets `max_rounds` rounds of its own.
- `spec_approval`: `true` parks every job after the spec (`spec-review`) until someone
  runs `factory/bin/job approve-spec <task>` or sends changes with `job feedback`. Off
  by default; turn it on while the team is learning to trust the factory.
- `limit_wait_sec` (default `null`): how long a polling run waits out a usage or rate
  limit before it polls again and resumes the stopped jobs. `null` means 1800 seconds for
  a `--background` run and "stop with exit 3" for a foreground `run --poll`. A positive
  number applies to both; `0` makes both stop with exit 3. One-shot runs (`--task`,
  `--issue`, no `--poll`) always exit 3.
- `steer.untrusted`: what happens to a `/factory <feedback>` comment from someone who
  can't steer the job. `"triage"` (default) queues it as a numbered suggestion for the
  triage agent (confined by `factory/bin/triage-guard`); a trusted person accepts a posted one with `/factory accept`.
  `"ignore"` only logs it and posts one notice per job.
- `steer.max_suggestions` (default 5): the suggestions a job holds waiting (in triage or
  posted). Further untrusted feedback is ignored, with one notice, until some are handled.
- `runtime.default`: `claude` or `kiro`, whichever the team uses; `runtime.roles` to
  send single roles to the other one.
- `runtimes.kiro.models`: Kiro model ids for the Claude aliases the roles use, if the
  team wants specific models in Kiro (null = Kiro's default).
- `integrations.qa_review.mode`: `rules` (default), or `quick`/`full` when the project
  has Playwright or an OpenAPI spec and qa-review should run them. For `full`, set
  `host` to `"local"` (the gate serves the branch with `factory/serve.sh`) or to a
  fixed preview URL. Keep `auto_merge: false` until the user asks.
- `integrations.qa_review.acceptance`: `false` (default). `true` makes the builder
  turn the spec's Gherkin into qa-review UACs with Playwright tests, and the gate run
  them (`qa-review uac run`) and pass only when they are ACCEPTED, with the HTML/PDF
  report saved in the round folder and summarised on the PR. It needs Node with
  `@playwright/test` in the project, and `host` set to `"local"` (with a real
  `factory/serve.sh`) or to a URL; with no host the gate fails.
- `protected_paths`: keep the factory entries (they cover `factory/checks.sh` and the
  optional `factory/checks-quick.sh`). Add a path only when no job should ever change
  it. Don't add tests.
- `ports.base`: move it if the project already uses ports 5100–5199.
- `notify`: off by default (`command: null`). Set `command` to a script the factory
  runs when a job enters one of `stages` (default: `spec-review`, `needs-info`,
  `needs-human`, `ready`, `merged`, `rejected`), killed after `timeout_sec` (10). It
  gets the event in `FACTORY_*` variables and a two-line message on stdin, and its
  output goes to `notify.log` in the job folder. For Slack, use the bundled example,
  `"command": "factory/bin/notify-slack"`, and export `SLACK_WEBHOOK_URL` in the
  environment the factory runs in (never put the URL in config.json).

**Roles.** Each `factory/roles/*.md` has `<!-- INSTALL: ... -->` lines. Replace each
with what it asks, for this project, without changing the role's structure, file
names, first-line formats or one-line replies:

- `intake.md`: one line saying what the project is for.
- `reviewer-security.md`: this project's hot spots.
- `reviewer-ui.md`: where design tokens, theme and shared components live.
- `reviewer-ux.md`: the kinds of users the app has.
- `approver.md`: what a human must always see here.

Then run `factory/bin/render`. Never edit `.claude/agents/` or `.kiro/agents/` by hand.

**qa-review on the branch's graph.** When both graphskill and qa-review are installed,
make qa-review query each worktree's graph rather than the main checkout's: in
`.qa-review.yaml`, set

```yaml
integrations:
  graphskill: "<the graphskill command from factory/config.json>"
```

**`AGENTS.md`** (or `CLAUDE.md`; create `AGENTS.md` if neither exists). Every agent
reads it. Make sure it says how to set up a fresh checkout, how to start the dev
server on a given port (if any), and the validation commands matching `checks.sh`.
Then add:

```markdown
## Agent factory

`/factory run` (Claude Code) or `factory/bin/run --runtime claude|kiro` builds every
queued task (GitHub issues and Jira tickets labeled `factory`, `factory/inbox/`) through intake → spec → build → gate → review →
approve → learn, one PR per issue. State is in `factory/jobs/` (gitignored);
`factory/bin/job` is its only writer. Checks: `factory/checks.sh` plus qa-review.
Agents: edit `factory/roles/`, then `factory/bin/render`. Web view and new tasks:
`factory/bin/dashboard`, then http://127.0.0.1:8765/. Its job dialog approves a spec,
sends feedback, rejects a waiting job, merges a ready job's PR (`job merge-pr`) and
accepts a posted suggestion (`job accept`).
Restart `factory/bin/dashboard` after updating the factory; the page warns when it
wasn't (the server's code differs from the code on disk).

Each job works in its own git worktree at `.worktrees/<job-id>` (gitignored). Tools
run from the repo root that don't read `.gitignore` must exclude `.worktrees/`.
```

## 3. Verify

1. `bash factory/checks.sh` exits 0 on the current branch. If it fails here, the
   factory can never pass a job: fix the script (not the project) or tell the user.
2. `factory/bin/doctor` shows no `FAIL` lines. `warn` lines for a tool the team doesn't
   use are fine.
3. `factory/bin/render --check` exits 0.
4. `factory/bin/job queue` runs without an error.
5. `git status --porcelain --untracked-files=all` lists the factory files as
   committable and nothing under `factory/jobs/` or `.worktrees/`.

## 4. Hand over

Stay on the user's branch. Commit the install with a one-line message and show the
diff. Ask before pushing: jobs branch from `origin/<base_branch>`, so the install must
be there before the first run.

Then tell the user, in a few lines:

- Send one or two small tasks: label a GitHub issue or Jira ticket `factory`, use
  `factory/bin/job submit`, or the **New task** form in `factory/bin/dashboard`. Then
  `/factory run` in Claude Code, or `factory/bin/run --runtime kiro` (or `#factory` in Kiro chat).
- Every job ends as a PR. Approved PRs wait labeled `factory:approved` for them to
  merge; escalated ones are labeled `factory:needs-human`. Feedback goes through
  `/factory <words>` or `factory/bin/job feedback <n>`.
- Start with `concurrency: 1` and read every PR until they trust it.
