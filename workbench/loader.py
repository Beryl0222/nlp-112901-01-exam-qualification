"""资料交换包读取。

只负责把来件包原样读入并建立索引，不做任何业务转写。合成资料是不受信数据，
调用方应使用独立目录保存并以路径参数传入。
"""

from __future__ import annotations

import json
from pathlib import Path

from .textutil import TextSpan, find_span


class Inbox:
    """来件包内存索引。"""

    def __init__(self, records: list[dict]):
        self.records = records
        self._by_id = {record["id"]: record for record in records}
        if len(self._by_id) != len(records):
            raise ValueError("资料包存在重复 id")

    @classmethod
    def load(cls, path: str | Path) -> "Inbox":
        with Path(path).open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return cls(payload["records"])

    def get(self, record_id: str) -> dict:
        return self._by_id[record_id]

    def add_record(self, record: dict) -> None:
        """登记一条附加记录（主要供测试构造有权文本冲突场景）。"""
        if record["id"] in self._by_id:
            raise ValueError(f"资料 id 已存在：{record['id']}")
        self.records.append(record)
        self._by_id[record["id"]] = record

    def text(self, record_id: str) -> str:
        return self._by_id[record_id]["text"]

    def by_kind(self, kind: str) -> list[dict]:
        return [record for record in self.records if record["kind"] == kind]

    def by_namespace(self, namespace: str) -> list[dict]:
        return [record for record in self.records if record["namespace"] == namespace]

    def span(self, record_id: str, needle: str) -> TextSpan:
        return find_span(record_id, self.text(record_id), needle)

    def references_of(self, record_id: str) -> list[str]:
        return list(self._by_id[record_id]["references"])
