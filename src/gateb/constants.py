"""Pre-registered constants for Gate B (single source of truth).

Every value here is fixed by the pre-registration document named in
PREREG_VERSION. Changing one requires a new pre-registration version and
owner approval; tests pin these values.
"""
from __future__ import annotations

from fractions import Fraction

PREREG_VERSION = "v6.9"

# Questions and family (§3.2)
QUESTIONS = ("B1", "B2", "B3")
FAMILY_SIZE = 3
ALPHA = Fraction(5, 100)

# Comparison groups (§1.4)
GROUP_HIGH = "GE2"   # level >= 2
GROUP_ZERO = "L0"    # level == 0
GROUP_ONE = "L1"     # descriptive only

# Signal kinds and priority (§1.2), highest first
SIGNAL_KINDS = ("START", "RECOVERY", "POST_GAP", "CHANGE")

# Outcome thresholds (§3.1)
OUT_THRESHOLD = Fraction(5, 1000)      # x > +0.5%p
UNDER_THRESHOLD = Fraction(-5, 1000)   # x < -0.5%p
HOLD_DAYS = 20                         # E .. E+19
VOL_WINDOW = 252
VOL_MIN_RETURNS = 200
VOL_MIN = Fraction(5, 100)
VOL_MAX = Fraction(3, 1)

# Testability (§4.1) and downgrades (§4.2)
MIN_OBSERVED_PER_GROUP = 30
MIN_DISTINCT_ENTRY_DAYS = 10
MIN_T = 100
MAX_EXCLUSION_RATE = Fraction(10, 100)
MIN_VALID_REPLICATE_RATE = Fraction(95, 100)
MAX_CI_WIDTH = Fraction(50, 100)

# Bootstrap (§5)
BLOCK_LENGTH = 20
SENSITIVITY_BLOCK_LENGTHS = (40, 60)
REPLICATES = 10_000
BOOTSTRAP_SEED = 20261215

# Simulation (§7)
SIM_TOLERANCE = Fraction(6, 100)       # one-sided 95% Clopper-Pearson upper bound
SIM_CONFIDENCE = Fraction(95, 100)
SIM_OUTER_REPS = 10_000
SIM_INNER_REPS = 999
SIM_SEED = 20261216
