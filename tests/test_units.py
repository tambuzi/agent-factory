"""Render, runtime command lines, and the gate's use of qa-review / graphskill / agenticOS."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import KIT, sh

LIB = KIT / "template" / "factory" / "lib"


def py(project, code):
    """Run code inside the installed project's factory_core, as its scripts do."""
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    return sh([sys.executable, "-c", code], project.root, env).stdout


def test_render_is_up_to_date_after_install(project):
    assert project.bin("render", "--check").returncode == 0


def test_claude_agents_use_only_known_frontmatter_keys(project):
    for p in (project.root / ".claude" / "agents").glob("*.md"):
        fm = p.read_text().split("---\n")[1]
        keys = {line.split(":")[0] for line in fm.splitlines() if line and not line.startswith(" ")}
        assert keys <= {"name", "description", "tools", "model", "hooks"}, (p.name, keys)
    builder = (project.root / ".claude" / "agents" / "builder.md").read_text()
    assert "factory/bin/gate --hook" in builder and "mcp__qa-review" in builder
    intake = (project.root / ".claude" / "agents" / "intake.md").read_text()
    assert "Bash" not in intake.split("---\n")[1], "intake never gets a shell"


def test_kiro_agents_are_valid_and_match_roles(project):
    roles = {p.stem for p in (project.root / "factory" / "roles").glob("*.md")}
    agents = {}
    for p in (project.root / ".kiro" / "agents").glob("factory-*.json"):
        a = json.loads(p.read_text())
        agents[a["name"]] = a
        assert a["tools"] == a["allowedTools"] and a["prompt"].strip()
    assert set(agents) == {f"factory-{r}" for r in roles}
    assert "shell" not in agents["factory-intake"]["tools"]
    assert "@qa-review" in agents["factory-reviewer-qa"]["tools"]


def test_editing_a_rendered_agent_by_hand_is_detected(project):
    p = project.root / ".kiro" / "agents" / "factory-builder.json"
    p.write_text(p.read_text().replace("factory-builder", "hacked"))
    res = project.bin("render", "--check", check=False)
    assert res.returncode == 1 and "factory-builder.json" in res.stdout


def test_bad_role_frontmatter_is_refused(project):
    (project.root / "factory" / "roles" / "oops.md").write_text("---\nname: oops\ndescription: x\ntools: teleport\n---\nhi\n")
    res = project.bin("render", check=False)
    assert res.returncode == 1 and "unknown tools" in res.stderr


def test_runtime_command_lines(project):
    out = py(project, """
import json
from factory_core.runtimes import claude_argv, kiro_argv
print(json.dumps({
  "claude": claude_argv("reviewer-code", "PROMPT", "haiku", None, False),
  "claude_resume": claude_argv("builder", "P", None, "sid-1", True),
  "kiro": kiro_argv("builder", "PROMPT", "opus", True),
  "triage": claude_argv("triage", "P", "haiku", None, False),
}))
""")
    a = json.loads(out)
    t = a["triage"]
    hooks = json.loads(t[t.index("--settings") + 1])["hooks"]["PreToolUse"]
    assert hooks[0]["matcher"] == "*" and hooks[0]["hooks"][0]["command"].endswith("/factory/bin/triage-guard")
    assert "--settings" not in a["claude"], "only guarded roles get the hook"
    assert t[t.index("--setting-sources") + 1] == "project", "no user-level context in a posted session"
    assert "--setting-sources" not in a["claude"]
    c = a["claude"]
    assert c[:4] == ["claude", "-p", "--agent", "reviewer-code"]
    assert "--output-format" in c and c[c.index("--model") + 1] == "haiku"
    assert c[-2:] == ["--", "PROMPT"] and "Bash" in c and "Edit" not in c
    assert a["claude_resume"][a["claude_resume"].index("--resume") + 1] == "sid-1"
    k = a["kiro"]
    assert k[:5] == ["kiro-cli", "chat", "--no-interactive", "--agent", "factory-builder"]
    assert "--resume" in k and "--model" not in k, "unmapped Claude alias isn't passed to Kiro"
    assert k[-2:] == ["--", "PROMPT"]


def test_runtime_headless_hooks(project):
    out = py(project, """
import json
from factory_core import render
from factory_core.runtimes import HEADLESS_HOOKS, claude_argv
print(json.dumps({
  "builder": claude_argv("builder", "P", None, None, False),
  "resume": claude_argv("builder", "P", None, "sid-1", True),
  "triage": claude_argv("triage", "P", "haiku", None, False),
  "plain": claude_argv("reviewer-code", "PROMPT", "haiku", None, False),
  "missing": [n for n in render.HOOKS if n not in HEADLESS_HOOKS],
}))
""")
    a = json.loads(out)

    def settings(argv):
        return json.loads(argv[argv.index("--settings") + 1])["hooks"]

    b = settings(a["builder"])
    stop = b["Stop"][0]["hooks"][0]
    assert stop["type"] == "command" and stop["command"].endswith("/factory/bin/gate --hook")
    assert stop["command"].lstrip("'").startswith("/") and "$CLAUDE_PROJECT_DIR" not in stop["command"]
    assert isinstance(stop["timeout"], int) and stop["timeout"] >= 1800, "long enough for the checks"
    assert "matcher" not in b["Stop"][0] and "PreToolUse" not in b
    assert "--setting-sources" not in a["builder"]
    r = a["resume"]
    assert r[r.index("--resume") + 1] == "sid-1"
    assert settings(r) == b, "resumed rounds keep the stop-gate hook"
    t = settings(a["triage"])
    assert t["PreToolUse"][0]["matcher"] == "*"
    assert t["PreToolUse"][0]["hooks"][0] == {
        "type": "command", "command": t["PreToolUse"][0]["hooks"][0]["command"]}
    assert t["PreToolUse"][0]["hooks"][0]["command"].endswith("/factory/bin/triage-guard")
    assert "Stop" not in t
    assert a["triage"][a["triage"].index("--setting-sources") + 1] == "project"
    assert "--settings" not in a["plain"] and "--setting-sources" not in a["plain"]
    assert a["missing"] == [], "every role hook needs a headless entry"


def test_runtime_per_role_from_config(project):
    project.config(runtime={"default": "claude", "roles": {"builder": "kiro"}})
    out = py(project, "from factory_core.common import runtime_for; print(runtime_for('builder'), runtime_for('intake'))")
    assert out.split() == ["kiro", "claude"]


def fake_tools(tmp_path, verdict):
    d = tmp_path / "tools"
    d.mkdir()
    (d / "qa-review").write_text(f"""#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
if a[0] == "run":
    print(json.dumps({{"id": "r1", "verdict": "{verdict}", "reasons": ["fake reason"]}}))
    sys.exit(1 if "{verdict}" == "block" else 0)
print("QA " + a[0].upper() + " TEXT")
""")
    (d / "graphskill").write_text("#!/bin/sh\n[ \"$1\" = map ] && echo 'MAP: top symbols'\nexit 0\n")
    (d / "aos").write_text("#!/bin/sh\n[ \"$1\" = context ] && echo 'AOS: amounts are integer cents'\nexit 0\n")
    for p in d.iterdir():
        p.chmod(0o755)
    return d


def enable_tools(project, tools_dir):
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    cfg["integrations"]["qa_review"].update(enabled=True, command=str(tools_dir / "qa-review"))
    cfg["integrations"]["graphskill"].update(enabled=True, command=str(tools_dir / "graphskill"))
    cfg["integrations"]["agenticos"].update(enabled=True, command=str(tools_dir / "aos"))
    project.config(integrations=cfg["integrations"])


@pytest.mark.parametrize("verdict,expected", [("block", "FAIL"), ("warn", "PASS"), ("pass", "PASS")])
def test_gate_includes_qa_review(project, tmp_path, verdict, expected):
    enable_tools(project, fake_tools(tmp_path, verdict))
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    d = project.root / "factory" / "jobs" / project.jobs()[0]
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith(f"GATE: {expected}") and f"QA: {verdict}" in checks
    assert (d / "round-1" / "qa-packet.md").read_text().strip() == "QA PACKET TEXT"
    assert "graphskill: indexed" in checks
    ctx = (d / "context.md").read_text()
    assert "AOS: amounts are integer cents" in ctx and "MAP: top symbols" in ctx


def test_required_integration_missing_is_an_error(project):
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    cfg["integrations"]["qa_review"].update(enabled=True, command="/nope/qa-review")
    project.config(integrations=cfg["integrations"])
    res = project.bin("doctor", check=False)
    assert "qa_review: ERROR" in res.stdout


def test_doctor_flags_placeholder_checks(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    sh(["git", "init", "-q", "-b", "main"], root)
    sh([sys.executable, KIT / "bin" / "agent-factory", "install", root], root)
    res = sh([root / "factory" / "bin" / "doctor"], root, check=False)
    assert res.returncode == 1 and "still the placeholder" in res.stdout


def test_install_refuses_to_overwrite(project):
    res = sh([sys.executable, KIT / "bin" / "agent-factory", "install", project.root], project.root, check=False)
    assert res.returncode == 1 and "already exist" in res.stderr


def test_install_without_kiro(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    sh(["git", "init", "-q", "-b", "main"], root)
    sh([sys.executable, KIT / "bin" / "agent-factory", "install", root, "--no-kiro"], root)
    assert (root / ".claude" / "agents" / "builder.md").exists()
    assert not (root / ".kiro").exists()


def serve_project(project, tmp_path, serve_sh):
    """qa-review full against the app started from the worktree by factory/serve.sh."""
    d = tmp_path / "tools"
    d.mkdir()
    (d / "qa-review").write_text("""#!/usr/bin/env python3
import json, sys, urllib.request
a = sys.argv[1:]
if a[0] == "run":
    host = a[a.index("--host") + 1] if "--host" in a else None
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = direct.open(host + "/health.txt", timeout=5).read().decode().strip() if host else "no host"
    print(json.dumps({"id": "r1", "verdict": "pass", "reasons": [f"{host} said {body}"]}))
    sys.exit(0)
print("QA " + a[0].upper())
""")
    (d / "qa-review").chmod(0o755)
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    cfg["integrations"]["qa_review"].update(enabled=True, command=str(d / "qa-review"), mode="full", host="local")
    cfg["serve"].update(health="/health.txt", ready_timeout_sec=60)
    project.config(integrations=cfg["integrations"], serve=cfg["serve"])
    (project.root / "factory" / "serve.sh").write_text(serve_sh)


def test_gate_serves_the_worktree_for_qa_review_full(project, tmp_path):
    serve_project(project, tmp_path, "#!/usr/bin/env bash\nset -e\necho \"job $FACTORY_JOB\" > health.txt\n"
                                     "exec python3 -u -c 'import os, http.server as h, socketserver as s; "
                                     "s.TCPServer((\"127.0.0.1\", int(os.environ[\"PORT\"])), "
                                     "h.SimpleHTTPRequestHandler).serve_forever()'\n")
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    checks = (d / "round-1" / "checks.md").read_text()
    port = project.serve_port(job_id)
    assert checks.startswith("GATE: PASS"), checks + project.serve_log(job_id)
    assert f"http://127.0.0.1:{port} said job {job_id}" in checks
    import socket
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0, "the app is stopped after the gate"


def test_gate_fails_when_the_local_app_doesnt_start(project, tmp_path):
    serve_project(project, tmp_path, "#!/usr/bin/env bash\necho boom >&2\nexit 3\n")
    project.add_issue(1)
    project.bin("run", "--issue", "1", check=False)
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith("GATE: FAIL") and "serve.sh exited with 3" in checks, checks + project.serve_log(job_id)
    assert "boom" in (d / "round-1" / "serve.log").read_text()


def test_doctor_warns_when_nothing_uses_the_served_app(project, tmp_path):
    serve_project(project, tmp_path, "#!/usr/bin/env bash\nexec sleep 60\n")
    out = project.bin("doctor", check=False).stdout
    assert "warn  qa-review host checks" in out
    (project.root / ".qa-review.yaml").write_text('checks:\n  - {name: smoke, kind: api, cmd: "curl -f {host}/"}\n')
    assert "ok    qa-review host checks: found" in project.bin("doctor", check=False).stdout


def test_steer_parses_commands_and_times(project):
    out = py(project, """
from factory_core import jobs as J
for t in ["2026-01-01T10:00:00Z", "2026-01-01T10:00:00+00:00", "2026-01-01T10:00:00.000+0000",
          "2026-01-01T12:00:00.5+0200", "2026-01-01T10:00:00", "yesterday", ""]:
    d = J.parse_time(t)
    print(d.isoformat() if d else None)
for b in ["/factory approve", "  /factory Approve, looks good", "/factory reject", "/factory reject Not needed.",
          "/factory\\nUse tabs.\\nAnd spaces.", "/factory", "/factoryx approve", "please /factory approve"]:
    a = J.command_arg(b)
    print(repr(None if a is None else J.command_kind(a)))
""").splitlines()
    assert out[:7] == ["2026-01-01T10:00:00+00:00"] * 3 + ["2026-01-01T12:00:00.500000+02:00",
                                                           "2026-01-01T10:00:00+00:00", "None", "None"]
    assert out[7:] == ["('approve', '')", "('approve', 'looks good')", "('reject', '')",
                       "('reject', 'Not needed.')", "('feedback', 'Use tabs.\\nAnd spaces.')",
                       "('empty', '')", "None", "None"]


FAKE_UAC_QA = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
a = sys.argv[1:]
here = Path(__file__).parent
with open(here / "calls.log", "a") as f:
    f.write(json.dumps(a) + "\\n")
if a[0] == "run":
    print(json.dumps({"id": "r1", "verdict": "pass", "reasons": []}))
    sys.exit(0)
if a[:2] == ["uac", "run"]:
    slug, wt = a[2], Path(a[3])
    sc = json.loads((here / "uac-scenario.json").read_text())
    runs = wt / ".qa-review"
    runs.mkdir(exist_ok=True)
    (runs / ".gitignore").write_text("*\\n")
    out = runs / "uac" / slug / str(len(list(runs.glob("uac/*/*"))) + 1)
    out.mkdir(parents=True)
    html = out / f"uac-report-{slug}.html"
    html.write_text("<html>UAC report for " + slug + " on " + a[a.index("--host") + 1] + "</html>")
    (out / "run.json").write_text(json.dumps({"id": "u1", "verdict": sc["verdict"], "uacs": sc["uacs"],
                                              "changed_after_failing": sc.get("changed", [])}))
    print(sc["verdict"].upper())
    print(f"html: {html}")
    if sc.get("pdf", True):
        (out / f"uac-report-{slug}.pdf").write_bytes(b"%PDF-1.4 fake")
        print(f"pdf: {out / f'uac-report-{slug}.pdf'}")
    else:
        print("report: no browser to print the PDF", file=sys.stderr)
    sys.exit(0 if sc["verdict"] == "pass" else 1)
print("QA " + a[0].upper())
"""

PASSED = [{"id": "UAC-1", "name": "the file exists", "status": "passed", "proposed": False, "tests": []},
          {"id": "UAC-2", "name": "the page loads", "status": "passed", "proposed": False, "tests": []}]


def uac_project(project, tmp_path, acceptance, host="local", verdict="pass", uacs=PASSED, **scenario):
    """A fake qa-review that also answers `uac run`, writing an HTML/PDF report and run.json."""
    d = tmp_path / "tools"
    d.mkdir(exist_ok=True)
    (d / "qa-review").write_text(FAKE_UAC_QA)
    (d / "qa-review").chmod(0o755)
    (d / "uac-scenario.json").write_text(json.dumps(dict(scenario, verdict=verdict, uacs=uacs)))
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    cfg["integrations"]["qa_review"].update(enabled=True, command=str(d / "qa-review"), host=host)
    if acceptance is not None:
        cfg["integrations"]["qa_review"]["acceptance"] = acceptance
    cfg["serve"].update(health="/", ready_timeout_sec=60)
    project.config(integrations=cfg["integrations"], serve=cfg["serve"])
    (project.root / "factory" / "serve.sh").write_text(
        "#!/usr/bin/env bash\nexec python3 -u -c 'import os, http.server as h, socketserver as s; "
        "s.TCPServer.allow_reuse_address = True; "
        "s.TCPServer((\"127.0.0.1\", int(os.environ[\"PORT\"])), h.SimpleHTTPRequestHandler).serve_forever()'\n")
    return d


def uac_calls(tools):
    log = tools / "calls.log"
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def job_at_ready(project):
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    assert project.job(job_id)["stage"] == "ready", (
        "\n".join(p.read_text() for p in sorted(d.rglob("*checks.md"))) + project.serve_log(job_id))
    return job_id, d


def gate_with(project, tmp_path, job_id, **kw):
    """Turn the switch on for a job already at ready, then run its gate again."""
    tools = uac_project(project, tmp_path, True, **kw)
    res = project.bin("gate", job_id, check=False)
    return res, (project.root / "factory" / "jobs" / job_id / "round-1" / "checks.md").read_text(), tools


def test_template_config_has_acceptance_off():
    cfg = json.loads((KIT / "template" / "factory" / "config.json").read_text())
    assert cfg["integrations"]["qa_review"]["acceptance"] is False


def test_acceptance_off_changes_nothing(project, tmp_path):
    tools = uac_project(project, tmp_path, False)
    job_id, d = job_at_ready(project)
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith("GATE: PASS") and "UAC:" not in checks and "Acceptance tests (UAC)" not in checks
    assert not list(d.rglob("uac*")) and not list(d.rglob("merge-uac*"))
    calls = uac_calls(tools)
    assert calls and not [c for c in calls if c[0] == "uac"]
    gate = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines() if '"gate-result"' in x]
    assert gate and all("uac" not in e for e in gate)
    pr = project.gh_state()["prs"][str(project.job(job_id)["pr"])]
    assert pr["comments"] and not any("Acceptance tests" in c["body"] for c in pr["comments"])


def test_acceptance_all_passed_reaches_ready_with_evidence(project, tmp_path):
    tools = uac_project(project, tmp_path, True)
    out = project.bin("doctor", check=False).stdout
    assert "ok    qa-review host checks: acceptance tests" in out and "serve.sh" in out
    job_id, d = job_at_ready(project)
    r1 = d / "round-1"
    checks = (r1 / "checks.md").read_text()
    assert checks.startswith("GATE: PASS") and "\nQA: pass\nUAC: ACCEPTED\n" in checks, checks + project.serve_log(job_id)
    assert "## Acceptance tests (UAC)" in checks and "| UAC | Criterion | Status | Reason |" in checks
    assert "| UAC-1 | the file exists | passed |" in checks
    port = project.serve_port(job_id)
    assert f"on http://127.0.0.1:{port}" in (r1 / "uac-report.html").read_text(), "run against the served app"
    assert (r1 / "uac-report.pdf").exists()
    result = json.loads((r1 / "uac.json").read_text())
    assert result["verdict"] == "ACCEPTED" and result["run_id"] == "u1"
    assert result["uacs"][0] == {"id": "UAC-1", "name": "the file exists", "status": "passed", "reason": ""}
    for name in ("merge-uac-report.html", "merge-uac-report.pdf", "merge-uac.json", "merge-checks.md"):
        assert (r1 / name).exists(), name
    assert "UAC: ACCEPTED" in (r1 / "merge-checks.md").read_text()
    uac = [c for c in uac_calls(tools) if c[0] == "uac"]
    assert uac and all(c[:3] == ["uac", "run", job_id] and c[4:] == ["--host", f"http://127.0.0.1:{port}",
                                                                      "--format", "pdf,html"] for c in uac)
    gate = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines() if '"gate-result"' in x]
    assert gate and all(e["uac"] == "ACCEPTED" for e in gate)
    pr = project.gh_state()["prs"][str(project.job(job_id)["pr"])]
    [ready] = [c["body"] for c in pr["comments"] if "### Factory: approved, ready to merge" in c["body"]]
    assert "#### Acceptance tests" in ready and "| UAC-1 |" in ready and "| UAC-2 |" in ready
    assert f"factory/jobs/{job_id}/round-1/merge-uac-report.html" in ready


def test_acceptance_failed_uac_fails_the_gate(project, tmp_path):
    job_id, d = job_at_ready(project)
    uacs = [PASSED[0], {"id": "UAC-2", "name": "the page loads", "status": "failed", "proposed": False,
                        "tests": [{"error": "Error: expected 200, got 500\n    at tests/uac/x.spec.ts:4"}]},
            {"id": "UAC-3", "name": "a proposed one", "status": "failed", "proposed": True, "tests": []},
            {"id": "UAC-4", "name": "edited", "status": "passed", "proposed": False, "tests": []}]
    res, checks, _ = gate_with(project, tmp_path, job_id, host="http://127.0.0.1:9", verdict="fail", uacs=uacs,
                               changed=[{"uac": "UAC-4", "kinds": ["criterion"]}], pdf=False)
    assert res.returncode == 1 and "GATE: FAIL" in res.stdout and "acceptance tests NOT ACCEPTED" in res.stdout
    assert checks.startswith("GATE: FAIL") and "UAC: NOT ACCEPTED" in checks
    assert "| UAC-2 | the page loads | failed | Error: expected 200, got 500 |" in checks
    assert "| UAC-3 | a proposed one | not met |" in checks
    assert "| UAC-4 | edited | changed after failing |" in checks
    r1 = d / "round-1"
    assert not (r1 / "uac-report.pdf").exists() and (r1 / "uac-report.html").exists()
    assert "no browser to print the PDF" in json.loads((r1 / "uac.json").read_text())["reason"]
    last = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines() if '"gate-result"' in x][-1]
    assert last["verdict"] == "FAIL" and last["uac"] == "NOT ACCEPTED"


def test_acceptance_text_is_escaped_in_checks(project, tmp_path):
    job_id, d = job_at_ready(project)
    uacs = [{"id": "UAC-1", "name": "a | b <script>alert(1)</script>\nThen `x`", "status": "passed",
             "proposed": False, "tests": []}, PASSED[1]]
    res, checks, _ = gate_with(project, tmp_path, job_id, host="http://127.0.0.1:9", uacs=uacs)
    assert res.returncode == 0, checks
    rows = [line for line in checks.splitlines() if line.startswith("| UAC-")]
    assert len(rows) == 2
    assert rows[0] == "| UAC-1 | a \\| b &lt;script&gt;alert(1)&lt;/script&gt; Then &#96;x&#96; | passed |  |"
    assert "<script>" not in checks


def test_acceptance_needs_a_host(project, tmp_path):
    job_id, d = job_at_ready(project)
    res, checks, tools = gate_with(project, tmp_path, job_id, host=None)
    assert res.returncode == 1 and checks.startswith("GATE: FAIL") and "UAC: ERROR" in checks
    assert "acceptance tests need integrations.qa_review.host" in checks
    assert not [c for c in uac_calls(tools) if c[0] == "uac"]


def test_acceptance_needs_human_without_a_gate_says_so(project, tmp_path):
    uac_project(project, tmp_path, True)
    project.scene(blocked=True)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "needs-human"
    [body] = [c["body"] for c in project.gh_state()["issues"]["1"]["comments"] if "needs a human" in c["body"]]
    assert "#### Acceptance tests\n\nThe acceptance tests didn't run in round 1." in body
