"""Use a disposable local cluster, never the configured production URL."""
import asyncio
import tempfile
import socket
import subprocess
from pathlib import Path

import pytest

from pactbot.postgres_state import KEYS, PostgresState, StateError


def test_missing_config():
    with pytest.raises(StateError, match="missing_config"):
        asyncio.run(PostgresState("").verify())


def test_private_postgres():
    pgserver = pytest.importorskip("pgserver")
    binaries = Path(pgserver.__file__).parent / "pginstall" / "bin"
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        subprocess.run([binaries / "initdb", "-D", folder, "-A", "trust", "-U", "tester"], check=True)
        ctl = [binaries / "pg_ctl", "-D", folder]
        opts = f"-c listen_addresses=127.0.0.1 -c unix_socket_directories='' -p {port}"
        subprocess.run(ctl + ["-o", opts, "-l", str(Path(folder) / "log"), "start"], check=True)
        try:
            asyncio.run(exercise(f"postgresql://tester@127.0.0.1:{port}/postgres"))
        finally:
            subprocess.run(ctl + ["stop"], check=True)


async def exercise(uri):
    db = PostgresState(uri)
    sql = (Path(__file__).parents[1] / "migrations/001_bot_state.sql").read_text()
    async with db.connection() as conn:
        await conn.execute("CREATE ROLE anon")
        await conn.execute(sql)
    with pytest.raises(StateError, match="incomplete_import"):
        await db.verify()
    async with db.connection() as conn:
        result = await conn.execute("SELECT has_schema_privilege('anon','pact_private','usage')")
        assert await result.fetchone() == (False,)
    records = {name: {"test": name} for name in KEYS}
    await db.write(KEYS[-1], {}, "existing", None)
    with pytest.raises(StateError, match="import_conflict"):
        await db.seed(records)
    with pytest.raises(StateError, match="incomplete_import"):
        await db.read(KEYS[0])
    async with db.connection() as conn:
        await conn.execute("DELETE FROM pact_private.bot_state")
    await db.seed(records)
    await db.verify()
    original = await db.read(KEYS[0])
    assert original.data == records[KEYS[0]]
    results = await asyncio.gather(*(db.write(KEYS[0], {"n": n}, "test", original.sha)
                                     for n in (1, 2)), return_exceptions=True)
    assert results.count("2") == 1
    assert sum(isinstance(x, StateError) and x.kind == "conflict" for x in results) == 1
    assert (await PostgresState(uri).read(KEYS[0])).data["n"] in (1, 2)
