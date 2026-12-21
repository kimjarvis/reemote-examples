import asyncio

from reemote import files, format_waves, op, run_waves

INVENTORY = [
    {
        "host": "demo0",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
    {
        "host": "demo1",
        "family": "Alpine",
        "connection": {
            "connector": "docker",
            "identifier": "alpine:3.20",
            "docker_cmd": "podman",
        },
    },
]


def wave():
    def deploy(host):
        yield op(
            files.install,
            name="Write a greeting",
            content="Hello from reemote!\n",
            dest="/tmp/reemote-hello.txt",
            mode="0644",
        )
        yield op(
            files.install,
            name="Record the host name",
            content=f"written on {host.name}\n",
            dest="/tmp/reemote-host.txt",
            mode="0644",
        )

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
