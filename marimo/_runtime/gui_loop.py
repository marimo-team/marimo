# Copyright 2026 Marimo. All rights reserved.
"""GUI toolkit event loop integration for the kernel.

The kernel's control loop is an asyncio loop; GUI toolkits like Qt only
repaint and react to input while *their* event loop runs. Instead of asking
every GUI library to hand-roll a `processEvents()` polling task, the kernel's
asyncio loop itself can be one that also services the toolkit — for Qt, via
`qasync`, which implements an asyncio event loop on top of a running
QApplication. See https://github.com/marimo-team/marimo/issues/1986.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from typing import TYPE_CHECKING, cast

from marimo import _loggers
from marimo._config.types import GuiEventLoopType
from marimo._dependencies.dependencies import DependencyManager

if TYPE_CHECKING:
    from collections.abc import Callable

LOGGER = _loggers.marimo_logger()

# Qt bindings qasync supports, in its own probe order.
QT_BINDINGS = ("PyQt5", "PyQt6", "PySide2", "PySide6")

# qasync's own mapping of the conventional QT_API environment variable. It
# must match qasync's exactly, or we could import a different binding than
# qasync then picks, loading two Qt bindings into one process.
_QT_API_TO_BINDING = {
    "pyqt5": "PyQt5",
    "pyqt6": "PyQt6",
    "pyqt": "PyQt6",
    "pyside6": "PySide6",
    "pyside2": "PySide2",
    "pyside": "PySide6",
}


def _try_import_qtcore(name: str) -> ImportError | None:
    """Import `name.QtCore`, returning the error instead of raising it.

    A bare `import PyQt5` false-positives on partial installs (a stray
    PyQt5-Qt5 wheel leaves an importable namespace package with no QtCore),
    so a binding only counts once its QtCore imports.
    """
    already_imported = name in sys.modules
    try:
        importlib.import_module(f"{name}.QtCore")
    except ImportError as e:
        if not already_imported:
            # The failed import leaves the parent package in sys.modules,
            # where qasync's sys.modules-based detection would pick it.
            sys.modules.pop(name, None)
        return e
    return None


def _import_qt_binding() -> str:
    """Import the Qt binding qasync will use and return its module name.

    Mirrors qasync's selection order, so that both agree: the `QT_API`
    environment variable (with no fallback, as in qasync), then an
    already-imported binding, then the first binding that imports cleanly.
    """
    qt_api = os.environ.get("QT_API", "").strip().lower()
    if qt_api:
        name = _QT_API_TO_BINDING.get(qt_api)
        if name is None:
            raise ImportError(
                f"QT_API={qt_api!r} is not one of "
                f"{', '.join(_QT_API_TO_BINDING)}"
            )
        error = _try_import_qtcore(name)
        if error is not None:
            raise ImportError(
                f"QT_API={qt_api!r} requests {name}, which failed to import"
            ) from error
        return name

    candidates = [name for name in QT_BINDINGS if name in sys.modules]
    candidates += [name for name in QT_BINDINGS if name not in candidates]
    last_error: ImportError | None = None
    for name in candidates:
        error = _try_import_qtcore(name)
        if error is None:
            return name
        # A binding that is installed but broken (e.g. a missing system
        # library) is more informative than one that is simply absent.
        if last_error is None or not isinstance(error, ModuleNotFoundError):
            last_error = error
    raise ModuleNotFoundError(
        "The 'qt' GUI event loop requires a Qt binding; install one with "
        "e.g. `pip install PySide6`."
    ) from last_error


def _require_display() -> None:
    """Fail cleanly where Qt would abort the process for lack of a display.

    On X11/Wayland platforms, creating a QApplication without a display
    calls abort(), which cannot be caught.
    """
    if sys.platform in ("win32", "darwin"):
        return
    if any(
        os.environ.get(var)
        for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")
    ):
        return
    raise RuntimeError(
        "no display is available (DISPLAY, WAYLAND_DISPLAY and "
        "QT_QPA_PLATFORM are all unset)"
    )


def make_gui_loop_factory(
    kind: GuiEventLoopType,
) -> Callable[[], asyncio.AbstractEventLoop]:
    """Return an asyncio loop factory that also runs `kind`'s event loop.

    The QApplication is created here rather than in the factory, so that
    any failure surfaces to the caller, which can fall back to a plain
    asyncio loop.
    """
    if kind != "qt":
        raise ValueError(
            f"Unsupported gui_event_loop {kind!r}; supported values: 'qt'"
        )
    _require_display()
    binding = _import_qt_binding()
    DependencyManager.qasync.require(
        why=f"to drive the {binding} event loop (runtime.gui_event_loop)"
    )
    import qasync  # type: ignore[import-not-found,import-untyped,unused-ignore]

    app = qasync.QApplication.instance()
    if app is None:
        app = qasync.QApplication([sys.executable])
    # The Qt loop *is* the kernel's loop: closing the last window (which
    # quits the QApplication by default) must not stop the kernel.
    app.setQuitOnLastWindowClosed(False)

    def factory() -> asyncio.AbstractEventLoop:
        loop = qasync.QEventLoop(app, set_running_loop=False)
        LOGGER.debug("Created qasync event loop over %s", binding)
        return cast(asyncio.AbstractEventLoop, loop)

    return factory


def maybe_gui_loop_factory(
    kind: GuiEventLoopType | None,
    *,
    owns_process: bool,
    fallback: Callable[[], asyncio.AbstractEventLoop] | None,
) -> Callable[[], asyncio.AbstractEventLoop] | None:
    """Resolve `runtime.gui_event_loop` to a loop factory, if configured.

    A misconfigured or missing GUI toolkit must not prevent the kernel from
    starting, so failures fall back to `fallback` with an error logged.
    """
    if kind is None:
        return fallback
    if not owns_process:
        # GUI toolkits require the process's main thread, which the kernel
        # only has when it runs in its own process.
        LOGGER.warning(
            "runtime.gui_event_loop is ignored when the kernel does not run "
            "in its own process (e.g. with `marimo run`)."
        )
        return fallback
    try:
        return make_gui_loop_factory(kind)
    except Exception as e:
        reason = f"{e} ({e.__cause__})" if e.__cause__ else str(e)
        LOGGER.error(
            "Failed to set up the %r GUI event loop; "
            "falling back to the default event loop: %s",
            kind,
            reason,
        )
        return fallback
