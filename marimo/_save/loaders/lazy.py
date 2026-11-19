# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import hashlib
import importlib
import inspect
import math
import pickle
import queue
import threading
from contextlib import contextmanager
from enum import Enum, auto
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import msgspec

from marimo import _loggers
from marimo._core.errors import expect
from marimo._dependencies.dependencies import DependencyManager
from marimo._runtime.context import safe_get_context
from marimo._runtime.primitives import (
    is_data_primitive,
    is_data_primitive_container,
    is_primitive,
)
from marimo._save.cache import (
    MARIMO_CACHE_VERSION,
    Cache,
    CacheState,
)
from marimo._save.cache_dirs import partial_write_name
from marimo._save.encode import common_container_to_bytes, data_to_buffer
from marimo._save.hash import DEFAULT_HASH, HashKey
from marimo._save.loaders.loader import BasePersistenceLoader
from marimo._save.signing import (
    DEFAULT_VERIFICATION,
    CacheSignatureError,
    CacheSigner,
    _get_default_signer,
    _get_machine_signer,
    _sha256hex,
    fingerprint,
    normalize_fingerprints,
    normalize_verification,
)
from marimo._save.stores import (
    DEFAULT_STORE,
    FileStore,
    Store,
    TieredStore,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from contextlib import AbstractContextManager
from marimo._save.stubs import (
    ClassStub,
    FunctionStub,
    ModuleStub,
)
from marimo._save.stubs.lazy_stub import (
    BLOB_DESERIALIZERS,
    BLOB_SERIALIZERS,
    LAZY_STUB_LOOKUP,
    Cache as CacheSchema,
    CacheType,
    ImmediateReferenceStub,
    Item,
    Meta,
    ReferenceStub,
    UnhashableStub,
)
from marimo._save.stubs.stubs import mro_lookup

LOGGER = _loggers.marimo_logger()


class _Unset:
    """Sentinel distinguishing 'not provided' from an explicit value.

    For `signer`, `None` opts out of signing, so an unset default cannot also be
    `None`. An unset `signer`, `trusted_signers` or `verification` falls back to
    the session policy rather than to a hardcoded default.
    """


_SIGNER_UNSET = _Unset()
_VERIFICATION_UNSET = _Unset()
_TRUSTED_UNSET = _Unset()


class _BlobStatus(Enum):
    """Sentinel placed in the results queue for a blob that yielded no value.

    `MISSING`: the store had no bytes for the key — under a verified manifest a
    genuine gap is an integrity anomaly. `UNREADABLE`: bytes were present and
    hash-verified but the deserializer failed (an environment issue, e.g. a
    CUDA tensor on a CPU-only host) — authentic, so recompute rather than flag
    tampering.
    """

    MISSING = auto()
    UNREADABLE = auto()


# Domain-separation tag prepended to manifest signable bytes, binding a
# signature to this purpose and format version independent of payload shape.
_MANIFEST_SIG_CONTEXT = b"marimo-cache-manifest:v1:"

# The stem is not a Python identifier, so no def blob (`{var}.{loader}`)
# can take this key.
_UI_BLOB = "ui-elements.pickle"


def _signable_bytes(schema: CacheSchema) -> bytes:
    """Return the canonical bytes to sign or verify for a cache manifest.

    Clears the `signature` envelope field so save and restore operate on
    identical input. The manifest structs set `omit_defaults` (see
    `lazy_stub.py`), so these bytes stay stable across additive,
    absent-defaulted schema changes; any other schema change must bump
    `MARIMO_CACHE_VERSION`.
    """
    unsigned_meta = msgspec.structs.replace(schema.meta, signature=None)
    return _MANIFEST_SIG_CONTEXT + msgspec.json.encode(
        msgspec.structs.replace(schema, meta=unsigned_meta)
    )


def _is_local_file_store(store: Store) -> bool:
    """True when a loader's blobs live on the local filesystem, so a
    machine-local auto-generated signing key is meaningful (single-machine
    trust).

    `LazyStore` wraps its backend by composition rather than subclassing
    `FileStore`, so unwrap to the inner store. Shared/remote backends
    (Redis, REST) and the WASM HTTP store (`DictStore` inner) return
    `False` — their entries can't be verified by a key only this machine
    holds. A `TieredStore` is local when every tier is, since its writes
    land only on this machine.
    """
    if isinstance(store, LazyStore):
        return _is_local_file_store(store._inner)
    if isinstance(store, TieredStore):
        return all(_is_local_file_store(tier) for tier in store.stores)
    return isinstance(store, FileStore)


def _verify_signed_blob(
    key: str,
    data: bytes,
    blob_hash_map: dict[str, str] | None,
    effective_signer: CacheSigner | None,
) -> None:
    """Check a fetched blob against its signed hash before deserialization.

    No-op for unsigned entries (`effective_signer is None`). For a verified
    manifest, a *missing* hash is itself a signature error: the signed manifest
    and the blob set must agree, so a hash-less reference means writer drift or
    tampering rather than a reason to skip the check (which would otherwise let
    a blob reach `pickle.loads` unverified — even under `strict`).
    """
    if effective_signer is None:
        return
    expected_hash = (blob_hash_map or {}).get(key)
    if expected_hash is None:
        raise CacheSignatureError(
            f"A signed cache entry is missing the integrity hash for blob "
            f"{key!r}. The cached data may be corrupted or was modified "
            f"outside of marimo.\n"
            f"To recover, call cache_clear() on the cached function or "
            f"context manager."
        )
    effective_signer.verify_blob(key, data, expected_hash)


def _incomplete_cache_error(
    effective_signer: CacheSigner | None,
) -> Exception:
    """Error for a cache entry missing one or more blobs."""
    # NB. under a verified manifest the blob set is authenticated, so a missing
    # blob is a trust anomaly: raise CacheSignatureError so strict fails closed
    # (verify still misses). Unsigned entries stay a plain miss.
    if effective_signer is not None:
        return CacheSignatureError(
            "A signed cache entry is missing one or more blobs. The cached "
            "data may be corrupted or was modified outside of marimo.\n"
            "To recover, call cache_clear() on the cached function or "
            "context manager."
        )
    return FileNotFoundError("Incomplete cache: missing blobs")


def _module_available(type_hint: str | None) -> bool:
    """True if the root module of `type_hint` can be imported here.

    Lets the caller skip fetching a blob whose deserializer needs an absent
    module (e.g. `torch` in a torch-free browser). Empty hint or `__main__` is
    treated as available (resolved elsewhere), so we never skip a fetch we
    can't reason about.
    """
    if not type_hint:
        return True
    root = type_hint.split(".", 1)[0]
    if root == "__main__":
        return True
    import importlib.util

    try:
        return importlib.util.find_spec(root) is not None
    except (ImportError, ValueError):
        return False


_EXACT_TYPE_LOADERS = frozenset({"inline", "npy", "arrow"})


def maybe_update_lazy_stub(value: Any) -> str:
    value_type = type(value)
    # MRO not that expensive, type hashable for functools lookup.
    result = mro_lookup(value_type, LAZY_STUB_LOOKUP)
    loader = result[1] if result else "pickle"
    if (
        loader in _EXACT_TYPE_LOADERS
        and result is not None
        and result[0] != f"{value_type.__module__}.{value_type.__name__}"
    ):
        # A subclass carries what these formats drop: a MaskedArray's mask,
        # an enum member, or a cell-defined class to unpickle into.
        return "pickle"
    if (
        loader == "arrow"
        and result is not None
        and result[0].startswith("pandas.")
        and not DependencyManager.pyarrow.has()
    ):
        return "pickle"
    return loader


def _maybe_content_digest(value: Any, hash_type: str = DEFAULT_HASH) -> str:
    """Hex content digest for an array-like data primitive, else `""`.

    Mirrors the hasher's content serialization (`data_to_buffer` /
    `common_container_to_bytes`). Plain primitives are excluded: they restore
    inline, so a consumer content-hashes the real value directly.
    """
    if is_primitive(value):
        return ""
    if is_data_primitive(value):
        serial = data_to_buffer(value)
    elif is_data_primitive_container(value):
        serial = common_container_to_bytes(value)
    else:
        return ""
    return hashlib.new(hash_type, serial, usedforsecurity=False).digest().hex()


def _maybe_import_ref(value: Any) -> tuple[str, str] | None:
    """Return `(module, qualname)` if *value* is re-importable by name,
    else `None`.
    """
    if not (
        inspect.isclass(value)
        or inspect.isroutine(value)
        or type(value).__module__ == "typing"
    ):
        return None
    module = getattr(value, "__module__", None)
    qualname = (
        getattr(value, "__qualname__", None)
        or getattr(value, "__name__", None)
        or getattr(value, "_name", None)
    )
    if not module or module == "__main__" or not qualname:
        return None
    try:
        obj: Any = importlib.import_module(module)
        for part in qualname.split("."):
            obj = getattr(obj, part)
    except (ImportError, AttributeError):
        return None
    return (module, qualname) if obj is value else None


# Token <-> value for non-finite floats, inlined in Item.special_float rather
# than pickled (see the field for why they can't use Item.primitive).
_NON_FINITE_FLOATS: dict[str, float] = {
    "nan": float("nan"),
    "inf": float("inf"),
    "-inf": float("-inf"),
}


def _non_finite_token(value: float) -> str:
    if math.isnan(value):
        return "nan"
    return "inf" if value > 0 else "-inf"


def to_item(
    path: Path,
    value: Any | None,
    var_name: str = "",
    loader: str | None = None,
    hash: str | None = "",  # noqa: A002
) -> Item:
    if value is None:
        return Item()

    if loader is None:
        loader = maybe_update_lazy_stub(value)

    type_hint = f"{type(value).__module__}.{type(value).__name__}"

    if loader == "pickle":
        # A re-importable reference is stored inline rather than as a blob.
        ref = _maybe_import_ref(value)
        if ref is not None:
            return Item(import_ref=ref)
    if loader in ("pickle", "npy", "arrow", "pt", "bin"):
        # Blob strategies: the file extension is the loader name, matching
        # the path `save_cache` writes (`{var}.{loader}`). Listing them
        # together keeps a new format (e.g. `pt`) from silently falling
        # through to the `.pickle` fallback and mismatching its blob.
        return Item(
            reference=(path / f"{var_name}.{loader}").as_posix(),
            hash=hash,
            type_hint=type_hint,
        )
    if loader == "ui":
        return Item(reference=(path / _UI_BLOB).as_posix())
    if isinstance(value, FunctionStub):
        return Item(function=value.dump())
    if isinstance(value, ClassStub):
        return Item(class_def=value.dump())
    if isinstance(value, ModuleStub):
        return Item(
            module=value.name,
            module_version=value.version or None,
        )
    # bool must be tested before int (bool is a subclass of int).
    # Coerce scalar subclasses (e.g. numpy.float64, numpy.int32) to plain
    # Python types so msgspec.json.encode can serialise them.
    if isinstance(value, bool):
        return Item(primitive=bool(value))
    if isinstance(value, int):
        return Item(primitive=int(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            return Item(special_float=_non_finite_token(value))
        return Item(primitive=float(value))
    # NB. no `bytes`: msgspec JSON-encodes it to a base64 str that restores as
    # str, corrupting the value (bytes route to "pickle" via LAZY_STUB_LOOKUP).
    if isinstance(value, (str, type(None))):
        return Item(primitive=value)

    return Item(
        reference=(path / f"{var_name}.pickle").as_posix(),
        hash=hash,
        type_hint=type_hint,
    )


def from_item(item: Item, var_name: str = "") -> Any:
    if item.unserializable_type is not None:
        # No blob written — rebuild the `UnhashableStub` from the marker. NB.
        # carry any persisted digest so a consumer reproduces its key from it.
        return UnhashableStub(
            var_name=var_name,
            type_name=item.unserializable_type,
            content_hash=item.hash or "",
        )
    if item.reference is not None:
        return ImmediateReferenceStub(
            ReferenceStub(item.reference, hash_value=item.hash or "")
        )
    if item.module is not None:
        mod_stub = ModuleStub.__new__(ModuleStub)
        mod_stub.name = item.module
        mod_stub.version = item.module_version or ""
        return mod_stub
    if item.import_ref is not None:
        module, qualname = item.import_ref
        obj: Any = importlib.import_module(module)
        for part in qualname.split("."):
            obj = getattr(obj, part)
        return obj
    if item.function is not None:
        return FunctionStub.from_dump(item.function)
    if item.class_def is not None:
        return ClassStub.from_dump(item.class_def)
    if item.special_float is not None:
        # A corrupted/unknown token can only arise in a tampered manifest,
        # which verify/strict reject before reaching here; fall back to nan.
        return _NON_FINITE_FLOATS.get(item.special_float, float("nan"))
    if item.primitive is not None:
        return item.primitive
    return None


# Fallback to a process-local CacheState.
_FALLBACK_CACHE_STATE: CacheState | None = None


def _cache_state() -> CacheState:
    """Cache state for the current session, scoped to the root context."""
    ctx = safe_get_context()
    if ctx is not None:
        while ctx.parent is not None:
            ctx = ctx.parent
        return ctx.cache
    global _FALLBACK_CACHE_STATE
    if _FALLBACK_CACHE_STATE is None:
        _FALLBACK_CACHE_STATE = CacheState(store=DEFAULT_STORE())
    return _FALLBACK_CACHE_STATE


def _get_wasm_dict_store() -> Store:
    """The session's shared in-memory WASM store, created on first use."""
    cache_state = _cache_state()
    if cache_state.wasm_dict_store is None:
        from marimo._save.stores.dict_store import DictStore

        cache_state.wasm_dict_store = DictStore()
    return cache_state.wasm_dict_store


def flush_active_caches() -> None:
    """Drain pending writes for every active loader (durability on exit)."""
    LazyLoader.flush_all()


def dump_cache_manifests(manifest_name: str) -> None:
    """Write this session's produced keys into each file-backed cache dir.

    An out-of-process exporter (`html-wasm --execute`) reads `manifest_name` to
    discover what to bundle. In-memory stores (the WASM `DictStore`) are skipped
    — nothing on disk. The loop only matters for multi-cache-block notebooks.
    """
    loaders = LazyLoader.active_loaders()
    keys = LazyLoader.export_keys()
    seen: set[Path] = set()
    for loader in loaders:
        for cache_dir in loader.store.local_dirs():
            if cache_dir in seen:
                continue
            seen.add(cache_dir)
            _write_export_manifest(cache_dir, manifest_name, keys)


def _write_export_manifest(
    cache_dir: Path, manifest_name: str, keys: list[str]
) -> None:
    """Atomically (re)write the export manifest in `cache_dir`."""
    import json
    import os

    # NB. temp file + os.replace so a reader never sees a half-written
    # manifest, and a mid-write kill leaves the previous one intact.

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_dir / f"{manifest_name}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(keys))
        os.replace(tmp, cache_dir / manifest_name)
    except OSError as e:
        LOGGER.warning("Failed to write cache export manifest: %s", e)


def _posix_key(key: str) -> str:
    return key.replace("\\", "/")


def _file_stores(store: Store) -> list[FileStore]:
    """The file stores that `store` writes through, however it wraps them."""
    if isinstance(store, FileStore):
        return [store]
    if isinstance(store, TieredStore):
        return [tier for inner in store.stores for tier in _file_stores(inner)]
    if isinstance(store, LazyStore):
        return _file_stores(store._inner)
    return []


class LazyStore(Store):
    """Native store for `LazyLoader`.

    Delegates to an inner store (default `FileStore` at `__marimo__/cache/`)
    and tracks which keys were written or read."""

    def __init__(self, inner: Store | None = None) -> None:
        self._inner = inner if inner is not None else FileStore()
        self._written_keys: set[str] = set()
        # Keys read this session. A warm re-export hits the cache rather
        # than re-writing it, so the export manifest must cover reads too
        # or the bundle ships incomplete.
        self._touched_keys: set[str] = set()

    def get(self, key: str) -> bytes | None:
        result = self._inner.get(key)
        if result is not None:
            self._touched_keys.add(key)
        return result

    def read(self, key: str) -> bytes | None:
        result = self._inner.read(key)
        if result is not None:
            self._touched_keys.add(key)
        return result

    def put(self, key: str, value: bytes) -> bool:
        self._written_keys.add(key)
        return self._inner.put(key, value)

    def hit(self, key: str) -> bool:
        result = self._inner.hit(key)
        if result:
            self._touched_keys.add(key)
        return result

    def clear(self, key: str) -> bool:
        self._written_keys.discard(key)
        self._touched_keys.discard(key)
        if not self._inner.clear(key):
            return False
        # Blob keys use POSIX paths even when the caller uses Windows paths.
        posix = _posix_key(key)
        prefix = f"{posix}/"
        for tracked in (self._written_keys, self._touched_keys):
            # Loaders sharing this store add keys from their writer threads
            # meanwhile, so iteration uses a copy.
            under = {
                k
                for k in list(tracked)
                if (p := _posix_key(k)) == posix or p.startswith(prefix)
            }
            tracked.difference_update(
                k for k in under if not self._inner.hit(k)
            )
        return True

    def export_keys(self) -> list[str]:
        return sorted(self._written_keys | self._touched_keys)

    def local_dirs(self) -> list[Path]:
        return self._inner.local_dirs()

    def clearable_root(self) -> Path | None:
        return self._inner.clearable_root()


class WasmLazyStore(LazyStore):
    """WASM store: writes to a shared in-session `DictStore`; reads fall
    through to HTTP fetch from `notebook_location()/public/cache/`.
    """

    def __init__(self, inner: Store | None = None) -> None:
        super().__init__(
            inner if inner is not None else _get_wasm_dict_store()
        )

    def get(self, key: str) -> bytes | None:
        result = super().get(key)
        if result is not None:
            return result
        if key not in _cache_state().poisoned_keys:
            return self._http_get(key)
        return None

    def read(self, key: str) -> bytes | None:
        result = super().read(key)
        if result is None and key not in _cache_state().poisoned_keys:
            return self._http_get(key, strict=True)
        return result

    def get_batch(
        self, keys: Iterable[str]
    ) -> Iterator[tuple[str, bytes | None]]:
        # Inner store first; HTTP-fetch only the (unpoisoned) misses, fired
        # concurrently.
        poisoned = _cache_state().poisoned_keys
        http_keys: list[str] = []
        for k in keys:
            data = self._inner.get(k)
            if data is not None:
                self._touched_keys.add(k)
                yield k, data
            elif k not in poisoned:
                http_keys.append(k)
            else:
                yield k, None
        if http_keys:
            yield from self._http_get_batch(http_keys)

    def _base_url(self) -> str:
        from marimo._runtime.runtime import notebook_location

        loc = notebook_location()
        return f"{loc}/public/cache" if loc else "public/cache"

    @staticmethod
    def _sanitize_key(key: str) -> str:
        """Validate a fetch key against path traversal."""
        clean = PurePosixPath(key)
        if ".." in clean.parts or clean.is_absolute():
            raise ValueError(f"Invalid cache key: {key}")
        return key

    def _http_get(self, key: str, *, strict: bool = False) -> bytes | None:
        """Single sync fetch via pyodide_http-patched urllib."""
        import urllib.error
        import urllib.request

        url = f"{self._base_url()}/{self._sanitize_key(key)}"
        try:
            with urllib.request.urlopen(url) as resp:
                if strict and resp.status not in (200, 404):
                    raise urllib.error.HTTPError(
                        url,
                        resp.status,
                        "Unexpected status",
                        resp.headers,
                        None,
                    )
                data = resp.read() if resp.status == 200 else None
        except urllib.error.HTTPError as e:
            if strict and e.code != 404:
                raise
            return None
        except Exception:
            if strict:
                raise
            return None
        if data is not None:
            self._inner.put(key, data)
            self._touched_keys.add(key)
        return data

    def _http_get_batch(
        self, keys: Iterable[str]
    ) -> Iterator[tuple[str, bytes | None]]:
        """Fire all fetches concurrently via JS fetch + asyncio.gather."""
        import asyncio

        from js import fetch  # type: ignore

        base = self._base_url()
        keys_list = [self._sanitize_key(k) for k in keys]
        loop = asyncio.get_event_loop()

        async def _fetch_one(key: str) -> tuple[str, bytes | None]:
            resp = await fetch(f"{base}/{key}")
            if resp.ok:
                buf = await resp.arrayBuffer()
                return key, buf.to_bytes()
            return key, None

        async def _fetch_all() -> list[tuple[str, bytes | None]]:
            return await asyncio.gather(*(_fetch_one(k) for k in keys_list))

        try:
            results = loop.run_until_complete(_fetch_all())
        except Exception:
            # run_until_complete on the live pyodide loop requires JSPI
            # (WebAssembly stack switching), which e.g. Firefox lacks. Fall
            # back to sequential synchronous XHR via the pyodide_http-patched
            # urllib — legal in a worker.
            results = [(k, self._http_get(k)) for k in keys_list]
        # Cache successful fetches in-session (idempotent for the fallback
        # path, which already wrote via `_http_get`) so repeat reads stay
        # local and the export manifest covers HTTP-fetched blobs.
        for key, data in results:
            if data is not None:
                self._inner.put(key, data)
                self._touched_keys.add(key)
            yield key, data


class LazyLoader(BasePersistenceLoader):
    _store_cls: type[LazyStore] = LazyStore

    def __init__(
        self,
        name: str,
        store: Store | None = None,
        signer: CacheSigner | _Unset | None = _SIGNER_UNSET,
        trusted_signers: Iterable[str] | _Unset | None = _TRUSTED_UNSET,
        verification: str | _Unset = _VERIFICATION_UNSET,
    ) -> None:
        """Create a LazyLoader.

        `signer`, `trusted_signers`, and `verification`, when left at their
        defaults, fall back to the session's config-derived policy
        (`SigningPolicy` on the cache state); an explicitly passed value always
        takes precedence.

        Args:
            name: Cache namespace / directory name.
            store: Backing store.  Defaults to `LazyStore` (file-based).
            signer: :class:`~marimo._save.signing.CacheSigner` for Ed25519
                manifest signing (write) and verification (read).  A loader
                always trusts its own signer's key, so the common case — one
                signer that both signs and verifies — needs nothing else.
                Pass `signer=None` to explicitly disable signing.  When
                omitted, the signer comes from the session's frozen
                `SigningPolicy` (resolved once, before any `.env` loads, from
                the config `private_key_path` or
                `MARIMO_CACHE_SIGNING_PRIVATE_KEY`); if none is configured, a
                machine-local key in `marimo_state_dir()/cache_signing_key.pem`
                is loaded or generated for local file stores only — shared/remote
                stores use only an explicitly configured key, since an auto key
                is unverifiable elsewhere. Resolves to `None` when the
                `cryptography` package is not installed, so verified caching
                remains unavailable.
            trusted_signers: Fingerprint strings (`"SHA256:<base64>"` from
                :func:`~marimo._save.signing.fingerprint`) that this loader
                trusts, in addition to its own signer (always trusted for its
                own writes).  An entry verifies when it is signed directly by a
                trusted fingerprint's key.  Padded or urlsafe fingerprints are
                normalized to canonical form.
            verification: Posture — `"off"` (default), `"on"`, or `"strict"`.
                `off` neither signs nor verifies (legacy opt-out).  `on` signs
                on write and, on read, serves only entries that verify against
                a trusted key; an unverifiable entry misses and is recomputed
                (fail-safe).  `strict` is like `on` but raises
                :class:`~marimo._save.signing.CacheSignatureError` on an
                unverifiable entry (fail-closed).  `strict` also requires a
                signing/verification capability at construction.  When no
                capability exists (no `cryptography`, or neither a signer nor
                `trusted_signers`), `on` keeps verifying — every read misses
                and every write is skipped, with a one-time warning — rather
                than serving unsigned data. This also applies to local and
                same-origin WebAssembly stores.
        """
        state = _cache_state()
        # An unset arg falls back to the session's config-derived policy (trust
        # anchored in user/env config only; see SigningPolicy). Explicit args
        # always win: `trusted_signers=set()` means "no trust", not "use policy".
        policy = state.signing_policy
        if isinstance(verification, _Unset):
            verification = (
                policy.verification
                if policy is not None
                else DEFAULT_VERIFICATION
            )
        else:
            verification = normalize_verification(verification, strict=True)
        if isinstance(trusted_signers, _Unset):
            trusted_signers = (
                policy.trusted_signers if policy is not None else None
            )
        if (
            isinstance(signer, _Unset)
            and policy is not None
            and policy.signer is not None
        ):
            signer = policy.signer
        if (
            not isinstance(signer, (_Unset, CacheSigner))
            and signer is not None
        ):
            raise TypeError(
                "signer must be a CacheSigner or None, got "
                f"{type(signer).__name__}."
            )
        loaders = state.active_lazy_loaders
        if store is None:
            ctx = safe_get_context()
            if (
                verification == "off"
                and ctx is not None
                and ctx.cache.store_from_untrusted_origin
            ):
                store = self._store_cls()
            else:
                # Reuse the store across recreations of a named loader (State GC,
                # partial reconstruction) so cached data survives.
                prev = loaders.get(name)
                store = (
                    prev.store if prev is not None else self._default_store()
                )
        super().__init__(name, "jsonl", store)
        self._pending: list[threading.Thread] = []
        self._pending_writes: dict[str, threading.Event] = {}
        self._pending_write_lock = threading.Lock()
        self._trusted_fingerprints = normalize_fingerprints(trusted_signers)
        self._verification = verification
        self._degrade_warned = False
        self._write_skip_warned = False
        # Store the signer unresolved (the `signer` property auto-resolves an
        # `_Unset` sentinel on first access). Deferring means verification='off'
        # — which never signs or verifies — doesn't load or mint a machine-local
        # key (avoiding a stray cache_signing_key.pem and read-only-state-dir
        # warnings for a caller who opted out). on/strict resolve it below.
        self._signer: CacheSigner | _Unset | None = signer
        # Fail fast on an impossible strict configuration (no crypto, or no
        # signer and no trusted_signers). This reads `self.signer` for
        # verify/strict (resolving the key), but returns early for 'off'.
        # Register only afterwards so a rejected loader never lingers in the
        # active registry (which would otherwise be returned to a later
        # same-named lookup).
        self._effective_verification()
        loaders[name] = self

    def _default_store(self) -> Store:
        """The session's configured `cache.store`, wrapped for key tracking.

        Every other persistent loader reads `get_context().cache.store`, so a
        configured tiered or remote store must reach the default lazy loader
        too. Outside a kernel, fall back to the plain file-backed store.
        """
        ctx = safe_get_context()
        if ctx is None:
            return self._store_cls()
        configured = ctx.cache.store
        if isinstance(configured, LazyStore):
            return configured
        return self._store_cls(configured)

    def clear(self) -> None:
        self.flush()
        super().clear()

    def _resolve_unset_signer(self) -> CacheSigner | None:
        """Auto-resolve the signer for an unset value, matching __init__.

        A local file store auto-generates (or loads) a machine-local key so the
        loader signs its own writes — *even when* `trusted_signers` is also
        configured. Composing trust with signing this way means adding a
        teammate's fingerprint to also trust their caches never silently turns
        off signing of our own writes (which would otherwise leave the loader
        read-only). Shared/remote stores don't auto-generate — an auto key is
        unverifiable by other machines — so they use only an explicitly
        configured key.
        """
        auto_generate = _is_local_file_store(self.store)
        policy = _cache_state().signing_policy
        if policy is not None:
            # The env identity was frozen into policy.signer before any `.env`
            # loaded; here only the machine-local auto key remains, resolved at
            # the frozen path so a polluted env can't redirect it.
            return _get_machine_signer(
                policy.state_key_path, auto_generate=auto_generate
            )
        # No session policy (library use outside the kernel): no `.env` freeze
        # window exists, so full resolution including env is safe.
        return _get_default_signer(auto_generate=auto_generate)

    def _can_verify(self) -> bool:
        from marimo._dependencies.dependencies import DependencyManager

        return DependencyManager.cryptography.has() and bool(
            self.signer is not None or self._trusted_fingerprints
        )

    def _effective_verification(self) -> str:
        """Check verification capability without weakening the requested policy."""
        # Recompute on each call so reconfiguration through setattr honors
        # the current signer and verification settings in any caller order.
        if self._verification == "off":
            return "off"

        from marimo._dependencies.dependencies import DependencyManager

        if not DependencyManager.cryptography.has():
            if self._verification == "strict":
                raise ValueError(
                    "verification='strict' cache signing requires the "
                    "'cryptography' package, which is not installed."
                )
            self._warn_no_trust_anchor(
                "the 'cryptography' package is not installed"
            )
        elif self.signer is None and not self._trusted_fingerprints:
            if self._verification == "strict":
                raise ValueError(
                    "verification='strict' requires a signer or trusted_signers to "
                    "verify against, but neither is configured. Pass "
                    "signer=CacheSigner.from_public_key_pem(...) or "
                    "trusted_signers={fingerprint, ...}."
                )
            # A local directory can arrive with a cloned repository, and a
            # same-origin store does not establish trust in its signing key.
            self._warn_no_trust_anchor("no signer or trusted_signers is set")
        return self._verification

    def _warn_no_trust_anchor(self, reason: str) -> None:
        """One-time warning: the loader currently cannot verify anything.

        'on' is kept (never downgraded to 'off') so unverified bytes are
        never served — the consequence is that every read misses and every
        write is skipped until the loader can verify again (`reason` names
        what's missing).
        """
        if not self._degrade_warned:
            self._degrade_warned = True
            LOGGER.warning(
                "LazyLoader verification=%r cannot verify cache entries (%s): every "
                "read misses and writes are skipped. Install 'cryptography' "
                "and set MARIMO_CACHE_SIGNING_PRIVATE_KEY (to sign+verify) or "
                "MARIMO_CACHE_SIGNING_PUBLIC_KEY (to verify only), or pass "
                "trusted_signers=..., to use the cache; or verification='off' to cache "
                "without signing.",
                self._verification,
                reason,
            )

    # Property accessors so LoaderPartial.create_or_reconfigure() can update
    # signer / trusted_signers / verification via setattr() using the constructor
    # argument names.
    @property
    def signer(self) -> CacheSigner | None:
        # Auto-resolve the _Unset sentinel on first access. When 'off' we
        # never sign or verify, so don't load or mint a key — return None
        # without caching it, so a later reconfigure to verify/strict still
        # resolves (see __init__).
        if isinstance(self._signer, _Unset):
            if self._verification == "off":
                return None
            self._signer = self._resolve_unset_signer()
        return self._signer

    @signer.setter
    def signer(self, value: CacheSigner | _Unset | None) -> None:
        # Validate up front (mirrors __init__) so a bad reconfigure fails here
        # rather than as an AttributeError mid-save.
        if not isinstance(value, (_Unset, CacheSigner)) and value is not None:
            raise TypeError(
                "signer must be a CacheSigner or None, got "
                f"{type(value).__name__}."
            )
        # NB. store the sentinel unresolved; the `signer` property defers
        # resolution (and skips it when 'off'). Resolving here would
        # mint/load a machine-local key when reconfiguring an 'off' loader.
        self._signer = value

    @property
    def trusted_signers(self) -> frozenset[str]:
        # Frozen copy so mutating the return value can't bypass
        # normalize_fingerprints — assign to the property to change trust.
        return frozenset(self._trusted_fingerprints)

    @trusted_signers.setter
    def trusted_signers(self, value: Iterable[str] | None) -> None:
        self._trusted_fingerprints = normalize_fingerprints(value)

    @property
    def verification(self) -> str:
        return self._verification

    @verification.setter
    def verification(self, value: str) -> None:
        # No capability fail-fast here: create_or_reconfigure() applies kwargs
        # via setattr in caller order, so a signer set in the same reconfigure
        # may not be applied yet. _effective_verification() enforces the
        # capability invariant at load/save time; __init__ enforces it for
        # direct construction.
        self._verification = normalize_verification(value, strict=True)

    def flush(self) -> None:
        """Wait for all pending background writes to complete."""
        for t in self._pending:
            t.join()
        self._pending.clear()
        with self._pending_write_lock:
            self._pending_writes.clear()

    @classmethod
    def flush_all(cls) -> None:
        """Drain pending background writes for every active loader."""
        for loader in cls.active_loaders():
            loader.flush()

    @classmethod
    def export_keys(cls) -> list[str]:
        """Keys this session produced, merged across every active loader.

        Flush first if the result must reflect pending background writes.
        """
        return sorted(
            {
                key
                for loader in cls.active_loaders()
                for key in loader.store.export_keys()
            }
        )

    @classmethod
    def active_loaders(cls) -> list[LazyLoader]:
        """Loaders the current session has created (for flush/export)."""
        return list(_cache_state().active_lazy_loaders.values())

    def _write_context(
        self, manifest_key: str
    ) -> AbstractContextManager[None]:
        """Register a write and order it after earlier writes to the same key."""
        done = threading.Event()
        with self._pending_write_lock:
            previous = self._pending_writes.get(manifest_key)
            self._pending_writes[manifest_key] = done

        @contextmanager
        def write() -> Iterator[None]:
            try:
                if previous is not None:
                    previous.wait()
                yield
            finally:
                done.set()

        return write()

    def _await_write(self, manifest_key: str) -> None:
        """Wait for this loader's pending write of the manifest."""
        with self._pending_write_lock:
            done = self._pending_writes.get(manifest_key)
        if done is None:
            return
        done.wait()
        with self._pending_write_lock:
            if self._pending_writes.get(manifest_key) is done:
                del self._pending_writes[manifest_key]

    def cache_hit(self, key: HashKey) -> bool:
        self._await_write(str(self.build_path(key)))
        return super().cache_hit(key)

    def mark_stale(self, manifest_key: str) -> None:
        """Force this manifest to miss for the rest of the session."""
        _cache_state().stale_keys.add(manifest_key)

    def load_cache(
        self,
        key: HashKey,
        glbls: dict[str, Any] | None = None,
    ) -> Cache | None:
        del glbls
        # Resolve the effective posture before the try so an impossible strict
        # configuration surfaces as a ValueError rather than being swallowed
        # as a generic miss by the except clause below.
        verification = self._effective_verification()
        if verification != "off" and not self._can_verify():
            return None
        manifest_key = str(self.build_path(key))
        # Invalidated for re-execution this session.
        if manifest_key in _cache_state().stale_keys:
            return None
        self._await_write(manifest_key)
        blob: bytes | None = None
        try:
            blob = self.store.get(manifest_key)
            if not blob:
                return None
            return self.restore_cache(key, blob)
        except CacheSignatureError as e:
            # Evict the rejected manifest + its blobs. On WASM this clears the
            # HTTP-fetched bytes from the session store (and poisons the keys
            # so they aren't re-fetched), so tampered data can't be re-served
            # or swept into a later export bundle via export_keys(); no-op
            # natively, where a non-strict recompute overwrites the entry.
            # Any manifest that fails to verify against a trusted key reaches
            # here (bad signature, unsigned, or an untrusted key), so it is
            # never served unverified — see _resolve_effective_signer.
            self._on_restore_failure(key, blob)
            if verification == "strict":
                raise
            # verify (fail-safe): degrade to cache miss rather than crashing;
            # the entry is recomputed rather than served unverified.
            LOGGER.warning(
                "Cache signature verification failed (treating as "
                "cache miss): %s",
                e,
            )
            return None
        except Exception as e:
            LOGGER.warning("Failed to restore lazy cache: %s", e)
            self._on_restore_failure(key, blob)
            return None

    def _on_restore_failure(
        self, key: HashKey, manifest_blob: bytes | None
    ) -> None:
        """Hook after a failed restore. No-op natively; the WASM variant
        evicts and poisons the bad keys so HTTP won't re-fetch them."""

    def _direct_candidates(self, cache_data: CacheSchema) -> list[CacheSigner]:
        """Candidate verifier keys for the direct path, in priority order:
        this loader's own signer (always trusted for its own writes), then the
        manifest's declared signer key when its fingerprint is in
        `trusted_signers`."""
        candidates: list[CacheSigner] = []
        own = self.signer
        if own is not None:
            candidates.append(own)
        declared = cache_data.meta.signer_public_key
        if declared:
            try:
                if fingerprint(declared) in self._trusted_fingerprints:
                    candidates.append(
                        CacheSigner.from_public_key_pem(declared)
                    )
            except Exception:
                # A malformed/unsupported declared key can't be a direct
                # candidate (parsing it can raise ValueError,
                # CacheSignatureError, or cryptography's UnsupportedAlgorithm,
                # none of which subclass a common base) — swallow it here so a
                # strict loader still raises "unverifiable" downstream instead
                # of escaping to the generic-miss handler. The own-signer
                # candidate may still verify.
                pass
        return candidates

    def _resolve_effective_signer(
        self, cache_data: CacheSchema, verification: str
    ) -> CacheSigner | None:
        """Verify the manifest and return the signer that validated it.

        In `off` returns `None` without checking (data served as-is).
        In `verify`/`strict` the entry must verify against a trusted key:
        this loader's own signer (implicitly trusted for its own writes), or
        the manifest's declared signer key when its fingerprint is in
        `trusted_signers`. Anything else raises `CacheSignatureError`, so
        unverifiable data is recomputed (verify) or rejected (strict) — never
        deserialized.

        Returning the verifying signer (non-`None`) enables the blob-hash
        checks downstream.

        Note: a cache written by another machine's auto-generated key on a
        shared or committed cache dir won't match any trusted fingerprint, so
        it misses (recomputes) rather than being accepted. To share a cache
        across machines, configure a shared signing key
        (`MARIMO_CACHE_SIGNING_*`) or add the writer's fingerprint to
        `trusted_signers`.
        """
        if verification == "off":
            return None
        if not self._can_verify():
            raise CacheSignatureError(
                "Cache verification capability is unavailable."
            )

        sig = cache_data.meta.signature
        if sig is None:
            raise CacheSignatureError(
                f"A cache entry is unsigned, but this loader verifies cache "
                f"signatures (verification={self._verification!r}). The entry "
                "may predate "
                f"signing or was tampered with; it will be recomputed.\n"
                f"To recover, call cache_clear() on the cached function or "
                f"context manager."
            )

        signable = _signable_bytes(cache_data)
        for verifier in self._direct_candidates(cache_data):
            try:
                verifier.verify(signable, sig)
                return verifier
            except CacheSignatureError:
                continue

        raise CacheSignatureError(
            "A cache entry could not be verified against any trusted signer — "
            "its signature is invalid or was made by an untrusted key. The "
            "entry will be recomputed.\n"
            "To recover, call cache_clear() on the cached function or context "
            "manager."
        )

    def restore_cache(self, key: HashKey, blob: bytes) -> Cache:
        verification = self._effective_verification()
        try:
            cache_data = msgspec.json.decode(blob, type=CacheSchema)
        except msgspec.DecodeError as e:
            # NB. under strict an undecodable/tampered manifest is a trust
            # anomaly (fail-closed), not the silent miss verify/off treat it as.
            if verification == "strict":
                raise CacheSignatureError(
                    "A cache manifest could not be decoded "
                    "(verification='strict'). "
                    "The cache may be corrupted or was modified outside of "
                    "marimo.\n"
                    "To recover, call cache_clear() on the cached function or "
                    "context manager."
                ) from e
            raise

        # Guard: the manifest must describe the entry we asked for, checked
        # before any blob I/O or deserialization (otherwise it is only caught
        # in cache_attempt() after every blob has already been
        # pickle.loads()-ed). The hash is inside the signed bytes, so under a
        # verifying a mismatch is a trust anomaly (a corrupt, misfiled, or
        # substituted manifest): strict surfaces it (fail-closed), while
        # verify/off treat it as a generic miss (recompute).
        if cache_data.hash != key.hash:
            if verification == "strict":
                raise CacheSignatureError(
                    f"A cache manifest's hash {cache_data.hash!r} does not "
                    f"match the requested key {key.hash!r} "
                    "(verification='strict'). "
                    f"The cache may be corrupted or was modified outside of "
                    f"marimo.\n"
                    f"To recover, call cache_clear() on the cached function or "
                    f"context manager."
                )
            raise FileNotFoundError(
                f"Cache manifest hash {cache_data.hash!r} does not match the "
                f"requested key {key.hash!r}"
            )

        # Manifest verification (synchronous, before any blob I/O). Returns the
        # signer that validated the manifest (which enables blob-hash checking
        # below), or None when 'off'. Raises CacheSignatureError when a
        # verify/strict loader cannot verify the entry — load_cache then misses
        # (verify) or re-raises (strict).
        effective_signer = self._resolve_effective_signer(
            cache_data, verification
        )

        blob_hash_map = cache_data.meta.blob_hashes  # {} for unsigned entries

        # Collect references to load
        ref_vars: dict[str, str] = {}
        ref_type_hints: dict[str, str | None] = {}
        variable_hashes: dict[str, str] = {}
        # Instances of cell-defined (__main__) classes are deferred: their
        # class must be re-exec'd into __main__ before the blob can unpickle.
        deferred: dict[str, tuple[str, str]] = {}
        # Defs whose blob we skip fetching because the value can't be
        # materialized here anyway (its module is absent). Maps to the
        # type_hint so the `UnhashableStub` can name what it stood in for.
        unresolvable: dict[str, str | None] = {}
        for var_name, item in cache_data.defs.items():
            if item.reference is not None and var_name in cache_data.ui_defs:
                ref_vars[var_name] = item.reference
            elif item.reference is not None:
                if item.type_hint and item.type_hint.startswith("__main__."):
                    deferred[var_name] = (
                        item.reference,
                        item.type_hint.rsplit(".", 1)[-1],
                    )
                elif not _module_available(item.type_hint):
                    unresolvable[var_name] = item.type_hint
                else:
                    ref_vars[var_name] = item.reference
                    ref_type_hints[item.reference] = item.type_hint
            if item.hash:
                variable_hashes[var_name] = item.hash

        # Eagerly resolve return value reference alongside defs
        return_ref: str | None = None
        return_type_hint: str | None = None
        if (
            cache_data.meta.return_value
            and cache_data.meta.return_value.reference
        ):
            return_ref = cache_data.meta.return_value.reference
            return_type_hint = cache_data.meta.return_value.type_hint

        unique_keys = set(ref_vars.values())
        if return_ref:
            unique_keys.add(return_ref)
        unpickled = self._read_blobs(
            unique_keys,
            ref_type_hints,
            return_ref,
            return_type_hint,
            blob_hash_map,
            effective_signer,
        )

        # Distribute to defs
        defs: dict[str, Any] = {}
        for var_name, item in cache_data.defs.items():
            if var_name in unresolvable:
                # Module absent, blob never fetched — stand in an
                # `UnhashableStub` carrying the persisted digest so a consumer
                # reproduces its key.
                defs[var_name] = UnhashableStub(
                    var_name=var_name,
                    type_name=unresolvable[var_name],
                    content_hash=variable_hashes.get(var_name, ""),
                )
            elif var_name in deferred:
                ref, requires = deferred[var_name]
                # Read the bytes now (via this loader's store); defer only
                # the unpickle until Cache.restore has materialized the class.
                raw = self.store.get(ref)
                if not raw:
                    raise _incomplete_cache_error(effective_signer)
                # Deferred blobs bypass `_read_blobs`, so verify the signed
                # blob hash here too — before these bytes are ever unpickled
                # by `ReferenceStub.load` during `Cache.restore`.
                _verify_signed_blob(ref, raw, blob_hash_map, effective_signer)
                stub = ImmediateReferenceStub(
                    ReferenceStub(ref, hash_value=item.hash or "", blob=raw)
                )
                # Tag the cell class this instance needs materialized first.
                stub.requires = requires
                defs[var_name] = stub
            elif var_name in ref_vars:
                ref_key = ref_vars[var_name]
                val = unpickled.get(ref_key)
                if var_name in cache_data.ui_defs and isinstance(val, dict):
                    defs[var_name] = val[var_name]
                elif isinstance(val, UnhashableStub):
                    # NB. carry the persisted digest so a consumer reproduces
                    # its key without the value.
                    defs[var_name] = UnhashableStub(
                        var_name=var_name,
                        type_name=val.type_name,
                        error_msg=val.error_msg,
                        content_hash=variable_hashes.get(var_name, ""),
                    )
                else:
                    defs[var_name] = val
            else:
                defs[var_name] = from_item(item, var_name)

        if return_ref and return_ref in unpickled:
            return_item = unpickled[return_ref]
        elif cache_data.meta.return_value:
            return_item = from_item(cache_data.meta.return_value, "return")
        else:
            return_item = None

        return Cache(
            hash=cache_data.hash,
            cache_type=cache_data.cache_type.value,
            stateful_refs=set(cache_data.stateful_refs),
            defs=defs,
            meta={
                "version": cache_data.meta.version or MARIMO_CACHE_VERSION,
                "return": return_item,
                "variable_hashes": variable_hashes,
            },
            hit=True,
        )

    def _deserialize_blob(
        self,
        key: str,
        data: bytes,
        ref_type_hints: dict[str, str | None],
        return_ref: str | None,
        return_type_hint: str | None,
        blob_hash_map: dict[str, str] | None = None,
        effective_signer: CacheSigner | None = None,
    ) -> Any:
        # Verify the blob hash before deserialization so a tampered blob never
        # reaches pickle.loads. Raises CacheSignatureError (propagated by the
        # callers) on mismatch or a missing hash under a verified manifest.
        _verify_signed_blob(key, data, blob_hash_map, effective_signer)
        ext = Path(key).suffix
        deserialize = BLOB_DESERIALIZERS.get(
            ext, BLOB_DESERIALIZERS[".pickle"]
        )
        type_hint = ref_type_hints.get(key) or (
            return_type_hint if key == return_ref else None
        )
        try:
            return deserialize(data, type_hint)
        except ModuleNotFoundError as e:
            # Raise if we need something for return, otherwise defer to a stub.
            if key == return_ref:
                raise
            return UnhashableStub(error_msg=str(e), type_name=type_hint)

    def _read_blobs(
        self,
        unique_keys: set[str],
        ref_type_hints: dict[str, str | None],
        return_ref: str | None,
        return_type_hint: str | None,
        blob_hash_map: dict[str, str] | None = None,
        effective_signer: CacheSigner | None = None,
    ) -> dict[str, Any]:
        """Read + deserialize blobs in parallel via threads."""
        results: queue.Queue[tuple[str, Any]] = queue.Queue()
        # Threads append here on a signed-hash mismatch. list.append is
        # thread-safe under the GIL. Surfaced as the first error after join so
        # a strict loader raises rather than degrading to a
        # generic cache miss.
        errors: list[CacheSignatureError] = []

        def _load_blob(key: str) -> None:
            try:
                data = self.store.get(key)
                if data:
                    results.put(
                        (
                            key,
                            self._deserialize_blob(
                                key,
                                data,
                                ref_type_hints,
                                return_ref,
                                return_type_hint,
                                blob_hash_map,
                                effective_signer,
                            ),
                        )
                    )
                else:
                    results.put((key, _BlobStatus.MISSING))
            except CacheSignatureError as exc:
                errors.append(exc)
                results.put((key, _BlobStatus.MISSING))
            except Exception as e:
                # Hash verification precedes deserialization, so bytes that
                # reach here are authentic — a failure is an environment issue,
                # not tampering. Recompute rather than flag corruption.
                LOGGER.warning("Failed to deserialize blob %s: %s", key, e)
                results.put((key, _BlobStatus.UNREADABLE))

        threads = [
            threading.Thread(target=_load_blob, args=(key,))
            for key in unique_keys
        ]
        for t in threads:
            t.start()
        unpickled: dict[str, Any] = {}
        missing = False
        unreadable = False
        try:
            # Drain all N results (one per key) and join before deciding.
            # Raising on the first MISSING dequeued would let a genuinely
            # missing blob mask a concurrent thread's signed-hash mismatch,
            # routing a strict loader through the generic-miss path instead of
            # raising. Each error thread appends to `errors` before putting its
            # MISSING, so after the full drain `errors` is complete.
            for _ in unique_keys:
                key, val = results.get()
                if val is _BlobStatus.MISSING:
                    missing = True
                elif val is _BlobStatus.UNREADABLE:
                    unreadable = True
                else:
                    unpickled[key] = val
        finally:
            for t in threads:
                t.join()
        # Precedence: a hash mismatch or a genuinely-missing blob under a
        # verified manifest is a trust anomaly (strict raises); an
        # authentic-but-unreadable blob is a plain miss (recompute) under every
        # posture, matching the deserializers' documented recompute fallback.
        if errors:
            raise errors[0]
        if missing:
            raise _incomplete_cache_error(effective_signer)
        if unreadable:
            raise FileNotFoundError(
                "Incomplete cache: a blob could not be deserialized"
            )
        return unpickled

    def save_cache(self, cache: Cache) -> bool:
        # Reap completed threads
        self._pending = [t for t in self._pending if t.is_alive()]

        # Fresh load, so invalidate the "stale" marker.
        _cache_state().stale_keys.discard(str(self.build_path(cache.key)))

        path = Path(self.name) / cache.hash
        # Copy so per-def digests below don't mutate the cache's meta.
        variable_hashes = dict(cache.meta.get("variable_hashes", {}))
        return_item = to_item(
            path, cache.meta.get("return", None), var_name="return"
        )
        if return_item.reference:
            # Normalize base name to "return" while preserving format extension.
            ext = Path(return_item.reference).suffix
            return_item.reference = (path / f"return{ext}").as_posix()

        try:
            cache_type_enum = CacheType(cache.cache_type)
        except ValueError:
            cache_type_enum = CacheType.UNKNOWN

        # Separate vars by loader strategy
        format_vars: dict[str, dict[str, Any]] = {}  # loader → {var: obj}
        ui_vars: dict[str, Any] = {}
        defs_dict: dict[str, Item] = {}
        ui_defs_list: list[str] = []

        for var, obj in cache.defs.items():
            if var not in variable_hashes:
                # NB. persist a digest for data primitives so a consumer
                # reproduces its key without the value.
                digest = _maybe_content_digest(obj)
                if digest:
                    variable_hashes[var] = digest
            loader = maybe_update_lazy_stub(obj)
            item = to_item(
                path,
                obj,
                var_name=var,
                loader=loader,
                hash=variable_hashes.get(var, ""),
            )
            defs_dict[var] = item
            if item.import_ref is not None:
                # Re-importable reference: lives inline in the manifest,
                # no blob to write.
                continue
            if loader == "ui":
                ui_vars[var] = obj
                ui_defs_list.append(var)
            elif loader != "inline":
                format_vars.setdefault(loader, {})[var] = obj

        version = cache.meta.get("version", MARIMO_CACHE_VERSION)

        # Use property to normalise any stale _Unset sentinel.
        signer = self.signer
        verification = self._effective_verification()
        # Sign only when verifying: 'off' writes unsigned (legacy), and a
        # signer without a private key can't sign at all.
        signing = (
            verification != "off"
            and self._can_verify()
            and signer is not None
            and signer.can_sign
        )

        if verification != "off" and not signing:
            # NB. skip rather than write: an unsigned entry only pollutes the
            # store with data every verifying reader rejects on load.
            if not self._write_skip_warned:
                self._write_skip_warned = True
                LOGGER.warning(
                    "LazyLoader verification=%r cannot sign cache entries (no private "
                    "signing key is available), so this write was skipped — an "
                    "unsigned entry would be rejected on load. Install "
                    "'cryptography' and set MARIMO_CACHE_SIGNING_PRIVATE_KEY "
                    "(or pass a private-key signer) to write signed entries, or "
                    "use verification='off' to write unsigned.",
                    verification,
                )
            return False

        # Blob digests collected while writing; embedded + signed by
        # `_encode_manifest` on the signed path (stays empty otherwise).
        blob_hashes: dict[str, str] = {}

        def _encode_manifest() -> bytes:
            # Encoded after the blobs so any `unserializable_type` marks set
            # by `_put_or_mark_unserializable` are reflected in the manifest,
            # and (when signing) every blob hash has been collected.
            if signing:
                manifest_signer = expect(
                    signer, "Cache signing is enabled without a signer"
                )
                base_schema = CacheSchema(
                    hash=cache.hash,
                    cache_type=cache_type_enum,
                    stateful_refs=list(cache.stateful_refs),
                    defs=defs_dict,
                    meta=Meta(
                        version=version,
                        return_value=return_item,
                        blob_hashes=blob_hashes,
                        signer_public_key=manifest_signer.public_key_pem(),
                        signature=None,
                    ),
                    ui_defs=ui_defs_list,
                )
                sig = manifest_signer.sign(_signable_bytes(base_schema))
                signed_meta = msgspec.structs.replace(
                    base_schema.meta, signature=sig
                )
                return msgspec.json.encode(
                    msgspec.structs.replace(base_schema, meta=signed_meta)
                )
            return msgspec.json.encode(
                CacheSchema(
                    hash=cache.hash,
                    cache_type=cache_type_enum,
                    stateful_refs=list(cache.stateful_refs),
                    defs=defs_dict,
                    meta=Meta(
                        version=version,
                        return_value=return_item,
                    ),
                    ui_defs=ui_defs_list,
                )
            )

        # Capture values for the background thread
        store = self.store
        return_ref = return_item.reference
        return_value = cache.meta.get("return", None)
        return_loader = (
            maybe_update_lazy_stub(return_value)
            if return_value is not None
            else "pickle"
        )
        manifest_key = str(self.build_path(cache.key))

        def _put_or_mark_unserializable(
            key: str,
            value: Any,
            loader: str,
            items: list[Item],
            var_name: str = "",
        ) -> bool:
            """Store one blob; on serialization failure write no blob and
            instead mark each manifest `Item` with `unserializable_type`.

            Returns `True` when the blob was stored, `False` when it was
            marked unserializable. Records the blob digest for the signed
            manifest when the loader is signing.
            """
            # Serializer defaults can fail, so fall back to pickle in those cases.
            serializers: dict[str, Callable[[Any], bytes]] = {
                loader: BLOB_SERIALIZERS.get(loader, pickle.dumps),
                "pickle": pickle.dumps,
            }
            try:
                for suffix, serialize in serializers.items():
                    try:
                        data = serialize(value)
                    except Exception as e:
                        error = e
                        continue
                    if suffix != loader:
                        key = Path(key).with_suffix(f".{suffix}").as_posix()
                        for item in items:
                            item.reference = key
                    break
                else:
                    raise error
                store.put(key, data)
                if signing:
                    blob_hashes[key] = _sha256hex(data)
            except Exception as e:
                LOGGER.warning(
                    "Failed to serialize %s for cache; marking "
                    "unserializable: %s",
                    var_name or key,
                    e,
                )
                fallback = f"{type(value).__module__}.{type(value).__name__}"
                for item in items:
                    type_name = item.type_hint or fallback
                    item.reference = None
                    # NB. keep item.hash — the content digest stays valid even
                    # when the value blob can't be pickled.
                    item.type_hint = None
                    item.unserializable_type = type_name
                return False
            return True

        write_context = self._write_context(manifest_key)

        def _serialize_and_write() -> None:
            """Serialize and write blobs, then the manifest."""
            with write_context:
                try:
                    # An empty partial marker claims the blob directory until
                    # the manifest lands, so a prune that runs meanwhile
                    # leaves the blobs alone. A writer that dies leaves the
                    # claim behind, and `marimo cache prune --force` sweeps
                    # it with the blobs. Only the local file stores hold a
                    # claim, because only they are pruned.
                    claim = partial_write_name(manifest_key)
                    for local in _file_stores(store):
                        # A tier that cannot be written is skipped, as the
                        # tiered store skips it for the blobs.
                        try:
                            local.put(claim, b"")
                        except Exception as e:
                            LOGGER.warning("Could not claim %s: %s", path, e)
                    if return_ref:
                        _put_or_mark_unserializable(
                            return_ref,
                            return_value,
                            return_loader,
                            [return_item],
                            "return",
                        )
                    if ui_vars:
                        ui_key = (path / _UI_BLOB).as_posix()
                        ui_ok = _put_or_mark_unserializable(
                            ui_key,
                            ui_vars,
                            "pickle",
                            [defs_dict[v] for v in ui_defs_list],
                            "ui",
                        )
                        if not ui_ok:
                            # UI defs restore from the UI blob through `ui_defs`,
                            # bypassing the per-Item marks. Drop them from
                            # `ui_defs` so restore routes through the now-marked
                            # Items instead, and clear any stale blob lingering
                            # from a prior run at this same hash path (which would
                            # otherwise load as a phantom hit).
                            ui_defs_list.clear()
                            try:
                                store.clear(ui_key)
                            except Exception:
                                LOGGER.warning(
                                    "Failed to clear stale ui blob %s", ui_key
                                )
                    for loader, vars_dict in format_vars.items():
                        for var, obj in vars_dict.items():
                            _put_or_mark_unserializable(
                                (path / f"{var}.{loader}").as_posix(),
                                obj,
                                loader,
                                [defs_dict[var]],
                                var,
                            )
                    # Manifest last — readers check for it to detect complete
                    # writes, and it now carries any unserializable marks set above
                    # plus (when signing) the signed blob hashes and signature.
                    store.put(manifest_key, _encode_manifest())
                    for local in _file_stores(store):
                        try:
                            local.clear(claim)
                        except Exception as e:
                            LOGGER.warning("Could not release %s: %s", path, e)
                except Exception:
                    LOGGER.exception(
                        "Failed to write cache blobs for %s", path
                    )

        self._dispatch_write(_serialize_and_write)
        return True

    def _dispatch_write(self, write_fn: Callable[[], None]) -> None:
        """Run the blob+manifest write on a background thread (native)."""
        t = threading.Thread(target=write_fn, daemon=False)
        t.start()
        self._pending.append(t)

    def to_blob(self, cache: Cache) -> bytes | None:
        # Not used — save_cache is overridden. Kept for interface compliance.
        del cache
        return None


class WasmLazyLoader(LazyLoader):
    """WASM variant of `LazyLoader`, selected once via the dual-loader
    registry (so the environment is never re-checked below)."""

    _store_cls = WasmLazyStore

    def _default_store(self) -> Store:
        # The browser session's shared dict store, not a configured
        # `cache.store`: WASM blobs are served from the notebook's own origin.
        return self._store_cls()

    def _read_blobs(
        self,
        unique_keys: set[str],
        ref_type_hints: dict[str, str | None],
        return_ref: str | None,
        return_type_hint: str | None,
        blob_hash_map: dict[str, str] | None = None,
        effective_signer: CacheSigner | None = None,
    ) -> dict[str, Any]:
        unpickled: dict[str, Any] = {}
        # The store handles concurrency (HTTP batch fetch in WASM). The WASM
        # variant pairs with a `WasmLazyStore` (see `_store_cls`), whose
        # `get_batch` fetches concurrently; `get_batch` is defined on every
        # `Store` so no narrowing is needed. A signed-hash mismatch raises
        # CacheSignatureError straight out of `_deserialize_blob`.
        for key, data in self.store.get_batch(unique_keys):
            if not data:
                raise _incomplete_cache_error(effective_signer)
            unpickled[key] = self._deserialize_blob(
                key,
                data,
                ref_type_hints,
                return_ref,
                return_type_hint,
                blob_hash_map,
                effective_signer,
            )
        return unpickled

    def _dispatch_write(self, write_fn: Callable[[], None]) -> None:
        write_fn()  # synchronous — no threads in Pyodide

    def _on_restore_failure(
        self, key: HashKey, manifest_blob: bytes | None
    ) -> None:
        manifest_path = str(self.build_path(key))
        blob_keys: list[str] = []
        if manifest_blob:
            try:
                cache_data = msgspec.json.decode(
                    manifest_blob, type=CacheSchema
                )
                for item in cache_data.defs.values():
                    if item.reference:
                        blob_keys.append(item.reference)
                if cache_data.meta.return_value and (
                    ref := cache_data.meta.return_value.reference
                ):
                    blob_keys.append(ref)
            except Exception:
                pass
        poisoned = _cache_state().poisoned_keys
        self.store.clear(manifest_path)
        poisoned.add(manifest_path)
        for blob_key in blob_keys:
            self.store.clear(blob_key)
            poisoned.add(blob_key)
