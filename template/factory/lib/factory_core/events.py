"""The job's event log: factory/jobs/<job-id>/events.jsonl, one JSON object per line.

The scripts append to it (`jobs.advance`, `factory/bin/agent`, `factory/bin/gate`, the
comment, `/factory` command, feedback and notify paths) and the dashboard reads it for
the job dialog's timeline. Each line goes out in one `os.write` on an O_APPEND file, so
no lock is needed and a reader never sees half a line. It is best effort: a failed write
prints one line to stderr and never stops the factory.
"""

from __future__ import annotations

import json
import os
import re
import sys

from .common import job_dir, now

TYPE = re.compile(r"[a-z][a-z0-9-]*")
RESERVED = ("at", "type", "job")
MAX_TEXT = 500


def _cap(value):
    return value[:MAX_TEXT] if isinstance(value, str) else value


def append(job_id: str, type: str, /, **fields) -> None:
    """Append one event to the job's events.jsonl. Never takes the job lock, never raises."""
    try:
        if not TYPE.fullmatch(type):
            raise ValueError(f"bad event type {type!r}")
        event = {"at": now(), "type": type, "job": job_id}
        event.update({k: _cap(v) for k, v in fields.items() if k not in RESERVED})
        line = (json.dumps(event) + "\n").encode()
        fd = os.open(str(job_dir(job_id) / "events.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except Exception as e:  # the log must never fail the job
        print(f"events: {type!r} for {job_id}: {e.__class__.__name__}: {e}", file=sys.stderr)
