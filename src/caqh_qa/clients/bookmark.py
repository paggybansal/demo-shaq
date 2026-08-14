"""Bookmark is an INPUT to Glue 1, so tests must control it explicitly."""

from __future__ import annotations

from datetime import datetime

import pytz

from caqh_qa.clients.s3 import S3Client

FORMAT = "%Y-%m-%d %H:%M:%S"
FIELD = "last_updated_date"


class BookmarkClient:
    def __init__(self) -> None:
        from config.settings import load_settings

        cfg = load_settings()
        self._s3 = S3Client()
        self._bucket = cfg.s3.bucket
        self._key = cfg.s3.bookmark_key
        self._tz = pytz.timezone(cfg.test_data.timezone)
        self._snapshot: str | None = None
        self._snapshot_taken = False

    def _require(self) -> tuple[str, str]:
        if not self._bucket or not self._key:
            raise RuntimeError("s3.bucket / s3.bookmark_key not configured for this env")
        return self._bucket, self._key

    def now(self) -> datetime:
        return datetime.now(self._tz)

    def get_raw(self) -> str | None:
        return self._s3.get_text(*self._require())

    def get(self) -> datetime | None:
        raw = self.get_raw()
        if not raw:
            return None
        import json

        try:
            value = json.loads(raw).get(FIELD)
        except json.JSONDecodeError:
            return None
        return self._tz.localize(datetime.strptime(value, FORMAT)) if value else None

    def set(self, when: datetime) -> None:
        if when.tzinfo is None:
            when = self._tz.localize(when)
        bucket, key = self._require()
        self._s3.put_json(bucket, key, {FIELD: when.astimezone(self._tz).strftime(FORMAT)})

    def set_raw(self, body: str) -> None:
        """For malformed / empty-file scenarios."""
        self._s3.put_text(*self._require(), body)

    def delete(self) -> None:
        """Proves the NoSuchKey path -> silent full reprocess."""
        self._s3.delete(*self._require())

    def snapshot(self) -> None:
        self._snapshot = self.get_raw()
        self._snapshot_taken = True

    def restore(self) -> None:
        if not self._snapshot_taken:
            return
        bucket, key = self._require()
        if self._snapshot is None:
            self._s3.delete(bucket, key)
        else:
            self._s3.put_text(bucket, key, self._snapshot)