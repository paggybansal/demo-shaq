"""Safe access to the system under test (the provider_verification_ETL wheel).

The wheel is an *optional* dependency of this harness: L0 SQL guardrails run
against SQL captured from production logs, so the suite is useful before the
artefact is available. Anything that genuinely needs the wheel is skipped with
a loud, actionable reason.
"""

from __future__ import annotations

import importlib
import importlib.metadata as md
import inspect
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType


@dataclass(frozen=True)
class SutStatus:
    available: bool
    version: str | None
    reason: str | None = None

    def require(self) -> None:
        if not self.available:
            import pytest

            pytest.skip(f"SUT wheel unavailable: {self.reason}", allow_module_level=True)


@lru_cache(maxsize=1)
def sut_status() -> SutStatus:
    from config.settings import load_settings

    cfg = load_settings().sut
    try:
        importlib.import_module(cfg.package)
    except ImportError as exc:
        return SutStatus(
            False,
            None,
            f"cannot import {cfg.package!r} ({exc}). "
            f"Install the pinned artefact: pip install {cfg.wheel_name}=={cfg.pinned_version}",
        )

    for candidate in (cfg.wheel_name, cfg.wheel_name.replace("_", "-"), cfg.package):
        try:
            return SutStatus(True, md.version(candidate))
        except md.PackageNotFoundError:
            continue
    return SutStatus(True, None, "package importable but distribution metadata not found")


def sut_module(dotted: str) -> ModuleType:
    sut_status().require()
    return importlib.import_module(dotted)


@lru_cache(maxsize=1)
def sut_constants() -> ModuleType:
    from config.settings import load_settings

    return sut_module(f"{load_settings().sut.package}.utils.constants")


def sql_constant(name: str) -> str | None:
    """Return a SQL constant from the wheel, or None if absent / not a string."""
    value = getattr(sut_constants(), name, None)
    return value if isinstance(value, str) else None


def sut_source_files() -> list[Path]:
    """Every .py file shipped inside the installed wheel (for AST linting)."""
    from config.settings import load_settings

    sut_status().require()
    pkg = importlib.import_module(load_settings().sut.package)
    root = Path(inspect.getfile(pkg)).parent
    return sorted(root.rglob("*.py"))