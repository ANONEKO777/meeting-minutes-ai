"""Finding what happens at a time, among things that may overlap."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from typing import Generic, Protocol, TypeVar


class Timed(Protocol):
    @property
    def start_ms(self) -> int: ...

    @property
    def end_ms(self) -> int: ...


T = TypeVar("T", bound=Timed)


def overlap_ms(a: Timed, b: Timed) -> int:
    return max(0, min(a.end_ms, b.end_ms) - max(a.start_ms, b.start_ms))


class Timeline(Generic[T]):
    def __init__(self, items: Iterable[T]) -> None:
        self.items: Sequence[T] = sorted(items, key=lambda item: (item.start_ms, item.end_ms))
        self._starts = [item.start_ms for item in self.items]
        self._longest = max((item.end_ms - item.start_ms for item in self.items), default=0)

    def between(self, start_ms: int, end_ms: int) -> list[T]:
        """The items that share any time with `start_ms`..`end_ms`, in order."""
        first = bisect_left(self._starts, start_ms - self._longest)
        last = bisect_left(self._starts, end_ms)
        return [item for item in self.items[first:last] if item.end_ms > start_ms]
