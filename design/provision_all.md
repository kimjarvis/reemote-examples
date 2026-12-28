# Design note: provision-all — one aggregate provisioning script

| | |
|---|---|
| **Status** | Proposal — conflict analysis across the 51 waves in `src/reemote/provision/`; no code changed. |
| **Scope** | One-way provisioning of every `reemote.provision.<module>` wave over one mixed-family inventory, so the hosts are ready for test scripts that use any provisioned software, and the conflicts between waves plus how to resolve them. |
| **Driver** | The 51 waves in `src/reemote/provision/<module>/provision.py`, their `examples/waves/<module>/provision.py` CLIs, `reemote.rolevars.resolve_vars` and `reemote.run_waves`. |
| **Preview** | The aggregate script's `--check` runs `run_waves(..., dry=True, preview_barriers=True)`; no mutations, facts only. |
| **Non-goal** | Deprovisioning. Provisioning is one-way (`present=True` only): every `present=False` branch, teardown ordering, marker ownership and "which wave removes the shared package" question is out of scope. Also out of scope: changing operation contracts or module behaviour, and test-script edits beyond the Caddy and server scripts required by C1 and the all-services-running policy (§6 items 7–8). |

---

## 1. Decision

Write one aggregate script (`examples/waves/provision_all.py`) that calls all 51
provision waves against one inventory through a single `run_waves` call, in a
fixed dependency order, leaving the inventory ready for any test script under
`examples/modules/<module>/`, `examples/articles/<topic>/` and
`examples/roles/`.

The provisioning contract is **one-way**. The aggregate never passes
`present=False`; the waves' deprovision branches and ownership markers remain
untouched. That removes a whole class of conflicts (who owns the shared
`epel-release`, `snapd`, `curl`, `nftables`, `docker-*`, `podman` or `rustup`
package and may remove it) from consideration. Only conflicts that manifest
**while provisioning** or that leave a host **unusable for a test script** need
resolution.

A second policy is **all services running**: the aggregate leaves every daemon
it installs running and enabled (systemd on Ubuntu and RedHat, OpenRC on
Alpine), so test scripts consume provisioned services instead of starting
them. Conflicts are therefore resolved by giving daemons distinct listen
addresses (C1, C2) or a preferred provider (C8), never by leaving units
stopped. The Ubuntu demo images ship no `/usr/sbin/policy-rc.d` (checked on
ubuntu22, ubuntu24 and ubuntu26 on 2026-12-28), so package post-install hooks
do start their units; provisioning cannot assume an install leaves a daemon
stopped.

All 51 waves are already safe to apply to one inventory: each guards its
supported families at the top of `deploy` before `v.for_host(host)` and before
any `yield` (§2.1), their `present` variables default to `True` with no
inventory `roles` block needed (§2.2), and they are provisioning-idempotent in
the forward direction. What stands between "call all 51 waves" and "any test
script works" is a small, enumerable set of conflicts:

| Id | Conflict | Waves involved | Resolution | Wave change? |
|---|---|---|---|---|
| C1 | TCP :80 claimed twice | `caddy` vs `server` (nginx/httpd) | give Caddy an alternate listen port (`:8085`); both daemons run at rest, Caddy on `:8085` and nginx/httpd on `:80` | yes (`caddy` `listen_port` + start on all families; `server` starts its unit) |
| C2 | TCP 127.0.0.1:8080 held by CrowdSec LAPI | `crowdsec` vs test scripts binding 8080 | move the LAPI listen address to `127.0.0.1:6060`; the service stays running | yes (`crowdsec` listen var) |
| C3 | three container daemons/bridges | `lxc`, `lxd`, `incus` | all three coexist; keep `incus.reboot_if_needed` off; note bare `lxc` resolves to LXD's wrapper | no |
| C4 | firewall rule-layer ownership | `firewalld`, `fail2ban`, `ufw`, `nftables`, `iptables` | order `firewalld` before `fail2ban`; document per-family rule owner | no |
| C5 | two `uv` carriers | `uv`, `ruff` | order `uv` before `ruff`; make `ruff` reuse an existing `uv` | yes (`ruff` carrier skip) |
| C6 | two Rust providers | `cargo`, `rustup` | order `cargo` before `rustup`; curl installed first; add default-toolchain step to `rustup` | yes (`rustup` default) |
| C7 | Docker stack provisioned twice | `buildx`, `docker_compose_v2` | compatible (same repo id, same packages) — keep both | no |
| C8 | duplicate Docker CE repo ids | `podman` vs `buildx`/`docker_compose_v2` | prefer podman: podman's repo definition is the single shared id, podman ordered first; both runtimes keep running | yes (shared repo id) |
| C9 | shared package/repo installs | `epel-release`, `curl`, `snapd`, `nftables`, docker/podman/rustup packages | idempotent — no conflict | no |

---

## 2. Preconditions: guards, variables and inventory contract

### 2.1 The family guard

Every wave has the same guard shape at the top of its per-host generator, before
any host contact:

```python
def deploy(host: Host) -> Generator[StageItem, Any]:
    family = host.family
    if family not in SUPPORTED_FAMILIES:
        return
    hv = v.for_host(host)          # not reached on an unsupported host
    ...
```

All 51 waves comply. Two waves add a second early return inside their
supported set:

- `snap`: `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`,
  `PROVISIONED_FAMILIES = ("RedHat",)` — Ubuntu returns without contacting the
  host because its base image already owns `snapd`.
- `files`: `PROVISIONED_FAMILIES = ("Ubuntu", "Alpine")` — RedHat returns
  because `rpm` requires `curl`, which is therefore always present.

Family coverage:

| Supported families | Waves |
|---|---|
| Ubuntu, RedHat, Alpine | `buildx`, `caddy`, `cargo`, `crontab`, `docker_compose_v2`, `fail2ban`, `files` (Ubuntu/Alpine only), `gem`, `git`, `go`, `gpg`, `hardware`, `incus`, `logrotate`, `nftables`, `pnpm`, `podman`, `postgresql`, `ruff`, `rustup`, `server`, `step_ca`, `sysctl`, `tailscale`, `uv`, `wireguard` |
| Ubuntu, RedHat | `crowdsec`, `flatpak`, `fluent_bit`, `iptables`, `lxc`, `lxd`, `mysql`, `npm`, `pam_u2f`, `pip`, `quadlet`, `snap` (RedHat only), `sysctl_d`, `systemd`, `systemd_journald`, `zfs` |
| Ubuntu, Alpine | `ufw` |
| Ubuntu only | `apt`, `netplan`, `systemd_networkd` |
| Alpine only | `apk`, `openrc` |
| RedHat only | `dnf`, `firewalld`, `selinux` |

No-op waves that contact nothing (`apk`, `dnf`, `openrc`, `sysctl`, `sysctl_d`,
`systemd`, `systemd_journald`, `systemd_networkd`) can still be listed; they
yield nothing and are skipped by the wave loop.

### 2.2 Variables

Every wave's model is a frozen pydantic model with `extra="forbid"` and a
single `present: bool = True` field, bound under the inventory's
`roles["<module>.provision"]` mapping. Three waves add defaults:

- `hardware.provision.remove_base_tools` (bool, default off)
- `netplan.provision.remove_base_package` (bool, default off)
- `incus.provision.reboot_if_needed` (bool, default `False`)

`resolve_vars(Model, "<module>.provision", inventory)` resolves one value per
inventory entry with precedence **model defaults < `roles[role]` mapping <
`overrides`**, and an omitted role mapping resolves to the defaults. That has
two consequences for the aggregate:

1. Resolving every wave with no overrides **enables everything** on every
   host whose family supports it — no `roles` block is required in the
   inventory.
2. An operator can tune the non-`present` role variables per host through
   `roles["<module>.provision"]` (for example `incus.provision.reboot_if_needed`);
   `present: false` is **not** a per-host skip — in these waves it selects the
   deprovision (removal) branch, which is out of scope for one-way provisioning
   (§1). The aggregate's preflight therefore rejects any resolved `present=False`
   on the selected waves before any host is contacted; omit whole waves with
   `--only` instead. A misspelled role key raises `RoleVarsError` and a bad value
   raises pydantic's `ValidationError`, likewise **before any host is
   contacted**, since resolution is controller-side.

`overrides` apply uniformly to every host. The aggregate uses them only as a
**global policy switch** (the Caddy alternate listen port and the CrowdSec LAPI
listen address, §3.2, §3.3 and §6), never for per-host decisions.

### 2.3 Inventory requirements

- Each entry has a `family` of `Ubuntu`, `RedHat` or `Alpine` (the host
  schema's `Literal`); there is no group field.
- Elevation: waves choose `sudo` on Ubuntu/RedHat and passwordless `doas` on
  Alpine internally; the inventory's `privilege` section must have both
  configured (as for any existing provisioner).
- `incus`: the wave's `_login_user` reads `connection.username` (or
  `connection.user`) from the inventory entry and raises `ValueError` when
  absent, because it grants that user the admin socket's group. The aggregate
  should preflight this (every entry needs a connection username) and fail
  with a clear controller-side message rather than mid-run.
- `lxd`: the RedHat/Ubuntu group grant runs `usermod -aG lxd "$SUDO_USER"`
  under `sudo`, so the privileged path must set `SUDO_USER` (i.e. a normal
  login user escalating with `sudo`, not an already-root connection).
- `zfs` and `lxc` capability probes: a RedHat host whose kernel lacks the
  needed modules is skipped (return before install), not an error.

---

## 3. Conflict catalogue and resolutions

### 3.1 Ports, sockets and network resources after provisioning

| Resource | Producer wave | Provisioned state | Families | Test scripts that expect it |
|---|---|---|---|---|
| TCP 8085 | `caddy` | packages installed; the packaged `:80` Caddyfile is rewritten to `:8085` (§3.2); unit running and enabled on every family (systemd Ubuntu/RedHat, OpenRC Alpine) | all | no test binds 8085; the Caddy test scripts are fixed to use free test ports (`:8083`/`:8084`/`:8444`, §6 item 7), never `:80`/`:443`, and to restore the provisioned `:8085` Caddyfile and running/enabled state |
| TCP 80 | `server` (nginx on Ubuntu/Alpine, httpd on RedHat) | packages installed; unit running and enabled on every family; listens on `:80`; `:443` is not provisioned | all | `examples/modules/server/wait_for_httpd.py`, `server_wait_host.py`, `server_wait_url.py` and `server_op_wait.py` poll the already-running server and no longer start or stop the unit (§6 item 8); `server_wait_url.py` writes and removes `/var/www/html/reemote-ready.txt`; `examples/roles/apache.py` (`listen_port` 80, `listen_port_ssl` 443, 8080 detour), `examples/roles/nginx.py` |
| TCP 127.0.0.1:6060 | `crowdsec` (LAPI) | installed; service running and enabled; LAPI moved off 8080 (§3.3) | Ubuntu, RedHat | test scripts expect `127.0.0.1:8080` to be free and bind it: `examples/articles/caddy/reverse_proxy.py` (backend Python `HTTPServer(("127.0.0.1", 8080))`), `examples/modules/caddy/caddy_config.py` (`:8080`), `examples/roles/apache.py` (8080 detour), `roles/haproxy.py`, `roles/composing_roles.py`, `roles/firewall.py`, `roles/php_*.py` |
| TCP 3306 | `mysql` | installed; unit started/enabled (Ubuntu `mysql`, RedHat `mysqld`) | Ubuntu, RedHat | mysql examples connect; no other test binds 3306 |
| TCP 5432 | `postgresql` | installed; unit/init script started | all | postgresql examples connect; distinct from 3306 |
| UDP 41641 | `tailscale` (`tailscaled` / OpenRC `tailscale`) | installed and started/enabled | all | no provisioned collision; `wireguard` installs tools only (the wg-quick example's 51820 is test-owned) |
| unix sockets | docker (`/var/run/docker.sock`) from `buildx`/`docker_compose_v2`; podman (`/run/podman/podman.sock`, Alpine rootful `podman`) from `podman`/`quadlet`; snapd (`/run/snapd.socket`); lxd (`/var/snap/lxd/common/lxd/unix.socket`); incus (`/run/incus/unix.socket` or `/var/lib/incus/unix.socket`); mysql (`/var/run/mysqld/mysqld.sock`); postgresql (`/var/run/postgresql/.s.PGSQL.5432`) | as started by each wave | — | no two waves share a socket path |
| bridges | `lxc` (`lxcbr0` + dnsmasq, Debian default 10.0.3.0/24), `lxd` (`lxdbr0`, auto-picked free private subnet + dnsmasq), `incus` (`incusbr0`, auto-picked, or dir-only fallback when no bridge), Docker on Ubuntu/RedHat (`docker0`, 172.17.0.0/16; Alpine daemon.json disables bridge and iptables) | as above | — | see §3.4 |
| services with no port | `firewalld`, `fail2ban`, `crontab` (cron/crond), `containerd`, `snapd` | started/enabled | — | see §3.5 |

Two kinds of port conflict matter here:

- **Provisioning-time**: two daemons both started during provisioning fight
  for one port. The Ubuntu demo images have no `policy-rc.d` hook to suppress
  service starts, so apt's post-install hooks start both `nginx` and `caddy`
  on `:80`; the explicit start steps and alt-port Caddyfile then make the
  outcome deterministic. Under the all-services-running policy the fix is to
  give each daemon its own port (Caddy `:8085`, nginx/httpd `:80`), never to
  leave one stopped.
- **Readiness-time**: a daemon the aggregate leaves running holds a port a
  test script expects to bind for itself (`crowdsec` on 8080 against the
  role/caddy example corpus); fixed by moving that daemon's listen address
  (CrowdSec LAPI to `127.0.0.1:6060`).

Everything else on the port map is uniquely owned and needs no action.

### 3.2 C1 — Caddy vs the `server` web server on :80

**Conflict.** `caddy` and `server` both install a daemon that defaults to TCP
80 (and 443 for HTTPS): the packaged `/etc/caddy/Caddyfile` listens `:80`,
nginx/httpd listen 80. The Ubuntu demo images ship no `/usr/sbin/policy-rc.d`,
so apt post-install hooks really do start `caddy` and `nginx` on `:80`; with
both packages installed the second hook fails to bind. On RedHat the `caddy`
wave starts and enables Caddy, leaving `httpd` unable to bind once the `server`
wave starts it; on Alpine neither package is currently started by
provisioning, so whichever daemon starts first wins and the other fails.
Left as-is, the two HTTP daemons cannot both be running at rest — against the
all-services-running policy (§1) and against test scripts that expect the
daemon they drive to be up.

**Resolution.** Give Caddy its own listen port so both daemons run at rest on
distinct addresses: Caddy on `:8085`, nginx/httpd on `:80`. Nothing is
stopped by provisioning.

- Wave change (`caddy`): add `listen_port: int = 80` to `CaddyProvisionVars`.
  When it differs from the default `80` the wave writes the packaged
  `/etc/caddy/Caddyfile` as a plain-HTTP site on that port
  (`":<port> {\n\trespond \"Caddy provisioned by reemote\"\n}\n"`) and reloads
  the unit when the file changed — `caddy.config(..., reload=True)` on
  Ubuntu/RedHat, `files.install` plus an `openrc.service` restart on Alpine,
  whose service tooling is OpenRC. The default `80` leaves the packaged
  Caddyfile untouched, so the standalone per-wave CLI keeps its behaviour.
  The wave also converges the unit to running and enabled on every supported
  family: `systemd.service(service="caddy", running=True, enabled=True)` on
  Ubuntu (new — the wave currently relies on the deb post-install hook) and
  RedHat (already present), and `openrc.service(service="caddy", running=True,
  enabled=True)` on Alpine (new — the wave currently only installs the apk).
- Wave change (`server`): start and enable the web server unit the wave
  installs — `nginx` on Ubuntu (`systemd.service`) and Alpine
  (`openrc.service`), `httpd` on RedHat (`systemd.service`). The wave
  currently installs the packages without starting them; with this change
  nginx/httpd listens on `:80` at rest on every family.
- Aggregate policy: resolve `caddy.provision` with the uniform override
  `{"listen_port": 8085}` (§5.2). Port 8085 is referenced nowhere in the
  corpus (examples, tests, docs or source); 8080 is test-heavy and 8081/8082
  appear in the Caddy examples' own temporary Caddyfiles; 8083, 8084 and 8444
  are likewise unused and are reserved for the fixed Caddy test scripts. The
  provisioned state is Caddy running/enabled on `:8085` and nginx/httpd
  running/enabled on `:80`.
- Test scripts: neither daemon needs starting — both are up, and the Caddy
  and server test scripts are fixed as part of these changes (§6 items 7–8)
  rather than left to start their own daemon or bind `:80`. The Caddy
  examples move their reloaded site blocks to free test ports (`:8083` in the
  module examples, `:8084` for article plain HTTP, `https://<domain>:8444`
  with `tls internal` for the HTTPS article; `:8443` belongs to the step-ca
  role example) and restore the snapshot `/etc/caddy/Caddyfile` and
  running/enabled state — under provisioning the snapshot is the `:8085`
  site. The server examples poll the already-running nginx/httpd, and their
  cleanup no longer stops or disables the unit.
- Rejected alternatives: leaving both daemons stopped (every test would have
  to start its daemon, against the all-services-running policy); a `server`
  `web_server: bool = True` toggle (provisions the supporting software without
  the web server, removing coverage); per-host wave exclusion through
  inventory `roles` (same loss of coverage).

### 3.3 C2 — CrowdSec LAPI on 127.0.0.1:8080

**Conflict.** CrowdSec's packaged configuration binds its Local API to
`127.0.0.1:8080`; the `crowdsec` wave installs and starts the service on
Ubuntu and RedHat. 8080 is the common alternate HTTP port across the test
corpus (`caddy_config.py` `:8080`, the `apache` role's 8080 detour, the
`haproxy`/`php_*`/`composing_roles` roles, the caddy reverse-proxy example's
backend on `127.0.0.1:8080`). Those scripts bind their own listener and fail
with "address already in use" while the LAPI holds the port. (The hub binding
`10.77.0.1:8080` in `docs/articles/crowdsec.md` is article-only and not
provisioned.)

**Resolution.** Move the LAPI listen address at provisioning time; the
CrowdSec service stays running on the new address.

- Wave change: add `lapi_listen: str = "127.0.0.1:8080"` to
  `CrowdSecProvisionVars` and write the local override as a drop-in under
  `/etc/crowdsec/config.yaml.d/` (e.g. `config.yaml.d/reemote-lapi.yaml`;
  CrowdSec merges every `config.yaml.d/*` file over `config.yaml`) containing
  `api:\n  server:\n    listen_uri: 127.0.0.1:6060\n`. Restart the unit only
  when the drop-in changed. The default keeps the standalone per-wave CLI
  unchanged.
- Aggregate policy: resolve `crowdsec.provision` with the uniform override
  `{"lapi_listen": "127.0.0.1:6060"}`. Port 6060 is not used by any example,
  test, doc or source reference (the three occurrences of "6060" in
  `tests/modules/podman/test_podman.py` are byte counts in fact fixtures). The
  LAPI keeps running on `127.0.0.1:6060`, leaving `127.0.0.1:8080` free for
  the test scripts that bind it.
- No interim exclusion is needed: the service stays available to the crowdsec
  tests on its new address.

### 3.4 C3 — `lxc`, `lxd` and `incus` containers, bridges and daemons

**What each wave leaves behind.**

| Wave | Daemon | Bridge / network | Fixtures and state | Families |
|---|---|---|---|---|
| `lxc` | `lxc-net` systemd unit | `lxcbr0` with dnsmasq (Debian default 10.0.3.0/24); the wave probes and reruns the unit's `ExecStart` when the bridge is missing | container `web-01` (download template, debian/bookworm/amd64) running; skipped on a RedHat kernel lacking `iptable_nat`/`xt_MASQUERADE` | Ubuntu, RedHat |
| `lxd` | snap daemon (`snapd` on RedHat) | `lxdbr0` (subnet auto-chosen from private ranges) with dnsmasq | snap `lxd` 6/stable, `lxd init --auto` storage pool and profile, `$SUDO_USER` added to the `lxd` group; RedHat also gets `/usr/sbin/lxc` and `/usr/sbin/lxd` wrapper scripts execing the snap binaries | Ubuntu, RedHat |
| `incus` | `incus` systemd unit or `incusd` OpenRC | `incusbr0` (auto-chosen) when the bridge capability probe passes, else dir-only storage | `incus admin init --minimal` (or `incus storage create default dir`), default profile root disk completed, admin-socket group granted to the inventory login user, root `100000:65536` added to `/etc/subuid` and `/etc/subgid` | Ubuntu, RedHat, Alpine |

**Conflicts.**

- Three bridge+DNS stacks on one host: `lxcbr0` is a fixed subnet,
  `lxdbr0`/`incusbr0` auto-pick free private subnets, and Docker's default
  `docker0` (172.17.0.0/16) exists on Ubuntu/RedHat. The auto-pick avoids
  in-use routes, so overlap is unlikely but not impossible; the cost is three
  dnsmasq/bridge stacks.
- Command naming: LXD's snap installs `/usr/sbin/lxc`, which shadows classic
  LXC's bare `lxc` client depending on PATH order. The reemote `lxc` module
  drives `lxc-config`, `lxc-info`, `lxc-ls` and `lxc-snapshot`, so its tests
  are not shadowed; the `lxd` module drives `lxc`/`lxd` and `incus` drives
  `incus`. Anything invoking bare `lxc` (operator or a test shell) gets
  LXD's client when `/usr/sbin` precedes `/usr/bin`.
- `lxd` and `incus` are two separate daemons with separate sockets and group
  grants, no shared files; both can grant the login user group membership.
- Alpine has `incus` only: LXD needs snapd/systemd and classic LXC is
  deliberately excluded (the demo kernel has no `bridge` module).
- `incus.reboot_if_needed` (Alpine, default `False`): if enabled on a host
  whose running kernel lacks `bridge.ko`, the incus deploy reboots the host
  mid-run, restarting every other provisioned service and dropping SSH for the
  duration of the reboot.

**Resolution.**

- Provision all three; they are namespace- and binary-compatible and the
  bridges coexist. No port conflict exists: LXD/Incus expose unix sockets, not
  TCP ports, by default.
- Keep `incus.reboot_if_needed` at its default `False`; if an operator enables
  it, order `incus` last in the aggregate so the reboot cannot interrupt
  another wave.
- Document that bare `lxc` is LXD's client when `lxd` is provisioned, and use
  the `lxc-*` tools for classic LXC tests.
- If a host is constrained or a test relies on a free subnet, exclude the
  unwanted stack per host with inventory `roles` (`lxd.provision.present:
  false`, `incus.provision.present: false`, `lxc.provision.present: false`).

### 3.5 C4 — Firewall backends and the rule layer

**State after provisioning.**

- `firewalld` (RedHat only): installs, starts and enables the daemon — it owns
  the nftables ruleset on RedHat.
- `fail2ban`: installs and starts the daemon on all three families. On RedHat
  it also installs `fail2ban-firewalld`, whose ban actions redirect iptables
  bans to firewalld (so it assumes firewalld is running); on Ubuntu it uses
  the package's default iptables/nftables action on an inactive `ufw`; on
  Alpine it uses iptables (pulled by the package).
- `ufw` (Ubuntu, Alpine): installs the package only and explicitly does not
  activate firewall or service.
- `nftables` (all) and `iptables` (Ubuntu, RedHat): install packages only; no
  service is started. Alpine's `podman` wave additionally writes
  `/etc/containers/containers.conf.d/reemote-podman-nftables.conf` selecting
  nftables as netavark's firewall driver, and `podman` installs the `nftables`
  package (shared with the `nftables` wave).

**Conflicts.**

- Provisioning-time: no two firewall daemons run. Only `firewalld` is started.
- Ordering: on RedHat `fail2ban-firewalld` expects firewalld up; have the
  aggregate run `firewalld` before `fail2ban`.
- Rule-layer (readiness-time): a test script on a RedHat host that drives raw
  `nftables` or `iptables` rules shares the kernel ruleset with firewalld,
  which may not see them and can flush or conflict with them on reload.

**Resolution.**

- Order `firewalld` before `fail2ban`.
- Document the per-family rule owner: RedHat → firewalld (raw nftables/iptables
  tests need firewalld disabled via
  `"roles": {"firewalld.provision": {"present": false}}` or firewalld-aware
  tests); Ubuntu → `ufw` installed but inactive, raw nftables/iptables free;
  Alpine → nftables (podman netavark and the nftables module).
- No aggregate-level change beyond the ordering.

### 3.6 C5 — `uv` and `ruff`: two `uv` carriers

**What each wave installs.**

- `uv` (all families): Astral's standalone installer staged with
  `files.download` to `/tmp/reemote-uv-install.sh`, run unprivileged when
  `~/.local/bin/uv` is missing, then a self-escalating shell links `uv` and
  `uvx` into `/usr/local/bin` only where `command -v uv` fails.
- `ruff` (all families): brings its own `uv` carrier first — the `astral-uv`
  snap on Ubuntu and RedHat (RedHat also installs `epel-release`, `snapd`, and
  runs `SNAP_SETUP_COMMAND`, which additionally writes an `/usr/sbin/uv`
  exec-wrapper when absent), and the `uv` apk on Alpine. Then
  `ruff.installed(version="0.17.2", installer="uv")`, which shells
  `uv tool install --force ruff==0.17.2`, and finally links
  `~/.local/share/uv/tools/ruff/bin/ruff` into `/usr/local/bin/ruff` only where
  `command -v ruff` fails.

**Conflict.** Two or three `uv` binaries end up on the host depending on the
order and PATH: `/usr/local/bin/uv` (standalone symlink), `/snap/bin/uv`
(snap), `/usr/bin/uv` (apk on Alpine), and `/usr/sbin/uv` (RedHat wrapper for
root shells). Which `uv` the `ruff` wave's `uv tool install` uses, and which one
a test script's bare `uv` resolves to, depends on PATH order and which guards
fired first. The tool directory is shared (`~/.local/share/uv/tools` under the
connecting user's HOME in both cases), so the installed tools do not diverge;
only the owning binary does.

**Resolution.**

- Minimal (no wave change): order `files` (curl) → `uv` → `ruff`. After both
  waves, `/usr/local/bin/uv` is the standalone binary and precedes `/usr/bin`
  and `/snap/bin` on the default non-login path, giving test scripts a stable
  `uv`. Both carriers are idempotent, so the overlap is harmless.
- Preferred wave change: `ruff`'s deploy checks `command -v uv` first and skips
  its carrier package/setup when a `uv` is already installed (the same
  self-guarding shape its PATH-link shell already uses). The `uv` wave stays
  the single carrier; `ruff` remains standalone when run alone.

### 3.7 C6 — `cargo` and `rustup`: two Rust providers

**What each wave installs.**

- `cargo` (all families): Ubuntu ≥ 24.04 installs the `rustup` deb plus `gcc`,
  disables rustup self-update, and sets `rustup default stable` when no default
  exists; older Ubuntu installs `cargo` + `gcc`; RedHat installs `cargo` +
  `gcc`; Alpine installs `cargo` + `gcc` + `musl-dev`.
- `rustup` (all families): Ubuntu ≥ 24.04 installs the `rustup` deb; older
  Ubuntu and RedHat download `rustup-init` to `/usr/local/bin/rustup` with
  `curl` (or `wget`, or fail with "curl or wget is required") and disable
  self-update; Alpine installs the `rustup` apk and links
  `/usr/local/bin/rustup -> /usr/bin/rustup-init`. **No branch sets a default
  toolchain.**

**Conflicts.**

- Ubuntu ≥ 24.04: both install the same `rustup` deb and disable self-update
  — idempotent overlap, and `cargo` (which sets the default toolchain) fixes
  the gap.
- Older Ubuntu and RedHat: the distro `cargo` in `/usr/bin` is the cargo a
  non-login SSH command resolves; rustup's proxies in `~/.cargo/bin` are not on
  the non-login path. Both exist, and neither is removed.
- RedHat and Alpine: `rustup` installs the manager but leaves no default
  toolchain, so rustup examples that expect an active toolchain have none
  unless a test sets one.
- RedHat/older Ubuntu download needs `curl`/`wget`: RedHat's base image has
  `curl` (rpm requires it); older Ubuntu relies on `files`/`server` having run
  first.

**Resolution.**

- Order `files` (and `server`) before `rustup` so `curl` exists on Ubuntu.
- Order `cargo` before `rustup`: on Ubuntu ≥ 24.04 that sets the default
  toolchain before rustup runs; on the other families the order is otherwise
  symmetric.
- Wave change: add a guarded `rustup default stable` step (the same
  `DEFAULT_TOOLCHAIN_COMMAND` shape `cargo` uses) to the `rustup` wave so a
  RedHat/Alpine host provisioned by the aggregate has a usable default
  toolchain.
- Document that non-login test scripts see distro `cargo` on RedHat/Alpine (the
  rustup proxies require `~/.cargo/bin` on PATH, as on any rustup install).

### 3.8 C7 — `buildx` and `docker_compose_v2`: the Docker stack twice

**Conflict (none in the provisioning direction).** Both waves install the
same Docker engine and plugin set:

- identical RedHat repo id `reemote-docker-ce` with the same baseurl,
  description and gpgkey — the second `dnf.repo` write is the same file, a
  no-op plan;
- overlapping packages: Ubuntu `docker.io` + `docker-buildx`, RedHat
  `docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`,
  Alpine `docker` + `docker-cli-buildx`;
- identical Alpine `/etc/docker/daemon.json`
  (`iptables: false`, `ip6tables: false`, `bridge: "none"`,
  `storage-driver: "vfs"`), same contents so the second write plans no change;
- both start and enable `docker` (systemd on Ubuntu/RedHat, OpenRC on Alpine).

`docker_compose_v2` is the superset: it also installs the compose provider
(`docker-compose-v2` / `docker-compose-plugin` / `docker-cli-compose`) and
seeds `/srv/app`. The state directories differ (`/var/lib/reemote-buildx-*`
vs `/var/lib/reemote-docker-compose-v2-*`), which is only a teardown concern.

**Resolution.** Run both, in either order; the second run plans no change for
the shared steps. Optionally fold the shared repo id/packages into one source
or have `buildx` delegate to the compose wave later.

### 3.9 C8 — Podman, Quadlet and the Docker CE repository

- `podman` and `quadlet` both install `apt`/`dnf` package `podman` (identical
  op, idempotent). Quadlet adds the `admin` user and enables lingering;
  Quadlet is Ubuntu/RedHat only, Podman covers Alpine too, so there is no
  conflict on Alpine.
- `podman`'s RedHat repo id is `reemote-podman-docker-ce`, pointing at the
  **same baseurl** (`https://download.docker.com/linux/centos/$releasever/$basearch/stable`)
  as `reemote-docker-ce` in `buildx`/`docker_compose_v2`. Both repo sections
  would end up enabled: dnf sees two repo ids for the same URL and fetches the
  same metadata twice.
- Docker and Podman coexist: separate binaries, sockets and storage
  (`/var/lib/docker` vs `/var/lib/containers`). They install the same compose
  provider package name on each family (`docker-compose-v2` on Ubuntu,
  `docker-compose-plugin` on RedHat, `docker-cli-compose` on Alpine) —
  identical package ops, idempotent. On Alpine, Docker's daemon.json disables
  bridge and iptables, so Docker tests must use host/none networking, while
  Podman selects nftables for netavark. Test scripts invoke `docker` or
  `podman` explicitly, so there is no ambiguity.

**Resolution — prefer podman.**

- Podman is the preferred container toolchain: the aggregate orders `podman`
  before `quadlet`, `buildx` and `docker_compose_v2`, so podman's package,
  API socket (`podman.socket` on Ubuntu/RedHat, rootful `podman` on Alpine) and
  Alpine nftables drop-in are established first and its definitions win any
  shared step.
- Wave change: podman's repository definition is the single source — `buildx`
  and `docker_compose_v2` reuse the same repo id, baseurl, description and
  gpgkey as `podman`'s `reemote-podman-docker-ce` (one shared constant), so
  RedHat carries one Docker CE repo section and the second/third writes plan
  no change.
- Both runtimes stay provisioned and running: podman via its socket/service
  and Docker via the `docker` unit, each with its own socket and storage, so
  Docker tests and `podman compose` tests (same compose provider package) both
  run against already-running services. Where a host cannot carry both, omit
  the Docker waves through inventory `roles` (`buildx.provision`,
  `docker_compose_v2.provision` `{"present": false}`); podman is the one
  kept.

### 3.10 C9 — Shared package and repository installs (no conflict)

All provisioning-direction repeats are idempotent: package operations compare
the installed-packages facts and plan no change; repo/file installs write the
same content; setup shells are self-guarding (`[ -L /snap ] || ln -s ...`,
`[ -x /usr/sbin/uv ] || ...`, etc.). Observed overlaps (non-exhaustive):

| Shared item | Installed by |
|---|---|
| `epel-release` | `caddy`, `server`, `snap`, `fail2ban`, `wireguard`, `lxc`, `lxd` (RedHat), `incus`, `ruff`, `zfs`, `fluent_bit` |
| `curl` | `files` (Ubuntu/Alpine), `server`, `step_ca` (Ubuntu/Alpine) |
| `snapd` + snap setup shell | `snap` (RedHat), `lxd` (RedHat), `ruff` (RedHat) |
| `nftables` package | `nftables`, `podman` (Alpine) |
| Docker packages | `buildx`, `docker_compose_v2` |
| `podman` package | `podman`, `quadlet` |
| `rustup` deb | `cargo`, `rustup` (Ubuntu ≥ 24.04 only) |
| compose provider | `docker_compose_v2`, `podman` |

No resolution is needed. The only consequence is wall-clock time for repeated
package-manager round trips, which a future deduplication pass could reduce;
it is not a conflict and does not affect correctness.

---

## 4. Ordering constraints for the aggregate

The wave list order encodes the dependency constraints:

1. **`files` first** (after `apt`/`dnf`/`apk` no-ops if listed). It installs
   `curl` on Ubuntu/Alpine, which `files.download` needs in `pnpm`, `tailscale`
   and `uv`, and which `rustup`'s download fallback needs on pre-24.04 Ubuntu.
   (RedHat's base image has `curl` via `rpm`; `step_ca` installs its own.)
2. **`firewalld` before `fail2ban`** so the firewalld daemon is up before
   `fail2ban-firewalld` starts on RedHat.
3. **`cargo` before `rustup`** so Ubuntu ≥ 24.04 gets its default toolchain
   set before the rustup manager's own run.
4. **`uv` before `ruff`** so the standalone `uv` wins the `command -v` guards
   and the PATH the ruff wave's `uv tool install` uses.
5. **`podman` before `quadlet`, `buildx` and `docker_compose_v2`** so
   podman's repo/package definitions are the ones established first (C8).
6. **`incus` last** (or near-last) so an enabled Alpine `reboot_if_needed`
   cannot reboot a host mid-provisioning.
7. All remaining waves are independent and may be alphabetical after the
   prerequisites.

A test must assert that the ordered name list covers `reemote.provision.__all__`
exactly once, so a new wave cannot be silently omitted.

In-deploy barriers already present inside individual waves (the `mysql`
`FileExists` split before the plugin step, the `fail2ban` `checkpoint` before
`changed_hosts` reload, the `incus` reboot/probe barriers, fact barriers in
`caddy`, `cargo`, `rustup`, etc.) continue to work unchanged when the waves are
composed per host, because each host's generator runs the same waves in the
same order.

---

## 5. The aggregate script

### 5.1 Location and CLI

`examples/waves/provision_all.py`, alongside the per-wave CLIs under
`examples/waves/<module>/provision.py`. The basename is unique so the offline
example harness can import it without helper-name collisions.

```
uv run python examples/waves/provision_all.py --inventory inventory.json
uv run python examples/waves/provision_all.py --inventory inventory.json --check
uv run python examples/waves/provision_all.py --inventory inventory.json --only files --only caddy
```

- `-i/--inventory` required existing file (same `inventory_parser` shape as
  the per-wave CLIs).
- `-c/--check` dry preview: `run_waves(inventory, deploy, dry=True, preview_barriers=True)`, print the tree, exit.
- `--only <name>` repeatable: run a subset (default: all), for debugging.
- No `--present` flag: the script is one-way by construction.
- Exit non-zero on any typed error (`CommandError`, `HostConnectionError`,
  `PrivilegeError`, `RoleVarsError`, `InventoryError`, pydantic
  `ValidationError`) or a preflight failure.

### 5.2 Composition sketch

```python
import reemote
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.provision import (... every wave package ...)

# One entry per wave, in §4 order.
WAVE_ORDER = (
    "files", "server", "firewalld", "fail2ban", "cargo", "rustup",
    "uv", "ruff", ..., "incus",
)

def _resolve_wave(name: str, inventory):
    package = getattr(reemote.provision, name)
    model = next(
        value for key, value in vars(package).items()
        if key.endswith("ProvisionVars")
    )
    # Per-wave policy overrides (uniform across hosts) go here:
    overrides = POLICY_OVERRIDES.get(name, {})
    return package.provision(
        resolve_vars(model, f"{name}.provision", inventory, overrides=overrides)
    )

def provision_all(inventory, only=None):
    children = [
        (name, _resolve_wave(name, inventory))
        for name in WAVE_ORDER
        if not only or name in only
    ]

    def deploy(host):
        for name, child in children:
            yield from scoped(f"{name}.provision", child)(host)

    return deploy
```

`POLICY_OVERRIDES` is where the global conflict resolutions live — the
decided overrides are:

```python
POLICY_OVERRIDES = {
    "caddy": {"listen_port": 8085},                 # C1: Caddy off :80
    "crowdsec": {"lapi_listen": "127.0.0.1:6060"},   # C2: LAPI off 8080
}
```

Every wave's own family guard runs inside its child generator, so unsupported
hosts return immediately without being contacted; the `scoped` labels give the
report tree one branch per wave.

### 5.3 Preflight and main

1. Read and `validate_inventory` the JSON.
2. Resolve every wave's `VarsSet` (controller-side; catches `RoleVarsError` and
   schema errors before any connection).
3. Preflight the two inventory preconditions the waves rely on: every entry
   has a `connection.username`/`user` (for `incus`), and an operator warning
   when a `sudo` `SUDO_USER` may be unset for `lxd`.
4. Print the roster and, per family, the waves that will act.
5. `report, _ = await run_waves(inventory, provision_all(...), dry=args.check, preview_barriers=args.check)`
   and print `report.tree()` (preview) or the applied report/results.
6. Catch and print typed errors one line each, exit 1.

---

## 6. Wave-level changes required

Only the conflicts that cannot be resolved by ordering or configuration alone
need a wave edit. Decided set (items 1–6 are wave edits; items 7–8 fix the
Caddy and server scripts so they consume the provisioned state):

1. **`caddy`** — `listen_port: int = 80` on `CaddyProvisionVars`; a non-default
   port writes the default Caddyfile as a plain-HTTP site on that port and
   reloads the unit, and the wave ensures the unit is running and enabled on
   all three families (systemd on Ubuntu/RedHat, OpenRC on Alpine). Resolves
   C1.
2. **`crowdsec`** — `lapi_listen: str = "127.0.0.1:8080"` on
   `CrowdSecProvisionVars`; write the drop-in
   `/etc/crowdsec/config.yaml.d/reemote-lapi.yaml` (CrowdSec merges
   `config.yaml.d/*`) with `api.server.listen_uri`, restart on change; the
   service stays running (resolves C2).
3. **`server`** — start and enable the installed web server unit (`nginx` on
   Ubuntu/Alpine, `httpd` on RedHat) so the service is running at rest (part
   of C1 under the all-services-running policy).
4. **`ruff`** — skip the `astral-uv`/`uv` carrier when `command -v uv` already
   succeeds (resolves C5 cleanly; ordering `uv` before `ruff` is the interim).
5. **`rustup`** — guarded `rustup default stable` when no default toolchain
   exists (closes C6 on RedHat and Alpine).
6. **`buildx` / `docker_compose_v2` / `podman`** — `buildx` and
   `docker_compose_v2` reuse podman's `reemote-podman-docker-ce` repo
   definition (resolves C8).
7. **Caddy test scripts** (fixed as part of the changes, not a follow-up):
   - Module examples: `caddy_config.py` and `deploy_caddy.py` move the
     reloaded default Caddyfile from `:80` to `:8083` (their custom,
     unvalidated and staged `:8080`/`:8081`/`:8082` Caddyfiles are
     validation-only and never loaded); `caddy_packages.py` preserves the
     provisioned `:8085` Caddyfile across its remove/reinstall so Ubuntu's
     post-install hook never starts Caddy on the packaged `:80`; all three
     plus `caddy_service.py` keep snapshot/restore of `/etc/caddy/Caddyfile`
     and the running/enabled state. Read-only examples (`caddy_validate.py`,
     `caddy_version.py`, `caddy_config_validation.py`,
     `caddy_service_state.py`, `caddy_service_enabled.py`) are unchanged.
   - Article scripts (`examples/articles/caddy/`): `hello.py`,
     `static_site.py` and `reverse_proxy.py` move their reloaded site block
     from `:80` to `:8084` (the reverse-proxy backend stays on
     `127.0.0.1:8080`, which C2 frees); `https_site.py` moves from implicit
     `:80`/`:443` to `https://<domain>:8444` with `tls internal`. All four
     gain snapshot and `finally` restore of `/etc/caddy/Caddyfile` and the
     service state; `reverse_proxy.py` stops, disables and removes its
     `reemote-caddy-backend.service` and `/opt/reemote-caddy-backend/app.py`;
     `static_site.py` and `https_site.py` remove the `/var/www/reemote-caddy`
     tree they create. `docs/articles/caddy.md` and the docstrings are updated
     to match.
   - Role example (`examples/roles/caddy.py`): run the role demo with a
     demo-only `service_name` (e.g. `reemote-caddy-demo.service`) and
     `conf_dir` (e.g. `/etc/reemote-caddy-demo`) via `CADDY_OVERRIDES`, so it
     neither overwrites the provisioned `/etc/caddy/Caddyfile` nor shadows
     `/etc/systemd/system/caddy.service`; its teardown stops and removes only
     its own unit and binary, leaving the provisioned `caddy.service` running
     on `:8085`.
   - Alpine guard check: the systemd-only requests are already skip-guarded on
     Alpine — `caddy.service` is guarded by `is_systemd_host`
     (`caddy_config.py`, `caddy_service.py`) or `is_ubuntu_or_redhat`
     (`caddy_packages.py`), `caddy_config.py` turns reload off on Alpine,
     `deploy_caddy.py` is Ubuntu-only, the article scripts are
     Ubuntu/RedHat-only, and `roles.caddy.TARGET_FAMILIES` excludes Alpine.
8. **Server examples** (fixed as part of the changes):
   - `examples/modules/server/wait_for_httpd.py`, `server_wait_host.py`,
     `server_wait_url.py` and `server_op_wait.py` drop their start step and
     their stop/disable cleanup: the provisioned nginx/httpd is already
     running, and cleanup only removes files the example adds (RedHat
     `/var/www/html/reemote-ready.txt` in `server_wait_url.py`).
   - `examples/modules/server/server_kill.py` keeps the kill exercise, but its
     cleanup restores the web server to running and enabled (on OpenRC: zap
     the crashed marker, then start/enable) instead of stopping and disabling
     it.
   - Update the five scripts' docstrings and the `provision_server.py`
     paragraph claiming each example stops/disables a service it started.

No changes are needed for C3, C4, C7 or C9.

Resolved questions:

- **Ubuntu demo images and post-install service starts.** Checked live on
  ubuntu22 (`192.168.0.115`), ubuntu24 (`192.168.0.114`) and ubuntu26
  (`192.168.0.113`) on 2026-12-28: none has `/usr/sbin/policy-rc.d`, so
  package post-install hooks do start units (`deb-systemd-invoke` starts
  `caddy` and `nginx`). The C1 resolution cannot rely on an install leaving
  daemons stopped; it converges the port and running/enabled state
  explicitly.
- **CrowdSec override path.** Resolved: CrowdSec merges `config.yaml.d/*`
  drop-ins; the wave writes `/etc/crowdsec/config.yaml.d/reemote-lapi.yaml`
  with `api.server.listen_uri` (§3.3, §6 item 2).
- **Caddy test scripts.** Fixed as part of the changes (§6 item 7): the
  non-restoring `hello.py`, `static_site.py`, `https_site.py` and
  `reverse_proxy.py` gain restore and move off `:80`/`:443`;
  `roles/caddy.py` stops clobbering the packaged Caddyfile and unit; the
  reload-bearing module examples move off `:80`; `caddy_packages.py`
  preserves the `:8085` Caddyfile across remove/reinstall; Alpine systemd-only
  requests are already skip-guarded.
- **Server examples.** Fixed as part of the changes (§6 item 8): all five
  service-driving server examples (`wait_for_httpd.py`, `server_wait_host.py`,
  `server_wait_url.py`, `server_op_wait.py`, `server_kill.py`) rely on the
  running provisioned server and never leave it stopped or disabled.
- **`reemote-examples` repository.** Checked `/home/kim/reemote-examples` on
  2026-12-28: it contains no Caddy or server module examples — only `apk`,
  `apt`, `cargo`, `dnf` and `files` examples exist, with no tracked or
  untracked Caddy/server files — and the Caddy article examples/docs were
  removed there as duplicates in commit `14b6e61`. All Caddy/server
  test-script fixes therefore land in this repository
  (`examples/modules/caddy`, `examples/articles/caddy`,
  `examples/roles/caddy.py`, `examples/modules/server`), and nothing is
  pending in `reemote-examples`.

---

## 7. Verification

- **Coverage test** (offline): the aggregate's `WAVE_ORDER` equals
  `reemote.provision.__all__` with no duplicates, and every wave's model is
  resolvable through `resolve_vars`.
- **Offline run** with a three-family `SimulatedHost` inventory: every wave's
  guard skips unsupported families (no request on a host outside
  `SUPPORTED_FAMILIES`), the ordering constraints hold, and resolving an
  unknown role key fails before any host contact.
- **Dry preview** (`--check`) on the demo inventory prints the full per-wave
  tree; preview walks fact barriers and assumed barriers without mutating.
- **Idempotence**: run the aggregate twice on the same fleet; the second run
  must report no changed hosts (any changed item is a wave idempotence bug).
- **Live port snapshot** after provisioning: `ss -ltnup` shows no duplicate
  TCP owner; expected listeners are the intended set (Caddy on `:8085`,
  nginx/httpd on `:80`, CrowdSec LAPI on `127.0.0.1:6060`, mysql 3306,
  postgresql 5432, tailscaled 41641/udp, docker/podman/snapd/lxd/incus unix
  sockets only). Check `command -v uv`, `command -v ruff`, `cargo --version`,
  `rustup show`, and that every daemon the aggregate installed reports active
  and enabled via `systemctl is-active`/`is-enabled` or `rc-service status` /
  `rc-update show` — nothing is left stopped.
- **Test-script smoke**: run one representative script per module against the
  provisioned hosts in sequence (caddy, server, crowdsec, mysql, postgresql,
  docker compose/buildx, podman/quadlet, lxc/lxd/incus, uv, ruff, cargo,
  rustup, tailscale, firewalld/fail2ban, step_ca, zfs, server mount storage);
  each script self-restores and must pass against the shared host without
  port or provider collisions. The Caddy scripts (module and article) and all
  server examples (§6 items 7–8) must run without binding `:80`/`:443` or
  stopping nginx/httpd, and leave the provisioned `:8085` Caddyfile and
  running/enabled units restored.
- **`--only` smoke**: `--only files --only uv` still works on a fresh host,
  proving the ordering prerequisites hold within the subset (or the script
  refuses a subset that violates them).

Acceptance: after one aggregate run, every daemon the aggregate installed is
running and enabled, and every family's host can run any test script for
software the aggregate provisioned on that host, one at a time, without a port
or provider collision or having to start a service (and without leaving one
stopped or its config overwritten); a second aggregate run is a no-op; and no
`present=False` path is ever taken.
