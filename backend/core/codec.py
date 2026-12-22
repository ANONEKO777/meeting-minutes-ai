"""The shapes of `model.py` as JSON, checked where they enter: files and HTTP bodies."""

from __future__ import annotations

from functools import cache
from typing import Any, TypeVar

from pydantic import TypeAdapter, ValidationError

from backend.core.model import SCHEMA_VERSION

T = TypeVar("T")


@cache
def _adapter(shape: Any) -> TypeAdapter[Any]:
    return TypeAdapter(shape)


def parse(shape: type[T], data: bytes) -> T:
    """Raises `ValueError` when `data` is not JSON or not of this shape."""
    return _adapter(shape).validate_json(data, strict=True)


def to_json(value: object) -> Any:
    return _adapter(type(value)).dump_python(value, mode="json")


def document(value: object) -> bytes:
    """What a file of the meeting folder holds: the fields of `value` and the version."""
    fields: dict[str, Any] = {"schema_version": SCHEMA_VERSION, **to_json(value)}
    return _adapter(dict[str, Any]).dump_json(fields, indent=1)


def explain(exc: ValueError) -> str:
    """The first thing wrong, for a log or a developer. Never the values themselves, which are
    what was said in a meeting."""
    if isinstance(exc, ValidationError):
        first = exc.errors(include_input=False, include_url=False)[0]
        return f"{'.'.join(str(part) for part in first['loc'])}: {first['type']}"
    return type(exc).__name__
