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
import functools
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
FALLBACK_NUMERICAL = ("grid_nonfinite",) + tuple(f"restart_{ev}" for ev in M.NEWTON_DECIDING)
# Environment policy (R3.5), the same within a stage and across stages:
# * GENERATOR_ENV_KEYS must be equal everywhere (ENV_MISMATCH): versions, bit generator,
#   tuple rule, and `probe_event`, the digest of the event decisions of a small fixed
#   simulation that every job runs. Hosts that decide an event differently never mix.
# * HOST_ENV_KEYS may differ and are recorded with their distribution: runner images roll
#   out gradually and the CPU type is not selectable on GitHub-hosted runners.
#   `probe_float` is the digest of the raw floating-point arrays of the same simulation;
#   different values show last-digit differences between hosts (expected, reported).
GENERATOR_ENV_KEYS = ("numpy", "python", "bitgenerator", "tuple_rule", "probe_event")
IMAGE_KEYS = ("runner_image_os", "runner_image_version")
CPU_KEYS = ("cpu_model", "cpu_features")
HOST_ENV_KEYS = IMAGE_KEYS + CPU_KEYS + ("probe_float",)
ENV_KEYS = GENERATOR_ENV_KEYS + HOST_ENV_KEYS
CPU_FEATURES = ("SSE42", "AVX", "FMA3", "AVX2", "AVX512F", "AVX512_SKX", "AVX512_ICL")
# Versioned implementation specification for sample-level numerical integrity. Not part
# of the v6.9 pre-registration (see 2026-12-21 spec document); recorded in every artifact.
NUMERIC_SPEC = "gateb-numeric-integrity-v1"
SHARD_FAILURE_KIND = "gateb_v69_stage1_shard_integrity_failure"
JOB_MANIFEST_KIND = "gateb_v69_stage1_job_manifest"
PRICE_ARRAYS = {"closes": 3, "opens": 3, "spy_close": 2, "spy_open": 2}   # index rank
PRICE_TYPES = ("price_nonfinite", "price_nonpositive")
SAMPLE_FIELDS = ("sample", "dataset", "stock", "session", "direction")
# Cross-stage provenance policy (R3.1): calibration and stage 1 are separate runs on
# different commits by design (the calibration file is committed between them), so
# git_sha / run_id may differ and are only reported. Code identity across stages is
# enforced by the stat-module and orchestrator shas and, from R3.1, by the CLI and
# workflow file shas. Selection additionally requires complete (non-null) Actions
# provenance for both stages; missing provenance is never treated as verified.
CROSS_STAGE_EQUAL = ("cli_sha256", "workflow_file_sha256")
SELECTION_REQUIRED = ("git_sha", "run_id", "cli_sha256", "workflow_file_sha256")
PROVENANCE_KEYS = ("git_sha", "workflow_ref", "workflow_sha", "run_id", "run_attempt",
                   "cli_sha256", "workflow_file_sha256")
PROVENANCE_STAGE_KEYS = ("git_sha", "workflow_ref", "workflow_sha", "run_id", "cli_sha256",
                         "workflow_file_sha256")      # must agree within one stage run
INTEGRITY_PHASES = ("null", "newton", "grid", "restart")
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

    def __init__(self, code: str, detail: str = "", diagnostics: dict | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.diagnostics = diagnostics      # structured findings (never a merged result)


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


def _need(cond: bool, code: str, detail: str = "", diagnostics: dict | None = None) -> None:
    if not cond:
        raise MergeError(code, detail, diagnostics)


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
           "skipped": {ph: [[_fin(v) for v in c[:3]] + [c[3]] + [_fin(v) for v in c[4:]]
                            for c in cal.skipped.get(ph, [])]
                       for ph in ("newton", "restart")},
           "numerical_rules": M.NUMERICAL_RULES,
           "sample_integrity": _integrity_record(cal.integrity),
           "numeric_spec": NUMERIC_SPEC, "provenance": _provenance(),
           "kappa": sim.KAPPA, "env": _env(),
           "newton_windows": newton_windows, "grid_windows": grid_windows,
           "stat_modules_sha256": V.stat_modules_sha256(pkg_dir()),
           "orchestrator_sha256": orchestrator_sha256(pkg_dir())}
    runtime = {"s": s, "g": g, "sid": sc.sid, **tm}
    return rec, runtime


def _integrity_record(integ: dict) -> dict:
    ev = integ.get("invalid_evaluations", {}) if integ else {}
    sm = integ.get("invalid_samples", {}) if integ else {}
    return {"invalid_evaluations": {ph: int(ev.get(ph, 0)) for ph in INTEGRITY_PHASES},
            "invalid_samples": {t: int(sm.get(t, 0)) for t in M.INTEGRITY_TYPES},
            "first": (integ or {}).get("first")}


def _is_nat(x) -> bool:
    return _is_int(x) and x >= 0


def _check_first(first, counts: dict, g: int, *, context: str) -> None:
    """Shape and ranges of a first-offending-location object (integrity_counts output,
    plus chunk / v / phase in calibration). context: "stage1" or "calibration"."""
    _need(isinstance(first, dict) and first.get("type") in M.INTEGRITY_TYPES,
          "MALFORMED", "first: type")
    t = first["type"]
    _need(counts.get(t, 0) >= 1, "MALFORMED", "first: type has no count")
    t_len, _rho, _d = sim.COMBOS[g]
    n_time = sim.PRE + t_len + C.HOLD_DAYS - 1
    extra = {"chunk", "v", "phase"} if context == "calibration" else set()
    if t in PRICE_TYPES:
        _need(set(first) == {"type", "array", "index"} | extra, "MALFORMED", "first: price keys")
        arr, idx = first["array"], first["index"]
        _need(arr in PRICE_ARRAYS and isinstance(idx, list) and len(idx) == PRICE_ARRAYS[arr]
              and all(_is_nat(x) for x in idx), "MALFORMED", "first: price index")
        _need(idx[-1] < n_time and (idx[-1] >= 1 if arr in ("opens", "spy_open") else True)
              and (idx[1] < sim.N_STOCKS if PRICE_ARRAYS[arr] == 3 else True),
              "MALFORMED", "first: price index range")
        if context == "stage1":
            _need(idx[0] == 0, "MALFORMED", "first: stage-1 data set index")
    else:
        _need(set(first) == {"type", *SAMPLE_FIELDS} | extra, "MALFORMED", "first: sample keys")
        _need(all(_is_nat(first[k]) for k in SAMPLE_FIELDS) and first["stock"] < sim.N_STOCKS
              and first["direction"] in (0, 1) and first["session"] < t_len - 1,
              "MALFORMED", "first: sample location")
        if context == "stage1":
            _need(first["dataset"] == 0, "MALFORMED", "first: stage-1 data set index")


def _check_integrity(rec: dict, nm: dict) -> None:
    si = rec.get("sample_integrity")
    _need(isinstance(si, dict) and set(si) == {"invalid_evaluations", "invalid_samples", "first"},
          "MALFORMED", "sample_integrity")
    ev, sm = si["invalid_evaluations"], si["invalid_samples"]
    _need(isinstance(ev, dict) and set(ev) == set(INTEGRITY_PHASES)
          and all(_is_int(ev[k]) and ev[k] >= 0 for k in ev), "MALFORMED", "invalid_evaluations")
    _need(isinstance(sm, dict) and set(sm) == set(M.INTEGRITY_TYPES)
          and all(_is_int(sm[k]) and sm[k] >= 0 for k in sm), "MALFORMED", "invalid_samples")
    any_eval, any_sample = sum(ev.values()) > 0, sum(sm.values()) > 0
    _need(any_eval == any_sample and (si["first"] is None) == (not any_eval),
          "MALFORMED", "sample_integrity counts")
    if any_eval:
        f = si["first"]
        _check_first(f, sm, rec["g"], context="calibration")
        ph, v, ch = f["phase"], f["v"], f["chunk"]
        _need(ph in INTEGRITY_PHASES and ev[ph] >= 1, "MALFORMED", "first: phase without invalid evaluation")
        _need(v == (1 if ph == "grid" else 0), "MALFORMED", "first: phase / sample variant")
        _need(_is_nat(ch) and ch < rec["chunks"][v], "MALFORMED", "first: chunk")
        _need(f["dataset"] < 100 if f["type"] not in PRICE_TYPES else f["index"][0] < 100,
              "MALFORMED", "first: pilot data set index")
    # an invalid grid evaluation is a non-finite grid objective (N3)
    _need(ev["grid"] <= nm["grid_nonfinite"], "CLASS_INCONSISTENT", "invalid grid evaluations")
    if rec.get("classification") != M.NUMERICAL_FAILURE:
        _need(ev["null"] == 0, "CLASS_INCONSISTENT", "settled null cell with invalid samples")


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


def _check_skipped(rec: dict, g: int, nm: dict) -> None:
    """Skipped line-search candidates: present exactly when a line search ended Newton, and
    every status and the event name recomputed here, not trusted from the record. A
    candidate compared through log returns (rule v3) carries its residual, which is
    compared again with the residual the restart ended on."""
    sk, res = rec.get("skipped"), rec.get("residual_max")
    _need(isinstance(sk, dict) and set(sk) == {"newton", "restart"}, "MALFORMED", "skipped")
    num = lambda v: isinstance(v, float) and math.isfinite(v)               # noqa: E731
    for ph, rows in sk.items():
        _need(isinstance(rows, list) and len(rows) <= 6 and all(
            isinstance(c, list) and len(c) in (4, 5) and all(v is None or num(v) for v in c[:3])
            and (len(c) == 5) == (c[3] in (M.NOT_BETTER, M.BETTER)) and all(map(num, c[4:]))
            for c in rows), "MALFORMED", "skipped candidates")
        st = [M.moment_status(*c[:3], sim.COMBOS[g][1], sim.KAPPA) for c in rows]
        for i, c in enumerate(rows):
            if len(c) == 5:
                _need(ph == "restart" and st[i] == M.MOMENT_OK and num(res),
                      "CLASS_INCONSISTENT", f"{ph}: comparison from log returns")
                st[i] = M.NOT_BETTER if c[4] >= res else M.BETTER
        _need(st == [c[3] for c in rows], "CLASS_INCONSISTENT", f"{ph}: candidate status")
        event = M.linesearch_event(st) if st else None
        _need(all(nm[f"{ph}_{e}"] == int(e == event) for e in M.LINESEARCH_EVENTS),
              "CLASS_INCONSISTENT", f"{ph}: line-search event vs skipped candidates")


def reverify_not_better(rec: dict, sc, g: int, newton_windows: int) -> None:
    """Rule v3 turns a stop into an exclusion, so the merge does not rely on the recorded
    residuals: the point the restart ended on (price levels) and every not_better candidate
    (log returns) are simulated again on the registered draws. Equality is exact: d_k are
    ratios of event counts and all hosts must decide events alike (probe_event)."""
    cands = [c for c in rec["skipped"]["restart"] if c[3] == M.NOT_BETTER]
    if not cands:
        return
    n = M.chunk_count(g, 0, newton_windows)
    _need(rec["chunks"][0] == n, "NOT_BETTER_REVERIFY", "chunk count")
    e, _nx, nc, _free = M.question_sets(sc.targets)
    tgt = dict(zip(C.QUESTIONS, sc.targets))

    def residual(f, *p):
        d = f(g, 0, n, sim.EffectParams(*p))
        return max(abs(d[q] - tgt[q]) for q in e + nc)
    p = rec["params"]
    _need(residual(M.pilot_d, p["mu_b"], p["mu_s"], p["lam_s"]) == rec["residual_max"],
          "NOT_BETTER_REVERIFY", "residual of the end point")
    for c in cands:
        _need(residual(M.pilot_d_log, c[0], c[1], math.exp(c[2])) == c[4],
              "NOT_BETTER_REVERIFY", "residual of a candidate")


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
    mismatch, mixed generator environments (ENV_MISMATCH; hosts may differ), a
    classification inconsistent with its own residual, skipped line-search candidates, restart flag, numerical-event counts or the moment condition
    (CLASS_INCONSISTENT), and any NUMERICAL_FAILURE cell (the stage stops; a cell is
    never silently excluded from K).
    """
    seen, numerical_fail, pvs = {}, [], set()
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
        nm = rec.get("numerical")
        _need(isinstance(nm, dict) and set(nm) == set(NUMERICAL_KEYS)
              and all(_is_int(nm[k]) and nm[k] >= 0 for k in nm), "MALFORMED", "numerical")
        _check_cal_structure(rec, sc, g, nm)
        _need(rec.get("numeric_spec") == NUMERIC_SPEC, "PROVENANCE", "numeric_spec")
        _need(rec.get("numerical_rules") == M.NUMERICAL_RULES, "PROVENANCE", "numerical_rules")
        _check_skipped(rec, g, nm)
        _check_integrity(rec, nm)
        _check_provenance(rec.get("provenance"))
        pvs.add(canonical(rec["provenance"]))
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
        reverify_not_better(rec, sc, g, newton_windows)
    missing = [c for c in candidate_cells() if c not in seen]
    _need(not missing, "MISSING_CELL", f"{len(missing)} cells, first {missing[:3]}")
    envs = [seen[c]["env"] for c in candidate_cells()]
    gen_env, hosts = _single_generator_env(envs, "calibration cells"), _hosts(envs)
    stage_pv = _stage_provenance(pvs)
    _need(not numerical_fail, "NUMERICAL_FAILURE",
          f"{len(numerical_fail)} cells, first {sorted(numerical_fail)[:3]}; calibration stops")
    excluded = sorted([list(c) for c, r in seen.items() if r["classification"] in EXCLUDING])
    k = M.k_cells([tuple(c) for c in excluded])
    cover = M.subsets_covered(k)
    body = {
        "kind": CAL_MERGED_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
        "stat_modules_sha256": expected_stat_sha, "orchestrator_sha256": expected_orch_sha,
        "newton_windows": newton_windows, "grid_windows": grid_windows, "kappa": sim.KAPPA,
        "env": gen_env, "numeric_spec": NUMERIC_SPEC, "provenance": stage_pv,
        "numerical_rules": M.NUMERICAL_RULES,
        # cells that are GRID_INFEASIBLE although a restart line search overflowed (rule v2)
        "outside_moment_cells": [list(c) for c in candidate_cells()
                                 if seen[c]["numerical"]["restart_linesearch_outside_moment"]],
        # the same with candidates shown to be no improvement from log returns (rule v3)
        "not_better_cells": [list(c) for c in candidate_cells()
                             if seen[c]["numerical"]["restart_linesearch_not_better"]],
        # hosts may differ (report only); cell_hosts: per cell [host index, run_attempt]
        "hosts": [dict(h, cells=n) for h, n in zip(hosts, _distribution(hosts, envs))],
        "host_mix": host_mix(hosts),
        "cell_hosts": [[hosts.index(host_env(seen[c]["env"])), seen[c]["provenance"]["run_attempt"]]
                       for c in candidate_cells()],
        "integrity_totals": {
            "invalid_evaluations": {ph: sum(seen[c]["sample_integrity"]["invalid_evaluations"][ph]
                                            for c in candidate_cells()) for ph in INTEGRITY_PHASES},
            "invalid_samples": {t: sum(seen[c]["sample_integrity"]["invalid_samples"][t]
                                       for c in candidate_cells()) for t in M.INTEGRITY_TYPES}},
        "cells": [{x: seen[c][x] for x in ("s", "sid", "g", "combo", "targets", "params",
                                          "classification", "residual_max", "exact_null_d",
                                          "newton_iters", "restarted", "chunks", "numerical",
                                          "skipped", "sample_integrity")}
                  for c in candidate_cells()],
        "excluded": [{"s": s, "g": g, "classification": seen[(s, g)]["classification"]}
                     for s, g in excluded],
        "K": [list(c) for c in k], "K_size": len(k), "k_sha256": M.k_sha256(k),
        "subset_coverage": {",".join(sorted(sub)): n for sub, n in cover.items()},
        "subsets_ok": all(n >= 1 for n in cover.values()),
    }
    # numerical content only: equal for two runs that agree in every cell. The
    # calibration sha also covers provenance and hosts, so it identifies one run.
    body["cells_sha256"] = sha256_of(body["cells"])
    body["calibration_sha256"] = sha256_of(body)
    return body


def verify_calibration(cal: dict) -> None:
    _need(isinstance(cal, dict) and cal.get("kind") == CAL_MERGED_KIND, "MALFORMED", "calibration kind")
    body = {x: cal[x] for x in cal if x != "calibration_sha256"}
    _need(sha256_of(body) == cal.get("calibration_sha256"), "PROVENANCE", "calibration checksum")
    k = [tuple(c) for c in cal["K"]]
    _need(M.k_sha256(k) == cal["k_sha256"], "PROVENANCE", "K checksum")


COMPARE_VALUES = ("params", "residual_max", "exact_null_d")
COMPARE_PATH = ("newton_iters", "restarted", "chunks", "numerical", "sample_integrity")


def _cpu_types(cal: dict) -> list:
    n: dict = {}
    for h in cal["hosts"]:
        key = (h["cpu_model"], h["cpu_features"])
        n[key] = n.get(key, 0) + h["cells"]
    return [{"cpu_model": m, "cpu_features": f, "cells": c}
            for (m, f), c in sorted(n.items(), key=lambda t: (str(t[0]), t[1]))]


def compare_calibrations(a: dict, b: dict) -> dict:
    """Cell-by-cell comparison of two complete calibration runs of the same code, on
    separate levels: values, computation path, classification, membership in K. Applies
    no tolerance and changes neither file. Verdict = the most serious level that differs."""
    for c in (a, b):
        verify_calibration(c)
    for key in ("prereg", "stat_modules_sha256", "orchestrator_sha256", "numeric_spec",
                "numerical_rules", "newton_windows", "grid_windows", "kappa"):
        _need(a[key] == b[key], "PROVENANCE", f"calibrations differ in {key}")
    check_stage_env(a["env"], b["env"])
    values, path, classes = [], [], []
    max_abs = max_rel = 0.0
    other_cpu = other_float = 0
    skipped_values, skipped_structure = [], []

    def host(cal, i):
        return cal["hosts"][cal["cell_hosts"][i][0]]
    for i, (x, y) in enumerate(zip(a["cells"], b["cells"])):
        cell = [x["s"], x["g"]]
        _need(cell == [y["s"], y["g"]], "MALFORMED", "cell order")
        other_cpu += any(host(a, i)[k] != host(b, i)[k] for k in CPU_KEYS)
        other_float += host(a, i)["probe_float"] != host(b, i)["probe_float"]
        u, w = ([c["residual_max"], *(v for f in ("params", "exact_null_d")
                                      for _k, v in sorted(c[f].items()))] for c in (x, y))
        d = max((abs(p - q) for p, q in zip(u, w)), default=0.0)
        rel = max((abs(p - q) / max(abs(p), abs(q)) for p, q in zip(u, w) if p != q), default=0.0)
        if any(x[f] != y[f] for f in COMPARE_VALUES):
            values.append({"cell": cell, "max_abs": d, "max_rel": rel})
            max_abs, max_rel = max(max_abs, d), max(max_rel, rel)
        # skipped candidates: their number and moment status are path, their coordinates
        # (often astronomically large) are values
        st = [{ph: [r[3] for r in c["skipped"][ph]] for ph in c["skipped"]} for c in (x, y)]
        if st[0] != st[1] or any(x[f] != y[f] for f in COMPARE_PATH):
            path.append(cell)
        if st[0] != st[1]:
            # not the same candidates: described here, coordinates are not paired up
            skipped_structure.append({
                "cell": cell, "statuses": {ph: [st[0][ph], st[1][ph]] for ph in st[0]},
                "candidate_count_mismatch": any(len(st[0][ph]) != len(st[1][ph]) for ph in st[0])})
        elif x["skipped"] != y["skipped"]:           # same number and statuses in both phases
            pq = [(p, q) for ph in x["skipped"]
                  for r, t in zip(x["skipped"][ph], y["skipped"][ph], strict=True)
                  for p, q in zip(r[:3] + r[4:], t[:3] + t[4:], strict=True) if p != q]
            # a coordinate is a finite float or null: run_calibration_task stores NaN/Inf as
            # null, the merge rejects any other value, and a file holding NaN/Inf fails the
            # checksum step of verify_calibration
            num = [(p, q) for p, q in pq if p is not None and q is not None]
            skipped_values.append({
                "cell": cell, "max_abs": max((abs(p - q) for p, q in num), default=0.0),
                "max_rel": max((abs(p - q) / max(abs(p), abs(q)) for p, q in num), default=0.0),
                "null_mismatch": len(num) < len(pq)})     # null on one side only
        if x["classification"] != y["classification"]:
            classes.append({"cell": cell, "a": x["classification"], "b": y["classification"]})
    ka, kb = set(map(tuple, a["K"])), set(map(tuple, b["K"]))
    k_diff = {"only_a": sorted(map(list, ka - kb)), "only_b": sorted(map(list, kb - ka))}
    verdict = ("K_DIFFERS" if ka != kb else "CLASSIFICATION_DIFFERS" if classes else
               "PATH_DIFFERS" if path else "VALUES_DIFFER" if values or skipped_values else "IDENTICAL")
    near = sorted(([abs(c["residual_max"] - sim.CALIB_TOLERANCE), c["s"], c["g"]]
                   for c in a["cells"]))[:5]
    return {"verdict": verdict, "cells": len(a["cells"]),
            # CPU evidence is measured, not assumed: separate jobs may share a CPU type
            "cpu_types": [_cpu_types(c) for c in (a, b)],
            "cells_on_a_different_cpu_type": other_cpu,
            "cells_with_a_different_float_probe": other_float,
            "cross_cpu_evidence": other_cpu > 0,
            # line-search candidates that were never a result: reported apart from max_abs/max_rel
            "skipped_structure_differs": skipped_structure,
            "skipped_coordinates_differ": skipped_values,
            "skipped_max_abs": max((c["max_abs"] for c in skipped_values), default=0.0),
            "skipped_max_rel": max((c["max_rel"] for c in skipped_values), default=0.0),
            "values_differ": values, "max_abs": max_abs, "max_rel": max_rel,
            "path_differs": path, "classification_differs": classes, "K_differs": k_diff,
            "nearest_to_tolerance_a": [{"distance": d, "cell": [s, g]} for d, s, g in near],
            "calibration_sha256": [a["calibration_sha256"], b["calibration_sha256"]],
            "cells_sha256": [a["cells_sha256"], b["cells_sha256"]],
            "hosts": [a["hosts"], b["hosts"]]}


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
            "max_rss_kb": max(max_rss_kb) if max_rss_kb else None,
            "jobs_by_host": _jobs_by_host(rows), "rows": rows}


def _jobs_by_host(rows: Sequence[dict]) -> list:
    jobs = {r["job"]: r["host"] for r in rows if "job" in r and "host" in r}
    n = [canonical(h) for h in jobs.values()]
    return [dict(json.loads(h), jobs=n.count(h)) for h in sorted(set(n))]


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


@functools.lru_cache(maxsize=1)
def _numeric_probe() -> tuple:
    """(probe_event, probe_float) of one fixed pilot chunk (the calibration's own area-5
    tuple g 7, chunk 0, at fixed parameters) and one fixed least-squares solve. Same
    functions as the calibration; the values are never used as a result."""
    import numpy as np
    rng, buy, sell, t_len, rho, n_lv = M._chunk(7, 0, 0, 100)
    shocks = sim.draw_shocks(rng, 100, sim.PRE + n_lv)
    mkt = sim.prices(shocks, buy, sell, rho, sim.EffectParams(0.002, -0.002, 1.3), sim.KAPPA)
    sm = sim.build_samples(mkt, buy, sell, t_len)
    ev, fl = hashlib.sha256(), hashlib.sha256()
    for a in (sm.level, sm.direction, *sim.events(sm)):
        ev.update(np.ascontiguousarray(a).astype(np.int64).tobytes())
    n = 3 * (len(sm.excess) // 3)
    lsq = np.linalg.lstsq(np.reshape(sm.sigma[:n], (-1, 3)), sm.excess[:n:3], rcond=None)[0]
    for a in (mkt.opens, mkt.closes, mkt.spy_open, mkt.spy_close, sm.excess, sm.mdd, sm.sigma, lsq):
        fl.update(np.ascontiguousarray(a, dtype=np.float64).tobytes())
    return ev.hexdigest(), fl.hexdigest()


def _cpu_model():
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def _cpu_features():
    """Instruction sets available to numpy's run-time dispatch (None if not readable)."""
    try:
        from numpy._core._multiarray_umath import __cpu_features__ as f
    except ImportError:
        return None
    return ",".join(k for k in CPU_FEATURES if f.get(k))


def _env() -> dict:
    """Execution environment (§5.2-4). Runner image from the GitHub-hosted runner
    variables ImageOS / ImageVersion; None outside Actions."""
    import platform
    import numpy as np
    probe_event, probe_float = _numeric_probe()
    return {"numpy": np.__version__, "python": platform.python_version(),
            "bitgenerator": M.BIT_GENERATOR.__name__, "tuple_rule": M.TUPLE_RULE,
            "probe_event": probe_event, "probe_float": probe_float,
            "runner_image_os": os.environ.get("ImageOS"),
            "runner_image_version": os.environ.get("ImageVersion"),
            "cpu_model": _cpu_model(), "cpu_features": _cpu_features()}


def generator_env(env: dict) -> dict:
    return {k: env[k] for k in GENERATOR_ENV_KEYS}


def host_env(env: dict) -> dict:
    return {k: env[k] for k in HOST_ENV_KEYS}


def _single_generator_env(envs: Sequence[dict], what: str) -> dict | None:
    """The one generator environment of a stage; ENV_MISMATCH names the differing keys."""
    if not envs:
        return None
    bad = [k for k in GENERATOR_ENV_KEYS if len({e[k] for e in envs}) != 1]
    _need(not bad, "ENV_MISMATCH", f"{what} ran under different " + ",".join(bad))
    return generator_env(envs[0])


def _hosts(envs: Sequence[dict]) -> list:
    """Distinct host environments in a fixed order."""
    return [json.loads(x) for x in sorted({canonical(host_env(e)) for e in envs})]


def _distribution(hosts: list, envs: Sequence[dict]) -> list:
    n = [canonical(host_env(e)) for e in envs]
    return [n.count(canonical(h)) for h in hosts]


def host_mix(hosts: list) -> dict:
    """What differs between the hosts of a stage (report only)."""
    return {"runner_images": len({tuple(h[k] for k in IMAGE_KEYS) for h in hosts}),
            "cpu_types": len({tuple(h[k] for k in CPU_KEYS) for h in hosts}),
            "float_results": len({h["probe_float"] for h in hosts})}


def _file_sha(rel: str):
    path = os.path.join(pkg_dir(), "..", "..", rel)
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _provenance() -> dict:
    """D-2: execution provenance. GitHub variables are None outside Actions."""
    e = os.environ.get
    return {"git_sha": e("GITHUB_SHA"), "workflow_ref": e("GITHUB_WORKFLOW_REF"),
            "workflow_sha": e("GITHUB_WORKFLOW_SHA"), "run_id": e("GITHUB_RUN_ID"),
            "run_attempt": e("GITHUB_RUN_ATTEMPT"),
            "cli_sha256": _file_sha("scripts/run_gateb_g2b.py"),
            "workflow_file_sha256": _file_sha(".github/workflows/gateb-g2b.yml")}


def _check_provenance(pv) -> None:
    _need(isinstance(pv, dict) and set(pv) == set(PROVENANCE_KEYS)
          and all(pv[k] is None or isinstance(pv[k], str) for k in pv), "PROVENANCE", "provenance")


def _stage_provenance(pvs: set) -> dict | None:
    """One provenance per stage run (run_attempt may differ: re-run of failed jobs)."""
    keys = {canonical({k: json.loads(p)[k] for k in PROVENANCE_STAGE_KEYS}) for p in pvs}
    _need(len(keys) <= 1, "PROVENANCE", "records come from different commits / runs / CLI")
    return json.loads(keys.pop()) if keys else None


def check_stage_env(cal_env: dict, env: dict) -> None:
    """Stage 1 (and repro) must run on the calibration's generator environment."""
    _need(all(cal_env.get(k) == env.get(k) for k in GENERATOR_ENV_KEYS), "ENV_MISMATCH",
          "environment differs from the calibration in " +
          ",".join(k for k in GENERATOR_ENV_KEYS if cal_env.get(k) != env.get(k)))


def _check_env(env) -> None:
    _need(isinstance(env, dict) and set(env) == set(ENV_KEYS)
          and env.get("tuple_rule") == M.TUPLE_RULE and env.get("bitgenerator") == "PCG64"
          and all(isinstance(env[k], str)
                  for k in ("numpy", "python", "probe_event", "probe_float"))
          and all(env[k] is None or isinstance(env[k], str) for k in IMAGE_KEYS + CPU_KEYS),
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
    try:
        cells, _used, seeds = M.run_cell(s, g, params, range(r_from, r_to), area=area, v=v,
                                         b_inner=b_inner, block_len=block_len, trace=trace)
    except M.SampleIntegrityError as e:
        # never aggregated: the shard becomes an explicit failure record (merge stops)
        return {"kind": SHARD_FAILURE_KIND, "schema": SCHEMA, "prereg": C.PREREG_VERSION,
                "numeric_spec": NUMERIC_SPEC, "area": area, "v": v, "s": s, "g": g,
                "r_from": r_from, "r_to": r_to, "where": e.where, "counts": e.counts,
                "first": e.first, "calibration_sha256": cal["calibration_sha256"],
                "stat_modules_sha256": V.stat_modules_sha256(pkg_dir()),
                "orchestrator_sha256": orchestrator_sha256(pkg_dir()), "env": _env(),
                "provenance": _provenance()}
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
            "numeric_spec": NUMERIC_SPEC, "provenance": _provenance(),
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
    _need(rec.get("numeric_spec") == NUMERIC_SPEC, "PROVENANCE", "numeric_spec")
    _check_provenance(rec.get("provenance"))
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


def validate_failure_record(rec: dict, cal: dict, *, area: int, v: int, r_range: tuple,
                            expected_stat_sha: str, expected_orch_sha: str) -> None:
    """A SAMPLE_INTEGRITY finding counts only if the failure record itself is valid and
    belongs to this calibration, code and assigned shard range."""
    _need(rec.get("kind") == SHARD_FAILURE_KIND and rec.get("schema") == SCHEMA, "MALFORMED",
          "failure kind/schema")
    _need(rec.get("prereg") == C.PREREG_VERSION and rec.get("numeric_spec") == NUMERIC_SPEC,
          "PROVENANCE", "failure prereg/numeric_spec")
    _need(rec.get("calibration_sha256") == cal["calibration_sha256"], "PROVENANCE",
          "failure calibration sha")
    _need(rec.get("stat_modules_sha256") == expected_stat_sha
          and rec.get("orchestrator_sha256") == expected_orch_sha, "PROVENANCE", "failure code sha")
    s, g, a, b = rec.get("s"), rec.get("g"), rec.get("r_from"), rec.get("r_to")
    _need(rec.get("area") == area and rec.get("v") == v, "PROVENANCE", "failure area/v")
    _need(all(_is_int(x) for x in (s, g, a, b)) and [s, g] in cal["K"]
          and r_range[0] <= a < b <= r_range[1], "MALFORMED", "failure shard range")
    w = rec.get("where")
    _need(isinstance(w, dict) and set(w) == {"area", "v", "s", "g", "r"}
          and (w["area"], w["v"], w["s"], w["g"]) == (area, v, s, g)
          and _is_int(w["r"]) and a <= w["r"] < b, "MALFORMED", "failure location outside its shard")
    cnt = rec.get("counts")
    _need(isinstance(cnt, dict) and set(cnt) == set(M.INTEGRITY_TYPES)
          and all(_is_nat(cnt[t]) for t in cnt) and sum(cnt.values()) > 0, "MALFORMED",
          "failure counts")
    _check_first(rec.get("first"), cnt, g, context="stage1")
    _check_env(rec.get("env"))
    _check_provenance(rec.get("provenance"))


def validate_manifest(man: dict, cal: dict, *, expected_stat_sha: str | None = None,
                      expected_orch_sha: str | None = None) -> None:
    """Structure of one job manifest. Whether the set of manifests matches the shard
    files is checked by `manifest_findings` (merge)."""
    _need(isinstance(man, dict) and man.get("kind") == JOB_MANIFEST_KIND
          and man.get("schema") == SCHEMA and man.get("numeric_spec") == NUMERIC_SPEC,
          "MALFORMED", "manifest kind")
    _need(man.get("calibration_sha256") == cal["calibration_sha256"], "PROVENANCE",
          "manifest calibration sha")
    if expected_stat_sha is not None:
        _need(man.get("stat_modules_sha256") == expected_stat_sha
              and man.get("orchestrator_sha256") == expected_orch_sha, "PROVENANCE",
              "manifest code sha")
    j, n, sz = man.get("job"), man.get("n_jobs"), man.get("shard_size")
    _need(_is_int(n) and 1 <= n <= MAX_MATRIX_JOBS and _is_int(j) and 0 <= j < n
          and _is_int(sz) and sz >= 1, "MALFORMED", "manifest job / n_jobs / shard_size")
    def shard(t):
        return isinstance(t, list) and len(t) == 4 and all(_is_int(y) for y in t)
    lists = [man.get(k) for k in ("assigned", "completed", "not_run")]
    _need(all(isinstance(x, list) and all(shard(t) for t in x) for x in lists),
          "MALFORMED", "manifest shard lists")
    assigned, done, not_run = (list(map(tuple, x)) for x in lists)
    _need(len(assigned) == len(set(assigned)), "MALFORMED", "manifest assigns a shard twice")
    _need(all(k in man for k in ("failed", "error_shard", "error", "error_stage")),
          "MALFORMED", "manifest state fields")
    status, failed, err = man.get("status"), man["failed"], man["error_shard"]
    _need(status in ("completed", "failed", "error"), "MALFORMED", "manifest status")
    _need(failed is None or (isinstance(failed, dict) and shard(failed.get("shard"))),
          "MALFORMED", "manifest failed shard")
    _need(err is None or shard(err), "MALFORMED", "manifest error shard")
    # status <-> state fields: exactly one terminal state
    _need((status == "failed") == (failed is not None)
          and (status == "error") == (err is not None), "MALFORMED", "manifest status vs state")
    if status == "error":
        _need(isinstance(man["error"], str) and man["error"] != ""
              and man["error_stage"] in ("run", "write"), "MALFORMED", "manifest error fields")
    else:
        _need(man["error"] is None and man["error_stage"] is None, "MALFORMED",
              "manifest error fields")
    _need(status != "completed" or not not_run, "MALFORMED", "manifest status vs lists")
    # execution order: assigned == completed + [failed | error shard] + not_run
    mid = [tuple(failed["shard"])] if failed is not None else ([tuple(err)] if err is not None else [])
    _need(done + mid + not_run == assigned, "MALFORMED", "manifest partition")
    _check_env(man.get("env"))
    _check_provenance(man.get("provenance"))


def manifest_findings(manifests: list, shard_ranges: list, failure_ranges: list,
                      stage_pv: dict | None) -> list:
    """Correspondence between the job manifests and the files that reached the merge.
    Returns a list of [code, detail]; empty means the manifests account exactly for
    every shard and failure record and every job finished."""
    out = []
    if not manifests:
        return [["MISSING_MANIFEST", "no job manifest"]]
    ns = {m["n_jobs"] for m in manifests}
    if len(ns) != 1:
        out.append(["MANIFEST_MISMATCH", f"different n_jobs {sorted(ns)}"])
    jobs = [m["job"] for m in manifests]
    if len(jobs) != len(set(jobs)):
        out.append(["DUPLICATE", "two manifests for one job"])
    if len(ns) == 1:
        missing = sorted(set(range(ns.pop())) - set(jobs))
        if missing:
            out.append(["MISSING_MANIFEST", f"jobs without manifest {missing[:5]}"])
    unfinished = sorted(m["job"] for m in manifests if m["status"] != "completed")
    if unfinished:
        errs = sorted(tuple(m["error_shard"]) for m in manifests if m["error_shard"])
        out.append(["JOB_INCOMPLETE", f"jobs not completed {unfinished[:5]}; "
                                      f"error shards {errs[:3]}"])
    assigned = [tuple(t) for m in manifests for t in m["assigned"]]
    if len(assigned) != len(set(assigned)):
        out.append(["DUPLICATE", "a shard is assigned to two jobs"])
    done = {tuple(t) for m in manifests for t in m["completed"]}
    failed = {tuple(m["failed"]["shard"]) for m in manifests if m["failed"]}
    files, fails = set(map(tuple, shard_ranges)), set(map(tuple, failure_ranges))
    if done != files:
        out.append(["MANIFEST_MISMATCH",
                    f"completed without file {sorted(done - files)[:3]}; "
                    f"file not completed {sorted(files - done)[:3]}"])
    if failed != fails:
        out.append(["MANIFEST_MISMATCH", f"failed shards {sorted(failed)[:3]} vs failure "
                                         f"records {sorted(fails)[:3]}"])
    errors = {tuple(m["error_shard"]) for m in manifests if m["error_shard"]}
    if errors & (files | fails):
        out.append(["MANIFEST_MISMATCH", f"error shard with a file {sorted(errors & (files | fails))[:3]}"])
    if set(assigned) != files | fails | errors | {tuple(t) for m in manifests for t in m["not_run"]}:
        out.append(["MANIFEST_MISMATCH", "assigned shards not accounted for"])
    if stage_pv is not None:
        for m in manifests:
            if {k: m["provenance"][k] for k in PROVENANCE_STAGE_KEYS} != stage_pv:
                out.append(["PROVENANCE", f"manifest of job {m['job']} from another run"])
                break
    return out


def _partition_diagnostics(k: list, entries: list, r_range: tuple) -> dict:
    """entries: (s, g, r_from, r_to, kind). Every problem, not only the first."""
    lo, hi = r_range
    by: dict = {}
    for s, g, a, b, kind in entries:
        by.setdefault((s, g), []).append((a, b, kind))
    missing = [list(c) for c in k if c not in by]
    gaps, overlaps = [], []
    for c in k:
        pos = lo
        for a, b, kind in sorted(by.get(c, [])):
            if a < pos:
                overlaps.append([c[0], c[1], a])
            elif a > pos:
                gaps.append([c[0], c[1], pos, a])
            pos = max(pos, b)
        if c in by and pos < hi:
            gaps.append([c[0], c[1], pos, hi])
    return {"missing_cells": missing, "gaps": gaps, "overlaps": overlaps}


def merge_stage1(shards: Iterable[dict], cal: dict, *, expected_stat_sha: str,
                 expected_orch_sha: str, area: int = M.AREA_STAGE1, v: int = 0,
                 r_range: tuple = M.STAGE1_R, b_inner: int = C.SIM_INNER_REPS,
                 block_len: int = C.BLOCK_LENGTH, manifests: Iterable[dict] | None = None) -> dict:
    verify_calibration(cal)
    _need(cal["subsets_ok"], "SUBSETS", "a true-null subset has no K cell")
    check_calibration_code(cal, expected_stat_sha, expected_orch_sha)
    shards = list(shards)
    manifests = list(manifests or [])
    for man in manifests:
        validate_manifest(man, cal, expected_stat_sha=expected_stat_sha,
                          expected_orch_sha=expected_orch_sha)
    by_cell: dict = {}
    failures, entries = [], []
    shard_shas, envs, pvs = [], [], set()
    for rec in shards:
        if isinstance(rec, dict) and rec.get("kind") == SHARD_FAILURE_KIND:
            # validated like a shard: a malformed or foreign failure is MALFORMED /
            # PROVENANCE, never accepted as an integrity finding
            validate_failure_record(rec, cal, area=area, v=v, r_range=r_range,
                                    expected_stat_sha=expected_stat_sha,
                                    expected_orch_sha=expected_orch_sha)
            failures.append(rec)
        else:
            validate_shard(rec, cal, area=area, v=v, r_range=r_range,
                           expected_stat_sha=expected_stat_sha, expected_orch_sha=expected_orch_sha,
                           b_inner=b_inner, block_len=block_len)
            by_cell.setdefault((rec["s"], rec["g"]), []).append(rec)
        entries.append((rec["s"], rec["g"], rec["r_from"], rec["r_to"], rec["kind"]))
        shard_shas.append(sha256_of(rec))
        envs.append(rec["env"])
        pvs.add(canonical(rec["provenance"]))
    k = [tuple(c) for c in cal["K"]]
    diag = _partition_diagnostics(k, entries, r_range)
    diag["identical_files"] = len(shard_shas) - len(set(shard_shas))
    diag["not_run"] = sorted({tuple(t) for m in manifests for t in m["not_run"]})
    diag["integrity_failures"] = [
        {"s": f["s"], "g": f["g"], "r_from": f["r_from"], "r_to": f["r_to"], "r": f["where"]["r"],
         "counts": f["counts"], "first": f["first"]} for f in sorted(
            failures, key=lambda f: (f["s"], f["g"], f["r_from"]))]
    gen_env = _single_generator_env(envs + [m["env"] for m in manifests], "shards / jobs")
    if gen_env:
        check_stage_env(cal["env"], gen_env)
    hosts = _hosts(envs + [m["env"] for m in manifests])
    stage_pv = _stage_provenance(pvs)
    diag["manifest_findings"] = manifest_findings(
        manifests, [e[:4] for e in entries if e[4] != SHARD_FAILURE_KIND],
        [e[:4] for e in entries if e[4] == SHARD_FAILURE_KIND], stage_pv)
    if failures:      # fail closed; all partition findings are reported alongside
        tot = {t: sum(f["counts"][t] for f in failures) for t in M.INTEGRITY_TYPES}
        raise MergeError("SAMPLE_INTEGRITY", f"{len(failures)} shards; counts {tot}", diag)
    # a job that stopped with an error is the root cause of the gaps it leaves: report it
    # as JOB_INCOMPLETE (gaps and other findings stay in the diagnostics)
    for code, detail in diag["manifest_findings"]:
        if code == "JOB_INCOMPLETE":
            raise MergeError(code, detail, diag)
    _need(diag["identical_files"] == 0, "DUPLICATE", "identical shard files", diag)
    _need(not diag["missing_cells"], "MISSING_CELL",
          f"{len(diag['missing_cells'])} cells, first {diag['missing_cells'][:3]}", diag)
    _need(not diag["overlaps"], "DUPLICATE", f"overlapping r, first {diag['overlaps'][:3]}", diag)
    _need(not diag["gaps"], "MISSING_SHARD", f"gaps, first {diag['gaps'][:3]}", diag)
    # every shard file must be accounted for by a completed job manifest (and nothing
    # else); a missing manifest, an unfinished job or a mismatch blocks the merge
    if diag["manifest_findings"]:
        code, detail = diag["manifest_findings"][0]
        raise MergeError(code, detail, diag)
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
            "env": gen_env,
            "hosts": [dict(h, shards=n, jobs=j) for h, n, j in zip(
                hosts, _distribution(hosts, envs),
                _distribution(hosts, [m["env"] for m in manifests]))],
            "host_mix": host_mix(hosts), "hosts_calibration": cal["hosts"],
            "env_calibration": cal["env"], "numeric_spec": NUMERIC_SPEC,
            "provenance": stage_pv, "provenance_calibration": cal["provenance"],
            "shards": len(shard_shas), "shard_sha256s": sorted(shard_shas),
            "boot_seed_duplicates": M.duplicate_count(all_seeds), "cells": out_cells,
            # partition-independent: identical for any sharding of the same replicates
            "cells_sha256": sha256_of(out_cells)}
    # merged_sha256 also covers the shard list, so it identifies one particular run and
    # differs between partitions; cells_sha256 identifies the statistical content.
    body["merged_sha256"] = sha256_of(body)
    return body


def _check_stage_pv(pv) -> None:
    _need(isinstance(pv, dict) and set(pv) == set(PROVENANCE_STAGE_KEYS)
          and all(pv[k] is None or isinstance(pv[k], str) for k in pv), "PROVENANCE",
          "stage provenance structure")


def check_cross_stage_provenance(pv_stage1, pv_cal, pv_cal_recorded) -> dict:
    """Policy (see CROSS_STAGE_EQUAL): structures must be valid; the calibration
    provenance recorded in the merged file must equal the calibration's; CLI and
    workflow file shas must be equal across the stages (null on one side only is a
    mismatch). git_sha / run_id may differ. Returns the comparison for reporting."""
    for pv in (pv_stage1, pv_cal, pv_cal_recorded):
        _check_stage_pv(pv)
    _need(pv_cal_recorded == pv_cal, "PROVENANCE", "merged file names another calibration run")
    for key in CROSS_STAGE_EQUAL:
        _need(pv_stage1[key] == pv_cal[key], "PROVENANCE", f"{key} differs between stages")
    return {"same_commit": pv_stage1["git_sha"] == pv_cal["git_sha"],
            "complete": all(pv[key] is not None for pv in (pv_stage1, pv_cal)
                            for key in SELECTION_REQUIRED)}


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
    _need(merged.get("numeric_spec") == NUMERIC_SPEC and cal.get("numeric_spec") == NUMERIC_SPEC,
          "PROVENANCE", "numeric_spec")
    check_cross_stage_provenance(merged.get("provenance"), cal.get("provenance"),
                                 merged.get("provenance_calibration"))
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
    pv = check_cross_stage_provenance(merged["provenance"], cal["provenance"],
                                      merged["provenance_calibration"])
    _need(pv["complete"], "PROVENANCE",
          "selection requires complete Actions provenance for calibration and stage 1")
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


def _host_set(hosts: list, keys: Sequence) -> set:
    return {tuple(h[k] for k in keys) for h in hosts}


def report(merged: dict, cal: dict) -> dict:
    verify_calibration(cal)
    verify_merged(merged, cal)
    k = len(merged["cells"])
    conf_sim = 1 - Fraction(5, 100) / k
    calrow = {(c["s"], c["g"]): c for c in cal["cells"]}
    out = {"K_size": k, "k_sha256": cal["k_sha256"], "excluded": cal["excluded"],
           "cells_sha256": merged["cells_sha256"], "env_stage1": merged["env"],
           "env_calibration": cal["env"],
           "provenance_stage1": merged["provenance"],
           "provenance_calibration": cal["provenance"],
           "provenance_cross_stage": check_cross_stage_provenance(
               merged["provenance"], cal["provenance"], merged["provenance_calibration"]),
           "hosts_stage1": merged["hosts"], "hosts_calibration": cal["hosts"],
           "host_mix_stage1": merged["host_mix"], "host_mix_calibration": cal["host_mix"],
           "runner_image_same_as_calibration": _host_set(merged["hosts"], IMAGE_KEYS)
           == _host_set(cal["hosts"], IMAGE_KEYS),
           "cpu_same_as_calibration": _host_set(merged["hosts"], CPU_KEYS)
           == _host_set(cal["hosts"], CPU_KEYS),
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
        if rec["kind"] == SHARD_FAILURE_KIND:
            out.append({"s": s, "g": g, "reps": REPRO_PREFIX, "identical": False,
                        "integrity_failure": {"counts": rec["counts"], "first": rec["first"]}})
            continue
        same = all(rec["digests"][p] == rows[(s, g)]["procedures"][p]["repro_prefix"]
                   for p in M.PROCEDURE_ORDER)
        out.append({"s": s, "g": g, "reps": REPRO_PREFIX, "identical": same})
    env, menv = _env(), merged["env"]
    # D-4: report the environment comparison explicitly; a different runner image is
    # not assumed to be numerically irrelevant, it is shown next to the result.
    return {"merged_sha256": merged["merged_sha256"], "cells": out,
            "all_identical": all(c["identical"] for c in out), "env": env,
            "env_stage1": menv, "hosts_stage1": merged["hosts"],
            "generator_env_same": all(env.get(k) == menv.get(k) for k in GENERATOR_ENV_KEYS),
            # True only if stage 1 ran entirely on this image / CPU type
            "runner_image_same": _host_set(merged["hosts"], IMAGE_KEYS)
            == _host_set([env], IMAGE_KEYS),
            "cpu_same": _host_set(merged["hosts"], CPU_KEYS) == _host_set([env], CPU_KEYS),
            "provenance": _provenance()}
