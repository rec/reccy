import socket
import sys
import threading
import time
import typing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from reccy.protocol import ipc, rpc

WINDOWS_PIPE = r'\\.\pipe\reccy-test'


class AppMessage(BaseModel):
    type: typing.Literal['app']
    value: str


MESSAGE = TypeAdapter(ipc.Hello | ipc.Shutdown | ipc.Error | AppMessage)


def parse_message(line: str) -> object:
    return MESSAGE.validate_json(line)


@pytest.mark.parametrize('endpoint', ['/tmp/reccy.sock', Path('/tmp/reccy.sock')])
def test_backend_selects_unix_socket_for_filesystem_endpoint(
    endpoint: str | Path,
) -> None:
    backend = ipc.server_backend(endpoint)

    assert isinstance(backend, ipc.UnixSocketServerBackend)


@pytest.mark.parametrize('endpoint', [WINDOWS_PIPE, Path(WINDOWS_PIPE)])
def test_backend_selects_windows_pipe_for_named_pipe_endpoint(
    endpoint: str | Path,
) -> None:
    backend = ipc.server_backend(endpoint)

    assert isinstance(backend, ipc.WindowsPipeServerBackend)


@pytest.fixture
def unix_socket_path() -> typing.Iterator[Path]:
    if sys.platform == 'win32':
        pytest.skip('Unix socket filesystem test')
    with TemporaryDirectory(dir='/tmp') as directory:
        yield Path(directory) / 'control.sock'


@pytest.mark.parametrize('symlink', [False, True])
def test_stale_socket_cleanup_preserves_non_socket_files(
    tmp_path: Path, symlink: bool
) -> None:
    original = tmp_path / 'data'
    original.write_text('keep me')
    endpoint = tmp_path / 'control.sock' if symlink else original
    if symlink:
        endpoint.symlink_to(original)

    with pytest.raises(FileExistsError, match='non-socket'):
        ipc.remove_stale_socket(endpoint)

    assert endpoint.read_text() == 'keep me'


def test_stale_socket_cleanup_removes_refused_socket(unix_socket_path: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
        endpoint.bind(str(unix_socket_path))

    ipc.remove_stale_socket(unix_socket_path)

    assert not unix_socket_path.exists()


def test_second_listener_cannot_displace_bound_socket(
    unix_socket_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ipc.UnixSocketServerBackend(unix_socket_path)
    second = ipc.UnixSocketServerBackend(unix_socket_path)
    listen = socket.socket.listen

    def before_listen(sock: socket.socket) -> None:
        with pytest.raises(BlockingIOError):
            second.start()
        listen(sock)

    monkeypatch.setattr(socket.socket, 'listen', before_listen)
    first.start()
    try:
        with socket.socket(socket.AF_UNIX) as peer:
            peer.connect(str(unix_socket_path))
    finally:
        first.close()


def test_timer_start_failure_does_not_disable_future_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(timer: threading.Timer) -> None:
        raise RuntimeError('thread limit')

    local, peer = socket.socketpair()
    connection = ipc.UnixSocketConnection(local)
    with peer:
        try:
            with monkeypatch.context() as patch:
                patch.setattr(threading.Timer, 'start', fail)
                with pytest.raises(RuntimeError, match='thread limit'):
                    connection.write('first')
            assert connection.write('second')
            assert peer.recv(6) == b'second'
        finally:
            connection.close()


def test_stale_socket_cleanup_preserves_listening_socket(
    unix_socket_path: Path,
) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
        endpoint.bind(str(unix_socket_path))
        endpoint.listen()

        ipc.remove_stale_socket(unix_socket_path)

        assert unix_socket_path.is_socket()


@pytest.mark.parametrize('error', [PermissionError, TimeoutError])
def test_stale_socket_cleanup_preserves_socket_on_other_errors(
    unix_socket_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError]
) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
        endpoint.bind(str(unix_socket_path))

    def connect(self: socket.socket, address: str) -> None:
        raise error('not evidence of a stale socket')

    monkeypatch.setattr(socket.socket, 'connect', connect)

    with pytest.raises(error):
        ipc.remove_stale_socket(unix_socket_path)

    assert unix_socket_path.is_socket()


def test_unix_connection_close_wakes_reader_and_releases_socket() -> None:
    local, peer = socket.socketpair()
    connection = ipc.UnixSocketConnection(local)
    finished = threading.Event()

    def read() -> None:
        assert list(connection.read_lines()) == []
        finished.set()

    reader = threading.Thread(target=read)
    reader.start()
    try:
        connection.close()
        assert finished.wait(0.5)
        assert peer.recv(1) == b''
        assert local.fileno() == -1
        connection.close()
    finally:
        peer.close()
        reader.join(timeout=1)
        connection.file.close()
        local.close()


def test_unix_connection_reader_can_resume_after_close() -> None:
    local, peer = socket.socketpair()
    connection = ipc.UnixSocketConnection(local)
    with peer:
        peer.settimeout(0.5)
        peer.sendall(b'hello\n')
        lines = connection.read_lines()
        assert next(lines) == 'hello\n'
        connection.close()
        assert peer.recv(1) == b''
        assert list(lines) == []


def test_rpc_timeout_wakes_real_socket_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    local, peer = socket.socketpair()
    connection = ipc.UnixSocketConnection(local)
    monkeypatch.setattr(ipc, 'client_connection', lambda endpoint: connection)
    with peer:
        peer.sendall(b'{"type":"hello","role":"test","version":2}\n')
        watchdog = threading.Timer(1, peer.shutdown, args=(socket.SHUT_RDWR,))
        watchdog.start()
        try:
            started = time.monotonic()
            with pytest.raises(TimeoutError, match='RPC request timed out'):
                rpc.Client(Path('/unused.sock'), timeout=0.02).call('status')
            assert time.monotonic() - started < 0.5
        finally:
            watchdog.cancel()
            watchdog.join()
            connection.file.close()
            local.close()


def test_unix_write_disconnects_a_peer_that_stops_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ipc, 'WRITE_TIMEOUT', 0.02)
    local, peer = socket.socketpair()
    local.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
    connection = ipc.UnixSocketConnection(local)
    with peer:
        started = time.monotonic()
        try:
            assert not connection.write('x' * 1_000_000)
            assert time.monotonic() - started < 0.5
        finally:
            connection.close()


def test_unix_writes_do_not_interleave_between_threads() -> None:
    local, peer = socket.socketpair()
    connection = ipc.UnixSocketConnection(local)
    messages = [f'{i}' * 20_000 + '\n' for i in range(4)]

    def read() -> list[str]:
        with peer.makefile() as lines:
            return [lines.readline() for _ in messages]

    with peer, ThreadPoolExecutor(max_workers=5) as executor:
        received = executor.submit(read)
        try:
            assert all(executor.map(connection.write, messages))
            assert sorted(received.result(timeout=1)) == messages
        finally:
            connection.close()


def test_windows_pipe_server_accepts_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listener = FakeListener(WINDOWS_PIPE, family='AF_PIPE')
    monkeypatch.setattr(
        ipc.connection,
        'Listener',
        lambda endpoint, family: listener,
    )
    backend = ipc.WindowsPipeServerBackend(WINDOWS_PIPE)

    backend.start()
    connection = backend.accept()
    backend.close()

    assert connection is not None
    assert listener.endpoint == WINDOWS_PIPE
    assert listener.family == 'AF_PIPE'
    assert listener.closed


def test_windows_pipe_client_uses_named_pipe_family(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipe = FakePipe()
    calls: list[tuple[str, str]] = []

    def connect(endpoint: str, family: str) -> FakePipe:
        calls.append((endpoint, family))
        return pipe

    monkeypatch.setattr(ipc.connection, 'Client', connect)
    connection = ipc.WindowsPipeConnection.connect(WINDOWS_PIPE)

    connection.write('hello\n')

    assert calls == [(WINDOWS_PIPE, 'AF_PIPE')]
    assert pipe.sent == [b'hello\n']


def test_windows_pipe_client_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def connect(endpoint: str, family: str) -> FakePipe:
        nonlocal calls
        calls += 1
        time.sleep(0.1)
        return FakePipe()

    monkeypatch.setattr(ipc, 'PIPE_CONNECT_TIMEOUT', 0.01)
    monkeypatch.setattr(ipc.connection, 'Client', connect)

    with pytest.raises(TimeoutError, match='Timed out connecting'):
        ipc.WindowsPipeConnection.connect(WINDOWS_PIPE)
    with pytest.raises(TimeoutError, match='Timed out connecting'):
        ipc.WindowsPipeConnection.connect(WINDOWS_PIPE)
    assert calls == 1


def test_late_windows_pipe_connection_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connected = threading.Event()
    release = threading.Event()
    receiver, sender = ipc.connection.Pipe()

    def connect(endpoint: str, family: str) -> ipc.connection.Connection:
        connected.set()
        assert release.wait(1)
        return receiver

    monkeypatch.setattr(ipc, 'PIPE_CONNECT_TIMEOUT', 0.01)
    monkeypatch.setattr(ipc.connection, 'Client', connect)
    try:
        with pytest.raises(TimeoutError, match='Timed out connecting'):
            ipc.connect_windows_pipe(WINDOWS_PIPE + '-late')
        assert connected.is_set()
        release.set()
        assert _eventually(lambda: receiver.closed)
    finally:
        release.set()
        receiver.close()
        sender.close()


def test_rpc_client_times_out_when_server_does_not_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = BlockingConnection()
    monkeypatch.setattr(ipc, 'client_connection', lambda endpoint: connection)

    with pytest.raises(TimeoutError, match='RPC request timed out'):
        rpc.Client(Path('/tmp/reccy-timeout.sock'), timeout=0.01).call('status')

    assert connection.closed


def test_protocol_listener_replies_to_supported_hello() -> None:
    connection = FakeConnection(['{"type":"hello","role":"gui","version":1}\n'])
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
    )

    listener.read()

    assert connection.sent == ['{"type":"hello","role":"daemon","version":1}\n']
    assert connection.closed


def test_protocol_listener_closes_malformed_transport() -> None:
    class MalformedConnection(FakeConnection):
        def read_lines(self, *, max_bytes: int | None = None) -> typing.Iterator[str]:
            assert max_bytes == ipc.MAX_IPC_MESSAGE_BYTES
            raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid byte')
            yield ''

    errors: list[str] = []
    connection = MalformedConnection()
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
        on_validation_error=errors.append,
    )

    listener.read()

    assert connection.closed
    assert len(errors) == 1


def test_protocol_listener_does_not_mislabel_handler_failure() -> None:
    connection = FakeConnection(
        [
            '{"type":"hello","role":"gui","version":1}\n',
            '{"type":"app","value":"x"}\n',
        ]
    )
    errors: list[str] = []

    def fail(listener: ipc.ProtocolListener, message: object) -> None:
        raise ValueError('handler failed')

    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=fail,
        on_validation_error=errors.append,
    )

    with pytest.raises(ValueError, match='handler failed'):
        listener.read()

    assert connection.closed
    assert errors == []


def test_protocol_listener_closes_stalled_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ipc, 'HANDSHAKE_TIMEOUT', 0.01)
    connection = BlockingConnection()
    connection.received = []
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
    )

    listener.start()

    assert _eventually(lambda: connection.closed)
    assert listener.wait_closed(1)


def test_protocol_listener_wait_requires_start() -> None:
    listener = ipc.ProtocolListener(
        FakeConnection(),
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
    )

    with pytest.raises(RuntimeError, match='not been started'):
        listener.wait_closed()


def test_protocol_listener_requires_hello() -> None:
    connection = FakeConnection(['{"type":"app","value":"x"}\n'])
    messages: list[object] = []
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: messages.append(message),
    )

    listener.read()

    assert connection.sent == [
        (
            '{"type":"error","message":"GUI hello required before other m'
            'essages","code":"rejected","outcome":"unknown","details":{},'
            '"correlation_id":null}\n'
        )
    ]
    assert connection.closed
    assert messages == []


def test_protocol_listener_passes_app_messages_after_hello() -> None:
    connection = FakeConnection(
        [
            '{"type":"hello","role":"gui","version":1}\n',
            '{"type":"app","value":"x"}\n',
        ]
    )
    messages: list[object] = []
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: messages.append(message),
    )

    listener.read()

    assert connection.sent == ['{"type":"hello","role":"daemon","version":1}\n']
    assert messages == [AppMessage(type='app', value='x')]


def test_protocol_listener_rejects_unsupported_hello() -> None:
    connection = FakeConnection(['{"type":"hello","role":"gui","version":2}\n'])
    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
    )

    listener.read()

    assert connection.sent == [
        (
            '{"type":"error","message":"GUI protocol version 2 is not sup'
            'ported; daemon requires 1","code":"rejected","outcome":"unkn'
            'own","details":{},"correlation_id":null}\n'
        )
    ]
    assert connection.closed


def test_protocol_listener_requests_shutdown_once_message_arrives() -> None:
    shutdowns = 0
    connection = FakeConnection(
        [
            '{"type":"hello","role":"gui","version":1}\n',
            '{"type":"shutdown"}\n',
        ]
    )

    def request_shutdown() -> None:
        nonlocal shutdowns
        shutdowns += 1

    listener = ipc.ProtocolListener(
        connection,
        parse=parse_message,
        version=1,
        peer_role='GUI',
        local_role='daemon',
        on_message=lambda listener, message: None,
        request_shutdown=request_shutdown,
    )

    listener.read()

    assert shutdowns == 1


def test_protocol_client_sends_hello_and_reads_messages() -> None:
    received: list[object] = []
    connection = FakeConnection(
        [
            '{"type":"hello","role":"daemon","version":1}\n',
            '{"type":"app","value":"x"}\n',
        ]
    )

    def append_message(message: object) -> bool:
        received.append(message)
        return True

    client = ipc.ProtocolClient(
        Path('/tmp/reccy.sock'),
        parse=parse_message,
        version=1,
        local_role='gui',
        peer_role='Daemon',
        connect=lambda endpoint: connection,
        on_message=append_message,
    )

    client.start()

    assert _eventually(lambda: client.closed)
    assert received[0] == ipc.Hello(type='hello', role='daemon', version=1)
    assert received[1:] == [AppMessage(type='app', value='x')]
    assert connection.closed
    assert connection.sent == ['{"type":"hello","role":"gui","version":1}\n']


def test_protocol_client_reports_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    connection = FakeConnection(
        [
            (
                '{"type":"error","message":"bad","code":"rejected","outcome":'
                '"unknown","details":{},"correlation_id":null}\n'
            )
        ]
    )
    client = ipc.ProtocolClient(
        Path('/tmp/reccy.sock'),
        parse=parse_message,
        version=1,
        local_role='gui',
        peer_role='Daemon',
        connect=lambda endpoint: connection,
        on_message=lambda message: True,
    )

    client.start()

    assert _eventually(lambda: client.closed)
    assert capsys.readouterr().err == 'bad\n'


def test_protocol_client_closes_malformed_transport(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class MalformedConnection(FakeConnection):
        def read_lines(self, *, max_bytes: int | None = None) -> typing.Iterator[str]:
            assert max_bytes == ipc.MAX_IPC_MESSAGE_BYTES
            yield '{"type":"hello","role":"daemon","version":1}\n'
            raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid byte')

    connection = MalformedConnection()
    client = ipc.ProtocolClient(
        Path('/unused.sock'),
        parse=parse_message,
        version=1,
        local_role='gui',
        peer_role='Daemon',
        connect=lambda endpoint: connection,
        on_message=lambda message: True,
    )

    client.start()

    assert _eventually(lambda: client.closed)
    assert 'Malformed IPC connection' in capsys.readouterr().err


def test_protocol_client_rejects_application_data_before_hello(
    capsys: pytest.CaptureFixture[str],
) -> None:
    connection = FakeConnection(['{"type":"app","value":"premature"}\n'])
    received: list[object] = []
    client = ipc.ProtocolClient(
        Path('/unused.sock'),
        parse=parse_message,
        version=1,
        local_role='client',
        peer_role='server',
        on_message=lambda message: not received.append(message),
        connect=lambda endpoint: connection,
    )

    client.start()

    assert _eventually(lambda: connection.closed)
    assert received == []
    assert 'hello required' in capsys.readouterr().err


def test_protocol_client_closes_when_hello_write_fails() -> None:
    connection = FakeConnection(broken=True)
    client = ipc.ProtocolClient(
        Path('/unused.sock'),
        parse=parse_message,
        version=1,
        local_role='client',
        peer_role='server',
        on_message=lambda message: True,
        connect=lambda endpoint: connection,
    )

    with pytest.raises(BrokenPipeError, match='Could not send'):
        client.start()

    assert connection.closed
    assert client.closed


def test_protocol_client_shutdown_requires_handshake_and_reports_failed_write() -> None:
    connection = BlockingConnection()
    client = ipc.ProtocolClient(
        Path('/unused.sock'),
        parse=parse_message,
        version=2,
        local_role='client',
        peer_role='server',
        on_message=lambda message: True,
        connect=lambda endpoint: connection,
    )

    with pytest.raises(RuntimeError, match='handshake'):
        client.request_shutdown()
    client.start()
    try:
        assert _eventually(lambda: client.handshake_complete)
        connection.broken = True
        with pytest.raises(BrokenPipeError, match='shutdown request'):
            client.request_shutdown()
        connection.broken = False
        client.request_shutdown()
        assert connection.sent[-1] == '{"type":"shutdown"}\n'
    finally:
        client.close()


def test_parse_message_uses_supplied_adapter() -> None:
    parsed = ipc.parse_message('{"type":"app","value":"x"}', MESSAGE)

    assert parsed == AppMessage(type='app', value='x')
    with pytest.raises(ValidationError):
        ipc.parse_message('{"type":"missing"}', MESSAGE)


def test_rpc_server_handles_requests_and_publishes_events(
    unix_socket_path: Path,
) -> None:
    received: list[rpc.Event] = []
    events = unix_socket_path.with_name('events.sock')
    server = rpc.Server(
        unix_socket_path,
        events,
        lambda request, cancelled: {'command': request.command},
        role='test',
    )
    server.start()
    subscriber = rpc.EventClient(events, received.append)
    try:
        subscriber.start()
        assert _eventually(lambda: len(server.event_connections) == 1)
        response = rpc.Client(unix_socket_path).call('status')
        server.publish('error', message='disk full')
        assert response == {'command': 'status'}
        assert _eventually(
            lambda: received == [rpc.Event(name='error', data={'message': 'disk full'})]
        )
    finally:
        subscriber.close()
        server.close()


def test_rpc_subscriber_receives_only_selected_events(unix_socket_path: Path) -> None:
    received: list[rpc.Event] = []
    events = unix_socket_path.with_name('events.sock')
    server = rpc.Server(
        unix_socket_path, events, lambda request, cancelled: 'ok', role='test'
    )
    server.start()
    subscriber = rpc.EventClient(events, received.append, events=['listening_state'])
    try:
        subscriber.start()
        assert _eventually(lambda: len(server.event_connections) == 1)
        server.publish('rows')
        server.publish('listening_state', listening=True)
        assert _eventually(lambda: bool(received))
        assert received == [rpc.Event(name='listening_state', data={'listening': True})]
    finally:
        subscriber.close()
        server.close()


def test_rpc_server_rejects_invalid_control_messages() -> None:
    server = rpc.Server(
        Path('/tmp/reccy-rpc-control.sock'),
        Path('/tmp/reccy-rpc-events.sock'),
        lambda request, cancelled: {'command': request.command},
        role='test',
    )
    connection = FakeConnection(
        [
            '{"type":"hello","role":"client","version":2}\n',
            '{"type":"event","name":"wrong"}\n',
        ]
    )

    assert server.request_slots.acquire(blocking=False)
    server._serve_control(connection)

    assert connection.closed
    assert connection.sent[-1] == (
        '{"type":"error","message":"RPC request required","code":"inv'
        'alid_request","outcome":"not_started","details":{},"correlat'
        'ion_id":null}\n'
    )


def test_rpc_server_rejects_oversized_control_messages() -> None:
    server = rpc.Server(
        Path('/tmp/reccy-rpc-control.sock'),
        Path('/tmp/reccy-rpc-events.sock'),
        lambda request, cancelled: {'command': request.command},
        role='test',
    )
    connection = FakeConnection(
        [
            '{"type":"hello","role":"client","version":2}\n',
            'x' * (rpc.MAX_REQUEST_BYTES + 1),
        ]
    )

    assert server.request_slots.acquire(blocking=False)
    server._serve_control(connection)

    assert connection.closed
    assert connection.sent[-1] == (
        '{"type":"error","message":"RPC request exceeds the size limi'
        't","code":"invalid_request","outcome":"not_started","details'
        '":{},"correlation_id":null}\n'
    )


class FakeListener:
    def __init__(self, endpoint: str, *, family: str) -> None:
        self.endpoint = endpoint
        self.family = family
        self.closed = False
        self.pipe = FakePipe()

    def accept(self) -> 'FakePipe':
        return self.pipe

    def close(self) -> None:
        self.closed = True


class FakePipe:
    def __init__(self, received: list[str] | None = None) -> None:
        self.received = received or []
        self.sent: list[bytes] = []
        self.closed = False

    def recv(self) -> str:
        if not self.received:
            raise EOFError
        return self.received.pop(0)

    def send_bytes(self, message: bytes) -> None:
        self.sent.append(message)

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(
        self,
        received: list[str] | None = None,
        *,
        broken: bool = False,
    ) -> None:
        self.broken = broken
        self.closed = False
        self.received = received or []
        self.sent: list[str] = []

    def read_lines(self, *, max_bytes: int | None = None) -> typing.Iterator[str]:
        return iter(self.received)

    def write(self, message: str) -> bool:
        self.sent.append(message)
        return not self.broken

    def close(self) -> None:
        self.closed = True


class BlockingConnection(FakeConnection):
    def __init__(self) -> None:
        super().__init__(
            [
                '{"type":"hello","role":"test","version":2}\n',
            ]
        )
        self.closed_event = threading.Event()

    def read_lines(self, *, max_bytes: int | None = None) -> typing.Iterator[str]:
        yield from self.received
        self.closed_event.wait()

    def close(self) -> None:
        super().close()
        self.closed_event.set()


def _eventually(check: typing.Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False
