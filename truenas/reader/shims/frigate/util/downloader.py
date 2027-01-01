"""read.py downloads every model before this code is loaded."""

from typing import Any


class ModelDownloader:
    def __init__(self, **_: Any) -> None:
        raise FileNotFoundError("A model is missing")

    @staticmethod
    def mark_files_state(*_: Any) -> None: ...
