from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from botocore.exceptions import ClientError

from caqh_qa.clients.aws import client


class SsmClient:
    """Used in P3 to point the SUT at the CAQH simulator without touching code."""

    def __init__(self) -> None:
        from config.settings import load_settings

        self._ssm = client("ssm")
        self._cfg = load_settings()

    def path(self, key: str) -> str:
        return self._cfg.ssm.path(key, self._cfg.env_name)

    def get(self, key: str) -> str | None:
        try:
            return self._ssm.get_parameter(  # type: ignore[attr-defined]
                Name=self.path(key), WithDecryption=True
            )["Parameter"]["Value"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ParameterNotFound":
                return None
            raise

    def put(self, key: str, value: str, *, param_type: str = "String") -> None:
        self._ssm.put_parameter(  # type: ignore[attr-defined]
            Name=self.path(key), Value=value, Type=param_type, Overwrite=True
        )

    @contextmanager
    def overridden(self, **overrides: str) -> Iterator[None]:
        """Temporarily repoint SSM parameters; always restored."""
        original = {k: self.get(k) for k in overrides}
        try:
            for key, value in overrides.items():
                self.put(key, value)
            yield
        finally:
            for key, value in original.items():
                if value is not None:
                    self.put(key, value)