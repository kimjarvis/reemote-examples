import asyncio
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict
from reemote import (
    Deploy,
    Host,
    Shell,
    StageItem,
    VarsSet,
    act,
    apk,
    files,
    format_waves,
    op,
    resolve_vars,
    run_waves,
    server,
)

__all__ = ["WaveVars", "wave"]

INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "demo0",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "demo1",
            "docker_cmd": "podman",
        },
    },
]

MESSAGES = {
    "demo0": "from demo0! This page was deployed by reemote.",
    "demo1": "from demo1! Another custom message from reemote.",
}


class WaveVars(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    greeting: str = "Hello"


def wave(v: VarsSet[WaveVars]) -> Deploy:
    def deploy(host: Host) -> Generator[StageItem, Any]:
        wv = v.for_host(host)
        message = f"{wv.greeting} {MESSAGES.get(host.name, f'from {host.name}!')}"
        page = f"<!doctype html><html><body><h1>{message}</h1></body></html>\n"

        yield op(
            apk.packages,
            name="Install busybox-extras for httpd",
            packages=("busybox-extras",),
            no_cache=True,
        )
        yield op(
            files.directory,
            name="Create web root",
            path="/srv/www",
            mode="0755",
        )
        yield op(
            files.install,
            name="Write custom index page",
            content=page,
            dest="/srv/www/index.html",
            mode="0644",
        )

        result = yield act(
            Shell,
            name="Start HTTP server on port 80",
            command="pkill -x httpd 2>/dev/null || true; httpd -p 80 -h /srv/www",
        )
        if result["exit_status"] != 0:
            raise RuntimeError(
                f"{host.name}: starting httpd failed ({result['exit_status']}): "
                f"{result['stderr']}"
            )

        yield op(
            server.wait,
            name="Wait for HTTP server port",
            port=80,
            timeout=15,
        )

    return deploy


async def main():
    v = resolve_vars(WaveVars, "wave", INVENTORY)
    deploy = wave(v)
    report, _ = await run_waves(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_waves(report))

    if input("\nContinue with apply? [y/N] ").strip().lower() not in ("y", "yes"):
        return

    report, _ = await run_waves(INVENTORY, deploy)
    print("\n== Applied ==")
    print(format_waves(report))


if __name__ == "__main__":
    asyncio.run(main())
