"""Importability, runtime selection and bundled-module lifetime checks."""

import asyncio
import builtins
import sys
import types
from types import SimpleNamespace as NS

import pytest

import mediabunny4python
from mediabunny4python import _runtime, media


def test_runtime_requires_browser_only_when_used(monkeypatch):
    info = mediabunny4python.MediaInfo(0, None, None)
    assert info.video is None
    monkeypatch.setitem(sys.modules, "pyjs", None)
    monkeypatch.setitem(sys.modules, "pyodide", None)
    with pytest.raises(RuntimeError, match="pyjs 7 or Pyodide"):
        _runtime.runtime_module()


def test_runtime_prefers_pyjs_and_falls_back_to_pyodide(monkeypatch):
    pyjs = NS()
    monkeypatch.setitem(sys.modules, "pyjs", pyjs)
    assert _runtime.runtime_module() is pyjs
    monkeypatch.setitem(sys.modules, "pyjs", None)
    pyodide = types.ModuleType("pyodide")
    ffi = types.ModuleType("pyodide.ffi")
    pyodide.ffi = ffi
    monkeypatch.setitem(sys.modules, "pyodide", pyodide)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    adapter = NS()
    monkeypatch.setitem(sys.modules, "mediabunny4python._pyodide", adapter)
    monkeypatch.setattr(mediabunny4python, "_pyodide", adapter, raising=False)
    assert _runtime.runtime_module() is adapter


def test_installed_runtime_import_errors_are_not_hidden(monkeypatch):
    original = builtins.__import__

    def fail(name, *args, **kwargs):
        if name == "pyjs":
            raise ModuleNotFoundError("missing internal dependency", name="internal_dependency")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail)
    with pytest.raises(ModuleNotFoundError, match="missing internal dependency"):
        _runtime.runtime_module()


@pytest.mark.parametrize("fails", [False, True])
def test_load_shares_initialization_and_revokes_url(tmp_path, monkeypatch, fails):
    (tmp_path / "_mediabunny.mjs").write_text("export const version = 1;")
    revoked = []
    imports = []
    namespace = object()

    async def run_js(code):
        imports.append(code)
        await asyncio.sleep(0)
        if fails:
            raise ValueError("bad module")
        return namespace

    runtime = NS(
        to_js=lambda value: value,
        run_js=run_js,
        js=NS(
            Blob=NS(new=lambda *args: object()),
            URL=NS(createObjectURL=lambda blob: "blob:local", revokeObjectURL=revoked.append),
        ),
    )
    monkeypatch.setattr(media, "runtime_module", lambda: runtime)
    monkeypatch.setattr(media, "files", lambda package: tmp_path)
    monkeypatch.setattr(media, "_module", None)
    monkeypatch.setattr(media, "_load_lock", asyncio.Lock())

    async def run():
        if fails:
            with pytest.raises(ValueError, match="bad module"):
                await media.load()
            assert media._module is None
        else:
            assert await asyncio.gather(media.load(), media.load()) == [namespace, namespace]
            assert await media.load() is namespace

    asyncio.run(run())
    assert len(imports) == 1
    assert revoked == ["blob:local"]
