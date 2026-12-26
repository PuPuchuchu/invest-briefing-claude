"""Gate B G4-1 data probe. Prints codes, counts and dates only; writes no file.

  python scripts/run_gateb_probe.py                    # plan only, no request is sent
  python scripts/run_gateb_probe.py --confirm PROBE    # owner-approved run

It reads market data, so it never runs in GitHub Actions, and a real run needs
--confirm PROBE. At least 47 requests, about ten minutes at the documented five requests per minute; do
not run it together with the daily briefing, which uses the same limit.

Exit codes: 0 all checks passed (or plan only), 1 a check failed, 2 error or refused.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.gateb import probe  # noqa: E402
from src.gateb.redact import SafeLog, guarded  # noqa: E402
from src.price.calendar import expected_latest_session, midnight_et_after_session  # noqa: E402
from src.price_providers.calendar_io import load_calendar  # noqa: E402
from src.price_providers.massive_dividends import MassiveDividendProvider  # noqa: E402

CONFIRM = "PROBE"
UNIVERSE_SIZE = 21
MEMBERSHIP = ROOT / "data" / "reference" / "universe_membership.csv"


def universe() -> list[str]:
    with MEMBERSHIP.open(encoding="utf-8", newline="") as f:
        return sorted({r["ticker"] for r in csv.DictReader(f)
                       if r["universe_type"] == "WATCHLIST" and r["membership_status"] == "ACTIVE"})


def run(args, now: datetime, provider_cls=MassiveDividendProvider) -> int:
    log = SafeLog(sys.stdout)
    if os.environ.get("GITHUB_ACTIONS"):
        log("PROBE_REFUSED", reason="GITHUB_ACTIONS")
        return 2
    names = universe()
    if len(names) != UNIVERSE_SIZE:
        log("PROBE_REFUSED", reason="UNIVERSE_SIZE", tickers=len(names))
        return 2
    cal = load_calendar()
    as_of = expected_latest_session(cal, now, midnight_et_after_session)
    plan = probe.make_plan(as_of, names, cal)
    if args.confirm != CONFIRM:
        log("PROBE_PLAN_ONLY", as_of=as_of.isoformat(), tickers=len(plan.tickers),
            requests_min=probe.request_estimate(plan),
            bars_from=plan.margin_start.isoformat(),
            first_sample_measurable_until=plan.measurable_until.isoformat())
        return 0
    p = provider_cls(as_of=as_of, calendar=cal, auth_mode=args.auth.upper())
    return 0 if probe.run_probe(p, cal, plan, log) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--confirm", default="")
    ap.add_argument("--auth", choices=["proxy", "env"], default="proxy")
    args = ap.parse_args(argv)
    return guarded(lambda: run(args, datetime.now(timezone.utc)), sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
