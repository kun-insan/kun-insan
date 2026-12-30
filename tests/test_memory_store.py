"""Synthetic data only."""

import json
import os
import stat

import pytest

from kun_insan import Conflict, InvalidEntry, MemoryStore, StoreError, WrongPassphrase

PASS = "correct horse battery staple"
SAID = {"source": "conversation", "origin": "stated"}
GUESSED = {"source": "meeting", "origin": "inferred"}


@pytest.fixture
def store(tmp_path):
    return MemoryStore.create(tmp_path / "me.kunstore", PASS)


def job(store, **kw):
    args = {**SAID, "stability": "changing", "date": "2026-01-01", **kw}
    return store.add("work", "PM on the search team", **args)


# --- validation ---------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"source": "telepathy"},
        {"origin": "guessed"},
        {"stability": "sometimes"},
        {"date": "01/02/2026"},
        {"date": "20260102"},
        {"date": "2026-02-30"},
        {"confidence": 1.5},
        {"confidence": float("nan")},
        {"review_every_days": 0},
        {"review_every_days": "7"},
        {"stability": "stable", "review_every_days": 7},
    ],
)
def test_bad_entries_are_refused_and_not_saved(store, bad):
    with pytest.raises(InvalidEntry):
        job(store, **bad)
    assert store.list() == []


def test_empty_content_is_refused(store):
    with pytest.raises(InvalidEntry):
        store.add("work", "  ", **SAID, stability="stable")


def test_bad_update_changes_nothing(store):
    before = job(store)
    with pytest.raises(InvalidEntry):
        store.update(before["id"], "x", source="telepathy", origin="stated")
    assert store.get(before["id"]) == before


# --- add / list / delete ------------------------------------------------


def test_list_per_block(store):
    job(store)
    store.add("goals", "Run a 10k", **SAID, stability="changing")
    assert [e["content"] for e in store.list("goals")] == ["Run a 10k"]
    assert len(store.list()) == 2


def test_returned_entries_are_copies(store):
    entry = job(store)
    entry["content"] = "tampered"
    store.list()[0]["history"].append({"content": "tampered"})
    assert store.get(entry["id"])["content"] == "PM on the search team"
    assert store.get(entry["id"])["history"] == []


def test_delete_removes_the_fact_and_its_history(store):
    entry = job(store)
    store.update(entry["id"], "PM on infra", **SAID, date="2026-02-01")
    store.delete(entry["id"])
    assert "search team" not in store.export_json()
    with pytest.raises(KeyError):
        store.delete(entry["id"])


def test_finance_and_health_are_sensitive_by_default(store):
    assert store.add("finance", "Save monthly", **SAID, stability="changing")["sensitive"]
    assert not job(store)["sensitive"]


# --- history ------------------------------------------------------------


def test_newer_wins_and_old_version_is_kept(store):
    entry = job(store, confidence=0.9)
    new = store.update(entry["id"], "PM on infra", **SAID, date="2026-02-01")
    new = store.update(entry["id"], "Head of infra", **SAID, date="2026-02-01")
    assert new["content"] == "Head of infra"
    assert new["history"] == [
        {"content": "PM on the search team", "date": "2026-01-01"},
        {"content": "PM on infra", "date": "2026-02-01"},
    ]
    assert "confidence" not in new


def test_older_value_goes_to_history_only(store):
    entry = job(store)
    after = store.update(entry["id"], "Intern", **SAID, date="2020-01-01")
    assert after["content"] == "PM on the search team"
    assert after["date"] == "2026-01-01"
    assert after["history"] == [{"content": "Intern", "date": "2020-01-01"}]


# --- stated vs inferred -------------------------------------------------


def test_inferred_cannot_overwrite_stated(store):
    entry = job(store)
    result = store.update(entry["id"], "Left the company", **GUESSED, date="2026-02-01")
    assert isinstance(result, Conflict)
    assert result.reason == "inferred_over_stated"
    assert result.existing == entry
    assert result.proposed["content"] == "Left the company"
    assert store.get(entry["id"]) == entry


def test_inferred_agreement_is_no_conflict_but_does_not_reset_review(store):
    entry = job(store)
    result = store.update(entry["id"], entry["content"], **GUESSED, date="2026-02-01")
    assert result == entry


@pytest.mark.parametrize("new", [SAID, GUESSED])
def test_inferred_can_be_replaced(store, new):
    entry = job(store, **GUESSED)
    result = store.update(entry["id"], "PM on infra", **new, date="2026-02-01")
    assert result["content"] == "PM on infra"
    assert result["origin"] == new["origin"]


# --- review -------------------------------------------------------------


def test_review_due_on_the_day_and_not_before(store):
    store.add("finance", "Rent budget", **SAID, stability="changing", date="2026-01-01")
    assert store.due_for_review("2026-01-07") == []
    assert len(store.due_for_review("2026-01-08")) == 1


def test_stable_facts_are_never_due(store):
    store.add("profile", "Born in Springfield", **SAID, stability="stable", date="1990-01-01")
    assert store.due_for_review("2030-01-01") == []


def test_most_overdue_first(store):
    store.add("relationships", "R", **SAID, stability="changing", date="2026-01-01")
    store.add("finance", "F", **SAID, stability="changing", date="2026-01-01")
    assert [e["content"] for e in store.due_for_review("2026-12-01")] == ["F", "R"]


def test_confirming_restarts_the_clock_without_history(store):
    entry = job(store)
    after = store.update(entry["id"], entry["content"], source="sync", origin="stated", date="2026-02-01")
    assert after["history"] == []
    assert store.due_for_review("2026-02-02") == []


def test_changing_fact_in_a_block_without_default_needs_a_review_age(store):
    with pytest.raises(InvalidEntry):
        store.add("hobbies", "Chess", **SAID, stability="changing")
    assert store.add("hobbies", "Chess", **SAID, stability="changing", review_every_days=60)


# --- export / import ----------------------------------------------------


def test_export_import_round_trip(store, tmp_path):
    entry = job(store, confidence=0.8)
    store.update(entry["id"], "مدير البنية التحتية", **SAID, date="2026-02-01")
    store.add("profile", "Speaks Arabic", **SAID, stability="stable")
    other = MemoryStore.create(tmp_path / "other.kunstore", "another passphrase")
    assert other.import_json(store.export_json()) == 2
    assert other.list() == store.list()
    assert other.export_json() == store.export_json()


def test_import_is_all_or_nothing(store):
    job(store)
    before = store.list()
    data = json.loads(store.export_json())
    data["entries"].append({**data["entries"][0], "id": "x", "origin": "guessed"})
    with pytest.raises(InvalidEntry):
        store.import_json(json.dumps(data), replace=True)
    assert store.list() == before


def test_import_does_not_replace_silently(store):
    job(store)
    with pytest.raises(StoreError):
        store.import_json(store.export_json())


@pytest.mark.parametrize("text", ["nope", "[]", "{}", '{"format": "kun-insan-memory", "version": 99}'])
def test_import_refuses_other_files(store, text):
    with pytest.raises(StoreError):
        store.import_json(text)


# --- encryption and disk ------------------------------------------------


def test_reopen_and_nothing_readable_on_disk(store, tmp_path):
    job(store)
    blob = (tmp_path / "me.kunstore").read_bytes()
    assert b"search team" not in blob and b"work" not in blob
    assert MemoryStore.open(tmp_path / "me.kunstore", PASS).list() == store.list()


def test_wrong_passphrase(store, tmp_path):
    with pytest.raises(WrongPassphrase):
        MemoryStore.open(tmp_path / "me.kunstore", "wrong")


@pytest.mark.parametrize("position", [12, 30, -1])  # salt, nonce, tag
def test_tampering_is_detected(store, tmp_path, position):
    path = tmp_path / "me.kunstore"
    blob = bytearray(path.read_bytes())
    blob[position] ^= 1
    path.write_bytes(blob)
    with pytest.raises(WrongPassphrase):
        MemoryStore.open(path, PASS)


def test_create_never_replaces_a_store(store, tmp_path):
    with pytest.raises(FileExistsError):
        MemoryStore.create(tmp_path / "me.kunstore", PASS)


def test_failed_save_changes_nothing(store, tmp_path, monkeypatch):
    entry = job(store)

    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        store.delete(entry["id"])
    monkeypatch.undo()
    assert store.list() == [entry]
    assert MemoryStore.open(tmp_path / "me.kunstore", PASS).list() == [entry]
    assert os.listdir(tmp_path) == ["me.kunstore"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_file_is_private(store, tmp_path):
    assert stat.S_IMODE((tmp_path / "me.kunstore").stat().st_mode) == 0o600


# --- state of other blocks ----------------------------------------------


def test_version_1_exports_still_load(store):
    entry = job(store)
    data = json.loads(store.export_json())
    data["version"] = 1
    del data["state"]
    store.import_json(json.dumps(data), replace=True)
    assert store.list() == [entry]


def test_state_is_a_copy_and_survives_entry_changes(store, tmp_path):
    store.set_state("x", {"a": [1]})
    store.get_state("x")["a"].append(2)
    job(store)
    assert store.get_state("x") == {"a": [1]}
    assert MemoryStore.open(tmp_path / "me.kunstore", PASS).get_state("x") == {"a": [1]}
    with pytest.raises(StoreError):
        store.import_json(store.export_json())
