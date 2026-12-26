"""State records -> Gate B signals (pre-registration §1; design v1.2 §3).

Pure functions. Inputs are parsed record dicts plus their position in the
records repository's first-parent history; git access is the caller's job.
Records carry no price values, so signals carry none either.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterable, Optional, Sequence

from . import constants as C

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
IDENTITY_FIELDS = ("code_sha", "prompt_sha256", "prompt_version",
                   "state_schema_version", "thresholds_version")


class IdentityListError(ValueError):
    pass


@dataclass(frozen=True)
class ApprovedIdentity:
    code_sha: str
    prompt_sha256: str
    prompt_version: str
    state_schema_version: str
    thresholds_version: str
    approved_from: date
    approved_to: Optional[date]   # exclusive; None = open

    def matches(self, identity: dict) -> bool:
        return all(identity.get(f) == getattr(self, f) for f in IDENTITY_FIELDS)

    def covers(self, d: date) -> bool:
        return self.approved_from <= d and (self.approved_to is None or d < self.approved_to)


def parse_identities(rows: Iterable[dict]) -> list[ApprovedIdentity]:
    out = []
    for r in rows:
        if not _SHA40.match(r.get("code_sha", "")):
            raise IdentityListError("code_sha must be 40 lowercase hex characters")
        if not _SHA64.match(r.get("prompt_sha256", "")):
            raise IdentityListError("prompt_sha256 must be 64 lowercase hex characters")
        for f in ("prompt_version", "state_schema_version", "thresholds_version"):
            if not r.get(f):
                raise IdentityListError(f"{f} is required")
        try:
            start = date.fromisoformat(r["approved_from"])
            end = date.fromisoformat(r["approved_to"]) if r.get("approved_to") else None
        except (KeyError, ValueError) as exc:
            raise IdentityListError("bad approval dates") from exc
        if end is not None and end <= start:
            raise IdentityListError("approved_to must be after approved_from")
        out.append(ApprovedIdentity(r["code_sha"], r["prompt_sha256"], r["prompt_version"],
                                    r["state_schema_version"], r["thresholds_version"],
                                    start, end))
    for i, a in enumerate(out):
        for b in out[i + 1:]:
            a_end = a.approved_to or date.max
            b_end = b.approved_to or date.max
            if a.approved_from < b_end and b.approved_from < a_end:
                raise IdentityListError("approval periods overlap")
    return out


def load_identities(path: Path) -> list[ApprovedIdentity]:
    with open(path, newline="", encoding="utf-8") as f:
        return parse_identities(csv.DictReader(f))


@dataclass(frozen=True)
class RecordEntry:
    """One record file as found in the records repository."""
    path: str
    first_parent_index: int      # position of the adding commit in first-parent order
    touch_count: int             # commits in history that touched this path
    commit: str
    record: dict


@dataclass
class Signal:
    signal_id: str
    ticker: str
    direction: str
    signal_date: str
    price_session: str
    previous_level: object
    current_level: int
    signal_kind: str
    gap_trading_days: int
    comparison_group: str
    level_range_lower_bound: bool
    m01_applied: bool
    run_id: str
    record_commit: str


@dataclass
class SignalBuild:
    signals: list = field(default_factory=list)
    rejected: dict = field(default_factory=dict)   # reason -> count
    used_sessions: list = field(default_factory=list)


def _reject(b: SignalBuild, reason: str) -> None:
    b.rejected[reason] = b.rejected.get(reason, 0) + 1


def _group(level: int) -> str:
    if level >= 2:
        return C.GROUP_HIGH
    return C.GROUP_ONE if level == 1 else C.GROUP_ZERO


def _m01(side: dict) -> bool:
    for adj in side.get("adjustments") or []:
        rid = adj.get("rule_id") if isinstance(adj, dict) else adj
        if rid == "M-01":
            return True
    return False


def build_signals(entries: Sequence[RecordEntry], identities: Sequence[ApprovedIdentity],
                  trading_days: Sequence[date], gate_a_day1: date) -> SignalBuild:
    """Select canonical records and derive signals for both directions."""
    out = SignalBuild()
    tindex = {d: i for i, d in enumerate(trading_days)}
    chosen: dict = {}   # price_session -> entry
    for e in sorted(entries, key=lambda x: x.first_parent_index):
        rec = e.record
        if e.touch_count != 1:
            _reject(out, "RECORD_MODIFIED")
            continue
        if rec.get("schema_version") != "daily_state_record_v1":
            _reject(out, "SCHEMA")
            continue
        try:
            ev = date.fromisoformat(rec["evaluation_date"])
        except (KeyError, ValueError):
            _reject(out, "SCHEMA")
            continue
        if not e.path.endswith(f"{ev.isoformat()}.json"):
            _reject(out, "PATH_DATE_MISMATCH")
            continue
        if ev < gate_a_day1:
            _reject(out, "BEFORE_DAY1")
            continue
        ident = rec.get("identity") or {}
        match = [a for a in identities if a.matches(ident)]
        if not match:
            _reject(out, "IDENTITY_NOT_APPROVED")
            continue
        if not any(a.covers(ev) for a in match):
            _reject(out, "IDENTITY_OUT_OF_PERIOD")
            continue
        sessions = {(s.get("as_of") or {}).get("price_session") for s in rec.get("states", [])}
        if len(sessions) != 1 or None in sessions:
            _reject(out, "SESSION_INCONSISTENT")
            continue
        try:
            sess = date.fromisoformat(sessions.pop())
        except ValueError:
            _reject(out, "SESSION_INCONSISTENT")
            continue
        if sess not in tindex:
            _reject(out, "SESSION_NOT_TRADING_DAY")
            continue
        if sess in chosen:
            _reject(out, "DUPLICATE_SESSION")
            continue
        chosen[sess] = e

    sessions_sorted = sorted(chosen)
    out.used_sessions = [s.isoformat() for s in sessions_sorted]
    prev: dict = {}   # (ticker, direction) -> (level, session)
    first_session = sessions_sorted[0] if sessions_sorted else None
    for sess in sessions_sorted:
        e = chosen[sess]
        rec = e.record
        for st in rec["states"]:
            ticker = st.get("ticker")
            for direction, key in (("BUY", "buy"), ("SELL", "sell")):
                side = st.get(key) or {}
                lvl = side.get("level") if st.get("status") == "EVALUATED" else None
                if lvl is not None and lvl not in (0, 1, 2, 3):
                    lvl = None
                k = (ticker, direction)
                p = prev.get(k)
                prev[k] = (lvl if lvl is not None else "UNDETERMINED", sess)
                if lvl is None:
                    continue
                if p is None:
                    prev_level, gap = ("NONE", 0)
                else:
                    prev_level = p[0]
                    gap = tindex[sess] - tindex[p[1]] - 1
                if p is not None and prev_level == lvl:
                    continue
                if sess == first_session and p is None:
                    kind = "START"
                elif prev_level in ("UNDETERMINED", "NONE"):
                    kind = "RECOVERY"
                elif gap > 0:
                    kind = "POST_GAP"
                else:
                    kind = "CHANGE"
                out.signals.append(Signal(
                    signal_id=f"{ticker}:{direction}:{sess.isoformat()}",
                    ticker=ticker, direction=direction,
                    signal_date=rec["evaluation_date"], price_session=sess.isoformat(),
                    previous_level=prev_level, current_level=lvl, signal_kind=kind,
                    gap_trading_days=gap, comparison_group=_group(lvl),
                    level_range_lower_bound=bool(side.get("level_is_lower_bound")),
                    m01_applied=_m01(side), run_id=rec.get("run_id", ""),
                    record_commit=e.commit))
    return out
