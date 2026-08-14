"""symplr Payer access for the HARNESS.

Deliberately SQLAlchemy + pyodbc rather than the SUT's raw-DBAPI2 + pandas
approach (LOG-03), so the harness is not subject to the defect it detects.

ODBC Driver 18 notes
--------------------
* Driver 18 defaults Encrypt=yes (driver 17 defaulted to no). Against an
  internal CA this surfaces as:
      [08001] SSL Provider: The certificate chain was issued by an authority
              that is not trusted
  Remedies, in order of preference:
      1. trust the internal CA on the runner
      2. set db.host_name_in_certificate when the SAN does not match the host
      3. db.trust_server_certificate: true   (default here; acceptable non-prod)
* On RHEL 9 / Ubuntu 22.04 against SQL Server <= 2016 the stricter OpenSSL 3
  defaults can fail the handshake entirely:
      [08001] SSL Provider: [error:0A000102:SSL routines::unsupported protocol]
  Fix on the runner (not in code):
      openssl.cnf ->  [system_default_sect]  CipherString = DEFAULT@SECLEVEL=0
  `make doctor` detects and reports this class of failure explicitly.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

Row = dict[str, Any]

_TLS_MARKERS = (
    "ssl provider",
    "certificate chain",
    "unsupported protocol",
    "certificate verify failed",
)


class SpayerDbError(RuntimeError):
    """DB failure enriched with ODBC Driver 18 remediation guidance."""


def installed_odbc_drivers() -> list[str]:
    try:
        import pyodbc
    except ImportError:
        return []
    return sorted(pyodbc.drivers())


def resolve_driver() -> str:
    """Pick the configured driver, or the first available fallback."""
    from config.settings import load_settings

    cfg = load_settings().db
    available = installed_odbc_drivers()
    if cfg.driver in available:
        return cfg.driver
    for candidate in cfg.driver_fallbacks:
        if candidate in available:
            return candidate
    raise SpayerDbError(
        f"ODBC driver {cfg.driver!r} is not installed.\n"
        f"  installed: {available or '<none>'}\n"
        f"  macOS   : brew tap microsoft/mssql-release && "
        f"brew install msodbcsql18\n"
        f"  debian  : curl https://packages.microsoft.com/keys/microsoft.asc | "
        f"apt-key add - && apt-get install -y msodbcsql18\n"
        f"  rhel    : dnf install -y msodbcsql18\n"
        f"  windows : install 'Microsoft ODBC Driver 18 for SQL Server'"
    )


def _enrich(exc: Exception, driver: str) -> SpayerDbError:
    text = str(exc).lower()
    if any(marker in text for marker in _TLS_MARKERS):
        return SpayerDbError(
            f"TLS/certificate failure with {driver}.\n"
            f"  Driver 18 defaults Encrypt=yes (driver 17 defaulted to no).\n"
            f"  Try, in order:\n"
            f"    1. CAQH_QA__DB__TRUST_SERVER_CERTIFICATE=true\n"
            f"    2. CAQH_QA__DB__HOST_NAME_IN_CERTIFICATE=<cert SAN>\n"
            f"    3. trust the internal CA on this runner\n"
            f"    4. legacy server: relax OpenSSL SECLEVEL (see module docstring)\n"
            f"  original: {exc}"
        )
    if "login timeout expired" in text or "unable to complete login" in text:
        return SpayerDbError(
            f"Login timeout to symplr. Check VPN / security group / host:port.\n"
            f"  original: {exc}"
        )
    if "login failed for user" in text:
        return SpayerDbError(
            f"Authentication rejected. Verify CAQH_QA__DB__USER / __PASSWORD "
            f"and db.authentication.\n  original: {exc}"
        )
    return SpayerDbError(str(exc))


class SpayerDb:
    def __init__(self) -> None:
        from sqlalchemy import create_engine, event

        from config.settings import load_settings

        self._cfg = load_settings().db
        if not self._cfg.configured:
            raise SpayerDbError(
                "symplr DB not configured; missing: "
                + ", ".join(self._cfg.missing_fields())
                + "\n  Set CAQH_QA__DB__HOST / __DATABASE / __USER / __PASSWORD"
            )
        self.driver = resolve_driver()
        self._engine = create_engine(
            self._cfg.sqlalchemy_url(driver=self.driver),
            pool_pre_ping=True,
            pool_size=self._cfg.pool_size,
            max_overflow=2,
            echo=self._cfg.echo_sql,
            connect_args={"timeout": self._cfg.login_timeout_s},
        )

        query_timeout = self._cfg.query_timeout_s

        @event.listens_for(self._engine, "connect")
        def _set_query_timeout(dbapi_conn: Any, _record: Any) -> None:
            # pyodbc Connection.timeout is the *query* timeout; the DSN
            # 'Connection Timeout' keyword is the *login* timeout.
            dbapi_conn.timeout = query_timeout

    # ------------------------------------------------------------------ read

    def query(self, sql: str, params: dict[str, Any] | None = None) -> list[Row]:
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self._engine.connect() as conn:
                result = conn.execute(text(sql), params or {})
                return [dict(r._mapping) for r in result]
        except SQLAlchemyError as exc:
            raise _enrich(exc, self.driver) from exc

    def query_raw(self, sql: str) -> list[Row]:
        """Execute SQL verbatim - no bind-parameter interpolation.

        Required for L3: the SUT's SQL constants are f-string interpolated
        (DEF-038) and contain literals such as `declare @LChangedOn ...` and
        `{practitioner_id}` that SQLAlchemy's `text()` must not reinterpret.
        """
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self._engine.connect() as conn:
                result = conn.exec_driver_sql(sql)
                if result.returns_rows:
                    return [dict(r._mapping) for r in result]
                return []
        except SQLAlchemyError as exc:
            raise _enrich(exc, self.driver) from exc

    def scalar(self, sql: str, params: dict[str, Any] | None = None) -> Any:
        rows = self.query(sql, params)
        return next(iter(rows[0].values())) if rows else None

    # ----------------------------------------------------------------- write

    def execute(self, sql: str, params: dict[str, Any] | Sequence[dict[str, Any]] | None = None) -> int:
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self._engine.begin() as conn:
                result = conn.execute(text(sql), params or {})
                return result.rowcount or 0
        except SQLAlchemyError as exc:
            raise _enrich(exc, self.driver) from exc

    def insert_returning_id(self, sql: str, params: dict[str, Any]) -> int:
        """INSERT ... then SCOPE_IDENTITY(); used by the P2 builders."""
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self._engine.begin() as conn:
                conn.execute(text(sql), params)
                return int(conn.execute(text("SELECT CAST(SCOPE_IDENTITY() AS bigint)")).scalar_one())
        except SQLAlchemyError as exc:
            raise _enrich(exc, self.driver) from exc

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """Explicit transaction; rolls back on exception."""
        from sqlalchemy.exc import SQLAlchemyError

        try:
            with self._engine.begin() as conn:
                yield conn
        except SQLAlchemyError as exc:
            raise _enrich(exc, self.driver) from exc

    # ------------------------------------------------------------ diagnostics

    def ping(self) -> dict[str, Any]:
        row = self.query(
            "SELECT @@VERSION AS version, DB_NAME() AS db_name, "
            "SUSER_SNAME() AS login_name, SYSDATETIME() AS server_time, "
            "SYSDATETIMEOFFSET() AS server_time_offset"
        )[0]
        row["version"] = str(row["version"]).splitlines()[0]
        row["driver"] = self.driver
        return row

    def dispose(self) -> None:
        self._engine.dispose()