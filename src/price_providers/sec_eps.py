"""
Read diluted-EPS facts and cover-page shares from an already cached SEC
CompanyFacts JSON file (written by scripts/run_fundamentals_batch.py into
its --raw-dir as "{TICKER}_companyfacts.json").

No network access, no writes, no logging, never touches the protected SEC
history module. Only us-gaap:EarningsPerShareDiluted (unit USD/shares,
forms 10-Q / 10-K and their amendments) and dei:EntityCommonStockShares-
Outstanding are read. Values are parsed as Decimal; malformed values fail
the whole ticker (EPS_SOURCE_MALFORMED). EPS reported under any unit other
than USD/shares fails closed (EPS_UNIT_MISMATCH). The file is accepted
only when its CompanyFacts `cik` equals the CIK that
data/reference/security_identity.csv assigns to the ticker
(EPS_SOURCE_IDENTITY_MISMATCH otherwise, including unknown tickers).
"""

from __future__ import annotations

import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from src.price.schema import Reason
from src.price.valuation import EPS_CONCEPT_DILUTED, EPS_UNIT, EpsFact, SharesFact

FORMS = frozenset({"10-Q", "10-K", "10-Q/A", "10-K/A"})
CACHE_FILENAME = "{ticker}_companyfacts.json"
IDENTITY_CSV = Path(__file__).resolve().parents[2] / "data" / "reference" / "security_identity.csv"


class EpsSourceError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _dec(v: object) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, Decimal)):
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
    d = Decimal(v)
    if not d.is_finite():
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
    return d


def _date(v: object) -> date:
    if not isinstance(v, str):
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED) from None


def _opt_int(v: object) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def parse_companyfacts(cf: object) -> tuple[list[EpsFact], list[SharesFact]]:
    if not isinstance(cf, dict) or not isinstance(cf.get("facts"), dict):
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
    gaap = cf["facts"].get("us-gaap", {})
    concept = gaap.get(EPS_CONCEPT_DILUTED) if isinstance(gaap, dict) else None
    eps: list[EpsFact] = []
    if concept is not None:
        units = concept.get("units") if isinstance(concept, dict) else None
        if not isinstance(units, dict):
            raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
        for unit, rows in units.items():
            if not isinstance(rows, list):
                raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
            rows = [r for r in rows if isinstance(r, dict) and r.get("form") in FORMS]
            if rows and unit != EPS_UNIT:
                raise EpsSourceError(Reason.EPS_UNIT_MISMATCH)
            for r in rows:
                if "start" not in r:
                    continue                      # instants are not EPS periods
                accn = r.get("accn")
                if not isinstance(accn, str) or not accn:
                    raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED)
                eps.append(EpsFact(start=_date(r["start"]), end=_date(r.get("end")),
                                   value=_dec(r.get("val")), filed=_date(r.get("filed")),
                                   accession=accn, form=r["form"], unit=unit,
                                   concept=EPS_CONCEPT_DILUTED, fy=_opt_int(r.get("fy")),
                                   fp=r.get("fp") if isinstance(r.get("fp"), str) else None))
    shares: list[SharesFact] = []
    dei = cf["facts"].get("dei", {})
    sh = dei.get("EntityCommonStockSharesOutstanding") if isinstance(dei, dict) else None
    if isinstance(sh, dict) and isinstance(sh.get("units"), dict):
        rows = sh["units"].get("shares", [])
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or r.get("form") not in FORMS:
                continue
            try:
                # every row is passed on; PIT filtering, amendment selection and
                # conflict detection (e.g. multi-class values) happen in
                # valuation.check_split_basis, never here
                shares.append(SharesFact(_date(r.get("end")), _dec(r.get("val")),
                                         _date(r.get("filed"))))
            except EpsSourceError:
                continue                          # cover shares are optional evidence
    return eps, shares


def load_ticker_ciks(path: Path = IDENTITY_CSV) -> dict[str, Optional[int]]:
    """ticker -> CIK from the repository identity reference
    (data/reference/security_identity.csv). A ticker listed with two
    different CIKs maps to None (ambiguous -> identity check fails)."""
    out: dict[str, Optional[int]] = {}
    with Path(path).open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            t, c = (row.get("ticker") or "").strip().upper(), (row.get("cik") or "").strip()
            if not t or not c.isdigit():
                continue
            cik = int(c)
            out[t] = cik if out.get(t, cik) == cik else None
    return out


def _check_identity(cf: object, expected_cik: Optional[int]) -> None:
    if expected_cik is None or not isinstance(cf, dict):
        raise EpsSourceError(Reason.EPS_SOURCE_IDENTITY_MISMATCH)
    got = cf.get("cik")
    if isinstance(got, bool):
        raise EpsSourceError(Reason.EPS_SOURCE_IDENTITY_MISMATCH)
    if isinstance(got, str) and got.strip().isdigit():
        got = int(got)
    if not isinstance(got, int) or got != expected_cik:
        raise EpsSourceError(Reason.EPS_SOURCE_IDENTITY_MISMATCH)


def load_eps_source(raw_dir: Path, ticker: str, expected_cik: Optional[int]
                    ) -> tuple[list[EpsFact], list[SharesFact]]:
    """Cache file for `ticker`, accepted only if its CompanyFacts `cik`
    equals the CIK the identity reference assigns to `ticker`."""
    path = Path(raw_dir) / CACHE_FILENAME.format(ticker=ticker)
    if not path.is_file():
        raise EpsSourceError(Reason.EPS_SOURCE_MISSING)
    try:
        with path.open(encoding="utf-8") as f:
            cf = json.load(f, parse_float=Decimal)
    except (OSError, ValueError):
        raise EpsSourceError(Reason.EPS_SOURCE_MALFORMED) from None
    _check_identity(cf, expected_cik)
    return parse_companyfacts(cf)
