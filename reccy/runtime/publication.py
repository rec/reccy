"""Bounded publication of replaceable snapshots outside an owner's work loop."""

import logging
import threading
from collections import deque
from collections.abc import Callable

from ..errors import ReccyError

LOGGER = logging.getLogger(__name__)


class LatestPublisher[T]:
    """Keep at most one waiting snapshot; a blocked writer never blocks publish.

    close() drains the last snapshot within its deadline, returning False if the
    writer remains blocked. The daemon worker owns all calls to the writer.
    Durable events must not use this lossy publisher.
    """

    def __init__(self, write: Callable[[T], None], *, name: str) -> None:
        self.write = write
        self.error: OSError | ReccyError | ValueError | None = None
        self.pending: deque[T] = deque(maxlen=1)
        self.closed = False
        self.condition = threading.Condition()
        self.thread = threading.Thread(target=self._run, daemon=True, name=name)

    def publish(self, value: T) -> None:
        with self.condition:
            if not self.closed:
                if self.thread.ident is None:
                    self.thread.start()
                self.pending.append(value)
                self.condition.notify()

    def close(self, timeout: float = 1.0) -> bool:
        with self.condition:
            self.closed = True
            self.condition.notify()
        if self.thread.ident is not None:
            self.thread.join(timeout)
        return not self.thread.is_alive()

    def _run(self) -> None:
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or bool(self.pending))
                    if not self.pending:
                        return
                    value = self.pending.popleft()
                self.write(value)
        except (OSError, ReccyError, ValueError) as error:
            self.error = error
            LOGGER.error('Snapshot publication failed: %s', error)
        finally:
            with self.condition:
                self.closed = True
                self.pending.clear()
