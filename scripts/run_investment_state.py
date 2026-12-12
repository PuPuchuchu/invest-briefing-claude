"""Investment State v1 shadow runner (design v1.2; DEC-070).

Reads the routine's existing outputs (SEC summary.json, ticker JSONs, price
result JSONs), evaluates every ticker, validates the value-free record
against the allow-list and writes it owner-only. Prints counts only -- no
levels, readings or values -- so nothing about the state reaches the
briefing during the shadow run (S2).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.state.inputs import build_inputs, index_price_results, index_summary  # noqa: E402
from src.state.investment_state import evaluate  # noqa: E402
from src.state.record import build_record, write_record  # noqa: E402


def _load(path: Path):
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", required=True, type=Path)
    ap.add_argument("--sec-dir", required=True, type=Path)
    ap.add_argument("--price-json", required=True, type=Path, nargs="+")
    ap.add_argument("--evaluation-date", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--code-sha", required=True)
    ap.add_argument("--prompt-version", required=True)
    ap.add_argument("--prompt-sha256", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    summary = index_summary(_load(a.summary))
    prices = index_price_results(_load(p) for p in a.price_json)
    states = []
    for ticker in sorted(set(summary) | set(prices)):
        tj_path = a.sec_dir / f"{ticker}.json"
        tj = _load(tj_path) if tj_path.is_file() else None
        inp = build_inputs(ticker, a.evaluation_date, summary.get(ticker), tj, prices.get(ticker))
        states.append(evaluate(inp))
    record = build_record(run_id=a.run_id, evaluation_date=a.evaluation_date,
                          code_sha=a.code_sha, prompt_version=a.prompt_version,
                          prompt_sha256=a.prompt_sha256, states=states)
    write_record(record, a.out)
    evaluated = sum(1 for s in states if s["status"] == "EVALUATED")
    print(f"STATE_RECORD tickers={len(states)} evaluated={evaluated} "
          f"undetermined={len(states) - evaluated}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
