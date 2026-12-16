# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

from marimo import _loggers
from marimo._messaging.notification import ValidateSQLResultNotification
from marimo._messaging.notification_utils import broadcast_notification
from marimo._runtime.commands import ValidateSQLCommand
from marimo._sql.engines.duckdb import INTERNAL_DUCKDB_ENGINE
from marimo._sql.parse import parse_sql
from marimo._tracer import kernel_tracer

if TYPE_CHECKING:
    from marimo._runtime.request_router import RequestRouter
    from marimo._runtime.runtime import Kernel

LOGGER = _loggers.marimo_logger()


class SqlCallbacks:
    def __init__(self, kernel: Kernel):
        self._kernel = kernel

    def register(self, router: RequestRouter) -> None:
        router.register(ValidateSQLCommand, self.validate_sql)

    @kernel_tracer.start_as_current_span("validate_sql")
    async def validate_sql(self, request: ValidateSQLCommand) -> None:
        """Check SQL syntax without planning the query against an engine."""
        try:
            dialect = request.dialect
            if dialect is None and not request.only_parse and request.engine:
                # Older clients could omit the dialect in Validate mode.
                if request.engine == INTERNAL_DUCKDB_ENGINE:
                    dialect = "duckdb"
                else:
                    engine, _ = self._kernel.get_sql_connection(request.engine)
                    if engine is None:
                        broadcast_notification(
                            ValidateSQLResultNotification(
                                request_id=request.request_id,
                                error="Failed to get engine " + request.engine,
                            ),
                        )
                        return
                    dialect = engine.dialect

            if dialect is None:
                parse_result, error = (
                    None,
                    "Dialect is required for SQL validation",
                )
            else:
                parse_result, error = parse_sql(request.query, dialect)
            broadcast_notification(
                ValidateSQLResultNotification(
                    request_id=request.request_id,
                    parse_result=parse_result,
                    error=error,
                ),
            )
        except Exception as e:
            LOGGER.exception("Failed to validate SQL query")
            broadcast_notification(
                ValidateSQLResultNotification(
                    request_id=request.request_id,
                    error="Failed to validate SQL query: " + str(e),
                ),
            )
