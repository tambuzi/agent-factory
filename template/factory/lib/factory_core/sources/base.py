"""What every task source provides. A source is where tasks come from and where the
factory talks back: GitHub issues, Jira tickets, a local inbox, or any command.

Code always leaves as a GitHub PR; only the conversation about the task lives in the source.

Keys are source-qualified: `gh:12`, `jira:KG-123`, `local:dark-mode`, `cmd:<id>`.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

# The states the factory reports back to a source. Each source maps them to its own
# labels / statuses / files.
STATES = ("started", "needs-info", "needs-human", "approved", "rejected", "done")


class TaskData:
    def __init__(self, key: str, title: str, body: str, author: str, url: str, open: bool,
                 queued: bool, comments: List[dict]):
        # comments: [{"who": str, "body": str, "at": str, "factory": bool, "trusted": bool}],
        # plus "url" (the comment's own link) when the source has one
        self.key, self.title, self.body, self.author, self.url = key, title, body, author, url
        self.open, self.queued, self.comments = open, queued, comments


class Source:
    name = "?"
    marker = "[agent-factory]"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    # -- reading --------------------------------------------------------------

    def list_ready(self) -> List[Tuple[str, str]]:
        """(ref, title) of open tasks marked for the factory."""
        raise NotImplementedError

    def fetch(self, ref: str) -> TaskData:
        raise NotImplementedError

    # -- writing back -----------------------------------------------------------

    def comment(self, ref: str, body: str) -> None:
        """Post as the factory (marked, so it isn't mistaken for a reply)."""
        raise NotImplementedError

    def reply(self, ref: str, body: str) -> None:
        """Post an answer on the author's behalf (the operator relaying it)."""
        raise NotImplementedError

    def mark(self, ref: str, state: str) -> None:
        raise NotImplementedError

    # -- linking the PR -------------------------------------------------------

    def pr_link(self, ref: str, partial: bool = False) -> str:
        """Line for the PR body that links it to the task. partial: the PR builds only part of
        it (intake rescoped the task), so merging it must not close the task."""
        return f"Task: {self.name}:{ref}"

    def pr_title_prefix(self, ref: str) -> str:
        return ""

    # -- sync -----------------------------------------------------------------

    def needs_courier(self) -> Optional[str]:
        """Why a courier agent must sync this source now, or None."""
        return None

    def watch(self, refs: List[str]) -> None:
        """Refs of unfinished jobs, so a courier keeps them fresh."""

    # -- shared helpers ---------------------------------------------------------

    def is_factory(self, body: str) -> bool:
        return body.lstrip().startswith(self.marker)

    def strip_marker(self, body: str) -> str:
        b = body.lstrip()
        return b[len(self.marker):].lstrip("\n") if b.startswith(self.marker) else body

    @staticmethod
    def replied_since_question(data: TaskData) -> bool:
        """True when a trusted, non-factory comment came after the factory's last comment."""
        asked, replied = False, False
        for c in data.comments:
            if c["factory"]:
                asked, replied = True, False
            elif asked and c["trusted"]:
                replied = True
        return replied


def state_labels(cfg_labels: Dict[str, str]) -> Dict[str, Optional[str]]:
    """Factory state → the label that shows it (None = no label)."""
    return {"started": None, "needs-info": cfg_labels.get("needs_info"),
            "needs-human": cfg_labels.get("needs_human"), "approved": cfg_labels.get("approved"),
            "rejected": None, "done": None}


def label_change(current: List[str], cfg_labels: Dict[str, str], state: str) -> Tuple[List[str], List[str]]:
    """(add, remove) so the task shows exactly `state`. Rejected also leaves the queue."""
    marks = state_labels(cfg_labels)
    want = marks.get(state)
    state_set = {l for l in marks.values() if l}
    remove = [l for l in current if l in state_set and l != want]
    if state == "rejected" and cfg_labels.get("queue") in current:
        remove.append(cfg_labels["queue"])
    add = [want] if want and want not in current else []
    return add, remove
