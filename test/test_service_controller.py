import json
import signal
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

import reccy.services.controller
from reccy.services.controller import ServiceController, ServiceRegistry
from reccy.services.models import DaemonMetadata, DaemonStatus, Platform, ServiceSpec
from reccy.services.renderers import service_metadata


@pytest.fixture(autouse=True)
def executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, 'executable', '/opt/lyte/bin/lyte')


class FakeRunner:
    def __init__(
        self,
        stdout: str = 'active\n',
        returncode: int = 0,
        responses: list[tuple[int, str]] | None = None,
    ) -> None:
        self.commands: list[list[str]] = []
        self.stdout = stdout
        self.returncode = returncode
        self.responses = list(responses or [])

    def __call__(
        self,
        command: list[str],
        *,
        check: bool,
        text: bool,
        capture_output: bool,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        assert timeout == reccy.services.controller.SERVICE_COMMAND_TIMEOUT
        self.commands.append(command)
        returncode, stdout = (
            self.responses.pop(0) if self.responses else (self.returncode, self.stdout)
        )
        if check and returncode:
            raise subprocess.CalledProcessError(returncode, command, output=stdout)
        return subprocess.CompletedProcess(
            args=command,
            returncode=returncode,
            stdout=stdout if capture_output else '',
            stderr='',
        )


def test_linux_controller_installs_user_service(tmp_path: Path) -> None:
    service = lyte_service()
    runner = FakeRunner()
    controller = ServiceController(service, Platform.linux, tmp_path, runner)
    metadata = service_metadata(
        Platform.linux, 'lyte', ['run-daemon'], controller.paths
    )

    assert controller.install(metadata) is None
    assert controller.paths.metadata.exists()
    assert controller.paths.service.exists()
    assert controller.paths.log.exists()
    assert runner.commands == [
        ['systemctl', '--user', 'daemon-reload'],
        ['systemctl', '--user', 'enable', 'lyte.service'],
        ['systemctl', '--user', 'start', 'lyte.service'],
    ]


@pytest.mark.parametrize('previously_installed', [False, True])
def test_manual_install_leaves_service_off(
    tmp_path: Path, previously_installed: bool
) -> None:
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)
    if previously_installed:
        controller.install(metadata)
        runner.commands.clear()

    controller.install(metadata, manual=True)

    assert runner.commands == [
        *(
            [['systemctl', '--user', 'disable', '--now', 'lyte.service']]
            if previously_installed
            else []
        ),
        ['systemctl', '--user', 'daemon-reload'],
    ]
    unit = controller.paths.service.read_text()
    assert 'Restart=no\n' in unit
    assert '[Install]' not in unit
    controller.start()
    assert runner.commands[-1] == ['systemctl', '--user', 'start', 'lyte.service']


def test_manual_install_reload_failure_leaves_previous_service_off(
    tmp_path: Path,
) -> None:
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)
    controller.install(metadata)
    previous_unit = controller.paths.service.read_bytes()
    runner.commands.clear()
    runner.responses = [(0, ''), (1, ''), (0, '')]

    with pytest.raises(subprocess.CalledProcessError):
        controller.install(metadata, manual=True)

    assert controller.paths.service.read_bytes() == previous_unit
    assert runner.commands == [
        ['systemctl', '--user', 'disable', '--now', 'lyte.service'],
        ['systemctl', '--user', 'daemon-reload'],
        ['systemctl', '--user', 'daemon-reload'],
    ]


def test_frozen_install_rejected_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)
    with pytest.raises(ValueError, match='frozen'):
        controller.install(metadata)
    assert not list(tmp_path.iterdir())
    assert runner.commands == []


@pytest.mark.parametrize(
    'field,value',
    [
        ('platform', Platform.windows),
        ('control_endpoint', 'wrong'),
        ('event_endpoint', 'wrong'),
    ],
)
def test_install_rejects_mismatched_metadata_before_writing(
    tmp_path: Path, field: str, value: object
) -> None:
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)
    metadata = metadata.model_copy(update={field: value})

    with pytest.raises(ValueError, match='metadata'):
        controller.install(metadata)
    assert not list(tmp_path.iterdir())
    assert runner.commands == []


@pytest.mark.parametrize('module', ['', 'bad-module', 'app..daemon', 'app.class'])
def test_metadata_rejects_invalid_module_names(module: str) -> None:
    with pytest.raises(ValidationError, match='dotted Python module'):
        DaemonMetadata(
            module=module,
            platform=Platform.linux,
            control_endpoint='/tmp/control.sock',
        )


def test_macos_controller_installs_launch_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service_spec = lyte_service()
    runner = FakeRunner()
    monkeypatch.setattr(reccy.services.controller, '_uid', lambda: 501)
    controller = ServiceController(service_spec, Platform.macos, tmp_path, runner)
    metadata = service_metadata(
        Platform.macos, 'lyte', ['run-daemon'], controller.paths
    )

    controller.install(metadata)

    assert controller.paths.metadata.exists()
    assert controller.paths.service.exists()
    assert runner.commands == [
        ['launchctl', 'bootstrap', 'gui/501', str(controller.paths.service)]
    ]


def test_macos_controller_sends_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reccy.services.controller, '_uid', lambda: 501)
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.macos, tmp_path, runner)

    controller.signal(signal.SIGTERM)

    assert runner.commands == [
        ['launchctl', 'kill', 'SIGTERM', 'gui/501/com.swirly.lyte']
    ]


def test_controller_writes_metadata_atomically(tmp_path: Path) -> None:
    service = lyte_service()
    controller = ServiceController(service, Platform.linux, tmp_path, FakeRunner())
    metadata = service_metadata(
        Platform.linux, 'lyte', ['run-daemon'], controller.paths
    )

    controller.install(metadata)

    assert (
        DaemonMetadata.model_validate_json(controller.paths.metadata.read_text())
        == metadata
    )
    assert not controller.paths.metadata.with_name('.daemon.json.tmp').exists()


def test_status_uses_platform_command(tmp_path: Path) -> None:
    service = lyte_service()
    runner = FakeRunner()
    controller = ServiceController(service, Platform.linux, tmp_path, runner)

    result = controller.status()

    assert not result.installed
    assert result.running
    assert result.details == 'active'
    assert runner.commands == [['systemctl', '--user', 'is-active', 'lyte.service']]


def test_windows_install_registers_then_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.windows, tmp_path, runner)
    metadata = service_metadata(Platform.windows, 'lyte', ['run'], controller.paths)
    python = tmp_path / 'other environment' / 'python.exe'
    metadata = metadata.model_copy(update={'executable': python})
    assert controller.install(metadata) is None
    assert json.loads(controller.paths.service.read_bytes())['executable'] == str(
        python
    )
    assert '-Execute $task.executable' in runner.commands[0][-1]
    assert len(runner.commands) == 2
    assert 'Register-ScheduledTask' in runner.commands[0][-1]
    assert 'Start-ScheduledTask' in runner.commands[1][-1]


@pytest.mark.parametrize(
    'responses,manager_steps',
    [
        ([(1, '')], ['daemon-reload', 'daemon-reload']),
        ([(0, ''), (1, '')], ['daemon-reload', 'enable', 'daemon-reload']),
        (
            [(0, ''), (0, ''), (1, '')],
            ['daemon-reload', 'enable', 'start', 'stop', 'disable', 'daemon-reload'],
        ),
    ],
)
def test_linux_install_failure_rolls_back_new_service(
    tmp_path: Path,
    responses: list[tuple[int, str]],
    manager_steps: list[str],
) -> None:
    runner = FakeRunner(responses=responses)
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)

    with pytest.raises(subprocess.CalledProcessError):
        controller.install(metadata)

    assert [c[2] for c in runner.commands] == manager_steps
    assert not controller.paths.service.exists()
    assert not controller.paths.metadata.exists()
    assert not controller.paths.log.exists()


@pytest.mark.parametrize('platform', [Platform.macos, Platform.windows])
def test_failed_registration_does_not_remove_unknown_manager_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: Platform
) -> None:
    monkeypatch.setattr(reccy.services.controller, '_uid', lambda: 501)
    runner = FakeRunner(responses=[(1, '')])
    controller = ServiceController(lyte_service(), platform, tmp_path, runner)
    metadata = service_metadata(platform, 'lyte', ['run'], controller.paths)

    with pytest.raises(subprocess.CalledProcessError):
        controller.install(metadata)

    assert len(runner.commands) == 1
    assert not controller.paths.service.exists()
    assert not controller.paths.metadata.exists()


def test_windows_start_failure_unregisters_new_task(tmp_path: Path) -> None:
    runner = FakeRunner(responses=[(0, ''), (1, '')])
    controller = ServiceController(lyte_service(), Platform.windows, tmp_path, runner)
    metadata = service_metadata(Platform.windows, 'lyte', ['run'], controller.paths)

    with pytest.raises(subprocess.CalledProcessError):
        controller.install(metadata)

    assert len(runner.commands) == 3
    assert 'Unregister-ScheduledTask' in runner.commands[-1][-1]
    assert not controller.paths.service.exists()


def test_failed_reinstall_restores_prior_files(tmp_path: Path) -> None:
    runner = FakeRunner(responses=[(0, ''), (1, '')])
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)
    for path in (controller.paths.service, controller.paths.metadata):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'prior contents')
    controller.paths.log.parent.mkdir(parents=True, exist_ok=True)
    controller.paths.log.write_text('prior log')

    with pytest.raises(subprocess.CalledProcessError):
        controller.install(metadata)

    assert controller.paths.service.read_bytes() == b'prior contents'
    assert controller.paths.metadata.read_bytes() == b'prior contents'
    assert controller.paths.log.read_text() == 'prior log'
    assert [c[2] for c in runner.commands] == [
        'daemon-reload',
        'enable',
        'daemon-reload',
    ]


def test_install_restores_local_files_after_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner()
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)

    def fail_write(definition: object) -> None:
        raise OSError('disk full')

    monkeypatch.setattr(controller, '_write_definition', fail_write)
    with pytest.raises(OSError, match='disk full'):
        controller.install(metadata)
    assert not controller.paths.metadata.exists()
    assert not controller.paths.log.exists()
    assert runner.commands == []


def test_install_preserves_primary_error_when_rollback_fails(tmp_path: Path) -> None:
    runner = FakeRunner(responses=[(0, ''), (0, ''), (1, ''), (1, '')])
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)

    with pytest.raises(subprocess.CalledProcessError) as caught:
        controller.install(metadata)

    assert caught.value.cmd[-1] == 'lyte.service'
    assert any('Rollback command failed' in note for note in caught.value.__notes__)
    assert not controller.paths.service.exists()


def test_install_rolls_back_after_keyboard_interrupt(tmp_path: Path) -> None:
    runner = FakeRunner()
    original_run = runner.__call__
    interrupted = False

    def interrupt_once(
        command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt
        return original_run(command, **kwargs)

    controller = ServiceController(
        lyte_service(), Platform.linux, tmp_path, interrupt_once
    )
    metadata = service_metadata(Platform.linux, 'lyte', ['run'], controller.paths)

    with pytest.raises(KeyboardInterrupt):
        controller.install(metadata)

    assert not controller.paths.service.exists()
    assert not controller.paths.metadata.exists()
    assert runner.commands == [['systemctl', '--user', 'daemon-reload']]


@pytest.mark.parametrize('platform', list(Platform))
def test_failed_uninstall_preserves_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: Platform
) -> None:
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    controller = ServiceController(
        lyte_service(), platform, tmp_path, FakeRunner(returncode=1)
    )
    files = [
        controller.paths.service,
        controller.paths.metadata,
        controller.paths.status,
    ]
    for p in files:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('original')
    with pytest.raises(subprocess.CalledProcessError):
        controller.uninstall()
    assert all(p.read_text() == 'original' for p in files)


def test_linux_uninstall_removes_unit_before_reload(tmp_path: Path) -> None:
    commands: list[list[str]] = []

    def run(
        command: list[str],
        *,
        check: bool,
        text: bool,
        capture_output: bool,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        assert timeout == reccy.services.controller.SERVICE_COMMAND_TIMEOUT
        commands.append(command)
        if command[-1] == 'daemon-reload':
            assert not controller.paths.service.exists()
            assert controller.paths.metadata.exists()
        return subprocess.CompletedProcess(command, 0)

    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, run)
    for p in [controller.paths.service, controller.paths.metadata]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    assert controller.uninstall() is None
    assert not controller.paths.metadata.exists()
    assert [c[2] for c in commands] == [
        'is-enabled',
        'is-active',
        'stop',
        'disable',
        'daemon-reload',
    ]


def test_linux_uninstall_failure_restores_files_and_manager_state(
    tmp_path: Path,
) -> None:
    runner = FakeRunner(
        responses=[(0, 'enabled'), (0, 'active'), (0, ''), (0, ''), (1, '')]
    )
    controller = ServiceController(lyte_service(), Platform.linux, tmp_path, runner)
    for path in (
        controller.paths.service,
        controller.paths.metadata,
        controller.paths.status,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('original')

    with pytest.raises(subprocess.CalledProcessError):
        controller.uninstall()

    assert all(
        path.read_text() == 'original'
        for path in (
            controller.paths.service,
            controller.paths.metadata,
            controller.paths.status,
        )
    )
    assert [c[2] for c in runner.commands] == [
        'is-enabled',
        'is-active',
        'stop',
        'disable',
        'daemon-reload',
        'daemon-reload',
        'enable',
        'start',
    ]


@pytest.mark.parametrize(
    ('platform', 'stdout', 'running'),
    [
        (Platform.macos, 'state = running\n', True),
        (Platform.macos, 'state = waiting\n', False),
        (Platform.windows, 'Running\n', True),
        (Platform.windows, 'Ready\n', False),
    ],
)
def test_status_parses_platform_service_state(
    platform: Platform, stdout: str, running: bool, tmp_path: Path
) -> None:
    runner = FakeRunner(stdout)
    controller = ServiceController(lyte_service(), platform, tmp_path, runner)

    result = controller.status()

    assert result.running is running
    if platform == Platform.windows:
        assert runner.commands == [
            [
                'powershell',
                '-NoProfile',
                '-Command',
                "(Get-ScheduledTask -TaskName 'lyte').State",
            ]
        ]


def test_start_creates_missing_log(tmp_path: Path) -> None:
    controller = ServiceController(
        lyte_service(), Platform.linux, tmp_path, FakeRunner()
    )

    controller.start()

    assert controller.paths.log.exists()


def test_macos_start_kickstarts_loaded_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = FakeRunner(stdout='state = waiting\n')
    monkeypatch.setattr(reccy.services.controller, '_uid', lambda: 501)
    controller = ServiceController(lyte_service(), Platform.macos, tmp_path, runner)

    controller.start()

    assert runner.commands == [
        ['launchctl', 'print', 'gui/501/com.swirly.lyte'],
        ['launchctl', 'kickstart', 'gui/501/com.swirly.lyte'],
    ]


def test_macos_start_bootstraps_unloaded_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = FakeRunner(responses=[(1, ''), (0, '')])
    monkeypatch.setattr(reccy.services.controller, '_uid', lambda: 501)
    controller = ServiceController(lyte_service(), Platform.macos, tmp_path, runner)

    controller.start()

    assert runner.commands == [
        ['launchctl', 'print', 'gui/501/com.swirly.lyte'],
        ['launchctl', 'bootstrap', 'gui/501', str(controller.paths.service)],
    ]


def test_status_reports_ipc_errors(tmp_path: Path) -> None:
    service = lyte_service()
    controller = ServiceController(service, Platform.linux, tmp_path, FakeRunner())
    controller.paths.status.parent.mkdir(parents=True)
    controller.paths.status.write_text(
        DaemonStatus(running=True, ipc_error='address in use').model_dump_json()
    )

    result = controller.status()

    assert result.details == 'active\nIPC error: address in use'
    assert result.health is not None
    assert result.health.ipc_error == 'address in use'


def test_status_supports_custom_status_model(tmp_path: Path) -> None:
    service = lyte_service()
    controller = ServiceController(
        service,
        Platform.linux,
        tmp_path,
        FakeRunner(),
        status_model=CustomStatus,
        status_error_attribute='gui_ipc_error',
        status_error_label='GUI IPC error',
    )
    controller.paths.status.parent.mkdir(parents=True)
    controller.paths.status.write_text(
        CustomStatus(recording=True, gui_ipc_error='address in use').model_dump_json()
    )

    result = controller.status()

    assert result.details == 'active\nGUI IPC error: address in use'
    assert isinstance(result.health, CustomStatus)
    assert result.health.recording


def test_service_registry_reports_statuses(tmp_path: Path) -> None:
    runner = FakeRunner()
    registry = ServiceRegistry(
        {'lyte': lyte_service()},
        platform=Platform.linux,
        home=tmp_path,
        runner=runner,
    )
    output = StringIO()

    result = registry.report_status(['lyte'], output=output)

    assert result == 0
    assert output.getvalue() == 'lyte: active\nactive\n'
    assert runner.commands == [['systemctl', '--user', 'is-active', 'lyte.service']]


def test_service_registry_reports_unknown_services(tmp_path: Path) -> None:
    registry = ServiceRegistry(
        {'lyte': lyte_service()},
        platform=Platform.linux,
        home=tmp_path,
        runner=FakeRunner(),
    )
    error_output = StringIO()

    result = registry.report_status(['missing'], error_output=error_output)

    assert result == 1
    assert error_output.getvalue() == 'unknown service: missing\n'


def test_status_defaults_follow_current_streams(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry = ServiceRegistry(
        {'lyte': lyte_service()},
        platform=Platform.linux,
        home=tmp_path,
        runner=FakeRunner(),
    )
    assert registry.report_status(['lyte', 'missing']) == 1
    captured = capsys.readouterr()
    assert captured.out == 'lyte: active\nactive\n'
    assert captured.err == 'unknown service: missing\n'


def test_service_registry_supports_custom_status_model(tmp_path: Path) -> None:
    registry = ServiceRegistry(
        {'lyte': lyte_service()},
        platform=Platform.linux,
        home=tmp_path,
        runner=FakeRunner(),
        status_models={'lyte': CustomStatus},
        status_error_attributes={'lyte': 'gui_ipc_error'},
        status_error_labels={'lyte': 'GUI IPC error'},
    )
    controller = registry.controller('lyte')
    controller.paths.status.parent.mkdir(parents=True)
    controller.paths.status.write_text(
        CustomStatus(recording=True, gui_ipc_error='address in use').model_dump_json()
    )

    result = registry.status('lyte')

    assert result.details == 'active\nGUI IPC error: address in use'
    assert isinstance(result.health, CustomStatus)
    assert result.health.recording


def lyte_service() -> ServiceSpec:
    return ServiceSpec(
        name='lyte',
        display_name='lyte',
        description='lyte lighting daemon',
        launchd_label='com.swirly.lyte',
        daemon_env_var='LYTE_DAEMON',
        windows_pipe=r'\\.\pipe\lyte',
    )


class CustomStatus(BaseModel):
    recording: bool = False
    gui_ipc_error: str | None = None
