"""Gate B calibration runner (pre-registration v6.9 final). Synthetic data only.

Writes one JSON summary of counts and rates (no market data exists here).

v6.9 commands (official tuples (area, v, s, g, r, u), §5.2):
  python scripts/run_gateb_calibration.py v69-cell --area 4 --v 0 --sid S0 --combo 7 \
      --r-from 0 --r-to 10000 --out g2a.json            # G2a timing (area 4, v 0)
  python scripts/run_gateb_calibration.py v69-calibrate --sid S1a --combo 7 --out cal.json

Combination 7 is the representative cell (T=160, rho=0.6, D=20).
The legacy v6.8 commands `cell` and `calibrate` (integer seed formula, area 0/99)
are retired and refuse to run unless --legacy is given; they are not used for
official results.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import resource
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.gateb import constants as C  # noqa: E402
from src.gateb import sim  # noqa: E402
from src.gateb import sim69  # noqa: E402
from src.gateb import v69  # noqa: E402


def _params(path):
    if not path:
        return sim.NULL_PARAMS
    d = json.loads(pathlib.Path(path).read_text())
    return sim.EffectParams(float(d["mu_b"]), float(d["mu_s"]), float(d["lam_s"]))


def cmd_cell(a) -> dict:
    t0 = time.perf_counter()
    cs = sim.run_cell(a.sid, a.combo, _params(a.params), range(a.reps_from, a.reps_to),
                      b_inner=a.b_inner, block_len=a.block_len, kappa=a.kappa)
    out = dataclasses.asdict(cs)
    out["upper_95"] = {p: cs.upper(p) for p in cs.md_errors}
    out["passes_0_06"] = {p: cs.passes(p) for p in cs.md_errors}
    out["seconds"] = time.perf_counter() - t0
    return out


def cmd_calibrate(a) -> dict:
    t0 = time.perf_counter()
    cal = sim.calibrate(a.sid, a.combo, n_chunks=a.chunks, chunk_size=a.chunk_size,
                        kappa=a.kappa)
    out = dataclasses.asdict(cal)
    out["meets_min_windows"] = min(cal.windows) >= sim.CALIB_MIN_WINDOWS
    out["seconds"] = time.perf_counter() - t0
    return out


def _env() -> dict:
    import platform
    import numpy as np
    return {"numpy": np.__version__, "python": platform.python_version(),
            "bitgenerator": "PCG64", "tuple_rule": sim69.TUPLE_RULE,
            "stat_modules_sha256": v69.stat_modules_sha256(
                str(pathlib.Path(v69.__file__).resolve().parent))}


def cmd_v69_cell(a) -> dict:
    t0 = time.perf_counter()
    s = sim.scenario_index(a.sid)
    params = _params(a.params)
    procs = tuple(a.procedures.split(","))
    cells, used, seeds = sim69.run_cell(s, a.combo, params, range(a.r_from, a.r_to), area=a.area,
                                        v=a.v, procedures=procs, b_inner=a.b_inner,
                                        block_len=a.block_len, kappa=a.kappa)
    out = {"cells": {p: dataclasses.asdict(c) for p, c in cells.items()},
           "ub95": {p: c.upper() for p, c in cells.items()},
           "tuples": {"area": a.area, "v": a.v, "s": s, "g": a.combo,
                      "r_from": a.r_from, "r_to": a.r_to},
           "boot_seed_duplicates": sim69.duplicate_count(seeds),
           "env": _env(), "seconds": time.perf_counter() - t0}
    return out


def cmd_v69_calibrate(a) -> dict:
    t0 = time.perf_counter()
    cal = sim69.calibrate(a.sid, a.combo, newton_windows=a.newton_windows,
                          grid_windows=a.grid_windows, kappa=a.kappa)
    out = dataclasses.asdict(cal)
    out["env"] = _env()
    out["seconds"] = time.perf_counter() - t0
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cell")
    c.add_argument("--sid", required=True)
    c.add_argument("--combo", type=int, required=True)
    c.add_argument("--reps-from", type=int, default=0)
    c.add_argument("--reps-to", type=int, default=C.SIM_OUTER_REPS)
    c.add_argument("--b-inner", type=int, default=C.SIM_INNER_REPS)
    c.add_argument("--block-len", type=int, default=C.BLOCK_LENGTH)
    c.add_argument("--kappa", type=float, default=sim.KAPPA)
    c.add_argument("--params")
    c.add_argument("--out", required=True)
    k = sub.add_parser("calibrate")
    k.add_argument("--sid", required=True)
    k.add_argument("--combo", type=int, required=True)
    k.add_argument("--chunks", type=int, required=True)
    k.add_argument("--chunk-size", type=int, required=True)
    k.add_argument("--kappa", type=float, default=sim.KAPPA)
    k.add_argument("--out", required=True)
    c.add_argument("--legacy", action="store_true")
    k.add_argument("--legacy", action="store_true")
    v = sub.add_parser("v69-cell")
    v.add_argument("--area", type=int, required=True)
    v.add_argument("--v", type=int, default=0)
    v.add_argument("--sid", required=True)
    v.add_argument("--combo", type=int, required=True)
    v.add_argument("--r-from", type=int, required=True)
    v.add_argument("--r-to", type=int, required=True)
    v.add_argument("--b-inner", type=int, default=C.SIM_INNER_REPS)
    v.add_argument("--block-len", type=int, default=C.BLOCK_LENGTH)
    v.add_argument("--kappa", type=float, default=sim.KAPPA)
    v.add_argument("--procedures", default=",".join(sim69.PROCEDURE_ORDER))
    v.add_argument("--params")
    v.add_argument("--out", required=True)
    w = sub.add_parser("v69-calibrate")
    w.add_argument("--sid", required=True)
    w.add_argument("--combo", type=int, required=True)
    w.add_argument("--newton-windows", type=int, default=sim.CALIB_MIN_WINDOWS)
    w.add_argument("--grid-windows", type=int, default=200_000)
    w.add_argument("--kappa", type=float, default=sim.KAPPA)
    w.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd in ("cell", "calibrate") and not a.legacy:
        raise SystemExit("legacy v6.8 command; use v69-cell / v69-calibrate")
    if a.cmd == "v69-cell" and a.area == sim69.AREA_STAGE2:
        raise SystemExit("area 3 (stage 2) runs only through the stage-2 procedure after selection")
    out = {"cell": cmd_cell, "calibrate": cmd_calibrate, "v69-cell": cmd_v69_cell,
           "v69-calibrate": cmd_v69_calibrate}[a.cmd](a)
    out["prereg_version"] = C.PREREG_VERSION
    out["max_rss_kb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    pathlib.Path(a.out).write_text(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
