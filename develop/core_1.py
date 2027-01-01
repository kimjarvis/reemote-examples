# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write the canonical Reemote greeting as a local wave.

This is the wave form of ``examples/articles/alpine/hello.py``: when ``present``
is true it installs the greeting and the host name under ``/tmp`` as two
``files.install`` requests, and when ``present`` is false it removes those two
files. It also runs ``uname -r`` through the ``core.Shell`` fact and prints
the kernel release from its ``core.ShellResponse``. No elevation is needed
for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello.py hello -D present=True

The fourth positional wave name (``hello``) is also the inventory role key, so
per-host values can be set under ``roles["hello"]``.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import core, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: The two files the wave installs and removes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"


class HelloVars(BaseModel):
    """The wave's static inputs, bound under ``roles["hello"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the greeting files should be present (``True``) or absent
    #: (``False``).
    present: bool = True


def hello(v: VarsSet[HelloVars]) -> Deploy:
    """Install or remove the canonical Reemote greeting files.

    Args:
        v: The wave's resolved variables, one :class:`HelloVars` per host
            (``resolve_vars(HelloVars, "hello", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        result: core.ShellResponse = yield fact(
            core.Shell,
            name="Read the kernel release",
            command="uname -r",
        )
        if result["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: uname -r failed "
                f"({result['exit_status']}): {result['stderr']}"
            )
        print(f"{host.name} kernel: {result['stdout'].strip()}")

        if hv.present:
            yield op(
                files.install,
                name="Write a greeting",
                content="Hello from reemote!\n",
                dest=GREETING_DEST,
                mode="0644",
            )
            yield op(
                files.install,
                name="Record the host name",
                content=f"written on {host.name}\n",
                dest=HOST_DEST,
                mode="0644",
            )
            return

        yield op(
            files.file,
            name="Remove the greeting",
            path=GREETING_DEST,
            present=False,
        )
        yield op(
            files.file,
            name="Remove the host name record",
            path=HOST_DEST,
            present=False,
        )

    return deploy


__all__ = ["HelloVars", "hello"]
