# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import io
import stat
import zipfile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import msgspec

if TYPE_CHECKING:
    from pathlib import Path

    from marimo._schemas.export import ExportedFile

_EXCLUDED_NAMES = frozenset(
    {".venv", ".cache", "node_modules", "__pycache__", ".git"}
)
_MAX_BYTES = 32 * 1024 * 1024
_MAX_ENTRIES = 2048


class WorkspaceExportRequest(msgspec.Struct, rename="camel"):
    notebook_id: str
    exclude: list[str]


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


def bundle_workspace(
    root: Path,
    notebook_file: Path,
    source: ExportedFile,
    exclude: list[str],
) -> WorkspaceArchive:
    excluded = {normalize_workspace_path(path) for path in exclude}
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
            for path in directories.pop().iterdir():
                relative = path.relative_to(root)
                name = relative.as_posix()
                if (
                    relative == notebook_file
                    or path.name in _EXCLUDED_NAMES
                    or name in excluded
                ):
                    continue
                entries += 1
                if entries > _MAX_ENTRIES:
                    raise ValueError(
                        "Workspace export contains too many entries"
                    )
                mode = path.lstat().st_mode
                if stat.S_ISDIR(mode):
                    directories.append(path)
                elif stat.S_ISREG(mode):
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
