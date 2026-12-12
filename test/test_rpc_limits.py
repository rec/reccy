import socket
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from reccy.protocol import ipc, rpc
from reccy.services.models import DaemonMetadata, Platform


@pytest.fixture
def endpoints(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    if sys.platform == 'win32':
        pytest.skip('Unix socket filesystem test')
    monkeypatch.setattr(rpc, 'HANDSHAKE_TIMEOUT', 0.1)
    monkeypatch.setattr(rpc, 'MAX_REQUEST_BYTES', 128)
    monkeypatch.setattr(rpc, 'MAX_EVENT_CONNECTIONS', 1)
    with TemporaryDirectory(dir='/tmp') as directory:
        control = Path(directory) / 'control.sock'
        events = Path(directory) / 'events.sock'
        server = rpc.Server(
            control, events, lambda request, cancelled: 'ok', role='test'
        )
        server.start()
        try:
            yield control, events
        finally:
            server.close()


@pytest.mark.parametrize('endpoint_index', [0, 1])
def test_rpc_deadline_includes_waiting_for_first_command(
    endpoints: tuple[Path, Path], endpoint_index: int
) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)
        peer.connect(str(endpoints[endpoint_index]))
        with peer.makefile('rb') as lines:
            peer.sendall(b'{"type":"hello","role":"client","version":2}\n')
            assert b'"hello"' in lines.readline()
            assert lines.readline() == b''


@pytest.mark.parametrize('endpoint_index', [0, 1])
@pytest.mark.parametrize('after_hello', [False, True])
def test_rpc_rejects_oversized_input_without_waiting_for_newline(
    endpoints: tuple[Path, Path], endpoint_index: int, after_hello: bool
) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)
        peer.connect(str(endpoints[endpoint_index]))
        with peer.makefile('rb') as lines:
            if after_hello:
                peer.sendall(b'{"type":"hello","role":"client","version":2}\n')
                assert b'"hello"' in lines.readline()
            peer.sendall(b'x' * 129)
            assert b'size limit' in lines.readline()
            assert lines.readline() == b''


def test_event_capacity_counts_subscribed_connections(
    endpoints: tuple[Path, Path],
) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as first:
        first.settimeout(1)
        first.connect(str(endpoints[1]))
        first.sendall(b'{"type":"hello","role":"client","version":2}\n')
        assert b'"hello"' in first.recv(128)
        first.sendall(b'{"type":"subscribe"}\n')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as second:
            second.settimeout(1)
            second.connect(str(endpoints[1]))
            assert second.recv(1) == b''


def test_rpc_accepts_filesystem_endpoint_loaded_from_metadata(
    endpoints: tuple[Path, Path],
) -> None:
    metadata = DaemonMetadata(
        module='app', platform=Platform.linux, control_endpoint=str(endpoints[0])
    )
    restored = DaemonMetadata.model_validate_json(metadata.model_dump_json())

    assert rpc.Client(restored.control_endpoint).call('status') == 'ok'


def test_pipe_reader_accepts_existing_serialized_messages_with_a_limit() -> None:
    receiver, sender = ipc.connection.Pipe()
    with receiver, sender:
        sender.send_bytes(b'hello\n')
        lines = ipc.WindowsPipeConnection(receiver).read_lines(max_bytes=128)
        assert next(lines) == 'hello\n'


def test_persistent_accept_failure_is_reported_and_throttled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    failed = threading.Event()
    calls = 0

    def fail() -> None:
        nonlocal calls
        calls += 1
        failed.set()
        raise OSError('descriptor limit')

    with TemporaryDirectory(dir='/tmp' if sys.platform != 'win32' else None) as root:
        if sys.platform == 'win32':
            pytest.skip('Unix sockets')
        server = rpc.Server(
            Path(root) / 'a', Path(root) / 'b', lambda r, c: 'ok', role='test'
        )
        monkeypatch.setattr(server.control_backend, 'accept', fail)
        server.start()
        try:
            assert failed.wait(1)
            assert not threading.Event().wait(0.03)
            assert calls == 1
        finally:
            server.close()
        assert 'descriptor limit' in caplog.text


def test_pipe_reader_rejects_oversized_serialized_frames() -> None:
    receiver, sender = ipc.connection.Pipe()
    with receiver, sender:
        sender.send_bytes(b'x' * 129)
        with pytest.raises(ValueError, match='size limit'):
            list(ipc.WindowsPipeConnection(receiver).read_lines(max_bytes=128))


def test_pipe_reader_rejects_non_utf8_frames() -> None:
    receiver, sender = ipc.connection.Pipe()
    with receiver, sender:
        sender.send_bytes(b'\xff')
        with pytest.raises(UnicodeDecodeError):
            next(ipc.WindowsPipeConnection(receiver).read_lines())


def test_pipe_server_attempts_error_reply_after_oversized_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rpc, 'MAX_REQUEST_BYTES', 128)
    receiver, sender = ipc.connection.Pipe()
    server = rpc.Server(
        r'\\.\pipe\reccy-test-control',
        r'\\.\pipe\reccy-test-events',
        lambda request, cancelled: 'ok',
        role='test',
    )
    with receiver, sender:
        sender.send_bytes(b'{"type":"hello","role":"client","version":2}\n')
        sender.send_bytes(b'x' * 129)
        assert server.request_slots.acquire(blocking=False)
        server._serve_control(ipc.WindowsPipeConnection(receiver))
        assert sender.poll(1)
        assert b'"hello"' in sender.recv_bytes()
        assert sender.poll(1)
        assert b'size limit' in sender.recv_bytes()
