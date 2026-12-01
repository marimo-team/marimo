from __future__ import annotations

import inspect
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pkgutil import resolve_name
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from marimo._messaging.msgspec_encoder import (
    asdict,
    encode_json_bytes,
)
from marimo._utils.parse_dataclass import parse_raw

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import msgspec


def try_assert_n_times(n: int, assert_fn: Callable[[], None]) -> None:
    """Attempt an assert multiple times.

    Sleeps between each attempt.
    """
    n_tries = 0
    while n_tries <= n - 1:
        try:
            assert_fn()
            return
        except Exception:
            n_tries += 1
            time.sleep(0.1)
    assert_fn()


def assert_serialize_roundtrip(obj: msgspec.Struct) -> None:
    serialized = encode_json_bytes(obj)
    cls = type(obj)
    parsed = parse_raw(serialized, cls)
    assert asdict(obj) == asdict(parsed), f"{asdict(obj)} != {asdict(parsed)}"


def explore_module(
    module: Any, indent: int = 0, visited: set[int] | None = None
) -> list[str]:
    """
    Recursively explore a module and print all public exported items.

    Args:
        module: The module or object to explore
        indent: Current indentation level (for pretty printing)
        visited: Set[int] = set()
    """
    if visited is None:
        visited = set()

    # Skip if we've already visited this object
    if id(module) in visited:
        return []

    visited.add(id(module))

    results: list[str] = []
    # Get all attributes of the module
    for name, obj in inspect.getmembers(module):
        # Skip private/special attributes (starting with _)
        if name.startswith("_"):
            continue

        # Create indentation string
        indent_str = "  " * indent

        # Print the current item
        results.append(f"{indent_str}{name}")

        # Recursively explore if it's a module, class, or other container type
        if inspect.ismodule(obj) and obj.__name__.startswith(module.__name__):
            # Only recurse into submodules of the original module
            results.extend(explore_module(obj, indent + 1, visited))

    return results


def host_openapi(*, experimental: bool = False) -> dict[str, Any]:
    """The OpenAPI document that the host protocol package prints.

    Skips the test where the JavaScript workspace is not installed.
    """
    import json
    import subprocess
    from pathlib import Path

    import pytest

    package = Path(__file__).parents[1] / "packages" / "host-protocol"
    if not (package / "node_modules").exists():
        pytest.skip(
            "needs the host protocol package, run "
            "pnpm install --filter @marimo-team/host-protocol --prod"
        )
    printed = subprocess.run(
        [
            "node",
            str(package / "scripts" / "openapi.ts"),
            *(["--experimental"] if experimental else []),
        ],
        check=True,
        capture_output=True,
    )
    document: dict[str, Any] = json.loads(printed.stdout)
    return document


@contextmanager
def assert_call_counts(expected: dict[str, int]) -> Iterator[None]:
    """Check call counts while running the real functions.

    Patch names where the caller uses them. Restore patches on every exit.
    """
    stack = ExitStack()
    try:
        spies = {
            target: stack.enter_context(
                patch(target, wraps=resolve_name(target))
            )
            for target in expected
        }
        yield
        actual = {target: spy.call_count for target, spy in spies.items()}
        assert actual == expected
    finally:
        stack.close()


def modules_imported_by(statement: str) -> frozenset[str]:
    """Return the modules that `statement` loads in a fresh interpreter.

    Use this to guard startup cost: assert that `import marimo` does not
    load a package that is meant to be imported on first use.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"{statement}\nimport sys\nprint('\\n'.join(sys.modules))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return frozenset(result.stdout.split())
