"""Write the host record, read it back with a shell action, and print it.

This is the wave form of ``develop/hello3.py``: it reads the ``LinuxName``
fact as in ``develop/hello2.py``, installs the host record under ``/tmp``, reads
it back with a ``Shell`` action, and prints the read-back message. No elevation
is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local inventory_dev_docker.json develop/canonical_2.py wave
"""

import asyncio
from collections.abc import Generator
from typing import Any

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.stages import Deploy, StageItem, act, fact

from reemote import Shell, format_waves, run_waves

INVENTORY = [
    {
        "host": "demo",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
]

HOST_DEST = "/tmp/reemote-host.txt"


def wave() -> Deploy:
    def deploy_host_record(host: Host) -> Generator[StageItem, Any]:
        linux_name = yield fact(server.LinuxName)
        yield op(
            files.install,
            name="Record the host name",
            content=f"Host {host.name} a {linux_name} host.\n",
            dest=HOST_DEST,
            mode="0644",
        )

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from deploy_host_record(host)
        result = yield act(
            Shell,
            name="Read the host record back",
            command=f"cat {HOST_DEST}",
        )
        if result["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: reading {HOST_DEST} failed "
                f"({result['exit_status']}): {result['stderr']}"
            )
        print(result["stdout"].strip())

    return deploy


async def main():
    deploy = wave()
    report, _ = await run_waves(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_waves(report))

    report, _ = await run_waves(INVENTORY, deploy)
    print("\n== Applied ==")
    print(format_waves(report))


if __name__ == "__main__":
    asyncio.run(main())
