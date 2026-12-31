"""Undo what changed in a ``finally`` pass driven by closure-captured outputs.

This builds on ``develop/canonical_7.py``. ``main()`` captures each child's
returned ``Wave1Outputs`` into a closure dict (``outputs[host.name]``) because
``run_waves`` itself only returns ``(WaveReport, hosts)``. Here that same
closure dict drives the cleanup pass: ``Wave1Outputs.notified`` holds exactly
the hosts whose host-record operation reported ``changed``, so an ``undo``
role built after ``run_waves`` returns (or raises) removes the relay marker
and host record only on hosts recorded as changed, and yields nothing on any
other host.

``main()`` also passes a small ``host_factory`` wrapper to ``run_waves`` that
records each constructed ``Host`` in ``latest_hosts`` by host name. Because
``run_waves``'s own ``finally`` closes every host (committing an image-based
docker container and setting ``host.image_id``) *before* control unwinds to
``main()``'s ``except``/``finally`` -- and ``run_waves`` only returns its
``hosts`` list on normal completion -- ``latest_hosts`` lets the ``finally``
undo pass thread the newest committed ``image_id`` into its own inventory even
when a middle pass raises partway through.

The ``main()`` sequence is:

1. A ``dry=True`` preview populates a separate ``preview_captured`` dict, which
   stays empty because the preview parks on ``wave_1``'s first ``fact`` barrier.
2. Inside ``try``, apply pass 1 runs ``wave_1`` and fills ``outputs``; pass 2
   runs ``wave_2``'s relay on the ``notified`` union computed from ``outputs``.
3. In ``finally``, ``undo_changes(outputs)`` builds a fresh closure over the
   captured dict *at undo time*, runs under ``scoped("undo", ...)`` on the
   latest committed container state, and verifies with a ``Shell`` check that
   both managed files are gone.

Run it with::

    uv run python develop/canonical_8.py

The single-process ``wave`` factory is also still loadable from the CLI::

    uv run reemote local inventory_dev_docker.json develop/canonical_8.py wave -D present=True
"""

import asyncio
import copy
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, checkpoint, fact, scoped

from reemote import Shell, changed_hosts, format_waves, resolve_vars, run_waves

INVENTORY = [
    {
        "host": "demo",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
        "roles": {
            "wave_2": {"note": "relayed from wave_1"},
        },
    },
]

HOST_DEST = "/tmp/reemote-host.txt"
RELAY_DEST = "/tmp/reemote-relay.txt"

RECORD_NAME = "Record the host name"
REMOVE_NAME = "Remove the host name record"
RELAY_NAME = "Record the relay notification"
NOTIFYING_NAMES = (RECORD_NAME, REMOVE_NAME)


class Wave1Vars(BaseModel):
    """Static inputs of ``wave_1``, bound under ``roles["wave_1"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True


class Wave2Vars(BaseModel):
    """Static inputs of ``wave_2``, bound under ``roles["wave_2"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    note: str = "host record changed"


class WaveVars(BaseModel):
    """Static inputs of the composing ``wave``, bound under ``roles["wave"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True


@dataclass(frozen=True)
class Wave1Outputs:
    """Typed value ``wave_1`` returns to its caller."""

    present: bool
    notified: frozenset[str]


def wave_1(v: VarsSet[Wave1Vars]) -> Deploy:
    """Role 1: manage the host record and publish who changed it."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if hv.present:
            linux_name = yield fact(server.LinuxName)
            yield op(
                files.install,
                name=RECORD_NAME,
                content=f"{host.name} is a {linux_name} host.\n",
                dest=HOST_DEST,
                mode="0644",
            )
        else:
            yield op(
                files.file,
                name=REMOVE_NAME,
                path=HOST_DEST,
                present=False,
            )

        report = yield checkpoint("wave_1 record stage")
        notified = changed_hosts(report, NOTIFYING_NAMES)
        return Wave1Outputs(present=hv.present, notified=notified)

    return deploy


def wave_2(v: VarsSet[Wave2Vars], notified: frozenset[str]) -> Deploy:
    """Role 2 handler: write the relay marker only on notified hosts."""

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified:
            return
        wv = v.for_host(host)
        yield op(
            files.install,
            name=RELAY_NAME,
            content=f"{wv.note} on {host.name}\n",
            dest=RELAY_DEST,
            mode="0644",
        )

    return deploy


def undo_changes(outputs: Mapping[str, Wave1Outputs]) -> Deploy:
    """Undo role: clean up only hosts reported changed in ``outputs``.

    Call the factory AFTER the apply run_waves calls (here from ``finally``)
    so the closure is built from the dict's final contents. Hosts absent from
    ``outputs`` or with an empty ``notified`` set emit no undo operations.
    """
    notified_union = frozenset().union(
        *(out.notified for out in outputs.values())
    )

    def undo(host: Host) -> Generator[StageItem, Any]:
        if host.name not in notified_union:
            return
        yield op(
            files.file,
            name="Undo relay marker",
            path=RELAY_DEST,
            present=False,
        )
        yield op(
            files.file,
            name="Undo host record",
            path=HOST_DEST,
            present=False,
        )
        check = yield act(
            Shell,
            name="Verify managed files were removed",
            command=f"test ! -e {HOST_DEST} && test ! -e {RELAY_DEST}",
        )
        if check["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: undo verification failed "
                f"({check['exit_status']}): {check['stderr']}"
            )

    return undo


def wave(v: VarsSet[WaveVars]) -> Deploy:
    """CLI wave entry: compose wave_1 and wave_2 in one run_waves pass."""
    w1v = VarsSet(
        "wave_1",
        MappingProxyType(
            {
                name: Wave1Vars(present=vw.present)
                for name, vw in v.values.items()
            }
        ),
    )
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)
    captured: dict[str, Wave1Outputs] = {}

    def deploy(host: Host) -> Generator[StageItem, Any]:
        out = yield from scoped("wave_1", wave_1(w1v))(host)
        captured[host.name] = out
        yield from scoped("wave_2", wave_2(w2v, out.notified))(host)
        if out.present:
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


def chained_inventory(latest_hosts: Mapping[str, Host]) -> list[dict[str, Any]]:
    """Inventory for a follow-up pass on the newest committed docker state.

    ``image_id`` is set once ``run_waves`` closes an image-identifier host;
    existing-container entries keep their identifier unchanged.
    """
    inv = copy.deepcopy(INVENTORY)
    for entry in inv:
        h = latest_hosts.get(entry["host"])
        image_id = getattr(h, "image_id", None) if h is not None else None
        if image_id:
            entry["connection"]["identifier"] = image_id
    return inv


async def main():
    w1v = resolve_vars(Wave1Vars, "wave_1", INVENTORY)
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)

    # 1. Dry preview: separate closure dict stays empty; never feeds the undo.
    preview_captured: dict[str, Wave1Outputs] = {}

    def dry_first_pass(host: Host) -> Generator[StageItem, Any]:
        preview_captured[host.name] = yield from scoped(
            "wave_1", wave_1(w1v)
        )(host)

    dry_report, _ = await run_waves(INVENTORY, dry_first_pass, dry=True)
    print("== Dry preview (one wave deep) ==")
    print(format_waves(dry_report))
    print(f"preview_captured after dry run: {preview_captured!r}")

    # 2-3. Apply passes + finally undo. latest_hosts is updated by the factory
    # for every pass, so even a failing pass (which returns no hosts list)
    # leaves its committed image_id available for the undo pass.
    outputs: dict[str, Wave1Outputs] = {}
    latest_hosts: dict[str, Host] = {}

    def capture_host(entry: dict[str, Any]) -> Host:
        h = Host.from_inventory(entry)
        latest_hosts[entry["host"]] = h
        return h

    try:
        def first_pass(host: Host) -> Generator[StageItem, Any]:
            out = yield from scoped("wave_1", wave_1(w1v))(host)
            outputs[host.name] = out

        report1, _ = await run_waves(
            INVENTORY, first_pass, host_factory=capture_host
        )
        print("\n== Apply pass 1 (wave_1) ==")
        print(format_waves(report1))

        notified_union = frozenset().union(
            *(out.notified for out in outputs.values())
        )
        print("== Captured outputs in main() after pass 1 ==")
        for name in sorted(outputs):
            out = outputs[name]
            print(
                f"{name}: present={out.present} "
                f"notified={sorted(out.notified)}"
            )

        def second_pass(host: Host) -> Generator[StageItem, Any]:
            yield from scoped(
                "wave_2", wave_2(w2v, notified_union)
            )(host)

        inv2 = chained_inventory(latest_hosts)
        report2, _ = await run_waves(
            inv2, second_pass, host_factory=capture_host
        )
        print("\n== Pass 2 (wave_2 relay from captured outputs) ==")
        print(format_waves(report2))
    finally:
        def undo_pass(host: Host) -> Generator[StageItem, Any]:
            yield from scoped("undo", undo_changes(outputs))(host)

        summary = {
            k: (out.present, sorted(out.notified))
            for k, out in sorted(outputs.items())
        }
        print("\n== Finally undo pass (driven by outputs closure dict) ==")
        print(f"outputs at undo time: {summary}")
        report_undo, _ = await run_waves(
            chained_inventory(latest_hosts),
            undo_pass,
            host_factory=capture_host,
        )
        print(format_waves(report_undo))


if __name__ == "__main__":
    asyncio.run(main())
