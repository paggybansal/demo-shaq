from __future__ import annotations

import pytest

pytestmark = pytest.mark.layer("L0")


def test_every_env_config_loads():
    from config.settings import available_envs, load_settings

    envs = available_envs()
    assert envs, "no env config files found in config/"
    for env in envs:
        assert load_settings(env).env_name


def test_reserved_namespace_is_distinctive(settings):
    td = settings.test_data
    assert td.last_name_prefix.startswith("ZZ") and len(td.last_name_prefix) >= 4
    assert td.npi_prefix.isdigit() and len(td.npi_prefix) >= 4
    assert td.caqh_id_prefix.isdigit() and len(td.caqh_id_prefix) >= 4


def test_no_secrets_committed_to_config():
    """Passwords must arrive via CAQH_QA__DB__PASSWORD, never a yaml file."""
    import yaml

    from config.settings import CONFIG_DIR

    for path in CONFIG_DIR.glob("*.yaml"):
        blob = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        password = (blob.get("db") or {}).get("password")
        assert password in (None, ""), f"{path.name} contains a db password"


def test_shadow_queues_are_distinct_from_real_queues(settings):
    """L4 must never assert against a queue the real Lambda consumes."""
    real = {settings.sqs.data_loader_queue, settings.sqs.audit_service_queue} - {None}
    shadow = {settings.sqs.data_loader_shadow, settings.sqs.audit_shadow} - {None}
    assert not (real & shadow), f"shad