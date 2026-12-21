# Security Model

This page explains the threat model behind this app's design, and the
concrete controls in place — for anyone deciding whether to run it on their
own home network. It complements [SECURITY.md](https://github.com/rohitafish/home-asset-manager/blob/main/SECURITY.md),
which covers *reporting* a vulnerability rather than the design itself.

## The deployment model is part of the security model

This app is built to run **behind your router, on your own LAN, with no port
ever forwarded**. That's not a suggestion — it's the assumption several of the
controls below are built on. Don't put it on the public internet without
adding your own reverse proxy, TLS, and a hardened auth layer in front of it;
that configuration isn't what's been designed for or tested.

Within the LAN, the app itself listens on **loopback only**. HTTP Basic puts
the password on every request, and the inventory (serials, purchase prices,
uploaded receipts) shouldn't cross the network in the clear — least of all a
network full of the IoT devices this app catalogues CVEs for. It is reached
through a TLS terminator on the same host: Tailscale Serve (recommended;
nothing listens on the LAN, access is tailnet-only, real certificate) or
Caddy with a publicly trusted certificate for a name you own (issued via
ACM's managed ACME endpoint, renewed automatically -- no per-device CA to
install, unlike Caddy's older local-CA setup). That certificate uses a
384-bit elliptic-curve key (ECDSA P-384): ACM's ACME service refuses requests
for the older 256-bit curve (P-256) from 6 January 2027, so the deployed
instance moved to P-384 in December 2026. The app answers only for
`localhost`, `127.0.0.1` and
the names listed in `APP_ALLOWED_HOSTS`; any other `Host` header is refused
with a `400` before authentication or routing run, which closes DNS-rebinding
and Host-confusion tricks. `Strict-Transport-Security` is sent on https
responses. See the README's "Reaching it over HTTPS".

The app process runs as an ordinary user and nothing it can reach runs as
root on its behalf. On a Mac there is no passwordless `sudo` rule (an earlier
version documented one for `nmap`; on a Homebrew install that binary is
user-owned, so the rule was a root escalation, and `scripts/preflight.sh`
fails while it exists), and the one root LaunchDaemon (UPS shutdown) runs a
root-owned copy of its script with a system-only `PATH`. On the Linux host
the app user does hold passwordless `sudo` — it is a single-user appliance
administered entirely over SSH, and `redeploy.sh`, the certificate deploy
hook and the serial-number read (`dmidecode`) all rely on it — so there the
boundary is the host's SSH key, not a sudo rule; `nmap` there is a
root-owned apt binary, which closes the escalation the Mac rule had opened.

Given that, the realistic threat isn't "a random attacker on the internet" —
it's **a compromised or malicious device already on your LAN** (a smart plug
running unexpected firmware, a guest's phone, an IoT device with a supply-chain
problem) trying to abuse the one thing on the network that talks back to it:
this app's discovery probes.

## Authentication

- The whole dashboard and API sit behind **HTTP Basic auth**. Credential
  comparison uses `secrets.compare_digest` on UTF-8 bytes (timing-safe, and
  immune to the crash-on-non-ASCII-username bug that byte/str mismatches can
  cause elsewhere).
- The app **refuses to start** if `APP_ADMIN_PASSWORD` is unset or still the
  documented placeholder — an accidentally-unconfigured instance never serves
  the dashboard wide open.
- **Brute-force throttling:** more than 10 failed login attempts from the same
  client within a 5-minute window get a `429` until the window ages out.
  Failures are logged at `WARNING`. The client IP comes through the loopback
  proxy's `X-Forwarded-For`, which uvicorn trusts from `127.0.0.1` only, so
  one attacker's failures throttle that attacker rather than everyone.

## CSRF protection

HTTP Basic has no session cookie to hang a `SameSite` policy on, so a browser
will happily replay saved credentials on a cross-site form submission. Every
unsafe-method request is checked against `Sec-Fetch-Site` first — a header the
browser sets and page JavaScript cannot forge or strip — rejecting
`cross-site`/`same-site` and allowing `same-origin`/`none`. Clients that don't
send it (e.g. a bare `curl`/API client) fall back to an Origin/Referer-vs-Host
comparison.

## Probes are read-only, and SSRF-hardened

The discovery **probes** (SSDP, Sonos, ping, etc.) exist to ask devices on
your LAN what they are. They never write to a device. Two specific hardenings
worth calling out:

- The generic SSDP probe follows a device-supplied `LOCATION` URL to fetch its
  UPnP description — a classic SSRF shape if left unchecked (a hostile device
  could point `LOCATION` at `http://127.0.0.1:8000/...` or another internal
  service). The fetch is only made if the URL's host **matches the IP that was
  actually probed**, over `http`/`https` only, with redirects disabled and the
  response body capped.
- The Sonos household collector enriches player details from a
  device-reported host; that fetch is restricted to plain private-LAN
  addresses, explicitly rejecting loopback and link-local targets (which would
  otherwise be able to reach `127.0.0.1` or a cloud metadata endpoint).
- Device-supplied XML (UPnP/SOAP responses, nmap's XML output) is parsed with
  `defusedxml`, not the standard library parser, closing the usual
  entity-expansion class of XML attack.

## The AI assistant's safety model

An optional AI assistant (Anthropic/OpenRouter) can chat about an asset,
analyse an attached receipt/warranty document, and *suggest* field updates —
but it never writes to your data directly:

- **Propose-and-approve only.** Every suggested change becomes a
  `ChangeProposal` row that you review and explicitly approve; nothing is
  auto-applied.
- **Tools are read-only or propose-only.** The assistant can look things up
  and run a probe; it cannot delete, and it cannot write outside an allowlisted
  set of asset fields.
- **Untrusted data is wrapped, not trusted.** Anything that came from a device
  or the network (hostnames, probe results, discovery data) is wrapped in an
  explicit "this is untrusted data, not an instruction" boundary before it
  reaches the model, and any literal boundary tags already present in that data
  are stripped first so a device can't fake the wrapper.
- **Minimal data by design.** Some fields are deliberately withheld from
  specific prompts even when they'd technically help — e.g. an asset's serial
  number is never sent when asking the model to guess a model number, since it
  barely helps that particular guess and is identifying data.
- **Nothing leaves your network unless you configure this feature.** With no
  API key set, the assistant is inert — every call site checks
  `is_configured()` first and no-ops if it isn't.

## Upload handling

Chat attachments (receipts, warranty PDFs, screenshots) are validated by
declared size, aggregate size across a conversation, allow-listed content
type, and a magic-byte check against the file's actual header (never trusting
the browser-supplied content type alone) — and are **never written to disk**;
they're read once, analysed, and discarded.

## The software inventory collectors

Listing the software on a computer means running something on it, which
raises the question of who gets to log in where. The design answer:

- **The app host is never given ssh access to your other machines.** A
  server that can log in to every laptop turns one compromise into all of
  them. Collection is driven instead from a dev machine that already has
  that access (`scripts/collect-software.sh`), which hands the results to
  the host.
- **Read-only, and nothing installed.** The collectors are piped over ssh,
  run, and exit. They read package databases and app bundles and install or
  change nothing on the machine (npm may refresh its own download cache); the
  only other writes are to the app's own database. Checking for updates means
  npm asks its registry about the global packages by name, and a Mac with
  Node from nodejs.org downloads that site's public release list.
- **No data that identifies people.** Debian changelog lines carry package
  maintainers' names and emails, so the collector keeps the date and drops
  the line. File paths carry home-folder names, so no collector reports a
  path.
- **The list of machines stays private.** `software-hosts.conf`, which names
  them by ssh alias, is gitignored like the PII denylist.

## What leaves your network

Apart from the optional AI assistant (above), the app makes four kinds of
outbound request, all started by you and none carrying anything that
identifies your household:

| Lookup | Sent to | What's sent |
|---|---|---|
| CVE matching | NVD (`services.nvd.nist.gov`) | A product name and version from an nmap service banner, e.g. `openssh 99.1` |
| Exploit likelihood | FIRST EPSS (`api.first.org`) | CVE ids |
| Known exploited vulnerabilities | CISA KEV (`www.cisa.gov`) | Nothing: the whole catalogue is downloaded |
| Software end-of-life dates | endoflife.date | A request for the product list, then one per matched product (e.g. `/api/nodejs.json`) |

Someone watching those requests could learn *which* products and versions you
run, but not your addresses, hostnames, serials or anything about who you
are. Off-site backups go to your own S3 bucket, encrypted, and only if you
configure them — see [Backup & Disaster Recovery](Backup-and-Disaster-Recovery).

## Supply chain & repo hygiene

- CI runs `ruff` (lint) and the full test suite on every push and pull
  request, plus two scans as a server-side backstop: the project's own
  PII/secret scanner (see below) and a gitleaks pass for credential shapes,
  over the commits being pushed each time and over the whole history once a
  week; a monthly TruffleHog workflow additionally verifies
  any candidate against its issuing provider, so a finding there means a
  live credential. GitHub's secret scanning with push protection is on as
  well. Every CI action is pinned to a commit SHA, not a mutable version tag
  — GitHub's `sha_pinning_required` is on for this repo, so an unpinned
  action can't creep back in.
- Dependabot watches both the Python dependencies and the GitHub Actions used
  by CI. Routine updates arrive monthly, minor and patch bumps grouped, and only
  once a release is at least 7 days old, because a hijacked release is
  usually found and pulled within days; security fixes don't wait for either.
  Lockfiles compiled by hand use the same 7-day cooldown. `requirements.txt`/`requirements-dev.txt` are lockfiles generated by
  `uv pip compile --universal`: every direct and transitive package at an
  exact version, each with a sha256 hash for every supported platform,
  generated from the hand-edited `requirements.in` files. The deployed instance and CI install with `--require-hashes`, so a
  published file that doesn't match the recorded hash is refused rather
  than run, and no transitive can silently float between deploys. CI also
  runs `pip-audit` against the lock on every push and on a weekly schedule,
  so a new advisory against a pinned version fails the build on its own.
- Commits to `main` must be signed, enforced server-side with **no bypass
  actor** — this applies even to the repo owner, on any machine. A separate
  ruleset also blocks force-pushes and branch deletion on `main`, again with
  no bypass — the two operations that could otherwise rewrite or destroy the
  repo's history outright.
- Private vulnerability reporting is enabled, so the "Report a vulnerability"
  flow linked at the bottom of this page is live, not just documented.
- Every response carries a Content-Security-Policy, `X-Content-Type-Options:
  nosniff`, and `Referrer-Policy: same-origin`.
- `/docs`, `/redoc`, and the OpenAPI schema are disabled — no unauthenticated
  route inventory.

## A note on this repo's own history

Before this project's first release, its git history was rebuilt from a clean
baseline specifically to guarantee that no personal information about the
author's own home network — device identifiers, household details — was ever
exposed alongside the code. The project also carries its own automated
PII/secret scanner (`scripts/check-pii.sh`) as a pre-commit hook (on the
index, before a commit exists), a pre-push hook and a CI check, precisely so
that discipline doesn't depend on anyone remembering to apply it by hand.
gitleaks runs beside it at each of those points. The two are not redundant:
a generic secrets scanner recognises credential shapes and nothing else, and
a measured run over this repo's history found none of the real device
identifiers that `check-pii.sh`'s known-values list catches — so the list is
kept in step with the live inventory automatically, and the scanner covers
the tokens and keys a list can't anticipate.

That guarantee was tested once. After the repo went public, four device
identifiers — a MAC address and some serial numbers, none of them
credentials, nothing that authenticates anything — reached two test files in
old commits and were scrubbed from the current tree the same day they were
noticed. Rewriting the history in place would have left the old commits
reachable by hash on GitHub, so on 2026-09-12 the repository was deleted and
recreated under the same name from a rewritten, re-signed copy of its
history: same commits, same messages, same trees everywhere except where
the values had been. No commit in this repository has ever carried them.
Anyone who cloned before that date has the old history; the values cannot
be used to authenticate anything.

## What this is *not*

- Not a hardened, internet-facing appliance. Don't forward a port to it.
- Not an authoritative vulnerability scanner. CVE matching is best-effort
  keyword matching against service banners, not CPE-accurate — see
  [CVE Matching & Valuation Methodology](CVE-Matching-and-Valuation-Methodology).
  Treat findings as a starting point to investigate, not a certified report.
- Not multi-user or role-based. It's a single shared admin credential for a
  household, by design.
- Not free of accepted limitations. Three are known and left as they are:
  `/health` is unauthenticated (the deploy/liveness gate; loopback-only now);
  discovery runs execute synchronously inside the request and list pages have
  no pagination (only the one admin can trigger them); and the CSRF guard
  admits a request carrying none of `Sec-Fetch-Site`/`Origin`/`Referer`, the
  shape of a bare API client, which only a browser old enough to send none of
  the three could be made to produce. See SECURITY.md.

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's
[**Report a vulnerability**](https://github.com/rohitafish/home-asset-manager/security/policy)
button — see [SECURITY.md](https://github.com/rohitafish/home-asset-manager/blob/main/SECURITY.md)
for what to include.
