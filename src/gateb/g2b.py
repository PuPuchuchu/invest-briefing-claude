"""Gate B G2b orchestration (pre-registration v6.9 final §5.0, §5.2, §6.4, §6.7, §7.2, §7.5).

Pipeline (synthetic data only):

  calibration tasks (area 5), one per candidate cell (s 0-18, g 0-11)
    -> merge_calibration: strict checks, exclusions, K list + sha256, 7-subset
       coverage. Its canonical sha256 is "fixed point 1".
  stage-1 shards (area 2, r 1000-2999), any partition of each K cell's r range
    -> merge_stage1: strict checks (missing / duplicate / overlapping / malformed
       shards, foreign provenance) -> one deterministic merged file
    -> select: sim69.select_stage1 (fixed order, fixed threshold) and
       sim69.selection_record ("fixed point 2")
    -> report: per-cell table, subset maxima, branch tallies (§6.4, §7.5)
  reproducibility (§5.2-4): three cells picked from the merged sha, first 100 r
    re-run, per-replicate decision digests compared.

Every merge either returns a complete result or raises MergeError with a fixed
code. Nothing here produces a pass/selection from partial input.

Deterministic outputs (merged calibration, merged stage 1, selection record)
contain no timing or host data; runtime goes to separate runtime summaries.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
from fractions import Fraction
from typing import Iterable, Sequence

from . import constants as C
from . import sim
from . import sim69 as M
from . import stats as S
from . import v69 as V

SCHEMA = 1
CAL_KIND = "gateb_v69_calibration_cell"
CAL_MERGED_KIND = "gateb_v69_calibration_merged"
SHARD_KIND = "gateb_v69_stage1_shard"
STAGE1_MERGED_KIND = "gateb_v69_stage1_merged"
CLASSES = ("FEASIBLE", "GRID_INFEASIBLE", "MOMENT_VIOLATION", M.NUMERICAL_FAILURE)
EXCLUDING = ("GRID_INFEASIBLE", "MOMENT_VIOLATION")      # §7.2 exclusion categories only
NUMERICAL_KEYS = tuple(f"{ph}_{ev}" for ph in ("newton", "restart") for ev in M.NEWTON_EVENTS) \
    + ("grid_nonfinite",)
FALLBACK_NUMERICAL = ("grid_nonfinite",) + tuple(f"restart_{ev}" for ev in M.NEWTON_EVENTS)
ENV_KEYS = ("numpy", "python", "bitgenerator", "tuple_rule", "runner_image_os",
            "runner_image_version")
# Fields that define the random-number and floating-point behaviour of the data
# generator. Calibration params are only meaningful for the same generator, so stage 1
# must match the calibration on these exactly (ENV_MISMATCH). The runner image is
# recorded and compared but not required to match: it changes weekly on GitHub-hosted
# runners and does not define numpy's generator; requiring it would block stage 1
# without a statistical reason.
GENERATOR_ENV_KEYS = ("numpy", "python", "bitgenerator", "tuple_rule")
CAL_N_JOBS = 228          # recommended: one calibration task per matrix job
STAGE1_N_JOBS = 114       # recommended: two K cells per matrix job
N_CANDIDATE_S = len(sim.SCENARIOS)            # 19 (s 0-18)
N_G = len(sim.COMBOS)                         # 12
MAX_MATRIX_JOBS = 256                         # GitHub Actions matrix limit
REPRO_CELLS = 3
REPRO_PREFIX = 100
NOT_VERIFIED = "NOT_VERIFIED"                 # §6.4: n_br = 0


class MergeError(Exception):
    """A merge input is incomplete, duplicated, malformed or of foreign provenance."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


# ---------------------------------------------------------------------------
# helpers

def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_of(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def orchestrator_sha256(pkg_dir: str) -> str:
    with open(os.path.join(pkg_dir, "g2b.py"), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def pkg_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def candidate_cells() -> list:
    return [(s, g) for s in range(N_CANDIDATE_S) for g in range(N_G)]


def combo_dict(g: int) -> dict:
    t, rho, d = sim.COMBOS[g]
    return {"T": t, "rho": rho, "D": d}


def _need(cond: bool, code: str, detail: str = "") -> None:
    if not cond:
        raise MergeError(code, detail)


def _is_int(x) -> bool:
    return type(x) is int


def resolve_jobs(n_tasks: int, requested: int | None, recommended: int) -> int:
    """Number of matrix jobs. No request: the recommended number, capped at the number
    of tasks (so a small K never fails). An explicit request is used as given and must
    be valid (1..256 and not more than the tasks), otherwise ValueError."""
    if not (_is_int(n_tasks) and n_tasks >= 1):
        raise ValueError("no tasks")
    if requested is None:
        return min(recommended, n_tasks, MAX_MATRIX_JOBS)
    if not (_is_int(requested) and 1 <= requested <= MAX_MATRIX_JOBS):
        raise ValueError("n_jobs must be 1..256")
    if requested > n_tasks:
        raise ValueError("more jobs than tasks")
    return requested


def assign_jobs(tasks: Sequence, n_jobs: int) -> list:
    """Deterministic round-robin split of an ordered task list into n_jobs lists."""
    if not (_is_int(n_jobs) and 1 <= n_jobs <= MAX_MATRIX_JOBS):
        raise ValueError("n_jobs must be 1..256")
    if n_jobs > len(tasks):
        raise ValueError("more jobs than tasks")
    return [list(tasks[j::n_jobs]) for j in range(n_jobs)]


# ---------------------------------------------------------------------------
# calibration (area 5)

def calibration_tasks() -> list:
    return candidate_cells()


def _params_dict(p: sim.EffectParams) -> dict:
    return {"mu_b": float(p.mu_b), "mu_s": float(p.mu_s), "lam_s": float(p.lam_s)}


def _fin(x):
    x = float(x)
    return x if math.isfinite(x) else None


def run_calibration_task(s: int, g: int, *, newton_windows: int = sim.CALIB_MIN_WINDOWS,
                         grid_windows: int = 200_000) -> tuple:
    """Returns (record, runtime dict). Non-finite numbers are stored as null; they occur
    only with classification NUMERICAL_FAILURE."""
    import time
    sc = sim.SCENARIOS[s]
    tm: dict = {}
    t0 = time.perf_counter()
    cal = M.calibrate(sc.sid, g, newton_windows=newton_windows, grid_windows=grid_windows,
                      timing=tm)
    tm["seconds"] = time.perf_counter() - t0
    rec = {"kind": CAL_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
           "s": s, "sid": sc.sid, "g": g, "combo": combo_dict(g),
           "targets": list(sc.targets),
           "params": {k: _fin(v) for k, v in _params_dict(cal.params).items()},
           "classification": cal.classification, "residual_max": _fin(cal.residual_max),
           "exact_null_d": {k: _fin(v) for k, v in cal.exact_null_d.items()},
           "newton_iters": int(cal.newton_iters), "restarted": bool(cal.restarted),
           "chunks": [int(x) for x in cal.chunks],
           "numerical": {k: int(cal.numerical.get(k, 0)) for k in NUMERICAL_KEYS},
           "kappa": sim.KAPPA, "env": _env(),
           "newton_windows": newton_windows, "grid_windows": grid_windows,
           "stat_modules_sha256": V.stat_modules_sha256(pkg_dir()),
           "orchestrator_sha256": orchestrator_sha256(pkg_dir())}
    runtime = {"s": s, "g": g, "sid": sc.sid, **tm}
    return rec, runtime


def _check_cal_structure(rec: dict, sc, g: int, nm: dict) -> None:
    """Types and ranges every calibration record must have, whatever its class."""
    it, rs, ch = rec.get("newton_iters"), rec.get("restarted"), rec.get("chunks")
    _need(_is_int(it) and 0 <= it <= 2 * M.NEWTON_MAX_ITER, "MALFORMED", "newton_iters")
    _need(type(rs) is bool, "MALFORMED", "restarted")
    _need(isinstance(ch, list) and len(ch) == 2 and all(_is_int(x) for x in ch)
          and ch[0] >= 1 and ch[1] >= 0, "MALFORMED", "chunks")
    _e, nx, _nc, free = M.question_sets(sc.targets)
    nd = rec.get("exact_null_d")
    _need(isinstance(nd, dict) and set(nd) == set(nx), "MALFORMED", "exact_null_d keys")
    for ph in ("newton", "restart"):                    # Newton ends at most once per phase
        _need(sum(nm[f"{ph}_{ev}"] for ev in M.NEWTON_EVENTS) <= 1, "MALFORMED",
              f"{ph} events")
    gr = M.grids(sc.targets, sim.COMBOS[g][1])
    size = math.prod(len(gr[n]) for n in free) if free else 0
    _need(nm["grid_nonfinite"] <= size, "MALFORMED", "grid_nonfinite > grid size")


def _check_cal_flow(rec: dict, sc, nm: dict) -> None:
    """Consistency of a settled (non-NUMERICAL_FAILURE) record with the §7.2 flow:
    no free parameters -> nothing ran; no restart -> first Newton succeeded, so no grid
    sample and no numerical event; a restart always follows a grid; a solution found in
    the restart has no restart-phase event (an event ends Newton unsolved)."""
    cls, it, rs, ch = rec["classification"], rec["newton_iters"], rec["restarted"], rec["chunks"]
    if not any(sc.targets):
        _need(it == 0 and rs is False and ch[1] == 0 and not any(nm.values()),
              "CLASS_INCONSISTENT", "null cell ran a calibration")
        return
    _need(rs == (ch[1] > 0), "CLASS_INCONSISTENT", "restart flag vs grid sample")
    if not rs:
        _need(it <= M.NEWTON_MAX_ITER and not any(nm.values())
              and cls in ("FEASIBLE", "MOMENT_VIOLATION"), "CLASS_INCONSISTENT",
              "unrestarted record must be a first-Newton solution without events")
    if cls in ("FEASIBLE", "MOMENT_VIOLATION"):
        _need(not any(nm[f"restart_{ev}"] for ev in M.NEWTON_EVENTS), "CLASS_INCONSISTENT",
              "solution with a restart-phase numerical event")


def merge_calibration(records: Iterable[dict], *, expected_stat_sha: str,
                      expected_orch_sha: str, newton_windows: int = sim.CALIB_MIN_WINDOWS,
                      grid_windows: int = 200_000) -> dict:
    """Strict merge of the 228 calibration records (fixed point 1).

    Fails closed (MergeError) on: missing / duplicate / foreign cells, provenance
    mismatch, mixed environments (ENV_MISMATCH), a classification inconsistent with its
    own residual, restart flag, numerical-event counts or the moment condition
    (CLASS_INCONSISTENT), and any NUMERICAL_FAILURE cell (the stage stops; a cell is
    never silently excluded from K).
    """
    seen, envs, numerical_fail = {}, set(), []
    for rec in records:
        _need(isinstance(rec, dict), "MALFORMED", "record is not an object")
        _need(rec.get("kind") == CAL_KIND and rec.get("schema") == SCHEMA, "MALFORMED", "kind/schema")
        _need(rec.get("prereg") == C.PREREG_VERSION, "PROVENANCE", "prereg version")
        _need(rec.get("stat_modules_sha256") == expected_stat_sha, "PROVENANCE", "stat modules sha")
        _need(rec.get("orchestrator_sha256") == expected_orch_sha, "PROVENANCE", "orchestrator sha")
        _need(rec.get("newton_windows") == newton_windows and rec.get("grid_windows") == grid_windows,
              "PROVENANCE", "window counts")
        s, g = rec.get("s"), rec.get("g")
        _need(_is_int(s) and _is_int(g) and 0 <= s < N_CANDIDATE_S and 0 <= g < N_G,
              "UNEXPECTED_CELL", f"{s},{g}")
        sc = sim.SCENARIOS[s]
        _need(rec.get("sid") == sc.sid and rec.get("targets") == list(sc.targets)
              and rec.get("combo") == combo_dict(g), "MALFORMED", f"identity {s},{g}")
        cls = rec.get("classification")
        _need(cls in CLASSES, "MALFORMED", "classification")
        _need(rec.get("kappa") == sim.KAPPA, "PROVENANCE", "kappa")
        _check_env(rec.get("env"))
        envs.add(canonical(rec["env"]))
        nm = rec.get("numerical")
        _need(isinstance(nm, dict) and set(nm) == set(NUMERICAL_KEYS)
              and all(_is_int(nm[k]) and nm[k] >= 0 for k in nm), "MALFORMED", "numerical")
        _check_cal_structure(rec, sc, g, nm)
        key = (s, g)
        _need(key not in seen, "DUPLICATE", f"{s},{g}")
        seen[key] = rec
        if cls == M.NUMERICAL_FAILURE:
            numerical_fail.append(key)
            continue
        p = rec.get("params")
        _need(isinstance(p, dict) and set(p) == {"mu_b", "mu_s", "lam_s"}
              and all(isinstance(p[x], float) and math.isfinite(p[x]) for x in p)
              and p["lam_s"] > 0, "MALFORMED", "params")
        res = rec.get("residual_max")
        _need(isinstance(res, float) and math.isfinite(res), "MALFORMED", "residual")
        nd = rec.get("exact_null_d")
        _need(isinstance(nd, dict) and all(isinstance(v, float) and math.isfinite(v)
                                           for v in nd.values()), "MALFORMED", "exact_null_d")
        if not any(sc.targets):
            _need(cls == "FEASIBLE" and p == _params_dict(sim.NULL_PARAMS),
                  "MALFORMED", "null cell must be null")
        within = res <= sim.CALIB_TOLERANCE
        mom = sim.moment_ok(sim.EffectParams(p["mu_b"], p["mu_s"], p["lam_s"]),
                            sim.COMBOS[g][1], sim.KAPPA)
        fallback_num = sum(nm[k] for k in FALLBACK_NUMERICAL)
        _check_cal_flow(rec, sc, nm)
        consistent = {
            "FEASIBLE": within and mom,
            "MOMENT_VIOLATION": within and not mom,
            "GRID_INFEASIBLE": (not within) and rec.get("restarted") is True and fallback_num == 0,
        }[cls]
        _need(consistent, "CLASS_INCONSISTENT", f"{s},{g} {cls}")
    missing = [c for c in candidate_cells() if c not in seen]
    _need(not missing, "MISSING_CELL", f"{len(missing)} cells, first {missing[:3]}")
    _need(len(envs) == 1, "ENV_MISMATCH", f"{len(envs)} environments")
    _need(not numerical_fail, "NUMERICAL_FAILURE",
          f"{len(numerical_fail)} cells, first {sorted(numerical_fail)[:3]}; calibration stops")
    excluded = sorted([list(c) for c, r in seen.items() if r["classification"] in EXCLUDING])
    k = M.k_cells([tuple(c) for c in excluded])
    cover = M.subsets_covered(k)
    body = {
        "kind": CAL_MERGED_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
        "stat_modules_sha256": expected_stat_sha, "orchestrator_sha256": expected_orch_sha,
        "newton_windows": newton_windows, "grid_windows": grid_windows, "kappa": sim.KAPPA,
        "env": json.loads(envs.pop()),
        "cells": [{x: seen[c][x] for x in ("s", "sid", "g", "combo", "targets", "params",
                                          "classification", "residual_max", "exact_null_d",
                                          "newton_iters", "restarted", "chunks", "numerical")}
                  for c in candidate_cells()],
        "excluded": [{"s": s, "g": g, "classification": seen[(s, g)]["classification"]}
                     for s, g in excluded],
        "K": [list(c) for c in k], "K_size": len(k), "k_sha256": M.k_sha256(k),
        "subset_coverage": {",".join(sorted(sub)): n for sub, n in cover.items()},
        "subsets_ok": all(n >= 1 for n in cover.values()),
    }
    body["calibration_sha256"] = sha256_of(body)
    return body


def verify_calibration(cal: dict) -> None:
    _need(isinstance(cal, dict) and cal.get("kind") == CAL_MERGED_KIND, "MALFORMED", "calibration kind")
    body = {x: cal[x] for x in cal if x != "calibration_sha256"}
    _need(sha256_of(body) == cal.get("calibration_sha256"), "PROVENANCE", "calibration checksum")
    k = [tuple(c) for c in cal["K"]]
    _need(M.k_sha256(k) == cal["k_sha256"], "PROVENANCE", "K checksum")


def params_for(cal: dict, s: int, g: int) -> sim.EffectParams:
    row = cal["cells"][s * N_G + g]
    _need(row["s"] == s and row["g"] == g, "MALFORMED", "calibration cell order")
    p = row["params"]
    return sim.EffectParams(p["mu_b"], p["mu_s"], p["lam_s"])


def runtime_summary(runtimes: Sequence[dict], max_rss_kb: Sequence[int] = ()) -> dict:
    rows = sorted(runtimes, key=lambda r: (r["s"], r["g"]))
    sec = [r["seconds"] for r in rows]
    grid = [r for r in rows if r.get("grid_points", 0) > 0]
    return {"tasks": len(rows), "total_seconds": sum(sec), "max_seconds": max(sec) if sec else 0,
            "max_cell": max(rows, key=lambda r: r["seconds"]) if rows else None,
            "grid_cells": len(grid), "grid_seconds_total": sum(r["grid_s"] for r in grid),
            "max_rss_kb": max(max_rss_kb) if max_rss_kb else None, "rows": rows}


# ---------------------------------------------------------------------------
# stage 1 (area 2)

def check_calibration_code(cal: dict, expected_stat_sha: str, expected_orch_sha: str) -> None:
    """E-2: the calibration must come from the code that is about to run stage 1."""
    _need(cal.get("stat_modules_sha256") == expected_stat_sha, "PROVENANCE",
          "calibration stat-module sha differs from this code")
    _need(cal.get("orchestrator_sha256") == expected_orch_sha, "PROVENANCE",
          "calibration orchestrator sha differs from this code")


def plan_stage1(cal: dict, *, expected_stat_sha: str, expected_orch_sha: str,
                shard_size: int = M.STAGE1_REPS) -> list:
    """Tasks (s, g, r_from, r_to) covering every K cell's r range [1000, 3000) exactly once.
    Refuses before any computation if the calibration is not from this code (E-2)."""
    verify_calibration(cal)
    check_calibration_code(cal, expected_stat_sha, expected_orch_sha)
    if not cal["subsets_ok"]:
        raise MergeError("SUBSETS", "a true-null subset has no K cell; stage 1 must not start")
    lo, hi = M.STAGE1_R
    if not (_is_int(shard_size) and 1 <= shard_size <= hi - lo):
        raise ValueError("shard_size out of range")
    return [(s, g, a, min(a + shard_size, hi)) for s, g in map(tuple, cal["K"])
            for a in range(lo, hi, shard_size)]


def _rep_digest(row: tuple) -> str:
    md, br, status, dec = row
    return hashlib.sha256(canonical([md, br, status, list(dec)]).encode()).hexdigest()[:16]


def _env() -> dict:
    """Execution environment (§5.2-4). Runner image from the GitHub-hosted runner
    variables ImageOS / ImageVersion; None outside Actions."""
    import platform
    import numpy as np
    return {"numpy": np.__version__, "python": platform.python_version(),
            "bitgenerator": M.BIT_GENERATOR.__name__, "tuple_rule": M.TUPLE_RULE,
            "runner_image_os": os.environ.get("ImageOS"),
            "runner_image_version": os.environ.get("ImageVersion")}


def check_stage_env(cal_env: dict, env: dict) -> None:
    """Stage 1 (and repro) must run on the calibration's generator environment."""
    _need(all(cal_env.get(k) == env.get(k) for k in GENERATOR_ENV_KEYS), "ENV_MISMATCH",
          "environment differs from the calibration in " +
          ",".join(k for k in GENERATOR_ENV_KEYS if cal_env.get(k) != env.get(k)))


def _check_env(env) -> None:
    _need(isinstance(env, dict) and set(env) == set(ENV_KEYS)
          and env.get("tuple_rule") == M.TUPLE_RULE and env.get("bitgenerator") == "PCG64"
          and all(isinstance(env[k], str) for k in ("numpy", "python"))
          and all(env[k] is None or isinstance(env[k], str)
                  for k in ("runner_image_os", "runner_image_version")),
          "PROVENANCE", "env")


def run_shard(cal: dict, s: int, g: int, r_from: int, r_to: int, *, area: int = M.AREA_STAGE1,
              v: int = 0, b_inner: int = C.SIM_INNER_REPS,
              block_len: int = C.BLOCK_LENGTH) -> dict:
    verify_calibration(cal)
    check_calibration_code(cal, V.stat_modules_sha256(pkg_dir()), orchestrator_sha256(pkg_dir()))
    check_stage_env(cal["env"], _env())
    _need([s, g] in cal["K"], "UNEXPECTED_CELL", f"{s},{g} not in K")
    params = params_for(cal, s, g)
    trace: list = []
    cells, _used, seeds = M.run_cell(s, g, params, range(r_from, r_to), area=area, v=v,
                                     b_inner=b_inner, block_len=block_len, trace=trace)
    bits, digests = {}, {}
    for p in M.PROCEDURE_ORDER:
        bits[p] = {"md": "".join("1" if row[p][0] else "0" for _r, row in trace),
                   "branch": "".join("1" if row[p][1] else "0" for _r, row in trace)}
        digests[p] = [_rep_digest(row[p]) for _r, row in trace]
    return {"kind": SHARD_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
            "area": area, "v": v, "s": s, "g": g, "r_from": r_from, "r_to": r_to,
            "b_inner": b_inner, "block_len": block_len,
            "calibration_sha256": cal["calibration_sha256"], "params": _params_dict(params),
            "stat_modules_sha256": V.stat_modules_sha256(pkg_dir()),
            "orchestrator_sha256": orchestrator_sha256(pkg_dir()), "env": _env(),
            "cells": {p: dataclasses.asdict(c) for p, c in cells.items()},
            "bits": bits, "digests": digests, "boot_seeds": [f"{x:016x}" for x in seeds]}


CELL_INT_FIELDS = ("reps", "md", "dir_err", "rejected_effect", "wrong_effect", "branch_n",
                   "branch_md")


def _check_cell(c, s, g, p, n) -> None:
    _need(isinstance(c, dict), "MALFORMED", "cell")
    _need(c.get("s") == s and c.get("g") == g and c.get("procedure") == p, "MALFORMED", "cell identity")
    for f in CELL_INT_FIELDS:
        _need(_is_int(c.get(f)) and c[f] >= 0, "MALFORMED", f)
    _need(c["reps"] == n, "MALFORMED", "reps != r_to - r_from")
    _need(c["md"] <= n and c["dir_err"] <= c["md"], "MALFORMED", "md / dir_err")
    _need(c["branch_md"] <= c["branch_n"] <= n and c["branch_md"] <= c["md"], "MALFORMED", "branch")
    _need(c["wrong_effect"] <= c["rejected_effect"], "MALFORMED", "DE counts")
    pw = c.get("power")
    _need(isinstance(pw, dict) and set(pw) == set(C.QUESTIONS)
          and all(_is_int(pw[q]) and 0 <= pw[q] <= n for q in pw), "MALFORMED", "power")
    st = c.get("status")
    _need(isinstance(st, dict) and all(isinstance(k, str) and _is_int(x) and x >= 0
                                       for k, x in st.items())
          and sum(st.values()) == n, "MALFORMED", "status counts")


def validate_shard(rec: dict, cal: dict, *, area: int, v: int, r_range: tuple,
                   expected_stat_sha: str, expected_orch_sha: str,
                   b_inner: int = C.SIM_INNER_REPS, block_len: int = C.BLOCK_LENGTH) -> None:
    _need(isinstance(rec, dict) and rec.get("kind") == SHARD_KIND and rec.get("schema") == SCHEMA,
          "MALFORMED", "kind/schema")
    _need(rec.get("prereg") == C.PREREG_VERSION, "PROVENANCE", "prereg")
    _need(rec.get("area") == area and rec.get("v") == v, "PROVENANCE", "area/v")
    _need(rec.get("stat_modules_sha256") == expected_stat_sha, "PROVENANCE", "stat modules sha")
    _need(rec.get("orchestrator_sha256") == expected_orch_sha, "PROVENANCE", "orchestrator sha")
    _need(rec.get("calibration_sha256") == cal["calibration_sha256"], "PROVENANCE", "calibration sha")
    _need(rec.get("b_inner") == b_inner and rec.get("block_len") == block_len, "PROVENANCE",
          "b_inner/block_len")
    s, g, a, b = rec.get("s"), rec.get("g"), rec.get("r_from"), rec.get("r_to")
    _need(all(_is_int(x) for x in (s, g, a, b)), "MALFORMED", "identity types")
    _need([s, g] in cal["K"], "UNEXPECTED_CELL", f"{s},{g}")
    _need(r_range[0] <= a < b <= r_range[1], "MALFORMED", "r range")
    _need(rec.get("params") == _params_dict(params_for(cal, s, g)), "PROVENANCE", "params")
    _check_env(rec.get("env"))
    n = b - a
    cells, bits, dig = rec.get("cells"), rec.get("bits"), rec.get("digests")
    procs = set(M.PROCEDURE_ORDER)
    _need(isinstance(cells, dict) and set(cells) == procs, "MALFORMED", "procedures")
    _need(isinstance(bits, dict) and set(bits) == procs, "MALFORMED", "bits procedures")
    _need(isinstance(dig, dict) and set(dig) == procs, "MALFORMED", "digest procedures")
    for p in M.PROCEDURE_ORDER:
        c = cells[p]
        _check_cell(c, s, g, p, n)
        md, br = bits[p].get("md"), bits[p].get("branch")
        _need(isinstance(md, str) and isinstance(br, str) and len(md) == n == len(br)
              and set(md) <= {"0", "1"} and set(br) <= {"0", "1"}, "MALFORMED", "bits")
        _need(md.count("1") == c["md"] and br.count("1") == c["branch_n"]
              and sum(1 for x, y in zip(md, br) if x == y == "1") == c["branch_md"],
              "MALFORMED", "bits disagree with counts")
        _need(isinstance(dig[p], list) and len(dig[p]) == n
              and all(isinstance(x, str) and len(x) == 16 for x in dig[p]), "MALFORMED", "digests")
    seeds = rec.get("boot_seeds")
    _need(isinstance(seeds, list) and len(seeds) == n
          and all(isinstance(x, str) and len(x) == 16 for x in seeds), "MALFORMED", "boot seeds")


def merge_stage1(shards: Iterable[dict], cal: dict, *, expected_stat_sha: str,
                 expected_orch_sha: str, area: int = M.AREA_STAGE1, v: int = 0,
                 r_range: tuple = M.STAGE1_R, b_inner: int = C.SIM_INNER_REPS,
                 block_len: int = C.BLOCK_LENGTH) -> dict:
    verify_calibration(cal)
    _need(cal["subsets_ok"], "SUBSETS", "a true-null subset has no K cell")
    check_calibration_code(cal, expected_stat_sha, expected_orch_sha)
    by_cell: dict = {}
    shard_shas, envs = [], set()
    for rec in shards:
        validate_shard(rec, cal, area=area, v=v, r_range=r_range,
                       expected_stat_sha=expected_stat_sha, expected_orch_sha=expected_orch_sha,
                       b_inner=b_inner, block_len=block_len)
        by_cell.setdefault((rec["s"], rec["g"]), []).append(rec)
        shard_shas.append(sha256_of(rec))
        envs.add(canonical(rec["env"]))
    _need(len(envs) <= 1, "ENV_MISMATCH", "shards ran under different environments")
    if envs:
        check_stage_env(cal["env"], json.loads(next(iter(envs))))
    _need(len(shard_shas) == len(set(shard_shas)), "DUPLICATE", "identical shard files")
    k = [tuple(c) for c in cal["K"]]
    missing = [c for c in k if c not in by_cell]
    _need(not missing, "MISSING_CELL", f"{len(missing)} cells, first {missing[:3]}")
    lo, hi = r_range
    out_cells, all_seeds = [], []
    for s, g in k:
        parts = sorted(by_cell[(s, g)], key=lambda r: (r["r_from"], r["r_to"]))
        pos = lo
        for rec in parts:
            _need(rec["r_from"] >= pos, "DUPLICATE", f"overlapping r at {s},{g},{rec['r_from']}")
            _need(rec["r_from"] == pos, "MISSING_SHARD", f"gap at {s},{g},{pos}")
            pos = rec["r_to"]
        _need(pos == hi, "MISSING_SHARD", f"r range of {s},{g} ends at {pos}")
        row = {"s": s, "g": g, "procedures": {}}
        for p in M.PROCEDURE_ORDER:
            agg = {f: sum(r["cells"][p][f] for r in parts) for f in CELL_INT_FIELDS}
            agg["power"] = {q: sum(r["cells"][p]["power"][q] for r in parts) for q in C.QUESTIONS}
            st: dict = {}
            for r in parts:
                for key, x in r["cells"][p]["status"].items():
                    st[key] = st.get(key, 0) + x
            agg["status"] = dict(sorted(st.items()))
            agg["md_bits"] = "".join(r["bits"][p]["md"] for r in parts)
            agg["branch_bits"] = "".join(r["bits"][p]["branch"] for r in parts)
            dg = [x for r in parts for x in r["digests"][p]]
            agg["digests_sha256"] = hashlib.sha256("".join(dg).encode()).hexdigest()
            agg["repro_prefix"] = dg[:REPRO_PREFIX]
            _need(agg["reps"] == hi - lo, "MISSING_SHARD", f"reps of {s},{g}")
            row["procedures"][p] = agg
        out_cells.append(row)
        all_seeds += [x for r in parts for x in r["boot_seeds"]]
    body = {"kind": STAGE1_MERGED_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
            "area": area, "v": v, "r_range": list(r_range), "b_inner": b_inner,
            "block_len": block_len, "calibration_sha256": cal["calibration_sha256"],
            "k_sha256": cal["k_sha256"], "K_size": len(k),
            "stat_modules_sha256": expected_stat_sha, "orchestrator_sha256": expected_orch_sha,
            "env": json.loads(envs.pop()) if shard_shas else None,
            "env_calibration": cal["env"],
            "shards": len(shard_shas), "shard_sha256s": sorted(shard_shas),
            "boot_seed_duplicates": M.duplicate_count(all_seeds), "cells": out_cells,
            # partition-independent: identical for any sharding of the same replicates
            "cells_sha256": sha256_of(out_cells)}
    # merged_sha256 also covers the shard list, so it identifies one particular run and
    # differs between partitions; cells_sha256 identifies the statistical content.
    body["merged_sha256"] = sha256_of(body)
    return body


def verify_merged(merged: dict, cal: dict, *, expected_stat_sha: str | None = None,
                  expected_orch_sha: str | None = None) -> None:
    """Checksums, calibration link, and that merged file and calibration come from the
    code that is running now (default: this checkout), so an older merged result can
    never be selected, reported or reproduced by newer code."""
    stat = expected_stat_sha or V.stat_modules_sha256(pkg_dir())
    orch = expected_orch_sha or orchestrator_sha256(pkg_dir())
    _need(isinstance(merged, dict) and merged.get("kind") == STAGE1_MERGED_KIND, "MALFORMED", "merged kind")
    body = {x: merged[x] for x in merged if x != "merged_sha256"}
    _need(sha256_of(body) == merged.get("merged_sha256"), "PROVENANCE", "merged checksum")
    _need(merged.get("stat_modules_sha256") == stat and merged.get("orchestrator_sha256") == orch,
          "PROVENANCE", "merged result is from different code")
    check_calibration_code(cal, stat, orch)
    _need(merged["calibration_sha256"] == cal["calibration_sha256"]
          and merged["k_sha256"] == cal["k_sha256"], "PROVENANCE", "calibration / K")
    _need([[c["s"], c["g"]] for c in merged["cells"]] == cal["K"], "MISSING_CELL", "merged cells != K")
    _need(sha256_of(merged["cells"]) == merged.get("cells_sha256"), "PROVENANCE", "cells checksum")
    n = merged["r_range"][1] - merged["r_range"][0]
    for c in merged["cells"]:
        _need(set(c["procedures"]) == set(M.PROCEDURE_ORDER), "MALFORMED", "merged procedures")
        for a in c["procedures"].values():
            md, br = a["md_bits"], a["branch_bits"]
            _need(a["reps"] == n == len(md) == len(br) and md.count("1") == a["md"]
                  and br.count("1") == a["branch_n"]
                  and sum(1 for x, y in zip(md, br) if x == y == "1") == a["branch_md"],
                  "MALFORMED", f"merged bits of {c['s']},{c['g']}")


def cells_from_merged(merged: dict) -> dict:
    out = {p: {} for p in M.PROCEDURE_ORDER}
    for row in merged["cells"]:
        for p in M.PROCEDURE_ORDER:
            a = row["procedures"][p]
            out[p][(row["s"], row["g"])] = M.Cell(
                s=row["s"], g=row["g"], procedure=p, reps=a["reps"], md=a["md"],
                dir_err=a["dir_err"], power=dict(a["power"]), rejected_effect=a["rejected_effect"],
                wrong_effect=a["wrong_effect"], branch_n=a["branch_n"], branch_md=a["branch_md"],
                status=dict(a["status"]))
    return out


def select(merged: dict, cal: dict) -> dict:
    """§6.7 stage 1: fixed order, fixed per-cell rule. Returns the selection record."""
    verify_calibration(cal)
    verify_merged(merged, cal)
    _need(merged["area"] == M.AREA_STAGE1 and merged["r_range"] == list(M.STAGE1_R),
          "PROVENANCE", "selection uses area 2, r 1000-2999 only")
    cells = cells_from_merged(merged)
    k = [tuple(c) for c in cal["K"]]
    proc = M.select_stage1(cells, k)
    return M.selection_record(proc, pkg_dir(), k, cal["calibration_sha256"],
                              merged["merged_sha256"], orchestrator_sha256(pkg_dir()),
                              stage1_cells_sha=merged["cells_sha256"])


# ---------------------------------------------------------------------------
# §7.5 / §6.4 report

def _ub(x: int, n: int, conf=C.SIM_CONFIDENCE) -> float:
    return S.clopper_pearson_upper(x, n, conf)


def report(merged: dict, cal: dict) -> dict:
    verify_calibration(cal)
    verify_merged(merged, cal)
    k = len(merged["cells"])
    conf_sim = 1 - Fraction(5, 100) / k
    calrow = {(c["s"], c["g"]): c for c in cal["cells"]}
    out = {"K_size": k, "k_sha256": cal["k_sha256"], "excluded": cal["excluded"],
           "cells_sha256": merged["cells_sha256"], "env_stage1": merged["env"],
           "env_calibration": cal["env"],
           "runner_image_same_as_calibration": all(
               merged["env"].get(x) == cal["env"].get(x)
               for x in ("runner_image_os", "runner_image_version")),
           "subset_coverage": cal["subset_coverage"], "merged_sha256": merged["merged_sha256"],
           "calibration_sha256": cal["calibration_sha256"],
           "boot_seed_duplicates": merged["boot_seed_duplicates"],
           "threshold": {"per_cell_ub95_max": float(C.SIM_TOLERANCE), "confidence": float(C.SIM_CONFIDENCE)},
           "procedures": {}}
    for p in M.PROCEDURE_ORDER:
        rows, sub_max, sub_br = [], {}, {}
        for row in merged["cells"]:
            s, g, a = row["s"], row["g"], row["procedures"][p]
            n = a["reps"]
            ub = _ub(a["md"], n)
            sc = sim.SCENARIOS[s]
            cr = calrow[(s, g)]
            rows.append({
                "s": s, "sid": sc.sid, "g": g, **combo_dict(g), "reps": n,
                "errors": a["md"], "rate": a["md"] / n, "ub95": ub,
                "ub_simultaneous": _ub(a["md"], n, conf_sim),
                "passes": ub <= float(C.SIM_TOLERANCE), "dir_err": a["dir_err"],
                "branch_n": a["branch_n"], "branch_md": a["branch_md"],
                "branch_ub95": _ub(a["branch_md"], a["branch_n"]) if a["branch_n"] else NOT_VERIFIED,
                "status": a["status"], "power": {q: a["power"][q] / n for q in C.QUESTIONS},
                "de_cond": (a["wrong_effect"] / a["rejected_effect"]) if a["rejected_effect"] else None,
                "calibration": {"classification": cr["classification"], "params": cr["params"],
                                "residual_max": cr["residual_max"], "restarted": cr["restarted"]}})
            sub = M.true_null_subset(sc)
            key = ",".join(sorted(sub)) if sub else "(none: direction errors only)"
            sub_max[key] = max(sub_max.get(key, 0.0), ub)
            nb, xb = sub_br.get(key, (0, 0))
            sub_br[key] = (nb + a["branch_n"], xb + a["branch_md"])
        out["procedures"][p] = {
            "all_cells_pass": all(r["passes"] for r in rows),
            "cells_failing": sum(not r["passes"] for r in rows),
            "max_ub95": max(r["ub95"] for r in rows),
            "subset_max_ub95": dict(sorted(sub_max.items())),
            "subset_branch": {key: {"n_br": nb, "x_br": xb,
                                    "ub95": _ub(xb, nb) if nb else NOT_VERIFIED}
                              for key, (nb, xb) in sorted(sub_br.items())},
            "branch_total": sum(r["branch_n"] for r in rows),
            "cells": rows}
    return out


# ---------------------------------------------------------------------------
# §5.2-4 reproducibility

def repro_pick(merged_sha: str, k: Sequence, n: int = REPRO_CELLS) -> list:
    """n K cells chosen by hashing the merged sha with each cell (fixed rule, no choice)."""
    order = sorted(map(tuple, k), key=lambda c: hashlib.sha256(
        f"{merged_sha}:{c[0]}:{c[1]}".encode()).hexdigest())
    return [list(c) for c in order[:n]]


def repro_check(merged: dict, cal: dict, *, b_inner: int = C.SIM_INNER_REPS,
                block_len: int = C.BLOCK_LENGTH) -> dict:
    verify_merged(merged, cal)
    lo = merged["r_range"][0]
    rows = {(c["s"], c["g"]): c for c in merged["cells"]}
    out = []
    for s, g in repro_pick(merged["merged_sha256"], cal["K"]):
        rec = run_shard(cal, s, g, lo, lo + REPRO_PREFIX, area=merged["area"], v=merged["v"],
                        b_inner=b_inner, block_len=block_len)
        same = all(rec["digests"][p] == rows[(s, g)]["procedures"][p]["repro_prefix"]
                   for p in M.PROCEDURE_ORDER)
        out.append({"s": s, "g": g, "reps": REPRO_PREFIX, "identical": same})
    return {"merged_sha256": merged["merged_sha256"], "cells": out,
            "all_identical": all(c["identical"] for c in out), "env": _env()}
