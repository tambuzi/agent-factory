"""Task sources: where the factory's work comes from (config.json `sources`).

    gh:12          GitHub issue #12            sources.github
    jira:KG-123    Jira ticket                  sources.jira   (Atlassian MCP via the courier, or REST)
    local:<slug>   factory/inbox/<slug>.md      sources.local
    cmd:<ref>      your own script              sources.command

A bare number means a GitHub issue, so `job create 12` keeps working.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from ..common import CONFIG, Refused
from .base import STATES, Source, TaskData  # noqa: F401
from .command import Command
from .github import GitHub
from .jira import Jira
from .local import Local

KINDS = {"gh": ("github", GitHub), "jira": ("jira", Jira), "local": ("local", Local), "cmd": ("command", Command)}
_cache: Dict[str, Source] = {}


def config(kind: str) -> dict:
    section = KINDS[kind][0]
    cfg = dict((CONFIG.get("sources") or {}).get(section) or {})
    if kind == "gh":  # GitHub's labels live at the top level of config.json
        cfg.setdefault("labels", CONFIG.get("labels") or {})
        cfg.setdefault("enabled", True)
    return cfg


def enabled() -> List[str]:
    return [k for k in KINDS if config(k).get("enabled")]


def get(kind: str) -> Source:
    if kind not in KINDS:
        raise Refused(f"unknown task source {kind!r}: use {', '.join(KINDS)}")
    if kind not in _cache:
        _cache[kind] = KINDS[kind][1](config(kind))
    return _cache[kind]


def split(key: str) -> Tuple[str, str]:
    """'jira:KG-1' → ('jira', 'KG-1'); '12' → ('gh', '12')."""
    if key.isdigit():
        return "gh", key
    kind, sep, ref = key.partition(":")
    if not sep or not ref or kind not in KINDS:
        raise Refused(f"bad task key {key!r}: use gh:<n>, jira:<KEY-1>, local:<slug> or cmd:<ref>")
    return kind, ref


def normalize(key: str) -> str:
    kind, ref = split(key)
    return f"{kind}:{ref}"


def for_key(key: str) -> Tuple[Source, str]:
    kind, ref = split(key)
    if kind not in enabled():
        raise Refused(f"task source {KINDS[kind][0]!r} is disabled in config.json")
    return get(kind), ref
