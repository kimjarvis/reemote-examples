"""Write the host record with a reusable component, read it back, or remove it.

This extends ``develop/canonical_3.py`` by lifting ``deploy_host_record`` out of
``wave`` to module scope. Because its signature is ``(host: Host) -> Generator``
it is itself a ``Deploy`` component: another wave can compose it with
``yield from deploy_host_record(host)``, and a caller can also pass it directly
to ``run_waves``. The wave still reads ``present`` from ``roles["wave"]``: when
true it runs the component, reads ``/tmp/reemote-host.txt`` back with a
``Shell`` action and prints the read-back message; when false it removes the
host record. No elevation is needed for ``/tmp``.

Run it with the ``local`` action::

    uv run reemote local inventory_dev_docker.json develop/canonical_4.py wave -D present=True
    uv run reemote local inventory_dev_docker.json develop/canonical_4.py wave -D present=False

The fourth positional wave name (``wave``) is also the inventory role key, so
per-host values can be set under ``roles["wave"]``.
"""

import asyncio
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote import Shell, format_waves, resolve_vars, run_waves
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact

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


class WaveVars(BaseModel):
    """The wave's static inputs, bound under ``roles["wave"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the host record should be present (``True``) or absent
    #: (``False``).
    present: bool = True


def deploy_host_record(host: Host) -> Generator[StageItem, Any]:
    """Reusable component: install the host record on one host."""
    linux_name = yield fact(server.LinuxName)
    yield op(
        files.install,
        name="Record the host name",
        content=f"{host.name} is a {linux_name} host.\n",
        dest=HOST_DEST,
        mode="0644",
    )


def wave(v: VarsSet[WaveVars]) -> Deploy:
    def deploy(host: Host) -> Generator[StageItem, Any]:
        wv = v.for_host(host)
        if wv.present:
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
            return

        yield op(
            files.file,
            name="Remove the host name record",
            path=HOST_DEST,
            present=False,
        )

    return deploy


async def main():
    v = resolve_vars(WaveVars, "wave", INVENTORY)
    deploy = wave(v)
    report, _ = await run_waves(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_waves(report))

    report, _ = await run_waves(INVENTORY, deploy)
    print("\n== Applied ==")
    print(format_waves(report))
    results = report.results()
    if results:
        print("\n--> Results:")
        print(results)


if __name__ == "__main__":
    asyncio.run(main())
