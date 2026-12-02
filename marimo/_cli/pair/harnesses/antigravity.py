# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from marimo._cli.pair.client import PairError, PairInputError
from marimo._cli.pair.delivery import DeliveryTarget, ProcessHandle

if TYPE_CHECKING:
    from collections.abc import Mapping

    import psutil

_AGENTAPI_EXE = "ANTIGRAVITY_AGENTAPI_EXE"
_NATIVE_SESSION_REQUIRED = "Run connect inside a native Antigravity session."


def _run_agentapi(
    executable: str,
    *args: str,
    timeout: int,
    env: Mapping[str, str] | None = None,
) -> int:
    return subprocess.run(
        [executable, "agentapi", *args],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    ).returncode


def _is_executable(process: psutil.Process, executable: str) -> bool:
    import psutil

    try:
        return os.path.samefile(process.exe(), executable)
    except (OSError, psutil.AccessDenied):
        return False


class AntigravityHarness:
    """Discover an Antigravity conversation and verify that it is live."""

    kind = "antigravity"

    def identity(self, env: Mapping[str, str]) -> str | None:
        address = env.get("ANTIGRAVITY_CONVERSATION_ID")
        if not address and "ANTIGRAVITY_AGENT" in env:
            raise PairInputError(
                "Antigravity did not export a conversation ID. "
                "Run this command inside a native Antigravity session."
            )
        return address or None

    def detect(
        self,
        env: Mapping[str, str],
        *,
        process: ProcessHandle | None = None,
        check_ready: bool = True,
    ) -> DeliveryTarget | None:
        import psutil

        address = self.identity(env)
        if address is None:
            return None
        owner = process
        if owner is None:
            executable = env.get(_AGENTAPI_EXE)
            if not executable:
                raise PairInputError(
                    f"Antigravity did not export {_AGENTAPI_EXE}."
                )
            # The CLI and the desktop app serve sessions from different
            # binaries. Each one names itself as the agentapi executable.
            try:
                for ancestor in psutil.Process().parents():
                    if _is_executable(ancestor, executable):
                        owner = ProcessHandle.capture(ancestor.pid)
                        break
            except psutil.Error as error:
                raise PairInputError(
                    "Could not identify the Antigravity process."
                ) from error
        if owner is None:
            raise PairInputError(_NATIVE_SESSION_REQUIRED)
        if check_ready:
            self._check_ready(env, address)
        return DeliveryTarget(self.kind, address, "Antigravity", process=owner)

    def check(self) -> None:
        address = self.identity(os.environ)
        if address is None:
            raise PairInputError(_NATIVE_SESSION_REQUIRED)
        self._check_ready(os.environ, address)

    @staticmethod
    def _check_ready(env: Mapping[str, str], address: str) -> None:
        for key in (
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            _AGENTAPI_EXE,
        ):
            if not env.get(key):
                raise PairInputError(f"Antigravity did not export {key}.")

        message = (
            "Could not verify the Antigravity conversation. "
            "Run connect inside an active Antigravity session."
        )
        # agy can report a successful send to an unknown conversation.
        try:
            returncode = _run_agentapi(
                env[_AGENTAPI_EXE],
                "get-conversation-metadata",
                address,
                timeout=5,
                env=env,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise PairInputError(message) from None
        if returncode != 0:
            raise PairInputError(message)

    def open_inbox(self, target: DeliveryTarget) -> AntigravityInbox:
        return AntigravityInbox(target)


@dataclass(frozen=True)
class AntigravityInbox:
    """Send messages to one Antigravity conversation while its owner is alive.

    The session server address and credential come from the process
    environment, so the sender must inherit the environment of the session.
    """

    target: DeliveryTarget
    inbox_bytes: ClassVar[int] = 8 * 1024

    def send(self, text: str) -> None:
        executable = os.environ.get(_AGENTAPI_EXE)
        if not executable:
            raise PairError(f"Antigravity did not export {_AGENTAPI_EXE}.")
        try:
            returncode = _run_agentapi(
                executable,
                "send-message",
                self.target.address,
                text,
                timeout=15,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise PairError(
                "Could not deliver the message to Antigravity."
            ) from None
        if returncode != 0:
            raise PairError("Antigravity rejected the message.")

    def alive(self) -> bool:
        return self.target.process is not None and self.target.process.alive()
