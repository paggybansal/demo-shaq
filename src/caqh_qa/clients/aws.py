"""AWS session management with explicit SSO / env / role modes.

Design notes
------------
* SSO tokens expire. A 45-minute L5 run started with 10 minutes of token life
  fails halfway through with an opaque error, so we validate TTL up front.
* SSO is interactive and unavailable in CI, hence auth_mode.
* Under pytest-xdist every worker is a separate process and resolves
  credentials independently. `freeze_credentials` resolves once in the
  controller and exports static credentials to the workers.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import boto3
import botocore.session
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    NoCredentialsError,
    ProfileNotFound,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)

BOTO_CONFIG = Config(
    retries={"max_attempts": 5, "mode": "adaptive"},
    connect_timeout=10,
    read_timeout=60,
)
SSO_CACHE_DIR = Path.home() / ".aws" / "sso" / "cache"

SSO_ERRORS = (UnauthorizedSSOTokenError, TokenRetrievalError)


class AwsAuthError(RuntimeError):
    """Raised with actionable remediation instead of a raw botocore error."""


@dataclass(frozen=True)
class Identity:
    account: str
    arn: str
    user_id: str


@dataclass(frozen=True)
class SsoToken:
    start_url: str | None
    expires_at: datetime

    @property
    def ttl_minutes(self) -> int:
        delta = self.expires_at - datetime.now(timezone.utc)
        return int(delta.total_seconds() // 60)

    @property
    def expired(self) -> bool:
        return self.ttl_minutes <= 0


# --------------------------------------------------------------------- session


@lru_cache(maxsize=4)
def _build_session(auth_mode: str, profile: str | None, region: str) -> boto3.Session:
    if auth_mode == "env":
        return boto3.Session(region_name=region)
    if auth_mode == "role":
        from config.settings import load_settings

        cfg = load_settings().aws
        if not cfg.role_arn:
            raise AwsAuthError("aws.auth_mode='role' requires aws.role_arn")
        base = boto3.Session(profile_name=profile, region_name=region)
        creds = base.client("sts", config=BOTO_CONFIG).assume_role(
            RoleArn=cfg.role_arn, RoleSessionName=cfg.role_session_name
        )["Credentials"]
        return boto3.Session(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            region_name=region,
        )
    # sso
    try:
        return boto3.Session(profile_name=profile, region_name=region)
    except ProfileNotFound as exc:
        raise AwsAuthError(
            f"AWS profile {profile!r} not found in ~/.aws/config.\n"
            f"Expected an SSO profile, for example:\n\n"
            f"  [sso-session usmg]\n"
            f"  sso_start_url = https://<portal>.awsapps.com/start\n"
            f"  sso_region = {region}\n"
            f"  sso_registration_scopes = sso:account:access\n\n"
            f"  [profile {profile}]\n"
            f"  sso_session = usmg\n"
            f"  sso_account_id = <account>\n"
            f"  sso_role_name = <role>\n"
            f"  region = {region}\n"
        ) from exc


def session() -> boto3.Session:
    from config.settings import load_settings

    cfg = load_settings().aws
    return _build_session(cfg.auth_mode, cfg.profile, cfg.region)


def client(service: str, **kwargs: Any) -> Any:
    return session().client(service, config=BOTO_CONFIG, **kwargs)


def resource(service: str, **kwargs: Any) -> Any:
    return session().resource(service, config=BOTO_CONFIG, **kwargs)


# ------------------------------------------------------------------- SSO token


def _profile_sso_start_url(profile: str | None) -> str | None:
    """Resolve the profile's SSO start URL from ~/.aws/config (best effort)."""
    try:
        full = botocore.session.Session(profile=profile).full_config
    except Exception:  # noqa: BLE001 - diagnostic only
        return None
    prof = (full.get("profiles") or {}).get(profile or "default", {})
    if prof.get("sso_start_url"):
        return str(prof["sso_start_url"])
    sess_name = prof.get("sso_session")
    if sess_name:
        sess = (full.get("sso_sessions") or {}).get(sess_name, {})
        return sess.get("sso_start_url")
    return None


def sso_token(profile: str | None) -> SsoToken | None:
    """Read the cached SSO token for `profile`.

    Best effort: botocore keys the cache on a hash of the sso-session name or
    the start URL depending on config style, so we try the deterministic hashes
    first and fall back to scanning for a matching startUrl.
    """
    if not SSO_CACHE_DIR.is_dir():
        return None

    start_url = _profile_sso_start_url(profile)
    candidates: list[Path] = []

    try:
        full = botocore.session.Session(profile=profile).full_config
        prof = (full.get("profiles") or {}).get(profile or "default", {})
        for seed in filter(None, [prof.get("sso_session"), start_url]):
            digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()  # noqa: S324
            path = SSO_CACHE_DIR / f"{digest}.json"
            if path.exists():
                candidates.append(path)
    except Exception:  # noqa: BLE001
        pass

    candidates += sorted(SSO_CACHE_DIR.glob("*.json"))

    best: SsoToken | None = None
    for path in candidates:
        try:
            blob = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        raw_expiry = blob.get("expiresAt")
        if not raw_expiry:
            continue
        try:
            expiry = datetime.fromisoformat(str(raw_expiry).replace("Z", "+00:00"))
        except ValueError:
            continue
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        token = SsoToken(start_url=blob.get("startUrl"), expires_at=expiry)
        if start_url and token.start_url == start_url:
            return token
        if best is None or token.expires_at > best.expires_at:
            best = token
    return best


# -------------------------------------------------------------------- preflight


def login_hint(profile: str | None) -> str:
    return f"aws sso login --profile {profile}" if profile else "aws sso login"


def validate(*, require_ttl: bool = True) -> Identity:
    """Assert usable credentials. Raises AwsAuthError with remediation."""
    from config.settings import load_settings

    cfg = load_settings().aws

    if cfg.auth_mode == "sso" and require_ttl:
        token = sso_token(cfg.profile)
        if token is None:
            raise AwsAuthError(
                f"No cached AWS SSO token found for profile {cfg.profile!r}.\n"
                f"  ->  {login_hint(cfg.profile)}"
            )
        if token.expired:
            raise AwsAuthError(
                f"AWS SSO token for {cfg.profile!r} expired at "
                f"{token.expires_at:%Y-%m-%d %H:%M:%S %Z}.\n"
                f"  ->  {login_hint(cfg.profile)}"
            )
        if token.ttl_minutes < cfg.min_token_ttl_minutes:
            raise AwsAuthError(
                f"AWS SSO token for {cfg.profile!r} expires in "
                f"{token.ttl_minutes} min, below the required "
                f"{cfg.min_token_ttl_minutes} min. A long suite would fail "
                f"mid-run with an opaque error.\n"
                f"  ->  {login_hint(cfg.profile)}\n"
                f"  (or lower aws.min_token_ttl_minutes if you accept the risk)"
            )

    try:
        ident = client("sts").get_caller_identity()
    except SSO_ERRORS as exc:
        raise AwsAuthError(
            f"AWS SSO credentials are not valid for profile {cfg.profile!r}: {exc}\n"
            f"  ->  {login_hint(cfg.profile)}"
        ) from exc
    except NoCredentialsError as exc:
        raise AwsAuthError(
            f"No AWS credentials resolved (auth_mode={cfg.auth_mode!r}).\n"
            f"  local  ->  {login_hint(cfg.profile)}\n"
            f"  ci     ->  set CAQH_QA__AWS__AUTH_MODE=env and provide OIDC creds"
        ) from exc
    except ClientError as exc:
        raise AwsAuthError(f"sts:GetCallerIdentity failed: {exc}") from exc

    return Identity(
        account=ident["Account"], arn=ident["Arn"], user_id=ident["UserId"]
    )


def export_frozen_credentials() -> dict[str, str]:
    """Resolve once and return env vars for xdist workers / subprocesses.

    Avoids every worker independently exchanging the SSO token for role
    credentials, which can trip SSO throttling on wide `-n` runs.
    """
    creds = session().get_credentials()
    if creds is None:
        raise AwsAuthError("Cannot freeze credentials - none resolved")
    frozen = creds.get_frozen_credentials()
    from config.settings import load_settings

    env = {
        "AWS_ACCESS_KEY_ID": frozen.access_key,
        "AWS_SECRET_ACCESS_KEY": frozen.secret_key,
        "AWS_DEFAULT_REGION": load_settings().aws.region,
    }
    if frozen.token:
        env["AWS_SESSION_TOKEN"] = frozen.token
    return env


def apply_frozen_credentials() -> None:
    os.environ.update(export_frozen_credentials())
    os.environ["CAQH_QA__AWS__AUTH_MODE"] = "env"
    os.environ["CAQH_QA__AWS__PROFILE"] = "null"
    _build_session.cache_clear()