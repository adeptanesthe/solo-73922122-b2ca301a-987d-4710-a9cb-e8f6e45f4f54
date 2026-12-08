"""SQLite 持久化：整个台账状态作为单个 JSON 文档原子写入。

演示规模下足够可靠；每次变更在一个事务内 upsert 并 commit。
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Dict, Optional


class Store:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
        # check_same_thread=False：Flask threaded 模式下由应用层锁串行化写操作
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ledger_kv (
                id         INTEGER PRIMARY KEY CHECK (id = 1),
                data       TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        self._conn.commit()

    def load(self) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT data FROM ledger_kv WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def save(self, state: Dict[str, Any]) -> None:
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        self._conn.execute(
            """
            INSERT INTO ledger_kv (id, data, updated_at)
            VALUES (1, ?, datetime('now'))
            ON CONFLICT(id) DO UPDATE SET
                data = excluded.data,
                updated_at = datetime('now')
            """,
            (payload,),
        )
        self._conn.commit()

    def clear(self) -> None:
        self._conn.execute("DELETE FROM ledger_kv WHERE id = 1")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
