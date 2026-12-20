"""The small runtime surface needed by MediaBunny, implemented on Pyodide."""

from typing import Any

import js
from pyodide.code import run_js
from pyodide.ffi import JsProxy as JSProxy
from pyodide.ffi import create_proxy
from pyodide.ffi import to_js as _to_js

__all__ = ["JSProxy", "create_proxy", "js", "run_js", "to_js", "to_py"]


def to_js(value: Any) -> Any:
    return _to_js(value, dict_converter=js.Object.fromEntries, create_pyproxies=False)


def to_py(value: Any) -> Any:
    return value.to_py() if isinstance(value, JSProxy) else value
