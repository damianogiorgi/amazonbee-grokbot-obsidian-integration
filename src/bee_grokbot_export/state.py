"""Local state: cursor, processed-ID dedup store, pending store, run lock."""
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)


class CursorStore:
    """.bee-cursor: written ONLY after a fully successful batch."""

    def __init__(self, path: Path):
        self.path = path

    def read(self) -> str | None:
        if not self.path.exists():
            return None
        value = self.path.read_text(encoding="utf-8").strip()
        return value or None

    def write(self, value: str) -> None:
        atomic_write(self.path, value + "\n")


class JsonMapStore:
    """A small JSON object persisted after every change (crash-safe enough for one item at a time)."""

    def __init__(self, path: Path):
        self.path = path
        self._data: dict[str, Any] = {}
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip()
            self._data = json.loads(raw) if raw else {}

    def __contains__(self, key: str) -> bool:
        return key in self._data

    def get(self, key: str) -> Any:
        return self._data.get(key)

    def keys(self) -> list[str]:
        return list(self._data.keys())

    def items(self) -> list[tuple[str, Any]]:
        return list(self._data.items())

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._save()

    def remove(self, key: str) -> None:
        if key in self._data:
            del self._data[key]
            self._save()

    def _save(self) -> None:
        atomic_write(self.path, json.dumps(self._data, indent=2, sort_keys=True))


class ProcessedStore(JsonMapStore):
    """.processed-ids.json: item keys already handled (sent/discarded/blocked). Never resent."""


class PendingStore(JsonMapStore):
    """.pending-ids.json: items seen but not finished yet (state != done, or bee sync file missing)."""

    def add(self, key: str, reason: str, now_iso: str) -> None:
        current = self.get(key) or {}
        self.set(key, {"first_seen": current.get("first_seen", now_iso), "last_seen": now_iso, "reason": reason})


@contextmanager
def run_lock(state_dir: Path) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / ".lock"
    with open(lock_path, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another bee-grokbot-export run is in progress") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
