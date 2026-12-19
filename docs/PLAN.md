# agent-factory: implementation plan (rev. 3)

## Goal

An agent factory that turns tasks into reviewed pull requests, runs on **Claude Code
and Kiro**, takes tasks from **GitHub, Jira, a local inbox or any script**, and builds
on the team's three tools.

## The team's tools

| Tool | Source | Installed state (2026-12-06) | Role in the factory |
|---|---|---|---|
| **agenticOS** (`aos`) | `~/Desktop/Projects/agenticOS` | Works (`~/.agenticos/venv`) | Memory, rules and lessons in each job's `context.md`. The learner writes lessons back. |
| **graphskill** | `~/Desktop/Projects/graphSkill` | Works: reinstalled to `~/.graphskill/venv`, on PATH | Repo map, worktree indexing, MCP navigation, `annotate` notes |
| **qa-review** | `~/Projects/qa-review` | Works: installed to `~/.qa-review/venv`, on PATH | Part of the gate verdict. The review packet feeds reviewers, and `reviewer-qa` is the breaker. |

All three are optional at run time. `factory/bin/doctor` reports them.

## Principles

- **Scripts own state and side effects.** `job` is the only writer of `job.json` and refuses illegal moves.
- **Agents judge.** Each reads files, writes exactly one file, and replies with one line.
- **Files are the record, so runs resume.**
- **A deterministic gate runs before any review and before merge.** Protected paths cover the factory itself.
- **One role file, rendered for both runtimes.**
- **Every task source feeds one queue.** Code always leaves as a GitHub PR.

## Pipeline

```
task (gh / jira / local / cmd, labeled or queued)
  → job create        issue.md + context.md (aos context, graphskill map, local lessons)
  → intake (opus)     ACCEPT | NEEDS-INFO | REJECT, risk + surfaces; answered on the task
  → route (script)    reviewers + models + runtime per role
  → worktree          factory/<id> from origin/<base>; graphskill index
  → spec-writer       spec.md, criteria as a list and as Gherkin
  → builder           commits, PR linked to the task, build.md (qa-review quick inner loop)
  → gate (script)     checks.sh + protected paths + qa-review
  → reviewers         code / security / ux / ui / qa in parallel, from qa-packet.md
  → approver          APPROVE | ESCALATE
  → merge (script)    sync, gate again, then merge (auto_merge) or ready
  → learn             retro.md → learner → aos memory / graphskill notes / local lessons
```

## Task sources

| Key | Adapter | Transport |
|---|---|---|
| `gh:12` | GitHub issues | `gh` CLI |
| `jira:KG-123` | Jira | `mcp`: cache + outbox carried by the `courier` agent over the Atlassian MCP. `rest`: API token. |
| `local:<slug>` | `factory/inbox/` | files (`job submit`, dashboard form, `--kiro-spec`) |
| `cmd:<ref>` | your script | `list / fetch / comment / reply / mark` |

**Design choice.** The adapters live inside the factory rather than in a bridge that mirrors tickets into GitHub, so each team keeps its conversation where it already works.

**Jira over MCP needs a courier.** The scripts can't call MCP, so the `courier` agent carries Jira traffic both ways. `factory/bin/sources import` validates what the courier hands back, and the queue label stays the trust boundary.

## Ways to run and to send work

- **Claude Code:** `/factory run`. Kiro-routed roles run through `factory/bin/agent`.
- **Headless:** `factory/bin/run --runtime claude|kiro [--task KEY]`.
- **Kiro chat:** `#factory` steering. It submits tasks and runs the driver.
- **Web view:** `factory/bin/dashboard` shows the board, the queue across sources and a New task form,
  and acts on waiting jobs from the job dialog: approve spec, feedback, reject, merge PR (`job merge-pr`),
  accept a posted suggestion (`job accept`, from the dialog's Suggestions section).
  It listens on 127.0.0.1 only and refuses cross-site posts and non-loopback Host headers, on reads too.
  The header shows running, waiting-on-you, done-today and cost totals; cards carry a step bar and a
  next-step line. The job detail view shows the live flow, the timeline from `events.jsonl` and the job's
  files rendered as markdown (escaped first, safe links only), in light and dark themes.

## Status

| Step | State |
|---|---|
| Core lib, scripts, eleven roles (with triage) plus courier, skill, steering | Done |
| Task sources: github, jira (mcp + rest), local, command | Done |
| Dashboard server with task form | Done |
| Installer: off-PATH tool detection, `--jira` MCP wiring | Done |
| Tests: 96 passing (fake gh, fake runtime, fake Jira MCP and REST, local serve, spec checks); CI on Python 3.9 (Ubuntu, macOS) and 3.13 | Done |
| Push to github.com/tambuzi/agent-factory | Done |
| Live run on a pilot repo (Claude runtime) | Done: one PR approved in one round, merged by a human; $1.60, 11 min |
| Fixes from the live run: salvage/nudge agents that skip their file; installer keeps existing labels; code reviewer clears qa-review flags | Done |
| Spec step: format check with one fix attempt, spec posted on the task, optional `spec_approval` pause | Done |
| Gate serves the job's branch locally (`factory/serve.sh`) for qa-review full; verified with an API smoke test on the pilot | Done |
| Notify hook: `notify` command on waiting and end stages, `notify.log`, `factory/bin/notify-slack` example | Done |
| Dashboard job actions and `job merge-pr` | Done |
| Steering by comment: `/factory approve`, `/factory reject <reason>` or feedback on the task or PR of a waiting job, acted on by `job queue`; trusted senders only (GitHub: write access; Jira: account ids), no replay | Done |
| Per-job event log, `job event`, dialog timeline, loopback Host on GET | Done |
| Dashboard flow view and live updates | Done |
| Dashboard redesign: header totals, step bars, readable job detail, light/dark | Done |
| Acceptance tests with evidence: `qa_review.acceptance` runs the spec's criteria as qa-review UACs in the gate, saves the HTML/PDF report and a per-UAC table in `checks.md` and the ready/needs-human comment | Done |
| Factory fixes: merges pinned to `approved_sha` (`--match-head-commit`), the run log shows each agent's verdict, a usage/rate limit stops the run (exit 3, `limit` event, resume with `--task`), rescoped jobs say `Part of`, post their leftovers once and keep the task open | Done |
| Untrusted `/factory` feedback as suggestions: queued with a flood cap (`steer.untrusted`, `steer.max_suggestions`), judged and summarised by the `triage` agent (file tools confined by the `triage-guard` hook), posted, and turned into feedback only by a trusted `/factory accept [<k>]` or `job accept` | Done |
| Accepting a suggestion from the dashboard: the job dialog lists the job's suggestions (escaped, safe links only) with an **Accept** button on posted ones, which posts `{"k": n}` to `/api/jobs/<job>/accept` and runs `job accept` | Done |
| Dashboard warns when its server is older than the code on disk (`version`/`disk_version` in `/api/info`, restart banner) and keeps a failed job action's error in the open dialog | Done |
| Sub-tasks: a spec's optional `## Sub-tasks` section is checked, recorded in `job.json`, and built and gated one sub-task at a time on one PR (`gate → build` on PASS, `max_rounds` gate failures per sub-task, resume from the first unfinished one), then reviewed once | Done |
| Background run: `run --background`/`--status`/`--stop` (detached session, `factory/run/run.pid` and `run.log`, one at a time, process-group stop), and `limit_wait_sec` so a polling run waits out a usage limit (1800s by default for a background run) | Done |
| Sub-task progress: a marked `factory:subtasks` section in the PR body, a comment on the task on each sub-task pass, the current sub-task and the list on the dashboard (titles escaped), and intake's `Suggested sub-tasks:` for the spec writer | Done |
| GitLab merge requests: a forge layer (`forge`, `gitlab_host`, `auto` from origin's host) with `gh` and `glab` backends, `factory/bin/pr` for the builder, MR notes trusted by user id (operator or Developer+, fails closed), `doctor` forge and `glab auth` lines | Done |
| Answering intake's questions from the dashboard: a **Send answer** action on `needs-info` jobs posts to `/api/jobs/<job>/answer`, which checks the stage in the server and runs `job answer` with the task key from `job.json`; a **What's asked** panel above the job dialog's actions shows the section to act on per stage (fixed headings, escaped text, a link to the full file) | Done |
| Only PRs/MRs from origin's own repository are adopted or counted by `factory/bin/pr exists`: GitHub not `isCrossRepository` with the base owner as head owner, GitLab `source_project_id` equal to `target_project_id`; missing fields fail closed | Done |

## Next, for the team

1. **Report to qa-review:** its shell rule flags every JavaScript template literal with `${` (false positive).
2. **Sign in to the Atlassian MCP** in Claude Code (`/mcp`) or Kiro, then run `factory/bin/sources sync`.

## Known risks

- Kiro CLI flags and agent JSON have not been verified against a live `kiro-cli`, which isn't installed here.
- Atlassian MCP tool names vary by version. The courier is told the operations, not hard-coded tool names.
- Claude subagent `tools:` with `mcp__<server>` entries is unverified.
- Served apps share backing services (test database, cache) across jobs. Keep concurrency low where jobs write to them.
- Headless runs pre-approve each role's tools. Run them on a machine you trust.
