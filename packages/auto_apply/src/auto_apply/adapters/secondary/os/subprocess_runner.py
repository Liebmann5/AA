"""Secondary OS adapter for synchronous and detached child-process execution."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from auto_apply.domain.ports.process_runner_port import ProcessRunnerPort


class SubprocessRunnerAdapter(ProcessRunnerPort):
    """Stdlib `subprocess` implementation of `ProcessRunnerPort`."""

    def run(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        kwargs.setdefault("capture_output", True)
        kwargs.setdefault("text", True)
        kwargs.setdefault("timeout", 900)
        return subprocess.run(cmd, **kwargs)

    def launch_detached(self, cmd: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
        popen_kwargs: dict[str, Any] = {}
        if kwargs.pop("devnull", True):
            popen_kwargs["stdin"] = subprocess.DEVNULL
            popen_kwargs["stdout"] = subprocess.DEVNULL
            popen_kwargs["stderr"] = subprocess.DEVNULL
        if "close_fds" in kwargs:
            popen_kwargs["close_fds"] = kwargs.pop("close_fds")
        else:
            popen_kwargs["close_fds"] = True
        if "cwd" in kwargs and kwargs["cwd"] is not None:
            popen_kwargs["cwd"] = kwargs.pop("cwd")
        else:
            kwargs.pop("cwd", None)
        if "env" in kwargs and kwargs["env"] is not None:
            popen_kwargs["env"] = kwargs.pop("env")
        else:
            kwargs.pop("env", None)

        windows_no_window = bool(kwargs.pop("windows_no_window", False))
        windows_detached = bool(kwargs.pop("windows_detached", False))
        new_process_group = bool(kwargs.pop("new_process_group", False))
        start_new_session = bool(kwargs.pop("start_new_session", False))

        if os.name == "nt":
            flags = int(kwargs.pop("creationflags", 0))
            if windows_no_window:
                flags |= int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            if windows_detached:
                flags |= int(getattr(subprocess, "DETACHED_PROCESS", 0))
            if new_process_group:
                flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            if flags:
                popen_kwargs["creationflags"] = flags
        else:
            kwargs.pop("creationflags", None)
            if start_new_session:
                popen_kwargs["start_new_session"] = True

        popen_kwargs.update(kwargs)
        return subprocess.Popen(cmd, **popen_kwargs)


__all__ = ["SubprocessRunnerAdapter"]
