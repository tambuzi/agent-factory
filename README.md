# agent-factory

An agent factory for **Claude Code** and **Kiro**. Send it a task (a GitHub issue,
a Jira ticket, a line in chat, a Kiro spec, the web form), run the factory, and agents
decide whether it's worth building, write a spec, build it, gate it with your checks
and **qa-review**, review it, and open a PR linked to the task. Every job starts with the team's memory from **agenticOS** and
a map of the code from **graphskill**, and every job that needed correcting teaches
the next one.

## The loop

```
task: GitHub issue · Jira ticket · local inbox · your command      (labeled / queued for the factory)
   │  job create: issue.md (quoted data) + context.md (agenticOS memory & lessons, graphskill map)
   ▼
intake (fable) ── NEEDS-INFO → asks on the task, waits for the author
   │              REJECT     → says why, removes the label
   ▼ ACCEPT, maybe rescoped; rates risk + surfaces
route (script)    reviewers, models and runtime (claude | kiro) per role, from config.json
   ▼
spec-writer → spec.md (criteria as a list and as Gherkin)
   ▼
builder → commits, pushes, draft PR linked to the task   (inner loop: checks.sh + qa-review quick)
   ▼          ▲
gate ─FAIL────┤  checks.sh + protected paths + qa-review verdict; graphskill indexes the branch
   ▼ PASS     │
reviewers ─CHANGES┘  code (+ blast radius from the qa-review packet), security, ux, ui,
   ▼ all PASS        qa (independent breaker), routed by risk and surfaces
approver ── APPROVE  → sync with base, gate again → merge (auto_merge) or `ready` for you
         └─ ESCALATE → PR ready, task marked needs-human
   ▼
learn → retro.md → learner saves lessons to agenticOS memory and graphskill notes
```

## Sending tasks

| Source | Key | How a task gets in | Where the factory answers |
|---|---|---|---|
| GitHub issues | `gh:12` | label an issue `factory` | issue comments + labels; the PR says `Closes #12` |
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
| Web view | `factory/bin/dashboard` | board + queue of every source + **New task** form at http://127.0.0.1:8765/ |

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
| build | navigation, `callers` before signature changes | lessons in context | `qa_run(level="quick")` inner loop |
| gate | indexes the worktree | | verdict is part of PASS/FAIL; report + packet saved |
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
the reviewers, and verifying. You need `python3` ≥ 3.9, `git`, an authenticated `gh`,
and Claude Code and/or `kiro-cli`.

## Commands (inside a project)

```
/factory run | /factory run <task> | /factory <anything>   Claude Code
factory/bin/run [--runtime claude|kiro] [--task KEY] [--poll S]
factory/bin/job queue | summary | show <job> | submit | answer <task> | feedback <task> | reject <task>
factory/bin/sources status | sync       task sources; sync runs the Jira courier when needed
factory/bin/dashboard                  web view with the queue and a New task form
factory/bin/doctor                     tools, runtimes, integrations, rendered agents
factory/bin/render [--check]           roles → .claude/agents + .kiro/agents
```

You approve by merging the PR. With `auto_merge: false` (the default) an approved job
waits in `ready` with the PR labeled `factory:approved`.

## What's in here

```
bin/agent-factory                 installer: install | doctor | files
template/                         copied into a project
  factory/config.json             concurrency, rounds, runtimes, routing, integrations, protected paths
  factory/checks.sh               the project's checks (the installer's agent fills it in)
  factory/roles/*.md              ONE source per agent, rendered for both runtimes
  factory/bin/job                 the only writer of job.json; refuses illegal moves
  factory/bin/gate                checks.sh + protected paths + qa-review → round-N/checks.md
  factory/bin/route               risk + surfaces → reviewers, models, runtimes
  factory/bin/agent               run one agent headless on its runtime
  factory/bin/run                 the headless orchestrator
  factory/bin/learn               retro.md, learner trigger, local lesson fallback
  factory/bin/sources             source status, courier sync, validated import / ack
  factory/bin/dashboard           the web view server (localhost only)
  factory/lib/factory_core/sources/   github, jira (mcp | rest), local inbox, command
  factory/bin/render | doctor
  factory/lib/factory_core/       shared code (stdlib only, Python 3.9+)
  factory/dashboard.html          the board, the queue, the New task form
  .claude/skills/factory/SKILL.md the Claude Code orchestrator
  .kiro/steering/factory.md       the Kiro entry point (#factory)
tests/                            fake gh, fake agent runtime, real git: the whole pipeline
docs/PLAN.md                      the implementation plan
DESIGN.md                         how it works and why
```

## Safety

- It opens real PRs. Start with `concurrency: 1` and read every PR until you trust it.
- Headless runs pre-approve each role's tools (the builder gets a shell). Run them on
  a machine or VM you trust with the repo's push access.
- Only tasks labeled `factory` (or written to the operator's own inbox) run. Task text
  reaches agents only as quoted data. The Jira courier copies ticket text and the
  scripts validate what it hands back; a ticket without the label never becomes a task.
- The dashboard listens on 127.0.0.1 only and refuses cross-site task submissions.
- Agents push only `factory/*` branches. Merges happen only through `factory/bin/job
  merge`, only when `auto_merge` is on. The factory never deploys.
- A branch can't change what judges it: the gate runs the main checkout's checks and
  fails any change to the factory's own files.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install pytest && .venv/bin/pytest -q
```
