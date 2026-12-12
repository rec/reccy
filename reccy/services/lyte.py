"""Shared lyte service identity."""

from pathlib import Path

from .spec import load

LYTE_SERVICE = load(Path(__file__).with_suffix('.toml'))
