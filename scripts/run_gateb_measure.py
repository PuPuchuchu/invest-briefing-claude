"""Gate B G4-2: measures the signals whose 20 sessions are complete; stores codes only.

  python scripts/run_gateb_measure.py --records DIR --previous DIR
      plan only: counts of records, signals and due samples, no request is sent
  ... --out FILE --confirm MEASURE
      owner-approved run; writes FILE (new file, outside this and the records repository)

--records   full clone of the records repository (first-parent history is read)
--previous  directory with the result files of earlier runs (*.json; may be empty)

It reads market data, so it never runs in GitHub Actions. The log has counts and codes
only: no level, no category, no event rate (supplement 1, section 1, rule 8).

Exit codes: 0 done (or plan only), 2 error, refused or stopped (then no file is written).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.gateb import outcomes as M  # noqa: E402
from src.gateb import records_io, signals  # noqa: E402
from src.gateb.redact import SafeLog, guarded  # noqa: E402
from src.price.calendar import expected_latest_session, midnight_et_after_session  # noqa: E402
from src.price_providers.calendar_io import DEFAULT_CALENDAR_CSV, load_calendar  # noqa: E402

CONFIRM = "MEASURE"
IDENTITIES = ROOT / "data" / "reference" / "gateb" / "approved_identities.csv"


def used_files() -> list[Path]:
    """Source files of this project that are loaded now, and the reference files they read."""
    mods = [m for n, m in list(sys.modules.items()) if n.split(".")[0] in ("src", "scripts")]
    return sorted({Path(m.__file__).resolve() for m in mods + [sys.modules[__name__]]
                   if getattr(m, "__file__", None)} | {IDENTITIES, DEFAULT_CALENDAR_CSV.resolve()})


def code_sha() -> str:
    """HEAD if it describes the running code, else "".

    1. No tracked file is marked assume-unchanged or skip-worktree, so `git status` sees
       every tracked file, used or not.
    2. `git status` shows no changed and no untracked file. Ignored files may exist.
    3. Every used file is inside this repository and equal to its version in HEAD. This
       finds a loaded file that is ignored or comes from another place.
    """
    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True,
                              check=True).stdout.strip()
    try:
        if any(line[0] != "H" for line in git("ls-files", "-v").splitlines()):
            return ""
        if git("status", "--porcelain", "--untracked-files=all"):
            return ""
        for f in used_files():
            rel = f.relative_to(ROOT).as_posix()               # ValueError: outside
            if git("hash-object", "--", rel) != git("rev-parse", "--verify", f"HEAD:{rel}"):
                return ""
        return git("rev-parse", "HEAD")
    except (subprocess.CalledProcessError, ValueError):
        return ""


def load_signals(records: Path, cal, as_of: date) -> signals.SignalBuild:
    days, d = [], M.BASE_RECORD - timedelta(days=10)
    while d <= as_of:
        if cal.is_trading_day(d):
            days.append(d)
        d += timedelta(days=1)
    return signals.build_signals(records_io.load_entries(records), signals.load_identities(IDENTITIES),
                                 days, M.BASE_RECORD)


def run(args, now: datetime, provider_cls=M.OutcomeProvider) -> int:
    log = SafeLog(sys.stdout)

    def refuse(reason: str) -> int:
        log("MEASURE_REFUSED", reason=reason)
        return 2

    if os.environ.get("GITHUB_ACTIONS"):
        return refuse("GITHUB_ACTIONS")
    records, previous = Path(args.records).resolve(), Path(args.previous).resolve()
    if not previous.is_dir():
        return refuse("PREVIOUS_MISSING")
    cal = load_calendar()
    as_of = expected_latest_session(cal, now, midnight_et_after_session)
    build = load_signals(records, cal, as_of)
    log("RECORDS", used=len(build.used_sessions), **{k: v for k, v in sorted(build.rejected.items())})
    old = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(previous.glob("*.json"))]
    known = M.merge(old)
    due = M.due_samples(build.signals, cal, as_of)
    if not set(known) <= {x.signal.signal_id for x in due}:
        return refuse("STORED_SAMPLE_WITHOUT_SIGNAL")          # records history changed
    todo = [x for x in due if x.signal.signal_id not in known or not M.is_final(known[x.signal.signal_id])]
    log("SAMPLES", as_of=as_of.isoformat(), signals=len(build.signals), due=len(due),
        final=len(due) - len(todo), to_measure=len(todo), requests_min=M.request_estimate(todo))
    if args.confirm != CONFIRM:
        log("MEASURE_PLAN_ONLY")
        return 0
    out = Path(args.out).resolve() if args.out else None
    if out is None or out.exists() or not out.parent.is_dir():
        return refuse("OUT_PATH")
    if any(out.is_relative_to(x) for x in (ROOT, records)):
        return refuse("OUT_IN_PUBLIC_REPO")
    sha = code_sha()
    if not sha:
        return refuse("CODE_CHANGED")
    if not todo:
        log("NOTHING_TO_MEASURE")
        return 0
    if any(r["as_of"] == as_of.isoformat() for r in old):
        return refuse("ALREADY_RUN")                           # one file per session
    p = provider_cls(as_of=as_of, calendar=cal, auth_mode=args.auth.upper())
    try:
        entries = M.measure(p, todo, cal, as_of, log)
    except M.MeasureStopped as exc:
        log("MEASURE_STOPPED", reason=str(exc), requests=p.request_count)
        return 2
    if code_sha() != sha:
        return refuse("CODE_CHANGED")                          # changed while measuring
    rec = M.make_record(entries, as_of, sha, records_io.head(records))
    with open(out, "x", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=True, sort_keys=True, indent=1) + "\n")
    codes = {c: sum(e["excess"] == c for e in entries) for c in M.EXCLUDED}
    log("MEASURE_DONE", samples=len(entries), final=sum(map(M.is_final, entries)),
        requests=p.request_count, VOL_UNAVAILABLE=sum(e["b3"] == "VOL_UNAVAILABLE" for e in entries), **codes)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", required=True)
    ap.add_argument("--previous", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--confirm", default="")
    ap.add_argument("--auth", choices=["proxy", "env"], default="proxy")
    args = ap.parse_args(argv)
    return guarded(lambda: run(args, datetime.now(timezone.utc)), sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
