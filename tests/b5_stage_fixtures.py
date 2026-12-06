"""
Test-only fixture: valid GROWTH and DATA_SUFFICIENCY stages for fake
pipeline results (B5, D7 strict contract).

On an OK ticker the real orchestrator always builds both stages
(orchestrator.run_fundamentals_pipeline, stages["growth"] /
stages["data_sufficiency"], status OK), and the batch summary treats a
missing one as a contract violation. Fake pipelines in the batch tests
therefore carry them too.

The stage bodies are produced by the REAL production functions
(growth.calculate_growth -> data_sufficiency.classify_growth_data_sufficiency),
not hand-written dicts, so they follow the production stage contract.
Neither module imports the SEC history chain. With the default empty
inputs every component is MISSING / INSUFFICIENT_HISTORY, i.e. the stage a
company without usable history produces; callers can pass explicit
normalized / derived / historical inputs to control the values.
"""

from __future__ import annotations

import copy
from typing import Any

from src.fundamentals.data_sufficiency import classify_growth_data_sufficiency
from src.fundamentals.growth import calculate_growth


def b5_stages(normalized: dict | None = None, derived: dict | None = None,
              historical: dict | None = None) -> dict[str, Any]:
    growth = calculate_growth(normalized if normalized is not None else {"metrics": {}},
                              derived if derived is not None else {"derived_metrics": {}},
                              historical=historical)
    sufficiency = classify_growth_data_sufficiency(growth)
    return {
        "growth": {"status": "OK", "growth": growth},
        "data_sufficiency": {"status": "OK", "sufficiency": sufficiency},
    }


_DEFAULT = b5_stages()


def with_b5_stages(result: dict) -> dict:
    """Add the default valid stages to a fake pipeline result (in place, also
    returned). Existing growth / data_sufficiency stages are kept."""
    stages = result.setdefault("stages", {})
    for name, stage in _DEFAULT.items():
        stages.setdefault(name, copy.deepcopy(stage))
    return result
