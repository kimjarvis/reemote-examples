"""Restore pre-existing file contents byte-for-byte in the finally undo pass.

This builds on ``develop/canonical_9.py``. ``canonical_9.py`` isolated failures
per host and cleaned every attempted host, but its undo only *removed* managed
files — if a host already had ``/tmp/reemote-host.txt`` before the deploy, that
original content was lost. ``canonical_10.py`` pre-captures the real file state
with ``fact(files.FileContents, path=...)`` before ``wave_1`` touches anything
and restores it byte-for-byte in ``finally``.

A pre-apply snapshot pass (one ``run_waves`` per host, run concurrently before
any apply wave) populates a third closure dict in ``main()``:

- ``preexisting[host_name]`` maps each managed path to its ``FileContents``
  result: ``None`` when the path was absent, or the exact file text (including
  whether it ends in a newline, and ``""`` for an existing-but-empty file).
  ``main()`` refuses to start the apply pass if any host's snapshot failed —
  never mutate a host whose prior state was not captured.

The demo seeds a pre-existing baseline onto ``demo-ok`` (standing in for files
a real long-lived host already owns) while leaving ``demo-bad`` pristine:

- ``demo-ok`` has a pre-existing ``HOST_DEST`` with two lines and **no trailing
  newline** and a pre-existing ``RELAY_DEST`` ending in a newline. ``wave_1``
  overwrites the host record, pass 2's relay overwrites the relay marker, and
  undo reinstalls both captured strings with ``files.install``. Because
  ``FileContents`` is read via ``cat`` without stripping stdout and
  ``files.install`` uploads ``content.encode()`` verbatim, the missing final
  newline survives restore byte-for-byte. ``is None`` (never ``not original``)
  separates absent (remove with ``files.file(present=False)``) from an empty
  file (restore ``""``).
- ``demo-bad`` had no ``HOST_DEST`` pre-run (``FileContents`` returned ``None``).
  It writes ``HOST_DEST`` and then raises ``RuntimeError`` on its ``exit 9``
  probe, so ``outputs`` never records it. Undo uses ``preexisting`` (not
  ``outputs``) plus ``attempted`` and removes the leftover file, returning
  ``demo-bad`` to its exact pre-run absence.

Undo itself runs per host under ``asyncio.gather(..., return_exceptions=True)``
like the apply and relay passes, so a failure on one host never blocks cleanup
of the others. After restoring, ``undo`` yields ``files.FileContents`` fact
barriers — which close the undo write wave and read back only after the restore
operations finish — and raises ``RuntimeError`` on any mismatch with the
snapshot. ``main()`` prints the captured ``FileContents`` read-back values
after ``finally`` and asserts that isolation and byte-for-byte restore both
held. ``capture_host`` / ``latest_hosts`` thread each host's committed
``image_id`` from pass to pass, including ``demo-bad``'s failed pass.

Only ``files.install`` and ``files.file`` operations run (under ``/tmp``, no
elevation); ``fact`` reads ``server.LinuxName`` and ``files.FileContents``
(snapshot and post-restore read-back); ``act(Shell)`` runs only ``demo-bad``'s
``exit 9`` failure probe. ``FileContents`` decodes UTF-8 text, so byte-for-byte
restore applies to UTF-8 text files; non-UTF-8 binary payloads would instead be
read back raw (e.g. ``files.get`` into ``io.BytesIO``) and installed via the
``bytes`` branch of ``files.install``. Mode/owner restoration on write is not
captured by ``FileContents`` alone (the restore installs ``mode="0644"``).

Run it with::

    uv run python develop/canonical_10.py

The ``wave`` and ``wave_1`` factories are also loadable via ``reemote local``
(for example ``uv run reemote local inventory.json develop/canonical_10.py wave_1 -D fail_after_write=False``).
"""

import asyncio
import copy
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote import Shell, changed_hosts, format_waves, resolve_vars, run_waves
from reemote.core import op
from reemote.hosts import Host
from reemote.modules import files, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, checkpoint, fact, scoped

INVENTORY = [
    {
        "host": "demo-ok",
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
    {
        "host": "demo-bad",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
        "roles": {
            "wave_1": {"fail_after_write": True},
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

# Baseline pre-existing content for demo-ok on a pristine alpine:3.20 image.
# The host record deliberately has NO trailing newline so byte-for-byte
# restore is visibly stronger than "same lines of text". demo-bad is omitted
# so its paths snapshot as None (absent pre-run) and undo must remove them.
SEED_PREEXISTING: dict[str, dict[str, str]] = {
    "demo-ok": {
        HOST_DEST: (
            "PRE-EXISTING demo-ok host record\n"
            "line two preserved without trailing newline"
        ),
        RELAY_DEST: "PRE-EXISTING relay marker on demo-ok\nsecond line\n",
    },
}


class Wave1Vars(BaseModel):
    """Static inputs of ``wave_1``, bound under ``roles["wave_1"]``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    present: bool = True
    fail_after_write: bool = False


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
    """Role 1: install host record, optionally fail mid-role, return outputs."""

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
            if hv.fail_after_write:
                # Non-zero Shell exit is data (not an exception); turning it
                # into a RuntimeError here fails THIS host's generator before
                # wave_1 can reach its checkpoint or return Wave1Outputs.
                probe = yield act(
                    Shell,
                    name="Inject mid-role failure",
                    command="exit 9",
                )
                if probe["exit_status"] != 0:
                    raise RuntimeError(
                        f"{host.name}: injected failure after writing "
                        f"{HOST_DEST} (exit_status={probe['exit_status']})"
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


def snapshot_deploy(
    preexisting: dict[str, dict[str, str | None]],
    seeds: Mapping[str, Mapping[str, str]] = SEED_PREEXISTING,
) -> Deploy:
    """Pre-apply deploy: seed any baseline fixtures, then capture FileContents.

    ``preexisting`` is populated per host before any apply pass runs. On a real
    host that already owns the files you omit ``seeds`` — the two
    ``files.FileContents`` facts then read whatever was already on disk.
    """

    def snapshot(host: Host) -> Generator[StageItem, Any]:
        host_seeds = seeds.get(host.name, {})
        for dest in (HOST_DEST, RELAY_DEST):
            if dest in host_seeds:
                yield op(
                    files.install,
                    name=f"Seed pre-existing file {dest}",
                    content=host_seeds[dest],
                    dest=dest,
                    mode="0644",
                )
        # Fact barriers close the wave containing the seed installs above and
        # run only after those installs have been applied (or immediately when
        # seeds was empty). None = absent, "" = existing empty file.
        pre_host = yield fact(
            files.FileContents, name="Snapshot host record", path=HOST_DEST
        )
        pre_relay = yield fact(
            files.FileContents, name="Snapshot relay marker", path=RELAY_DEST
        )
        preexisting[host.name] = {HOST_DEST: pre_host, RELAY_DEST: pre_relay}

    return snapshot


def undo_changes(
    outputs: Mapping[str, Wave1Outputs],
    attempted: set[str],
    preexisting: Mapping[str, Mapping[str, str | None]],
    restored: dict[str, dict[str, str | None]],
) -> Deploy:
    """Undo role: restore pre-existing bytes or remove what the run created.

    ``preexisting`` is the pre-captured ``FileContents`` snapshot; ``outputs``
    and ``attempted`` are kept so the log can distinguish ``completed`` from
    ``partial-failure`` hosts (cleanup policy depends on ``preexisting`` +
    ``attempted``, not on whether ``wave_1`` managed to return).
    """
    completed = frozenset(outputs)
    partial = frozenset(attempted) - completed
    # Snapshot the mappings at factory-build time (inside finally) so later
    # mutation of the closure dicts cannot change what undo restores.
    saved = {name: dict(snap) for name, snap in preexisting.items()}

    def undo(host: Host) -> Generator[StageItem, Any]:
        if host.name not in attempted:
            return
        if host.name not in saved:
            raise RuntimeError(
                f"{host.name}: no pre-captured FileContents snapshot; "
                "refusing to guess pre-run state"
            )
        snap = saved[host.name]
        kind = "partial-failure" if host.name in partial else "completed"
        print(f"[undo {host.name}] restoring {kind} host state from snapshot")

        for label, dest in (("relay marker", RELAY_DEST), ("host record", HOST_DEST)):
            original = snap[dest]
            if original is None:
                # Path did not exist before the run: remove whatever this run
                # may have created. Idempotent (no-op if still absent).
                yield op(
                    files.file,
                    name=f"Remove run-added {label}",
                    path=dest,
                    present=False,
                )
            else:
                # Path existed (even if empty string ""): install the exact
                # captured text. files.install compares via FileContents and
                # is a no-op when the current bytes already match.
                yield op(
                    files.install,
                    name=f"Restore pre-existing {label}",
                    content=original,
                    dest=dest,
                    mode="0644",
                )

        # Fact barriers close the undo write wave above, so these read back
        # AFTER the restores/removals have been applied on the host.
        post_relay = yield fact(
            files.FileContents, name="Read back relay marker after undo", path=RELAY_DEST
        )
        post_host = yield fact(
            files.FileContents, name="Read back host record after undo", path=HOST_DEST
        )
        restored[host.name] = {HOST_DEST: post_host, RELAY_DEST: post_relay}
        for dest, actual in ((HOST_DEST, post_host), (RELAY_DEST, post_relay)):
            if actual != snap[dest]:
                raise RuntimeError(
                    f"{host.name}: byte-for-byte restore failed at {dest}: "
                    f"expected {snap[dest]!r}, read back {actual!r}"
                )
        print(f"[undo {host.name}] FileContents read-back matches snapshot exactly")

    return undo


def wave(v: VarsSet[WaveVars]) -> Deploy:
    """CLI wave entry: compose wave_1 and wave_2 in one run_waves pass."""
    w1v = VarsSet(
        "wave_1",
        MappingProxyType(
            {
                name: Wave1Vars(present=vw.present, fail_after_write=False)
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

    return deploy


def one_host_inventory(
    host_name: str,
    latest_hosts: Mapping[str, Host],
    base_inventory: Sequence[dict[str, Any]] = INVENTORY,
) -> list[dict[str, Any]]:
    """One-entry inventory for ``host_name`` threaded to its latest image_id."""
    base = next(e for e in base_inventory if e["host"] == host_name)
    inv = copy.deepcopy([base])
    h = latest_hosts.get(host_name)
    image_id = getattr(h, "image_id", None) if h is not None else None
    if image_id:
        inv[0]["connection"]["identifier"] = image_id
    return inv


async def run_per_host(
    host_names: Sequence[str],
    deploy: Deploy,
    latest_hosts: dict[str, Host],
    *,
    dry: bool = False,
) -> dict[str, Any]:
    """Run one independent run_waves task per host concurrently.

    Uses a per-call host_factory that writes into the shared ``latest_hosts``
    map (keyed by host name, so concurrent tasks never overwrite each other).
    Returns ``{host_name: (report, hosts) | BaseException}``.
    """
    def capture_host(entry: dict[str, Any]) -> Host:
        h = Host.from_inventory(entry)
        latest_hosts[entry["host"]] = h
        return h

    outcomes = await asyncio.gather(
        *(
            run_waves(
                one_host_inventory(name, latest_hosts),
                deploy,
                dry=dry,
                host_factory=capture_host,
            )
            for name in host_names
        ),
        return_exceptions=True,
    )
    return dict(zip(host_names, outcomes))


def error_summary(exc: BaseException) -> str:
    """First line of an exception's text (aggregate messages can be multi-line)."""
    return f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else exc!r}"


async def main():
    w1v = resolve_vars(Wave1Vars, "wave_1", INVENTORY)
    w2v = resolve_vars(Wave2Vars, "wave_2", INVENTORY)
    all_names = [e["host"] for e in INVENTORY]

    # 1. Dry preview across both hosts concurrently: per-host dicts stay empty.
    preview_captured: dict[str, Wave1Outputs] = {}

    def dry_pass(host: Host) -> Generator[StageItem, Any]:
        preview_captured[host.name] = yield from scoped(
            "wave_1", wave_1(w1v)
        )(host)

    dry_results = await run_per_host(all_names, dry_pass, {}, dry=True)
    print("== Dry preview (per-host run_waves, wave 0) ==")
    for name in all_names:
        res = dry_results[name]
        if isinstance(res, BaseException):
            print(f"{name}: DRY FAILED {error_summary(res)}")
        else:
            print(f"{name}:\n{format_waves(res[0])}")
    print(f"preview_captured after dry run: {preview_captured!r}")

    # 2. Pre-capture FileContents snapshots for every host BEFORE apply starts.
    preexisting: dict[str, dict[str, str | None]] = {}
    latest_hosts: dict[str, Host] = {}
    snap_results = await run_per_host(
        all_names, snapshot_deploy(preexisting), latest_hosts
    )
    print("\n== Pre-apply snapshot pass (seed baseline + FileContents) ==")
    snap_failures: dict[str, str] = {}
    for name in all_names:
        res = snap_results[name]
        if isinstance(res, BaseException):
            snap_failures[name] = error_summary(res)
            print(f"{name}: SNAPSHOT FAILED: {snap_failures[name]}")
        else:
            print(f"{name}:\n{format_waves(res[0])}")
    if snap_failures:
        raise RuntimeError(
            f"refusing to apply on hosts whose pre-state failed to snapshot: "
            f"{snap_failures}"
        )
    print("\n== Pre-captured FileContents snapshots ==")
    for name in all_names:
        snap = preexisting[name]
        print(f"  {name}: host={snap[HOST_DEST]!r} relay={snap[RELAY_DEST]!r}")

    # 3-5. Apply, relay and finally undo, all per host and failure-isolated.
    attempted: set[str] = set()
    outputs: dict[str, Wave1Outputs] = {}
    restored: dict[str, dict[str, str | None]] = {}

    def first_pass(host: Host) -> Generator[StageItem, Any]:
        attempted.add(host.name)
        out = yield from scoped("wave_1", wave_1(w1v))(host)
        outputs[host.name] = out

    undo_ok: dict[str, bool] = {}
    try:
        print("\n== Apply pass 1 (concurrent per-host run_waves) ==")
        apply_results = await run_per_host(all_names, first_pass, latest_hosts)
        failures: dict[str, str] = {}
        for name in all_names:
            res = apply_results[name]
            if isinstance(res, BaseException):
                failures[name] = error_summary(res)
                print(f"{name}: FAILED (isolated): {failures[name]}")
            else:
                print(f"{name}: OK\n{format_waves(res[0])}")

        print("\n== Closure dicts after pass 1 ==")
        print(f"attempted hosts: {sorted(attempted)}")
        print(f"outputs keys (completed wave_1 only): {sorted(outputs)}")
        for name in sorted(outputs):
            print(f"  {name}: notified={sorted(outputs[name].notified)}")

        notified_union = frozenset().union(
            *(out.notified for out in outputs.values())
        )
        relay_hosts = sorted(notified_union)
        print(f"\n== Pass 2 relay on notified hosts only: {relay_hosts} ==")
        if relay_hosts:
            def second_pass(host: Host) -> Generator[StageItem, Any]:
                yield from scoped(
                    "wave_2", wave_2(w2v, notified_union)
                )(host)

            relay_results = await run_per_host(
                relay_hosts, second_pass, latest_hosts
            )
            for name, res in relay_results.items():
                if isinstance(res, BaseException):
                    print(f"{name}: RELAY FAILED {error_summary(res)}")
                else:
                    print(f"{name}:\n{format_waves(res[0])}")
    finally:
        print("\n== Finally per-host undo pass (restore pre-existing contents) ==")
        undo_deploy = undo_changes(outputs, attempted, preexisting, restored)
        undo_results = await run_per_host(
            sorted(attempted), undo_deploy, latest_hosts
        )
        for name in sorted(attempted):
            res = undo_results[name]
            if isinstance(res, BaseException):
                undo_ok[name] = False
                print(f"{name}: UNDO FAILED (isolated): {error_summary(res)}")
            else:
                undo_ok[name] = True
                print(f"{name}: undo OK\n{format_waves(res[0])}")

    # Post-finally summary: verify isolation AND byte-for-byte restoration.
    print("\n== Isolation and restore summary ==")
    assert "demo-bad" in failures, "expected demo-bad to fail its wave_1 pass"
    assert "demo-ok" not in failures and "demo-ok" in outputs, (
        "demo-ok must still succeed and return outputs despite demo-bad failing"
    )
    assert all(undo_ok.values()), f"every host's undo must succeed: {undo_ok}"
    for name in sorted(attempted):
        for dest in (HOST_DEST, RELAY_DEST):
            assert restored[name][dest] == preexisting[name][dest], (
                f"{name} {dest} not restored: {restored[name][dest]!r} "
                f"!= {preexisting[name][dest]!r}"
            )
    print(f"demo-bad failed in isolation: {failures['demo-bad']}")
    print(f"demo-ok completed and relayed; outputs keys: {sorted(outputs)}")
    print(f"undo succeeded on all attempted hosts: {sorted(undo_ok)}")
    print("post-undo FileContents read-back equals pre-apply snapshot on every host:")
    for name in sorted(attempted):
        print(
            f"  {name}: host={restored[name][HOST_DEST]!r} "
            f"relay={restored[name][RELAY_DEST]!r}"
        )


if __name__ == "__main__":
    asyncio.run(main())
