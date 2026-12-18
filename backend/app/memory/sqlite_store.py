"""SQLite 持久化存储实现（可选，需安装 aiosqlite）"""
import asyncio
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List

from ..storage.database import get_default_db_path, initialize_database
from .base import BaseMemoryStore
from .data_model import MemoryItem


class SqliteMemoryStore(BaseMemoryStore):
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = str(get_default_db_path() if db_path is None else db_path)
        self._initialized = False

    async def init_table(self) -> None:
        if not self._initialized:
            await asyncio.to_thread(initialize_database, self.db_path)
            self._initialized = True

    @asynccontextmanager
    async def _connect(self):
        import aiosqlite

        await self.init_table()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA foreign_keys=ON")
            yield db

    async def save(self, user_id: str, item: MemoryItem) -> None:
        async with self._connect() as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO user_memory
                (user_id, memory_id, content, source, weight, create_time, last_access_time)
                VALUES (?,?,?,?,?,?,?)
                """,
                (
                    user_id, item.memory_id, item.content, item.source,
                    item.weight, item.create_time, item.last_access_time,
                ),
            )
            await db.commit()

    async def list_all(self, user_id: str) -> List[MemoryItem]:
        res: List[MemoryItem] = []
        async with self._connect() as db:
            db.row_factory = sqlite3.Row
            cursor = await db.execute(
                """SELECT memory_id, content, source, weight, create_time, last_access_time
                   FROM user_memory WHERE user_id = ?""", (user_id,)
            )
            rows = await cursor.fetchall()
            for r in rows:
                res.append(MemoryItem.from_dict(dict(r)))
        return res

    async def delete(self, user_id: str, memory_id: str) -> bool:
        async with self._connect() as db:
            cur = await db.execute(
                "DELETE FROM user_memory WHERE user_id=? AND memory_id=?",
                (user_id, memory_id),
            )
            await db.commit()
            return cur.rowcount > 0

    async def clear(self, user_id: str) -> None:
        async with self._connect() as db:
            await db.execute(
                "DELETE FROM user_memory WHERE user_id = ?", (user_id,)
            )
            await db.commit()
