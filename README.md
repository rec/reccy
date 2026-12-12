# 🟥 `reccy`: Shared local app utilities for recs, showco, tuney, and lyte 🟥

Shared Python utilities for local command-line apps that need daemon control,
Tyro-based configuration, subprocess launching, and reusable Pydantic validators.

The initial consumers are expected to be `recs`, `showco`, `tuney`, and `lyte`.

## Included modules

- `reccy.checks` groups observations into failures and warnings for an operation.
- `reccy.protocol`: IPC transports, RPC clients and servers, and JSONL stream
  compression.
- `reccy.services`: per-user service definitions, rendering, paths, lifecycle
  control, and runner support for Linux `systemd --user`, macOS `launchd`, and
  Windows scheduled tasks.
- `reccy.configuration`: Tyro helpers, settings persistence, unit-aware Pydantic
  numeric types, and reusable value validators.
- `reccy.runtime`: logging and child-process utilities.
- `reccy.reccy`: shared application lifecycle, status, settings, RPC, and
  service integration.
- `reccy.cli`: first-token command routing and user-facing exception handling.
- `reccy.device`: audio/MIDI candidate-name specifications and device-key helpers.

The previous flat module paths have been removed. Reccy code and consumers use
the grouped module paths.

Application-specific recording, show control, audio, MIDI, lighting, web UI, and
IPC payloads stay in the consuming projects.

See the [user guides](doc/index.md) for settings, application status,
file storage, testing and publishing.

## Checks

Use the same observation for operations with different requirements.

```python
from reccy.checks import Outcome, Report, Result

key = 'streamo.forwarding.unmuted'
mute = Result(key=key, outcome=Outcome.failed, detail='Recs input is muted')
inspection = Report(results=[mute], required=[])
recovery = Report(results=[mute], required=[key])

assert inspection.ok and inspection.warnings == [mute]
assert not recovery.ok and recovery.failures == [mute]
```

Choose required keys before collecting results. Only `passed` satisfies a
required check. Use `failed` for contrary evidence, `unknown` for inconclusive
evidence and `skipped` for a check deliberately left undone. A missing required
key produces an `unknown` result. Omit irrelevant checks from both lists.

## Documentation

`uv run reccy docs` builds the Markdown guides and generated Python API reference
and pushes them to GitHub Pages, initializing missing documentation files and Pages
settings automatically. Use `uv run reccy docs --build-only` to build locally.
See the [documentation guide](doc/documentation.md) for the shared API and layout.

`uv run reccy release [patch|minor|major]` publishes documentation first, then
verifies and releases the project. See the [release guide](doc/releasing.md).
Installing reccy as a dependency also installs this CLI in the consumer's Python
environment.

## Tests

`uv run pytest` runs the unit-test suite with three work-stealing workers. Use
`uv run pytest -n 0` for single-process debugging, including interactive output
with `uv run pytest -n 0 -s`. Use `-n N` to choose a different worker count.

## IPC endpoints and lifecycle

IPC accepts filesystem socket paths as either `Path` or `str`. Local Windows
named-pipe addresses, such as `\\.\pipe\app`, select the pipe transport regardless
of the Python argument type. Serialized service metadata endpoints can therefore
be passed directly to an RPC client.

`ProtocolClient` and `EventClient` are single-use after connecting; create a new
client to reconnect. Both expose `close()` to release their local connection.
After hello, `ProtocolClient.request_shutdown()` asks the peer to stop. Application
messages are accepted only after hello, and event subscription startup has a
one-second deadline. RPC requests are limited to 64 KiB, replies and events to
1 MiB per frame. Set RPC request deadlines using
`rpc.Client(endpoint, timeout=...).call(...)`.

RPC server shutdown disconnects accepted clients, including incomplete handshakes.
Application handlers already executing may finish; shutdown does not forcibly
interrupt them.

RPC handlers return raw strings or dictionaries for success, and `ipc.Error`
for failure. The top-level dictionary discriminator `type="error"` is reserved
for protocol errors and must not be used in successful results. Errors require
a string `message`, stable `code`, and `outcome` (`not_started` or `unknown`).
Clients raise `rpc.RemoteError`, carrying the wire model in `.error`. Transport
failures raise `rpc.TransportError`; deadlines raise `rpc.RequestTimeout`, both
carrying `.outcome`. Unknown means effects may have occurred, not that they did.
Do not automatically retry mutations. Server-side `rpc.error_response` maps
expected failures and logs unexpected defects with a correlation identifier.
RPC version 2 requires coordinated server/client upgrades. The default client
budget is 31 seconds including connection setup; the server handler budget is
30 seconds. Applications can impose shorter operation-specific deadlines.

`Reccy.start()` rejects an already-started application. `close()` is idempotent.
RPC cleanup and `on_closed()` run even if startup, shutdown hooks, or status
publication fail. Release application-owned resources in `on_closed()` and allow
for partial startup there. If RPC shutdown times out, `on_closed()` is deferred.
Let handlers finish and retry `close()` before calling `start()` again.

Set `status_model` to a `ReccyStatus` subclass to enable status persistence. The
default snapshot constructs that model, and the service controller reads the same
model. Override `status_snapshot()` when additional required fields need values.
Status retains the latest 1,000 errors. Every error is also logged; older log
history is subject to the configured log retention policy.

Service commands return None on completion. Call `status()` to check the
manager's current running state. Installation starts the service except
when you select Linux manual mode. Switching to manual mode disables
and stops the previous unit first. If installation then fails, check the
restored unit and rollback diagnostics. Run `systemctl --user daemon-reload`
and `systemctl --user start UNIT` to resume it. Use `enable --now UNIT`
instead of `start UNIT` only if you also want automatic startup back.

`logging.configure(path=..., service_name=...)` replaces root handlers and redirects
stdout/stderr to the rotating file. Repeating the same path reuses the stream.
Only one writer can hold a log path at a time; a second writer raises a resource
claim conflict. The adjacent `.lock` file persists so the claim remains stable
across process restarts. Without a path, existing handlers are preserved and
only the log level changes.

## Service installation contract

Installation requires a normal Python interpreter; frozen applications are
rejected before any files are written. Definitions use the configured executable or the installing interpreter
and run `reccy.services.runner`, which configures logging and runs the application
module with the recorded arguments. Reinstall after changing interpreters.

Metadata version 1 describes the installed module, arguments, platform and
endpoints. Clients may use its endpoints for discovery, but the runner does not
load this file or inject endpoints into the application. Applications own their
endpoint configuration and must agree with the installation metadata. Unsupported
metadata versions fail validation.

An explicit `home` controls generated file paths and the working directory. On
Windows it also overrides APPDATA/LOCALAPPDATA; those environment variables are
used only when home is omitted. These paths do not change the service-manager
account: installation still targets the current user.

## Settings persistence

`reccy.configuration.settings.save(path, model)` writes JSON for `.json` paths and
TOML for `.toml` paths, using atomic replacement. `read(path)` returns decoded data;
`load(path, Model)` validates it as a Pydantic model. `load()` and `save()` wrap
errors in `ReccyError` with the source path and original exception as the cause;
missing files are errors too. `read()` propagates its underlying errors directly.
These functions reject unsupported or missing suffixes. TOML writes reject values
such as `None` that TOML cannot represent.

The explicitly JSON-only `write_json_model()` helper retains support for arbitrary
suffixes, including internal `.owner` files.

`save()` and `write_json_model()` omit empty dictionary entries recursively by
default, including dictionaries emptied by that filtering. Empty dictionaries in
lists retain their positions. Both writers leave the input model unchanged;
pass `write_empty_dicts=True` to retain all empty dictionaries.

## Unit-aware configuration dumps

Authored quantities use Pint expressions, with exact rational magnitudes during
conversion. Prefixes, plurals, unit-only values, and arithmetic such as `1 ms / 3`
are supported. Angles, logarithmic gain, pitch intervals, information sizes,
beats, frames, and ticks have separate semantic dimensions. dB and musical cents
are authored coordinates, not implicit power or pitch ratios. Clock notation
such as `1:30` remains supported for seconds-valued configuration fields.

`runtime_dump()` emits normalized numbers; `authored_dump()` retains authored
unit strings. Both emit canonical field names, even when a model has aliases or
enables alias serialization. `revalidation_dump()` is the Python-mode authored
dump intended for rebuilding a model without losing provenance. Models using
validation aliases must also accept field names to revalidate these dumps.

These helpers support ordinary models, nested models, lists and dictionaries.
They reject `RootModel` and custom field/model or annotated serializers with
`TypeError`, including in nested values. Use Pydantic's own dump methods when
custom serialization is needed, without unit-provenance restoration.

`collect_unit_provenance()` returns JSON Pointer paths: `/nested/delay` and
`/history/0`, with `~` escaped as `~0` and `/` as `~1`. Dictionary keys must be
strings. The empty path identifies a quantity passed directly to the collector.

`named_choice_spec()` (formerly `prefix_spec`) parses exact choice names, not
prefixes. Formatting selects the first matching name in mapping order, so aliases
for the same value are deterministic and formatted values parse back successfully.

## Dictionary delta streams

`reccy.protocol.jsonl.Compress` and `Decompress` operate on dictionaries, not JSON
text or line framing. Non-key fields that are absent or `None` are equivalent in
full records: an initially null field is omitted; clearing a previously non-null
field emits `None`, which decompression retains. Exact dictionary reconstruction
is not promised. In an encoded delta, an absent field means unchanged.

Each codec keeps state per string key across calls. Consume batches in order and
create fresh codec instances for every independent stream. A fresh decoder cannot
reconstruct values omitted by a compressor continuing an earlier stream. Keys
are not evicted automatically, because that could corrupt later deltas; discard
the codec instance when its stream ends.

## Child-process output

`capture_stderr()` drains in chunks of at most 4,096 bytes, splitting oversized
lines. Its `OutputTail` retains at most 80 chunks of 4,096 characters. Callbacks
receive those chunks, not necessarily complete lines; invalid or split UTF-8 is
decoded with replacement. If a callback raises, capture stops calling it but
continues draining before reporting the exception through `threading.excepthook`.
After child exit, `tail.wait(timeout)` waits for capture completion and returns
whether it finished. A blocking callback can still delay capture.

Use `runtime.process` for managed child lifetimes, bounded output tails and
`run_silent()` (capture output, log it on failure, then re-raise).
`runtime.subprocess.run()` is the configurable standard-library wrapper;
`app_command()` chooses source versus frozen command arguments for ordinary
application launches, not service installation.

## Application lifecycle and extension points

`Reccy` is the application/daemon lifecycle base, not an event loop. A minimal
application can publish status without enabling RPC or service installation:

```python
from reccy.reccy import Reccy, ReccyStatus


class Application(Reccy):
    name = 'example'
    status_model = ReccyStatus


def main() -> None:
    application = Application()
    try:
        application.start()
        print(application.status_snapshot().model_dump())
    finally:
        application.close()
```

The caller owns the run loop and calls start/close serially. `on_started()` may
allocate application resources; `on_stopping()` runs before shutdown publication;
`on_closed()` releases resources even after partial startup. Cleanup must tolerate
missing resources. Override `status_snapshot()`, `rpc_command()` and mutable
attribute hooks only as needed. Set `rpc_enabled=True` to expose RPC, and provide
`service_spec` separately for service-manager integration.

RPC commands execute concurrently in worker threads. Applications must protect
their own shared state and coordinate shutdown with running handlers; closing the
server disconnects clients but does not stop executing handlers. Event callbacks
run on the event-reader thread, so they must not block that reader.

Controller `health` is the last saved status snapshot, not proof of current
health. Inspect its `updated_at` using an application-appropriate freshness limit;
the manager's `running` value is a separate observation.

## API naming and ownership notes

- `cli_help` performs a regression assertion and returns nothing. Its short name
  is retained for consumer tests. See the [CLI help guide](doc/testing-cli-help.md).
- `Jsonl`, `Compress` and `Decompress` retain their existing names for consumers;
  they encode dictionary deltas as described above, not JSONL text or compression
  of arbitrary data.
- `ServiceSpec.socket_file` is the generic control socket's relative path. Its
  existing `gui.sock` basename is retained to avoid changing endpoint discovery;
  it does not imply a GUI-only service.
- `run_main()` reports interruption on stderr and returns 130, distinct from
  successful completion.
- `linux_xdg_autostart()` only renders a desktop entry. Its caller owns writing
  and removing that file. `ServiceController` manages systemd on Linux, not XDG
  autostart entries.
- `AudioMidiDeviceSpec` stores candidate names. Consumers own matching and
  ambiguity handling. Audio device identity is defined by `dvice.device.device_key`.
- Control RPC has no request IDs or reply envelope; use raw results or
  `ipc.Error`. The unused `ipc.Reply` model has been removed.

### Replaceable snapshots

`settings.save(path, model, sync=False)` atomically replaces JSON/TOML snapshots
without fsync. The default remains `sync=True` for durable user settings.
`reccy.runtime.publication.LatestPublisher` moves optional publication off the
owner's work loop, keeping one pending snapshot. `close(timeout)` returns false
if its daemon writer is still blocked. A writer raising `OSError`, `ReccyError`
or `ValueError` stops publication and leaves the logged exception in `error`.
Other exceptions stop the worker and reach `threading.excepthook`. Use the
publisher for replaceable health or UI state, never durable events.
