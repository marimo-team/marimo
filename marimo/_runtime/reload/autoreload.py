# Copyright 2026 Marimo. All rights reserved.
"""Module reloader

In addition to reloading modules, the reloader also patches instances
of reloaded objects with their code.

Based on the autoreload extension from the IPython project (BSD-3 Clause).
"""

from __future__ import annotations

import functools
import gc
import io
import modulefinder
import os
import sys
import sysconfig
import threading
import traceback
import types
import warnings
import weakref
from dataclasses import dataclass
from importlib import reload
from importlib.util import resolve_name, source_from_cache
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from marimo import _loggers
from marimo._ast.cell import CellImpl
from marimo._messaging.tracebacks import write_traceback
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from collections.abc import Callable

LOGGER = _loggers.marimo_logger()

func_attrs = [
    "__code__",
    "__defaults__",
    "__doc__",
    "__closure__",
    "__globals__",
    "__dict__",
]

M = TypeVar("M", bound=types.ModuleType)
T = TypeVar("T")


@dataclass
class ModuleMTime:
    name: str
    mtime: float


# (module-name, name) -> weakref, for replacing old code objects
OldObjectsMapping = dict[
    tuple[str, str], list[weakref.ref]  # type:ignore[type-arg]
]


# Compat with cmodules in Python < 3.10
def safe_getattr(obj: M, attr: str, default: T | None = None) -> T | None:
    try:
        return getattr(obj, attr, default)
    except ModuleNotFoundError:
        return default


def safe_hasattr(obj: M, attr: str) -> bool:
    try:
        return hasattr(obj, attr)
    except ModuleNotFoundError:
        return False


@functools.cache
def _non_user_module_roots() -> tuple[str, ...]:
    """Filesystem prefixes that hold stdlib + site-packages modules.

    Each entry is normalized and terminated with a separator so that a raw
    prefix check on a normalized path matches whole directory boundaries
    (e.g. `/usr/lib/python3.13/` does not match `/usr/lib/python3.13-mine/`).
    """
    roots: set[str] = set()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        p = sysconfig.get_path(key)
        if p:
            roots.add(p)
    # Fallback for builds where sysconfig's stdlib path is missing or
    # differs from the runtime location of the stdlib.
    roots.add(os.path.dirname(os.__file__))

    normalized: set[str] = set()
    for r in roots:
        n = os.path.normcase(os.path.realpath(r))
        if not n.endswith(os.sep):
            n += os.sep
        normalized.add(n)
    return tuple(normalized)


@functools.cache
def _normalized_path(f: str) -> str:
    """Return normcase(realpath(f)), cached to avoid repeated filesystem syscalls.

    os.path.realpath resolves symlinks via filesystem syscalls for every path
    component. Caching by the raw __file__ string is safe because a given path
    always resolves to the same real path within a process lifetime.
    """
    return os.path.normcase(os.path.realpath(f))


def is_user_module(module: types.ModuleType) -> bool:
    """True for modules whose source lives outside stdlib/site-packages.

    Editable installs (e.g. `pip install -e .`) point `__file__` at the
    source tree, so they are correctly classified as user code. Modules
    without a `__file__` (builtins, frozen, namespace packages) are not.
    """
    f = safe_getattr(module, "__file__", None)
    if not f:
        return False
    return not _normalized_path(f).startswith(_non_user_module_roots())


def modules_imported_by_cell(
    cell: CellImpl, sys_modules: dict[str, types.ModuleType]
) -> set[str]:
    """Get the modules imported by a cell"""
    modules = set()
    for import_data in cell.imports:
        if import_data.module in sys_modules:
            modules.add(import_data.module)
        if import_data.imported_symbol in sys_modules:
            # The imported symbol may or may not be a module, which
            # is why we check if it's in sys.modules
            #
            # e.g., from a import b
            #
            # a.b could be a module, but it could also be a function, ...
            modules.add(import_data.imported_symbol)
    return modules


class _ImportFinder(modulefinder.ModuleFinder):
    def __init__(self, excludes: set[str], package: str | None) -> None:
        super().__init__(excludes=excludes)
        self.explicit_imports: set[str] = set()
        self._package = package

    def determine_parent(
        self, caller: modulefinder.Module | None, level: int = -1
    ) -> modulefinder.Module | None:
        # run_script() names the scanned module "__main__", so its relative
        # imports have to be resolved against its real package.
        if (
            level > 0
            and self._package
            and caller is not None
            and caller.__name__ == "__main__"  # type: ignore[attr-defined]
        ):
            parent = resolve_name("." * level, self._package)
            self.import_hook(parent)
            return self.modules[parent]
        return super().determine_parent(caller, level)

    def _safe_import_hook(
        self,
        name: str,
        caller: modulefinder.Module | None,
        fromlist: list[str] | None,
        level: int = -1,
    ) -> None:
        # ModuleFinder.modules also includes parents loaded implicitly for
        # dotted imports. Record the requested names before that distinction
        # is lost, including "from pkg import child".
        try:
            super()._safe_import_hook(name, caller, fromlist, level)  # type: ignore[misc]
            parent = (
                self.determine_parent(caller, level) if level > 0 else None
            )
        except (ImportError, AttributeError):
            # ModuleFinder raises AttributeError on namespace packages. Skip
            # the import so the rest of the module is still scanned.
            return
        if parent is not None:
            name = f"{parent.__name__}.{name}"  # type: ignore[attr-defined]
        if fromlist:
            self.explicit_imports.update(f"{name}.{item}" for item in fromlist)
        else:
            self.explicit_imports.add(name)


@dataclass(frozen=True)
class ModuleDependency:
    filename: str | None
    explicit: bool


class ModuleDependencyFinder:
    def __init__(self) -> None:
        # __file__ ->
        self._module_dependencies: dict[str, dict[str, ModuleDependency]] = {}
        self._failed_module_filenames: set[str] = set()

    def find_dependencies(
        self, module: types.ModuleType, excludes: set[str]
    ) -> dict[str, ModuleDependency]:
        if not hasattr(module, "__file__") or module.__file__ is None:
            return {}

        file = module.__file__
        if module.__file__ in self._failed_module_filenames:
            return {}

        if file in self._module_dependencies:
            return self._module_dependencies[file]

        spec = safe_getattr(module, "__spec__")
        finder = _ImportFinder(
            excludes=excludes, package=getattr(spec, "parent", None)
        )
        try:
            with warnings.catch_warnings():
                # We temporarily ignore warnings to avoid spamming the console,
                # since the watcher runs in a loop
                warnings.simplefilter("ignore")
                finder.run_script(module.__file__)
        except SyntaxError:
            # user introduced a syntax error, maybe; still check if the
            # module itself has been modified
            return {}
        except Exception:
            # some modules like numpy fail when called with run_script;
            # run_script takes a long time before failing on them, so
            # don't try to analyze them again
            self._failed_module_filenames.add(file)
            return {}
        else:
            dependencies = {
                name: ModuleDependency(
                    filename=getattr(found, "__file__", None),
                    explicit=name in finder.explicit_imports,
                )
                for name, found in finder.modules.items()
            }
            self._module_dependencies[file] = dependencies
            return dependencies

    def cached(self, module: types.ModuleType) -> bool:
        if not hasattr(module, "__file__") or module.__file__ is None:
            return False

        return module.__file__ in self._module_dependencies

    def evict_from_cache(self, module: types.ModuleType) -> None:
        file = module.__file__
        if file is None:
            return
        # Each scan includes transitive imports. Editing a dependency can
        # change which packages the importer depends on.
        for root, dependencies in list(self._module_dependencies.items()):
            if root == file or any(
                dep.filename == file for dep in dependencies.values()
            ):
                del self._module_dependencies[root]


class ModuleReloader:
    """Thread-safe module reloader."""

    def __init__(self) -> None:
        # Modules that failed to reload: {module: mtime-on-failed-reload, ...}
        self.failed: dict[str, float] = {}
        # For replacing old code objects
        self.old_objects: OldObjectsMapping = {}
        # module-name -> mtime (module modification timestamps)
        self.modules_mtimes: dict[str, float] = {}
        # set of modules names known to be stale but haven't been reloaded
        self.stale_modules: set[str] = set()
        # for thread-safety
        self.lock = threading.RLock()
        # Bumped once per reload pass, even one that fails.
        self.reload_generation = 0
        # cell -> (generation, ordinal) of its last run.
        self._cell_runs: dict[CellId_t, tuple[int, int]] = {}
        self._run_counter = 0
        # source path -> (mtime, generation) of its last successful reload
        self._reloaded_sources: dict[str, tuple[float, int]] = {}
        self._module_dependency_finder = ModuleDependencyFinder()
        # modname -> cached `__file__` for modules classified as non-user.
        # Populated by every `check()` call (memoizing `is_user_module`);
        # consumed only when `skip_non_user_modules=True`. Stored value is
        # used to invalidate the entry if `sys.modules[modname]` is later
        # rebound to a module with a different `__file__` (e.g. a user
        # module shadowing an installed package).
        self._skip: dict[str, str | None] = {}

        # module name -> mtime last seen by the module watcher
        self.watcher_modules_mtimes: dict[str, float] = {}

        # Timestamp existing modules
        self.check_for_watcher(modules=sys.modules)

    def filename_and_mtime(
        self, module: types.ModuleType
    ) -> ModuleMTime | None:
        if not safe_hasattr(module, "__file__") or module.__file__ is None:
            return None

        if getattr(module, "__name__", None) in [
            None,
            "__mp_main__",
            "__main__",
            "sys",
            "builtins",
        ]:
            # we cannot reload(__main__) or reload(__mp_main__);
            # Python advises against reloading sys and builtins
            return None

        filename = module.__file__
        _, ext = os.path.splitext(filename)

        if ext.lower() == ".py":
            py_filename = filename
        else:
            try:
                py_filename = source_from_cache(filename)
            except ValueError:
                return None

        try:
            pymtime = os.stat(py_filename).st_mtime
        except OSError:
            return None
        return ModuleMTime(py_filename, pymtime)

    def record_cell_run(self, cell_id: CellId_t) -> None:
        """Record a run of `cell_id` under the current generation."""
        with self.lock:
            self._run_counter += 1
            self._cell_runs[cell_id] = (
                self.reload_generation,
                self._run_counter,
            )

    def forget_cell(self, cell_id: CellId_t) -> None:
        """Drop the run record of a cell that left the graph."""
        with self.lock:
            self._cell_runs.pop(cell_id, None)

    def cell_ran_at_or_after(self, cell_id: CellId_t, generation: int) -> bool:
        """Whether `cell_id` last ran under `generation` or a later one."""
        with self.lock:
            return self._cell_runs.get(cell_id, (0, 0))[0] >= generation

    def cell_ran_after(self, cell_id: CellId_t, other: CellId_t) -> bool:
        """Whether the last run of `cell_id` came after the last run of
        `other`. False when either cell has no recorded run."""
        with self.lock:
            run = self._cell_runs.get(cell_id)
            other_run = self._cell_runs.get(other)
            return (
                run is not None
                and other_run is not None
                and run[1] > other_run[1]
            )

    def required_generation(self, module: types.ModuleType) -> int:
        """The generation a cell must have run under to hold the source of
        `module` now on disk."""
        with self.lock:
            module_mtime = self.filename_and_mtime(module)
            if module_mtime is None:
                return self.reload_generation + 1
            reloaded = self._reloaded_sources.get(module_mtime.name)
            if reloaded is None or reloaded[0] != module_mtime.mtime:
                return self.reload_generation + 1
            return reloaded[1]

    def cell_uses_stale_modules(self, cell: CellImpl) -> bool:
        with self.lock:
            return bool(
                self.stale_modules
                & modules_imported_by_cell(cell, sys.modules)
            )

    def check(
        self,
        modules: dict[str, types.ModuleType],
        reload: bool,
        *,
        skip_non_user_modules: bool = False,
    ) -> set[types.ModuleType]:
        """Check timestamps of modules, optionally reload them.

        Also patches existing objects with hot-reloaded ones.

        When `skip_non_user_modules` is True, modules whose `__file__` is
        under stdlib/site-packages are skipped — intended for the per-cell
        hot path. The background `ModuleWatcher` leaves it False so it still
        stats every module on its 1s loop, which is what keeps edits inside
        installed packages detectable. Both paths populate the same skip
        cache, so the hot path benefits from classifications the watcher
        has already done.

        Returns a set of modules that were found to have been modified.
        """
        return self._check(
            modules,
            reload=reload,
            skip_non_user_modules=skip_non_user_modules,
            for_watcher=False,
        )

    def _check(
        self,
        modules: dict[str, types.ModuleType],
        *,
        reload: bool,
        skip_non_user_modules: bool,
        for_watcher: bool,
    ) -> set[types.ModuleType]:

        # module watcher thread and kernel thread might try to use the
        # reloader at the same time, but reloader mutates state
        #
        # Holds a lock because this method modifies stale_modules
        # and also iterates over it
        with self.lock:
            modified_modules: set[types.ModuleType] = set()
            # materialize the module keys, since we'll be reloading while
            # iterating
            for modname in list(modules.keys()):
                m = modules.get(modname, None)
                if m is None:
                    continue
                # Classify (memoized via `_skip`). The hot path uses the
                # cache to short-circuit; the watcher always falls through
                # to the stat check so that edits inside installed packages
                # are still picked up. The cached entry stores `__file__`,
                # so a module rebound to a new location gets reclassified.
                current_file = safe_getattr(m, "__file__", None)
                if modname in self._skip:
                    if self._skip[modname] == current_file:
                        is_non_user = True
                    else:
                        # Rebound to a different file — drop all cached
                        # state for this name so the new module starts
                        # from a clean mtime baseline.
                        del self._skip[modname]
                        self.modules_mtimes.pop(modname, None)
                        self.watcher_modules_mtimes.pop(modname, None)
                        self.stale_modules.discard(modname)
                        is_non_user = False
                else:
                    is_non_user = False
                if not is_non_user and not is_user_module(m):
                    self._skip[modname] = current_file
                    is_non_user = True
                if is_non_user and skip_non_user_modules:
                    continue

                module_mtime = self.filename_and_mtime(m)
                if module_mtime is None:
                    continue
                py_filename, pymtime = module_mtime.name, module_mtime.mtime

                existing_mtime = self.modules_mtimes.get(modname)
                reloader_detected_change = (
                    existing_mtime is not None
                    and pymtime > existing_mtime
                    and self.failed.get(py_filename) != pymtime
                )
                if existing_mtime is None or pymtime > existing_mtime:
                    self.modules_mtimes[modname] = pymtime

                watcher_detected_change = False
                if for_watcher:
                    watcher_mtime = self.watcher_modules_mtimes.get(modname)
                    watcher_detected_change = (
                        watcher_mtime is not None and pymtime > watcher_mtime
                    )
                    if watcher_mtime is None or pymtime > watcher_mtime:
                        self.watcher_modules_mtimes[modname] = pymtime

                if reloader_detected_change:
                    self.stale_modules.add(modname)
                    self._module_dependency_finder.evict_from_cache(m)

                if watcher_detected_change or reloader_detected_change:
                    modified_modules.add(m)

            if not reload:
                return modified_modules

            # Pre-filter stale modules to only those present in modules dict
            relevant_stale_modules = self.stale_modules & modules.keys()
            generation_bumped = False
            for modname in relevant_stale_modules:
                # Reload after the check loop: if there are any
                # previously discovered stale modules, reload those as well
                m = modules[modname]

                module_mtime = self.filename_and_mtime(m)
                if module_mtime is None:
                    continue
                py_filename, pymtime = module_mtime.name, module_mtime.mtime

                if not generation_bumped:
                    self.reload_generation += 1
                    generation_bumped = True
                LOGGER.debug(f"Reloading '{modname}'.")
                try:
                    superreload(m, self.old_objects)
                    if py_filename in self.failed:
                        del self.failed[py_filename]
                except Exception:
                    msg = "[autoreload of {} failed: {}]"
                    LOGGER.debug(
                        msg.format(modname, traceback.format_exc(10)),
                    )
                    self.failed[py_filename] = pymtime
                else:
                    self._reloaded_sources[py_filename] = (
                        pymtime,
                        self.reload_generation,
                    )
                    # TODO or always evict?
                    self._module_dependency_finder.evict_from_cache(m)

            self.stale_modules.clear()
        return modified_modules

    def get_module_dependencies(
        self, module: types.ModuleType, excludes: set[str]
    ) -> dict[str, ModuleDependency]:
        return self._module_dependency_finder.find_dependencies(
            module, excludes
        )

    def check_for_watcher(
        self, modules: dict[str, types.ModuleType]
    ) -> set[types.ModuleType]:
        """Return modules that changed since the previous watcher poll."""
        # One scan updates both mtime baselines.
        return self._check(
            modules,
            reload=False,
            skip_non_user_modules=False,
            for_watcher=True,
        )


def update_function(old: object, new: object) -> None:
    """Upgrade the code object of a function"""
    for name in func_attrs:
        try:
            setattr(old, name, getattr(new, name))
        except (AttributeError, TypeError):
            pass


def update_instances(old: object, new: object) -> None:
    """Use garbage collector to find all instances that refer to the old
    class definition and update their __class__ to point to the new class
    definition"""

    refs = gc.get_referrers(old)

    for ref in refs:
        if type(ref) is old:
            object.__setattr__(ref, "__class__", new)


def update_class(old: object, new: object) -> None:
    """Replace stuff in the __dict__ of a class, and upgrade
    method code objects, and add new methods, if any"""
    for key in list(old.__dict__.keys()):
        old_obj = getattr(old, key)
        new_obj: object | None = None
        try:
            new_obj = getattr(new, key)
            # explicitly checking that comparison returns True to handle
            # cases where `==` doesn't return a boolean.
            if (old_obj == new_obj) is True:
                continue
        except AttributeError:
            # obsolete attribute: remove it
            try:
                delattr(old, key)
            except (AttributeError, TypeError):
                pass
            continue
        except ValueError:
            # can't compare nested structures containing
            # numpy arrays using `==`
            pass

        if new_obj is None or update_generic(old_obj, new_obj):
            continue

        try:
            setattr(old, key, getattr(new, key))
        except (AttributeError, TypeError):
            pass  # skip non-writable attributes

    old_dict_keys = set(old.__dict__.keys())
    for key in new.__dict__:
        if key not in old_dict_keys:
            try:
                setattr(old, key, getattr(new, key))
            except (AttributeError, TypeError):
                pass  # skip non-writable attributes

    # update all instances of class
    update_instances(old, new)


def update_property(old: object, new: object) -> None:
    """Replace get/set/del functions of a property"""
    update_generic(old.fdel, new.fdel)  # type:ignore[attr-defined]
    update_generic(old.fget, new.fget)  # type:ignore[attr-defined]
    update_generic(old.fset, new.fset)  # type:ignore[attr-defined]


def isinstance2(a: object, b: object, typo: type[Any]) -> bool:
    return isinstance(a, typo) and isinstance(b, typo)


UPDATE_RULES: list[
    tuple[Callable[[object, object], bool], Callable[[object, object], None]]
] = [
    (lambda a, b: isinstance2(a, b, type), update_class),
    (lambda a, b: isinstance2(a, b, types.FunctionType), update_function),
    (lambda a, b: isinstance2(a, b, property), update_property),
]
UPDATE_RULES.extend(
    [
        (
            lambda a, b: isinstance2(a, b, types.MethodType),
            lambda a, b: update_function(a.__func__, b.__func__),  # type: ignore[attr-defined]
        ),
    ]
)


def update_generic(a: object, b: object) -> bool:
    for type_check, update in UPDATE_RULES:
        if type_check(a, b):
            update(a, b)
            return True
    return False


class StrongRef(Generic[T]):
    def __init__(self, obj: T) -> None:
        self.obj = obj

    def __call__(self) -> T:
        return self.obj


def append_obj(
    module: types.ModuleType,
    d: OldObjectsMapping,
    # object name
    name: str,
    obj: object,
) -> bool:
    in_module = (
        hasattr(obj, "__module__") and obj.__module__ == module.__name__
    )
    if not in_module:
        return False

    key = (module.__name__, name)
    try:
        d.setdefault(key, []).append(weakref.ref(obj))
    except TypeError:
        pass
    return True


def superreload(
    module: types.ModuleType, old_objects: OldObjectsMapping | None
) -> types.ModuleType:
    """Enhanced version of the builtin reload function.

    superreload remembers objects previously in the module, and

    - upgrades the class dictionary of every old class in the module
    - upgrades the code object of every old function and method
    - clears the module's namespace before reloading

    """
    if old_objects is None:
        old_objects = {}

    # collect old objects in the module
    for name, obj in module.__dict__.items():
        append_obj(module, old_objects, name, obj)

    # reload module
    old_dict: dict[str, Any] | None = None
    try:
        # clear namespace first from old cruft
        old_dict = module.__dict__.copy()
        old_name = module.__name__
        module.__dict__.clear()
        module.__dict__["__name__"] = old_name
        module.__dict__["__loader__"] = old_dict["__loader__"]
    except (TypeError, AttributeError, KeyError):
        pass

    try:
        module = reload(module)
    except Exception as e:
        # User introduced a SyntaxError, ModuleNotFoundError, etc -- they
        # should be told, and module dict should not be restored, ie don't fail
        # silently.
        #
        # It's possible that the module fails to reload for some other reason.
        # In this case, too, the failure shouldn't be silent!
        sys.stderr.write(
            f"Error trying to reload module {module.__name__}: {e!s} \n"
        )
        tmpio = io.StringIO()
        traceback.print_exc(file=tmpio)
        tmpio.seek(0)
        write_traceback(tmpio.read())
        raise

    # iterate over all objects and update functions & classes
    for name, new_obj in module.__dict__.items():
        key = (module.__name__, name)
        if key not in old_objects:
            continue

        new_refs = []
        for old_ref in old_objects[key]:
            old_obj = old_ref()
            if old_obj is None:
                continue
            new_refs.append(old_ref)
            update_generic(old_obj, new_obj)

        if new_refs:
            old_objects[key] = new_refs
        else:
            del old_objects[key]

    return module
