"""In-memory private state backend for tests (same contract as pactbot.state.StateBackend). Synthetic only."""
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pactbot.state import Read, StateError  # noqa: E402


class MemoryState:
    configured = True

    def __init__(self, files=None, down: str = ""):
        self.files = {k: (copy.deepcopy(v), f"v{i}") for i, (k, v) in enumerate((files or {}).items())}
        self.down = down  # a StateError kind to raise on every call, e.g. "server_error"
        self.writes = []
        self.n = 0

    async def verify(self) -> None:
        if self.down:
            raise StateError(self.down, op="verify")

    async def read(self, path: str) -> Read:
        if self.down:
            raise StateError(self.down, path)
        if path not in self.files:
            return Read({}, None, True)
        data, ver = self.files[path]
        return Read(copy.deepcopy(data), ver, False)

    async def write(self, path, data, message, sha):
        if self.down:
            raise StateError(self.down, path, op="write")
        cur = self.files.get(path)
        if (cur[1] if cur else None) != sha:
            raise StateError("conflict", path, 409, "write")
        self.n += 1
        self.files[path] = (copy.deepcopy(data), f"w{self.n}")
        self.writes.append((path, copy.deepcopy(data)))
        return f"w{self.n}"
