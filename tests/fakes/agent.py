#!/usr/bin/env python3
"""A fake factory agent: does each role's job deterministically, steered by $FAKE_SCENARIO.

Called by factory_core.runtimes as `agent.py <role> <prompt>` with FACTORY_JOB_FOLDER set.

Scenario keys (all optional):
  intake: ACCEPT | NEEDS-INFO | REJECT        risk, surfaces
  gate_fail_rounds: [1]                       builder leaves a `fail-gate` file in these rounds
  protected_rounds: [1]                       builder edits factory/config.json in these rounds
  protected_file: "factory/checks-quick.sh"   the file protected_rounds edits instead of factory/config.json
  blocked: true                               builder writes STATUS: BLOCKED
  reviews: {"code": {"1": "CHANGES"}}         verdict per reviewer per round (default PASS)
  decision: APPROVE | ESCALATE
  bad_spec: true                              spec-writer's first spec lacks Gherkin
  rescoped: true                              intake writes RESCOPED: yes and two left-out bullets
  limit: {"builder": 1}                       the role's first n calls hit a usage limit (exit 0, no file)
  limit_error: {"builder": 1}                 the role's first n calls fail with a 429 on stderr (exit 1)
  subtasks: 2                                 spec-writer writes n criteria and a `## Sub-tasks` section; the
                                              builder commits feature-<k>.txt for `Sub-task <k> of <n>`
  triage: RELEVANT | NOT-RELEVANT | {"2": ...}  triage verdict, for all suggestions or per suggestion k
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

role, prompt = sys.argv[1], sys.argv[2]
job = Path(os.environ["FACTORY_JOB_FOLDER"])
sc = json.loads(Path(os.environ["FAKE_SCENARIO"]).read_text()) if os.environ.get("FAKE_SCENARIO") else {}
with open(job / "agent-calls.log", "a") as f:
    f.write(f"{role}\t{prompt}\n")


def limited(key):
    """True for the first n calls of this role under scenario key `key` (counted in the job folder)."""
    n = sc.get(key, {}).get(role, 0)
    count = job / f"fake-{key}-{role}.count"
    used = int(count.read_text()) if count.exists() else 0
    if used >= n:
        return False
    count.write_text(str(used + 1))
    return True


if limited("limit"):
    print("You've hit your 5-hour limit · resets 3am")
    sys.exit(0)
if limited("limit_error"):
    print("API Error: 429 rate_limit_error", file=sys.stderr)
    sys.exit(1)


if prompt.startswith("You finished without writing "):
    path = Path(prompt[len("You finished without writing "):].split(". Write it now", 1)[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("VERDICT: PASS\n\n## Summary\n- written after a nudge\n")
    print("VERDICT: PASS")
    sys.exit(0)


FAKE_SUMMARY = "Prefer consistent indentation in the generated file."


def field(name):
    m = re.search(rf"{name}: (\S+?)\.(?: |$)", prompt)
    return m.group(1) if m else None


def git(*args):
    subprocess.run(["git", *args], cwd=field("Worktree"), check=True, capture_output=True, text=True)


def rnd(word):
    m = re.search(rf"{word} round (\d+)", prompt)
    return int(m.group(1)) if m else 0


if role == "intake":
    d = sc.get("intake", "ACCEPT")
    left = ("- The second feature file\n- The docs page\n" if sc.get("rescoped") else "Nothing.\n")
    (job / "intake.md").write_text(
        f"DECISION: {d}\nRISK: {sc.get('risk', 'low')}\nSURFACES: {sc.get('surfaces', 'none')}\n"
        f"RESCOPED: {'yes' if sc.get('rescoped') else 'no'}\n\n"
        "## Summary\n- fake intake\n\n## Scope\nAdd feature.txt.\n\n## Left out\n" + left
        + "\n## Why\nIt is a test.\n"
        + ("\n## Questions\n1. Which colour?\n" if d == "NEEDS-INFO" else ""))
    print(f"DECISION: {d}")
elif role == "spec-writer":
    revised = "feedback on the spec" in prompt
    first = not (job / "spec.md").exists()
    gherkin = "" if sc.get("bad_spec") and first else (
        "\n```gherkin\nFeature: Add feature\n  Scenario: the file exists\n"
        "    Given the branch\n    When I list files\n    Then feature.txt exists\n```\n")
    k = sc.get("subtasks", 0)
    criteria = ("".join(f"{i}. feature-{i}.txt exists: `test -f feature-{i}.txt`\n" for i in range(1, k + 1)) if k
                else "1. feature.txt exists: `test -f feature.txt`\n")
    split = ("\n## Sub-tasks\n" + "".join(f"{i}. Add feature {i}\n   Scope: feature-{i}.txt\n   Criteria: {i}\n"
                                          for i in range(1, k + 1))) if k else ""
    (job / "spec.md").write_text(
        "# Add feature\n\n> Issue #1\n\n## Summary\n- fake spec\n" + ("- revised after feedback\n" if revised else "")
        + "\n## Context\nNothing yet.\n\n## Requirements\n1. Add feature.txt.\n\n"
        "## Acceptance criteria\n" + criteria + gherkin + split
        + "\n## Out of scope\nEverything else.\n\n## Assumptions\n- The file may be empty.\n")
    print("SPEC: Add feature")
elif role == "builder":
    n = rnd("Build")
    wt, branch = Path(field("Worktree")), field("Branch")
    if sc.get("blocked"):
        (job / "build.md").write_text("STATUS: BLOCKED\n\n## Blocked\nThe spec needs a product decision.\n")
        print("STATUS: BLOCKED")
        sys.exit(0)
    part = re.search(r"Sub-task (\d+) of \d+", prompt)
    name = f"feature-{part.group(1)}.txt" if part else "feature.txt"
    (wt / name).write_text(f"round {n}\n")
    paths = [name]
    fail = wt / "fail-gate"
    if n in sc.get("gate_fail_rounds", []):
        fail.write_text("x\n")
        paths.append("fail-gate")
    elif fail.exists():
        git("rm", "-q", "fail-gate")
    target = sc.get("protected_file", "factory/config.json")
    cfg = wt / target
    if n in sc.get("protected_rounds", []):
        cfg.write_text(cfg.read_text() + "\n")
        paths.append(target)
    elif cfg.exists():
        git("checkout", "-q", f"origin/{field('Base').split('/', 1)[1]}", "--", target)
        paths.append(target)
    git("add", *paths)
    git("commit", "-q", "-m", f"round {n}", "--allow-empty")
    git("push", "-q", "-u", "origin", branch)
    pr = f"{field('Main checkout')}/factory/bin/pr"
    has_pr = subprocess.run([pr, "exists", branch], capture_output=True).returncode == 0
    if not has_pr:
        prefix = re.search(r'PR title prefix: "(.*?)"\.', prompt).group(1)
        link = re.search(r'PR body first line: "(.*?)"\.', prompt).group(1)
        subprocess.run([pr, "open", "--base", "main", "--head", branch, "--title", prefix + "Add feature"],
                       input=link, text=True, check=True, capture_output=True)
    (job / "build.md").write_text(f"STATUS: READY\n\n# Build\n\n## Summary\n- round {n}\n")
    print("STATUS: READY")
elif role.startswith("reviewer-") and role[len("reviewer-"):] in sc.get("reply_only", []):
    print(f"Here is my review.\n\nVERDICT: PASS\n\n## Summary\n- replied instead of writing\n\n## Findings\nNone.")
elif role.startswith("reviewer-") and role[len("reviewer-"):] in sc.get("silent", []):
    print("Done reviewing.")
elif role.startswith("reviewer-"):
    r, n = role[len("reviewer-"):], rnd("Review")
    v = sc.get("reviews", {}).get(r, {}).get(str(n), "PASS")
    (job / f"round-{n}").mkdir(exist_ok=True)
    (job / f"round-{n}" / f"review-{r}.md").write_text(
        f"VERDICT: {v}\n\n## Summary\n- fake {r}\n\n## Findings\n"
        + ("1. feature.txt:1 needs a newline at the end\n" if v == "CHANGES" else "None.\n"))
    print(f"VERDICT: {v}")
elif role == "approver":
    d = sc.get("decision", "APPROVE")
    (job / "decision.md").write_text(f"{d}\n\n## Summary\n- fake approver\n\n## Why\nLooks right.\n")
    print(d)
elif role == "courier":
    # Play the Atlassian MCP: deliver the outbox into a fake Jira (a JSON file), then read it back.
    main = re.search(r"Main checkout: (\S+?)\.(?: |$)", prompt).group(1)
    src = re.search(r"Source: (\w+)\.", prompt).group(1)
    store = Path(os.environ["FAKE_JIRA"])
    jira = json.loads(store.read_text())
    brief = json.loads(subprocess.run([f"{main}/factory/bin/sources", "brief", src], capture_output=True,
                                      text=True, check=True).stdout)
    for op in brief["ops"]:
        t = jira[op["key"]]
        if op["op"] == "comment":
            t["comments"].append({"author": "factory-bot", "author_id": "acc-factory-bot", "body": op["body"],
                                  "created": "2026-01-01T00:00:00Z"})
        elif op["op"] == "labels":
            t["labels"] = [l for l in t["labels"] if l not in op["remove"]] + op["add"]
        elif op["op"] == "transition":
            t["status"] = op["to"]
        subprocess.run([f"{main}/factory/bin/sources", "ack", src, str(op["id"])], check=True, capture_output=True)
    store.write_text(json.dumps(jira))
    ready = [k for k, t in jira.items() if "factory" in t["labels"] and t.get("status") != "Done"]
    keys = sorted(set(ready) | set(brief["watch"]))
    tickets = [{"key": k, "title": jira[k]["title"], "body": jira[k]["body"], "author": jira[k]["author"],
                "author_id": jira[k]["author_id"], "url": f"https://jira.test/browse/{k}",
                "status_category": "done" if jira[k].get("status") == "Done" else "new",
                "labels": jira[k]["labels"], "comments": jira[k]["comments"]} for k in keys]
    subprocess.run([f"{main}/factory/bin/sources", "import", src, "-"], check=True, capture_output=True,
                   text=True, input=json.dumps({"ready": ready, "tickets": tickets}))
    print(f"SYNCED: {len(brief['ops'])} ops delivered, {len(tickets)} tickets read")
elif role == "triage":
    k = re.search(r"Suggestion (\d+):", prompt).group(1)
    if os.environ.get("FACTORY_SUGGESTION") != k:  # triage-guard needs it
        print("FACTORY_SUGGESTION not set for this suggestion", file=sys.stderr)
        sys.exit(1)
    t = sc.get("triage", "RELEVANT")
    v = t.get(k, "RELEVANT") if isinstance(t, dict) else t
    (job / f"suggestion-{k}.md").write_text(
        f"{v}\n\n## Summary\n{FAKE_SUMMARY}\n\n## Reason\n"
        + ("It fits the spec.\n" if v == "RELEVANT" else "It is outside this job's scope.\n"))
    print(f"TRIAGE: {v}")
elif role == "learner":
    (job / "learn.md").write_text("LEARNED: 1\n\n## Summary\n- one lesson\n\n## Lessons\n"
                                  "- When editing feature.txt: end it with a newline (from: code review)\n")
    print("LEARNED: 1")
else:
    print(f"unknown role {role}", file=sys.stderr)
    sys.exit(1)
