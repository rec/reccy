import hashlib
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import Message
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import BinaryIO
from urllib.error import HTTPError, URLError
from urllib.request import Request

import pytest

from reccy.runtime import assets, http_assets, http_current


class Response(BytesIO):
    def __init__(self, body: bytes, headers: dict[str, str]) -> None:
        super().__init__(body)
        self.status = 200
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = value


class Opener:
    def __init__(self, responses: list[Response | HTTPError | URLError]) -> None:
        self.responses = responses
        self.requests: list[Request] = []

    def open(self, request: Request, timeout: float) -> Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, (HTTPError, URLError)):
            raise response
        return response


def _open(
    store: assets.AssetStore,
    *,
    headers: dict[str, str] | None = None,
    limit: int = 100,
) -> object:
    return http_current.open_current_https_asset(
        store,
        'https://example.test/private?token=secret',
        allow_url=lambda url: url.startswith('https://example.test/'),
        fingerprint_key=b'k' * 32,
        maximum_encoded_bytes=100,
        maximum_decoded_bytes=limit,
        timeout=1,
        headers=headers,
    )


def _not_modified(headers: dict[str, str]) -> HTTPError:
    message = Message()
    for key, value in headers.items():
        message[key] = value
    return HTTPError('https://example.test/', 304, 'Not Modified', message, BytesIO())


def test_current_https_reuses_fresh_verified_body_without_storing_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'first', {'Cache-Control': 'max-age=3600'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    for _ in range(2):
        with _open(store, headers={'Authorization': 'Bearer secret'}) as (
            identity,
            file,
        ):
            assert file.read() == b'first'
            assert identity.sha256 == hashlib.sha256(b'first').hexdigest()
    assert len(opener.requests) == 1
    metadata = next((store.root / 'state' / 'http').glob('*.json')).read_text()
    assert 'secret' not in metadata
    assert 'example.test' not in metadata


def test_stale_current_https_uses_validator_and_304_refreshes_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [
            Response(b'first', {'Cache-Control': 'max-age=0', 'ETag': '"one"'}),
            _not_modified({'Cache-Control': 'max-age=3600', 'ETag': '"one"'}),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    for _ in range(3):
        with _open(store) as (identity, file):
            assert file.read() == b'first'
            assert identity.length == 5
    assert len(opener.requests) == 2
    assert opener.requests[1].get_header('If-none-match') == '"one"'


def test_current_https_changed_body_gets_a_new_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [
            Response(b'first', {'Cache-Control': 'max-age=0', 'ETag': '"one"'}),
            Response(b'second', {'Cache-Control': 'max-age=3600'}),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with _open(store) as (first, file):
        assert file.read() == b'first'
    with _open(store) as (second, file):
        assert file.read() == b'second'
    assert first != second


def test_no_store_current_https_is_transient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'private', {'Cache-Control': 'no-store'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with _open(store) as (identity, file):
        assert identity.length == 7
        assert file.read() == b'private'
    assert list((store.root / 'entries').glob('*.json')) == []
    assert list((store.root / 'state' / 'http').glob('*.json')) == []


def test_current_https_does_not_reuse_stale_bytes_on_network_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [
            Response(b'first', {'Cache-Control': 'max-age=0'}),
            URLError('offline'),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with _open(store):
        pass
    with pytest.raises(assets.AssetCacheError, match='HTTPS acquisition failed'):
        with _open(store):
            pass


def test_current_https_keeps_request_variants_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [
            Response(
                b'english',
                {'Cache-Control': 'max-age=3600', 'Vary': 'Accept-Language'},
            ),
            Response(
                b'french',
                {'Cache-Control': 'max-age=3600', 'Vary': 'Accept-Language'},
            ),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    for language, expected in [
        ('en', b'english'),
        ('fr', b'french'),
        ('en', b'english'),
    ]:
        with _open(store, headers={'Accept-Language': language}) as (_, file):
            assert file.read() == expected
    assert len(opener.requests) == 2


def test_304_with_collected_body_fetches_an_unconditional_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')

    class CollectingOpener(Opener):
        def open(self, request: Request, timeout: float) -> Response:
            if len(self.requests) == 1:
                store.collect([])
            return super().open(request, timeout)

    opener = CollectingOpener(
        [
            Response(b'first', {'Cache-Control': 'max-age=0', 'ETag': '"one"'}),
            _not_modified({'ETag': '"one"'}),
            Response(b'second', {'Cache-Control': 'max-age=3600'}),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    with _open(store) as (_, file):
        assert file.read() == b'first'
    with _open(store) as (_, file):
        assert file.read() == b'second'
    assert opener.requests[1].get_header('If-none-match') == '"one"'
    assert opener.requests[2].get_header('If-none-match') is None


def test_collected_fresh_response_is_reacquired_before_reader_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [
            Response(b'first', {'Cache-Control': 'max-age=3600'}),
            Response(b'second', {'Cache-Control': 'max-age=3600'}),
        ]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    original_open = store.open_entry
    collected = False

    @contextmanager
    def collect_before_open(entry_id: str) -> Iterator[BinaryIO]:
        nonlocal collected
        if not collected:
            collected = True
            store.collect([])
        with original_open(entry_id) as file:
            yield file

    monkeypatch.setattr(store, 'open_entry', collect_before_open)

    with _open(store) as (identity, file):
        assert file.read() == b'second'
        assert identity.sha256 == hashlib.sha256(b'second').hexdigest()
    assert len(opener.requests) == 2


def test_incomplete_current_https_body_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'partial', {'Content-Length': '10'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with pytest.raises(assets.AssetCacheError, match='Incomplete HTTP body'):
        with _open(store):
            pass
    assert list((store.root / 'entries').glob('*.json')) == []


def test_concurrent_current_https_requests_share_one_acquisition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = Event()
    release = Event()

    class WaitingOpener(Opener):
        def open(self, request: Request, timeout: float) -> Response:
            entered.set()
            assert release.wait(5)
            return super().open(request, timeout)

    opener = WaitingOpener([Response(b'bytes', {'Cache-Control': 'max-age=3600'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')

    def read() -> bytes:
        with _open(store) as (_, file):
            return file.read()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(read)
        assert entered.wait(5)
        second = pool.submit(read)
        release.set()
        assert first.result() == b'bytes'
        assert second.result() == b'bytes'
    assert len(opener.requests) == 1


def test_http_record_cannot_reuse_another_source_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'first', {'Cache-Control': 'max-age=3600'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with _open(store):
        pass
    unrelated = store.import_bytes(
        b'unrelated',
        source_key=assets.source_fingerprint({'kind': 'unrelated'}, {}, None, {}),
        category=assets.AssetCategory.acquired,
        source_kind=assets.SourceKind.download,
    )
    record_path = next((store.root / 'state' / 'http').glob('*.json'))
    record = json.loads(record_path.read_text())
    record['entry_id'] = unrelated.id
    record_path.write_text(json.dumps(record))
    with pytest.raises(assets.AssetCorruptionError, match='another source request'):
        with _open(store):
            pass


def test_fresh_http_response_retains_entry_until_expiry_or_pressure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'body', {'Cache-Control': 'max-age=3600'})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with _open(store):
        pass
    entry_id = next((store.root / 'entries').glob('*.json')).stem
    rule = assets.RetentionRule(
        name='fresh downloads',
        match=assets.RetentionMatch(source_kind=[assets.SourceKind.download]),
        retain='while_fresh',
    )
    assert store.explain_retention(entry_id, [rule]).retained
    assert store.plan_collection([rule]) == []
    assert [d.entry_id for d in store.plan_collection([rule], pressure=True)] == [
        entry_id
    ]
    later = datetime.now(UTC) + timedelta(hours=2)
    assert [d.entry_id for d in store.plan_collection([rule], now=later)] == [entry_id]


def test_while_fresh_requires_download_only_retention() -> None:
    with pytest.raises(ValueError, match='download-only'):
        assets.RetentionRule(name='invalid', all=True, retain='while_fresh')
    with pytest.raises(ValueError, match='retain action'):
        assets.RetentionRule(
            name='invalid',
            match=assets.RetentionMatch(source_kind=[assets.SourceKind.download]),
            protect='while_fresh',
        )


def test_only_if_cached_never_opens_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener([Response(b'network', {})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path / 'cache', credential_scope='private')
    with pytest.raises(assets.AssetCacheMiss, match='No fresh cached response'):
        with _open(store, headers={'Cache-Control': 'only-if-cached'}):
            pass
    assert opener.requests == []


@pytest.mark.parametrize('vary', ['Accept', 'Cache-Control'])
def test_offline_lookup_preserves_variants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vary: str
) -> None:
    opener = Opener([Response(b'data', {'Cache-Control': 'max-age=300', 'Vary': vary})])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path, credential_scope='private')
    with _open(store, headers={'Authorization': 'a'}):
        pass
    headers = {'Authorization': 'b', 'Cache-Control': 'only-if-cached'}
    with pytest.raises(assets.AssetCacheMiss):
        with _open(store, headers=headers):
            pass
    headers['Authorization'] = 'a'
    if vary == 'Cache-Control':
        with pytest.raises(assets.AssetCacheMiss):
            with _open(store, headers=headers):
                pass
    else:
        with _open(store, headers=headers) as (_, stream):
            assert stream.read() == b'data'
    assert len(opener.requests) == 1


@pytest.mark.parametrize('fresh', [True, False])
def test_cached_body_respects_smaller_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh: bool
) -> None:
    headers = {
        'Cache-Control': 'max-age=300' if fresh else 'max-age=0',
        'ETag': '"one"',
    }
    opener = Opener([Response(b'data', headers), _not_modified(headers)])
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path, credential_scope='private')
    with _open(store):
        pass
    with pytest.raises(assets.AssetCacheError, match='maximum_bytes=2'):
        with _open(store, limit=2):
            pass
    assert len(opener.requests) == (1 if fresh else 2)


def test_collection_prunes_only_metadata_for_deleted_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opener = Opener(
        [Response(b'old', {}), Response(b'new', {'Cache-Control': 'max-age=300'})]
    )
    monkeypatch.setattr(http_assets, 'build_opener', lambda handler: opener)
    store = assets.AssetStore(tmp_path, credential_scope='private')
    with _open(store):
        pass
    with _open(store):
        pass
    state = store.root / 'state'
    record = next((state / 'http').glob('*.json'))
    pin = store.add_pin(json.loads(record.read_bytes())['entry_id'])
    assert len(store.collect([])) == 1
    assert record.is_file()
    assert len(list((state / 'access').glob('*.json'))) == 1
    store.remove_pin(pin)
    assert len(store.collect([])) == 1
    assert not record.exists()
    assert not list((state / 'access').glob('*.json'))
