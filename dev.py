#!/usr/bin/env python3
"""Cross-platform task runner. Single source of truth for `make` and Windows.

    python dev.py --list
    python dev.py bootstrap
    python dev.py l0
    python dev.py pr-gate
    python dev.py l0 --env test
    python dev.py l0 -- -k distinct -vv        # trailing args go to pytest
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable  # the active venv's interpreter, whatever the shell
Step = "list[str] | Callable[[], int]"

FALLBACK_SQL_CONSTANTS = [
    "provider_type_query",
    "get_practitioner_count_query",
    "get_practitioner_PR_id_query",
    "get_practitioner_query",
    "add_practitioner_query",
    "retry_status_address_query",
    "add_practitioner_validation_query",
]

STUB = """\
-- TODO_POPULATE_FROM_CONSTANTS
-- Paste constants.{name} here, or run:
--     python scripts/capture_sql.py --from-wheel
-- Tests targeting this query skip until populated.
"""


@dataclass
class Task:
    desc: str
    steps: list = field(default_factory=list)
    deps: tuple = ()
    pytest_args: bool = False


# --------------------------------------------------------------------- helpers


def _run(argv: list[str]) -> int:
    print(f"\n$ {' '.join(argv)}", flush=True)
    try:
        return subprocess.call(argv, cwd=ROOT)
    except FileNotFoundError:
        print(f"  ! executable not found: {argv[0]}")
        return 127


def _pytest(*args: str) -> list[str]:
    return [PY, "-m", "pytest", *args]


# ----------------------------------------------------------- python-only tasks


def _clean() -> int:
    for name in (
        "reports", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        "htmlcov", "build", "dist",
    ):
        shutil.rmtree(ROOT / name, ignore_errors=True)
    for cache in ROOT.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    for egg in ROOT.glob("*.egg-info"):
        shutil.rmtree(egg, ignore_errors=True)
    print("  cleaned")
    return 0


def _bootstrap() -> int:
    """Create every file/directory the scaffold needs. Idempotent."""
    created: list[str] = []

    # 1. config must be an importable package before settings can be imported.
    init = ROOT / "config" / "__init__.py"
    if not init.exists():
        init.parent.mkdir(parents=True, exist_ok=True)
        init.write_text("", encoding="utf-8")
        created.append("config/__init__.py")

    # 2. .env from the template, if present and not already there.
    env_file, template = ROOT / ".env", ROOT / ".env.example"
    if template.exists() and not env_file.exists():
        env_file.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        created.append(".env  <-- EDIT THIS")

    # 3. Directories.
    for rel in ("reports", "resources/sql/captured", "resources/xml", "scripts"):
        path = ROOT / rel
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            created.append(f"{rel}/")

    captured = ROOT / "resources" / "sql" / "captured"

    # 4. get_practitioner_PR_id_query is the count query with a different
    #    projection - derive it rather than maintaining a second copy.
    count = captured / "get_practitioner_count_query.sql"
    prid = captured / "get_practitioner_PR_id_query.sql"
    if count.exists() and not prid.exists():
        text = count.read_text(encoding="utf-8").replace(
            "SELECT count(*) as total_count",
            "SELECT p.PractitionerID as practitioner_id",
        )
        prid.write_text(text, encoding="utf-8", newline="\n")
        created.append("resources/sql/captured/get_practitioner_PR_id_query.sql")

    # 5. Placeholder stubs for constants not yet captured.
    try:
        sys.path.insert(0, str(ROOT))
        from config.settings import load_settings  # noqa: PLC0415

        names = load_settings().sut.sql_constants
    except Exception:  # noqa: BLE001 - bootstrap must work pre-install
        names = FALLBACK_SQL_CONSTANTS

    for name in names:
        path = captured / f"{name}.sql"
        if not path.exists():
            path.write_text(STUB.format(name=name), encoding="utf-8", newline="\n")
            created.append(f"resources/sql/captured/{name}.sql  (placeholder)")

    if created:
        print("  created:")
        for item in created:
            print(f"    + {item}")
    else:
        print("  nothing to do - already bootstrapped")
    return 0


def _sso_login() -> int:
    profile = os.environ.get("CAQH_QA__AWS__PROFILE")
    if not profile:
        try:
            sys.path.insert(0, str(ROOT))
            from config.settings import load_settings  # noqa: PLC0415

            profile = load_settings().aws.profile
        except Exception:  # noqa: BLE001
            profile = None
    if not shutil.which("aws"):
        print("  ! AWS CLI not found on PATH.")
        print("    winget install Amazon.AWSCLI      (must be v2 - v1 has no `sso`)")
        return 127
    argv = ["aws", "sso", "login"] + (["--profile", profile] if profile else [])
    return _run(argv)


def _report() -> int:
    if not shutil.which("allure"):
        print("  ! allure not found. Install: scoop install allure  /  npm i -g allure-commandline")
        return 127
    return _run(["allure", "serve", "reports/allure"])


# --------------------------------------------------------------------- tasks


TASKS: dict[str, Task] = {
    "install":      Task("Runtime deps only",
                         [[PY, "-m", "pip", "install", "-e", "."]]),
    "install-dev":  Task("Everything (mock + db + dev tooling)",
                         [[PY, "-m", "pip", "install", "--upgrade", "pip"],
                          [PY, "-m", "pip", "install", "-e", ".[mock,db,dev,xml]"]]),
    "install-min":  Task("No pyodbc - use until the DB is wired (P0/P1)",
                         [[PY, "-m", "pip", "install", "--upgrade", "pip"],
                          [PY, "-m", "pip", "install", "-e", ".[mock,dev,xml]"]]),
    "bootstrap":    Task("Create scaffold files/dirs (idempotent)", [_bootstrap]),

    "lint":         Task("ruff check + format check",
                         [[PY, "-m", "ruff", "check", "src", "tests"],
                          [PY, "-m", "ruff", "format", "--check", "src", "tests"]]),
    "fmt":          Task("Auto-format and auto-fix",
                         [[PY, "-m", "ruff", "format", "src", "tests"],
                          [PY, "-m", "ruff", "check", "--fix", "src", "tests"]]),
    "typecheck":    Task("mypy over the harness", [[PY, "-m", "mypy"]]),

    "self":         Task("Harness self-tests (no AWS, no DB, no wheel)",
                         [_pytest("tests/self", "-q")], pytest_args=True),
    "l0":           Task("L0 static guardrails (target < 15s)",
                         [_pytest("tests/l0_static", "-q")], pytest_args=True),
    "l1":           Task("L1 unit (P1)",
                         [_pytest("tests/l1_unit", "-q")], pytest_args=True),
    "l2":           Task("L2 component, moto (P1)",
                         [_pytest("tests/l2_component", "-q", "-n", "4")], pytest_args=True),
    "l3":           Task("L3 data / SQL (P2)",
                         [_pytest("tests/l3_data", "-q")], pytest_args=True),
    "l4":           Task("L4 integration, real Glue (P3)",
                         [_pytest("tests/l4_integration", "-q",
                                  "--dist", "loadgroup", "-n", "2")], pytest_args=True),
    "l5":           Task("L5 end-to-end (P4)",
                         [_pytest("tests/l5_e2e", "-q")], pytest_args=True),

    "pr-gate":      Task("PR gate: lint + typecheck + self + l0",
                         deps=("lint", "typecheck", "self", "l0")),
    "nightly":      Task("Full regression with Allure (P3+)",
                         [_pytest("tests", "-q", "--alluredir=reports/allure")],
                         pytest_args=True),

    "doctor":       Task("Diagnose the local environment",
                         [[PY, "-m", "caqh_qa.doctor"]]),
    "sso-login":    Task("Refresh the AWS SSO token", [_sso_login]),
    "capture-sql":  Task("Regenerate the SQL baseline from the installed wheel",
                         [[PY, "scripts/capture_sql.py", "--from-wheel"]]),
    "check-sql":    Task("Report SQL drift without writing (CI)",
                         [[PY, "scripts/capture_sql.py", "--from-wheel", "--check"]]),
    "traceability": Task("Regenerate reports/traceability.json",
                         [_pytest("tests", "--collect-only", "-q")]),
    "report":       Task("Serve the Allure report", [_report]),
    "clean":        Task("Remove caches, reports and build artefacts", [_clean]),
}


# ---------------------------------------------------------------------- runner


def execute(name: str, extra: list[str], seen: set[str] | None = None) -> int:
    seen = seen if seen is not None else set()
    if name in seen:
        return 0
    seen.add(name)

    task = TASKS[name]
    for dep in task.deps:
        if (code := execute(dep, extra, seen)) != 0:
            print(f"\n  x '{name}' aborted: dependency '{dep}' failed")
            return code

    for step in task.steps:
        if callable(step):
            code = step()
        else:
            argv = list(step) + (extra if task.pytest_args else [])
            code = _run(argv)
        if code != 0:
            return code
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("task", nargs="?")
    parser.add_argument("--env", default=None, help="Sets CAQH_QA_ENV")
    parser.add_argument("-l", "--list", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    args, extra = parser.parse_known_args()
    extra = [a for a in extra if a != "--"]

    if args.help or args.list or not args.task:
        width = max(len(k) for k in TASKS)
        print("\nUsage: python dev.py <task> [--env ENV] [-- extra pytest args]\n")
        for name, task in TASKS.items():
            print(f"  {name:<{width}}  {task.desc}")
        print("\nStart here:  python dev.py bootstrap  ->  install-dev  ->  self  ->  doctor  ->  l0\n")
        return 0

    if args.task not in TASKS:
        close = [k for k in TASKS if args.task in k]
        print(f"Unknown task '{args.task}'." + (f" Did you mean: {', '.join(close)}?" if close else ""))
        print("Run `python dev.py --list`.")
        return 2

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ["CAQH_QA_ENV"] = args.env or os.environ.get("CAQH_QA_ENV", "dev")

    code = execute(args.task, extra)
    print(f"\n{'OK' if code == 0 else 'FAILED'}: {args.task} (exit {code})")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
