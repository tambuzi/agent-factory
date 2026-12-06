"""Close the loop: turn what a job had to correct into lessons for the next jobs.

`retro(job)` writes retro.md deterministically from the job's files: every gate
failure, every VERDICT: CHANGES finding, the human's feedback and the escalation.
When there is at least one correction, the orchestrator spawns the `learner` agent,
which writes lessons to agenticOS (project memory) or, without it, to the factory's
local lessons file that every later job's context.md includes.
"""

from __future__ import annotations

from pathlib import Path
from typing import List

from . import integrations
from .common import first_line, job_dir, section, write_atomic


def corrections(job: dict) -> List[str]:
    d = job_dir(job["id"])
    out: List[str] = []
    for rd in sorted(d.glob("round-*"), key=lambda p: int(p.name.split("-")[1])):
        n = rd.name.split("-")[1]
        for name in ("checks.md", "merge-checks.md"):
            if first_line(rd / name) == "GATE: FAIL":
                summary = section(rd / name, "Summary") or ""
                out.append(f"### Round {n}: gate failed ({name})\n\n{summary}")
        for review in sorted(rd.glob("review-*.md")):
            if first_line(review) == "VERDICT: CHANGES":
                findings = section(review, "Findings") or "(no findings section)"
                out.append(f"### Round {n}: {review.stem} asked for changes\n\n{findings}")
    for fb in sorted(d.glob("feedback-*.md")):
        out.append(f"### Human feedback ({fb.name})\n\n{fb.read_text().strip()}")
    if first_line(d / "decision.md") == "ESCALATE":
        out.append(f"### Escalated\n\n{section(d / 'decision.md', 'Why') or ''}")
    if (d / "rejection.md").exists():
        out.append(f"### Rejected by a human\n\n{(d / 'rejection.md').read_text().strip()}")
    return out


def retro(job: dict) -> Path:
    items = corrections(job)
    head = (f"CORRECTIONS: {len(items)}\nOUTCOME: {job['stage']}\n\n# Retro: {job['title']}\n\n"
            "What this job had to correct before it ended. The learner turns patterns here into\n"
            "lessons: one trigger and one action each, only when they would help a future job.\n\n")
    body = "\n\n".join(items) if items else "Nothing was corrected: the first build passed the gate and every review."
    path = job_dir(job["id"]) / "retro.md"
    write_atomic(path, head + body + "\n")
    return path


def append_local_lessons(job_id: str, lessons_md: str) -> None:
    """Fallback store when agenticOS isn't available."""
    path = integrations.LESSONS_FALLBACK
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(f"\n<!-- {job_id} -->\n{lessons_md.strip()}\n")
