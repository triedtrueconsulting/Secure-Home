"""Frigate shows its speed on a page. The reader measures its own."""

from typing import Any


class EventsPerSecond:
    def start(self) -> None: ...

    def update(self) -> None: ...

    def eps(self) -> float:
        return 0.0


class InferenceSpeed:
    def __init__(self, _: Any) -> None: ...

    def update(self, _: float) -> None: ...
