# reccy review

## Resolution record

All 34 findings from 12 December 2026 are resolved. The original findings
below refer to `f6c94ed`. Their file locations and proposed fixes describe
the starting point. Use this table for the implemented behavior.

| Item | Resolution and verification | Commit |
|---|---|---|
| 1 | Publish only artifacts from a fresh build directory. Release tests preserve old files in real and symlinked dist directories. | `19aeda3` |
| 2 | Revalidate a private manifest copy before writing. A mutated mapping fails before creating files. | `19aeda3` |
| 3 | Block restart after shutdown timeout until the existing server closes. The lifecycle test retries close. | `a631427` |
| 4 | Open POSIX members nonblocking. A deadline guards the FIFO regression. | `19aeda3` |
| 5 | Capture pins record session ownership. Recovery checks live writer claims and surviving records. A terminated writer test preserves active, salvaged and user pins. Legacy pins lacking ownership remain protected. | `c417ddd` |
| 6 | Hold a per-endpoint claim through listener shutdown. A competing start during bind cannot displace the first server. | `a631427` |
| 7 | **Policy retained.** A failed manual conversion leaves the disabled service off. The existing reload-failure test enforces this. README explains manual restart and restoring autostart. | `a631427` |
| 8 | **Protocol retained.** Startup confirms local send only. The event guide explains snapshot reconciliation after connection and periodically thereafter. | `a631427` |
| 9 | Hand off connected transports under the close lock. The late-connect test observes peer EOF. | `a631427` |
| 10 | Apply the 1 MiB IPC frame bound to replies and events. Tests cover oversized unterminated socket data and pipe frames. | `a631427` |
| 11 | Report accept errors and delay further attempts. A failing backend test checks throttling. | `a631427` |
| 12 | Release the write lock even after timer startup failure. The following write succeeds in the regression. | `a631427` |
| 13 | Coalesce adjacent gaps and copy reserved spans outside the producer lock. A thousand consecutive overflows yield a single gap. | `c417ddd` |
| 14 | Use a one-element deque and close on all worker exits. Tests cover None and a writer raising ValueError. | `ec6eb7b` |
| 15 | Use shared admission claims and short staging checks. A local import completes during a blocked read without overspending. Windows shared claims use LockFileEx. | `c417ddd` |
| 16 | Verify members sequentially and hash source bytes while copying. The test checks that each prior stream is closed. | `19aeda3` |
| 17 | Offline lookup can reuse an ordinary fresh response. Tests isolate credentials and reject Cache-Control-varying responses. | `30c573f` |
| 18 | Enforce decoded limits on fresh, revalidated and immutable cache hits. | `30c573f`, `e1a10d9` |
| 19 | Remove access records and only the HTTP mapping that still names a collected entry. The newer version survives the test. | `30c573f` |
| 20 | Compare nested JSON types explicitly. Codec tests distinguish integer, boolean and float. | `ec6eb7b` |
| 21 | Use UTF-8 for persisted settings, records, logs and documentation. Settings tests check accented and Japanese text in JSON and TOML. | `19aeda3` |
| 22 | Emit input aliases and validate parsed TOML before replacement. Tests cover nested aliases and an excluded required field. | `ec6eb7b` |
| 23 | Save the interpreter in the task definition and use it in PowerShell. Tests use a separate executable path containing spaces. | `a631427` |
| 24 | Publish running status after binding. A failed bind preserves an existing snapshot. | `a631427` |
| 25 | Explicit tag queries distinguish present, absent and failed lookups. Tests exercise all three for each command. | `19aeda3` |
| 26 | Resolve Pages from origin's push URL, claim the checkout through push and recheck clean sources. Tests cover forks, edits and overlapping builds. | `8589613` |
| 27 | Check Git ignore coverage and refuse dirty release setup before publication. A real temporary repository covers a parent ignore rule. | `8589613` |
| 28 | Require article headings for index exemptions and report page errors through the CLI. Verified the complete local site with Zensical below 0.1 after 0.1.5 omitted guides. | `8589613` |
| 29 | Use deque eviction and set membership while preserving candidate order. Existing seeded, zero-gap and maximum-gap tests pass. | `ec6eb7b` |
| 30 | Cache the byte total under the metadata claim and invalidate before object changes. Two store instances perform one scan for five admissions and recount after collection. | `c417ddd` |
| 31 | Share atomic JSON writes, HTTP request validation, fingerprint inputs, decoding and bounded transient reads. Both adapter suites pass. | `19aeda3`, `30c573f` |
| 32 | Use standard StrEnum and verify all ten enum families. Share process execution and retain public names used by showCo, streamO and recs. | `f9717fd` |
| 33 | Correct README shutdown, timeout, service return and manual startup instructions. | `a631427` |
| 34 | Remove rollout assignments, link sample tests, explain acquisition choices and document partial release recovery. | `19aeda3`, `a631427`, `c417ddd` |

Verification on macOS with CPython 3.13.12 covered 672 passing tests, Ruff,
ty, pyupgrade, whitespace checks and a local documentation build. The Windows
claim module also passed a Windows-targeted ty check. Native Windows and Linux
execution, real service registration, Pages publication and package releases
were outside the local verification run.

## Original findings

Locations are relative to `reccy/` unless they name a guide, test or repository file.

## Address first

### 1. Release cleanup can delete files outside the project

`release.py:114-117,211-219` empties `dist` even without `--publish`.
The child symlink check offers no protection when **dist itself** points to
another directory. The loop walks the target and removes its contents.
`test/test_release.py:28,75-81` mocks cleanup and checks only call order.
Build into a fresh output directory and publish only that build's artifacts.
Check both release modes with an unrelated file in a real and a linked dist.

### 2. A validated package can write outside staging

`runtime/asset_sets.py:36-55,125-140` validates member names at construction.
Freezing the model still allows mutation of `manifest.files`. Add a
`../outside` entry afterwards and supply a matching stream. The key sets
agree, the symlink check filters out ancestors outside the root, and the
exclusive create can write a new file there before verification fails.
Validate a private snapshot of the mapping at the write boundary and use
that same snapshot throughout. Assert that an invalid member creates no files.

### 3. Restart can lose the last handle to live RPC workers

`reccy.py:138-166,168-183` clears `_started` before server shutdown.
After a timeout the retained server is needed to retry cleanup, yet another
`start()` passes the guard, resets `_stopping` and overwrites that server.
An old handler can now access newly initialized resources. Reject restart
until teardown finishes. Extend `test/test_reccy_lifecycle.py:96-126` with
a restart attempt between the two closes and check that the original server
is still closed exactly once successfully.

### 4. A FIFO can hang asset verification indefinitely

`runtime/assets.py:1189-1193` opens the final POSIX component for blocking
read before checking its type. A FIFO without a writer never reaches
`fstat`. Include `O_NONBLOCK` on that open and retain the descriptor-based
regular-file check. Verify prompt rejection of a FIFO with no peer under a
bounded test deadline.

### 5. A stopped capture can leave permanent storage behind

`runtime/capture.py:719-748,765-793` pins each imported fragment before
recording an owning manifest or recovery record. Kill the writer after
`drain()`. The non-expiring pins keep the entries live, and
`runtime/assets.py:774-809` sees referenced objects, so neither recovery
nor collection reclaims them. The reverse gap exists if collection stops
between deleting records and releasing pins (`capture.py:375-380`).
Persist capture ownership as fragments arrive and reconcile interrupted
sessions under a writer claim. Verify recovery preserves active captures,
salvaged records and ordinary user pins.

### 6. A second Unix server can detach a live endpoint

`protocol/ipc.py:331-337,453-465` probes and unlinks by pathname. Server A
can bind and pause before listening. Server B sees a refused connection,
unlinks A's socket and binds its own. Both can finish startup with only B
reachable. A replacement between probe and unlink poses the same risk.
Serialize cooperating owners with a stable adjacent `ResourceClaim` held
for the listener lifetime. Pause A after bind and check B cannot displace it.

### 7. A failed manual service upgrade can leave the old service offline

`services/controller.py:55-68,312-385` runs Linux `disable --now` before
the protected install steps. If writing the new metadata then fails, restoring
the old files leaves the old unit stopped and disabled. Reuse the state
checks in `uninstall()` and include the first manager operation in rollback.
Exercise failure after disable for previously active and previously inactive units.

## Concurrency, liveness and resource use

### 8. Event subscription has no readiness boundary

`protocol/rpc.py:209-219,551-572` returns from client startup after sending
the subscription. A publication before the server installs the queue is lost.
Pause the server before registration and publish immediately after client
startup. If callers need readiness, acknowledge registration before returning
and coordinate the protocol change. Until then document the need to reconcile
against a snapshot.

### 9. Closing an event client while it connects can leak the connection

`protocol/rpc.py:189-205,244-254` lets `close()` set completion while
the connector is blocked. When the connector returns, startup stores the
connection and resets `closed`. Every later finish sees a terminal reason
and skips closing it. Transfer ownership under the close lock and dispose of
a late connection. Test with a gated connector and assert no reader starts.

### 10. Clients accept unbounded frames

`protocol/rpc.py:102,198` uses unlimited reads even for hello. In
`protocol/ipc.py:369-376,427-437` this permits an arbitrarily long line or
pipe frame. An event stream has no deadline after setup. Agree on reply and
event size limits, enforce them on both transports, and report a protocol
error on overflow. Include an unterminated line and an oversized pipe frame.

### 11. Persistent accept failures can spin a CPU

`protocol/ipc.py:339-348,405-411` turns every OS error into an empty poll.
`protocol/rpc.py:398-427` immediately retries. Exhausted descriptors can
therefore leave a server reporting that it runs while making no progress.
Separate expected timeout and shutdown from persistent failure. Surface the
failure and stop or delay the loop. Check the call count with a failing backend.

### 12. Failure to start a timer poisons the write lock

`protocol/ipc.py:517-537` joins the timer even when its thread failed to
start. Joining an unstarted thread raises before lock release. Further
writes time out and close the connection. Put lock release in an outer
finally and join only a started timer. Inject thread-start failure and
verify that the lock can immediately be acquired again.

### 13. Capture memory and callback delay grow beyond the byte queue

`runtime/capture.py:675-697,796-807` charges only accepted bytes.
With manual stop, gap mode and a full queue, every rejected fragment can
append another gap indefinitely. Draining also copies the entire queue
under the producer lock. Coalesce contiguous gaps of the same kind and
limit how much data one drain copies while holding the lock. Stress a
stalled consumer with tiny fragments and check gap totals and producer delay.

### 14. A failed snapshot writer can silently accept more work

`runtime/publication.py:28-60` records only OS and reccy errors. A writer
raising `ValueError` kills the thread with `closed=False` and a non-null
thread ID. Subsequent publishes queue values forever and close reports a
stopped worker. Mark the publisher terminal on every worker exit and define
which failures callers can inspect. Also distinguish an empty slot from a
valid `None` snapshot. Test both cases.

### 15. A single slow source stalls unrelated asset imports

`runtime/assets.py:454-469,922-933,945-954` holds the scope-wide admission
claim across reads of an arbitrary stream. A slow HTTPS body can prevent
even a tiny local import for longer than the five-second claim timeout.
Reproduce with a paused reader and a second independent import. Separate
active-writer protection from serialized capacity accounting if concurrent
ingest is required. Recovery must still skip live staging files.

### 16. Package verification can exhaust file descriptors

`runtime/asset_sets.py:80-91,106-114,146-150` uses simultaneous preparation
just to verify files. It retains every handle and hashes every member twice
there, after an earlier hash during writing. Verify each member in its own
`open_verified_file` context and aggregate failures as needed. Check a package
with more members than the descriptor budget. Keep simultaneous preparation
for consumers that actually use all streams together.

## Incorrect results and persistence

### 17. Offline HTTP lookup misses the fresh entry it needs

`runtime/http_current.py:66-93,153-158` includes the entire Cache-Control
header in the request fingerprint. Fetch a fresh response normally, then
request it with `only-if-cached`. The new key has no record and this mode
can never populate it. `test/test_http_current.py:337-346` covers only a
cold miss. Separate lookup policy from representation selection while
respecting Vary and credential isolation. Check a warm hit without network I/O.

### 18. Cache hits bypass a smaller decoded byte budget

`runtime/http_current.py:153-154,189-211,244-251` checks decoded length on
download but returns a fresh or revalidated entry without the same check.
Warm the cache with 1 MiB, then open it with a 1 KiB decoded limit. Check
the stored length before handing out either cached result, as
`runtime/value_assets.py:73-74` already does for generated values.

### 19. Collection leaves per-entry metadata behind

`runtime/assets.py:680-689,848-855,1096-1103` writes an access record after
consumption but never removes it with the entry. HTTP records for collected
entries also remain in every future freshness scan. Repeated import, read
and collect cycles accumulate files even when object usage returns to zero.
Remove matching access records and prune stale HTTP mappings under the
metadata claim. Preserve deterministic value history, which has a different
lifetime. Verify that a newer mapping survives collection of its predecessor.

### 20. Dictionary deltas can change JSON types

`protocol/jsonl.py:39-48` compares with ordinary Python equality. For the
same key, changing a field from 1 to true emits no change, so decoding
returns the integer again. Nested lists and dictionaries have the same
problem. Compare JSON values with type awareness and assert reconstructed
types explicitly. Ordinary equality in a round-trip test misses this bug.

### 21. Settings and generated files depend on the machine's text encoding

`configuration/settings.py:23-28,69-84` writes locale-encoded text but
reads TOML as UTF-8. On a CP1252 default, a name containing é can save
successfully and fail to load. `documentation.py:88-98` also emits non-ASCII
metadata through a locale stream, and `documentation_pages.py:31` reads
generated HTML that way. Use UTF-8 at these format boundaries. Check
accented text and the actual project description on Windows without UTF-8 mode.

### 22. Sample output can fail validation despite a successful build

`configuration/sample_config.py:33-52,93-108` validates canonical names,
then emits serialization aliases. A required field accepting `host` but
serializing as `hostname` produces a file the model rejects. An excluded
required field disappears entirely. Use accepted input names and validate
the parsed TOML before replacing the destination. Extend the round trip in
`test/test_sample_config.py:88-112` with a nested alias and an excluded field.

### 23. Windows registration discards the selected interpreter

`services/renderers.py:101-111,116-131` drops argument zero, including any
explicit `DaemonMetadata.executable`. `services/controller.py:526-534`
substitutes the registering interpreter. Reinstall or rollback can run a
different environment from the one recorded. Carry the selected executable
into the task action and test with two distinct paths containing spaces.

### 24. Startup can persist a false running status

`reccy.py:144-166,231-237` saves running status before the RPC endpoints
bind. A bind failure clears the in-memory flag but leaves the on-disk
snapshot running. A second instance can even overwrite a live instance's
status. Publish readiness after acquiring endpoints and check that failed
startup preserves any pre-existing status file.

### 25. Tag checks conflate lookup failure with absence

`release.py:62-67,328-330` names a successful exit `command_fails`.
The callers reject existing tags correctly, but a failed remote lookup
also looks like a missing tag. Distinguish a match, Git's no-match result
and a failed query. Keep diagnostics and stop before bumping on error.
Test all three results instead of replacing the predicate with a constant.

### 26. Documentation publishing can mislabel a build

`documentation.py:129-155,170-215` gets the Pages repository from gh's
current selection and pushes to origin. In a fork these can differ. It
also records HEAD before building into a shared output directory. A checkout
edit or concurrent local build can change what gets pushed under that ID,
making the next clean publish skip it. Resolve one repository from origin,
serialize builds through publication and recheck source state before stamping
the commit. Exercise an upstream default and an edit during the build.

### 27. Documentation setup can break an otherwise clean release

`documentation.py:152,248-263` checks for one literal ignore line.
This checkout already ignores `.cache` (`.gitignore:45`), yet setup appends
another rule. The release then publishes dirty docs and later rejects the
dirty tree (`release.py:30-38,337-344`). Check effective ignore coverage
and report required setup changes before publishing from a release.
Cover an existing parent rule and a genuinely missing rule.

### 28. A missing article can pass the page checker

`documentation_pages.py:62-66,82-102` counts links anywhere on a page.
At the root, a sidebar link to any other page lets an entirely absent
article pass. Require an article and a heading for the index exemption.
Preserve the valid navigation-only child link in
`test/test_documentation_pages.py:106-122`. Translate expected check failures
to `ReccyError` at the build boundary so `cli.py:55-67` prints the broken
link or page without an uncaught ValueError traceback.

## Simplification and performance

### 29. Random selection repeatedly scans two lists

`randomizer.py:27-41` builds candidates with a linear membership test in
recent history for every possible draw. The default half-range history can
make one draw quadratic in n. Keep a deque and a membership set for recent
values. Preserve candidate ordering for seeded sequences and compare across
cycle boundaries with intervals zero and n minus one.

### 30. Asset admission rescans the whole object tree

`runtime/assets.py:875-886` stats all stored objects for every distinct
admission with capacity enabled, while holding the metadata lock. Draining
N distinct fragments one by one can require quadratic filesystem work.
Measure stat calls for a batch. Consider one usage scan per locked batch
with incremental accounting inside it. Avoid a process-local total that
other writers can invalidate.

### 31. Consolidate duplicated storage and HTTP operations

`runtime/assets.py` (1,219 lines) and `runtime/capture.py` (863 lines)
both handle records, retention and I/O. Start with their near-identical
JSON record writers at lines 1149 and 610, plus `http_current.py:305-309`
and `value_assets.py:162-166`. Keep ownership and retention decisions local.
The existing `runtime/files.py` atomic writer is already used by showCo,
streamO and tuney. Build on that shared operation.

`runtime/http_assets.py:57-63,73-83,101-113` and
`runtime/http_current.py:58-78,216-228` duplicate request validation,
fingerprint inputs and bounded decoding. Share those steps while keeping
immutable identity checks and current-response policy distinct.

### 32. Reduce overlapping names and redundant dependencies

`runtime/process.py:83-96` and `runtime/subprocess.py:12-32` both run
captured commands. The latter shadows a familiar standard-library module
name and adds defaults. Keep the error reporting used by streamO's scripts
and check external callers before consolidating the wrappers. Likewise
`protocol/jsonl.py` handles dictionary deltas without line framing.
Use “dictionary delta” in navigation and examples. recs imports
`Decompress` in `recs/recording/files.py:11`, so a rename needs coordination.

`pyproject.toml:6-15` requires Python 3.12 and also installs strenum.
The service, capture and asset models use that package while IPC and retry
already use `enum.StrEnum`. Compare serialized values and formatting before
standardizing on the library supplied by Python.

## User guides

### 33. Correct the lifecycle instructions

`README.md:60,252` calls the removed `ProtocolClient.shutdown()`.
Use `request_shutdown()` after hello, as in `doc/porting.md:69-75`.
At lines 82-96 explain the shutdown-timeout exception and retry from
`doc/porting.md:52-59`. Service commands return None. Only a status query
returns a running field. Linux manual installation intentionally skips startup.

### 34. Replace obsolete project plans with user decisions

`doc/shared-features.md:75-103,118-123` calls remote acquisition and HTTP
freshness future work despite shipping both. Point readers to
`import_remote_git_file` for a host-approved, quota-limited repository and
contrast opening an expected digest with asking for the current URL.
Keep the recovery order at lines 197-200. Move the consumer migration
checklist and implementation history out of the usage path.

`doc/testing-cli-help.md:98-108` ends with internal test details and a
rollout assignment for tuney. End with how to review a changed baseline.
Link `sample-config-test.md` from `doc/index.md:6-9`. In
`doc/releasing.md:10-35` replace script ancestry with a warning about
existing dist contents and explain what to check if GitHub succeeded but
PyPI failed. Rerunning the whole release would bump the version again.

## Review limits

The Windows handle and native rename paths in `runtime/_windows_asset.py`
and `runtime/asset_sets.py` showed no definite dangling pointer, use after
free or out-of-bounds access in this review. No circular lock wait was
established. The blocking, retention and ownership failures above have
specific paths through the code. Native execution and scheduling stress
would be needed to assess other platform-dependent failures.
