# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for the local wave ``proxmox/provision_all.py``."""

import ast
import importlib
import importlib.util
import inspect
import json
import pathlib
import subprocess
import sys

import pytest
import reemote
from pydantic import ValidationError
from reemote import RoleVarsError, resolve_vars, run_waves
from reemote.hosts import Host

EXAMPLES_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = EXAMPLES_ROOT / "proxmox" / "provision_all.py"
LIBRARY_ROOT = pathlib.Path(reemote.__file__).resolve().parents[2]
PROVISION_ROOT = LIBRARY_ROOT / "src" / "reemote" / "provision"
CLI_SRC = LIBRARY_ROOT.parent / "reemote-cli" / "src"
CLI_BIN = EXAMPLES_ROOT / ".venv" / "bin" / "reemote"

if str(CLI_SRC) not in sys.path:
    sys.path.insert(0, str(CLI_SRC))

_LOCAL_LOADER = importlib.import_module("reemote_cli.local")
_OVERRIDES = importlib.import_module("reemote_cli.overrides")
_WAVE_LOADER = importlib.import_module("reemote_cli.wave_loader")
make_local_wave_deploy = _LOCAL_LOADER.make_local_wave_deploy
decode_override_value = _OVERRIDES.decode_override_value
validate_wave_ast = _WAVE_LOADER.validate_wave_ast
WaveValidationError = _WAVE_LOADER.WaveValidationError


def _load_simulated_host() -> type:
    """Load ``SimulatedHost`` from the library checkout's test framework."""
    path = LIBRARY_ROOT / "tests" / "simulated_host.py"
    spec = importlib.util.spec_from_file_location("simulated_host", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["simulated_host"] = module
    spec.loader.exec_module(module)
    return module.SimulatedHost


SimulatedHost = _load_simulated_host()


def load_example():
    spec = importlib.util.spec_from_file_location(
        "provision_all_wave_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def host_entry(host: str, family: str = "Ubuntu", username: str = "admin") -> dict:
    return {
        "host": host,
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": username,
            "key_path": "~/.ssh/id_ed25519",
        },
    }


def three_family_inventory() -> list[dict]:
    return [
        host_entry("ubuntu1", "Ubuntu"),
        host_entry("redhat1", "RedHat"),
        host_entry("alpine1", "Alpine"),
    ]


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def resolve_wave_vars(module, inventory: list[dict], selection=()):
    return resolve_vars(
        module.ProvisionAllVars,
        "provision_all",
        inventory,
        overrides={"module": selection},
    )


def assert_no_mutations(hosts) -> None:
    for host in hosts:
        assert host.apt_packages == {}
        assert host.packages == {}
        assert host.apk_packages == {}
        assert host.services == {}
        assert host.enabled_services == set()
        assert host.remote_files == {}
        assert host.existing_files == set()
        assert host.openrc_runlevels == {}
        assert host.openrc_service_states == {}
        assert host.ran_shells == []


def test_wave_order_covers_every_provision_package_exactly_once():
    module = load_example()
    expected = {path.parent.name for path in PROVISION_ROOT.glob("*/provision.py")}
    assert len(module.WAVE_ORDER) == len(set(module.WAVE_ORDER))
    assert set(module.WAVE_ORDER) == expected
    assert expected <= set(module._provision_package().__all__)


def test_every_wave_model_resolves_with_default_present_true():
    module = load_example()
    inventory = three_family_inventory()
    host_names = {entry["host"] for entry in inventory}
    for name in module.WAVE_ORDER:
        model = module._wave_model(name)
        vars_set = resolve_vars(model, f"{name}.provision", inventory)
        assert set(vars_set.values) == host_names
        assert all(host_vars.present is True for host_vars in vars_set.values.values())


def test_wave_order_encodes_the_prerequisite_ordering():
    module = load_example()
    index = module.WAVE_ORDER.index
    assert index("files") == 0
    assert index("firewalld") < index("fail2ban")
    assert index("cargo") < index("rustup")
    assert index("podman") < index("quadlet")
    assert index("podman") < index("buildx")
    assert index("podman") < index("docker_compose_v2")
    assert index("uv") < index("ruff")
    assert module.WAVE_ORDER[-1] == "incus"
    prerequisites = {
        "files",
        "server",
        "firewalld",
        "fail2ban",
        "cargo",
        "rustup",
        "podman",
        "uv",
        "ruff",
        "incus",
    }
    middle = [name for name in module.WAVE_ORDER if name not in prerequisites]
    assert middle == sorted(middle)


def test_policy_overrides_match_the_design():
    module = load_example()
    assert module.POLICY_OVERRIDES == {
        "caddy": {"listen_port": 8085},
        "crowdsec": {"lapi_listen": "127.0.0.1:6060"},
    }


DESIGN_WAVE_FAMILIES = {
    ("Ubuntu", "RedHat", "Alpine"): {
        "buildx",
        "caddy",
        "cargo",
        "crontab",
        "docker_compose_v2",
        "fail2ban",
        "gem",
        "git",
        "go",
        "gpg",
        "hardware",
        "incus",
        "logrotate",
        "nftables",
        "pnpm",
        "podman",
        "postgresql",
        "ruff",
        "rustup",
        "server",
        "step_ca",
        "sysctl",
        "tailscale",
        "uv",
        "wireguard",
    },
    ("Ubuntu", "RedHat"): {
        "crowdsec",
        "flatpak",
        "fluent_bit",
        "iptables",
        "lxc",
        "lxd",
        "mysql",
        "npm",
        "pam_u2f",
        "pip",
        "quadlet",
        "sysctl_d",
        "systemd",
        "systemd_journald",
        "zfs",
    },
    ("Ubuntu", "Alpine"): {"files", "ufw"},
    ("Ubuntu",): {"apt", "netplan", "systemd_networkd"},
    ("Alpine",): {"apk", "openrc"},
    ("RedHat",): {"dnf", "firewalld", "selinux", "snap"},
}


def test_wave_families_match_the_design_table():
    module = load_example()
    expected_names = set()
    for families, names in DESIGN_WAVE_FAMILIES.items():
        expected_names.update(names)
        for name in names:
            assert module._wave_families(name) == families, name
    assert expected_names == set(module.WAVE_ORDER)
    assert all(module._wave_families(name) for name in module.WAVE_ORDER)


def test_select_waves_returns_requested_subset_in_dependency_order():
    module = load_example()
    assert module.select_waves() == module.WAVE_ORDER
    assert module.select_waves([]) == module.WAVE_ORDER
    assert module.select_waves(["uv", "files"]) == ("files", "uv")
    assert module.select_waves(["files", "files"]) == ("files",)


def test_select_waves_rejects_unknown_names():
    module = load_example()
    with pytest.raises(module.PreflightError) as excinfo:
        module.select_waves(["files", "bogus"])
    message = str(excinfo.value)
    assert "bogus" in message
    assert "valid names are:" in message


def test_module_is_a_local_wave_and_not_runnable_standalone():
    module = load_example()
    assert module.__all__ == ["ProvisionAllVars", "provision_all"]
    assert not hasattr(module, "main")
    assert not hasattr(module, "inventory_parser")

    tree = ast.parse(EXAMPLE_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.If):
            assert "__main__" not in ast.dump(node.test)

    completed = subprocess.run(
        [
            sys.executable,
            str(EXAMPLE_PATH),
            "-i",
            "inventory/ubuntu.json",
            "-D",
            "module=uv",
        ],
        cwd=EXAMPLES_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_validate_wave_ast_accepts_provision_all_entrypoint():
    tree = ast.parse(EXAMPLE_PATH.read_text(encoding="utf-8"))
    assert validate_wave_ast(tree, EXAMPLE_PATH, "provision_all") == "ProvisionAllVars"


def test_module_model_coerces_values_and_rejects_unknown_or_extra_fields():
    module = load_example()
    model = module.ProvisionAllVars
    assert model().module == ()
    assert model(module="uv").module == ("uv",)
    assert model(module="").module == ()
    assert model(module=["uv", "files"]).module == ("uv", "files")
    assert model(module=("files", "uv")).module == ("files", "uv")
    for bad in ({"module": "not_a_wave"}, {"module": ["uv", 123]}, {"present": False}):
        with pytest.raises(ValidationError):
            model(**bad)


def test_preflight_requires_a_login_username():
    module = load_example()
    inventory = [
        {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.0.2.10"}}
    ]
    with pytest.raises(module.PreflightError, match="web1"):
        module.preflight_inventory(inventory)


def test_preflight_accepts_connection_user_for_incus():
    module = load_example()
    inventory = [{"host": "web1", "family": "Ubuntu", "connection": {"user": "admin"}}]
    assert module.preflight_inventory(inventory) == []


def test_preflight_warns_for_root_login_on_ubuntu_and_redhat():
    module = load_example()
    inventory = [
        host_entry("u1", "Ubuntu", username="root"),
        host_entry("r1", "RedHat", username="root"),
        host_entry("a1", "Alpine", username="root"),
    ]
    warnings = module.preflight_inventory(inventory)
    assert len(warnings) == 2
    assert "u1" in warnings[0] and "SUDO_USER" in warnings[0]
    assert "r1" in warnings[1] and "SUDO_USER" in warnings[1]
    assert all("a1" not in warning for warning in warnings)


def test_preflight_one_way_accepts_default_resolution():
    module = load_example()
    inventory = three_family_inventory()
    resolved = {
        name: module._resolve_wave_vars(name, inventory) for name in module.WAVE_ORDER
    }
    assert module.preflight_one_way(resolved, module.WAVE_ORDER) is None


def test_preflight_one_way_checks_only_selected_waves_and_caps_the_listing():
    module = load_example()
    inventory = [host_entry(f"u{index}", "Ubuntu") for index in range(12)]
    for entry in inventory:
        entry["roles"] = {"apt.provision": {"present": False}}
    resolved = {
        name: module._resolve_wave_vars(name, inventory) for name in ("apt", "caddy")
    }

    assert module.preflight_one_way(resolved, ["caddy"]) is None

    with pytest.raises(module.PreflightError) as excinfo:
        module.preflight_one_way(resolved, ["apt"])
    message = str(excinfo.value)
    assert "module variable" in message
    assert "and 2 more" in message
    assert message.count("apt.provision on host") == 10


def test_provision_all_scopes_children_in_wave_order():
    module = load_example()
    entry = host_entry("ubuntu1", "Ubuntu")
    vars_set = resolve_wave_vars(module, [entry], selection=("uv", "files"))
    gen = module.provision_all(vars_set)(Host.from_inventory(entry))
    try:
        first = next(gen)
    finally:
        gen.close()
    assert first.scope[0] == "files.provision"


DISTROS = {
    "Ubuntu": {
        "name": "Ubuntu",
        "family": "Debian",
        "major": "24.04",
        "minor": "",
        "release_meta": {"ID": "ubuntu", "VERSION_CODENAME": "noble"},
    },
    "RedHat": {
        "name": "RedHat",
        "family": "RedHat",
        "major": "9",
        "minor": "",
        "release_meta": {"ID": "rhel"},
    },
    "Alpine": {
        "name": "Alpine",
        "family": "Alpine",
        "major": None,
        "minor": "",
        "release_meta": {"ID": "alpine"},
    },
}


def make_host(entry: dict) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.linux_distribution = dict(DISTROS[entry["family"]])
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    return host


@pytest.mark.asyncio
async def test_offline_three_family_dry_preview_orders_and_guards_every_wave():
    module = load_example()
    inventory = three_family_inventory()
    hosts = {entry["host"]: make_host(entry) for entry in inventory}

    report, _hosts = await run_waves(
        inventory,
        module.provision_all(resolve_wave_vars(module, inventory)),
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )

    index = {name: position for position, name in enumerate(module.WAVE_ORDER)}
    emitted = set()
    emitted_hosts: dict[str, set[str]] = {}
    by_host: dict[str, list[str]] = {name: [] for name in hosts}
    for record in report.records:
        assert record.scope, record
        label = record.scope[0]
        name = label.removesuffix(".provision")
        assert label == f"{name}.provision"
        assert name in index
        emitted.add(name)
        emitted_hosts.setdefault(name, set()).add(record.host)
        if not by_host[record.host] or by_host[record.host][-1] != name:
            by_host[record.host].append(name)

    assert emitted == set(module.WAVE_ORDER) - module.NOOP_WAVES
    for name in module.WAVE_ORDER:
        if name in module.NOOP_WAVES:
            continue
        expected_hosts = {
            entry["host"]
            for entry in inventory
            if entry["family"] in module._wave_families(name)
        }
        assert emitted_hosts.get(name, set()) == expected_hosts, name
    for host_name, sequence in by_host.items():
        assert sequence, host_name
        positions = [index[name] for name in sequence]
        assert positions == sorted(positions), (host_name, sequence)
    assert not any(record.truncated for record in report.records)

    caddy_records = [
        record
        for record in report.records
        if record.planned
        and record.scope[0] == "caddy.provision"
        and record.planned.request.name == "Write the Caddyfile"
    ]
    assert {record.host for record in caddy_records} == set(hosts)
    for record in caddy_records:
        content = record.planned.request.kwargs["content"]
        assert ":8085 {" in content
        assert ":80 {" not in content

    lapi_contents = [
        record.planned.request.kwargs["content"]
        for record in report.records
        if record.planned
        and record.scope[0] == "crowdsec.provision"
        and record.planned.request.name == "Write the CrowdSec LAPI drop-in"
    ]
    assert lapi_contents
    assert all("listen_uri: 127.0.0.1:6060" in content for content in lapi_contents)

    assert_no_mutations(hosts.values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_module", "expected_scopes"),
    [
        (
            "uv",
            {
                "ubuntu1": {"uv.provision"},
                "redhat1": {"uv.provision"},
                "alpine1": {"uv.provision"},
            },
        ),
        (
            "files,uv",
            {
                "ubuntu1": {"files.provision", "uv.provision"},
                "redhat1": {"uv.provision"},
                "alpine1": {"files.provision", "uv.provision"},
            },
        ),
    ],
)
async def test_local_loader_d_module_dry_preview_runs_selected_waves(
    raw_module, expected_scopes
):
    inventory = three_family_inventory()
    hosts = {entry["host"]: make_host(entry) for entry in inventory}
    deploy = await make_local_wave_deploy(
        EXAMPLE_PATH,
        "provision_all",
        inventory,
        {"module": decode_override_value(raw_module)},
    )
    assert inspect.isgeneratorfunction(deploy)

    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )

    scopes_by_host: dict[str, set[str]] = {name: set() for name in hosts}
    for record in report.records:
        assert record.scope
        scopes_by_host[record.host].add(record.scope[0])
    assert scopes_by_host == expected_scopes
    if raw_module == "files,uv":
        ubuntu_scopes = [
            record.scope[0] for record in report.records if record.host == "ubuntu1"
        ]
        assert ubuntu_scopes.index("files.provision") < ubuntu_scopes.index(
            "uv.provision"
        )
    assert_no_mutations(hosts.values())


@pytest.mark.asyncio
async def test_local_loader_reads_module_from_inventory_roles():
    inventory = three_family_inventory()
    inventory[1]["roles"] = {"provision_all": {"module": ["uv"]}}
    hosts = {entry["host"]: make_host(entry) for entry in inventory}
    deploy = await make_local_wave_deploy(EXAMPLE_PATH, "provision_all", inventory, {})

    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )
    assert all(
        record.scope[0] == "uv.provision"
        for record in report.records
        if record.host == "redhat1"
    )
    assert any(
        record.scope[0] != "uv.provision"
        for record in report.records
        if record.host == "ubuntu1"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"module": decode_override_value("not_a_wave")}, "not_a_wave"),
        ({"present": False}, "present"),
        ({"module": 123}, "module"),
    ],
)
async def test_local_loader_rejects_bad_overrides_before_host_contact(
    tmp_path, overrides, fragment
):
    # Pointless network target proves rejection happens before any connection.
    inventory = [host_entry("u1", "Ubuntu")]
    with pytest.raises(WaveValidationError, match=fragment):
        await make_local_wave_deploy(
            EXAMPLE_PATH, "provision_all", inventory, overrides
        )


@pytest.mark.asyncio
async def test_present_false_on_selected_wave_fails_run_waves_without_requests():
    inventory = [host_entry("u1", "Ubuntu"), host_entry("u2", "Ubuntu")]
    inventory[1]["roles"] = {"apt.provision": {"present": False}}
    hosts = {entry["host"]: make_host(entry) for entry in inventory}
    deploy = await make_local_wave_deploy(
        EXAMPLE_PATH,
        "provision_all",
        inventory,
        {"module": decode_override_value("apt")},
    )

    with pytest.raises(ValueError, match="one-way provisioning forbids present=False"):
        await run_waves(
            inventory,
            deploy,
            host_factory=lambda entry: hosts[entry["host"]],
            dry=True,
            preview_barriers=True,
        )
    assert_no_mutations(hosts.values())


@pytest.mark.asyncio
async def test_present_false_on_unselected_wave_is_ignored_by_module_uv():
    inventory = [host_entry("u1", "Ubuntu")]
    inventory[0]["roles"] = {"apt.provision": {"present": False}}
    hosts = {entry["host"]: make_host(entry) for entry in inventory}
    deploy = await make_local_wave_deploy(
        EXAMPLE_PATH,
        "provision_all",
        inventory,
        {"module": decode_override_value("uv")},
    )

    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )
    assert report.records
    assert all(record.scope[0] == "uv.provision" for record in report.records)
    assert_no_mutations(hosts.values())


@pytest.mark.asyncio
async def test_unknown_child_role_key_fails_before_host_yields_any_request():
    inventory = [host_entry("u1", "Ubuntu")]
    inventory[0]["roles"] = {"caddy.provision": {"listen_prot": 8080}}
    host = make_host(inventory[0])
    deploy = await make_local_wave_deploy(
        EXAMPLE_PATH,
        "provision_all",
        inventory,
        {"module": decode_override_value("uv")},
    )

    gen = deploy(host)
    try:
        with pytest.raises(RoleVarsError, match="listen_prot"):
            next(gen)
    finally:
        gen.close()
    assert_no_mutations([host])


@pytest.mark.asyncio
async def test_root_login_preflight_warning_is_emitted_on_stderr(capsys):
    inventory = [host_entry("u1", "Ubuntu", username="root")]
    deploy = await make_local_wave_deploy(EXAMPLE_PATH, "provision_all", inventory, {})
    gen = deploy(make_host(inventory[0]))
    try:
        next(gen)
    finally:
        gen.close()
    err = capsys.readouterr().err
    assert "WARNING:" in err and "SUDO_USER" in err and "'u1'" in err


@pytest.mark.skipif(not CLI_BIN.is_file(), reason="reemote-examples .venv CLI missing")
def test_reemote_local_cli_maps_bad_module_to_clean_error(tmp_path):
    path = write_inventory(tmp_path, [host_entry("u1")])
    completed = subprocess.run(
        [
            str(CLI_BIN),
            "local",
            str(path),
            str(EXAMPLE_PATH),
            "provision_all",
            "-D",
            "module=not_a_wave",
            "--dry",
        ],
        cwd=EXAMPLES_ROOT,
        input="",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 1
    assert "ERROR:" in completed.stderr
    assert "not_a_wave" in completed.stderr
    assert "Traceback" not in completed.stderr
