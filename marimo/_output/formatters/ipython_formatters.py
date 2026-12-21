# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import functools
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from marimo._messaging.mimetypes import KnownMimeType
from marimo._output.builder import h
from marimo._output.formatters.formatter_factory import FormatterFactory
from marimo._plugins.core.media import io_to_data_url

if TYPE_CHECKING:
    from collections.abc import Callable


class IPythonFormatter(FormatterFactory):
    @staticmethod
    def package_name() -> str:
        return "IPython"

    def register(self) -> Callable[[], None]:
        from IPython.display import HTML, Image  # type: ignore

        from marimo._output import formatting
        from marimo._runtime.output import _output

        # Dictionary to store display objects by ID
        display_objects: dict[str, Any] = {}

        def clear_display_objects() -> None:
            """Clear all stored display objects."""
            display_objects.clear()

        # After an interrupted import, cached submodules may be missing
        # from the new IPython package.
        ipython_display = sys.modules["IPython.display"]
        display_functions = sys.modules.get("IPython.core.display_functions")

        # DisplayHandle class to match IPython's API
        class DisplayHandle:
            def __init__(self, display_id: str):
                self.display_id = display_id

            def update(self, obj: Any, **kwargs: Any) -> None:
                update_display(obj, display_id=self.display_id, **kwargs)

        # Monkey patch IPython.display.display, which imperatively writes
        # outputs to the frontend
        @functools.wraps(ipython_display.display)
        def display(*objs: Any, **kwargs: Any) -> DisplayHandle | None:
            # If clear is True, clear the output before displaying
            if kwargs.pop("clear", False):
                _output.clear()

            # Get display_id if provided
            display_id = kwargs.pop("display_id", None)
            if display_id is True:  # Generate a new display_id if True
                import uuid

                display_id = str(uuid.uuid4())

            raw = kwargs.pop("raw", False)
            for value in objs:
                # raw means it's a mimebundle, with the key (mime) and value (raw data)
                if raw and isinstance(value, dict):
                    output_value = ReprMimeBundle(value)
                else:
                    output_value = value

                # Store the object if display_id is provided
                if display_id is not None:
                    display_objects[display_id] = output_value

                _output.append(output_value)

            # Return a DisplayHandle if display_id is provided
            if display_id is not None:
                return DisplayHandle(display_id)
            return None

        # Implement update_display function
        def update_display(
            obj: Any, *, display_id: str, **kwargs: Any
        ) -> None:
            """Update an existing display by id

            Parameters
            ----------
            obj : Any
                The object with which to update the display
            display_id : str
                The id of the display to update
            """
            if display_id not in display_objects:
                return

            # Update the stored object
            raw = kwargs.pop("raw", False)
            if raw and isinstance(obj, dict):
                display_objects[display_id] = ReprMimeBundle(obj)
            else:
                display_objects[display_id] = obj

            # Append the updated object to the output
            _output.replace(display_objects[display_id])

        # display_functions also backs helpers like display_markdown.
        originals = {}
        for module in (ipython_display, display_functions):
            if module is None:
                continue
            originals[module] = (
                module.display,
                getattr(module, "update_display", None),
            )
            module.display = display
            module.update_display = update_display

        def unpatch() -> None:
            clear_display_objects()
            for module, (old_display, old_update_display) in originals.items():
                module.display = old_display
                if old_update_display is None:
                    del module.update_display
                else:
                    module.update_display = old_update_display

        @formatting.formatter(HTML)
        def _format_html(html: HTML) -> tuple[KnownMimeType, str]:
            if html.url is not None:
                # TODO(akshayka): resize iframe not working
                data = h.iframe(
                    src=html.url,
                    onload="__resizeIframe(this)",
                    width="100%",
                )
            else:
                data = str(html._repr_html_())  # type: ignore

            return ("text/html", data)

        @formatting.formatter(Image)
        def _format_image(img: Image) -> tuple[KnownMimeType, str]:
            if img.data is not None:
                mime_type = img._MIMETYPES.get(
                    img.format, f"image/{img.format}"
                )
                data_url = io_to_data_url(img.data, mime_type)
                return (cast(KnownMimeType, mime_type), data_url or "")
            elif img.url is not None:
                return ("text/html", h.img(src=img.url, alt=""))
            return ("text/plain", repr(img))

        return unpatch


@dataclass
class ReprMimeBundle:
    data: dict[str, Any]

    def _repr_mimebundle_(
        self,
        include: Any = None,
        exclude: Any = None,
    ) -> dict[str, Any]:
        del include, exclude
        return self.data
