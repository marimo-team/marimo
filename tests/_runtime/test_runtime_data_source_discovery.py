# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import msgspec
import pytest

from marimo._config.config_schema import MarimoConfig
from marimo._data.data_source_discovery import discover_data_sources
from marimo._data.data_source_discovery.plugins.duckdb import DUCKDB_PLUGIN
from marimo._messaging.notification import DataSourcesDiscoveredNotification
from marimo._runtime.commands import (
    CreateNotebookCommand,
    ExecuteCellCommand,
    UpdateUIElementCommand,
)
from marimo._types.ids import CellId_t
from tests.conftest import MockedKernel

if TYPE_CHECKING:
    from pathlib import Path

    from marimo._data.data_source_discovery.models import DetectedDataSource


@pytest.fixture
def startup() -> CreateNotebookCommand:
    return CreateNotebookCommand(
        execution_requests=(),
        cell_ids=(),
        set_ui_element_value_request=UpdateUIElementCommand([], []),
        auto_run=False,
    )


@pytest.mark.parametrize(
    ("environment", "integrations"),
    [
        (
            {
                "PGHOST": "secret-pg-host",
                "PGUSER": "secret-pg-user",
                "PGDATABASE": "secret-pg-database",
            },
            ["postgres"],
        ),
        (
            {
                "DUCKDB_DATABASE": "md:secret-production",
                "MOTHERDUCK_TOKEN": "secret-token",
            },
            ["motherduck"],
        ),
        (
            {
                "DUCKDB_DATABASE": "quack://secret-host",
                "QUACK_API_KEY": "secret-token",
            },
            ["duckdb"],
        ),
        ({"DUCKDB_PATH": "/secret/local.duckdb"}, ["duckdb"]),
        (
            {
                "MOTHERDUCK_TOKEN": "secret-motherduck",
                "DUCKDB_PATH": "/secret/local.duckdb",
                "QUACK_DATABASE": "quack:secret-host",
                "QUACK_TOKEN": "secret-quack",
            },
            ["motherduck", "duckdb", "duckdb"],
        ),
    ],
)
async def test_startup_publishes_dotenv_sources_once(
    mocked_kernel: MockedKernel,
    tmp_path: Path,
    startup: CreateNotebookCommand,
    environment: dict[str, str],
    integrations: list[str],
) -> None:
    kernel = mocked_kernel.k
    stream = mocked_kernel.stream
    dotenv = tmp_path / ".env"
    dotenv.write_text("\n".join(f"{k}={v}" for k, v in environment.items()))
    kernel.user_config = MarimoConfig.from_dict(
        {"runtime": {"dotenv": [str(dotenv)]}}
    )

    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "marimo._data.data_source_discovery.plugins.pyiceberg."
            "_load_resolved_catalogs",
            return_value={},
        ) as load_resolved_catalogs,
    ):
        await kernel.handle_message(startup)
        await kernel.handle_message(startup)
        task = kernel.datasets_callbacks._discovery
        assert task is not None
        await task

    results = [
        operation
        for operation in stream.operations
        if isinstance(operation, DataSourcesDiscoveredNotification)
    ]
    assert len(results) == 1
    assert [
        source.integration for source in results[0].sources
    ] == integrations
    payload = msgspec.json.encode(results[0]).decode()
    for value in environment.values():
        assert value not in payload
    load_resolved_catalogs.assert_called_once_with(environment=environment)


@pytest.mark.parametrize("in_worker", [False, True], ids=["native", "pyodide"])
async def test_startup_defers_discovery(
    mocked_kernel: MockedKernel,
    startup: CreateNotebookCommand,
    in_worker: bool,
) -> None:
    kernel_thread = threading.get_ident()
    observations: list[tuple[bool, str]] = []

    def scan(environment: dict[str, str]) -> list[DetectedDataSource]:
        observations.append(
            (threading.get_ident() == kernel_thread, environment["PGHOST"])
        )
        return []

    with (
        patch.dict(os.environ, PGHOST="at-startup"),
        patch(
            "marimo._runtime.callbacks.datasets.is_pyodide",
            return_value=in_worker,
        ),
        patch(
            "marimo._runtime.callbacks.datasets.discover_data_sources", scan
        ),
    ):
        await mocked_kernel.k.handle_message(startup)
        assert observations == []
        os.environ["PGHOST"] = "after-startup"
        task = mocked_kernel.k.datasets_callbacks._discovery
        assert task is not None
        await task
    assert observations == [(in_worker, "at-startup")]
    assert (
        DataSourcesDiscoveredNotification([])
        in mocked_kernel.stream.operations
    )


async def test_run_mode_skips_discovery(
    run_mode_kernel: MockedKernel, startup: CreateNotebookCommand
) -> None:
    await run_mode_kernel.k.handle_message(startup)
    assert run_mode_kernel.k.datasets_callbacks._discovery is None


@pytest.mark.requires("duckdb")
@pytest.mark.parametrize(
    ("source_id", "connection_name"),
    [
        ("motherduck-environment", "motherduck_con"),
        ("duckdb-quack-environment", "quack_con"),
        ("duckdb-local-environment", "duckdb_con"),
    ],
)
async def test_duckdb_suggestion_runs_in_kernel(
    mocked_kernel: MockedKernel,
    monkeypatch: pytest.MonkeyPatch,
    source_id: str,
    connection_name: str,
) -> None:
    import duckdb

    environment = {
        "MOTHERDUCK_DATABASE": "analytics",
        "MOTHERDUCK_TOKEN": "motherduck-token",
        "QUACK_DATABASE": "quack:localhost",
        "QUACK_TOKEN": "quack-token",
        "DUCKDB_PATH": ":memory:",
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    source = next(
        source
        for source in discover_data_sources(
            environment, plugins=(DUCKDB_PLUGIN,)
        )
        if source.id == source_id
    )
    kernel = mocked_kernel.k
    await kernel.run(
        [
            ExecuteCellCommand(
                cell_id=CellId_t("existing"), code="con = object()"
            )
        ]
    )
    existing_con = kernel.globals["con"]
    connection = MagicMock(spec=["execute", "close"])
    with (
        patch.object(duckdb, "__version__", "2.0.0"),
        patch.object(duckdb, "connect", return_value=connection) as connect,
    ):
        await kernel.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("connection"), code=source.code
                )
            ]
        )
    assert kernel.errors == {}
    connect.assert_called_once()
    assert kernel.globals[connection_name] is connection
    assert kernel.globals["con"] is existing_con
    assert kernel.globals["duckdb"] is duckdb
    assert kernel.globals["os"] is os
