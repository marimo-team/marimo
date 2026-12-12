from __future__ import annotations

import asyncio
import importlib.machinery
import sys
import types
from typing import TYPE_CHECKING

import pytest

from marimo._runtime import gui_loop
from marimo._runtime.gui_loop import maybe_gui_loop_factory
from marimo._runtime.runtime import _asyncio_run

if TYPE_CHECKING:
    from pathlib import Path

    from marimo._config.types import GuiEventLoopType

FAKE_BINDING = "PySide6"


@pytest.fixture(autouse=True)
def _qt_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate from the developer's environment: no binding is forced, and a
    # display is available unless a test removes it.
    monkeypatch.delenv("QT_API", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")


def _install_fake_binding(
    monkeypatch: pytest.MonkeyPatch, name: str = FAKE_BINDING
) -> types.ModuleType:
    binding = types.ModuleType(name)
    qtcore = types.ModuleType(f"{name}.QtCore")
    monkeypatch.setitem(sys.modules, name, binding)
    monkeypatch.setitem(sys.modules, f"{name}.QtCore", qtcore)
    return binding


def _install_fake_qasync(
    monkeypatch: pytest.MonkeyPatch,
) -> types.ModuleType:
    qasync = types.ModuleType("qasync")
    # a real ModuleSpec so importlib.util.find_spec (DependencyManager.has)
    # sees the injected module as installed
    qasync.__spec__ = importlib.machinery.ModuleSpec("qasync", loader=None)

    class FakeQApplication:
        _instance: FakeQApplication | None = None

        def __init__(self, argv: list[str]) -> None:
            self.argv = argv
            self.quit_on_last_window_closed = True
            FakeQApplication._instance = self

        @classmethod
        def instance(cls) -> FakeQApplication | None:
            return cls._instance

        def setQuitOnLastWindowClosed(self, value: bool) -> None:
            self.quit_on_last_window_closed = value

    class FakeQEventLoop(asyncio.SelectorEventLoop):
        def __init__(
            self, app: FakeQApplication, set_running_loop: bool = False
        ) -> None:
            super().__init__()
            # the factory must not use qasync's deprecated auto-set behavior
            assert set_running_loop is False
            self.app = app

    setattr(qasync, "QApplication", FakeQApplication)  # noqa: B010
    setattr(qasync, "QEventLoop", FakeQEventLoop)  # noqa: B010
    monkeypatch.setitem(sys.modules, "qasync", qasync)
    return qasync


def test_unsupported_kind_raises() -> None:
    with pytest.raises(ValueError, match="Unsupported gui_event_loop"):
        gui_loop.make_gui_loop_factory("tk")  # type: ignore[arg-type]


def test_no_binding_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", ())
    with pytest.raises(ModuleNotFoundError, match="requires a Qt binding"):
        gui_loop.make_gui_loop_factory("qt")


def test_partial_binding_install_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An importable binding package without QtCore (e.g. the namespace left
    # behind by a PyQt5-Qt5 wheel) must not satisfy the probe.
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", ("PartialQt",))
    monkeypatch.setitem(
        sys.modules, "PartialQt", types.ModuleType("PartialQt")
    )
    with pytest.raises(ModuleNotFoundError, match="requires a Qt binding"):
        gui_loop.make_gui_loop_factory("qt")


def test_failed_probe_does_not_pollute_sys_modules(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Probing `import PartialQt.QtCore` imports the parent package as a side
    # effect; if a partial install (a bare namespace directory) stays in
    # sys.modules, qasync's own sys.modules-based detection picks it and
    # crashes. The probe must clean up what it imported.
    (tmp_path / "PartialQt").mkdir()  # importable namespace pkg, no QtCore
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", ("PartialQt", FAKE_BINDING))
    _install_fake_binding(monkeypatch)
    _install_fake_qasync(monkeypatch)

    gui_loop.make_gui_loop_factory("qt")
    assert "PartialQt" not in sys.modules


def test_factory_builds_qasync_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    qasync = _install_fake_qasync(monkeypatch)

    factory = gui_loop.make_gui_loop_factory("qt")
    loop = factory()
    try:
        assert isinstance(loop, qasync.QEventLoop)
        assert loop.app is qasync.QApplication.instance()
        # closing the last window must not stop the kernel's loop
        assert loop.app.quit_on_last_window_closed is False
        # the loop is a real asyncio loop: it can run a coroutine
        assert loop.run_until_complete(asyncio.sleep(0, result=42)) == 42
    finally:
        loop.close()

    # a second loop reuses the existing QApplication
    app = qasync.QApplication.instance()
    loop = factory()
    try:
        assert loop.app is app
    finally:
        loop.close()


def _fallback() -> asyncio.AbstractEventLoop:
    raise AssertionError("only compared by identity")


def _resolve(
    kind: GuiEventLoopType | None, *, owns_process: bool = True
) -> object:
    return maybe_gui_loop_factory(
        kind, owns_process=owns_process, fallback=_fallback
    )


def test_resolve_unset_returns_fallback() -> None:
    assert _resolve(None) is _fallback


def test_resolve_ignored_without_own_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    _install_fake_qasync(monkeypatch)
    assert _resolve("qt", owns_process=False) is _fallback


def test_resolve_failure_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    # missing toolkit must not prevent the kernel from starting
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", ())
    assert _resolve("qt") is _fallback


def test_resolve_qapplication_failure_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The QApplication is created while resolving, not when the loop is
    # built, so that its failures fall back instead of killing the kernel.
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    qasync = _install_fake_qasync(monkeypatch)

    def broken_init(self: object, argv: list[str]) -> None:
        del self, argv
        raise RuntimeError("could not create QApplication")

    monkeypatch.setattr(qasync.QApplication, "__init__", broken_init)
    assert _resolve("qt") is _fallback


@pytest.mark.skipif(
    sys.platform in ("win32", "darwin"),
    reason="only X11/Wayland platforms need a display variable",
)
def test_resolve_without_display_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Qt aborts the process when it cannot connect to a display, so this
    # must be caught before a QApplication is created.
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    qasync = _install_fake_qasync(monkeypatch)
    with pytest.raises(RuntimeError, match="no display"):
        gui_loop.make_gui_loop_factory("qt")
    assert _resolve("qt") is _fallback
    assert qasync.QApplication.instance() is None


def test_resolve_returns_gui_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    qasync = _install_fake_qasync(monkeypatch)
    factory = maybe_gui_loop_factory("qt", owns_process=True, fallback=None)
    assert factory is not None
    loop = factory()
    try:
        assert isinstance(loop, qasync.QEventLoop)
    finally:
        loop.close()


@pytest.mark.parametrize(
    ("qt_api", "expected"),
    [("pyside6", "PySide6"), ("PyQt6", "PyQt6"), ("pyqt", "PyQt6")],
)
def test_qt_api_selects_binding(
    monkeypatch: pytest.MonkeyPatch, qt_api: str, expected: str
) -> None:
    # QT_API wins over an already-imported binding, matching qasync, which
    # would otherwise load a second binding into the process.
    monkeypatch.setenv("QT_API", qt_api)
    _install_fake_binding(monkeypatch, "PyQt5")
    _install_fake_binding(monkeypatch, expected)
    assert gui_loop._import_qt_binding() == expected


def test_qt_api_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_API", "pyside6")
    monkeypatch.setitem(sys.modules, "PySide6", None)
    _install_fake_binding(monkeypatch, "PyQt5")
    with pytest.raises(ImportError, match="QT_API='pyside6' requests"):
        gui_loop._import_qt_binding()


def test_qt_api_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_API", "tk")
    with pytest.raises(ImportError, match="QT_API='tk' is not one of"):
        gui_loop._import_qt_binding()


def test_broken_binding_error_is_chained(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # An installed binding whose native libraries fail to load must not be
    # reported as merely missing.
    pkg = tmp_path / "BrokenQt"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "QtCore.py").write_text(
        "raise ImportError('libGL.so.1: cannot open shared object file')"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", ("BrokenQt", "AbsentQt"))
    with pytest.raises(ModuleNotFoundError) as excinfo:
        gui_loop._import_qt_binding()
    assert "libGL" in str(excinfo.value.__cause__)


def test_asyncio_run_with_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    # the kernel entrypoint must run its coroutine on the factory's loop on
    # every supported Python version
    monkeypatch.setattr(gui_loop, "QT_BINDINGS", (FAKE_BINDING,))
    _install_fake_binding(monkeypatch)
    qasync = _install_fake_qasync(monkeypatch)
    factory = gui_loop.make_gui_loop_factory("qt")
    ran_on: list[asyncio.AbstractEventLoop] = []

    async def main() -> None:
        ran_on.append(asyncio.get_running_loop())

    _asyncio_run(main(), factory)
    assert len(ran_on) == 1
    assert isinstance(ran_on[0], qasync.QEventLoop)
