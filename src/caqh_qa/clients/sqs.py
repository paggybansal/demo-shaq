from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from caqh_qa.clients.aws import client

UUID_TAG_RE = re.compile(r"<\s*(?:\w+:)?uuid\s*>([^<]+)<", re.IGNORECASE)


class SqsClient:
    def __init__(self) -> None:
        from config.settings import load_settings

        self._sqs = client("sqs")
        self._settle = load_settings().sqs.drain_settle_s

    def url(self, name_or_url: str) -> str:
        if name_or_url.startswith("http"):
            return name_or_url
        return self._sqs.get_queue_url(QueueName=name_or_url)["QueueUrl"]  # type: ignore[attr-defined]

    def send(self, queue: str, body: str) -> dict[str, Any]:
        return self._sqs.send_message(QueueUrl=self.url(queue), MessageBody=body)  # type: ignore[attr-defined]

    def drain(self, queue: str, *, settle: int | None = None) -> list[str]:
        """Long-poll until `settle` seconds elapse with no new messages.

        Deletes as it reads, so a drained queue is also a purged queue. Never
        `receive_message`-once-and-hope: SQS returns a subset per call.
        """
        url = self.url(queue)
        budget = settle if settle is not None else self._settle
        bodies: list[str] = []
        idle = 0
        while idle < budget:
            resp = self._sqs.receive_message(  # type: ignore[attr-defined]
                QueueUrl=url,
                MaxNumberOfMessages=10,
                WaitTimeSeconds=5,
                MessageAttributeNames=["All"],
                AttributeNames=["All"],
            )
            messages = resp.get("Messages", [])
            if not messages:
                idle += 5
                continue
            idle = 0
            entries = []
            for msg in messages:
                bodies.append(msg["Body"])
                entries.append({"Id": msg["MessageId"], "ReceiptHandle": msg["ReceiptHandle"]})
            self._sqs.delete_message_batch(QueueUrl=url, Entries=entries)  # type: ignore[attr-defined]
        return bodies

    def drain_indexed(
        self, queue: str, *, key: str = "uuid", settle: int | None = None
    ) -> dict[str, list[str]]:
        """Drain and index by correlation key (msg_uid). Handles XML and JSON bodies."""
        indexed: dict[str, list[str]] = defaultdict(list)
        for body in self.drain(queue, settle=settle):
            indexed[self._extract(body, key)].append(body)
        return dict(indexed)

    @staticmethod
    def _extract(body: str, key: str) -> str:
        stripped = body.lstrip()
        if stripped.startswith("{"):
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                return "<unparseable>"
            for candidate in (key, "msg_uid", "uuid", "uid"):
                if isinstance(payload, dict) and candidate in payload:
                    return str(payload[candidate])
            return "<no-key>"
        match = UUID_TAG_RE.search(body)
        return match.group(1).strip() if match else "<no-key>"

    def purge(self, queue: str) -> None:
        """Drain-based purge. AWS PurgeQueue has a 60s cooldown that breaks
        back-to-back test runs, so we never rely on it."""
        self.drain(queue, settle=5)

    def approximate_depth(self, queue: str) -> int:
        attrs = self._sqs.get_queue_attributes(  # type: ignore[attr-defined]
            QueueUrl=self.url(queue), AttributeNames=["ApproximateNumberOfMessages"]
        )["Attributes"]
        return int(attrs["ApproximateNumberOfMessages"])