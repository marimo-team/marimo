# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import abc
import inspect
import re
import textwrap
from collections import namedtuple
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, get_args

from marimo._plugins.ui._core.ui_element import UIElement
from marimo._runtime.cell_lifecycle_item import CellLifecycleItem
from marimo._runtime.context import ContextNotInitializedError, get_context
from marimo._runtime.state import SetFunctor
from marimo._save.stubs import (
    CUSTOM_STUBS,
    ClassStub,
    CustomStub,
    FunctionStub,
    ModuleStub,
    ReferenceStub,
    UIElementStub,
    maybe_register_stub,
)
from marimo._save.stubs.lazy_stub import UnhashableStub

# Many assertions are for typing and should always pass. This message is a
# catch all to motive users to report if something does fail.
UNEXPECTED_FAILURE_BOILERPLATE = (
    "— this is"
    " unexpected and is likely a bug in marimo. "
    "Please file an issue at "
    "https://github.com/marimo-team/marimo/issues"
)


if TYPE_CHECKING:
    from marimo._ast.visitor import Name
    from marimo._config.types import CacheLoader
    from marimo._runtime.context.types import RuntimeContext
    from marimo._runtime.state import State
    from marimo._save.hash import HashKey
    from marimo._save.loaders import Loader
    from marimo._save.loaders.lazy import LazyLoader
    from marimo._save.signing_policy import SigningPolicy
    from marimo._save.stores import Store
    from marimo._types.ids import CellId_t

# NB. Increment on cache breaking changes.
MARIMO_CACHE_VERSION: int = 6

CacheType = Literal[
    "ContextExecutionPath",
    "ContentAddressed",
    "ExecutionPath",
    "Pure",
    "Deferred",
    "Unknown",
]
# Easy visual identification of cache type.
CACHE_PREFIX: dict[CacheType, str] = {
    "ContextExecutionPath": "X_",
    "ContentAddressed": "C_",
    "ExecutionPath": "E_",
    "Pure": "P_",
    "Deferred": "D_",
    "Unknown": "U_",
}


@dataclass
class CacheState:
    """Groups cache-related state on RuntimeContext.

    The `is_memoizable` method controls which value types are eligible
    for content-hash memoization.  Override (or swap the instance) to
    broaden memoization for cached / parallel execution.
    """

    store: Store
    # True when `cache.store` was set by an untrusted layer (cloned repo's
    # pyproject.toml / notebook header). Such a store must never redirect an
    # unverified `pickle.loads` at attacker bytes.
    store_from_untrusted_origin: bool = False
    hash_memo: dict[str, bytes] = field(default_factory=dict)
    # Cache-signing policy resolved once for the session from the effective
    # config (user/env only; project/script trust is stripped upstream). A
    # `LazyLoader` reads it as the default trust/identity source.
    signing_policy: SigningPolicy | None = None
    # Cache keys recorded since the last manifest write, grouped by the store
    # they were written through, then by path hash and block. A manifest
    # lists only the entries stored beside it. A manifest write merges only
    # these records, so a record that `marimo cache prune` or `clean` removed
    # stays removed.
    manifest_records: dict[Store, dict[str, dict[str, set[str]]]] = field(
        default_factory=dict
    )
    # Every `(path hash, block, key)` that this session recorded, per store.
    # A cache hit on one of these does not rewrite the manifest.
    manifest_seen: dict[Store, set[tuple[str, str, str]]] = field(
        default_factory=dict
    )
    # The stores with a record not yet written to a manifest.
    manifest_dirty: set[Store] = field(default_factory=set)
    # Path hash per cell, cleared with `hash_memo` when a cell re-executes.
    node_memo: dict[CellId_t, str] = field(default_factory=dict)
    # Default loader from the session's effective cache.loader configuration.
    loader: CacheLoader = "lazy"
    # Lazy-store session state; see `loaders/lazy.py:_cache_state`.
    active_lazy_loaders: dict[str, LazyLoader] = field(default_factory=dict)
    poisoned_keys: set[str] = field(default_factory=set)
    # Manifest keys invalidated this session for re-execution.
    stale_keys: set[str] = field(default_factory=set)
    wasm_dict_store: Store | None = None

    def is_memoizable(self, value: Any) -> bool:
        """Whether *value* is eligible for content-hash memoization.

        Currently restricted to non-primitive data primitives (tensors,
        arrays) — they are expensive to serialize and typically long-lived.
        """
        from marimo._runtime.primitives import is_data_primitive, is_primitive

        return not is_primitive(value) and is_data_primitive(value)


class HashMemoCleanup(CellLifecycleItem):
    """Clears memoized content hashes when a defining cell is re-executed.

    Deduped via __hash__/__eq__ — at most one per cell's lifecycle set.
    Gets cache from context at disposal time.
    """

    def __hash__(self) -> int:
        return hash("HashMemoCleanup")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, HashMemoCleanup)

    def create(self, context: RuntimeContext | None) -> None:
        pass

    def dispose(self, context: RuntimeContext, deletion: bool) -> bool:  # ruff: ignore[unused-method-parameter]
        context.cache.hash_memo.clear()
        # An edit anywhere in a cell's closure changes its path hash.
        context.cache.node_memo.clear()
        return True


ValidCacheSha = namedtuple("ValidCacheSha", ("sha", "cache_type"))
MetaKey = Literal["return", "version", "runtime", "variable_hashes"]
# Matches functools
CacheInfo = namedtuple(
    "CacheInfo", ["hits", "misses", "maxsize", "currsize", "time_saved"]
)


def _source_refs(code: str) -> set[Name]:
    """Free references of a captured class/function source block.

    Reuses the cell `ScopedVisitor` so the notion of "what this def needs"
    matches marimo's dataflow rather than a bespoke parser.
    """
    from marimo._ast.parse import ast_parse
    from marimo._ast.visitor import ScopedVisitor

    try:
        tree = ast_parse(textwrap.dedent(code))
    except SyntaxError:
        return set()
    visitor = ScopedVisitor("cache_restore")
    visitor.visit(tree)
    return set(visitor.refs)


# BaseException because "raise _ as e" is utilized.
class CacheException(BaseException):
    pass


@dataclass
class Cache:
    defs: dict[Name, Any]
    hash: str
    cache_type: CacheType
    stateful_refs: set[str]
    hit: bool
    # meta corresponds to internally used data, kept as a dictionary to allow
    # for backwards pickle compatibility with future entries.
    # TODO: Utilize to store code and output in cache.
    # TODO: Consider storing graph information such that execution history can
    # be explored and visualized.
    meta: dict[MetaKey, Any]

    def restores_unhashable(self) -> bool:
        """Whether a def or the return value restores as an `UnhashableStub`."""
        return any(
            isinstance(value, UnhashableStub)
            for value in (*self.defs.values(), self.meta.get("return"))
        )

    def restore(self, scope: dict[str, Any]) -> None:
        """Restores values from cache, into scope."""
        memo: dict[int, Any] = {}  # Track processed objects to handle cycles
        for var, lookup in self._restore_order(self.contextual_defs()):
            value = self.defs.get(var, None)
            # NB. if a dep already degraded to an `UnhashableStub`, this value
            # can't materialize either; degrade it too rather than hit an opaque
            # pickle error the ModuleNotFoundError handler below wouldn't catch.
            degraded_dep = self._first_degraded_dep(value, scope)
            if degraded_dep is not None:
                scope[lookup] = UnhashableStub(
                    var_name=var,
                    error_msg=f"depends on unavailable '{degraded_dep}'",
                )
                continue
            try:
                scope[lookup] = self._restore_from_stub_if_needed(
                    value, scope, memo
                )
            except ModuleNotFoundError as e:
                # NB. optional dep absent here: degrade to an `UnhashableStub`
                # instead of aborting the whole restore. It reschedules the
                # producer only if a live consumer actually uses the value.
                scope[lookup] = UnhashableStub(var_name=var, error_msg=str(e))

        for key, value in self.meta.items():
            self.meta[key] = self._restore_from_stub_if_needed(
                value, scope, memo
            )

        defs = {**globals(), **scope}
        for ref in self.stateful_refs:
            if ref not in defs:
                raise CacheException(
                    "Failure while restoring cached values. "
                    "Cache expected a reference to a "
                    f"variable that is not present ({ref})."
                )
            value = defs[ref]
            if isinstance(value, SetFunctor):
                value(self.defs[ref])
            # UI Values cannot be easily programmatically set, so only update
            # state values.
            elif not isinstance(value, UIElement):
                raise CacheException(
                    "Failure while restoring cached values. "
                    "Unexpected stateful reference type "
                    f"({type(ref)}:{ref})."
                )

    def _restore_deps(self, value: Any) -> set[Name]:
        """Cross-def names *value* needs before it can be restored.

        - A re-exec'd class/function needs the defs it references at
          definition time (bases, decorators, class-body calls).
        - A cached wrapper (`is_cached`) is exempt: its body refs resolve at
          call time, so a degraded one must not block the rebuild.
        - A pickled instance of a cell-defined class needs that class
          materialized first (tagged via `requires`).
        """
        if isinstance(value, ClassStub) or (
            isinstance(value, FunctionStub) and not value.is_cached
        ):
            return _source_refs(value.code)
        requires = getattr(value, "requires", "")
        return {requires} if requires else set()

    def _first_degraded_dep(
        self, value: Any, scope: dict[str, Any]
    ) -> Name | None:
        """Name of the first dependency of *value* that degraded to an
        `UnhashableStub` in *scope*, or `None` if all are available.
        """
        for dep in self._restore_deps(value):
            if isinstance(scope.get(dep), UnhashableStub):
                return dep
        return None

    def _restore_order(
        self, contextual_defs: dict[tuple[Name, Name], Any]
    ) -> list[tuple[Name, Name]]:
        """Order `(var, lookup)` pairs so each def's cross-def dependencies
        restore first (depth-first; tolerant of cycles via `seen`)."""
        lookups = {var: lookup for var, lookup in contextual_defs}
        deps = {
            var: self._restore_deps(self.defs.get(var)) & lookups.keys()
            for var in lookups
        }
        order: list[tuple[Name, Name]] = []
        seen: set[Name] = set()

        def visit(var: Name) -> None:
            if var in seen:
                return
            seen.add(var)
            for dep in deps[var]:
                visit(dep)
            order.append((var, lookups[var]))

        for var in lookups:
            visit(var)
        return order

    def _restore_from_stub_if_needed(
        self,
        value: Any,
        scope: dict[str, Any],
        memo: dict[int, Any] | None = None,
    ) -> Any:
        """Restore objects from stubs if needed, recursively handling collections."""
        if memo is None:
            memo = {}

        # Check for cycles
        obj_id = id(value)
        if obj_id in memo:
            return memo[obj_id]

        if isinstance(value, ModuleStub):
            result = value.load()
        elif isinstance(value, FunctionStub):
            result = value.load(scope)
        elif isinstance(value, UIElementStub):
            result = value.load()
        elif isinstance(value, tuple):
            result = tuple(
                self._restore_from_stub_if_needed(item, scope, memo)
                for item in value
            )
        elif isinstance(value, set):
            # Sets cannot be recursive (require hashable items), but keep the
            # reference.
            result = {
                self._restore_from_stub_if_needed(item, scope, memo)
                for item in value
            }
            value.clear()
            value.update(result)
            result = value
        elif isinstance(value, list):
            memo[obj_id] = value
            result = [
                self._restore_from_stub_if_needed(item, scope, memo)
                for item in value
            ]
            # Keep the original list reference
            value.clear()
            value.extend(result)
            result = value
        elif isinstance(value, dict):
            memo[obj_id] = value
            result = {}
            for k, v in value.items():
                result[k] = self._restore_from_stub_if_needed(v, scope, memo)
            value.clear()
            value.update(result)
            result = value
        elif isinstance(value, ReferenceStub):
            result = value.load(scope)
        elif isinstance(value, ClassStub):
            # Re-exec the captured source into the cell namespace so the
            # name rebinds to a live class (not the stub). Must run before
            # any pickle blob referencing the class deserializes, so the
            # class is resolvable as `__main__.<name>` in `scope`.
            result = value.load(scope)
        elif isinstance(value, UnhashableStub):
            # Marker for a def whose value couldn't be serialized. Place it
            # in scope as-is.
            result = value
        elif isinstance(value, CustomStub):
            # CustomStub is a placeholder for a custom type, which cannot be
            # restored directly.
            result = value.load(scope)
            # Account for nested stubs via recursive restore.
            if isinstance(result, CustomStub) and result is not value:
                result = self._restore_from_stub_if_needed(result, scope, memo)
        else:
            result = value

        memo[obj_id] = result
        return result

    def update(
        self,
        scope: dict[str, Any],
        meta: dict[MetaKey, Any] | None = None,
        preserve_pointers: bool = True,
    ) -> None:
        """Loads values from scope, updating the cache."""
        for var, lookup in self.contextual_defs():
            if lookup not in scope:
                raise CacheException(
                    "Failure while saving cached values. "
                    "Cache expected a reference to a "
                    f"variable that is not present ({lookup})."
                )
            self.defs[var] = scope[lookup]

        self.meta = {}
        if meta is not None:
            for metakey, metavalue in meta.items():
                if metakey not in get_args(MetaKey):
                    raise CacheException(f"Unexpected meta key: {metakey}")
                self.meta[metakey] = metavalue
        self.meta["version"] = MARIMO_CACHE_VERSION

        defs = {**globals(), **scope}
        for ref in self.stateful_refs:
            if ref not in defs:
                raise CacheException(
                    "Failure while saving cached values. "
                    "Cache expected a reference to a "
                    f"variable that is not present ({ref})."
                )
            value = defs[ref]
            if isinstance(value, SetFunctor):
                self.defs[ref] = value._state()
            elif isinstance(value, UIElement):
                self.defs[ref] = value.value
            else:
                raise CacheException(
                    "Failure while saving cached values. "
                    "Unexpected stateful reference type "
                    f"({type(value)}:{ref})."
                )

        # Convert objects to stubs in both defs and meta
        memo: dict[int, Any] = {}  # Track processed objects to handle cycles
        for key, value in self.defs.items():
            self.defs[key] = self._convert_to_stub_if_needed(
                value, memo, preserve_pointers
            )

        for key, value in self.meta.items():
            self.meta[key] = self._convert_to_stub_if_needed(
                value, memo, preserve_pointers
            )

    def _convert_to_stub_if_needed(
        self,
        value: Any,
        memo: dict[int, Any] | None = None,
        preserve_pointers: bool = True,
    ) -> Any:
        """Convert objects to stubs if needed, recursively handling collections.

        Args:
            value: The value to convert
            memo: Memoization dict to handle cycles
            preserve_pointers: If True, modifies containers in-place to preserve
                             object identity. If False, creates new containers.
        """
        if memo is None:
            memo = {}

        # Check for cycles
        obj_id = id(value)
        if obj_id in memo:
            return memo[obj_id]

        result: Any = None

        if inspect.ismodule(value):
            result = ModuleStub(value)
        elif (
            isinstance(value, CacheContext)
            and inspect.isfunction(
                wrapped := getattr(value, "__wrapped__", None)
            )
            and wrapped.__name__ != "<lambda>"
            and getattr(wrapped, "__module__", "__main__") == "__main__"
            and not getattr(value, "_bound", None)
        ):
            # A `@mo.cache` / `@mo.persistent_cache` wrapper: capture its
            # decorated source so restore rebuilds a working wrapper rather than
            # an `UnhashableStub`. Lambdas/bound copies can't round-trip source.
            result = FunctionStub(value, is_cached=True)
        elif (
            inspect.isfunction(value)
            and value.__name__ != "<lambda>"
            and getattr(value, "__module__", "__main__") == "__main__"
        ):
            # NB. Lambdas can't round-trip via FunctionStub: inspect.getsource
            # returns the line *containing* the lambda (e.g. "return model,
            # lambda inp: model(inp)"), which fails to compile as a module.
            result = FunctionStub(value)
        elif (
            inspect.isclass(value)
            and getattr(value, "__module__", None) == "__main__"
        ):
            # Attempt to capture classes by source so the loader can rebuild
            # them in the cell namespace before pickle blobs that reference them
            # deserialize. Pass the executing cell's source filename as a hint
            # so attribute-only classes (no method code object to read a
            # filename from) still resolve against `linecache`.
            try:
                result = ClassStub(value, filename=self._cell_filename())
            except (TypeError, OSError):
                result = value
        elif isinstance(value, UIElement):
            result = UIElementStub(value)
        elif isinstance(value, tuple):
            # tuples are immutable and cannot be recursive, but we still want to
            # iteratively convert the internal items.
            result = tuple(
                self._convert_to_stub_if_needed(item, memo, preserve_pointers)
                for item in value
            )
        elif isinstance(value, set):
            # sets cannot be recursive (require hashable items)
            converted = {
                self._convert_to_stub_if_needed(item, memo, preserve_pointers)
                for item in value
            }
            if preserve_pointers:
                value.clear()
                value.update(converted)
                result = value
            else:
                result = converted
        elif isinstance(value, list):
            if preserve_pointers:
                # Preserve original list reference
                memo[obj_id] = value
                converted_list = [
                    self._convert_to_stub_if_needed(
                        item, memo, preserve_pointers
                    )
                    for item in value
                ]
                value.clear()
                value.extend(converted_list)
                result = value
            else:
                # Create new list
                result = []
                memo[obj_id] = result
                result.extend(
                    [
                        self._convert_to_stub_if_needed(
                            item, memo, preserve_pointers
                        )
                        for item in value
                    ]
                )
        elif isinstance(value, dict):
            if preserve_pointers:
                # Preserve original dict reference
                memo[obj_id] = value
                converted_dict = {
                    k: self._convert_to_stub_if_needed(
                        v, memo, preserve_pointers
                    )
                    for k, v in value.items()
                }
                value.clear()
                value.update(converted_dict)
                result = value
            else:
                # Create new dict
                result = {}
                memo[obj_id] = result
                result.update(
                    {
                        k: self._convert_to_stub_if_needed(
                            v, memo, preserve_pointers
                        )
                        for k, v in value.items()
                    }
                )
        elif type(value) in CUSTOM_STUBS or maybe_register_stub(value):
            result = CUSTOM_STUBS[type(value)](value)
        else:
            result = value

        memo[obj_id] = result

        return result

    @staticmethod
    def _cell_filename() -> str | None:
        """Source filename of the executing cell, for sourcing classes that
        lack a method code object. `None` when there is no runtime context
        (e.g. script-mode / direct API use)."""
        try:
            from marimo._ast.compiler import get_filename

            context = get_context().execution_context
            assert context is not None
            return get_filename(context.cell_id)
        except (ContextNotInitializedError, AssertionError):
            return None

    def contextual_defs(self) -> dict[tuple[Name, Name], Any]:
        """Uses context to resolve private variable names."""
        try:
            context = get_context().execution_context
            assert context is not None, "Context could not be resolved"
            private_prefix = f"_cell_{context.cell_id}_"
        except (ContextNotInitializedError, AssertionError):
            private_prefix = r"_"

        return {
            (var, re.sub(r"^_", private_prefix, var)): value
            for var, value in self.defs.items()
            if var not in self.stateful_refs
        }

    @property
    def key(self) -> HashKey:
        from marimo._save.hash import HashKey

        return HashKey(hash=self.hash, cache_type=self.cache_type)

    @classmethod
    def empty(
        cls, *, key: HashKey, defs: set[str], stateful_refs: set[str]
    ) -> Cache:
        return Cache(
            defs=dict.fromkeys(defs),
            hash=key.hash,
            cache_type=key.cache_type,
            stateful_refs=stateful_refs,
            hit=False,
            meta={},
        )

    @classmethod
    def new(
        cls, *, loaded: Cache, key: HashKey, stateful_refs: set[str]
    ) -> Cache:
        return Cache(
            defs=loaded.defs,
            hash=key.hash,
            cache_type=key.cache_type,
            stateful_refs=stateful_refs,
            hit=True,
            meta=loaded.meta,
        )


class CacheContext(abc.ABC):
    """Tracks cache loader state and statistics.
    Base class for cache interfaces."""

    __slots__ = ("_loader",)
    _loader: State[Loader] | None

    # Match functools api
    def cache_info(self) -> CacheInfo:
        return CacheInfo(
            hits=self.hits,
            misses=self.misses,
            maxsize=self.maxsize,
            currsize=self.currsize,
            time_saved=self.time_saved,
        )

    @property
    def loader(self) -> Loader:
        assert self._loader is not None, UNEXPECTED_FAILURE_BOILERPLATE
        return self._loader()

    def cache_clear(self) -> None:
        if self._loader is not None:
            self.loader.clear()

    @property
    def hits(self) -> int:
        if self._loader is None:
            return 0
        return self.loader.hits

    @property
    def misses(self) -> int:
        # Not something explicitly recorded.
        return 0

    @property
    def maxsize(self) -> int | None:
        if self._loader is None:
            return None
        maxsize = getattr(self.loader, "_max_size", -1)
        if maxsize < 0:
            return None
        return maxsize

    @property
    def currsize(self) -> int:
        if self._loader is None:
            return 0
        # Use current_size if available, otherwise fall back to misses
        if hasattr(self.loader, "current_size"):
            return int(self.loader.current_size)
        # Assume all misses leave an entry
        return self.misses

    @property
    def time_saved(self) -> float:
        if self._loader is None:
            return 0.0
        return self.loader.time_saved

    @property
    @abc.abstractmethod
    def last_hash(self) -> str | None:
        """Last computed cache hash, if available."""

    def __repr__(self) -> str:
        return (
            f"<{self.__class__.__name__} hits={self.hits} "
            f"misses={self.misses} maxsize={self.maxsize} "
            f"currsize={self.currsize} time_saved={self.time_saved:.4f}s "
            f"last_hash={self.last_hash}>"
        )
