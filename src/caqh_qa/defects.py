"""Defect-register-driven xfail markers.

Usage:
    from caqh_qa.defects import expect_defect

    @expect_defect("DEF-008")
    def test_id_list_query_is_distinct(...):
        ...

Semantics
---------
open              -> xfail(strict=True)   fix flips it to a hard failure -> remove marker
pending_decision  -> xfail(strict=False)  behaviour unconfirmed; either result is tolerated
fixed             -> no marker            test must now pass
wont_fix          -> skip                 permanently accepted
unknown id        -> hard error at collection time
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal

import pytest
import yaml

Status = Literal["open", "fixed", "wont_fix", "pending_decision"]
VALID_STATUSES: set[str] = {"open", "fixed", "wont_fix", "pending_decision"}


@dataclass(frozen=True)
class Defect:
    id: str
    severity: str
    status: Status
    title: str
    outcomes: tuple[int, ...] = ()
    layers: tuple[str, ...] = ()
    blocked_by: str | None = None

    @property
    def is_open(self) -> bool:
        return self.status == "open"


@dataclass(frozen=True)
class DefectRegister:
    meta: dict[str, Any]
    defects: dict[str, Defect] = field(default_factory=dict)

    def get(self, defect_id: str) -> Defect:
        try:
            return self.defects[defect_id]
        except KeyError:
            raise KeyError(
                f"Unknown defect id {defect_id!r}. "
                f"Add it to resources/defect_register.yaml. "
                f"Known: {sorted(self.defects)}"
            ) from None

    def by_status(self, status: Status) -> list[Defect]:
        return [d for d in self.defects.values() if d.status == status]

    def by_severity(self, severity: str) -> list[Defect]:
        return [d for d in self.defects.values() if d.severity == severity]


@lru_cache(maxsize=1)
def load_register() -> DefectRegister:
    from config.settings import load_settings

    path = load_settings().paths.abs("defect_register")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    defects: dict[str, Defect] = {}
    for did, body in (raw.get("defects") or {}).items():
        status = body.get("status")
        if status not in VALID_STATUSES:
            raise ValueError(
                f"{did}: invalid status {status!r}; expected one of {sorted(VALID_STATUSES)}"
            )
        defects[did] = Defect(
            id=did,
            severity=body["severity"],
            status=status,
            title=body["title"],
            outcomes=tuple(body.get("outcomes") or ()),
            layers=tuple(body.get("layers") or ()),
            blocked_by=body.get("blocked_by"),
        )
    return DefectRegister(meta=raw.get("meta") or {}, defects=defects)


def expect_defect(defect_id: str, *, note: str = "") -> Any:
    """Return the pytest marker appropriate to the defect's current status."""
    defect = load_register().get(defect_id)
    suffix = f" | {note}" if note else ""
    reason = f"{defect.id} [{defect.severity}] {defect.title}{suffix}"

    if defect.status == "open":
        return pytest.mark.xfail(strict=True, reason=reason)
    if defect.status == "pending_decision":
        blocked = f" (blocked by {defect.blocked_by})" if defect.blocked_by else ""
        return pytest.mark.xfail(strict=False, reason=f"{reason}{blocked}")
    if defect.status == "wont_fix":
        return pytest.mark.skip(reason=f"WONT_FIX: {reason}")
    return pytest.mark.defect(defect_id)  # fixed -> plain label, must pass