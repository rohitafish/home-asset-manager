# Discovery Collectors Guide

Four network collectors feed the same reconciliation pipeline (see
[Architecture Deep-Dive](Architecture-Deep-Dive)). All are synchronous,
on-demand (`./scripts/discover.sh` or the dashboard's Discovery page — nothing
runs on a schedule), and designed to never raise: a source that's unreachable
or misconfigured reports that in the run summary rather than crashing.

A fifth, the [software inventory](#software-inventory), works differently:
it runs on the computers themselves, driven over ssh from a dev machine by
`scripts/collect-software.sh`, and feeds the Software tab rather than the
asset pipeline. It's on-demand too.

## UniFi

**Module:** `discovery/unifi_client.py` · **Needs:** `UNIFI_BASE_URL`,
`UNIFI_API_KEY` (see [Configuration Reference](Configuration-Reference))

Talks to the local UniFi Network **Integration API** (v1, `X-API-KEY` auth) —
either a self-hosted controller or a UDM/Cloud Gateway's console. Pulls:

- **Clients** — every device UniFi has seen, with UniFi's own name for it.
- **Devices** — UniFi-managed infrastructure (APs, switches, the gateway
  itself).
- **Networks** — used to resolve each device's VLAN/subnet by matching its IP
  against the network's `ipv4Configuration`.

One deliberate second call: the v1 API has **no serial number field
anywhere**, so a second, older endpoint (the legacy username/password-era
Controller API, which happens to also accept the same API key) is queried
just for infrastructure devices' serials and SKU-style model numbers.

**Limitations:** the v1 API doesn't expose per-client VLAN/uplink topology
directly (only the legacy Controller API has that), and `macAddress` on a
client isn't guaranteed to be populated — IP address is the join key back to
nmap's ARP-derived MAC where it's missing. UniFi-sourced hostnames are
trusted over nmap's (see
[Architecture Deep-Dive](Architecture-Deep-Dive#keeping-repeated-runs-from-degrading-data-quality)),
so a wrong name in UniFi itself will propagate here.

## nmap

**Module:** `discovery/nmap_scan.py` · **Needs:** `nmap` on `PATH`,
`SCAN_SUBNETS`

Two phases:

1. **`-sn` ping sweep** across every CIDR in `SCAN_SUBNETS` — finds hosts that
   are up, and (for anything on the same L2 segment as the scanning host)
   their ARP-resolved MAC.
2. **`-sV` service scan** against the hosts found up — port/protocol/product/
   version banners, later fed to
   [CVE matching](CVE-Matching-and-Valuation-Methodology).

Default is `-sT` (TCP connect, no elevated privileges), and that is the only
mode the web UI offers. A fuller `-sS` SYN scan is CLI-only (`python -m
discovery.cli nmap --sudo` from a terminal, where `sudo` prompts for a
password) — there is deliberately no passwordless sudoers rule, because on a
Homebrew install the `nmap` binary is user-owned and such a rule would be a
root escalation for anything running as the app user (see the README's "Nmap
privileges"). Shells out to the real `nmap` binary rather than a wrapper
library, so the exact command run is explicit and auditable.

**Limitations:** works against any network (no UniFi dependency), but device
*naming* is much better with UniFi present — a bare nmap hit often only has a
raw reverse-DNS/mDNS hostname. nmap can't ARP-resolve a MAC for a device on a
different VLAN than the scanning host; per-VLAN gateway addresses are handled
as a special case (see [Architecture Deep-Dive](Architecture-Deep-Dive)), but
other cross-VLAN devices may show up with an IP and no MAC.

## Sonos household

**Module:** `discovery/sonos_household.py` · **Needs:** at least one Sonos
player already known to the DB (from a previous UniFi/nmap run or manual entry)

Doesn't use multicast/mDNS SSDP discovery — this network's VLANs don't carry
multicast. Instead it seeds from IPs already associated with a Sonos-looking
asset, tries each until one answers a `GetZoneGroupState` call, and
**enumerates the entire household from that single response** — every player,
room name, and stereo-pair/bonded-satellite topology in one shot. Player
detail (model, serial, firmware) is then filled in per-player from each
player's own `device_description.xml`.

**Limitations:** needs a seed — if no Sonos-looking asset has a known IP yet
(a brand-new install), this collector is a no-op until UniFi/nmap discovery
finds at least one Sonos device first. A bonded satellite (a Sub, a rear
surround) reports its *group's* room name, not its own identity, so satellite
hostnames are deliberately left unset here rather than guessed — see the
module's docstring for the naming-collision history behind that decision.

## local-host

**Module:** `discovery/local_host.py` · **Needs:** macOS or Linux — a no-op
everywhere else

A one-off collector for the machine this app happens to be running on: reads
its own serial number, model identifier, and model number — from
`system_profiler` on macOS, or the DMI tables under `/sys/class/dmi/id` on
Linux (which have no marketing model number, so that field is left as it
was) — then finds its matching `Asset` row (by an existing serial
match, or by its own MAC addresses against `AssetInterface`) and writes the
hardware identity onto it.

**Limitations:** can only ever describe *this* host — there's no way to query
hardware identity for a Mac elsewhere on the network. In practice, running
this from the dev machine reports the dev machine's own hardware; the useful
run is the one triggered on the machine actually serving the app. It
deliberately won't guess when more than one asset row matches — writing a
serial onto the wrong asset is worse than writing none.

## Software inventory

**Modules:** `scripts/software-inventory/collect_unix.py` and
`collect_windows.ps1` (run on each machine), `discovery/software_import.py`
and `discovery/software_eol.py` (run on the host) · **Driven by:**
`scripts/collect-software.sh` from a dev machine · **Needs:** ssh access from
that dev machine to each machine and to the host

Unlike the network collectors, this one runs *on* the machines it describes:
the dev machine pipes a read-only collector to each over ssh (nothing is
installed there), then pipes the JSON it prints to `software-import` on the
host. The host is never given ssh access to the other machines. macOS reports
apps, Homebrew formulae and casks and `brew vulns` findings; Debian-family
Linux reports dpkg packages, pending and security updates, snaps and
flatpaks; both add globally installed npm packages, and a Mac adds Node from
the nodejs.org installer; Windows reports registry-installed programs and
Store apps. The
importer drops the operating system itself, sorts the rest into application,
library and base system, and merges the same software across machines and
package managers into one row. `software-eol` then adds end-of-life dates from
endoflife.date. The Software tab grades each row red/amber/green from
vulnerabilities, supportability and the age of the installed version, at
render time, and shows its reasons.

**Limitations:** vulnerability data exists only where the machine has a
source the collector can read: `brew vulns` for Homebrew formulae, the
distribution's security pocket for Linux packages, and nodejs.org's release
list for Node. Mac apps, casks, snaps, flatpaks, npm packages and Windows
programs are graded on age, end of life and pending
updates only. Publication dates for Mac apps and Windows programs are file
dates, so they're approximate. A machine that's off when the script runs keeps
its previous list until the next run.
