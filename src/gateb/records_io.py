"""Reads the daily state records from a clone of the records repository
(engine design v1.2 §3.1). First-parent history only; nothing is written.

A record counts as intact when exactly one commit touched its path and that commit
added it. Everything else keeps touch_count != 1 and is rejected by build_signals().
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .signals import RecordEntry

RECORD_PATH = re.compile(r"records/(\d{4})/(\d{2})/\1-\2-\d{2}\.json")


class RecordsRepoError(RuntimeError):
    pass


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if p.returncode != 0:
        raise RecordsRepoError("GIT_" + re.sub(r"[^A-Z]", "_", args[0].upper()))
    return p.stdout.decode("utf-8")


def head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def load_entries(repo: Path) -> list[RecordEntry]:
    """Every record file that ever existed, in first-parent order of its first commit."""
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() != "false":
        raise RecordsRepoError("SHALLOW_CLONE")
    log = _git(repo, "log", "--first-parent", "--diff-merges=first-parent", "--reverse",
               "--no-renames", "--name-status", "--format=commit %H", "HEAD")
    first: dict[str, tuple[int, str]] = {}
    touches: dict[str, int] = {}
    index, commit = -1, ""
    for line in log.splitlines():
        if line.startswith("commit "):
            index, commit = index + 1, line[7:]
        elif "\t" in line:
            path = line.split("\t", 1)[1]
            if not RECORD_PATH.fullmatch(path):
                continue
            if path not in first:
                first[path] = (index, commit)
                touches[path] = 0
            touches[path] += 1
    out = []
    for path, (i, sha) in first.items():
        record: object = {}
        if touches[path] == 1:
            try:
                record = json.loads(_git(repo, "show", f"HEAD:{path}"))
            except ValueError:
                record = {}                                    # rejected as SCHEMA
        out.append(RecordEntry(path, i, touches[path], sha, record if isinstance(record, dict) else {}))
    return out
