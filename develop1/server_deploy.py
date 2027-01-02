import asyncio
from collections.abc import AsyncGenerator, Generator

from reemote import (
    Command,
    Host,
    OpContext,
    OperationRequest,
    StringCommand,
    apk,
    files,
    format_log,
    format_plan,
    op,
    run,
    server,
)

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
    "demo0": "Hello from demo0! This page was deployed by reemote.",
    "demo1": "Hello from demo1! Another custom message from reemote.",
}


async def start_http_server(
    ctx: OpContext, port: int = 80
) -> AsyncGenerator[Command]:
    """Restart busybox httpd serving /srv/www (it self-daemonizes)."""
    ctx.changed = True
    ctx.reason = "HTTP server restart requested"
    yield StringCommand(
        command=f"pkill -x httpd 2>/dev/null || true; httpd -p {port} -h /srv/www"
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    message = MESSAGES.get(host.name, f"Hello from {host.name}!")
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
    yield op(
        start_http_server,
        name="Start HTTP server on port 80",
        port=80,
    )
    yield op(
        server.wait,
        name="Wait for HTTP server port",
        port=80,
        timeout=15,
    )


async def main():
    plans, report, _ = await run(INVENTORY, deploy, dry=True)
    print("== Dry run ==")
    print(format_plan(plans))
    assert report is None

    if input("\nContinue with apply? [y/N] ").strip().lower() not in ("y", "yes"):
        return

    _, report, _ = await run(INVENTORY, deploy)
    print("\n== Applied ==")
    assert report is not None
    print(format_log(report))


asyncio.run(main())
