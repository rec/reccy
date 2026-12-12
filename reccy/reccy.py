from __future__ import annotations

import threading
import time
from logging import Logger
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field, PrivateAttr

from .configuration import settings
from .errors import ReccyError
from .protocol import ipc, rpc
from .runtime import logging
from .services import controller, models, paths, renderers


class ErrorRecord(BaseModel, frozen=True):
    timestamp: float = Field(default_factory=time.time)
    message: str


class ReccyStatus(BaseModel):
    running: bool = False
    updated_at: float = Field(default_factory=time.time)
    errors: list[ErrorRecord] = Field(default_factory=list)


class MutableAttribute(BaseModel, frozen=True):
    address: str
    value: object


class Reccy(BaseModel, frozen=True):
    name: ClassVar[str]

    service_spec: ClassVar[models.ServiceSpec | None] = None
    settings_model: ClassVar[type[BaseModel] | None] = None
    status_model: ClassVar[type[ReccyStatus] | None] = None
    rpc_enabled: ClassVar[bool] = False
    rpc_role: ClassVar[str | None] = None
    rpc_request_timeout: ClassVar[float] = rpc.REQUEST_TIMEOUT
    logger_name: ClassVar[str | None] = None
    daemon_module: ClassVar[str | None] = None

    platform: models.Platform = Field(default_factory=paths.current_platform)
    home: Path = Field(default_factory=Path.home)

    _errors: list[ErrorRecord] = PrivateAttr(default_factory=list)
    _rpc_server: rpc.Server | None = PrivateAttr(default=None)
    _started: bool = PrivateAttr(default=False)
    _stopping: bool = PrivateAttr(default=False)
    _status_lock: threading.RLock = PrivateAttr(default_factory=threading.RLock)

    @property
    def logger(self) -> Logger:
        return logging.get_logger(self.logger_name or self.name)

    @property
    def paths(self) -> models.ServicePaths:
        if self.service_spec is None:
            raise ReccyError('service_spec is required for service paths')
        return paths.service_paths(self.service_spec, self.platform, self.home)

    @property
    def settings_path(self) -> Path:
        return self.home / '.config' / self.name / 'settings.json'

    @property
    def status_path(self) -> Path:
        if self.service_spec is not None:
            return self.paths.status
        return self.home / '.local/state' / self.name / 'status.json'

    @property
    def control_endpoint(self) -> Path | str:
        if self.service_spec is not None:
            return self.paths.control_endpoint
        if self.platform == models.Platform.windows:
            return rf'\\.\pipe\{self.name}'
        return self.home / '.local/state' / self.name / 'control.sock'

    @property
    def event_endpoint(self) -> Path | str:
        if self.service_spec is not None and self.paths.event_endpoint is not None:
            return self.paths.event_endpoint
        if self.platform == models.Platform.windows:
            return f'{self.control_endpoint}-events'
        return self.home / '.local/state' / self.name / 'events.sock'

    def load_settings(self) -> BaseModel:
        if self.settings_model is None:
            raise ReccyError('settings_model is required to load settings')
        return settings.load(self.settings_path, self.settings_model)

    def save_settings(self, value: BaseModel) -> None:
        if self.settings_model is None:
            raise ReccyError('settings_model is required to save settings')
        if not isinstance(value, self.settings_model):
            raise ReccyError(f'settings must be {self.settings_model.__name__}')
        settings.save(self.settings_path, value)

    def service_controller(self) -> controller.ServiceController:
        if self.service_spec is None:
            raise ReccyError('service_spec is required for service control')
        return controller.ServiceController(
            self.service_spec,
            self.platform,
            self.home,
            status_model=self.status_model or ReccyStatus,
        )

    def service_metadata(self, daemon_argv: list[str]) -> models.DaemonMetadata:
        return renderers.service_metadata(
            self.platform, self.daemon_module or self.name, daemon_argv, self.paths
        )

    def install_service(self, daemon_argv: list[str], *, manual: bool = False) -> None:
        self.service_controller().install(
            self.service_metadata(daemon_argv), manual=manual
        )

    def uninstall_service(self) -> None:
        self.service_controller().uninstall()

    def start_service(self) -> None:
        self.service_controller().start()

    def stop_service(self) -> None:
        self.service_controller().stop()

    def restart_service(self) -> None:
        self.service_controller().restart()

    def service_status(self) -> models.StatusResult:
        return self.service_controller().status()

    def start(self) -> None:
        if self._started:
            raise RuntimeError('Application is already started')
        if self._rpc_server is not None:
            raise RuntimeError('Finish closing the previous RPC server before restart')
        logging.configure()
        started = False
        try:
            self._stopping = False
            self._started = True
            self.on_started()
            if self.rpc_enabled:
                self._rpc_server = rpc.Server(
                    self.control_endpoint,
                    self.event_endpoint,
                    self.rpc_response,
                    role=self.rpc_role or self.name,
                    request_timeout=self.rpc_request_timeout,
                )
                self._rpc_server.start()
            self.publish_status()
            started = True
        finally:
            if not started:
                self._started = False
                if self._rpc_server is not None:
                    self._rpc_server.close()
                    self._rpc_server = None
                self.on_closed()

    def close(self) -> None:
        if not self._started and self._rpc_server is None:
            return
        self._stopping = True
        try:
            if self._started:
                self.on_stopping()
                self._started = False
                self.publish_status()
                self.publish_event('stopped')
        finally:
            self._started = False
            if self._rpc_server is not None:
                self._rpc_server.close()
                self._rpc_server = None
            self.on_closed()

    def rpc_response(
        self, request: rpc.Request, cancelled: threading.Event
    ) -> rpc.Result:
        if cancelled.is_set() or not self._started or self._stopping:
            return ipc.Error(type='error', message='application is not running')
        if request.command == 'status':
            return self.status_snapshot().model_dump(mode='json')
        if request.command == 'mutable_attributes':
            return {
                'attributes': [
                    attribute.model_dump(mode='json')
                    for attribute in self.mutable_attributes()
                ]
            }
        if request.command == 'set_attr':
            if (address := request.params.get('address')) is None:
                return ipc.Error(type='error', message='set_attr requires address')
            if not isinstance(address, str):
                return ipc.Error(
                    type='error', message='set_attr address must be a string'
                )
            if 'value' not in request.params:
                return ipc.Error(type='error', message='set_attr requires value')
            try:
                attribute = self.set_attr(address, request.params['value'])
            except ValueError as error:
                return ipc.Error(type='error', message=str(error))
            return attribute.model_dump(mode='json')
        return self.rpc_command(request, cancelled)

    def rpc_command(
        self, request: rpc.Request, cancelled: threading.Event
    ) -> rpc.Result:
        return ipc.Error(type='error', message=f'unknown command {request.command}')

    def status_snapshot(self) -> ReccyStatus:
        model = self.status_model or ReccyStatus
        with self._status_lock:
            return model(running=self._started, errors=self._errors.copy())

    def mutable_attributes(self) -> list[MutableAttribute]:
        return []

    def set_attr(self, address: str, value: object) -> MutableAttribute:
        raise ValueError(f'unknown mutable attribute {address}')

    def publish_status(self) -> None:
        if self.status_model is None:
            return
        with self._status_lock:
            status = self.status_snapshot()
            settings.save(self.status_path, status)
            self.publish_event('status', status=status.model_dump(mode='json'))

    def publish_event(self, name: str, **data: object) -> None:
        if self._rpc_server is not None:
            self._rpc_server.publish(name, **data)

    def publish_error(self, message: str) -> None:
        self.logger.error('%s', message)
        with self._status_lock:
            self._errors.append(ErrorRecord(message=message))
            del self._errors[:-1000]
            self.publish_status()
            self.publish_event('error', message=message)

    def on_started(self) -> None:
        pass

    def on_stopping(self) -> None:
        pass

    def on_closed(self) -> None:
        pass
