# Memory store

Encrypted, local storage for memory entries. First working piece of the engine ([task 01](../tasks/01-memory-store.md)). Python 3.11+.

```bash
pip install -e ".[dev]"
pytest
```

```python
from kun_insan import Conflict, MemoryStore

store = MemoryStore.create("me.kunstore", passphrase="a long passphrase")  # later: MemoryStore.open(...)

fact = store.add("work", "PM on the search team",
                 source="conversation", origin="stated", stability="changing")

# Newer wins, the old version goes to history
store.update(fact["id"], "PM on the infra team", source="sync", origin="stated")

# Inferred never overrides stated: nothing changes, the auditor gets a Conflict
result = store.update(fact["id"], "Left the company", source="meeting", origin="inferred")
assert isinstance(result, Conflict)

store.due_for_review()          # changing facts to re-confirm at the next sync
backup = store.export_json()    # everything, readable
store.delete(fact["id"])        # gone, history included
```

## Good to know
- **The passphrase is the key.** It is never saved. If it's lost, the data can't be recovered.
- **Exports are not encrypted.** They're for the user to read or move their data. Never commit one.
- **Review:** a 7-day fact is due on day 7. Passing the same content to `update()` confirms it and restarts the clock.
- **Encryption:** AES-256-GCM, key from the passphrase with scrypt. The whole file is encrypted, block names included.
- **One process at a time.** There's no locking between processes yet.

## Not here yet
- Spotting ID numbers, card numbers or passwords in the text and refusing them.
- Checking the user's consent before saving a `sensitive` entry. The flag is stored; the check isn't built.
- Finding conflicts between two separate entries: that's the auditor ([task 03](../tasks/03-auditor.md)).
