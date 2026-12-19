# agent-factory

[![tests](https://github.com/tambuzi/agent-factory/actions/workflows/tests.yml/badge.svg)](https://github.com/tambuzi/agent-factory/actions/workflows/tests.yml)

An agent factory for **Claude Code** and **Kiro**. Send it a task (a GitHub issue,
a Jira ticket, a line in chat, a Kiro spec, the web form), run the factory, and agents
decide whether it's worth building, write a spec, build it, gate it with your checks
and **qa-review**, review it, and open a PR linked to the task. Every job starts with
the team's memory from **agenticOS** and a map of the code from **graphskill**, and
every job that needed correcting teaches the next one.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/factory-flow-dark.svg">
    <img alt="Tasks from GitHub, Jira, a local inbox or your own script enter one queue, then flow through Intake, Route, Spec, Build, Gate, Review, Approve and Ship to a pull request linked to the task. Gate failures and review changes loop back to Build. agenticOS feeds memory and lessons to intake, graphskill feeds the code graph to spec and build, and qa-review feeds the gate and the reviewers. After each job, Learn sends lessons back into agenticOS. It runs on Claude Code, Kiro, headless or from the web view." src="docs/assets/factory-flow-light.svg" width="100%">
  </picture>
</p>

## How a task flows

1. **A task arrives** from any source and lands in one queue. The factory writes `issue.md`
   (the task, quoted as data) and `context.md` (team memory and lessons from agenticOS,
   a code map from graphskill).
2. **Intake** (Opus) decides: build it (maybe rescoped: the PR then says `Part of`, and
   what was left out is posted on the task, which stays open), ask the author a question on
   the task, or reject it. It rates risk and surfaces, and a script **routes** the
   reviewers, their models and each role's runtime.
3. **Spec** writes testable acceptance criteria, checked by a script and posted on the
   task (with `spec_approval` on, a human approves it first). **Build** implements them
   in its own worktree and opens a draft PR linked to the task. A big task's spec can
   split the work under `## Sub-tasks`: an ordered list the builder builds one item at a
   time on the same PR, with the gate after each one. Intake suggests that split for a
   task that fits one PR but not one build step. Progress shows in a marked
   `factory:subtasks` section of the PR body, in a comment on the task each time a
   sub-task passes the gate, and on the dashboard (the current sub-task on the job card,
   the full list in the job dialog).
4. **Gate**, a script, runs your checks, refuses changes to the factory's own files,
   and asks qa-review for a verdict. With `integrations.qa_review.acceptance` on, it
   also runs the spec's criteria as qa-review acceptance tests (UACs) against the app
   and saves the HTML/PDF evidence. A failure goes straight back to Build. With
   Sub-tasks, a pass goes back to Build for the next sub-task until the last one passes.
5. **Review** runs the routed lenses in parallel (code, security, UX, UI, and a QA
   breaker), starting from qa-review's packet, once for the whole PR. Any CHANGES
   start another round.
6. **Approve** merges what it's sure of (or marks it ready for you) and escalates the
   rest with a specific question. **Learn** turns the job's corrections into lessons
   for the next one.

## Sending tasks

| Source | Key | How a task gets in | Where the factory answers |
|---|---|---|---|
| GitHub issues | `gh:12` | label an issue `factory` | issue comments + labels; the PR says `Closes #12` (`Part of #12` when rescoped) |
| Jira | `jira:KG-123` | label a ticket `factory` (matching `sources.jira.jql`) | ticket comments, labels and transitions; PR title starts `KG-123:` |
| Local inbox | `local:<slug>` | `factory/bin/job submit`, the dashboard's **New task** form, `--kiro-spec <name>`, or a file in `factory/inbox/` | `factory/inbox/.state/` |
| Anything else | `cmd:<ref>` | your script's `list` (Linear, Trello, a Slack bot...) | your script's `comment` / `mark` |

All enabled sources feed one queue (`factory/bin/job queue`). Code always leaves as a
GitHub PR; only the conversation about the task stays in its source.

**Jira, two transports.** `mcp` (default) uses the Atlassian MCP you're already signed
in to in Claude Code or Kiro: the scripts read tickets from a cache and queue replies
in an outbox, and a small `courier` agent carries both ways. `rest` uses an API token
from the environment, for headless runs where no one can sign in.

```bash
agent-factory install ~/code/my-project --jira https://yourco.atlassian.net   # adds the atlassian MCP server
```

## Three ways to run it

| Where | Command | Agents run as |
|---|---|---|
| Claude Code session | `/factory run` | background subagents (Kiro-routed roles via `factory/bin/agent`) |
| Headless, Claude | `factory/bin/run --runtime claude` | `claude -p --agent <role>` |
| Headless, Kiro | `factory/bin/run --runtime kiro` | `kiro-cli chat --no-interactive --agent factory-<role>` |
| Kiro IDE chat | `#factory run the factory` | the steering file runs the headless driver |
| Web view | `factory/bin/dashboard` | board with header totals (running, waiting on you, done today, cost today / total) and cards with a step bar, the running agent's timer and a next-step line for jobs waiting on you + queue of every source + **New task** form + job actions (approve spec, feedback, reject, merge PR via `job merge-pr`, accept a posted suggestion via `job accept`, answer intake's questions on a `needs-info` job via `job answer`) + a job detail view with a **What's asked** panel above the actions (intake's questions, the spec digest, the approver's question, the blocked build, the failing checks or review findings, the ready summary, each with a link to the full file), a per-job timeline from `events.jsonl`, a live flow view (steps, rounds, what's running now, streamed over SSE) and the job files rendered as readable markdown; light and dark themes, at http://127.0.0.1:8765/ |

All of them use the same scripts and the same files in `factory/jobs/`, so any one can
resume a job another started. Mix runtimes per role in `config.json`:

```json
"runtime": { "default": "claude", "roles": { "builder": "kiro" } }
```

## How the three tools fit

| Stage | graphskill | agenticOS | qa-review |
|---|---|---|---|
| job create | repo map in `context.md` | memory, rules and lessons in `context.md` | |
| intake | `search_semantic`, `callers` to size the change | `knowledge_search` for business rules | |
| spec | real files, blast radius, `notes_for` | lessons become requirements | Gherkin criteria for its UAC tools |
| build | navigation, `callers` before signature changes | lessons in context | `qa_run(level="quick")` inner loop; with `acceptance` on, `qa-review uac save` + `uac tests` turn the spec's Gherkin into UAC tests |
| gate | indexes the worktree | | verdict is part of PASS/FAIL; report + packet saved; with `acceptance` on, `qa-review uac run` must be ACCEPTED and its report goes to the round folder and the PR |
| review | `callers` / `callees` for blast radius and taint | lessons in the packet | packet is every reviewer's starting point; reviewer-qa is the breaker |
| learn | `annotate` gotchas on symbols | `memory_add` project lessons (org → inbox) | |

Each tool is optional. Missing tools are reported by `factory/bin/doctor`, noted in the
job's files, and skipped; set `enabled: true` in `config.json` to require one.

## Install into a project

```bash
~/Projects/agent-factory/bin/agent-factory install ~/code/my-project --wire --labels
```

Or open Claude Code or Kiro in the project and say:

```text
Install the agent factory in this project from ~/Projects/agent-factory (read its INSTALL.md).
```

[`INSTALL.md`](INSTALL.md) walks the agent through filling `factory/checks.sh`, tailoring
the reviewers, and verifying. You need `python3` ≥ 3.9, `git`, an authenticated `gh`
(or `glab` on GitLab), and Claude Code and/or `kiro-cli`.

**GitHub or GitLab.** PRs go through a small forge layer. `forge` in `config.json`
(`"auto"`, the default) picks GitLab when `origin`'s host is `gitlab.com` or
`gitlab_host`, and GitHub otherwise; set `"github"` or `"gitlab"` to force one. On GitLab the
factory opens, comments on, marks ready and merges merge requests with `glab`, and
`job.json`'s `pr` is the MR's iid. Tasks still come from the local inbox, Jira or a
command there: GitLab issues aren't a task source, and the gate stays `checks.sh`, not
GitLab CI.

## Commands (inside a project)

```
/factory run | /factory run <task> | /factory <anything>   Claude Code
factory/bin/run [--runtime claude|kiro] [--task KEY] [--poll S]
factory/bin/run --background [--poll S] | --status | --stop   detached polling run, log in factory/run/run.log
factory/bin/job queue | summary | show <job> | submit | answer <task> | feedback <task> | reject <task>
factory/bin/job merge-pr <task>        merge a ready job's PR now (merge_method) and mark it merged
factory/bin/sources status | sync       task sources; sync runs the Jira courier when needed
factory/bin/dashboard                  web view: queue, New task form, job actions (approve, feedback, reject, merge-pr, accept, answer), What's asked panel, live flow view
factory/bin/doctor                     tools, forge, runtimes, integrations, rendered agents
factory/bin/pr exists|open             the builder's PR step on the forge (GitHub PR or GitLab MR)
factory/bin/render [--check]           roles → .claude/agents + .kiro/agents
```

You approve by merging the PR. With `auto_merge: false` (the default) an approved job
waits in `ready` with the PR labeled `factory:approved`; merge it on GitHub, with
`factory/bin/job merge-pr <task>`, or with **Merge PR** in the dashboard's job dialog.
The factory's merges are pinned to the commit the merge gate passed (`approved_sha`):
if the branch moved after approval, GitHub (or GitLab) refuses and the job stays `ready`.
After updating the factory, restart `factory/bin/dashboard`: a server started before the
update runs the old code. The page warns with a banner ("The dashboard server is out of
date") when it wasn't restarted, and a job action that fails shows its error in the dialog.
If an agent hits a usage or rate limit, `factory/bin/run` stops the whole run, exits 3
and prints the `factory/bin/run --task <key>` command that resumes it. A `--background`
run instead waits out the limit (30 minutes by default, logged in `factory/run/run.log`)
and carries on; `limit_wait_sec` in `config.json` sets the wait, for `--poll` runs too,
and `0` turns it off.
The dialog also approves a spec, sends feedback and rejects a waiting job; each button
runs the matching `factory/bin/job` command.

**Steering by comment.** A waiting job (`spec-review`, `needs-human`, `ready`) also
takes orders from a comment on its task or its PR (or GitLab MR): `/factory approve`
approves a spec, `/factory reject <reason>` rejects the job, and `/factory <anything
else>` is feedback (back to the spec writer, or a new build round). `job queue` reads
them, so `/factory run`, `run --poll` and the dashboard all act on them. The factory
confirms each one with a comment on the task.

Feedback from someone who can't steer the job becomes a numbered **suggestion**. A
`triage` agent, confined by a hook to reading its inputs and writing one file, judges it and writes a neutral summary, which the factory
posts on the task; a trusted person turns it into feedback with `/factory accept <k>`
(or `factory/bin/job accept <job> [<k>]`, or the **Accept** button in the dashboard's
job dialog, which lists the job's suggestions). Set `steer.untrusted: "ignore"` to only log
such comments.

To hear when a job waits on you or ends, set `notify.command` in `config.json`. The
factory runs it on each listed stage change, with the event in `FACTORY_*` variables
and a two-line message on stdin; `factory/bin/notify-slack` posts it to a Slack webhook.

## What's in here

```
bin/agent-factory                 installer: install | doctor | files
template/                         copied into a project
  factory/config.json             concurrency, rounds, runtimes, routing, integrations, protected paths
  factory/checks.sh               the project's checks (the installer's agent fills it in)
  factory/checks-quick.sh         optional, not shipped: a faster subset the builder's Stop hook runs instead
  factory/serve.sh                starts the app from a job's worktree for qa-review e2e/API tests
  factory/roles/*.md              ONE source per agent, rendered for both runtimes
  factory/bin/job                 the only writer of job.json; refuses illegal moves
  factory/bin/gate                checks.sh + protected paths + qa-review (+ acceptance tests) → round-N/checks.md
  factory/bin/route               risk + surfaces → reviewers, models, runtimes
  factory/bin/agent               run one agent headless on its runtime
  factory/bin/run                 the headless orchestrator
  factory/bin/learn               retro.md, learner trigger, local lesson fallback
  factory/bin/sources             source status, courier sync, validated import / ack
  factory/bin/dashboard           the web view server (localhost only)
  factory/bin/notify-slack        example notify hook: posts a stage change to a Slack webhook
  factory/bin/triage-guard        PreToolUse hook: the triage agent reads its inputs, writes one file
  factory/lib/factory_core/sources/   github, jira (mcp | rest), local inbox, command
  factory/bin/render | doctor
  factory/lib/factory_core/       shared code (stdlib only, Python 3.9+)
  factory/dashboard.html          the board (header totals, step bars on cards, next-step line), the queue,
                                  the New task form, the job detail view (live flow view, readable job files);
                                  light/dark, one self-contained file
  .claude/skills/factory/SKILL.md the Claude Code orchestrator
  .kiro/steering/factory.md       the Kiro entry point (#factory)
tests/                            fake gh, fake agent runtime, real git: the whole pipeline
docs/PLAN.md                      the implementation plan
docs/assets/diagram.py            draws the README diagram (light + dark SVG)
DESIGN.md                         how it works and why
```

## Safety

- It opens real PRs. Start with `concurrency: 1` and read every PR until you trust it.
- Headless runs pre-approve each role's tools (the builder gets a shell). Run them on
  a machine or VM you trust with the repo's push access.
- Only tasks labeled `factory` (or written to the operator's own inbox) run. Task text
  reaches agents only as quoted data. The Jira courier copies ticket text and the
  scripts validate what it hands back; a ticket without the label never becomes a task.
- `/factory` comments act only when they come from someone trusted (the task's author,
  the operator, and on GitHub anyone with write access to the repo; on a GitLab MR, the
  operator's user id or a member with Developer access or more, checked by id), were
  written after the job started waiting, and haven't acted before. Others get one
  notice per job, except feedback, which becomes a suggestion: the outsider's text is
  read only by the triage agent, which a hook confines to its inputs and one output file, and only its summary, accepted with
  `/factory accept`, reaches the spec writer or builder (at most
  `steer.max_suggestions` waiting per job). Comment text only ever becomes a feedback, approval or rejection file.
  Jira trust compares account ids, never display names.
- The dashboard listens on 127.0.0.1 only and refuses cross-site writes and any request,
  reads included, whose Host header isn't loopback (DNS rebinding). Job actions take JSON only and run
  `factory/bin/job`, so the scripts stay the only writers.
- The notify hook runs only the command in `config.json`, without a shell; task text
  reaches it only in environment variables and stdin, never as arguments. It is
  best-effort: a failing or slow notifier is logged to `notify.log` and never blocks a job.
- Agents push only `factory/*` branches. Merges happen only through `factory/bin/job
  merge` when `auto_merge` is on, or `factory/bin/job merge-pr` when a human asks for it
  (CLI or dashboard). The factory never deploys.
- A branch can't change what judges it: the gate runs the main checkout's checks and
  fails any change to the factory's own files.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install pytest && .venv/bin/pytest -q
```
