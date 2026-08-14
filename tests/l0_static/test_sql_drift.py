"""LOG-08 - source-to-artefact parity.

Not xfail-marked: this test DISCHARGES LOG-08 rather than documenting it. Pass
= the deployed wheel's SQL matches the baseline captured from production logs,
so the analysis is valid. Fail = real, actionable drift.
"""

from __future__ import annotations

import difflib

import pytest

from caqh_qa.sql_analysis import SqlAnalyzer

pytestmark = [pytest.mark.layer("L0"), pytest.mark.requires_sut,
              pytest.mark.defect("LOG-08")]


def _captured(settings, name: str) -> SqlAnalyzer | None:
    path = settings.paths.abs("captured_sql") / f"{name}.sql"
    if not path.exists():
        return None
    analyzer = SqlAnalyzer(path.read_text(encoding="utf-8"), name=name)
    return analyzer if analyzer.is_populated else None


def test_wheel_version_matches_the_captured_baseline(settings):
    from caqh_qa.defects import load_register
    from caqh_qa.sut import sut_status

    baseline = load_register().meta.get("sut_version")
    assert sut_status().version == baseline == settings.sut.pinned_version, (
        f"Version mismatch - installed={sut_status().version} "
        f"register_baseline={baseline} pin={settings.sut.pinned_version}. "
        f"Re-baseline the analysis before trusting these tests."
    )


def test_wheel_sql_matches_captured_baseline(settings):
    from caqh_qa.sut import sql_constant

    drifted: list[str] = []
    compared = 0
    for name in settings.sut.sql_constants:
        baseline = _captured(settings, name)
        if baseline is None:
            continue
        raw = sql_constant(name)
        if raw is None:
            drifted.append(f"{name}: absent from the wheel")
            continue
        compared += 1
        actual = SqlAnalyzer(raw, name=name)
        if actual.normalised != baseline.normalised:
            diff = "\n".join(
                difflib.unified_diff(
                    baseline.normalised.split(),
                    actual.normalised.split(),
                    fromfile="captured", tofile="wheel", lineterm="", n=2,
                )
            )
            drifted.append(f"{name}:\n{diff[:1200]}")

    assert compared, "no SQL constants available to compare"
    assert not drifted, (
        "Deployed SQL differs from the captured baseline:\n\n"
        + "\n\n".join(drifted)
        + "\n\nRe-verify the affected analysis, then update "
          "resources/sql/captured/."
    )