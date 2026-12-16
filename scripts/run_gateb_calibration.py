"""Gate B calibration runner (pre-registration v6.8 §7). Synthetic data only.

Writes one JSON summary of counts and rates (no market data exists here).

  python scripts/run_gateb_calibration.py cell --sid S0 --combo 4 \
      --reps-from 0 --reps-to 100 --out out.json
  python scripts/run_gateb_calibration.py calibrate --sid S1a --combo 4 \
      --chunks 50 --chunk-size 200 --out cal.json

G2a uses `cell` on the representative cell (S0, T=160, ρ=0.6, D=20) to measure
time and memory. Full calibration (G2b) waits for the final pre-registration.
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
    a = ap.parse_args(argv)
    out = cmd_cell(a) if a.cmd == "cell" else cmd_calibrate(a)
    out["prereg_version"] = C.PREREG_VERSION
    out["max_rss_kb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    pathlib.Path(a.out).write_text(json.dumps(out, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
