"""Gate B G2b runner (pre-registration v6.9 final). Synthetic data only.

  cal-plan   [--n-jobs 228]                     -> matrix JSON on stdout
             (228 recommended: one task per job; jobs still queue under the
              account's concurrency limit, 228 simultaneous runners are not assumed)
  cal-run    --job J --n-jobs N --out-dir D     -> one file per candidate cell
  cal-merge  --in-dir D --out cal.json --runtime-out rt.json
  s1-plan    --cal cal.json [--n-jobs 114] [--shard-size 2000]
             (refuses at once if cal.json is not from this code: stat/orchestrator sha)
  s1-run     --cal cal.json --job J --n-jobs N [--shard-size 2000] --out-dir D --confirm STAGE1
  s1-merge   --cal cal.json --in-dir D --out merged.json
  select     --cal cal.json --merged merged.json --out selection.json --report-out report.json
  repro      --cal cal.json --merged merged.json --out repro.json

Merges fail closed: any missing, duplicate, overlapping, malformed or foreign
input stops with "MERGE_FAIL <code>" and exit status 3; no output file is written.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import resource
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.gateb import g2b  # noqa: E402
from src.gateb import sim69  # noqa: E402
from src.gateb import v69  # noqa: E402

CONFIRM = "STAGE1"


def _rss() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _write(path, obj) -> None:
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(g2b.canonical(obj))
    tmp.replace(p)


def _load_dir(d: str, prefix: str) -> list:
    out = []
    for f in sorted(pathlib.Path(d).rglob(f"{prefix}*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except (ValueError, UnicodeDecodeError) as e:
            raise g2b.MergeError("MALFORMED", f"{f.name}: {type(e).__name__}")
    return out


def _shas() -> tuple:
    d = g2b.pkg_dir()
    return v69.stat_modules_sha256(d), g2b.orchestrator_sha256(d)


def _load(path) -> dict:
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError) as e:
        raise g2b.MergeError("MALFORMED", f"{path}: {type(e).__name__}")


def _cal_jobs(a):
    tasks = g2b.calibration_tasks()
    n = g2b.resolve_jobs(len(tasks), a.n_jobs, g2b.CAL_N_JOBS)
    return n, g2b.assign_jobs(tasks, n)


def cmd_cal_plan(a):
    n, jobs = _cal_jobs(a)
    print(json.dumps({"job": list(range(len(jobs))), "n_jobs": n}))


def cmd_cal_run(a):
    tasks = _cal_jobs(a)[1][a.job]
    for s, g in tasks:
        rec, rt = g2b.run_calibration_task(s, g)
        rt["max_rss_kb_so_far"] = _rss()
        _write(pathlib.Path(a.out_dir) / f"cal_s{s:02d}_g{g:02d}.json", rec)
        _write(pathlib.Path(a.out_dir) / f"rt_s{s:02d}_g{g:02d}.json", rt)


def cmd_cal_merge(a):
    stat, orch = _shas()
    cal = g2b.merge_calibration(_load_dir(a.in_dir, "cal_"), expected_stat_sha=stat,
                                expected_orch_sha=orch)
    rts = _load_dir(a.in_dir, "rt_")
    _write(a.out, cal)
    _write(a.runtime_out, g2b.runtime_summary(rts, [r.get("max_rss_kb_so_far", 0) for r in rts]))
    print(f"CALIBRATION K={cal['K_size']} excluded={len(cal['excluded'])} "
          f"subsets_ok={cal['subsets_ok']} sha={cal['calibration_sha256']}")


def _s1_jobs(a, cal):
    stat, orch = _shas()
    tasks = g2b.plan_stage1(cal, expected_stat_sha=stat, expected_orch_sha=orch,
                            shard_size=a.shard_size)
    n = g2b.resolve_jobs(len(tasks), a.n_jobs, g2b.STAGE1_N_JOBS)
    return n, g2b.assign_jobs(tasks, n)


def cmd_s1_plan(a):
    n, jobs = _s1_jobs(a, _load(a.cal))
    print(json.dumps({"job": list(range(len(jobs))), "n_jobs": n}))


def cmd_s1_run(a):
    if a.confirm != CONFIRM:
        raise SystemExit("stage 1 (area 2) runs only with --confirm STAGE1 (owner-approved run)")
    cal = _load(a.cal)
    for s, g, r0, r1 in _s1_jobs(a, cal)[1][a.job]:
        rec = g2b.run_shard(cal, s, g, r0, r1)
        _write(pathlib.Path(a.out_dir) / f"shard_s{s:02d}_g{g:02d}_r{r0}.json", rec)
    print(f"JOB {a.job} max_rss_kb={_rss()}")


def cmd_s1_merge(a):
    stat, orch = _shas()
    cal = _load(a.cal)
    merged = g2b.merge_stage1(_load_dir(a.in_dir, "shard_"), cal, expected_stat_sha=stat,
                              expected_orch_sha=orch)
    _write(a.out, merged)
    print(f"STAGE1 merged cells={merged['K_size']} shards={merged['shards']} "
          f"sha={merged['merged_sha256']}")


def cmd_select(a):
    cal, merged = _load(a.cal), _load(a.merged)
    rec = g2b.select(merged, cal)
    rep = g2b.report(merged, cal)
    _write(a.out, rec)
    _write(a.report_out, rep)
    print(f"SELECTED {rec['procedure']} record={rec['record_sha256']}")


def cmd_repro(a):
    cal, merged = _load(a.cal), _load(a.merged)
    out = g2b.repro_check(merged, cal)
    _write(a.out, out)
    print(f"REPRO all_identical={out['all_identical']}")
    if not out["all_identical"]:
        raise SystemExit(4)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("cal-plan"); p.add_argument("--n-jobs", type=int, default=None)
    p = sub.add_parser("cal-run")
    p.add_argument("--job", type=int, required=True)
    p.add_argument("--n-jobs", type=int, default=None)
    p.add_argument("--out-dir", required=True)
    p = sub.add_parser("cal-merge")
    p.add_argument("--in-dir", required=True); p.add_argument("--out", required=True)
    p.add_argument("--runtime-out", required=True)
    for name in ("s1-plan", "s1-run"):
        p = sub.add_parser(name)
        p.add_argument("--cal", required=True)
        p.add_argument("--n-jobs", type=int, default=None)
        p.add_argument("--shard-size", type=int, default=sim69.STAGE1_REPS)
        if name == "s1-run":
            p.add_argument("--job", type=int, required=True); p.add_argument("--out-dir", required=True)
            p.add_argument("--confirm", default="")
    p = sub.add_parser("s1-merge")
    p.add_argument("--cal", required=True); p.add_argument("--in-dir", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("select")
    p.add_argument("--cal", required=True); p.add_argument("--merged", required=True)
    p.add_argument("--out", required=True); p.add_argument("--report-out", required=True)
    p = sub.add_parser("repro")
    p.add_argument("--cal", required=True); p.add_argument("--merged", required=True)
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    fn = {"cal-plan": cmd_cal_plan, "cal-run": cmd_cal_run, "cal-merge": cmd_cal_merge,
          "s1-plan": cmd_s1_plan, "s1-run": cmd_s1_run, "s1-merge": cmd_s1_merge,
          "select": cmd_select, "repro": cmd_repro}[a.cmd]
    try:
        fn(a)
    except g2b.MergeError as e:
        print(f"MERGE_FAIL {e.code}", file=sys.stderr)
        return 3
    except ValueError as e:                      # invalid explicit --n-jobs and similar
        print(f"INVALID_ARGUMENT {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
