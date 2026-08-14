"""Explicit polling. There is no time.sleep()-as-assertion anywhere in this suite."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class WaitTimeout(AssertionError):
    """Raised when a condition never became true within the budget."""


def wait_until(
    predicate: Callable[[], T],
    *,
    timeout: float = 120.0,
    interval: float = 3.0,
    desc: str = "condition",
    ignore: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Poll `predicate` until it returns something truthy.

    Returns the truthy value. Raises WaitTimeout with the last falsy value and
    last suppressed exception, so failures are diagnosable without a rerun.
    """
    deadline = time.monotonic() + timeout
    attempts = 0
    last_value: object = None
    last_error: BaseException | None = None

    while True:
        attempts += 1
        try:
            value = predicate()
            if value:
                return value
            last_value = value
        except ignore as exc:  # noqa: PERF203
            last_error = exc

        if time.monotonic() >= deadline:
            raise WaitTimeout(
                f"Timed out after {timeout:.0f}s / {attempts} attempts waiting for {desc}. "
                f"last_value={last_value!r} last_error={last_error!r}"
            )
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


def wait_for_absence(
    predicate: Callable[[], object],
    *,
    stable_for: float = 20.0,
    interval: float = 3.0,
    desc: str = "absence",
) -> None:
    """Assert something stays absent for `stable_for` seconds.

    Needed for negative assertions (e.g. DEF-001: prove Glue 2 never touches an
    orphaned retry row) where a naive single check would pass spuriously.
    """
    deadline = time.monotonic() + stable_for
    while time.monotonic() < deadline:
        found = predicate()
        if found:
            raise AssertionError(f"Expected {desc} to remain absent, but found: {found!r}")
        time.sleep(interval)