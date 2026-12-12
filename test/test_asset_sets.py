import os
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import pytest

from reccy.runtime import asset_sets, assets


def test_preflight_aggregates_failures_and_releases_successes(tmp_path: Path) -> None:
    store = assets.AssetStore(tmp_path, credential_scope='test')
    entry = store.import_bytes(
        b'ok',
        source_key='v1:' + 'a' * 64,
        category=assets.AssetCategory.acquired,
        source_kind=assets.SourceKind.local_file,
    )
    missing = assets.ObjectIdentity(sha256='b' * 64, length=1)
    with pytest.raises(asset_sets.AssetPreparationError) as caught:
        with asset_sets.prepare_assets(
            {
                'ok': store.open_entry(entry.id),
                'missing-one': store.open_expected(missing),
                'missing-two': store.open_expected(missing),
            }
        ):
            pytest.fail('Partial preparation must not yield')
    assert [f.label for f in caught.value.failures] == ['missing-one', 'missing-two']
    assert store.collect([]) == [entry.id]


def test_preparation_and_path_hold_leases(tmp_path: Path) -> None:
    store = assets.AssetStore(tmp_path, credential_scope='test')
    entry = store.import_bytes(
        b'ok',
        source_key='v1:' + 'a' * 64,
        category=assets.AssetCategory.acquired,
        source_kind=assets.SourceKind.local_file,
    )
    with asset_sets.prepare_assets(
        {'sample': store.open_expected(entry.object)}
    ) as prepared:
        assert prepared.identities['sample'] == entry.object
        assert prepared.streams['sample'].read() == b'ok'
        assert store.collect([]) == []
    with store.verified_path(entry.id) as path:
        assert path.read_bytes() == b'ok'
        assert store.collect([]) == []
    assert store.collect([]) == [entry.id]


def test_preflight_interrupts_without_opening_later_requests() -> None:
    @contextmanager
    def interrupted() -> Iterator[BinaryIO]:
        raise KeyboardInterrupt
        yield BytesIO()  # pragma: no cover

    later = BytesIO(b'later')
    with pytest.raises(KeyboardInterrupt):
        with asset_sets.prepare_assets({'first': interrupted(), 'later': later}):
            pytest.fail('Interrupted preparation must not yield')
    assert not later.closed


@pytest.mark.parametrize(
    'names',
    [['../escape'], ['/absolute'], ['a//b'], ['a', 'a/b'], ['C:/drive'], ['a\\b']],
)
def test_manifest_rejects_unsafe_or_conflicting_paths(names: list[str]) -> None:
    identity = asset_sets.stream_identity(BytesIO(b'test'))
    with pytest.raises(ValueError):
        asset_sets.PackageManifest(files=dict.fromkeys(names, identity))


def test_mutated_manifest_cannot_write_outside_staging(tmp_path: Path) -> None:
    manifest = asset_sets.PackageManifest()
    stream = BytesIO(b'body')
    manifest.files['../escape'] = asset_sets.stream_identity(stream)
    with pytest.raises(ValueError, match='relative'):
        asset_sets.write_package(tmp_path / 'stage', {'../escape': stream}, manifest)
    assert not list(tmp_path.iterdir())


def test_package_checks_one_member_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = asset_sets.stream_identity(BytesIO(b'body'))
    manifest = asset_sets.PackageManifest(
        files=dict.fromkeys(['a', 'b', 'c'], identity)
    )
    opened: list[BinaryIO] = []

    @contextmanager
    def open_member(*args: object, **kwargs: object) -> Iterator[BinaryIO]:
        assert all(f.closed for f in opened)
        with BytesIO(b'body') as stream:
            opened.append(stream)
            yield stream

    monkeypatch.setattr(asset_sets, 'open_verified_file', open_member)
    asset_sets.verify_package(tmp_path, manifest)
    assert len(opened) == 3


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='POSIX FIFOs only')
def test_fifo_member_is_rejected_without_waiting_for_a_writer(tmp_path: Path) -> None:
    import signal

    def expired(signum: int, frame: object) -> None:
        pytest.fail('FIFO open blocked')

    os.mkfifo(tmp_path / 'fifo')
    identity = asset_sets.stream_identity(BytesIO())
    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(3)
    try:
        with pytest.raises(assets.AssetCacheError, match='regular file'):
            with assets.open_verified_file(
                tmp_path, 'fifo', identity, trusted_immutable=True
            ):
                pytest.fail('FIFO opened')
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_package_is_verified_and_existing_destination_preserved(tmp_path: Path) -> None:
    source = BytesIO(b'original')
    manifest = asset_sets.PackageManifest(
        files={'audio/take': asset_sets.stream_identity(source)}
    )
    target = tmp_path / 'package'
    asset_sets.export_package(target, {'audio/take': source}, manifest)
    asset_sets.verify_package(target, manifest)
    with pytest.raises(FileExistsError):
        asset_sets.export_package(target, {'audio/take': source}, manifest)
    assert (target / 'audio/take').read_bytes() == b'original'
    (target / 'audio/take').write_bytes(b'corrupt')
    with pytest.raises(asset_sets.AssetPreparationError):
        asset_sets.verify_package(target, manifest)


def test_changed_source_does_not_publish_package(tmp_path: Path) -> None:
    identity = asset_sets.stream_identity(BytesIO(b'expected'))
    with pytest.raises(assets.AssetIdentityMismatch):
        asset_sets.export_package(
            tmp_path / 'package',
            {'sample': BytesIO(b'changed')},
            asset_sets.PackageManifest(files={'sample': identity}),
        )
    assert not (tmp_path / 'package').exists()
    assert list(tmp_path.iterdir()) == []


def test_package_verification_rejects_symlink_member(tmp_path: Path) -> None:
    target = tmp_path / 'outside'
    target.write_bytes(b'ok')
    root = tmp_path / 'package'
    root.mkdir()
    (root / 'sample').symlink_to(target)
    manifest = asset_sets.PackageManifest(
        files={'sample': asset_sets.stream_identity(BytesIO(b'ok'))}
    )
    with pytest.raises(asset_sets.AssetPreparationError):
        asset_sets.verify_package(root, manifest)


def test_package_allows_host_selected_root_beneath_symlinked_parent(
    tmp_path: Path,
) -> None:
    real = tmp_path / 'real'
    real.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(real, target_is_directory=True)
    source = BytesIO(b'package')
    manifest = asset_sets.PackageManifest(
        files={'sample': asset_sets.stream_identity(source)}
    )
    asset_sets.export_package(alias / 'package', {'sample': source}, manifest)
    assert (real / 'package/sample').read_bytes() == b'package'


def test_package_checks_distinguish_missing_and_unreadable_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reccy.checks import Outcome

    identity = asset_sets.stream_identity(BytesIO(b'ok'))
    manifest = asset_sets.PackageManifest(
        files={k: identity for k in ['valid', 'changed', 'missing']}
    )
    (tmp_path / 'valid').write_bytes(b'ok')
    (tmp_path / 'changed').write_bytes(b'no')
    results = list(asset_sets.package_results(tmp_path, manifest))
    assert [r.outcome for r in results] == [
        Outcome.passed,
        Outcome.failed,
        Outcome.failed,
    ]
    assert results[1].detail == 'AssetCorruptionError'

    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError('unreadable')

    monkeypatch.setattr(asset_sets, 'open_verified_file', denied)
    assert all(
        r.outcome == Outcome.unknown
        for r in asset_sets.package_results(tmp_path, manifest)
    )
    with pytest.raises(asset_sets.AssetPreparationError) as caught:
        asset_sets.verify_package(tmp_path, manifest)
    assert [f.label for f in caught.value.failures] == list(manifest.files)
