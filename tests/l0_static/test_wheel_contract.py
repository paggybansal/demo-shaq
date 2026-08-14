from __future__ import annotations

import pytest

pytestmark = [pytest.mark.layer("L0"), pytest.mark.requires_sut]


def test_wheel_version_matches_pin(settings):
    from caqh_qa.sut import sut_status

    status = sut_status()
    assert status.version == settings.sut.pinned_version, (
        f"Installed {status.version}, pinned {settings.sut.pinned_version}. "
        f"LOG-08: the analysis baseline is tied to the pinned version."
    )


@pytest.mark.parametrize("dotted", [
    "provider_verification.utils.constants",
    "provider_verification.utils.bookmark",
    "provider_verification.utils.common",
    "provider_verification.utils.db_utils",
    "provider_verification.utils.helper",
    "provider_verification.service.practitioner",
    "provider_verification.audit.status_service",
])
def test_required_module_importable(dotted):
    from caqh_qa.sut import sut_module

    assert sut_module(dotted) is not None


def test_expected_sql_constants_exist(settings):
    from caqh_qa.sut import sut_constants

    module = sut_constants()
    missing = [n for n in settings.sut.sql_constants if not hasattr(module, n)]
    assert not missing, f"constants.py is missing: {missing}"


@pytest.mark.parametrize("name", [
    "ADD_ROSTER_FALLOUT_ERRORS_RULES",
    "ADD_ROSTER_RERUN_ERRORS",
    "fallout_rerun_condition",
    "dynamodb_columns",
])
def test_expected_lookup_tables_exist(name):
    """These drive outcomes 11, 12, 19, 20 and cannot be parametrised without them."""
    from caqh_qa.sut import sut_constants

    assert hasattr(sut_constants(), name), (
        f"constants.{name} missing - blocks L2 parametrisation of the "
        f"fallout/rerun outcomes"
    )