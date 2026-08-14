"""Root fixtures, marker enforcement, traceability emission."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

# --------------------------------------------------------------------- options


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--qa-env", default=None, help="Override CAQH_QA_ENV")
    parser.addoption("--no-preflight", action="store_true",
                     help="Skip the AWS credential preflight (debugging only)")


def pytest_configure(config: pytest.Config) -> None:
    if env := config.getoption("--qa-env"):
        os.environ["CAQH_QA_ENV"] = env
    config._qa_trace = []  # type: ignore[attr-defined]


# -------------------------------------------------------------------- fixtures


@pytest.fixture(scope="session")
def settings() -> Any:
    from config.settings import load_settings

    return load_settings()


@pytest.fixture(scope="session")
def aws_identity(request: pytest.FixtureRequest) -> Any:
    """Session-wide AWS preflight. Fails fast with remediation, once."""
    from caqh_qa.clients import aws

    if request.config.getoption("--no-preflight"):
        pytest.skip("preflight disabled via --no-preflight")
    try:
        identity = aws.validate()
    except aws.AwsAuthError as exc:
        pytest.exit(f"\nAWS preflight failed:\n{exc}\n", returncode=4)

    from config.settings import load_settings

    if load_settings().aws.freeze_credentials and not hasattr(request.config, "workerinput"):
        aws.apply_frozen_credentials()
    return identity


@pytest.fixture(scope="session")
def db(settings: Any) -> Any:
    from caqh_qa.clients.spayer_db import SpayerDb, SpayerDbError

    if not settings.db.configured:
        pytest.skip(
            "symplr DB not configured; missing "
            f"{', '.join(settings.db.missing_fields())}. "
            "Set CAQH_QA__DB__* (see .env.example)"
        )
    try:
        conn = SpayerDb()
    except SpayerDbError as exc:
        pytest.skip(f"symplr DB unavailable: {exc}")
    yield conn
    conn.dispose()


@pytest.fixture(scope="session")
def glue() -> Any:
    from caqh_qa.clients.glue import GlueClient

    return GlueClient()


@pytest.fixture(scope="session")
def ddb() -> Any:
    from caqh_qa.clients.dynamo import DynamoClient

    return DynamoClient()


@pytest.fixture(scope="session")
def sqs() -> Any:
    from caqh_qa.clients.sqs import SqsClient

    return SqsClient()


@pytest.fixture(scope="session")
def bookmark() -> Any:
    from caqh_qa.clients.bookmark import BookmarkClient

    client = BookmarkClient()
    client.snapshot()
    yield client
    client.restore()


@pytest.fixture(scope="session")
def ssm() -> Any:
    from caqh_qa.clients.ssm import SsmClient

    return SsmClient()


@pytest.fixture(scope="session")
def cloudwatch() -> Any:
    from caqh_qa.clients.cloudwatch import CloudWatchClient

    return CloudWatchClient()


# ---------------------------------------------------------- marker enforcement


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    from caqh_qa.defects import load_register

    register = load_register()
    trace: list[dict[str, Any]] = []
    unknown: list[str] = []

    for item in items:
        markers = {m.name: m for m in item.iter_markers()}

        # requires_* markers auto-inject the corresponding fixture
        if "requires_aws" in markers:
            item.fixturenames.insert(0, "aws_identity")  # type: ignore[attr-defined]
        if "requires_db" in markers:
            item.fixturenames.insert(0, "db")  # type: ignore[attr-defined]
        if "requires_sut" in markers:
            from caqh_qa.sut import sut_status

            status = sut_status()
            if not status.available:
                item.add_marker(pytest.mark.skip(reason=f"SUT wheel: {status.reason}"))

        defect_ids = [a for m in item.iter_markers("defect") for a in m.args]
        for did in defect_ids:
            if did not in register.defects:
                unknown.append(f"{item.nodeid} -> {did}")

        trace.append(
            {
                "nodeid": item.nodeid,
                "layer": next(iter(markers["layer"].args), None) if "layer" in markers else None,
                "outcomes": [a for m in item.iter_markers("outcome") for a in m.args],
                "rules": [a for m in item.iter_markers("rule") for a in m.args],
                "defects": defect_ids,
                "asis": "asis" in markers,
                "blocked_on": [a for m in item.iter_markers("requires_ba_decision") for a in m.args],
            }
        )

    if unknown:
        raise pytest.UsageError(
            "Tests reference defect ids absent from resources/defect_register.yaml:\n  "
            + "\n  ".join(unknown)
        )
    config._qa_trace = trace  # type: ignore[attr-defined]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    config = session.config
    if hasattr(config, "workerinput"):  # xdist worker - controller writes the file
        return
    from config.settings import load_settings
    from caqh_qa.defects import load_register

    cfg = load_settings()
    reports_dir: Path = cfg.paths.abs("reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    register = load_register()

    payload = {
        "env": cfg.env_name,
        "sut_pinned_version": cfg.sut.pinned_version,
        "exitstatus": exitstatus,
        "defect_summary": {
            status: [d.id for d in register.by_status(status)]  # type: ignore[arg-type]
            for status in ("open", "fixed", "pending_decision", "wont_fix")
        },
        "tests": getattr(config, "_qa_trace", []),
    }
    (reports_dir / "traceability.json").write_text(json.dumps(payload, indent=2))


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    """Surface XPASS as an action: a fixed defect whose marker must be removed."""
    xpassed = terminalreporter.stats.get("xpassed", [])
    if not xpassed:
        return
    terminalreporter.write_sep("=", "DEFECTS APPARENTLY FIXED - update the register", yellow=True)
    for report in xpassed:
        terminalreporter.write_line(f"  XPASS  {report.nodeid}")
    terminalreporter.write_line(
        "\n  Set status: fixed in resources/defect_register.yaml, then re-run."
    )