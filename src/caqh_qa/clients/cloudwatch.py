from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from caqh_qa.clients.aws import client

RECORD_UID_RE = re.compile(r"\[RecordUID=([^\]]+)\]")
PK_RE = re.compile(r"\[PK=([^\]]+)\]")


@dataclass(frozen=True)
class LogEvent:
    timestamp: int
    message: str

    @property
    def record_uid(self) -> str | None:
        m = RECORD_UID_RE.search(self.message)
        return m.group(1) if m and m.group(1) != "-" else None

    @property
    def pk(self) -> str | None:
        m = PK_RE.search(self.message)
        return m.group(1) if m and m.group(1) != "-" else None


class CloudWatchClient:
    def __init__(self) -> None:
        self._logs = client("logs")

    def fetch_stream(self, group: str, stream: str) -> list[LogEvent]:
        events: list[LogEvent] = []
        kwargs: dict[str, Any] = {
            "logGroupName": group,
            "logStreamName": stream,
            "startFromHead": True,
        }
        seen_token: str | None = None
        while True:
            page = self._logs.get_log_events(**kwargs)  # type: ignore[attr-defined]
            events.extend(LogEvent(e["timestamp"], e["message"]) for e in page["events"])
            token = page.get("nextForwardToken")
            if not token or token == seen_token:
                return events
            seen_token = token
            kwargs["nextToken"] = token

    @staticmethod
    def grep(events: list[LogEvent], pattern: str) -> list[LogEvent]:
        rx = re.compile(pattern, re.IGNORECASE)
        return [e for e in events if rx.search(e.message)]

    @staticmethod
    def for_record(events: list[LogEvent], record_uid: str) -> list[LogEvent]:
        return [e for e in events if e.record_uid == record_uid]