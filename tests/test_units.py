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
}))
""")
    a = json.loads(out)
    c = a["claude"]
    assert c[:4] == ["claude", "-p", "--agent", "reviewer-code"]
    assert "--output-format" in c and c[c.index("--model") + 1] == "haiku"
    assert c[-2:] == ["--", "PROMPT"] and "Bash" in c and "Edit" not in c
    assert a["claude_resume"][a["claude_resume"].index("--resume") + 1] == "sid-1"
    k = a["kiro"]
    assert k[:5] == ["kiro-cli", "chat", "--no-interactive", "--agent", "factory-builder"]
    assert "--resume" in k and "--model" not in k, "unmapped Claude alias isn't passed to Kiro"
    assert k[-2:] == ["--", "PROMPT"]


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
    port = 5100 + 10 * int(job_id.split("-")[0]) + 5
    assert checks.startswith("GATE: PASS"), checks + (d / "round-1" / "serve.log").read_text()
    assert f"http://127.0.0.1:{port} said job {job_id}" in checks
    import socket
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0, "the app is stopped after the gate"


def test_gate_fails_when_the_local_app_doesnt_start(project, tmp_path):
    serve_project(project, tmp_path, "#!/usr/bin/env bash\necho boom >&2\nexit 3\n")
    project.add_issue(1)
    project.bin("run", "--issue", "1", check=False)
    d = project.root / "factory" / "jobs" / project.jobs()[0]
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith("GATE: FAIL") and "serve.sh exited with 3" in checks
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
