# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import os
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

import marimo._output.data.data as mo_data
from marimo._dependencies.dependencies import DependencyManager
from marimo._output.builder import h
from marimo._output.hypertext import Html
from marimo._output.rich_help import mddoc
from marimo._output.utils import create_style, normalize_dimension
from marimo._plugins.core.media import io_to_data_url

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


def convert_numpy_to_wav(
    data: NDArray[np.int16], rate: int, normalize: bool
) -> bytes:
    import numpy as np

    def get_normalization_factor(
        max_abs_value: float, normalize: bool
    ) -> float | int:
        if not normalize and max_abs_value > 1:
            raise ValueError(
                "Audio data must be between -1 and 1 when normalize=False."
            )
        return max_abs_value if normalize and max_abs_value > 0 else 1

    data = np.array(data, dtype=float)
    if len(data.shape) == 1:
        nchannels = 1
    elif len(data.shape) == 2:
        nchannels = data.shape[0]
        data = data.T.ravel()
    else:
        raise ValueError("Array audio input must be a 1D or 2D array")

    # initial=0: an empty clip has no maximum and is written as an empty file
    max_abs_value = np.max(np.abs(data), initial=0)
    normalization_factor = get_normalization_factor(max_abs_value, normalize)
    scaled = data / normalization_factor * 32767
    scaled_bytes = scaled.astype("<h").tobytes()

    buffer = io.BytesIO()
    with wave.open(buffer, mode="wb") as waveobj:
        waveobj.setnchannels(nchannels)
        waveobj.setframerate(rate)
        waveobj.setsampwidth(2)
        waveobj.setcomptype("NONE", "NONE")
        waveobj.writeframes(scaled_bytes)
    return buffer.getvalue()


def get_resolved_src(
    src: str | bytes | io.BytesIO | io.BufferedReader | Path | NDArray[Any],
    rate: int | None,
    normalize: bool,
) -> str | None:
    """Determines the correct URL for the given audio source."""

    if isinstance(src, (io.BufferedReader, io.BytesIO)):
        pos = src.tell()
        src.seek(0)
        resolved_src = mo_data.audio(src.read()).url
        src.seek(pos)
        return resolved_src

    if isinstance(src, bytes):
        return mo_data.audio(src).url

    if isinstance(src, Path):
        expanded = src.expanduser()
        if expanded.is_file():
            ext = expanded.suffix or ".wav"
            return mo_data.audio(expanded.read_bytes(), ext=ext).url
        return src.as_posix()

    if isinstance(src, str) and os.path.isfile(os.path.expanduser(src)):
        src = os.path.expanduser(src)
        with open(src, "rb") as f:
            return mo_data.audio(f.read(), ext=os.path.splitext(src)[1]).url

    if DependencyManager.numpy.imported():
        import numpy as np

        if isinstance(src, np.ndarray) or hasattr(src, "__array__"):
            if rate is None:
                raise ValueError(
                    "rate must be specified when data is an array of audio samples."
                )
            wav_data = convert_numpy_to_wav(np.asarray(src), rate, normalize)
            return mo_data.audio(wav_data).url

    return io_to_data_url(src, fallback_mime_type="audio/wav")


@mddoc
def audio(
    src: str | bytes | io.BytesIO | io.BufferedReader | Path | NDArray[Any],
    rate: int | None = None,
    normalize: bool = True,
    *,
    width: int | str | None = None,
    style: dict[str, Any] | None = None,
) -> Html:
    """Render an audio file as HTML.

    Args:
        src: a path or URL to an audio `file`, `bytes`,
            or a file-like object opened in binary mode,
            `1D numpy array` → Mono waveform,
            `2D numpy array` → Multi-channel waveform (Shape: `[NCHAN, NSAMPLES]`),
            or any array-like implementing the `__array__` protocol (e.g. `torch.Tensor`).
        rate: Sampling rate (required only for NumPy arrays).
        normalize: Whether to rescale NumPy array audio to its max range (`True` by default).
            If `False`, values must be in `[-1, 1]`, or an error is raised.
            Does not apply to non-array audio sources.
        width: Optional width of the audio element (e.g. `300` or `"100%"`).
        style: Optional dictionary of CSS styles to apply to the audio element.

    Returns:
        An audio player as an `Html` object.

    Example:
        ```python3
        mo.audio(
            src="https://upload.wikimedia.org/wikipedia/commons/8/8c/Ivan_Ili%C4%87-Chopin_-_Prelude_no._1_in_C_major.ogg"
        )

        mo.audio(src="path/to/local/file.wav")
        ```
    """
    resolved_src = get_resolved_src(src, rate, normalize)
    styles = (
        create_style(
            {
                "width": normalize_dimension(width),
                **(style or {}),
            }
        )
        or None
    )
    return Html(h.audio(src=resolved_src, controls=True, style=styles))
