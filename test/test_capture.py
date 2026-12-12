import multiprocessing
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from reccy.runtime import assets, capture
from reccy.services.models import Platform


@pytest.mark.parametrize(
    'enum_type',
    [
        assets.AssetCategory,
        assets.SourceKind,
        assets.MediaKind,
        assets.RetentionSince,
        assets.RecoveryKind,
        capture.CaptureTermination,
        capture.CaptureOverflowPolicy,
        capture.CaptureGapReason,
        capture.CaptureRecordKind,
        Platform,
    ],
)
def test_serialized_enum_names_are_preserved(enum_type: type[StrEnum]) -> None:
    for member in enum_type:
        assert member.value == member.name == f'{member}'


def capture_store(tmp_path: Path) -> capture.CaptureStore:
    return capture.CaptureStore(
        assets.AssetStore(tmp_path / 'cache', credential_scope='public')
    )


def capture_spec(**changes: object) -> capture.CaptureSpec:
    values: dict[str, object] = {
        'source_key': assets.source_fingerprint({'test': 'microphone'}, {}, None, {}),
        'source_kind': assets.SourceKind.callback,
        'maximum_bytes': 32,
        'maximum_queue_bytes': 8,
        'frame_limit': 4,
        'adapter_version': 'callback-v1',
        'encoder_version': 'bytes-v1',
    }
    values.update(changes)
    return capture.CaptureSpec.model_validate(values)


def test_callback_copies_borrowed_memory_before_it_is_reused(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    borrowed = bytearray(b'abcd')
    assert session.queue_fragment(borrowed, frame_count=4)
    borrowed[:] = b'xxxx'
    manifest = session.finish(capture.CaptureTermination.bound)
    with store.assets.open_entry(manifest.fragments[0].entry_id) as file:
        assert file.read() == b'abcd'
    with pytest.raises(capture.CaptureStateError, match='no longer accepting'):
        session.queue_fragment(b'late', frame_count=4)


def test_fragment_wrapping_around_queue_preserves_byte_order(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec(maximum_queue_bytes=5, frame_limit=8))
    assert session.queue_fragment(b'abcd', frame_count=4)
    session.drain()
    assert session.queue_fragment(b'efgh', frame_count=4)
    manifest = session.finish(capture.CaptureTermination.bound)
    with store.assets.open_entry(manifest.fragments[1].entry_id) as file:
        assert file.read() == b'efgh'


def test_queue_overflow_records_an_explicit_gap(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(
        capture_spec(
            frame_limit=None,
            manual_stop=True,
            maximum_queue_bytes=4,
            overflow='gap',
        )
    )
    assert session.queue_fragment(b'abcd', frame_count=4)
    for _ in range(1000):
        assert not session.queue_fragment(b'ef', frame_count=2)
    manifest = session.finish(capture.CaptureTermination.clean_stop)
    assert manifest.observed_frames == 2004
    assert manifest.gaps == [
        capture.CaptureGap(
            native_start=4,
            frame_count=2000,
            reason=capture.CaptureGapReason.queue_overflow,
        )
    ]


def hold_capture(root: Path, channel: Connection) -> None:
    session = capture_store(root).start(capture_spec())
    session.queue_fragment(b'data', frame_count=4)
    channel.send(session.drain()[0].id)
    channel.recv()


def test_recovery_releases_only_abandoned_capture_pins(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'live', frame_count=4)
    live = session.drain()[0]
    saved = store.assets.import_bytes(
        b'saved',
        source_key=capture_spec().source_key,
        category=assets.AssetCategory.acquired,
        source_kind=assets.SourceKind.local_file,
        pin=True,
    )
    context = multiprocessing.get_context('spawn')
    local, remote = context.Pipe()
    writer = context.Process(target=hold_capture, args=(tmp_path, remote))
    with local, remote:
        writer.start()
        try:
            assert local.poll(10)
            orphan = local.recv()
            assert store.assets.plan_recovery() == []
        finally:
            writer.terminate()
            writer.join(5)
        assert not writer.is_alive()
    assert {i.kind for i in store.assets.recover()} == {
        assets.RecoveryKind.capture_writer,
        assets.RecoveryKind.abandoned_capture_pin,
    }
    assert store.assets.collect([]) == [orphan]
    assert store.assets.entry(saved.id) == saved
    manifest = session.salvage('interrupted')
    assert manifest.fragments[0].entry_id == live.id
    assert store.assets.recover() == []
    assert store.assets.collect([]) == []


def test_queue_overflow_can_fail_instead_of_dropping(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(
        capture_spec(
            frame_limit=None,
            manual_stop=True,
            maximum_queue_bytes=4,
        )
    )
    session.queue_fragment(b'abcd', frame_count=4)
    with pytest.raises(capture.CaptureQueueOverflow):
        session.queue_fragment(b'ef', frame_count=2)
    recovery = session.abort('queue overflow')
    assert recovery.reason == 'queue overflow'
    assert store.recovery(session.id) == recovery
    with pytest.raises(capture.CaptureError):
        store.capture(session.id)


def test_abort_and_explicit_salvage_have_distinct_results(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    aborted = store.start(capture_spec())
    aborted.queue_fragment(b'abcd', frame_count=4)
    recovery = aborted.abort('provider failed')
    assert recovery.fragments
    with pytest.raises(capture.CaptureError):
        store.capture(aborted.id)

    salvaged = store.start(capture_spec())
    salvaged.queue_fragment(b'abcd', frame_count=4)
    manifest = salvaged.salvage('provider failed')
    assert manifest.termination is capture.CaptureTermination.salvaged_failure
    assert store.capture(salvaged.id) == manifest


def test_aborted_capture_fragments_survive_store_reopen(tmp_path: Path) -> None:
    root = tmp_path / 'cache'
    store = capture.CaptureStore(assets.AssetStore(root, credential_scope='public'))
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    recovery = session.abort('provider failed')

    reopened = capture.CaptureStore(assets.AssetStore(root, credential_scope='public'))
    assert reopened.assets.collect([], pressure=True) == []
    assert reopened.recovery(session.id) == recovery
    with reopened.assets.open_entry(recovery.fragments[0].entry_id) as file:
        assert file.read() == b'abcd'


def test_recovery_evidence_expires_and_releases_fragment_pins(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    recovery = session.abort('provider failed')
    rule = capture.CaptureRetentionRule(
        name='one day', retain=assets.RetentionDuration(days=1, since='created')
    )
    assert store.plan_collection([rule]) == []
    later = datetime.now(UTC) + timedelta(days=2)
    planned = store.plan_collection([rule], now=later)
    assert [(d.kind, d.capture_id) for d in planned] == [
        (capture.CaptureRecordKind.recovery, recovery.id)
    ]
    assert store.collect([rule], now=later) == planned
    with pytest.raises(capture.CaptureError, match='Unknown capture record'):
        store.recovery(recovery.id)
    assert store.assets.collect([]) == [recovery.fragments[0].entry_id]


def test_recovery_expiry_preserves_shared_salvaged_fragments(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    manifest = session.salvage('provider failed')
    rules = [
        capture.CaptureRetentionRule(
            name='keep captures',
            kinds=[capture.CaptureRecordKind.capture],
            retain='forever',
        )
    ]
    assert [(d.kind, d.capture_id) for d in store.collect(rules)] == [
        (capture.CaptureRecordKind.recovery, manifest.id)
    ]
    assert store.assets.collect([]) == []
    with store.assets.open_entry(manifest.fragments[0].entry_id) as file:
        assert file.read() == b'abcd'
    assert len(store.collect([])) == 1
    assert store.assets.collect([]) == [manifest.fragments[0].entry_id]


def test_capture_roots_and_reader_lease_block_collection(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    manifest = session.finish(capture.CaptureTermination.bound)
    store.set_reference('rehearsal/current', manifest.id)
    assert store.collect([]) == []
    pin_id = store.pin_reference('rehearsal/current')
    store.remove_reference('rehearsal/current')
    assert store.collect([]) == []
    store.remove_pin(pin_id)
    with store.open_record(capture.CaptureRecordKind.capture, manifest.id) as selected:
        assert selected == manifest
        assert store.collect([]) == []
        with pytest.raises(assets.AssetRecoveryBusy, match='active asset'):
            store.assets.recover()
    assert [d.capture_id for d in store.collect([])] == [manifest.id]


def test_pressure_overrides_retention_but_not_protection(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    manifest = session.finish(capture.CaptureTermination.bound)
    rule = capture.CaptureRetentionRule(
        name='recent', retain=assets.RetentionDuration(days=1, since='created')
    )
    assert store.collect([rule]) == []
    assert [d.capture_id for d in store.plan_collection([rule], pressure=True)] == [
        manifest.id
    ]
    protected = capture.CaptureRetentionRule(name='protected', protect='forever')
    assert store.collect([rule, protected], pressure=True) == []


def test_collection_rechecks_new_roots_before_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    manifest = session.finish(capture.CaptureTermination.bound)
    plan = store.plan_collection

    def root_after_plan(
        rules: list[capture.CaptureRetentionRule], **kwargs: object
    ) -> list[capture.CaptureRetentionDecision]:
        decisions = plan(rules, **kwargs)
        store.set_reference('current', manifest.id)
        return decisions

    monkeypatch.setattr(store, 'plan_collection', root_after_plan)
    assert store.collect([]) == []
    assert store.capture(manifest.id) == manifest


def test_newest_retention_keeps_latest_capture_per_source(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    manifests: list[capture.CaptureManifest] = []
    for payload in (b'1111', b'2222'):
        session = store.start(capture_spec())
        session.queue_fragment(payload, frame_count=4)
        manifests.append(session.finish(capture.CaptureTermination.bound))
    rule = capture.CaptureRetentionRule(
        name='latest',
        kinds=[capture.CaptureRecordKind.capture],
        newest=assets.RetentionNewest(count=1),
    )
    assert [d.capture_id for d in store.collect([rule])] == [manifests[0].id]
    assert store.capture(manifests[1].id) == manifests[1]


def test_reference_movement_does_not_retarget_an_existing_pin(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    first_session = store.start(capture_spec())
    first_session.queue_fragment(b'1111', frame_count=4)
    first = first_session.finish(capture.CaptureTermination.bound)
    second_session = store.start(capture_spec())
    second_session.queue_fragment(b'2222', frame_count=4)
    second = second_session.finish(capture.CaptureTermination.bound)

    store.set_reference('rehearsal/intro', first.id)
    pin_id = store.pin_reference('rehearsal/intro')
    store.set_reference('rehearsal/intro', second.id)
    assert store.referenced('rehearsal/intro') == second
    assert store.pinned(pin_id) == first
    store.remove_pin(pin_id)
    with pytest.raises(capture.CaptureError, match='Unknown capture record'):
        store.pinned(pin_id)
    assert store.referenced('rehearsal/intro') == second


@pytest.mark.parametrize('name', ['rehearsal//intro', 'rehearsal/./intro', 'intro/'])
def test_capture_references_reject_ambiguous_paths(tmp_path: Path, name: str) -> None:
    store = capture_store(tmp_path)
    with pytest.raises(ValueError, match='safe relative paths'):
        store.set_reference(name, '0' * 32)


def test_capture_requires_a_bound_and_budget(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='requires one'):
        capture_spec(frame_limit=None)
    session = capture_store(tmp_path).start(
        capture_spec(maximum_bytes=3, maximum_queue_bytes=3)
    )
    with pytest.raises(capture.CaptureCapacityError):
        session.queue_fragment(b'abcd', frame_count=4)


def test_failed_drain_keeps_fragments_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = capture_store(tmp_path)
    session = store.start(
        capture_spec(
            frame_limit=None,
            manual_stop=True,
            maximum_bytes=6,
            maximum_queue_bytes=4,
        )
    )
    session.queue_fragment(b'abcd', frame_count=4)
    import_bytes = store.assets.import_bytes
    failed = False

    def fail_once(contents: bytes, **kwargs: object) -> assets.AssetEntry:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError('disk unavailable')
        return import_bytes(contents, **kwargs)

    monkeypatch.setattr(store.assets, 'import_bytes', fail_once)
    with pytest.raises(OSError, match='disk unavailable'):
        session.drain()
    with pytest.raises(capture.CaptureCapacityError):
        session.queue_fragment(b'efg', frame_count=3)
    assert session.queue_fragment(b'ef', frame_count=2)
    manifest = session.finish(capture.CaptureTermination.clean_stop)
    assert manifest.observed_frames == 6
    assert manifest.stored_bytes == 6
    for fragment, expected in zip(manifest.fragments, [b'abcd', b'ef'], strict=True):
        with store.assets.open_entry(fragment.entry_id) as file:
            assert file.read() == expected


def test_failed_pin_write_keeps_capture_fragment_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    write_new = store.assets._write_new_model
    failed = False

    def fail_pin_once(path: Path, value: object) -> None:
        nonlocal failed
        if path.parent.name == 'pins' and not failed:
            failed = True
            raise OSError('pin write failed')
        write_new(path, value)

    monkeypatch.setattr(store.assets, '_write_new_model', fail_pin_once)
    with pytest.raises(OSError, match='pin write failed'):
        session.drain()
    assert list((store.root / 'entries').glob('*.json')) == []

    manifest = session.finish(capture.CaptureTermination.bound)
    fragment = manifest.fragments[0]
    assert fragment.pin_id == fragment.entry_id
    assert store.assets.collect([], pressure=True) == []
    with store.assets.open_entry(fragment.entry_id) as file:
        assert file.read() == b'abcd'


def test_concurrent_finalization_publishes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = capture_store(tmp_path)
    session = store.start(capture_spec())
    session.queue_fragment(b'abcd', frame_count=4)
    publishing = threading.Event()
    release = threading.Event()
    publish = store._publish

    def hold_publish(manifest: capture.CaptureManifest) -> None:
        publishing.set()
        assert release.wait(2)
        publish(manifest)

    monkeypatch.setattr(store, '_publish', hold_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        completed = pool.submit(session.finish, capture.CaptureTermination.bound)
        assert publishing.wait(2)
        competing = pool.submit(session.abort, 'interrupted')
        release.set()
        manifest = completed.result(timeout=2)
        with pytest.raises(capture.CaptureStateError, match='already closed'):
            competing.result(timeout=2)
    assert store.capture(session.id) == manifest
    with pytest.raises(capture.CaptureError):
        store.recovery(session.id)


def test_duration_bound_can_finish_without_another_fragment(tmp_path: Path) -> None:
    now = 0.0
    store = capture_store(tmp_path)
    session = store.start(
        capture_spec(frame_limit=None, duration_limit=1), clock=lambda: now
    )
    session.queue_fragment(b'abcd', frame_count=4)
    now = 1.0
    assert session.finish(capture.CaptureTermination.bound).observed_frames == 4


def test_rejected_fragments_do_not_advance_capture_timeline(tmp_path: Path) -> None:
    store = capture_store(tmp_path)
    session = store.start(
        capture_spec(frame_limit=None, manual_stop=True, maximum_queue_bytes=4)
    )
    with pytest.raises(ValueError, match='contain bytes'):
        session.queue_fragment(b'', frame_count=1)
    session.queue_fragment(b'abcd', frame_count=4)
    with pytest.raises(capture.CaptureQueueOverflow):
        session.queue_fragment(b'ef', frame_count=2)
    recovery = session.abort('queue full')
    assert recovery.observed_frames == 4
    assert recovery.gaps == []
