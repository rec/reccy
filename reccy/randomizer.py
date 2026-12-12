"""Random integer sequences with a minimum gap between repeated values."""

from bisect import insort
from collections import deque
from collections.abc import Iterator
from random import Random
from typing import Self

import pydantic


class Randomizer(pydantic.BaseModel):
    """Draw from range(n), optionally using every value once per cycle.

    The repeat interval applies across cycle boundaries as well as within them.
    Each iter() call keeps its own history and cycle. Supply a seeded Random
    on the model or iterator for reproducible draws.
    """

    n: int = pydantic.Field(gt=0, strict=True)
    dont_repeat_interval: int = pydantic.Field(
        default=None, strict=True, validate_default=True
    )
    use_all_before_repeating: bool = True
    random: Random | None = None

    def iter(self, random: Random | None = None) -> Iterator[int]:
        random = random or self.random or Random()
        n = self.n
        gap = self.dont_repeat_interval
        cycles = self.use_all_before_repeating
        if not cycles and not gap:
            while True:
                yield random.randrange(n)

        history: deque[int] = deque()
        available = list(range(n))
        drawn = 0
        while True:
            if cycles and drawn == n:
                blocked = set(history)
                available = [x for x in range(n) if x not in blocked]
                del blocked
                drawn = 0
            # Keep the same ascending candidate order for seeded sequences.
            value = available.pop(random.randrange(len(available)))
            if gap:
                if len(history) == gap:
                    expired = history.popleft()
                    # Only draws from the previous cycle can return this cycle.
                    if not cycles or drawn < gap:
                        insort(available, expired)
                history.append(value)
            if cycles:
                drawn += 1
            yield value

    @pydantic.field_validator('dont_repeat_interval', mode='before')
    @classmethod
    def resolve_interval(cls, value: object, info: pydantic.ValidationInfo) -> object:
        if value is None and 'n' in info.data:
            return info.data['n'] // 2
        return value

    @pydantic.model_validator(mode='after')
    def validate_interval(self) -> Self:
        if not 0 <= self.dont_repeat_interval < self.n:
            raise ValueError('dont_repeat_interval must satisfy 0 <= interval < n')
        return self

    model_config = pydantic.ConfigDict(arbitrary_types_allowed=True, frozen=True)
