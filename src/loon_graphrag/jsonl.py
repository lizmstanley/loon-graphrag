"""Read JSON Lines files: chunk files and the reference data."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

type Row = dict[str, Any]


class JsonlFieldError(ValueError):
    """jsonl: a row lacks a field or holds the wrong type."""

    def __init__(self, path: Path, line: int, field: str) -> None:
        super().__init__(f"jsonl: {path.name} line {line}: bad or missing field {field!r}")
        self.path = path
        self.line = line
        self.field = field


def read_rows(path: Path) -> Iterator[tuple[int, Row]]:
    """
    @param path: a JSON Lines file.
    @returns each non-blank line's 1-based number and parsed object.
    """
    with path.open(encoding="utf-8") as file:
        for number, line in enumerate(file, start=1):
            if line.strip():
                yield number, json.loads(line)


def field[T](path: Path, line: int, row: Row, name: str, kind: type[T]) -> T:
    """
    @returns row[name] when it is a `kind`.
    @raises JsonlFieldError: the field is missing or of another type.
    """
    value = row.get(name)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise JsonlFieldError(path, line, name)
    return value


def optional_field[T](path: Path, line: int, row: Row, name: str, kind: type[T]) -> T | None:
    """
    @returns row[name] when it is a `kind`, or None when it is null or missing.
    @raises JsonlFieldError: the field holds another type.
    """
    return None if row.get(name) is None else field(path, line, row, name, kind)
