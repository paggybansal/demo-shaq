"""Typed, layered configuration.

Precedence (lowest -> highest):
    config/base.yaml  ->  config/{env}.yaml  ->  CAQH_QA__SECTION__KEY env vars
"""

from __future__ import annotations

import os
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

CONFIG_DIR = Path(__file__).resolve().parent
REPO_ROOT = CONFIG_DIR.parent
ENV_VAR = "CAQH_QA_ENV"
ENV_PREFIX = "CAQH_QA__"
NESTED_SEP = "__"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AwsSettings(_Base):
    auth_mode: Literal["sso", "env", "role"] = "sso"
    region: str = "us-east-1"
    profile: str | None = None
    role_arn: str | None = None
    role_session_name: str = "caqh-qa"
    min_token_ttl_minutes: int = 60
    freeze_credentials: bool = False

class SutSettings(_Base):
    package: str
    wheel_name: str
    pinned_version: str
    required_modules: list[str] = Field(default_factory=list)
    sql_constants: list[str] = Field(default_factory=list)


class GlueSettings(_Base):
    status_job: str
    retry_job: str
    poll_interval_s: int = 15
    timeout_s: int = 1800


class DynamoSettings(_Base):
    retry_table: str
    fallout_table: str | None = None
    document_retry_table: str | None = None
    caqh_sim_table: str | None = None


class SqsSettings(_Base):
    data_loader_queue: str | None = None
    audit_service_queue: str | None = None
    data_loader_shadow: str | None = None
    audit_shadow: str | None = None
    drain_settle_s: int = 20


class S3Settings(_Base):
    bucket: str | None = None
    bookmark_key: str | None = None
    provider_types_key: str | None = None


class SsmSettings(_Base):
    prefix: str
    params: dict[str, str] = Field(default_factory=dict)

    def path(self, key: str, env: str) -> str:
        return f"{self.prefix.format(env=env)}/{self.params[key]}"


class DbSettings(_Base):
    driver: str
    driver_fallbacks: list[str] = Field(default_factory=list)
    host: str | None = None
    port: int = 1433
    database: str | None = None
    authentication: Literal[
        "SqlPassword",
        "ActiveDirectoryPassword",
        "ActiveDirectoryIntegrated",
        "ActiveDirectoryServicePrincipal",
    ] = "SqlPassword"
    user: str | None = None
    password: str | None = None
    encrypt: bool = True
    trust_server_certificate: bool = True
    trusted_connection: bool = False 
    host_name_in_certificate: str | None = None
    multi_subnet_failover: bool = False
    login_timeout_s: int = 30
    query_timeout_s: int = 120
    application_name: str = "caqh-qa-harness"
    pool_size: int = 5
    echo_sql: bool = False

    @property
    def integrated_auth(self) -> bool:
        return self.authentication == "ActiveDirectoryIntegrated"

    @property
    def integrated_auth(self) -> bool:
        return self.trusted_connection or self.authentication == "ActiveDirectoryIntegrated"

    @property
    def configured(self) -> bool:
        if not (self.host and self.database):
            return False
        if self.integrated_auth:
            return True
        return bool(self.user and self.password)

    def missing_fields(self) -> list[str]:
        required = ["host", "database"] + ([] if self.integrated_auth else ["user", "password"])
        return [f for f in required if not getattr(self, f)]

    def odbc_connect_string(self, *, driver: str | None = None) -> str:
        """Build the raw ODBC string.

        Encrypt / TrustServerCertificate are always emitted explicitly because
        ODBC Driver 18 changed Encrypt's default from 'no' (driver 17) to 'yes'.
        Relying on defaults makes behaviour driver-version dependent.
        """
        if not self.configured:
            raise RuntimeError(
                "symplr DB settings incomplete; missing: "
                + ", ".join(self.missing_fields())
                + ". Set CAQH_QA__DB__<FIELD> or populate config/<env>.yaml."
            )
        parts = [
            f"DRIVER={{{driver or self.driver}}}",
            f"SERVER={self.host},{self.port}",
            f"DATABASE={self.database}",
            f"Encrypt={'yes' if self.encrypt else 'no'}",
            f"TrustServerCertificate={'yes' if self.trust_server_certificate else 'no'}",
            f"Connection Timeout={self.login_timeout_s}",
            f"APP={self.application_name}",
            "LongAsMax=yes",  # large XML/varchar(max) columns
        ]
        if self.trusted_connection:
            parts.append("Trusted_Connection=yes")
        elif self.authentication == "ActiveDirectoryIntegrated":
            parts.append("Authentication=ActiveDirectoryIntegrated")
        elif self.authentication != "SqlPassword":
            parts += [f"Authentication={self.authentication}",
                      f"UID={self.user}", f"PWD={self.password}"]
        else:
            parts += [f"UID={self.user}", f"PWD={self.password}"]

        if self.host_name_in_certificate:
            parts.append(f"HostNameInCertificate={self.host_name_in_certificate}")
        if self.multi_subnet_failover:
            parts.append("MultiSubnetFailover=Yes")
        return ";".join(parts) + ";"

    def sqlalchemy_url(self, *, driver: str | None = None) -> str:
        import urllib.parse

        return "mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(
            self.odbc_connect_string(driver=driver)
        )

    def redacted(self) -> str:
        auth = "Trusted_Connection" if self.trusted_connection else self.authentication
        return (
            f"{self.driver} :: {self.host},{self.port}/{self.database} "
            f"auth={auth} user={self.user or '<integrated>'} "
            f"Encrypt={'yes' if self.encrypt else 'no'} "
            f"TrustServerCertificate={'yes' if self.trust_server_certificate else 'no'}"
        )


class CloudWatchSettings(_Base):
    glue_log_group: str
    glue_error_log_group: str
    lambda_log_group: str | None = None


class TestDataSettings(_Base):
    last_name_prefix: str
    npi_prefix: str
    caqh_id_prefix: str
    address_marker: str
    timezone: str


class PathSettings(_Base):
    captured_sql: str
    defect_register: str
    xml_fixtures: str
    reports: str

    def abs(self, field: str) -> Path:
        return REPO_ROOT / getattr(self, field)


class Settings(_Base):
    env_name: str = "dev"
    aws: AwsSettings
    sut: SutSettings
    glue: GlueSettings
    dynamodb: DynamoSettings
    sqs: SqsSettings
    s3: S3Settings
    ssm: SsmSettings
    db: DbSettings
    cloudwatch: CloudWatchSettings
    test_data: TestDataSettings
    paths: PathSettings


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def _coerce(text: str) -> Any:
    low = text.strip().lower()
    if low in {"null", "none", ""}:
        return None
    if low in {"true", "false"}:
        return low == "true"
    if text.strip().lstrip("-").isdigit():
        return int(text)
    return text


def _env_overrides() -> dict[str, Any]:
    """CAQH_QA__DB__PASSWORD=x -> {'db': {'password': 'x'}}"""
    out: dict[str, Any] = {}
    for raw_key, raw_val in os.environ.items():
        if not raw_key.startswith(ENV_PREFIX):
            continue
        parts = [p.lower() for p in raw_key[len(ENV_PREFIX) :].split(NESTED_SEP) if p]
        if not parts:
            continue
        cursor = out
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = _coerce(raw_val)
    return out


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=8)
def load_settings(env: str | None = None) -> Settings:
    env = env or os.environ.get(ENV_VAR, "dev")
    merged = _load_yaml(CONFIG_DIR / "base.yaml")
    merged = _deep_merge(merged, _load_yaml(CONFIG_DIR / f"{env}.yaml"))
    merged = _deep_merge(merged, _env_overrides())
    merged.setdefault("env_name", env)
    return Settings(**merged)


def available_envs() -> list[str]:
    return sorted(
        p.stem for p in CONFIG_DIR.glob("*.yaml") if p.stem != "base"
    )
