# Keep a copy of a file

This example saves a snapshot of `readings.csv` from the current directory.
Choose a private store directory and a separate scope for each account.
Keep credentials out of source descriptions.

```python
from pathlib import Path
from reccy.runtime import assets

store = assets.AssetStore(Path(".cache/weather"), credential_scope="public")
name = "readings.csv"
entry = store.import_file(
    Path.cwd(), name, maximum_bytes=1_000_000,
    source_key=assets.source_fingerprint({"file": name}, {}, None, {}),
    source_kind=assets.SourceKind.local_file,
    pin=True,
)
with store.open_entry(entry.id) as file:
    print(file.readline())
```

Keep `entry.id` to reopen the snapshot even if the original file changes.

## Reclaim space

When you no longer need this copy, call `store.remove_pin(entry.id)`.
Review `store.plan_collection([])` before calling `store.collect([])`.
With no retention rules, collection can remove **every** unpinned entry
without a reference or active reader.

After interrupted captures, review `store.plan_recovery()`, then call
`store.recover()` before planning collection.
