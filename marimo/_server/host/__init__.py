# Copyright 2026 Marimo. All rights reserved.
"""Host API routes and session integration for `marimo edit`."""

from __future__ import annotations

from marimo._server.extensions import api as extensions

HOST_API_PATH = "/api/marimo/v1"
"""Host API path relative to the server's base URL."""

OPERATIONS = [
    "notebook.create",
    "notebook.update",
    "notebook.delete",
    "notebook.open",
    "notebook.edit",
    "notebook.emit",
    *(op.ID for op in extensions.OPERATIONS),
    "notebook.save",
    "runtime.start",
    "runtime.stop",
    "runtime.restart",
    "runtime.run",
    "input.reply",
    "model.write",
    "model.call",
    "runtime.execute",
    "runtime.interrupt",
    "runtime.cancel",
]
"""Supported operations advertised in the `host` object."""

ATTACHMENT_IDENTITY = "Marimo-Attachment-Identity"
ATTACHMENT_KIND = "Marimo-Attachment-Kind"
ATTACHMENT_NAME = "Marimo-Attachment-Name"
