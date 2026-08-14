"""Environment diagnostic:  python -m caqh_qa.doctor   /   make doctor

Reports readiness of config, AWS auth, ODBC, the SUT wheel and resources —
with remediation for each failure. Exit code 0 = ready, 1 = blocked.
"""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

Level = Literal["ok", "warn", "fail", "skip"]
ICON = {"ok": "✅", "warn": "⚠️ ", "fail": "❌", "skip": "⏭️ "}


@dataclass
class Check:
    name: str
    level: Level
    detail: str
    remedy: str = ""


def _section(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m")


def _emit(check: Check) -> None:
    print(f"  {ICON[check.level]} {check.name:<34} {check.detail}")
    if check.remedy:
        for line in check.remedy.splitlines():
            print(f"       ↳ {line}")


def check_runtime() -> list[Check]:
    out = [
        Check("python", "ok" if sys.version_info >= (3, 10) else "fail",
              f"{platform.python_version()} on {platform.system()}",
              "" if sys.version_info >= (3, 10) else "Python 3.10+ required"),
    ]
    for pkg in ("pytest", "boto3", "sqlglot", "lxml", "pydantic", "yaml"):
        try:
            mod = __import__(pkg)
            out.append(Check(pkg, "ok", getattr(mod, "__version__", "installed")))
        except ImportError:
            out.append(Check(pkg, "fail", "missing", "make install-dev"))
    return out


def check_config() -> tuple[list[Check], object | None]:
    from config.settings import available_envs, load_settings

    try:
        cfg = load_settings()
    except Exception as exc:  # noqa: BLE001
        return [Check("config load", "fail", str(exc)[:90],
                      "Check config/*.yaml and CAQH_QA__* overrides")], None
    return [
        Check("config load", "ok", f"env={cfg.env_name} (available: {', '.join(available_envs())})"),
        Check("aws.auth_mode", "ok", f"{cfg.aws.auth_mode} profile={cfg.aws.profile} "
                                     f"region={cfg.aws.region}"),
        Check("sut pin", "ok", f"{cfg.sut.wheel_name}=={cfg.sut.pinned_version}"),
        Check("reserved namespace", "ok",
              f"last_name={cfg.test_data.last_name_prefix!r} "
              f"npi={cfg.test_data.npi_prefix!r} caqh={cfg.test_data.caqh_id_prefix!r}"),
    ], cfg


def check_aws() -> list[Check]:
    from config.settings import load_settings

    from caqh_qa.clients import aws

    cfg = load_settings().aws
    out: list[Check] = []

    if cfg.auth_mode == "sso":
        token = aws.sso_token(cfg.profile)
        if token is None:
            out.append(Check("sso token", "fail", "no cached token",
                             aws.login_hint(cfg.profile)))
        elif token.expired:
            out.append(Check("sso token", "fail", f"expired {token.expires_at:%H:%M %Z}",
                             aws.login_hint(cfg.profile)))
        elif token.ttl_minutes < cfg.min_token_ttl_minutes:
            out.append(Check("sso token", "warn",
                             f"{token.ttl_minutes} min left "
                             f"(min {cfg.min_token_ttl_minutes})",
                             f"Long suites will fail mid-run. {aws.login_hint(cfg.profile)}"))
        else:
            hours = token.ttl_minutes // 60
            out.append(Check("sso token", "ok",
                             f"valid {hours}h{token.ttl_minutes % 60:02d}m "
                             f"(until {token.expires_at.astimezone():%H:%M})"))

    try:
        ident = aws.validate(require_ttl=False)
        out.append(Check("sts identity", "ok", f"acct {ident.account} · {ident.arn.split('/')[-1]}"))
    except aws.AwsAuthError as exc:
        out.append(Check("sts identity", "fail", str(exc).splitlines()[0][:70],
                         "\n".join(str(exc).splitlines()[1:])))
        return out

    # Least-privilege probes: report, never fail the run.
    for label, probe in (
        ("glue:GetJobRuns", lambda: aws.client("glue").get_jobs(MaxResults=1)),
        ("s3:ListBuckets", lambda: aws.client("s3").list_buckets()),
        ("dynamodb:ListTables", lambda: aws.client("dynamodb").list_tables(Limit=1)),
        ("sqs:ListQueues", lambda: aws.client("sqs").list_queues(MaxResults=1)),
        ("logs:DescribeLogGroups", lambda: aws.client("logs").describe_log_groups(limit=1)),
        ("ssm:DescribeParameters", lambda: aws.client("ssm").describe_parameters(MaxResults=1)),
    ):
        try:
            probe()
            out.append(Check(label, "ok", "permitted"))
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
            out.append(Check(label, "warn", f"denied ({code})",
                             "Needed from P3 onward; not blocking for P0/P1"))
    return out


def check_odbc() -> list[Check]:
    from config.settings import load_settings

    from caqh_qa.clients.spayer_db import installed_odbc_drivers

    cfg = load_settings().db
    out: list[Check] = []

    try:
        import pyodbc  # noqa: F401
    except ImportError:
        return [Check("pyodbc", "skip", "not installed",
                      'pip install -e ".[db]"  (needed from P2)')]

    drivers = installed_odbc_drivers()
    if cfg.driver in drivers:
        out.append(Check("odbc driver", "ok", cfg.driver))
    elif any(d in drivers for d in cfg.driver_fallbacks):
        hit = next(d for d in cfg.driver_fallbacks if d in drivers)
        out.append(Check("odbc driver", "warn", f"{cfg.driver} absent; using {hit}",
                         "Driver 17 defaults Encrypt=no - TLS behaviour differs from 18"))
    else:
        out.append(Check("odbc driver", "fail", f"{cfg.driver} not installed",
                         "macOS : brew install msodbcsql18\n"
                         "debian: apt-get install -y msodbcsql18\n"
                         "rhel  : dnf install -y msodbcsql18"))
        return out

    if not cfg.configured:
        out.append(Check("symplr connection", "skip",
                         f"not configured (missing {', '.join(cfg.missing_fields())})",
                         "Set CAQH_QA__DB__HOST/__DATABASE/__USER/__PASSWORD "
                         "(needed from P2)"))
        return out

    out.append(Check("symplr target", "ok", cfg.redacted()))
    try:
        from caqh_qa.clients.spayer_db import SpayerDb

        db = SpayerDb()
        info = db.ping()
        out.append(Check("symplr connection", "ok",
                         f"{info['db_name']} as {info['login_name']}"))
        out.append(Check("sql server", "ok", info["version"][:64]))

        # Q23: bookmark compares a Glue-side Central timestamp against
        # DB-generated ChangedOn, so clock skew shifts the selection window.
        skew = abs((datetime.now(timezone.utc)
                    - info["server_time_offset"].astimezone(timezone.utc)).total_seconds())
        level: Level = "ok" if skew < 60 else "warn"
        out.append(Check("clock skew vs server", level, f"{skew:.0f}s",
                         "" if level == "ok" else
                         "Q23: skew shifts the bookmark selection window"))
        db.dispose()
    except Exception as exc:  # noqa: BLE001
        first, *rest = str(exc).splitlines()
        out.append(Check("symplr connection", "fail", first[:70], "\n".join(rest)))
    return out


def check_sut() -> list[Check]:
    from config.settings import load_settings

    from caqh_qa.sut import sut_status

    cfg = load_settings().sut
    status = sut_status()
    if not status.available:
        return [Check("sut wheel", "warn", "not installed",
                      f"pip install {cfg.wheel_name}=={cfg.pinned_version}\n"
                      "L0 SQL guardrails run against captured SQL regardless")]
    level: Level = "ok" if status.version == cfg.pinned_version else "fail"
    return [Check("sut wheel", level,
                  f"{status.version} (pinned {cfg.pinned_version})",
                  "" if level == "ok" else
                  "LOG-08: version drift - re-baseline or reinstall the pin")]


def check_resources() -> list[Check]:
    from config.settings import load_settings

    from caqh_qa.defects import load_register
    from caqh_qa.sql_analysis import TODO_MARKER

    cfg = load_settings()
    out: list[Check] = []
    try:
        reg = load_register()
        out.append(Check("defect register", "ok",
                         f"{len(reg.defects)} defects · "
                         f"{len(reg.by_status('open'))} open · "
                         f"{len(reg.by_status('fixed'))} fixed · "
                         f"{len(reg.by_status('pending_decision'))} pending"))
    except Exception as exc:  # noqa: BLE001
        out.append(Check("defect register", "fail", str(exc)[:80]))

    sql_dir = cfg.paths.abs("captured_sql")
    populated, todo, missing = [], [], []
    for name in cfg.sut.sql_constants:
        path = sql_dir / f"{name}.sql"
        if not path.exists():
            missing.append(name)
        elif TODO_MARKER in path.read_text(encoding="utf-8"):
            todo.append(name)
        else:
            populated.append(name)
    level: Level = "fail" if missing else ("warn" if todo else "ok")
    out.append(Check("captured sql", level,
                     f"{len(populated)} populated · {len(todo)} awaiting paste · "
                     f"{len(missing)} missing",
                     ("awaiting constants.py: " + ", ".join(todo)) if todo else ""))
    return out


def main() -> int:
    print("\033[1mCAQH ⇄ symplr test harness · environment doctor\033[0m")

    groups: list[tuple[str, list[Check]]] = []
    groups.append(("Runtime", check_runtime()))
    cfg_checks, cfg = check_config()
    groups.append(("Configuration", cfg_checks))
    if cfg is not None:
        groups.append(("AWS (SSO)", check_aws()))
        groups.append(("symplr Payer (ODBC)", check_odbc()))
        groups.append(("System under test", check_sut()))
        groups.append(("Resources", check_resources()))

    all_checks: list[Check] = []
    for title, checks in groups:
        _section(title)
        for c in checks:
            _emit(c)
        all_checks += checks

    fails = [c for c in all_checks if c.level == "fail"]
    warns = [c for c in all_checks if c.level == "warn"]
    print(
        f"\n\033[1mSummary\033[0m  "
        f"{sum(c.level == 'ok' for c in all_checks)} ok · "
        f"{len(warns)} warn · {len(fails)} fail · "
        f"{sum(c.level == 'skip' for c in all_checks)} skipped"
    )
    if fails:
        print("\n\033[91mBlocked:\033[0m " + ", ".join(c.name for c in fails))
        return 1
    print("\n\033[92mReady.\033[0m  Next: make pr-gate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())