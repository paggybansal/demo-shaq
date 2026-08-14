from __future__ import annotations

from typing import Any

from boto3.dynamodb.conditions import Attr

from caqh_qa.clients.aws import resource
from caqh_qa.wait import wait_until

Item = dict[str, Any]


class DynamoClient:
    def __init__(self) -> None:
        self._ddb = resource("dynamodb")

    def table(self, name: str) -> Any:
        return self._ddb.Table(name)  # type: ignore[attr-defined]

    def key_schema(self, name: str) -> list[dict[str, str]]:
        """Answers Q4: is the retry table's PK really delete_indicator?"""
        return self.table(name).key_schema

    def put(self, name: str, item: Item) -> None:
        self.table(name).put_item(Item=item)

    def get(self, name: str, key: Item) -> Item | None:
        return self.table(name).get_item(Key=key).get("Item")

    def scan_all(self, name: str, filter_expression: Any = None) -> list[Item]:
        table = self.table(name)
        kwargs: dict[str, Any] = {}
        if filter_expression is not None:
            kwargs["FilterExpression"] = filter_expression
        items: list[Item] = []
        while True:
            page = table.scan(**kwargs)
            items.extend(page.get("Items", []))
            token = page.get("LastEvaluatedKey")
            if not token:
                return items
            kwargs["ExclusiveStartKey"] = token

    def scan_reserved(self, name: str, *, field: str = "practitioner_id") -> list[Item]:
        """Only items belonging to this harness (reserved-namespace prefix)."""
        from config.settings import load_settings

        prefix = load_settings().test_data.caqh_id_prefix
        # practitioner ids are DB-generated, so match on our CAQH id prefix and
        # fall back to an explicit qa marker attribute when present.
        return [
            it
            for it in self.scan_all(name, Attr(field).exists())
            if str(it.get("caqh_id", "")).startswith(prefix) or it.get("qa_owned") == "Y"
        ]

    def delete_items(self, name: str, items: list[Item]) -> int:
        keys = [k["AttributeName"] for k in self.key_schema(name)]
        table = self.table(name)
        with table.batch_writer() as batch:
            for item in items:
                batch.delete_item(Key={k: item[k] for k in keys})
        return len(items)

    def wait_for_item(
        self, name: str, *, field: str, value: str, timeout: int = 120
    ) -> list[Item]:
        return wait_until(
            lambda: self.scan_all(name, Attr(field).eq(value)) or None,
            timeout=timeout,
            interval=3,
            desc=f"item in {name} where {field}={value}",
        )