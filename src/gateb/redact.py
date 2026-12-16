"""Gate B output controls (engine design §8.2), stdlib only.

- `SafeLog`: log lines carry a code plus integer counts or short code strings.
  Floats, Decimals, Fractions and anything else are refused.
- `guarded`: top-level handler. Any exception becomes one line
  `GATEB_ERROR code=<code> module=<file> line=<n>`; the exception message,
  arguments, locals and traceback text are never written. InvariantViolation
  maps to GATEB_INTERNAL_INVARIANT (an implementation error, never a statistical
  result) and, like every error, produces no result file: the wrapped function
  is responsible for writing results only after it has fully succeeded.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Callable, Optional, TextIO

from .stats import InvariantViolation

_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_.:\-]{0,64}$")

ERROR_CODES = {
    InvariantViolation: "GATEB_INTERNAL_INVARIANT",
}
GENERIC_ERROR = "GATEB_ERROR_UNHANDLED"
EXIT_ERROR = 2


class UnsafeLogValue(TypeError):
    """A log call tried to emit a value that is not a code or a count."""


def _check_value(v) -> str:
    if type(v) is int:              # bool and int subclasses refused
        return str(v)
    if type(v) is str and _TOKEN.match(v):
        return v
    raise UnsafeLogValue("log values must be ints or short code tokens")


class SafeLog:
    """Writes `code key=value ...` lines with ints and code tokens only."""

    def __init__(self, stream: Optional[TextIO] = None):
        self._stream = stream

    def __call__(self, code: str, **fields) -> str:
        if type(code) is not str or not _CODE.match(code):
            raise UnsafeLogValue("log code must be an upper-case code")
        parts = [code]
        for k in sorted(fields):
            if not _TOKEN.match(k) or not k:
                raise UnsafeLogValue("log keys must be short tokens")
            parts.append(f"{k}={_check_value(fields[k])}")
        line = " ".join(parts)
        (self._stream or sys.stderr).write(line + "\n")
        return line


def error_code(exc: BaseException) -> str:
    for cls, code in ERROR_CODES.items():
        if isinstance(exc, cls):
            return code
    return GENERIC_ERROR


def _innermost(tb):
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    if last is None:
        return "unknown", 0
    return os.path.basename(last.tb_frame.f_code.co_filename), last.tb_lineno


def guarded(fn: Callable[[], int], stream: Optional[TextIO] = None) -> int:
    """Run fn(); on any Exception write only (code, module, line) and return 2.

    Exception chaining, messages and locals are dropped. KeyboardInterrupt and
    SystemExit propagate unchanged.
    """
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 — deliberate top-level boundary
        code = error_code(exc)
        module, line = _innermost(exc.__traceback__)
        del exc
        if not _TOKEN.match(module):
            module = "unknown"
        (stream or sys.stderr).write(f"GATEB_ERROR code={code} module={module} line={line}\n")
        return EXIT_ERROR
