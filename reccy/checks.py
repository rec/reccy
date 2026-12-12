"""Evaluate one operation against a snapshot of check results."""

from enum import StrEnum, auto
from typing import Annotated, Self

from pydantic import BaseModel, Field, model_validator


class Outcome(StrEnum):
    """What the provider established about a condition."""

    passed = auto()
    failed = auto()
    unknown = auto()
    skipped = auto()


class Result(BaseModel, frozen=True, extra='forbid'):
    """One observation, independent of which operations require it."""

    key: str = Field(min_length=1)
    outcome: Outcome
    detail: str = Field(min_length=1)


class Report(BaseModel, frozen=True, extra='forbid'):
    """Treat supplied results as advisory unless their keys are required.

    Missing required results appear as unknown after the supplied results.
    Treat both lists as snapshots once the report has been constructed.
    """

    results: list[Result]
    required: list[Annotated[str, Field(min_length=1)]]

    @property
    def failures(self) -> list[Result]:
        """Required checks that did not pass."""
        required = set(self.required)
        return [
            r for r in self.results if r.outcome != Outcome.passed and r.key in required
        ] + self._missing_results()

    @property
    def warnings(self) -> list[Result]:
        """Advisory checks that did not pass."""
        required = set(self.required)
        return [
            r
            for r in self.results
            if r.outcome != Outcome.passed and r.key not in required
        ]

    @property
    def ok(self) -> bool:
        """Whether every required check passed."""
        return not self.failures

    @model_validator(mode='after')
    def _complete_results(self) -> Self:
        if not self.results and not self.required:
            raise ValueError('A report needs at least one check')
        keys = {r.key for r in self.results}
        if len(keys) != len(self.results):
            raise ValueError('Duplicate result key')
        if len(set(self.required)) != len(self.required):
            raise ValueError('Duplicate required key')
        self.results.extend(self._missing_results())
        return self

    def _missing_results(self) -> list[Result]:
        keys = {r.key for r in self.results}
        return [
            Result(key=k, outcome=Outcome.unknown, detail='No result supplied')
            for k in self.required
            if k not in keys
        ]
