# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write a greeting, inspect it with a shell action, then record the host.

The wave is one deploy that composes two deploys with a ``Shell`` action
between them: the first deploy writes the greeting to ``/tmp``, the action
reads it back with ``cat``, and the second deploy writes the host record using
the action's captured output. Each barrier -- the ``Shell`` action -- closes
the current wave, so the preview shows the greeting deploy, the action barrier
and then the host-record deploy in order. No elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local single_inventory.json develop/hello3.py hello3
"""

from collections.abc import Generator
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files
from reemote.stages import Deploy, StageItem, act

from reemote import Shell

#: The two files the wave writes, matching the greeting example.
GREETING_DEST = "/tmp/reemote-hello.txt"
HOST_DEST = "/tmp/reemote-host.txt"


def hello3() -> Deploy:
    """Install a greeting, read it with a shell action, then record the host.

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy_greeting(host: Host) -> Generator[StageItem, Any]:
        """First deploy: write the greeting file."""
        yield op(
            files.install,
            name="Write a greeting",
            content="Hello from reemote!\n",
            dest=GREETING_DEST,
            mode="0644",
        )

    def deploy_host_record(
        host: Host, greeting: str
    ) -> Generator[StageItem, Any]:
        """Second deploy: record the host name and the greeting read back."""
        yield op(
            files.install,
            name="Record the host name",
            content=f"{host.name} read back: {greeting}",
            dest=HOST_DEST,
            mode="0644",
        )

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from deploy_greeting(host)
        result = yield act(
            Shell,
            name="Read the greeting back",
            command=f"cat {GREETING_DEST}",
        )
        if result["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: reading {GREETING_DEST} failed "
                f"({result['exit_status']}): {result['stderr']}"
            )
        yield from deploy_host_record(host, result["stdout"])

    return deploy


__all__ = ["hello3"]
