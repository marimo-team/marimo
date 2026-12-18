# Copyright 2026 Marimo. All rights reserved.
"""An asynchronous client for the marimo host API.

Each command opens and closes its own connection. Only event streams
need an `async with` block.

## Execute code

You'll need the host's API URL (including `/api/marimo/v1`), its bearer
token and the ID of a notebook where Python is already running.

```python
from marimo._client import HostClient

host = HostClient.connect(url, token=token)
notebook = host.notebook(notebook_id)
run = (await notebook.execute("1 + 1")).unwrap()
print(run.id)
```

`execute()` returns as soon as the host accepts the run. To follow it
to completion, open `notebook.events()` first. See `NotebookClient.events`
for an example.

## Handle a problem

Each command returns a `Result`. Match on `Ok(value)` or `Err(problem)`
to handle a specific problem, such as `Err(protocol.NoRuntimeProblem())`.
`unwrap()` returns the value or raises `RuntimeError` for a host problem.

Connection failures, malformed replies and problems outside the
operation's declared result raise a subclass of `ClientError`.

## Find a notebook on this machine

`discover_hosts()` reads local records without contacting the hosts.
Connect to each host and read up to `ReadyEvent` to list its notebooks.

```python
from marimo._client import HostClient, discover_hosts, protocol

for record in discover_hosts():
    host = HostClient.connect(record.url, token=record.token)
    async with host.events(kinds=["notebook"]) as events:
        async for event in events:
            if isinstance(event, protocol.ReadyEvent):
                break
            if isinstance(event, protocol.NotebookEvent):
                print(event.record.id, event.record.name)
```
"""

from marimo._client.client import HostClient, NotebookClient
from marimo._client.request import (
    ClientError,
    ProtocolError,
    TransportError,
    UnexpectedProblemError,
)
from marimo._core import protocol
from marimo._core.result import Err, Ok, Result
from marimo._utils.host_records import discover_hosts

__all__ = [
    "ClientError",
    "Err",
    "HostClient",
    "NotebookClient",
    "Ok",
    "ProtocolError",
    "Result",
    "TransportError",
    "UnexpectedProblemError",
    "discover_hosts",
    "protocol",
]
