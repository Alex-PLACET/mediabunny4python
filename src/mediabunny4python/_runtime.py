"""Lazy browser runtime detection; importing the package works on CPython."""

from typing import Any


def runtime_module() -> Any:
    try:
        import pyjs
    except ModuleNotFoundError as exc:
        if exc.name != "pyjs":
            raise
    else:
        return pyjs
    try:
        import pyodide.ffi  # noqa: F401
    except ModuleNotFoundError as exc:
        if exc.name not in ("pyodide", "pyodide.ffi"):
            raise
        raise RuntimeError(
            "mediabunny4python requires a browser running pyjs 7 or Pyodide"
        ) from None
    from . import _pyodide

    return _pyodide


def is_null(value: Any) -> bool:
    return value is None or type(value).__name__ in ("JSNull", "JsNull")


def to_bytes(value: Any) -> bytes:
    return bytes(runtime_module().to_py(value))
