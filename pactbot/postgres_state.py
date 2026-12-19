"""Private bot state over Postgres. No public GitHub fallback."""
import asyncio
import json
from contextlib import asynccontextmanager

import psycopg
from psycopg.types.json import Jsonb

from .state import Read, StateError

KEYS = ("pending.json", "memory.json", "links.json", "digest.json", "tx_applied.json", "tx_seen.json")


class PostgresState:
    def __init__(self, dsn):
        self._dsn = (dsn or "").strip()
        self.configured = bool(self._dsn)

    @asynccontextmanager
    async def connection(self, path="", op="read"):
        if not self.configured:
            raise StateError("missing_config", path, op=op)
        try:
            async with asyncio.timeout(20):
                async with await psycopg.AsyncConnection.connect(
                    self._dsn, connect_timeout=8, prepare_threshold=None
                ) as db:
                    yield db
        except (psycopg.Error, OSError, TimeoutError, ValueError, TypeError):
            raise StateError("database_unavailable", path, op=op) from None

    async def verify(self):
        async with self.connection(op="verify") as db:
            cur = await db.execute("SELECT name FROM pact_private.bot_state")
            if not set(KEYS).issubset({row[0] for row in await cur.fetchall()}):
                raise StateError("incomplete_import", op="verify")

    async def read(self, path):
        async with self.connection(path) as db:
            cur = await db.execute(
                "SELECT payload, revision FROM pact_private.bot_state WHERE name=%s", (path,))
            row = await cur.fetchone()
            if row is None:
                if path in KEYS:
                    raise StateError("incomplete_import", path)
                return Read({}, None, True)
            return Read(row[0], str(row[1]), False)

    async def write(self, path, data, message, sha):
        async with self.connection(path, "write") as db:
            if sha is None:
                cur = await db.execute(
                    "INSERT INTO pact_private.bot_state(name,payload) VALUES (%s,%s) "
                    "ON CONFLICT DO NOTHING RETURNING revision", (path, Jsonb(data)))
            else:
                cur = await db.execute(
                    "UPDATE pact_private.bot_state SET payload=%s, revision=revision+1 "
                    "WHERE name=%s AND revision=%s RETURNING revision", (Jsonb(data), path, int(sha)))
            row = await cur.fetchone()
            if not row:
                raise StateError("conflict", path, op="write")
            return str(row[0])

    async def seed(self, records):
        """All six files, once, in one transaction. Verify contents before committing."""
        if set(records) != set(KEYS) or not all(isinstance(v, dict) for v in records.values()):
            raise StateError("invalid_import")
        async with self.connection(op="seed") as db:
            for path in KEYS:
                cur = await db.execute(
                    "INSERT INTO pact_private.bot_state(name,payload) VALUES (%s,%s) "
                    "ON CONFLICT DO NOTHING RETURNING payload", (path, Jsonb(records[path])))
                row = await cur.fetchone()
                if not row or row[0] != records[path]:
                    raise StateError("import_conflict", path)


if __name__ == "__main__":
    import os
    import sys
    from pathlib import Path

    try:
        folder = Path(sys.argv[1])
        records = {key: json.loads((folder / key).read_text(encoding="utf-8")) for key in KEYS}
        asyncio.run(PostgresState(os.getenv("PACT_DATABASE_URL")).seed(records))
    except (IndexError, OSError, ValueError, StateError):
        sys.exit("Import incomplete. Check the private backup, connection and target before retrying.")
    print("Six state records imported and verified.")
