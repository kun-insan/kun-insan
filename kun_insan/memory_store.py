"""Memory store (task 01): an encrypted, local store for memory entries.

Rules enforced here, in code:
- every entry follows schema/memory-entry.schema.json
- newer wins, and the old version is kept in `history`
- an inferred fact never overrides a stated one: a Conflict is returned instead
- the user can list, edit, delete, export and import everything
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from . import crypto
from .crypto import StoreError, WrongPassphrase

__all__ = ["Conflict", "InvalidEntry", "MemoryStore", "StoreError", "WrongPassphrase"]

Entry = dict[str, Any]
State = dict[str, dict[str, Any]]

EXPORT_FORMAT = "kun-insan-memory"
EXPORT_VERSION = 2  # 2 added "state"; version 1 can still be read

# docs/blocks/memory-blocks.md. Other blocks must pass review_every_days.
DEFAULT_REVIEW_DAYS = {
    "finance": 7,
    "goals": 30,
    "work": 30,
    "routine_health": 30,
    "relationships": 90,
}
SENSITIVE_BLOCKS = {"finance", "routine_health"}


class InvalidEntry(ValueError):
    """The entry breaks the schema or a memory rule. Nothing was saved."""


@dataclass(frozen=True)
class Conflict:
    """An inferred fact tried to replace a stated one. For the auditor's queue.

    The store was not changed. `existing` is what the user said, `proposed` is
    the entry as it would have looked.
    """

    existing: Entry
    proposed: Entry
    reason: str = "inferred_over_stated"


def _load_schema() -> dict[str, Any]:
    here = Path(__file__).resolve().parent
    name = "memory-entry.schema.json"
    for path in (here / name, here.parent / "schema" / name):
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(name)


_formats = FormatChecker(formats=())


@_formats.checks("date", raises=ValueError)
def _is_date(value: object) -> bool:
    # fromisoformat alone also accepts "20261230" on newer Pythons, which would
    # break date ordering.
    if not isinstance(value, str):
        return True
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    dt.date.fromisoformat(value)
    return True


_validator = Draft202012Validator(_load_schema(), format_checker=_formats)


def _checked(entry: Any) -> Entry:
    """Return a validated copy, with the block's default review age filled in."""
    entry = copy.deepcopy(entry)
    error = next(iter(_validator.iter_errors(entry)), None)
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path) or "entry"
        raise InvalidEntry(f"{where}: {error.message}")
    if not entry["content"].strip():
        raise InvalidEntry("content: must not be empty")
    if entry.get("confidence", 0) != entry.get("confidence", 0):
        raise InvalidEntry("confidence: must be a number")

    days = entry.get("review_every_days")
    if entry["stability"] == "stable":
        if days is not None:
            raise InvalidEntry("review_every_days: only for changing facts")
    else:
        if days is None:
            days = DEFAULT_REVIEW_DAYS.get(entry["block"])
        if days is None:
            raise InvalidEntry(
                f"review_every_days: required, block {entry['block']!r} has no default"
            )
        if days < 1:
            raise InvalidEntry("review_every_days: must be at least 1")
        entry["review_every_days"] = days
    return entry


def _today() -> str:
    return dt.date.today().isoformat()


class MemoryStore:
    """One user's memory. Use `create()` or `open()`, not the constructor.

    Every change is written to disk before it is visible in memory. Meant for
    one process at a time: there is no locking between processes.
    """

    def __init__(self, path: Path, key: bytes, salt: bytes, entries: dict[str, Entry], state: State):
        self._path = path
        self._key = key
        self._salt = salt
        self._entries = entries
        self._state = state

    # --- open / create -------------------------------------------------

    @classmethod
    def create(cls, path: str | os.PathLike[str], passphrase: str) -> MemoryStore:
        """Create an empty store. Never replaces an existing file."""
        path = Path(path)
        if path.exists():
            raise FileExistsError(path)
        salt = crypto.new_salt()
        store = cls(path, crypto.derive_key(passphrase, salt), salt, {}, {})
        store._commit({})
        return store

    @classmethod
    def open(cls, path: str | os.PathLike[str], passphrase: str) -> MemoryStore:
        path = Path(path)
        blob = path.read_bytes()
        salt = crypto.read_salt(blob)
        key = crypto.derive_key(passphrase, salt)
        text = crypto.decrypt(key, blob).decode("utf-8")
        return cls(path, key, salt, *_parse(text))

    # --- read ----------------------------------------------------------

    def get(self, entry_id: str) -> Entry:
        """Raises KeyError if there is no such entry."""
        return copy.deepcopy(self._entries[entry_id])

    def list(self, block: str | None = None) -> list[Entry]:
        return [
            copy.deepcopy(e) for e in self._entries.values() if block is None or e["block"] == block
        ]

    def due_for_review(self, today: str | None = None) -> list[Entry]:
        """Changing facts whose review age has been reached, most overdue first.

        A 7-day fact is due on day 7, so a weekly sync always catches it.
        """
        now = dt.date.fromisoformat(today or _today())
        due = []
        for entry in self._entries.values():
            if entry["stability"] != "changing":
                continue
            age = (now - dt.date.fromisoformat(entry["date"])).days
            overdue = age - entry["review_every_days"]
            if overdue >= 0:
                due.append((overdue, entry))
        due.sort(key=lambda pair: pair[0], reverse=True)
        return [copy.deepcopy(entry) for _, entry in due]

    # --- write ---------------------------------------------------------

    def add(
        self,
        block: str,
        content: str,
        *,
        source: str,
        origin: str,
        stability: str,
        date: str | None = None,
        review_every_days: int | None = None,
        confidence: float | None = None,
        sensitive: bool | None = None,
    ) -> Entry:
        """Add a new fact. Finance and health are marked sensitive by default."""
        entry: Entry = {
            "id": str(uuid.uuid4()),
            "block": block,
            "content": content,
            "date": date or _today(),
            "source": source,
            "origin": origin,
            "stability": stability,
            "review_every_days": review_every_days,
            "sensitive": block in SENSITIVE_BLOCKS if sensitive is None else sensitive,
            "history": [],
        }
        if confidence is not None:
            entry["confidence"] = confidence
        entry = _checked(entry)
        self._commit({**self._entries, entry["id"]: entry})
        return copy.deepcopy(entry)

    def update(
        self,
        entry_id: str,
        content: str,
        *,
        source: str,
        origin: str,
        date: str | None = None,
        confidence: float | None = None,
    ) -> Entry | Conflict:
        """Give a fact a new value, or re-confirm it by passing the same content.

        - Newer (or same-day) wins and the old version goes to `history`.
        - A value dated before the current one goes to `history` only.
        - The same content just refreshes the date, so the review clock restarts.
        - Inferred against stated changes nothing. A different value returns a
          Conflict for the auditor.
        """
        old = self._entries[entry_id]
        new = {
            **old,
            "content": content,
            "source": source,
            "origin": origin,
            "date": date or _today(),
        }
        # Confidence belonged to the old value, so it isn't carried over.
        new.pop("confidence", None)
        if confidence is not None:
            new["confidence"] = confidence
        new = _checked(new)

        same = new["content"] == old["content"]
        older = new["date"] < old["date"]
        history = list(old.get("history", []))

        if old["origin"] == "stated" and new["origin"] == "inferred":
            if same:
                return copy.deepcopy(old)
            return Conflict(existing=copy.deepcopy(old), proposed=new)

        if older:
            if same:
                return copy.deepcopy(old)
            history.append({"content": new["content"], "date": new["date"]})
            new = copy.deepcopy(old)
        elif not same:
            history.append({"content": old["content"], "date": old["date"]})
        # Stable sort: same-day versions stay in the order they arrived.
        new["history"] = sorted(history, key=lambda h: h.get("date", ""))

        self._commit({**self._entries, entry_id: new})
        return copy.deepcopy(new)

    def delete(self, entry_id: str) -> None:
        """Forget a fact completely, its history included."""
        if entry_id not in self._entries:
            raise KeyError(entry_id)
        self._commit({k: v for k, v in self._entries.items() if k != entry_id})

    # --- state of other blocks -----------------------------------------

    def get_state(self, name: str) -> dict[str, Any]:
        """Working data of another block (e.g. the prediction log), {} if none."""
        return copy.deepcopy(self._state.get(name, {}))

    def set_state(self, name: str, value: dict[str, Any]) -> None:
        """Save a block's working data. Encrypted and exported with everything else."""
        # Through JSON, so what's in memory is exactly what a reopen would give.
        value = json.loads(json.dumps(value, allow_nan=False))
        self._commit(self._entries, {**self._state, name: value})

    # --- export / import -----------------------------------------------

    def export_json(self) -> str:
        """The whole store as readable JSON. NOT encrypted: keep it safe."""
        return _dump(self._entries, self._state)

    def import_json(self, text: str, *, replace: bool = False) -> int:
        """Load an export and return how many entries it held.

        All or nothing: one bad entry and nothing changes. A store that already
        has entries is only replaced when `replace=True`.
        """
        entries, state = _parse(text)
        if (self._entries or self._state) and not replace:
            raise StoreError("store is not empty: pass replace=True to replace everything in it")
        self._commit(entries, state)
        return len(entries)

    # --- disk ----------------------------------------------------------

    def _commit(self, entries: dict[str, Entry], state: State | None = None) -> None:
        """Write to a temporary file, then swap it in, so a crash can't cut the store short."""
        state = self._state if state is None else state
        blob = crypto.encrypt(self._key, self._salt, _dump(entries, state).encode("utf-8"))
        # mkstemp makes the file readable by its owner only.
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=f".{self._path.name}.")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._entries = entries
        self._state = state


def _dump(entries: dict[str, Entry], state: State) -> str:
    data = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "entries": list(entries.values()),
        "state": state,
    }
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)


def _parse(text: str) -> tuple[dict[str, Entry], State]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise StoreError(f"not valid JSON: {error}") from None
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
        raise StoreError("not a Kun Insan memory export")
    if data.get("version") not in (1, EXPORT_VERSION):
        raise StoreError(f"unsupported export version: {data.get('version')!r}")
    if not isinstance(data.get("entries"), list):
        raise StoreError("the export has no list of entries")
    state = data.get("state", {})
    if not isinstance(state, dict) or not all(isinstance(v, dict) for v in state.values()):
        raise StoreError("the export has a damaged state section")
    entries: dict[str, Entry] = {}
    for raw in data["entries"]:
        entry = _checked(raw)
        if entry["id"] in entries:
            raise InvalidEntry(f"id: duplicate {entry['id']!r}")
        entries[entry["id"]] = entry
    return entries, state
