# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import base64
import signal
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast

from marimo import _loggers
from marimo._config.config import PartialMarimoConfig
from marimo._config.config_schema import MarimoConfig
from marimo._config.manager import MarimoConfigManager, ScriptConfigReader
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import config_leaf_types
from marimo._config.store import MemoryConfigStore
from marimo._export.exporter import Exporter, export_markdown, export_script
from marimo._export.requests import (
    HTMLExportRequest,
    MarkdownExportRequest,
    ScriptExportRequest,
)
from marimo._export.serialization import serialize_notebook_snapshot
from marimo._messaging.input import InputReply, deliver_reply
from marimo._messaging.msgspec_encoder import encode_json_str
from marimo._messaging.notebook import Transaction
from marimo._messaging.notebook.reconcile import reconcile_transaction
from marimo._messaging.notification import (
    NotebookDocumentTransactionNotification,
)
from marimo._messaging.serde import (
    deserialize_kernel_message,
    deserialize_kernel_notification_name,
)
from marimo._messaging.types import KernelStreams
from marimo._pyodide.restartable_task import RestartableTask
from marimo._pyodide.streams import (
    PyodideStderr,
    PyodideStdin,
    PyodideStdout,
    PyodideStream,
)
from marimo._runtime import commands, handlers, patches
from marimo._runtime.commands import (
    AppMetadata,
    BatchableCommand,
    CommandMessage,
    UpdateUserConfigCommand,
)
from marimo._runtime.marimo_pdb import MarimoPdb
from marimo._schemas.export import (
    ExportAsHTMLRequest,
    ExportAsMarkdownRequest,
    ExportAsScriptRequest,
    ExportedFile,
    to_html_export_layout,
    to_html_export_options,
    to_markdown_export_options,
)
from marimo._server.files.os_file_system import OSFileSystem
from marimo._server.files.roots import resolve_file_roots
from marimo._server.models.files import (
    FileCopyRequest,
    FileCopyResponse,
    FileCreateRequest,
    FileCreateResponse,
    FileDeleteRequest,
    FileDeleteResponse,
    FileDetailsRequest,
    FileListRequest,
    FileListResponse,
    FileMoveRequest,
    FileMoveResponse,
    FileRootsResponse,
    FileSearchRequest,
    FileSearchResponse,
    FileUpdateRequest,
    FileUpdateResponse,
)
from marimo._server.models.models import (
    FormatCellsRequest,
    FormatResponse,
    NotebookSource,
    ReadCodeResponse,
    SaveAppConfigurationRequest,
    SaveUserConfigurationRequest,
)
from marimo._session.model import SessionMode
from marimo._session.state.session_view import SessionView
from marimo._snippets.snippets import read_snippets
from marimo._utils.formatter import DefaultFormatter
from marimo._utils.inline_script_metadata import PyProjectReader
from marimo._utils.parse_dataclass import parse_raw

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._messaging.types import KernelMessage
    from marimo._pyodide.notebook import PyodideNotebook
    from marimo._runtime.context.types import RuntimeContext
    from marimo._session.notebook.file_manager import AppFileManager

LOGGER = _loggers.marimo_logger()


class AsyncQueueManager:
    """Manages queues for a session."""

    def __init__(self) -> None:
        # Control messages for the kernel (run, set UI element, set config, etc
        # ) are sent through the control queue
        self.control_queue = asyncio.Queue[commands.CommandMessage]()

        # set UI elements duplicated in another queue so they can be batched
        self.set_ui_element_queue = asyncio.Queue[BatchableCommand]()

        # Off-main-loop commands (completions + breakpoints) go through a
        # separate queue.
        self.completion_queue = asyncio.Queue[commands.OutOfBandCommand]()

        # Input messages for the user's Python code are sent through the
        # input queue
        self.input_queue = asyncio.Queue[InputReply](maxsize=1)

    def close_queues(self) -> None:
        # kernel thread cleans up read/write conn and IOloop handler on
        # exit; we don't join the thread because we don't want to block
        self.control_queue.put_nowait(commands.StopKernelCommand())


class PyodideSession:
    """A client session that is compatible with Pyodide."""

    def __init__(
        self,
        app: AppFileManager,
        mode: SessionMode,
        app_metadata: AppMetadata,
        user_config: MarimoConfig,
        *,
        config_manager: MarimoConfigManager | None = None,
    ) -> None:
        """Initialize kernel and client connection to it."""
        from marimo._runtime.kernel_lifecycle import make_control_enqueuer

        self.app_manager = app
        self.mode = mode
        self.app_metadata = app_metadata
        self._queue_manager = AsyncQueueManager()
        self.session_view = SessionView()
        self.instantiated = False
        self._initialization: (
            tuple[commands.CreateNotebookCommand, asyncio.Future[None]] | None
        ) = None
        self.started = asyncio.Event()
        """Set once the kernel task exists and takes commands."""
        self.stopped = asyncio.Event()
        """Set once the kernel task has ended, with `exit_reason` if it failed."""
        self.exit_reason: str | None = None
        self.config_manager = config_manager or MarimoConfigManager(
            MemoryConfigStore(
                user_config.to_dict(),
                source_id="user",
                label="User configuration",
            ),
            ScriptConfigReader(app.filename),
        )
        self._initial_user_config = self.config_manager.get_config(
            hide_secrets=False
        )
        self._enqueue_control_request = make_control_enqueuer(
            self._queue_manager.control_queue,
            self._queue_manager.set_ui_element_queue,
        )

        # Notebook subscriptions add themselves to receive notifications.
        self.consumers: list[Callable[[KernelMessage], None]] = [
            self.session_view.add_raw_notification,
        ]

    def _on_message(self, msg: KernelMessage) -> None:
        # A consumer may unsubscribe during delivery, and one that fails
        # must not keep the notification from the others.
        for consumer in list(self.consumers):
            try:
                consumer(msg)
            except Exception:
                LOGGER.exception("A notification consumer failed")

    async def start(self) -> None:
        try:
            self.kernel_task = _launch_pyodide_kernel(self)
            self.started.set()
            await self.kernel_task.start()
        except asyncio.CancelledError:
            raise
        except BaseException as exception:
            self.exit_reason = str(exception) or type(exception).__name__
            if self._initialization is not None:
                initialized = self._initialization[1]
                if not initialized.done():
                    initialized.set_exception(exception)
            raise
        finally:
            self.stopped.set()
            if self._initialization is not None:
                self._initialization[1].cancel()
                self._initialization = None

    def put_control_request(self, request: commands.CommandMessage) -> None:
        self._enqueue_control_request(request)
        self.session_view.add_control_request(request)

    def instantiate(self, *, auto_run: bool) -> asyncio.Future[None]:
        """Register the cells and resolve when the kernel finishes initialization."""
        if self._initialization is not None:
            return self._initialization[1]
        app = self.app_manager.app
        self.instantiated = True
        request = commands.CreateNotebookCommand(
            execution_requests=tuple(
                commands.ExecuteCellCommand(
                    cell_id=cell.cell_id, code=cell.code, request=None
                )
                for cell in app.cell_manager.cell_data()
            ),
            cell_ids=(),
            set_ui_element_value_request=commands.UpdateUIElementCommand(
                object_ids=[], values=[], request=None
            ),
            auto_run=auto_run,
        )
        self.put_control_request(request)
        initialized: asyncio.Future[None] = (
            asyncio.get_running_loop().create_future()
        )
        self._initialization = request, initialized
        return initialized

    def put_completion_request(
        self, request: commands.CodeCompletionCommand
    ) -> None:
        self._queue_manager.completion_queue.put_nowait(request)

    def reply_input(self, reply: InputReply) -> None:
        deliver_reply(self._queue_manager.input_queue, reply)

    def find_packages(self, code: str) -> list[str]:
        """
        Find the packages in the code based on the imports,
        and mapping from module names to package names.
        """

        # Prefer dependencies from script metadata
        try:
            from marimo._runtime.packages.utils import (
                filter_requirements_for_emscripten,
            )

            reader = PyProjectReader.from_script(code)
            script_deps = filter_requirements_for_emscripten(
                reader.dependencies
            )

            if len(script_deps) > 0:
                # Returned as written, version specifiers included. These are
                # handed to micropip, which resolves them; dropping the
                # specifier does not merely lose precision, it can select a
                # different release. A pin is the only thing that selects a
                # pre-release, so an unpinned name resolves to the newest
                # *stable* version instead -- the opposite of what the notebook
                # asked for.
                return [dep.strip() for dep in script_deps]
        except Exception as e:
            LOGGER.warning("Error parsing script metadata: %s", e)

        # We don't return "unknown" packages from the imports, since
        # this is used downstream to pre-install packages while loading the notebook
        # without user consent.
        return []


T = TypeVar("T")


def parse_command(request: str) -> commands.CommandMessage:
    """Parse a command string for WASM/Pyodide.

    Args:
        request: JSON string containing the request

    Returns:
        Parsed CommandMessage

    Raises:
        msgspec.DecodeError: If no type successfully parses
    """
    parsed = parse_raw(
        request,
        cls=commands.CommandMessage,  # type: ignore
        allow_unknown_keys=True,
    )
    return cast(commands.CommandMessage, parsed)


class _FileDetailsRequest(FileDetailsRequest, rename="camel"):
    sync_failed: bool = False


class PyodideBridge:
    def __init__(
        self,
        session: PyodideSession,
    ):
        self.session = session
        self.file_system = OSFileSystem()
        self._notebook: PyodideNotebook | None = None
        self.session.consumers.append(self._on_message)

    def _on_message(self, message: KernelMessage) -> None:
        if (
            deserialize_kernel_notification_name(message)
            != "notebook-document-transaction"
        ):
            return
        notification = deserialize_kernel_message(message)
        assert isinstance(
            notification, NotebookDocumentTransactionNotification
        )
        transaction = notification.transaction
        if transaction.source == "host":
            return
        # Kernel/code-mode edits already reached the frontend; retain them for
        # subsequent host saves without sending them back to the kernel.
        document = self.session.app_manager.app.cell_manager.document
        changes = reconcile_transaction(transaction.changes, document)
        document.apply(Transaction(changes=changes, source=transaction.source))
        if self._notebook is not None:
            self._notebook.refresh()

    @property
    def notebook(self) -> PyodideNotebook:
        if self._notebook is None:
            from marimo._pyodide.notebook import PyodideNotebook

            self._notebook = PyodideNotebook(self.session)
        return self._notebook

    def close(self) -> None:
        if self._on_message in self.session.consumers:
            self.session.consumers.remove(self._on_message)
        if self._notebook is not None:
            self._notebook.close()

    def put_control_request(self, request: str) -> None:
        parsed = parse_command(request)
        self.session.put_control_request(parsed)

    def code_complete(self, request: str) -> None:
        parsed = self._parse(request, commands.CodeCompletionCommand)
        self.session.put_completion_request(parsed)

    def _read_code(self) -> ReadCodeResponse:
        notebook = self.notebook.host.peek_notebook(self.notebook.id)
        return ReadCodeResponse(
            contents=self.session.app_manager.to_code(),
            source=NotebookSource(
                notebook_id=notebook.id, etag=notebook.document.etag
            )
            if notebook is not None
            else None,
        )

    def read_code(self) -> str:
        return self._dump(self._read_code())

    async def read_snippets(self) -> str:
        snippets = await read_snippets(self.session._initial_user_config)
        return self._dump(snippets)

    def get_environment_info(self) -> str:
        from marimo._utils.diagnostics import get_system_info

        return self._dump(get_system_info(redact_home=True))

    async def format(self, request: str) -> str:
        parsed = self._parse(request, FormatCellsRequest)
        formatter = DefaultFormatter(line_length=parsed.line_length)

        response = FormatResponse(codes=await formatter.format(parsed.codes))
        return self._dump(response)

    async def save_app_config(self, request: str) -> None:
        parsed = self._parse(request, SaveAppConfigurationRequest)
        await self.notebook.save_app_config(parsed.config)

    def save_user_config(self, request: str) -> None:
        parsed = self._parse(request, SaveUserConfigurationRequest)
        self.session.config_manager.save_config(
            cast(PartialMarimoConfig, parsed.config)
        )
        config = self.session.config_manager.get_config(hide_secrets=False)
        self.session._initial_user_config = config
        self.session.put_control_request(
            UpdateUserConfigCommand(
                config=config.to_dict(),
                edited_paths=tuple(
                    config_paths(
                        parsed.config,
                        leaf_paths=frozenset(config_leaf_types(MarimoConfig)),
                    )
                ),
            )
        )

    def rename_file(self, filename: str) -> None:
        self.session.app_manager.rename(filename)

    def list_files(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileListRequest)
        root = body.path or self.file_system.get_root()
        files = self.file_system.list_files(root)
        response = FileListResponse(files=files, root=root)
        return self._dump(response)

    def file_roots(self) -> str:
        roots = resolve_file_roots(
            self.file_system.get_root(),
            self.session._initial_user_config.file_browser,
        )
        return self._dump(FileRootsResponse(roots=roots))

    def search_files(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileSearchRequest)
        files = self.file_system.search(
            query=body.query,
            path=body.path,
            depth=body.depth,
            include_directories=body.include_directories,
            include_files=body.include_files,
            include_hidden=body.include_hidden,
            limit=body.limit,
        )
        response = FileSearchResponse(
            files=files, query=body.query, total_found=len(files)
        )
        return self._dump(response)

    def file_details(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, _FileDetailsRequest)
        manager = self.session.app_manager
        source = None
        if (
            self.session.mode is SessionMode.EDIT
            and manager.filename is not None
            and Path(body.path).resolve() == Path(manager.filename).resolve()
        ):
            if body.sync_failed:
                return self._dump("needs_sync")
            source = self._read_code()
        response = self.file_system.get_details(
            body.path,
            contents=source.contents if source else None,
            max_bytes=body.max_bytes,
        )
        if source is not None:
            response.source = source.source
            response.file.is_marimo_file = True
        return self._dump(response)

    def create_file_or_directory(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileCreateRequest)
        try:
            # If we need to eliminate the overhead associated with
            # base64-encoding/decoding the file contents, we could try pushing
            # filesystem operations into JavaScript
            decoded_contents = (
                base64.b64decode(body.contents)
                if body.contents is not None
                else None
            )
            info = self.file_system.create_file_or_directory(
                body.path, body.type, body.name, decoded_contents
            )
            response = FileCreateResponse(success=True, info=info)
        except Exception as e:
            response = FileCreateResponse(success=False, message=str(e))
        return self._dump(response)

    def delete_file_or_directory(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileDeleteRequest)
        success = self.file_system.delete_file_or_directory(body.path)
        response = FileDeleteResponse(success=success)
        return self._dump(response)

    def copy_file_or_directory(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileCopyRequest)
        try:
            info = self.file_system.copy_file_or_directory(
                body.path, body.new_path
            )
            response = FileCopyResponse(success=True, info=info)
        except Exception as e:
            response = FileCopyResponse(success=False, message=str(e))
        return self._dump(response)

    def move_file_or_directory(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileMoveRequest)
        try:
            info = self.file_system.move_file_or_directory(
                body.path, body.new_path
            )
            response = FileMoveResponse(success=True, info=info)
        except Exception as e:
            response = FileMoveResponse(success=False, message=str(e))
        return self._dump(response)

    def update_file(
        self,
        request: str,
    ) -> str:
        body = self._parse(request, FileUpdateRequest)
        try:
            Path(body.path).write_text(body.contents, encoding="utf-8")
            response = FileUpdateResponse(success=True)
        except Exception as e:
            response = FileUpdateResponse(success=False, message=str(e))
        return self._dump(response)

    def export_html(self, request: str) -> str:
        parsed = self._parse(request, ExportAsHTMLRequest)
        app = self.session.app_manager.app
        html, filename = Exporter().export_as_html(
            HTMLExportRequest(
                filename=self.session.app_manager.filename,
                app_code=app.to_py(),
                app_config=app.config,
                snapshot=serialize_notebook_snapshot(
                    app,
                    self.session.session_view,
                    drop_virtual_file_outputs=False,
                    include_model_notifications=True,
                ),
                display_config=self.session._initial_user_config.display,
                options=to_html_export_options(parsed),
                layout=(
                    to_html_export_layout(
                        parsed,
                        fallback=self.session.app_manager.read_layout_config,
                    )
                ),
            )
        )
        return self._dump(
            ExportedFile(
                contents=html,
                filename=filename,
                media_type="text/html; charset=utf-8",
            )
        )

    def export_markdown(self, request: str) -> str:
        parsed = self._parse(request, ExportAsMarkdownRequest)
        filename = self.session.app_manager.filename
        result = export_markdown(
            MarkdownExportRequest(
                notebook=self.session.app_manager.app.to_ir(),
                options=to_markdown_export_options(
                    parsed,
                    filename=filename,
                    source_filename=filename,
                ),
            )
        )
        return self._dump(
            ExportedFile(
                contents=result.text,
                filename=result.download_filename,
                media_type="text/plain; charset=utf-8",
            )
        )

    def export_script(self, request: str) -> str:
        self._parse(request, ExportAsScriptRequest)
        result = export_script(
            ScriptExportRequest(
                notebook=replace(
                    self.session.app_manager.app.to_ir(),
                    filename=self.session.app_manager.filename,
                ),
            )
        )
        return self._dump(
            ExportedFile(
                contents=result.text,
                filename=result.download_filename,
                media_type="text/plain; charset=utf-8",
            )
        )

    def _parse(self, request: str, cls: type[T]) -> T:
        return parse_raw(request, cls)

    def _dump(self, response: Any) -> str:
        return encode_json_str(response)


def _dispose_pyodide_lifecycle_items(ctx: RuntimeContext) -> None:
    registry = ctx.cell_lifecycle_registry
    for cell_id, lifecycle_items in list(registry.registry.items()):
        persisted_lifecycle_items = set()
        for lifecycle_item in list(lifecycle_items):
            try:
                should_remove = lifecycle_item.dispose(
                    context=ctx, deletion=True
                )
            except Exception:
                LOGGER.exception("Failed to dispose Pyodide lifecycle item")
                persisted_lifecycle_items.add(lifecycle_item)
                continue

            if not should_remove:
                persisted_lifecycle_items.add(lifecycle_item)

        if persisted_lifecycle_items:
            registry.registry[cell_id] = persisted_lifecycle_items
        else:
            del registry.registry[cell_id]


def _launch_pyodide_kernel(session: PyodideSession) -> RestartableTask:
    from marimo._output.formatters.formatters import register_formatters
    from marimo._runtime._wasm import (
        shutdown_wasm_runtime_work_async,
        wait_for_wasm_runtime_work_async,
    )
    from marimo._runtime.kernel_lifecycle import (
        KernelArgs,
        asyncio_queue_reader,
        collapse_out_of_band,
        create_kernel,
        listen_messages,
        teardown_kernel,
    )

    queues = session._queue_manager
    cell_manager = session.app_manager.app.cell_manager
    register_formatters()
    LOGGER.debug("Launching pyodide kernel")

    # Patches for pyodide compatibility
    patches.patch_pyodide_networking()
    # Some libraries mess with Python's default recursion limit, which becomes
    # a problem when running with Pyodide.
    patches.patch_recursion_limit(limit=1000)

    is_edit_mode = session.mode == SessionMode.EDIT

    stream = PyodideStream(session._on_message, queues.input_queue)
    stdout = PyodideStdout(stream)
    stderr = PyodideStderr(stream)
    stdin = PyodideStdin(stream) if is_edit_mode else None
    debugger = MarimoPdb(stdout=stdout, stdin=stdin) if is_edit_mode else None

    kernel, ctx = create_kernel(
        KernelArgs(
            streams=KernelStreams(
                stream=stream, stdout=stdout, stderr=stderr, stdin=stdin
            ),
            debugger=debugger,
            configs=cell_manager.config_map(),
            app_metadata=session.app_metadata,
            user_config=session._initial_user_config,
            mode=session.mode,
            control_queue=queues.control_queue,
            set_ui_element_queue=queues.set_ui_element_queue,
            virtual_file_storage=None,
        )
    )

    kernel.seed_startup_cells(
        cell._cell for cell in cell_manager.cells() if cell is not None
    )

    if is_edit_mode:
        signal.signal(signal.SIGINT, handlers.construct_interrupt_handler())

    async def handle_message(request: CommandMessage) -> None:
        startup = session._initialization
        if startup is None or request is not startup[0]:
            await kernel.handle_message(request)
            return
        _, initialized = startup
        try:
            await kernel.handle_message(request)
        except BaseException as exc:
            if not initialized.done():
                initialized.set_exception(exc)
            raise
        else:
            if not initialized.done():
                initialized.set_result(None)
        finally:
            session._initialization = None

    async def listen_out_of_band() -> None:
        while True:
            first = await queues.completion_queue.get()
            for command in collapse_out_of_band(
                queues.completion_queue, first=first
            ):
                kernel.dispatch_out_of_band(command, docstrings_limit=5)

    async def listen() -> None:
        try:
            await asyncio.gather(
                listen_messages(
                    handle_message,
                    queues.control_queue,
                    queues.set_ui_element_queue,
                    asyncio_queue_reader,
                ),
                listen_out_of_band(),
            )
        finally:
            try:
                try:
                    _dispose_pyodide_lifecycle_items(ctx)
                except Exception:
                    LOGGER.exception(
                        "Failed to dispose Pyodide lifecycle items"
                    )
                try:
                    await wait_for_wasm_runtime_work_async()
                    await shutdown_wasm_runtime_work_async()
                except Exception:
                    LOGGER.exception(
                        "Failed to shut down Pyodide WASM runtime work"
                    )
            finally:
                teardown_kernel(kernel, ctx)

    return RestartableTask(listen)
