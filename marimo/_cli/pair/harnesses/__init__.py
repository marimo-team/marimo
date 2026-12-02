# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

from marimo._cli.pair.client import (
    NoSupportedInboxError,
    PairInputError,
    UnsupportedInboxError,
)
from marimo._cli.pair.delivery import ProcessHandle
from marimo._cli.pair.harnesses.antigravity import AntigravityHarness
from marimo._cli.pair.harnesses.claude import ClaudeHarness
from marimo._cli.pair.harnesses.codex import CodexHarness
from marimo._cli.pair.harnesses.opencode import OpenCodeHarness

if TYPE_CHECKING:
    from collections.abc import Mapping

    from marimo._cli.pair.delivery import DeliveryTarget, Harness


def registered_harnesses() -> list[Harness]:
    return [
        CodexHarness(),
        ClaudeHarness(),
        OpenCodeHarness(),
        AntigravityHarness(),
    ]


def environment_identity(
    env: Mapping[str, str], kind: str | None = None
) -> tuple[str, str | None]:
    candidates = [harness_for(kind)] if kind else registered_harnesses()
    found = [
        (candidate.kind, identity)
        for candidate in candidates
        if (identity := candidate.identity(env)) is not None
    ]
    if len(found) > 1:
        raise PairInputError(
            "Nested harnesses detected. Pass --harness <kind>."
        )
    if kind and not found:
        raise PairInputError(
            f"No {kind} conversation detected. Run detach inside that harness."
        )
    return found[0] if found else ("unknown", None)


def harness_for(kind: str) -> Harness:
    for candidate in registered_harnesses():
        if candidate.kind == kind:
            return candidate
    raise PairInputError(f"Unsupported harness: {kind}.")


def detect_target(
    env: Mapping[str, str],
    harness: str | None,
    pid: int | None = None,
    *,
    check_ready: bool = True,
) -> tuple[Harness, DeliveryTarget]:
    process = None
    if pid is not None:
        import psutil

        if pid <= 0:
            raise PairInputError("--pid must be a positive process ID.")
        try:
            process = ProcessHandle.capture(pid)
            if not process.alive():
                raise PairInputError(
                    "The process selected by --pid is not running."
                )
        except psutil.Error as error:
            raise PairInputError(
                "Could not inspect the process selected by --pid."
            ) from error
    found = []
    for candidate in registered_harnesses():
        if harness is not None and candidate.kind != harness:
            continue
        target = candidate.detect(
            env, process=process, check_ready=check_ready
        )
        if target is not None:
            found.append((candidate, target))
    if len(found) > 1:
        raise PairInputError(
            "Nested harnesses detected. Pass --harness <kind>."
        )
    if not found:
        raise NoSupportedInboxError(
            "No supported inbox detected. Run connect inside Codex, Claude Code, OpenCode, or Antigravity."
        )
    return found[0]


def try_detect_target(
    env: Mapping[str, str],
) -> tuple[Harness, DeliveryTarget] | None:
    try:
        return detect_target(env, None, check_ready=False)
    except (NoSupportedInboxError, UnsupportedInboxError):
        return None
