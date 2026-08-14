from __future__ import annotations

import json
from typing import Any

from botocore.exceptions import ClientError

from caqh_qa.clients.aws import client


class S3Client:
    def __init__(self) -> None:
        self._s3 = client("s3")

    def get_text(self, bucket: str, key: str) -> str | None:
        try:
            return self._s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode()  # type: ignore[attr-defined]
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"NoSuchKey", "404"}:
                return None
            raise

    def put_text(self, bucket: str, key: str, body: str) -> None:
        self._s3.put_object(Bucket=bucket, Key=key, Body=body.encode())  # type: ignore[attr-defined]

    def get_json(self, bucket: str, key: str) -> Any | None:
        raw = self.get_text(bucket, key)
        return None if raw is None else json.loads(raw)

    def put_json(self, bucket: str, key: str, payload: Any) -> None:
        self.put_text(bucket, key, json.dumps(payload))

    def delete(self, bucket: str, key: str) -> None:
        self._s3.delete_object(Bucket=bucket, Key=key)  # type: ignore[attr-defined]

    def exists(self, bucket: str, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=bucket, Key=key)  # type: ignore[attr-defined]
            return True
        except ClientError:
            return False