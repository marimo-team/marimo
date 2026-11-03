# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import dataclasses
import secrets
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

from marimo import _loggers
from marimo._messaging.mimetypes import KnownMimeType
from marimo._runtime.cell_lifecycle_item import CellLifecycleItem
from marimo._runtime.context import safe_get_context
from marimo._runtime.virtual_file.storage import (
    FileRegistration,
    SharedMemoryStorage,
    VirtualFileStorage,
    VirtualFileStorageManager,
)
from marimo._utils.data_uri import build_data_url
from marimo._utils.http import HTTPException, HTTPStatus
from marimo._utils.mime import guess_mime_type

if TYPE_CHECKING:
    from collections.abc import Iterable

    from marimo._messaging.types import Stream
    from marimo._runtime.context.types import RuntimeContext

LOGGER = _loggers.marimo_logger()


def random_filename(ext: str) -> str:
    return f"{secrets.token_urlsafe(16)}.{ext}"


@dataclasses.dataclass
class VirtualFile:
    url: str
    filename: str
    buffer: bytes

    def __init__(
        self,
        filename: str,
        buffer: bytes,
        url: str | None = None,
        as_data_url: bool = False,
    ) -> None:
        self.filename = filename
        self.buffer = buffer
        # Create a file URL with the buffer size
        # This is a hack so when we pull from shared memory we know how
        # many bytes to read.
        # Also, URL is intentionally relative, so it can be resolved with
        # different base URLs.
        if not as_data_url:
            self.url = url or f"./@file/{len(buffer)}-{filename}"
        else:
            mimetype = guess_mime_type(self.filename) or "text/plain"
            self.url = url or build_data_url(
                mimetype=cast(KnownMimeType, mimetype),
                data=base64.b64encode(buffer),
            )

    @staticmethod
    def from_external_url(url: str) -> VirtualFile:
        return VirtualFile(
            filename=url,
            buffer=b"",
            url=url,
        )

    @staticmethod
    def create_and_register(
        buffer: bytes, ext: str, *, cache: bool = False
    ) -> VirtualFile:
        """Create a virtual file and register it in the current context.

        Falls back to a data URL if no runtime context is available,
        virtual files aren't supported, or the buffer is empty. Set `cache`
        to reuse a static asset for the lifetime of this registry.
        """
        ctx = safe_get_context()
        if not buffer or ctx is None or not ctx.virtual_files_supported:
            return VirtualFile(random_filename(ext), buffer, as_data_url=True)
        if cache:
            return ctx.virtual_file_registry.create_cached(ext, buffer, ctx)
        return ctx.virtual_file_registry.create(ext, buffer, ctx)


EMPTY_VIRTUAL_FILE = VirtualFile(
    filename="empty.txt",
    # URL is intentionally relative, so it can be resolved with
    # different base URLs.
    url="@file/0-empty.txt",
    buffer=b"",
)


class VirtualFileLifecycleItem(CellLifecycleItem):
    def __init__(self, ext: str, buffer: bytes) -> None:
        self.ext = _without_leading_dot(ext)
        self.buffer = buffer
        # Not resolved until added to registry
        self._virtual_file: VirtualFile | None = None

    def add_to_cell_lifecycle_registry(self) -> None:
        ctx = safe_get_context()

        if ctx is not None:
            ctx.cell_lifecycle_registry.add(self)
        else:
            self.create(context=None)

    @property
    def virtual_file(self) -> VirtualFile:
        if self._virtual_file is None:
            raise RuntimeError("Virtual file is not initialized")
        return self._virtual_file

    def create(self, context: RuntimeContext | None) -> None:
        """Create the virtual file

        Every virtual file gets a unique random name. Uniqueness is
        required for reference counting.
        """
        if (
            not self.buffer
            or context is None
            or not context.virtual_files_supported
        ):
            self._virtual_file = VirtualFile(
                random_filename(self.ext), self.buffer, as_data_url=True
            )
        else:
            self._virtual_file = context.virtual_file_registry.create(
                self.ext, self.buffer, context
            )

    def dispose(self, context: RuntimeContext, deletion: bool) -> bool:
        # Remove the file if the refcount is 0, or if the cell is being
        # deleted. (We can't rely on when the refcount will be decremented, so
        # we need to check for deletion explicitly to prevent leaks.)
        if deletion or (
            context.virtual_file_registry.refcount(self.virtual_file.filename)
            <= 0
        ):
            context.virtual_file_registry.remove(self.virtual_file)
            return True
        # refcount > 0, so need to keep this disposal hook around
        return False


@dataclasses.dataclass
class VirtualFileRegistryItem:
    # number of HTML objects that are referencing this virtual file
    refcount: int
    cache_key: tuple[str, bytes] | None = None


@dataclasses.dataclass
class VirtualFileRegistry:
    """Registry of virtual files

    The registry maps virtual file filenames to their contents. Each
    registry item is reference counted: refcount > 0 means that an object
    exists somewhere that uses the virtual file.

    The registry itself doesn't maintain the reference counts, it only
    exposes methods for incrementing, decrementing, and getting the counts.
    """

    storage: VirtualFileStorage
    registry: dict[str, VirtualFileRegistryItem] = dataclasses.field(
        default_factory=dict
    )
    publisher: Stream | None = None
    shutting_down: bool = False

    _cached: dict[tuple[str, bytes], VirtualFile] = dataclasses.field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        # Set singleton reference for read_virtual_file()
        manager = VirtualFileStorageManager()
        if manager.storage is None:
            # Not set yet, _or_ was stale
            manager.storage = self.storage
        elif self.storage is not manager.storage:
            # Long running asgi apps, and embedded cases trigger this.
            LOGGER.debug(
                "Expected shared global storage but VirtualFileRegistry was initialized "
                "with new storage instance. Overriding with global storage.",
            )
            self.storage = manager.storage

    def __del__(self) -> None:
        self.shutdown()

    def has(self, filename: str) -> bool:
        return filename in self.registry

    def filenames(self) -> Iterable[str]:
        return self.registry.keys()

    def reference(self, filename: str) -> None:
        """Increment the reference count"""
        if filename in self.registry:
            self.registry[filename].refcount += 1

    def dereference(self, filename: str) -> None:
        """Decrement the reference count"""
        if filename in self.registry:
            self.registry[filename].refcount -= 1

    def refcount(self, filename: str) -> int:
        """Get the reference count"""
        if filename in self.registry:
            return self.registry[filename].refcount
        return 0

    def create_cached(
        self, ext: str, buffer: bytes, context: RuntimeContext
    ) -> VirtualFile:
        """Share one handle per (extension, contents) in this registry.

        Use for static assets such as Matplotlib's JS and CSS. Removing the
        file invalidates the URL for every caller that shares it.
        """
        key = (ext, buffer)
        file = self._cached.get(key)
        if file is not None:
            return file

        file = self.create(ext, buffer, context)
        cached = self._cached.setdefault(key, file)
        if cached is file:
            self.registry[file.filename].cache_key = key
        else:
            # Another thread registered the same asset while we published it.
            self.remove(file)
        return cached

    def create(
        self, ext: str, buffer: bytes, context: RuntimeContext
    ) -> VirtualFile:
        """Return a fresh handle whose URL can be revoked independently.

        Cell outputs need this even when their bytes match: deleting one
        cell must leave the other cell's URL live.
        """
        for _ in range(100):
            filename = random_filename(ext)
            if self.storage.has(filename):
                continue
            file = VirtualFile(filename, buffer)
            try:
                self.add(file, context)
            except FileExistsError:
                # Another process already owns this segment.
                continue
            return file
        raise RuntimeError("Could not allocate a unique virtual filename")

    def add(self, virtual_file: VirtualFile, context: RuntimeContext) -> None:
        if not context.virtual_files_supported:
            return

        key = virtual_file.filename
        if key in self.registry:
            LOGGER.debug("Virtual file (key=%s) already registered", key)
            return

        buffer = virtual_file.buffer
        # Skip adding if buffer is empty
        if len(buffer) == 0:
            return

        self.storage.store(key, buffer)
        try:
            self._publish(key, len(buffer))
        except BaseException:
            self.storage.remove(key)
            raise
        self.registry[key] = VirtualFileRegistryItem(refcount=0)

    def _publish(self, key: str, size: int | None) -> None:
        if self.publisher is not None:
            FileRegistration(
                filename=key,
                size=size,
                shared=isinstance(self.storage, SharedMemoryStorage),
            ).send(self.publisher)

    def remove(self, virtual_file: VirtualFile) -> None:
        key = virtual_file.filename
        if key in self.registry:
            self.storage.remove(key)
            item = self.registry.pop(key)
            if item.cache_key is not None:
                del self._cached[item.cache_key]
            self._publish(key, None)

    def shutdown(self) -> None:
        # Try to make this method re-entrant since it's called in the
        # sigterm handler
        #
        # https://www.gnu.org/software/libc/manual/html_node/Nonreentrancy.html
        if self.shutting_down:
            return
        try:
            self.shutting_down = True
            self.storage.shutdown(keys=self.registry.keys())
            try:
                if self.publisher is not None:
                    for key in self.registry:
                        self._publish(key, None)
            finally:
                self.registry.clear()
                self._cached.clear()
        finally:
            self.shutting_down = False


def _without_leading_dot(ext: str) -> str:
    return ext.removeprefix(".")


def read_virtual_file(filename: str, byte_length: int) -> bytes:
    try:
        return VirtualFileStorageManager().read(filename, byte_length)
    except KeyError as err:
        raise HTTPException(
            HTTPStatus.NOT_FOUND,
            detail="File not found",
        ) from err


def read_virtual_file_chunked(
    filename: str, byte_length: int, start: int = 0
) -> Iterator[bytes]:
    """Read a virtual file in chunks for streaming responses.

    Yields chunks of bytes, avoiding holding the entire file in memory
    as a single bytes object.

    Args:
        filename: virtual file name
        byte_length: number of bytes to read (after applying `start`)
        start: offset in bytes to begin reading from (for HTTP Range requests)
    """
    try:
        yield from VirtualFileStorageManager().read_chunked(
            filename, byte_length, start=start
        )
    except KeyError as err:
        raise HTTPException(
            HTTPStatus.NOT_FOUND,
            detail="File not found",
        ) from err
