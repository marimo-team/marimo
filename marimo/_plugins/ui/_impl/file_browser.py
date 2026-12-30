# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Final,
    Literal,
    TypedDict,
)

from marimo import _loggers
from marimo._output.rich_help import mddoc
from marimo._plugins.ui._core.ui_element import UIElement
from marimo._runtime.functions import Function
from marimo._utils.files import natural_sort
from marimo._utils.paths import is_cloudpath, normalize_path

LOGGER = _loggers.marimo_logger()


_VALID_KINDS: Final[frozenset[str]] = frozenset({"file", "directory"})


def _normalize_selection_mode(
    value: object,
) -> frozenset[str]:
    """Normalize `selection_mode` to a frozenset of selectable kinds.

    Accepted inputs:
        - `"file"`      -> `{"file"}`
        - `"directory"` -> `{"directory"}`
        - `"all"`       -> `{"file", "directory"}`
        - list/tuple containing `"file"` and/or `"directory"` (deduped)
    """
    if isinstance(value, str):
        if value == "all":
            return frozenset(_VALID_KINDS)
        if value in _VALID_KINDS:
            return frozenset({value})
        raise ValueError(
            f"Invalid selection_mode {value!r}. "
            f"Expected one of 'file', 'directory', 'all', "
            f"or a list of 'file'/'directory'."
        )

    if isinstance(value, (list, tuple)):
        if len(value) == 0:
            raise ValueError("selection_mode list must not be empty.")
        kinds: set[str] = set()
        for kind in value:
            if not isinstance(kind, str) or kind not in _VALID_KINDS:
                raise ValueError(
                    f"Invalid selection_mode entry {kind!r}. "
                    f"Each entry must be 'file' or 'directory'."
                )
            kinds.add(kind)
        return frozenset(kinds)

    raise ValueError(
        f"selection_mode must be a string or a list of strings, "
        f"got {type(value).__name__}."
    )


def _reject_empty_value(value: str | Path, key: str) -> None:
    """Reject an empty string before it reaches path normalization.

    `Path("")` is `Path(".")`, which normalization resolves to the current
    working directory. That hides the real input from every later error.
    """
    if isinstance(value, str) and not value:
        raise ValueError(
            f'Invalid {key}="". Pass a file or directory path, '
            f"or None for no default value."
        )


def _normalize_values(
    value: str | Path | Sequence[str | Path] | None,
    *,
    multiple: bool,
) -> Sequence[str | Path]:
    """Normalize the file browser's default values to a sequence."""
    if value is None:
        values: Sequence[str | Path] = ()
    elif isinstance(value, Sequence) and not isinstance(value, str):
        for index, entry in enumerate(value):
            _reject_empty_value(value=entry, key=f"value[{index}]")
        values = value
    else:
        _reject_empty_value(value, "value")
        values = (value,)

    if not multiple and len(values) > 1:
        raise ValueError(
            "File browser with multiple=False cannot have more than one "
            "default value."
        )

    return values


def _common_parent(paths: Sequence[Path]) -> Path:
    """Return the nearest directory containing all paths.

    When paths are on different drives (Windows) or have no common parent,
    returns the root directory of the first path.
    """
    candidate = paths[0].parent
    while (
        any(candidate not in path.parents for path in paths)
        and candidate != candidate.parent
    ):
        candidate = candidate.parent
    return candidate


def _is_path_within(path: Path, parent: Path) -> bool:
    """Return whether `path` resolves within `parent`.

    A path that does not exist can still be within `parent`.
    """

    def resolve_for_containment(candidate: Path) -> Path:
        try:
            return candidate.resolve(strict=True)
        except FileNotFoundError:
            return candidate.resolve()
        except TypeError:
            # Some Path subclasses do not accept pathlib's `strict` argument.
            return candidate.resolve()

    try:
        resolved_path = resolve_for_containment(path)
        resolved_parent = resolve_for_containment(parent)
        if not is_cloudpath(resolved_path):
            resolved_path = Path(resolved_path)
            resolved_parent = Path(resolved_parent)
        resolved_path.relative_to(resolved_parent)
    except (ValueError, RuntimeError, OSError):
        return False
    return True


_WARNED_DEFAULT_ROOT = False


def _warn_default_root_once(root: Path) -> None:
    """Warn once when a restricted file browser uses the default cwd."""
    global _WARNED_DEFAULT_ROOT
    if _WARNED_DEFAULT_ROOT:
        return
    _WARNED_DEFAULT_ROOT = True
    LOGGER.warning(
        "file_browser has no explicit initial_path; navigation is limited to "
        "the working directory (%s). Pass initial_path to declare which "
        "directory can be browsed.",
        root,
    )


@dataclass
class ListDirectoryArgs:
    path: str


@dataclass
class FileBrowserFileInfo:
    id: str
    path: Path
    name: str
    is_directory: bool


class TypedFileBrowserFileInfo(TypedDict):
    id: str
    path: str
    name: str
    is_directory: bool


@dataclass
class ListDirectoryResponse:
    files: list[TypedFileBrowserFileInfo]
    total_count: int
    is_truncated: bool = False  # Whether results were truncated due to limit


@mddoc
class file_browser(
    UIElement[list[TypedFileBrowserFileInfo], Sequence[FileBrowserFileInfo]]
):
    """File browser for browsing and selecting server-side files.
    This element supports local files, S3, GCS, and Azure.

    Examples:
        Selecting multiple files:
        ```python
        file_browser = mo.ui.file_browser(
            initial_path=Path("path/to/dir"), multiple=True
        )

        # Access the selected file path(s):
        file_browser.path(index=0)  # returns a Path object

        # Get name of selected file(s)
        file_browser.name(index=0)
        ```

        Selecting both files and directories (useful for formats like
        deltalake that are stored as directories):
        ```python
        file_browser = mo.ui.file_browser(
            initial_path=Path("path/to/dir"),
            selection_mode="all",
            # Equivalent: selection_mode=["file", "directory"]
        )
        ```

        Connecting to an S3 (or GCS, Azure) bucket:
        ```python
        from cloudpathlib import S3Path

        file_browser = mo.ui.file_browser(
            initial_path=S3Path("s3://my-bucket/folder/")
        )

        # Access the selected file path(s):
        file_browser.path(index=0)  # returns a S3Path object

        # Read the contents of the selected file(s):
        file_browser.path(index=0).read_text()
        ```

        Using with client credentials:
        ```python
        from cloudpathlib import GSClient, GSPath

        # Create a client with credentials
        gs_client = GSClient("storage_credentials.json", project="my-project")

        # Create a path with the client
        cloudpath = GSPath("gs://my-bucket/folder", client=gs_client)

        # Use the path with file_browser
        file_browser = mo.ui.file_browser(initial_path=cloudpath)
        ```

    Attributes:
        value (Sequence[FileInfo]): A sequence of file paths representing selected
            files.

    Args:
        initial_path (Union[str, Path, AnyPath], optional): Starting directory.
            Defaults to the common parent directory of `value`, when provided,
            or the current working directory otherwise.
            If a string, it will be interpreted as a local path.
            If a Path, it will be interpreted as a local path.
            If a CloudPath (from cloudpathlib), such as S3Path, GCSPath, or AzurePath,
            files will be loaded from the respective cloud storage bucket.
            If a CloudPath with a client is provided, that client will be used for all operations.
        filetypes (Sequence[str], optional): The file types to display in each
            directory; for example, filetypes=[".txt", ".csv"]. If None, all
            files are displayed. Defaults to None.
        filter (str | re.Pattern | Callable[[Path], bool], optional): An
            additional filter applied to files (directories are always shown
            for navigation). Accepts a regex string or compiled pattern
            matched against the filename, or a callable that receives the
            file's `Path` and returns `True` to include it. Applied together
            with `filetypes` (both must match). Defaults to None.
        selection_mode (str | Sequence[str], optional): Which kinds of entries
            the user can select. Accepts one of "file" (default), "directory",
            "all", or a list/tuple containing "file" and/or "directory".
            "all" is equivalent to ["file", "directory"]. Defaults to "file".
        multiple (bool, optional): If True, allow the user to select multiple
            files. Defaults to True.
        restrict_navigation (bool, optional): If True, prevent the user from
            navigating any level above the given path. Defaults to True. Setting
            this to False in an app served with `marimo run` allows app viewers
            to browse any path readable by the server process.
        value (str | Path | Sequence[str | Path], optional): File or directory
            path, or sequence of paths, selected by default. Defaults to None.
            An empty string is not a valid path. Pass None for no default
            value.
        ignore_empty_dirs (bool, optional): If True, hide directories that contain
            no files (recursively). Directories are scanned up to 100 levels deep
            to prevent stack overflow from deeply nested structures. Directory
            symlinks are skipped during traversal to prevent infinite loops.
            Filetype filtering is applied recursively and is case-insensitive.
            This may impact performance for large directory trees. Defaults to False.
        limit (int, optional): Maximum number of files to display.
            If None (default), automatically chooses 50 for cloud storage (S3, GCS, Azure)
            or 10000 for local filesystems. Set explicitly to override defaults.
        label (str, optional): Markdown label for the element. Defaults to "".
        on_change (Callable[[Sequence[FileInfo]], None], optional): Optional
            callback to run when this element's value changes. Defaults to None.
    """

    _name: Final[str] = "marimo-file-browser"

    def __init__(
        self,
        initial_path: str | Path = "",
        filetypes: Sequence[str] | None = None,
        selection_mode: Literal["file", "directory", "all"]
        | Sequence[Literal["file", "directory"]] = "file",
        multiple: bool = True,
        restrict_navigation: bool = True,
        value: str | Path | Sequence[str | Path] | None = None,
        *,
        filter: str | re.Pattern[str] | Callable[[Path], bool] | None = None,  # ruff: ignore[builtin-parameter-shadowing]
        limit: int | None = None,
        label: str = "",
        on_change: Callable[[Sequence[FileBrowserFileInfo]], None]
        | None = None,
        ignore_empty_dirs: bool = False,
    ) -> None:
        self._selection_mode = _normalize_selection_mode(selection_mode)

        values = _normalize_values(value, multiple=multiple)
        initial_path_provided = bool(initial_path)
        self._restrict_navigation = restrict_navigation

        # Save the Path class and client used to construct paths
        path_source = values[0] if values else initial_path
        self._path_cls: type[Path]
        if isinstance(path_source, str):
            self._path_cls = Path
        else:
            self._path_cls = path_source.__class__
        self._path_kwargs: dict[str, Any] = {}
        if hasattr(path_source, "client"):
            self._path_kwargs["client"] = path_source.client  # type: ignore

        selected_paths: list[Path] = []
        initial_value: list[TypedFileBrowserFileInfo] = []
        for selected_value in values:
            selected_path = self._create_path(
                normalize_path(self._create_path(selected_value))
            )
            if not selected_path.exists():
                raise ValueError(
                    f"Default value {selected_path} does not exist."
                )
            is_directory = selected_path.is_dir()
            kind = "directory" if is_directory else "file"
            if kind not in self._selection_mode:
                raise ValueError(
                    f"Default value {selected_path} is a {kind}, but "
                    f"selection_mode {self._selection_mode} does not allow it."
                )
            selected_paths.append(selected_path)
            initial_value.append(
                TypedFileBrowserFileInfo(
                    id=str(selected_path),
                    path=str(selected_path),
                    name=selected_path.name,
                    is_directory=is_directory,
                )
            )

        uses_default_root = not initial_path_provided and (
            not selected_paths or restrict_navigation
        )

        # Make a Path object
        if not initial_path:
            initial_path = (
                _common_parent(selected_paths)
                if selected_paths and not restrict_navigation
                else Path.cwd()
            )
        elif isinstance(initial_path, str):
            initial_path = Path(initial_path)
        self._initial_path = initial_path

        # Frontend can't handle relative paths, so normalize it and make it absolute
        # Use normalize_path to avoid symlink resolution
        self._initial_path = self._create_path(normalize_path(initial_path))

        # initial path must be a directory
        if not initial_path.is_dir():
            raise ValueError(
                f"Initial path {initial_path} is not a directory."
            )

        if self._restrict_navigation:
            for selected_path in selected_paths:
                if not _is_path_within(selected_path, self._initial_path):
                    raise ValueError(
                        f"Default value {selected_path} is outside the "
                        f"restricted initial path {self._initial_path}."
                    )

        # Normalize filetypes: ensure lowercase and dot prefix for case-insensitive matching
        if filetypes:
            normalized_filetypes = set()
            for ft in filetypes:
                ft_lower = ft.lower()
                # Ensure dot prefix
                if not ft_lower.startswith("."):
                    ft_lower = f".{ft_lower}"
                normalized_filetypes.add(ft_lower)
            self._filetypes = normalized_filetypes
        else:
            self._filetypes = set()
        if self._restrict_navigation and uses_default_root:
            _warn_default_root_once(self._initial_path)
        self._ignore_empty_dirs = ignore_empty_dirs

        if filter is None:
            self._filter: re.Pattern[str] | Callable[[Path], bool] | None = (
                None
            )
        elif isinstance(filter, str):
            self._filter = re.compile(filter)
        elif isinstance(filter, re.Pattern) or callable(filter):
            self._filter = filter
        else:
            raise ValueError(
                f"filter must be a string, re.Pattern, or callable, "
                f"got {type(filter).__name__}."
            )

        # Smart default limit based on path type
        if limit is None:
            if is_cloudpath(self._initial_path):
                limit = 50  # Conservative for cloud storage
            else:
                limit = 10000  # High limit for local filesystems

        self._limit = limit

        if self._selection_mode == _VALID_KINDS:
            wire_selection_mode = "all"
        else:
            (wire_selection_mode,) = self._selection_mode

        super().__init__(
            component_name=file_browser._name,
            initial_value=initial_value,
            label=label,
            args={
                "initial-path": str(self._initial_path),
                "selection-mode": wire_selection_mode,
                "filetypes": filetypes if filetypes is not None else [],
                "multiple": multiple,
                "restrict-navigation": self._restrict_navigation,
            },
            functions=(
                Function(
                    name="list_directory",
                    arg_cls=ListDirectoryArgs,
                    function=self._list_directory,
                ),
            ),
            on_change=on_change,
        )

    def _create_path(self, path_str: str | Path) -> Path:
        """Create a path object with the same class and client as the initial path."""
        path = self._path_cls(path_str, **self._path_kwargs)
        return path

    def _passes_filter(self, file: Path) -> bool:
        """Return True if `file` passes the configured `filter`.

        Centralizes filter evaluation so `_list_directory` and
        `_has_files_recursive` stay in sync.

        A regex filter is applied with `re.Pattern.search`, so it matches
        anywhere within the filename; anchor with `^`/`$` to match the whole
        name. A callable filter that raises an `OSError` (e.g. a broken symlink)
        is treated as "does not match" so one bad file can't take down the
        listing of the other files; any other exception propagates.
        """
        if self._filter is None:
            return True
        if isinstance(self._filter, re.Pattern):
            return self._filter.search(file.name) is not None
        try:
            return self._filter(file)
        except OSError as e:
            LOGGER.debug(f"file_browser filter could not evaluate {file}: {e}")
            return False

    def _has_files_recursive(
        self, directory: Path, max_depth: int = 100
    ) -> bool:
        """Check if directory contains any files (recursively).

        Returns True if the directory contains at least one file (not directory),
        either directly or in any subdirectory. Returns False if the directory
        contains only empty subdirectories or is empty.

        Safety features:
        - Directory symlinks are skipped to prevent infinite loops
        - Recursion is limited to max_depth to prevent stack overflow
        - Permission errors are handled gracefully (assumes directory has files)
        - Filetype filtering is applied case-insensitively if configured

        Args:
            directory: The directory path to check
            max_depth: Maximum recursion depth to prevent stack overflow from deeply
                      nested directories. When limit is reached, assumes directory has files for safety.

        Returns:
            bool: True if directory has files, False if empty or contains only empty dirs
        """
        if max_depth <= 0:
            # Reached maximum depth, assume directory might have files to be safe
            return True

        try:
            for item in directory.iterdir():
                if item.is_file():
                    # Apply filetype filter if specified (case-insensitive)
                    if (
                        self._filetypes
                        and item.suffix.lower() not in self._filetypes
                    ):
                        continue
                    # Apply regex or callable filter
                    if not self._passes_filter(item):
                        continue
                    return True
                elif item.is_dir() and not item.is_symlink():
                    # Skip directory symlinks to avoid infinite loops
                    # Recursively check subdirectories with decremented depth
                    if self._has_files_recursive(item, max_depth - 1):
                        return True
            return False
        except (PermissionError, OSError):
            # If we can't access the directory, assume it's not empty
            # to avoid hiding potentially accessible subdirectories
            return True

    def _list_directory(
        self, args: ListDirectoryArgs
    ) -> ListDirectoryResponse:
        # When navigation is restricted, the navigated-to path cannot be
        # be a parent of the initial path

        # Convert to original class of initial_path
        # so that it works with anything that extended Path
        # such as CloudPath
        path = self._create_path(args.path)

        if self._restrict_navigation:
            if not _is_path_within(path, self._initial_path):
                raise RuntimeError(
                    "Navigation is restricted; navigating outside the initial path is not allowed."
                )
        folders: list[TypedFileBrowserFileInfo] = []
        files: list[TypedFileBrowserFileInfo] = []

        # Sort based on natural sort (alpha, then num)
        try:
            all_file_paths = sorted(
                path.iterdir(), key=lambda f: natural_sort(f.name)
            )
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Directory {path} does not exist."
            ) from None
        is_truncated = False

        for files_examined, file in enumerate(all_file_paths, 1):
            extension = file.suffix
            is_directory = file.is_dir()  # Expensive call for cloud paths

            # Directories are always shown so the user can navigate into
            # them. Files are hidden when files aren't selectable.
            if not is_directory and "file" not in self._selection_mode:
                continue

            # Skip non-matching file types (case-insensitive)
            if self._filetypes and not is_directory:
                if extension.lower() not in self._filetypes:
                    continue

            # Apply regex or callable filter to files
            if not is_directory and not self._passes_filter(file):
                continue

            # Skip empty directories if ignore_empty_dirs is enabled
            if self._ignore_empty_dirs and is_directory:
                if not self._has_files_recursive(file):
                    continue

            file_info = TypedFileBrowserFileInfo(
                id=str(file),
                path=str(file),
                name=file.name,
                is_directory=is_directory,
            )

            if is_directory:
                folders.append(file_info)
            else:
                files.append(file_info)

            if len(folders) + len(files) >= self._limit:
                # handles the case where limit equals exactly the number of items
                is_truncated = files_examined < len(all_file_paths)
                break

        # Display folders first, then files
        all_files = folders + files

        return ListDirectoryResponse(
            files=all_files,
            total_count=len(all_file_paths),
            is_truncated=is_truncated,
        )

    def _convert_value(
        self, value: list[TypedFileBrowserFileInfo]
    ) -> Sequence[FileBrowserFileInfo]:
        converted: list[FileBrowserFileInfo] = []
        for file in value:
            path = self._create_path(file["path"])
            # The value can be set directly through the set_ui_element_value
            # API, bypassing _list_directory. Enforce the navigation
            # restriction here too so a client cannot select a path outside
            # the initial path.
            if self._restrict_navigation and not _is_path_within(
                path, self._initial_path
            ):
                raise RuntimeError(
                    "Navigation is restricted; selecting a path outside the "
                    "initial path is not allowed."
                )
            converted.append(
                FileBrowserFileInfo(
                    id=file["id"],
                    name=file["name"],
                    path=path,
                    is_directory=file["is_directory"],
                )
            )
        return tuple(converted)

    def name(self, index: int = 0) -> str | None:
        """Get file name at index.

        Args:
            index (int, optional): Index of the file to get the name from.
                Defaults to 0.

        Returns:
            Optional[str]: The name of the file at the specified index,
                or None if index is out of range.
        """
        if not self.value or index >= len(self.value):
            return None
        else:
            return self.value[index].name

    def path(self, index: int = 0) -> Path | None:
        """Get file path at index.

        Args:
            index (int, optional): Index of the file to get the path from.
                Defaults to 0.

        Returns:
            Optional[str]: The path of the file at the specified index,
                or None if index is out of range.
        """
        if not self.value or index >= len(self.value):
            return None
        else:
            return self.value[index].path
