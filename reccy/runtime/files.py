"""Atomic publication for writers that require an output path."""

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel


def write_record(path: Path, value: BaseModel) -> None:
    """Publish a complete UTF-8 JSON record, retaining all fields."""
    with atomic_output(path, sync=True) as temporary:
        temporary.write_bytes((value.model_dump_json() + '\n').encode())


@contextmanager
def atomic_output(path: Path, *, sync: bool = False) -> Generator[Path]:
    """Publish a completed sibling temporary file; concurrent last replacement wins.

    Create missing parent directories. Writers must close their handles before
    leaving the context. sync fsyncs file contents, not the parent directory.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        dir=path.parent, prefix=f'.{path.stem}-', suffix=path.suffix, delete=False
    ) as file:
        temporary = Path(file.name)
    try:
        yield temporary
        if sync:
            with temporary.open('r+b') as file:
                os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
