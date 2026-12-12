"""Value-free state record (B8 subset) with an explicit allow-list check.

Every key, type and value of a state and of the daily record is checked
against an allow-list immediately before serialization (design v1.2 §9).
Numbers are allowed only as buy/sell levels and level ranges (integers
0..3). Anything else -- an unknown key, a float, a free-text string --
raises ``ForbiddenContent`` and nothing is written.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any, Mapping

from . import constants as C


class ForbiddenContent(ValueError):
    """Output failed the allow-list check; it must not be stored."""


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_RULE = re.compile(r"^[BS]-\d{2}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PROMPT_VERSION = re.compile(r"^daily_v\d+(\.\d+)*$")
_REASON = re.compile(r"^(%s)(:[A-Za-z0-9_.]+)?$" % "|".join(C.REASON_CATEGORIES))
_EXCLUDED = re.compile(r"^(%s):(INPUT_WITHHELD|INPUT_CONTRACT_MISMATCH|PERIOD_END_MISSING|"
                       r"FILING_STALE|COMPARABILITY_EXCLUDED)$" % "|".join(C.GROWTH_METRICS))
_PERIOD_KEYS = set(C.GROWTH_METRICS) | {"quality_flow"}
_EXPANDED = {"valuation", "trend", "rsi"}


def _fail(path: str, why: str) -> None:
    raise ForbiddenContent(f"{path}: {why}")


def _keys(obj: Any, path: str, expected: set) -> None:
    if not isinstance(obj, dict):
        _fail(path, "not an object")
    if set(obj) != expected:
        _fail(path, f"keys {sorted(set(obj) ^ expected)} not allowed/missing")


def _str(v: Any, path: str, allowed=None, rx=None, nullable=False) -> None:
    if v is None and nullable:
        return
    if not isinstance(v, str):
        _fail(path, "not a string")
    if allowed is not None and v not in allowed:
        _fail(path, f"value {v!r} not in allow-list")
    if rx is not None and not rx.match(v):
        _fail(path, f"value {v!r} does not match {rx.pattern}")


def _strlist(v: Any, path: str, allowed=None, rx=None, sorted_unique=True) -> None:
    if not isinstance(v, list):
        _fail(path, "not a list")
    for i, x in enumerate(v):
        _str(x, f"{path}[{i}]", allowed=allowed, rx=rx)
    if sorted_unique and v != sorted(set(v)):
        _fail(path, "not sorted/unique")


def _level(v: Any, path: str, nullable: bool) -> None:
    if v is None and nullable:
        return
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 3:
        _fail(path, "level must be an integer 0..3")


def _side(obj: Any, path: str, labels: Mapping[int, str]) -> None:
    _keys(obj, path, {"level", "label", "rule_id", "applicable_rule_ids", "limiting_rule_ids",
                      "level_range", "level_is_lower_bound", "expanded_inputs",
                      "adjustments"})
    undetermined = obj["level"] is None
    _level(obj["level"], f"{path}.level", nullable=True)
    _str(obj["label"], f"{path}.label", allowed=set(labels.values()) | {C.UNDETERMINED})
    if undetermined != (obj["label"] == C.UNDETERMINED):
        _fail(f"{path}.label", "label/level mismatch")
    if not undetermined and obj["label"] != labels[obj["level"]]:
        _fail(f"{path}.label", "label does not match level")
    _str(obj["rule_id"], f"{path}.rule_id", rx=_RULE, nullable=True)
    _strlist(obj["applicable_rule_ids"], f"{path}.applicable_rule_ids", rx=_RULE)
    _strlist(obj["limiting_rule_ids"], f"{path}.limiting_rule_ids", rx=_RULE)
    rng = obj["level_range"]
    if rng is None:
        if not undetermined:
            _fail(f"{path}.level_range", "missing")
    else:
        if not isinstance(rng, list) or len(rng) != 2:
            _fail(f"{path}.level_range", "must be [min, max]")
        _level(rng[0], f"{path}.level_range[0]", nullable=False)
        _level(rng[1], f"{path}.level_range[1]", nullable=False)
        if rng[0] != obj["level"] or rng[1] < rng[0]:
            _fail(f"{path}.level_range", "inconsistent with level")
    if not isinstance(obj["level_is_lower_bound"], bool):
        _fail(f"{path}.level_is_lower_bound", "not a bool")
    _strlist(obj["expanded_inputs"], f"{path}.expanded_inputs", allowed=_EXPANDED,
             sorted_unique=False)
    _strlist(obj["adjustments"], f"{path}.adjustments", allowed=set(C.ADJUSTMENT_CODES))
    if obj["adjustments"] and (undetermined or labels is C.SELL_LABELS):
        _fail(f"{path}.adjustments", "regime adjustments apply to evaluated buy levels only")


def validate_state(state: Any) -> None:
    p = "state"
    _keys(state, p, {"schema_version", "thresholds_version", "ticker", "evaluation_date",
                     "status", "blockers", "pillars", "buy", "sell", "conflicts",
                     "confidence", "as_of"})
    _str(state["schema_version"], f"{p}.schema_version", allowed={C.STATE_SCHEMA_VERSION})
    _str(state["thresholds_version"], f"{p}.thresholds_version", allowed={C.THRESHOLDS_VERSION})
    _str(state["ticker"], f"{p}.ticker", rx=_TICKER)
    _str(state["evaluation_date"], f"{p}.evaluation_date", rx=_DATE)
    _str(state["status"], f"{p}.status", allowed={"EVALUATED", C.UNDETERMINED})
    _strlist(state["blockers"], f"{p}.blockers", allowed=set(C.BLOCKER_CODES))
    if (state["status"] == C.UNDETERMINED) != bool(state["blockers"]):
        _fail(f"{p}.status", "status/blockers mismatch")

    pl = state["pillars"]
    _keys(pl, f"{p}.pillars", {"quality", "growth", "fundamentals", "valuation", "trend",
                               "rsi", "regime"})
    for name, allowed in (("quality", C.PILLAR_READINGS), ("fundamentals", C.PILLAR_READINGS),
                          ("trend", C.TREND_READINGS), ("rsi", C.RSI_READINGS)):
        _keys(pl[name], f"{p}.pillars.{name}", {"raw_state"})
        _str(pl[name]["raw_state"], f"{p}.pillars.{name}.raw_state", allowed=set(allowed))
    rg = pl["regime"]
    _keys(rg, f"{p}.pillars.regime", {"raw_state", "rule_id", "index_trend", "breadth"})
    _str(rg["raw_state"], f"{p}.pillars.regime.raw_state", allowed=set(C.REGIME_READINGS))
    _str(rg["rule_id"], f"{p}.pillars.regime.rule_id", allowed=set(C.REGIME_RULES), nullable=True)
    _str(rg["index_trend"], f"{p}.pillars.regime.index_trend", allowed=set(C.TREND_READINGS))
    _str(rg["breadth"], f"{p}.pillars.regime.breadth", allowed=set(C.BREADTH_READINGS))
    _keys(pl["growth"], f"{p}.pillars.growth", {"raw_state", "excluded"})
    _str(pl["growth"]["raw_state"], f"{p}.pillars.growth.raw_state", allowed=set(C.PILLAR_READINGS))
    _strlist(pl["growth"]["excluded"], f"{p}.pillars.growth.excluded", rx=_EXCLUDED)
    _keys(pl["valuation"], f"{p}.pillars.valuation", {"raw_state", "basis", "band_set"})
    _str(pl["valuation"]["raw_state"], f"{p}.pillars.valuation.raw_state", allowed=set(C.V_READINGS))
    _str(pl["valuation"]["basis"], f"{p}.pillars.valuation.basis", allowed=set(C.V_BASIS_VALUES))
    _str(pl["valuation"]["band_set"], f"{p}.pillars.valuation.band_set",
         allowed=set(C.PE_BANDS) | {"NONE"})

    _side(state["buy"], f"{p}.buy", C.BUY_LABELS)
    _side(state["sell"], f"{p}.sell", C.SELL_LABELS)
    _strlist(state["conflicts"], f"{p}.conflicts", allowed=set(C.CONFLICT_CODES))

    conf = state["confidence"]
    _keys(conf, f"{p}.confidence", {"level", "reasons"})
    _str(conf["level"], f"{p}.confidence.level",
         allowed=set(C.CONFIDENCE_LEVELS) | {C.CONFIDENCE_INSUFFICIENT})
    _strlist(conf["reasons"], f"{p}.confidence.reasons", rx=_REASON)

    aso = state["as_of"]
    _keys(aso, f"{p}.as_of", {"price_session", "period_ends"})
    _str(aso["price_session"], f"{p}.as_of.price_session", rx=_DATE, nullable=True)
    pe = aso["period_ends"]
    if not isinstance(pe, dict) or not set(pe) <= _PERIOD_KEYS:
        _fail(f"{p}.as_of.period_ends", "keys not allowed")
    for k, v in pe.items():
        _str(v, f"{p}.as_of.period_ends.{k}", rx=_DATE)


def build_record(*, run_id: str, evaluation_date: str, code_sha: str, prompt_version: str,
                 prompt_sha256: str, states: list) -> dict:
    return {
        "schema_version": C.RECORD_SCHEMA_VERSION,
        "run_id": run_id,
        "evaluation_date": evaluation_date,
        "identity": {
            "code_sha": code_sha,
            "prompt_version": prompt_version,
            "prompt_sha256": prompt_sha256,
            "thresholds_version": C.THRESHOLDS_VERSION,
            "state_schema_version": C.STATE_SCHEMA_VERSION,
        },
        "states": sorted(states, key=lambda s: s.get("ticker", "")),
    }


def validate_record(record: Any) -> None:
    p = "record"
    _keys(record, p, {"schema_version", "run_id", "evaluation_date", "identity", "states"})
    _str(record["schema_version"], f"{p}.schema_version", allowed={C.RECORD_SCHEMA_VERSION})
    _str(record["run_id"], f"{p}.run_id", rx=_RUN_ID)
    _str(record["evaluation_date"], f"{p}.evaluation_date", rx=_DATE)
    ident = record["identity"]
    _keys(ident, f"{p}.identity", {"code_sha", "prompt_version", "prompt_sha256",
                                   "thresholds_version", "state_schema_version"})
    _str(ident["code_sha"], f"{p}.identity.code_sha", rx=_SHA40)
    _str(ident["prompt_version"], f"{p}.identity.prompt_version", rx=_PROMPT_VERSION)
    _str(ident["prompt_sha256"], f"{p}.identity.prompt_sha256", rx=_SHA256)
    _str(ident["thresholds_version"], f"{p}.identity.thresholds_version",
         allowed={C.THRESHOLDS_VERSION})
    _str(ident["state_schema_version"], f"{p}.identity.state_schema_version",
         allowed={C.STATE_SCHEMA_VERSION})
    states = record["states"]
    if not isinstance(states, list):
        _fail(f"{p}.states", "not a list")
    tickers = []
    for i, s in enumerate(states):
        validate_state(s)
        if s["evaluation_date"] != record["evaluation_date"]:
            _fail(f"{p}.states[{i}]", "evaluation_date differs from record")
        tickers.append(s["ticker"])
    if tickers != sorted(set(tickers)):
        _fail(f"{p}.states", "tickers not sorted/unique")


def serialize_record(record: Any) -> str:
    """Validate, then serialize deterministically. Raises before any output."""
    validate_record(record)
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def write_record(record: Any, path: str) -> None:
    """Validate and write owner-only (0600), atomically; never overwrite."""
    text = serialize_record(record)
    if os.path.exists(path):
        raise FileExistsError(path)
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state_record_")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.link(tmp, path)          # fails if path appeared meanwhile
    finally:
        os.unlink(tmp)
