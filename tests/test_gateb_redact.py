"""Gate B output controls (engine design §8.2)."""
import ast
import io
import pathlib
from decimal import Decimal
from fractions import Fraction

import pytest

from src.gateb import redact
from src.gateb.stats import InvariantViolation

GATEB = pathlib.Path(__file__).resolve().parents[1] / "src" / "gateb"
MARKER = "987.6543"


def test_safe_log_accepts_codes_and_counts():
    buf = io.StringIO()
    line = redact.SafeLog(buf)("SAMPLES_BUILT", n=12, question="B1")
    assert line == "SAMPLES_BUILT n=12 question=B1"
    assert buf.getvalue() == line + "\n"


@pytest.mark.parametrize("value", [987.6543, Decimal("987.6543"), Fraction(1, 3), True,
                                   "price 987.6543", "x" * 65, None, [1]])
def test_safe_log_refuses_values(value):
    buf = io.StringIO()
    with pytest.raises(redact.UnsafeLogValue):
        redact.SafeLog(buf)("CODE", v=value)
    assert buf.getvalue() == ""


def test_safe_log_refuses_bad_code():
    with pytest.raises(redact.UnsafeLogValue):
        redact.SafeLog(io.StringIO())("price=987.6543")


def _boom_value():
    raise ValueError(f"close was {MARKER}")


def _boom_invariant():
    raise InvariantViolation(f"d* {MARKER}")


def test_guarded_hides_message_and_maps_codes():
    buf = io.StringIO()
    assert redact.guarded(_boom_value, buf) == redact.EXIT_ERROR
    out = buf.getvalue()
    assert MARKER not in out
    assert out.startswith("GATEB_ERROR code=GATEB_ERROR_UNHANDLED module=test_gateb_redact.py line=")
    buf = io.StringIO()
    assert redact.guarded(_boom_invariant, buf) == redact.EXIT_ERROR
    assert "code=GATEB_INTERNAL_INVARIANT" in buf.getvalue()
    assert MARKER not in buf.getvalue()


def test_guarded_returns_function_result():
    assert redact.guarded(lambda: 0, io.StringIO()) == 0


def test_invariant_violation_writes_no_result_file(tmp_path):
    target = tmp_path / "result.json"

    def run():
        _boom_invariant()          # fails before the single final write
        target.write_text("{}")
        return 0

    assert redact.guarded(run, io.StringIO()) == redact.EXIT_ERROR
    assert not target.exists()


def test_no_print_in_gateb_package():
    for path in GATEB.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "print", f"print() in {path.name}"


def test_measurement_modules_do_not_import_numpy():
    for name in ("constants", "rng", "signals", "stats", "outcomes_core", "redact", "v69"):
        tree = ast.parse((GATEB / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.name.split(".")[0] != "numpy" for a in node.names), name
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "numpy", name
                assert node.module != "sim" and not (node.level and node.module == "sim"), name
