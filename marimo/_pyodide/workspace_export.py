# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import io
import os
import zipfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import msgspec

from marimo._utils.paths import MARIMO_DIR_NAME

if TYPE_CHECKING:
    from marimo._schemas.export import ExportedFile

_EXCLUDED_NAMES = frozenset(
    {".venv", ".cache", "node_modules", "__pycache__", ".git"}
)
_CREDENTIAL_NAMES = frozenset(
    {
        ".aws",
        ".env",
        ".envrc",
        ".git-credentials",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".ssh",
    }
)
_MAX_BYTES = 32 * 1024 * 1024
_MAX_ENTRIES = 2048


class WorkspaceExportRequest(msgspec.Struct, rename="camel"):
    notebook_id: str
    exclude: list[str]
    workspace_directory: str


class WorkspaceArchive(msgspec.Struct, rename="camel"):
    filename: str
    notebook_path: str
    contents: str


def normalize_workspace_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or any(char in value for char in ("\\", ":", "\x00"))
    ):
        raise ValueError("Expected a path relative to the notebook directory")
    return path.as_posix()


def _is_credential_path(name: str) -> bool:
    name = name.casefold()
    return name in _CREDENTIAL_NAMES or name.startswith(".env.")


def bundle_workspace(
    root: Path,
    notebook_file: Path,
    source: ExportedFile,
    exclude: list[str],
) -> WorkspaceArchive:
    excluded = {normalize_workspace_path(path) for path in exclude}
    # The save worker reads this mirror independently of the execution worker.
    excluded.add(".marimo-saved-notebook.py")
    notebook_path = normalize_workspace_path(
        notebook_file.with_name(source.filename).as_posix()
    )
    code = source.contents.encode("utf-8")
    remaining = _MAX_BYTES - len(code)
    if remaining < 0:
        raise ValueError("Workspace export exceeds the size limit")

    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        archive.writestr(notebook_path, code)
        directories = [root]
        entries = 0
        while directories:
            with os.scandir(directories.pop()) as children:
                for entry in children:
                    entries += 1
                    if entries > _MAX_ENTRIES:
                        raise ValueError(
                            "Workspace export contains too many entries"
                        )
                    path = Path(entry.path)
                    relative = path.relative_to(root)
                    name = relative.as_posix()
                    if (
                        relative == notebook_file
                        or entry.name in _EXCLUDED_NAMES
                        or _is_credential_path(entry.name)
                        or name in excluded
                        or (
                            entry.name == "cache"
                            and path.parent.name == MARIMO_DIR_NAME
                        )
                    ):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        if name == notebook_path:
                            raise ValueError(
                                "Workspace file conflicts with notebook source"
                            )
                        normalize_workspace_path(name)
                        with path.open("rb") as file:
                            data = file.read(remaining + 1)
                        remaining -= len(data)
                        if remaining < 0:
                            raise ValueError(
                                "Workspace export exceeds the size limit"
                            )
                        archive.writestr(name, data)

    return WorkspaceArchive(
        filename=PurePosixPath(source.filename).with_suffix(".zip").name,
        notebook_path=notebook_path,
        contents=base64.b64encode(buffer.getbuffer()).decode("ascii"),
    )
