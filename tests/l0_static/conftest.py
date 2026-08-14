from __future__ import annotations

from collections.abc import Callable

import pytest

from caqh_qa.sql_analysis import SqlAnalyzer

pytestmark = pytest.mark.layer("L0")

SqlGetter = Callable[[str], SqlAnalyzer]


def _captured(name: str) -> SqlAnalyzer | None:
    from config.settings import load_settings

    path = load_settings().paths.abs("captured_sql") / f"{name}.sql"
    if not path.exists():
        return None
    return SqlAnalyzer(path.read_text(encoding="utf-8"), name=f"captured:{name}")


def _from_wheel(name: str) -> SqlAnalyzer | None:
    from caqh_qa.sut import sql_constant, sut_status

    if not sut_status().available:
        return None
    text = sql_constant(name)
    return None if text is None else SqlAnalyzer(text, name=f"wheel:{name}")


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrise SQL tests over available sources: captured always, wheel when installed."""
    if "sql" not in metafunc.fixturenames:
        return
    from caqh_qa.sut import sut_status

    sources = ["captured"] + (["wheel"] if sut_status().available else [])
    metafunc.parametrize("sql_source", sources, ids=sources, scope="module")


@pytest.fixture
def sql(sql_source: str) -> SqlGetter:
    """Return an SqlAnalyzer for a named SUT constant, or skip with a clear reason."""
    loader = _captured if sql_source == "captured" else _from_wheel

    def _get(name: str) -> SqlAnalyzer:
        analyzer = loader(name)
        if analyzer is None:
            pytest.skip(f"{name} unavailable from source {sql_source!r}")
        if not analyzer.is_populated:
            pytest.skip(
                f"{name} awaiting paste from constants.py "
                f"(resources/sql/captured/{name}.sql)"
            )
        if not analyzer.parse_ok:
            pytest.fail(f"{analyzer.name} failed to parse as T-SQL")
        return analyzer

    return _get


@pytest.fixture
def all_sql(sql_source: str) -> dict[str, SqlAnalyzer]:
    from config.settings import load_settings

    loader = _captured if sql_source == "captured" else _from_wheel
    out: dict[str, SqlAnalyzer] = {}
    for name in load_settings().sut.sql_constants:
        analyzer = loader(name)
        if analyzer is not None and analyzer.is_populated:
            out[name] = analyzer
    if not out:
        pytest.skip(f"no populated SQL from source {sql_source!r}")
    return out