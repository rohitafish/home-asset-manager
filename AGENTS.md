# assetmgt Project Instructions

Instructions for anyone (or anything) working on this codebase — AI coding
assistant or human contributor.

## Deployment topology
- This repo is developed on a dev machine, but the live/always-on instance
  runs on a separate always-on host on the same LAN. **Since 2026-09-12 that
  host is `mint`** (SSH alias; a 2014 MacBook Pro on Linux Mint 22, "the
  oldMacBook"), running the app under systemd -- see README's "Installing on
  Linux". It replaced a Mac host on 2026-09-12. The macOS path (launchd,
  Colima) stays supported and documented for anyone running this on a Mac;
  bullets about launchd, Colima, FileVault or Homebrew apply only to a Mac
  host.
- Code is synced to that machine via `ssh mint` (an SSH config alias — set
  this up yourself pointing at your own always-on host; see README).
  `DEPLOY_HOST=<alias>` targets a different host.
- **A fix committed/tested locally is NOT live until it's deployed to `mint`.**
  Always deploy with `./scripts/redeploy.sh` from this repo's root — do not
  reinvent the deployment steps manually. It rsyncs the code (excluding
  `.venv`, `.env`, logs, `.git`), installs any new Python dependencies, runs
  `alembic upgrade head`, checks for an in-progress discovery run (prompts
  before restarting if one is running, since a restart kills it mid-scan),
  restarts the service (`systemctl restart assetmgt-app` on Linux,
  `launchctl kickstart -k` on a Mac), and health-checks `/health` at the
  end. A scheduler-definition change (a unit file under `scripts/systemd/`,
  or a plist) is not deployed by it: re-run `scripts/install-systemd-units.sh`
  on the host (Linux), or the cp/sed/launchctl-load step (Mac).
- Standard workflow for any change: edit code locally → verify in the local
  preview server (`assetmgt-web` launch config) → run `./scripts/redeploy.sh`
  → spot-check the change against real data on the host over `ssh mint`.
- **Previewing on the host directly** (e.g. to reproduce something against the
  real data): the `assetmgt-web` launch config is dev-machine-only
  (`.claude/` is gitignored and never rsynced), and its port 8000 is already
  held by the live service there. Start a second copy by hand on another port:
  ```bash
  ssh mint
  cd ~/claudecode/assetmgt && source .venv/bin/activate
  uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload
  ```
  **This is not an isolated sandbox.** It reads the live `.env`, so it talks to
  the live Postgres — and `--reload` re-executes on every save, including
  half-finished edits. Use it to spot-check read-only paths; anything that
  writes data belongs on the dev machine against its own DB. (A properly
  isolated preview DB on the host would fix this at the root but doesn't exist
  yet — it's a possible follow-up, not something in place today.)
- `redeploy.sh` rsyncs code and reruns migrations, but it does **not**
  install/reload launchd plists (`scripts/*.plist`) -- a plist change (new
  agent, or edits to an existing one) needs a manual `cp`/`sed`/`launchctl
  load` on a Mac host, per the README's launchd setup section.
  `com.assetmgt.upsmonitor.plist` is the one exception to "`~/Library/
  LaunchAgents`" in that sentence -- it's a LaunchDaemon and installs to
  `/Library/LaunchDaemons` with `sudo`, see README's "Running a Mac
  host headless". It runs as root, so it executes a root-owned copy of
  `scripts/ups-shutdown.sh` under `/usr/local/libexec/assetmgt/` (no
  `__ASSETMGT_DIR__` sed step for this one); an edit to that script needs
  the `sudo install` line from the README re-run on the host, or the daemon
  keeps running the old copy.
- A headless Mac host (no display or keyboard attached) runs with FileVault
  **on** and auto-login **off** -- deliberately, and don't propose disabling
  either. `~/Library/LaunchAgents` (the app, Colima, backups) lives on the
  encrypted Data volume, so a cold boot needs a human at the pre-boot unlock
  screen before any of it starts -- there is no way to do that unlock over
  the network on macOS. The machine also holds a GitHub deploy key and
  `.env`'s `APP_ADMIN_PASSWORD`/backup AWS keys, so turning FileVault off to
  route around this would trade a rare physical trip for a stolen host being a
  live, fully-provisioned session instead of a brick -- not a good trade for
  a private-home deployment. (Auto-login would also write the login password
  to `/etc/kcpassword` under trivially-reversible obfuscation, readable from
  recoveryOS once FileVault is off -- a second, independent reason not to
  pair the two.) The one sanctioned exception to "no LaunchDaemons for this
  app" is `com.assetmgt.upsmonitor` (below): it has to run with nobody logged
  in and needs `shutdown` directly, but it never touches the encrypted volume
  or FileVault state, so it doesn't reopen this trade-off.
- **A Mac mini's internal PSU holds up for only milliseconds.** Even a home
  battery's sub-second grid-loss cutover can brown it out and land it at the
  FileVault pre-boot screen, where someone has to unlock it in person. A
  small UPS sized only to bridge that gap fixes it; without one, keep a
  keyboard and monitor near the machine (see README's "Power outages and
  unattended restart"). `com.assetmgt.upsmonitor.plist` +
  `scripts/ups-shutdown.sh` are built and tested for when a UPS is attached:
  the monitor shuts the host down gracefully (including `colima stop`, see
  below) before the battery dies, rather than letting `pmset -u haltlevel`'s
  OS-native emergency halt do it abruptly.
- For any reboot you *can* get ahead of remotely (OS upgrades,
  `brew-upgrade.sh`, general maintenance): `sudo fdesetup authrestart`
  over SSH prompts for the FileVault password once, stores the unlock key for
  exactly that one boot, and reboots straight past the pre-boot screen to the
  macOS login window -- reachable headless via Screen Sharing (see README).
  The key is destroyed the moment the volume unlocks and nothing is written
  to disk, so this doesn't weaken FileVault at rest the way auto-login would;
  the exposure window is only the few seconds of the reboot you just
  triggered. This is now the preferred path for a planned reboot -- run
  `colima stop` first regardless, same as any other reboot (below).
- Even when someone *is* logged in through a reboot (e.g. an OS-upgrade
  restart), Colima can still fail to come back, taking Postgres and the app
  down with it. An abrupt shutdown SIGTERMs Colima without a graceful `colima
  stop`, leaving the lima/vz instance half-torn-down; on reboot the
  `homebrew.mxcl.colima` LaunchAgent autostarts but every attempt dies with
  `vz driver is running but host agent is not` / `exit status 1` (see
  `/opt/homebrew/var/log/colima.log`), and `KeepAlive` just retries onto the
  same stale state forever. Symptom: the app is unreachable and
  `ssh <host> 'curl -s http://127.0.0.1:8000/health'` fails with curl exit 7,
  while `logs/app.error.log` shows psycopg `port 5432 ... Connection refused`.
  Recovery is a manual clean restart on the host: `colima start`, confirm
  `docker ps` shows `assetmgt-db-1` up on `127.0.0.1:5432`, then
  `launchctl kickstart -k gui/$(id -u)/com.assetmgt.app` and re-check
  `/health`. This is left as a manual runbook, not automated -- a shutdown
  hook to `colima stop` gracefully is unreliable during OS upgrades, and
  auto-recovery here isn't worth the moving parts.
- **When *you* initiate a Mac host reboot/shutdown (not a forced OS upgrade), stop
  Colima yourself first so the VM tears down cleanly and can't leave the stale
  state above.** A normal macOS shutdown ( -> Shut Down, or `sudo shutdown
  -r now`) is already graceful, but it only gives each process a few seconds
  after `SIGTERM` before `SIGKILL`, and the lima/vz guest often needs longer.
  So before rebooting: `ssh <host> 'eval "$(/opt/homebrew/bin/brew shellenv)";
  colima stop'` (waits for a clean guest teardown, no time limit), optionally
  `launchctl bootout gui/$(id -u)/com.assetmgt.app` so the app isn't
  crash-looping against a vanishing DB (it autostarts on next boot), then
  reboot normally -- headless, that's `sudo fdesetup authrestart` (above)
  rather than a plain `shutdown -r now`, so the pre-boot screen never comes
  up. This is the safe path; the manual recovery above is only for reboots
  you couldn't get ahead of.
- **Never run a bare `brew upgrade` on a Mac host -- use
  `./scripts/brew-upgrade.sh`.** A manual one briefly broke the live
  app: `python@3.12` was upgraded (3.12.13_4 -> 3.12.14) while `uvicorn` was
  still running, and Homebrew's cleanup deleted the old Cellar directory out
  from under it. Jinja2 compiles templates lazily, on first render, so the
  first request to a not-yet-rendered template
  (`app/templates/assets_list.html`, via `/assets`) hit a codec lookup
  against files that had just vanished
  (`jinja2.exceptions.TemplateSyntaxError: unicode-escape` in
  `logs/app.error.log`). It self-healed at the next restart -- exactly the
  "briefly broke" shape. The fix isn't "upgrade less" or "pin more
  formulae"; it's never leaving the app running across an upgrade.
  `brew-upgrade.sh` stops the app (`launchctl bootout`, with an `EXIT`
  trap so it always comes back even on failure), upgrades with
  `HOMEBREW_NO_INSTALL_CLEANUP=1` (so nothing gets deleted mid-upgrade),
  restarts, then runs `./scripts/preflight.sh` to verify -- not just a bare
  `/health` check, since preflight also re-imports the venv's dependencies,
  which is what would actually catch a broken interpreter. `colima` is the
  only pinned formula (`brew pin colima`; a dev machine may auto-upgrade
  everything else, but the host stays on deliberate, manual upgrades
  through this script); `python@3.x` is
  deliberately **not** pinned, since that would just forfeit interpreter
  security patches while postponing this same failure mode to whenever it's
  eventually unpinned -- the restart discipline above is the actual fix.
  **This isn't inconsistent with pinning `requirements.txt`'s pip packages
  exactly (below) -- both follow the same rule, applied to two different risk
  shapes.** The rule: freeze whatever would otherwise drift silently and
  *frequently*, with no review step in between; don't freeze something whose
  actual risk was already fixed at the root, since freezing it there only
  costs you patches for nothing. `colima`'s and `python@3.x`'s upgrade path is
  a rare, manual `brew upgrade` -- for `python@3.x` specifically, the real
  failure mode (a running process losing files mid-upgrade) is what
  `brew-upgrade.sh` fixes directly, so pinning the version would be
  treating a symptom. `requirements.txt`'s upgrade path is `pip install -r
  requirements.txt` on **every deploy**, far more frequent and with no test
  gate of its own -- pinning it forces every version change through a
  reviewed Dependabot PR + CI run first, and Dependabot still delivers the
  patches either way, just on a reviewed path instead of an unattended one.
- Post-reboot sluggishness on a Mac host is **not** this app: measured, the app
  process runs ~0.1% CPU/mem and Colima's VM support processes ~0% CPU. What
  actually spikes after an unclean shutdown is macOS's own housekeeping
  (Spotlight reindex, a deferred Time Machine run, Chrome's login-item
  restore, Apple's update/model-catalog daemons) -- see README's "Keeping the
  host responsive". Don't chase this by tuning the app, Colima's `cpu`/
  `memory` allocation, or the launchd agents' priority; there's no measured
  gain there.
- **Two network facts live only in the UniFi console, not in this repo.**
  Both are load-bearing, neither is discoverable from the code, and both
  had to be set by hand (see the read-only API key note below). No literal
  addresses here, per "PII / privacy" -- read them off the console.
  - **The host's LAN address is a DHCP reservation**, not a lease that
    merely happens to be sticky. Three separate things pin that address:
    the deploy ssh alias's `HostName`, the Route 53 A record, and the
    local DNS record below -- so a lease move breaks deploys and the
    dashboard together. One trap when setting it: a client record can
    carry a *disabled* fixed IP belonging to a **different** network
    (e.g. a second interface on another VLAN). Enabling
    "Use Fixed IP" without also correcting the address moves the wired
    interface off the LAN entirely. Set the address first, enable second.
  - **A local DNS record on that same client answers `assets.rohita.com`
    authoritatively.** Its replies carry TTL 0 against the Route 53
    record's 300, which is how you tell which one answered. Because the
    app binds loopback only and Caddy serves the name, this record is what
    keeps the dashboard reachable during an internet outage; without it,
    reaching a machine on your own LAN depends on resolving a public
    record. It shadows nothing -- both point at the same address.
- **`UNIFI_API_KEY` is a read-only admin** (`site_role: readonly`, empty
  `site_permissions`), so every console *write* returns
  `403 api.err.NoPermission`. That is a role restriction, not a CSRF
  problem and not an endpoint quirk -- confirm it with
  `GET /proxy/network/api/s/<site>/self`. Both changes above are therefore
  UI-only. Don't widen this key to automate them: discovery only ever
  reads, and the key lives in the host's `.env`. If write automation is
  ever genuinely needed, create a separate full-admin key and keep it off
  the app host.
- **A stored fixed IP outlives its own toggle, and the console hides it.**
  A UniFi client record keeps `fixed_ip` when "Use Fixed IP" is off, and the
  value is not shown while the toggle is off -- so enabling the toggle
  applies whatever is hidden there. After a network has been renumbered that
  is usually an address on the *wrong* network, which is the mechanism behind
  the trap in the bullet above. It is not confined to one client: most
  records on this site carry a dormant value, a number disagree with where
  the device now lives, and a few addresses are claimed by two records --
  which surfaces only as "already being used by ..." at save time, naming a
  device you never touched. `check-address.sh`, in the user's `unifi-dhcp`
  scripts (outside this repo, same read-only key), reports whether an address
  is claimed, by what, and whether that claim is in force; run it before
  typing an address into the console. Order matters: set the network and the
  address, save, and only then enable the toggle. Then prove the result by
  forcing a DHCP re-acquire on the client and re-reading its interface -- a
  lease that comes back on the same address is proof, and a console that
  agrees with you has already been wrong once.
- **TLS for `assets.rohita.com` comes from ACM's managed ACME endpoint, not
  Let's Encrypt.** `assets.rohita.com` is a public A record in the domain's
  Route 53 hosted zone, pointing at the host's private LAN address --
  nothing outside the LAN can actually reach it, since no port is forwarded,
  but the name still needs a publicly trusted cert for LAN browsers to accept
  it without a per-device CA install (see README's "Reaching it over HTTPS").
  ACM's ACME endpoint has `rohita.com` subdomains pre-approved via a domain
  validation ACM auto-provisioned as a CNAME in the zone, so issuance uses
  `PRE_APPROVED` authorizations -- **no DNS-01 challenge runs per
  issuance/renewal**, and no Route 53 write credentials need to live on the
  host at all (an earlier IAM user, created for a Let's Encrypt dns-01
  approach, is superseded by this and should be deleted once issuance is
  confirmed working). The endpoint's ARN and directory URL, like every other
  AWS identifier for this deployment (account ID, ARNs, zone ID, IAM and
  profile names), live in the private infrastructure repo, not here: this
  repo is public. What the host does need: an external-account-binding
  (EAB) key ID + HMAC key, tied to an IAM role scoped to
  `acm:RequestCertificate` for
  `*.rohita.com` subdomains through ACME, and `acm:RevokeCertificate` for
  ACME-issued certificates only (two statements, because ACM supplies no
  domain key on revocation). Treat the EAB HMAC key like
  `APP_ADMIN_PASSWORD` -- it authorizes issuance for the whole pre-approved
  scope, so it's generated and placed on the host directly, never through an
  AI coding session (see "PII / privacy" for the general secrets-handling
  rule). Certbot on the host requests against the endpoint's directory URL
  with `--eab-kid`/`--eab-hmac-key`; Caddy then serves the resulting
  `fullchain.pem`/`privkey.pem` directly (`scripts/Caddyfile.example`).
  Certificates are 45-day, so **`--issuance-timeout 120`** is required
  (issuance can take up to two minutes and most clients' default timeout is
  shorter) and renewal needs to run roughly monthly -- the
  `assetmgt-certrenew` timer (Linux) or `scripts/com.assetmgt.certrenew.plist`
  (Mac), neither installed by `redeploy.sh` (see above), runs `certbot renew`
  with a `--deploy-hook` (`scripts/certbot-deploy-hook.sh`) that reloads
  Caddy. `rohita.com` has no CAA record; add one pinning Amazon
  issuance (`0 issue "amazon.com"`) only *after* the first certificate is
  issued -- adding it first risks a `CAA_ERROR` on the domain validation.
- **The key must be ECDSA P-384 (`--key-type ecdsa --elliptic-curve
  secp384r1`).** ACM's ACME service rejects all P-256 requests from
  2027-01-06, and browsers reject chains containing a P-256 CA key from
  2027-03-15. Two settings have to agree: the endpoint's
  `AllowedKeyAlgorithms` must include `EC_secp384r1`, and certbot's renewal
  config must say `elliptic_curve = secp384r1`, because `certbot renew`
  replays what is recorded there (and certbot 2.9 defaults to P-256). Both
  were changed on 2026-12-16; `scripts/aws-status.sh` checks the certbot
  setting and the curve of the certificate on disk.
- **What issuance costs, and how not to overpay.** ACME certificates are
  billed separately from ACM's *exportable* public certificates ($7/FQDN):
  the ACME tier is **$1.00 per FQDN, charged at issuance and again at every
  renewal** (first 1k domains/month; wildcards $5). Since the certificates
  are capped at 45 days, the renewal interval is
  `45 - renew_before_expiry`, which makes that one setting the entire cost
  lever:
  - certbot's default (30 days) renews every 15 days -- **$24.33/yr**.
  - `renew_before_expiry = 10 days`, the chosen value, renews
    every 35 days -- **$10.43/yr**, still tolerating a 10-day outage. The
    host is not always up (power cuts, an encrypted disk waiting to be
    unlocked after a restart), so that buffer is not theoretical.
  - The floor is $8.30/yr at a 1-day buffer. Chasing the last $2 trades
    real availability for pennies; don't.
  - **The value lives in certbot's renewal config, and certbot only ever
    writes it there as a commented-out default.** It was missing from
    2026-09-23 to 2026-10-20, so every renewal in that time ran at the
    15-day rate. `scripts/aws-status.sh` didn't catch it, because it read the
    comment as the setting. So `scripts/certbot-renew.sh` now sets
    `RENEW_BEFORE_EXPIRY` before every run (warning in
    `logs/certrenew.error.log` when it had to, and never blocking the
    renewal), and `aws-status.sh` FAILs on any other value. Change the
    window in both, and `tests/test_certbot_renew_script.py` checks they
    agree. A per-service billing alarm on the account backs this up,
    managed outside this repo: at 35 days a calendar month never holds
    two issuances, so a second one in a month means the cadence has drifted.
- **Never run `certbot renew --dry-run` against this endpoint.** ACM's ACME
  service has no staging equivalent, so `--dry-run` performs a real,
  billable issuance and then throws the result away. Verify the renewal
  machinery with plain `certbot renew` instead -- it makes no ACME call at
  all when nothing is due -- and exercise the `--deploy-hook` separately.
  Two other ways to pay twice: re-running `certonly` rather than `renew`
  (it issues unconditionally), and retrying after `--issuance-timeout`
  fires client-side on an issuance the CA actually completed. Check
  `certbot certificates` before any re-run.
- **Adding more names later?** A second FQDN is another $1/renewal; a
  wildcard is $5. Break-even is five subdomains, so name them individually
  until then.
- **Provisioning the EAB (already done, recorded here because the gotchas
  are not discoverable from the code; the binding and role ARNs are in the
  private infrastructure repo).** The binding is tied to an IAM role whose
  trust policy names `acm-acme.amazonaws.com` as principal. ACM's ACME
  service assumes it via STS at issuance time, which is why this has to be a
  *role*: an IAM user has no trust policy and cannot be the target of
  `sts:AssumeRole`. Things that cost time the first time round:
  - **Use an admin profile, not the S3-only one.** Creating the role needs
    IAM write, and `create-acme-external-account-binding` needs
    `iam:PassRole` on the role -- a profile scoped to S3 has neither and
    fails with `AccessDeniedException`. Name the profile; don't rely on
    `default`.
  - **Prefer the IAM Identity Center (SSO) admin profile** (MFA, 12-hour
    credentials, no static key; `aws sso login --profile <admin profile>`
    first). A static admin-equivalent key is kept permanently as a
    break-glass fallback for when the SSO session has lapsed -- not the
    everyday path, and always named explicitly when used.
  - **`create-acme-external-account-binding` returns only ARNs, not
    credentials.** The key ID and MAC key come from a separate call,
    `aws acm get-acme-external-account-binding-credentials
    --acme-external-account-binding-arn <EAB ARN>`, which is re-runnable --
    so the secret is retrievable later and losing the terminal output does
    not mean recreating the binding. Retrieve and place it directly on the
    host; never through an AI coding session.

## Authentication
- `app/auth.py`'s `require_admin` is the only thing between a LAN device and
  the whole dashboard/API (see README's "Running it"). `APP_ADMIN_PASSWORD`
  defaulting to empty is not "auth disabled", it's "any password matches" —
  `secrets.compare_digest("", "")` is `True`. Two layers guard against this
  now: `app/main.py`'s `require_admin_password_configured` startup hook
  refuses to boot if the password is unset or still the `.env.example`
  placeholder `change-me`, and `require_admin` itself denies unconditionally
  on an empty expected password as defence in depth for any entry point that
  skips `main.py`'s startup events (e.g. a test harness importing `app.auth`
  directly). **Don't relax either check** — an empty-password bypass has no
  visible symptom short of someone actually trying it; `/health` still
  reports `{"status": "ok"}`.
- Consequence of the startup guard: a genuinely misconfigured host now
  crash-loops on boot instead of running open. `com.assetmgt.app.plist`'s
  `ThrottleInterval` (60s) exists so that loop doesn't hammer the log at the
  10s `KeepAlive` default — the same Colima-ordering hazard
  `com.assetmgt.backup.plist` already handles by skipping `RunAtLoad`
  entirely, applied differently here because the app agent still needs
  `RunAtLoad` for a normal boot.

## Log rotation
- `logs/app.log`/`logs/app.error.log` are launchd's `StandardOutPath`/
  `StandardErrorPath` for the app service (`scripts/com.assetmgt.app.plist`),
  which means launchd holds an **open `O_APPEND` file descriptor on that
  exact inode** for the life of the process. `scripts/rotate-logs.sh`
  (installed as the separate `com.assetmgt.logrotate` LaunchAgent, see
  README) rotates them by **copy-then-truncate-in-place**, never by
  renaming.
- **Do not rotate these logs with `newsyslog`** (or any rename-based
  rotation) -- moving the live file leaves the running service writing into
  the renamed/archived copy while the newly-created file stays empty until
  the next restart. Logging goes silently dark rather than failing loudly.
  macOS `newsyslog` has no copy-truncate mode (that's a Linux `logrotate`
  feature) -- verified against its man page before writing the custom
  script instead.
- **The app must keep logging to stdout/stderr, never to a file.**
  `app/logging_config.py` configures Python logging with `StreamHandler`s
  only (stdout for `<WARNING`, stderr for `WARNING+`), precisely because
  launchd owns those two files per the above. A `logging.FileHandler`/
  `RotatingFileHandler` pointed at `logs/app.log` would rename-rotate it and
  break launchd's writer exactly as the `newsyslog` hazard describes. If a
  genuinely separate app-owned log file is ever needed, it needs its own
  `rotate_one` line in `scripts/rotate-logs.sh` plus the `.gitignore` +
  rsync-exclude treatment `logs/` already has -- don't just point a handler
  at a new path.
- `LOG_LEVEL` (default `INFO`, code-level in `app/logging_config.py`) sets the
  root level for both the app and the discovery CLI. It's optional and
  excluded from `preflight.sh`'s `.env`-completeness check, so an existing
  `.env` -- including the host's, which `redeploy.sh` doesn't rsync -- won't
  be flagged for lacking it.

## Database backups
- `scripts/backup-db.sh` runs nightly via the `assetmgt-backup` timer
  (Linux) or the `com.assetmgt.backup` LaunchAgent (Mac), dumping Postgres
  to S3 (see README's "Off-site database backups"). `redeploy.sh` installs
  neither: re-run `scripts/install-systemd-units.sh` on Linux; on a Mac a
  change to `scripts/com.assetmgt.backup.plist` needs a manual `launchctl
  unload` → overwrite → `launchctl load` (unload first if a previous version
  is already loaded — `load` alone on an already-loaded label is a no-op).
- **`backups/` is gitignored and excluded from `redeploy.sh`'s rsync,
  exactly like `logs/`.** `redeploy.sh` uses `rsync --delete`; without the
  exclude, every deploy would wipe the host's local dump history and its
  `last-success` freshness marker. If you ever add another host-side state
  directory, give it the same two-line treatment (`.gitignore` +
  `redeploy.sh`'s exclude list) in the same commit that introduces it.
- AWS credentials for the backup job (`BACKUP_S3_BUCKET`,
  `BACKUP_AWS_ACCESS_KEY_ID`, `BACKUP_AWS_SECRET_ACCESS_KEY`,
  `BACKUP_AWS_REGION`) live **in `.env`**, not `~/.aws/credentials`.
  `backup-db.sh` reads them directly via `grep`/`cut` (see the script's
  `_env_var()` helper) rather than sourcing `.env`, specifically to avoid
  exporting every *other* secret in that file into the process for no
  reason.
- **These AWS resources are managed outside this repo** (Terraform in the
  private infrastructure repo): the backup bucket, the backup IAM user and
  its policy, the ACME role and the `assets`/CAA DNS records. Don't change
  them by hand or with the AWS CLI.
- **The backup identity is a dedicated IAM user**, created 2026-09-06. Its
  inline policy is tracked as `scripts/assetmgt-backup-policy.json` carrying
  a `__BUCKET__` placeholder substituted at apply time -- the bucket name is
  an `.env` value and this repo is public, so the same pattern as the
  plists' `__ASSETMGT_DIR__` applies. It grants exactly what the script calls:
  `s3:ListBucket` on the bucket (the monthly-exists check), and
  `s3:PutObject` + `s3:PutObjectRetention` + `s3:GetObject` on `daily/*`
  and `monthly/*`. A put carrying Object Lock params needs **both** of the
  first two -- with `PutObject` alone it fails `AccessDenied` in a way that
  reads like a bucket problem; `GetObject` is for the `head-object` probe
  in the upload retry path. A `aws:SecureTransport` deny makes the
  HTTPS-only property explicit rather than merely the CLI's default.
  **There is deliberately no `s3:DeleteObject`** -- the script never
  deletes in S3, lifecycle does that server-side, so Object Lock is the
  backstop rather than the only thing standing between a leaked credential
  and the backup history. Creating the user needs IAM write, i.e. an
  admin profile: the S3-only profile has none (no
  `iam:CreateUser`/`CreateAccessKey`/`PassRole`), per the TLS section
  above.
- **Switched over 2026-09-07.** The host's `.env` now authenticates as
  the backup user, verified live from the host rather than by simulation:
  `sts get-caller-identity` resolves to the user, `ListBucket` (the monthly
  check) and `GetObject` (the idempotency guard) both succeed, a
  `put-object` carrying `--object-lock-mode COMPLIANCE` lands an object
  holding exactly the retention it asked for, and `DeleteObject` is refused
  with "no identity-based policy allows the s3:DeleteObject action".
- **`head-object` from this identity does not show Object Lock, and that is
  expected.** `ObjectLockMode` / `ObjectLockRetainUntilDate` come back
  `None`, because S3 omits those headers unless the caller holds
  `s3:GetObjectRetention` -- which the backup policy deliberately does
  not grant, since the script never reads retention. The lock is applied
  regardless. Debug retention from a broader profile (the admin profile on
  the dev Mac), never from the host, or you will reasonably conclude Object
  Lock is broken when it is working fine.
- **Testing a switchover the same day is largely a no-op.** If today's
  `daily/` object already exists, `backup-db.sh` hits the head-object
  idempotency guard, refreshes the marker and exits 0 -- exercising
  `GetObject` and nothing else. To prove the write path without waiting for
  the next 03:15 tick, put a few bytes at a throwaway `daily/` key with the
  same `--server-side-encryption`/`--object-lock-*` arguments the script
  uses. It is billed as an object nobody can delete for 30 days, so keep it
  small; the bucket's own lifecycle rule clears it.
- **The older, broadly-scoped S3 profile's access key was rotated on
  2026-09-07** (the old one dated from 2021-11-23 and sat in the previous
  host's `.env` for years; IAM shows one active key, created that day). The
  host doesn't need `~/.aws` at all, since backups read `.env`. On the dev
  Mac `default` resolves to an admin-equivalent key, not that S3 profile,
  so scripts name their profile instead of inheriting `default`.
- `pg_dump`/`pg_restore` always run **inside** the `db` container
  (`docker compose exec -T db sh -c '...'`), never against `DATABASE_URL` —
  its `postgresql+psycopg://` prefix is a SQLAlchemy dialect string, not a
  libpq URI. **The `-T` flag is mandatory** on any `exec` carrying a binary
  dump: without it, Compose may allocate a pseudo-TTY, which performs
  newline translation and silently corrupts the archive.
- Never dump per-table — there's no `ON DELETE CASCADE` anywhere in this
  schema (see "Asset-child tables" below), so FK integrity depends on the
  dump being one transactionally-consistent snapshot.
- Delete protection is enforced by **S3 Object Lock (Compliance mode)**
  rather than by an IAM policy — S3 refuses to delete or overwrite a locked
  object before its retention date regardless of what permissions the caller
  has, which is what makes the history survive even a fully compromised
  host. This is why uploads use `aws s3api put-object --object-lock-mode
  COMPLIANCE --object-lock-retain-until-date ...` rather than `aws s3 cp`,
  which doesn't expose Object Lock at all. **Object Lock can only be enabled
  at bucket *creation*** — it cannot be retrofitted onto an existing bucket,
  and locking an object is a genuine one-way door for its retention period
  (30 days for `daily/`, 186 for `monthly/`), with no override, not even for
  the account owner or AWS support. Don't "simplify" this back to
  `aws s3 sync --delete`.
- **The bucket also carries a default retention of COMPLIANCE / 30 days**,
  set 2026-09-06. Object Lock was *enabled* on the bucket from creation, but
  until then every lock came from the per-object flags above — so an upload
  that omitted them would have landed **unlocked**, and an unlocked object is
  deletable by anything holding `s3:DeleteObject` (the broad S3 profile
  still does).
  The default closes that fail-open gap without changing current behaviour:
  the script's explicit values still win where it sets them, `daily/` at the
  same 30 days and `monthly/` overriding upward to 186. The cost is that
  **every** object written to this bucket from now on is undeletable for at
  least 30 days — stray and mistaken ones included, with no override for
  anyone — so don't point test uploads at it. Removing the rule later stops
  *future* objects being auto-locked; it does not unlock anything already
  locked.
- Retention is age-based (S3 Lifecycle deletes what Object Lock's retention
  has already released — the two work together, not against each other),
  which means **a silently failing job loses the entire backup history
  within that window** rather than just going stale. That's why the
  `backups/last-success` marker, the Summary page's "Since last DB backup"
  card, and `/health`'s `backup_stale` field exist — don't remove them as
  noise, they're the thing that would surface exactly this failure mode.
- The full rebuild-a-host runbook lives in README's "Installing on a new
  Mac", not here. The one ordering constraint worth repeating: on a fresh
  clone, restore the dump into the empty database `docker compose up -d`
  creates, *then* `alembic upgrade head` — never the other way around, since
  the dump carries its own `alembic_version`.
- `logs/` is tracked in git via `logs/*` + `!logs/.gitkeep` in `.gitignore`
  plus a committed empty `logs/.gitkeep` — a plain `logs/` entry excludes the
  directory itself, which means a `!logs/.gitkeep` negation can't re-include
  anything inside it (verified with `git check-ignore -v`). This exists
  because `logs/` used to be entirely gitignored with nothing tracked, so it
  didn't exist after a fresh clone — and launchd cannot create a log file's
  parent directory, so all three plists' `StandardOutPath`/`StandardErrorPath`
  had nowhere to write. Worst case was `scripts/rotate-logs.sh`'s own
  `cd .../logs` under `set -e` failing immediately, with its failure's only
  output channel being a file inside the directory that didn't exist.
  `backups/` stays fully gitignored — `backup-db.sh` already does its own
  `mkdir -p backups`, so it doesn't need this treatment.
- `scripts/preflight.sh` is a one-command doctor for exactly this class of
  problem: toolchain/Homebrew-prefix mismatches, wrong Python version,
  missing `.venv`/`logs/`, `.env` drift against `.env.example`, Postgres/
  migration state, and unsubstituted `__ASSETMGT_DIR__` placeholders in
  installed plists. It never prints a secret's value, only whether one is
  set — read `.env` the same grep/cut way `backup-db.sh`'s `_env_var()` does
  if you extend it, not by sourcing the file. Deliberately has no `set -e`:
  its job is to report every problem in one pass, not stop at the first.
- `scripts/aws-status.sh` is the same idea for the AWS-side state --
  backups, certificate, renewal wiring, DNS -- and shares preflight's
  contract (no `set -e`, ok/WARN/FAIL, exit 1 on FAIL, never prints a
  secret). Unlike preflight it is **not** host-local: it runs from the dev
  Mac and reaches the host over ssh in a single round trip, because the two
  halves need different credentials (the host's `.env` for S3, the dev
  Mac's profile for Route 53/IAM -- the host has no AWS credential of its
  own). Its reason for existing is the last TLS check: comparing the
  certificate Caddy *serves* against the one on disk. A renewal that
  succeeds while the `--deploy-hook` fails to reload Caddy leaves every
  file-based check green while clients get the stale certificate, and with
  no staging endpoint to rehearse against (see the TLS section), the first
  real renewal is unrehearsed. Two of its checks exist because they were
  wrong first: listing bare `daily/` reported a one-off permission-probe
  object as the newest backup, and comparing an absent A record against a
  name that resolves nowhere reported `ok`, two empty strings being equal.
  Both are pinned in `tests/test_aws_status_script.py` -- a status check
  that wrongly reports `ok` is worse than no check, because it ends the
  investigation.

## Dates and timestamps

- **Every datetime/date column in the schema is naive, storing UTC by
  convention — not timezone-aware.** No `timezone=True` anywhere, in either
  `app/models.py` or any migration. This is deliberate, not an oversight:
  `app/template_filters.py`'s `localdt` filter docstring says outright
  "Renders a naive UTC datetime (as stored in the DB) in local time," and
  `discovery/cve_enrich.py` explicitly strips tzinfo off NVD's
  timezone-aware dates on ingest to normalize into this same contract.
- **Always get "now" from `app/clock.py`'s `utcnow_naive()`, never
  `datetime.utcnow()` directly.** `datetime.utcnow()` is deprecated since
  Python 3.12 — it was the source of a deprecation warning on every single
  row insert before this existed. `utcnow_naive()` returns the identical
  naive-UTC value, just via the non-deprecated `datetime.now(UTC)` call,
  stripped back to naive.
- **Do not switch any column to `timezone=True`, or any call site to a
  timezone-aware datetime, without treating it as its own reviewed
  migration.** It isn't safe to do piecemeal: several places compare an
  in-process "now" against a value just read back from Postgres —
  `app/routers/dashboard.py`'s summary/findings pages,
  `app/backup_status.py`'s staleness check, `findings_list.html`'s overdue
  check — and mixing an aware value into any one of those raises
  `TypeError: can't subtract offset-naive and offset-aware datetimes` at
  request time. Separately, psycopg3 applies the Postgres session's
  `TimeZone` setting when writing an aware value into a naive column, which
  can silently shift the stored wall-clock time — a risk the test suite
  cannot catch, since it runs against in-memory SQLite (built from
  `SQLModel.metadata`, not the real migrations), whose bind processor drops
  tzinfo instead of applying any timezone conversion.
- `ruff.toml` reflects this: it selects `DTZ003` (the deprecated
  `datetime.utcnow()` call) individually rather than the whole `DTZ` family,
  since the rest of that family (`date.today()`, `strptime` without `%z`,
  a `datetime.max` sort sentinel) is *correct* under the naive-UTC
  convention, not debt.

## Money and valuation

- **All money is GBP and `Numeric(12, 2)`.** There is no `currency` column
  and no multi-currency support — `£` is hardcoded in
  `app/template_filters.py`'s `money` filter and the `/valuables.csv` header,
  and both money parsers (`app/routers/dashboard.py`'s `_parse_money_field`
  and `app/assistant.py`'s `_coerce_proposal_value`) *strip* a leading
  `£`/`$`/`€` and store the number as-is. A `$` amount is therefore recorded
  as if it were GBP. Keep amounts in GBP; adding real currency support is its
  own piece of work, not something to fold into a money change.
- **Use `Decimal` end to end, never `float`, for stored amounts**, and
  quantize with an explicit rounding mode (`ROUND_HALF_UP` is what the app
  uses). The one deliberate exception is `app/valuation.py`, which drops into
  `float` *only* for the `(1 + drift) ** years` growth factor — `Decimal`
  has no fractional power — then returns to `Decimal` immediately so all
  actual money arithmetic and rounding stay exact.
- **`Asset.replacement_value` is the insurance figure, and it can be either
  hand-entered or rule-derived — there is no column recording which.** The
  `revalue` command (`discovery/cli.py` → `discovery/revaluation.py`, logic in
  `app/valuation.py`) backfills it new-for-old and recomputes on every run,
  overwriting manual values. What makes that safe is the audit trail, not a
  flag: every write leaves an `AssetNote(author="valuation")` with the old →
  new figures, so a hand-set value the rule overwrote is always recoverable
  from the asset timeline. If you change the valuation rule, that note is the
  only record of what prior runs produced — don't remove it.
- **The valuation basis is new-for-old, deliberately not depreciated** — see
  README's "Replacement values" for the reasoning (the average clause). If
  someone asks for depreciated/indemnity figures, that's a *second* basis, not
  a change to this one; the existing column is the sum-insured number.
- **`revalue` is not a discovery collector**, even though it lives under
  `discovery/` (that package owns the only CLI entry point). It must **not**
  open a `DiscoveryRun` via `_tracked_run()` — that would pollute the
  dashboard's discovery history with a run that scanned nothing.
- **Tests assert on `Decimal` inputs directly, not values read back from the
  DB.** The suite's in-memory SQLite doesn't handle `Numeric` natively (same
  class of divergence as the datetime note above), so round-tripping a money
  value through it isn't a faithful test — see `tests/test_valuation.py`.

## Tests

- `tests/` holds a `pytest` suite (33 files, 700+ tests) covering asset
  cascade deletion, the investigation assistant's tool loop and proposal
  handling, backup-status labeling, device correlation/linking, dashboard
  helpers, hostname/vendor normalization, route-level behaviour over a real
  `TestClient` (template rendering, CSV export, discovery-trigger
  concurrency guards), that every router actually has `require_admin`/
  `require_same_origin` wired in (not just that the callables exist), and
  the probe registry's dispatch rules. Run it with `.venv/bin/pytest -q`
  (or `pytest -q` once the venv is activated).
- **The suite runs against in-memory SQLite** (`tests/conftest.py`'s
  `engine` fixture, schema built from `SQLModel.metadata`), never against
  Postgres, and **no test executes any of the migrations in
  `migrations/versions/`.** That's a deliberate speed/isolation trade — see
  the SQLite/`Numeric` note above and the "Dates and timestamps" section for
  the two known consequences — not an oversight to "fix" by pointing
  `tests/` at Postgres. A migration only actually runs for the first time
  when `scripts/redeploy.sh` applies it to the host's live database.
- **Coverage is measured and gated, via `.coveragerc`** (`branch = True`;
  `source = app, discovery, probes`; `fail_under` set as a ratchet just
  below the measured total, not a target — raise it when the total moves
  up, don't lower it to make a PR pass). CI runs `coverage run -m pytest -q`
  then `coverage report` as two separate steps (see `.github/workflows/ci.yml`)
  so a red X unambiguously means either "a test broke" or "coverage dropped",
  never both at once.
- `requirements.txt`/`requirements-dev.txt` are hash-locked lockfiles
  generated with `uv pip compile --universal` (not bare pip-compile --
  compiling on this arm64 Mac without `--universal` once silently dropped
  SQLAlchemy's platform-gated `greenlet` dependency, which then failed
  `--require-hashes` on CI's x86_64 Linux runner) from
  `requirements.in`/`requirements-dev.in` (the files a human edits -- exact
  `==` pins, never floors). `redeploy.sh` and CI install with
  `--require-hashes`. This reverses an earlier decision to
  stop at exact top-level pins: that reasoning assumed exact pins removed
  the drift risk, but they only pin the ~13 direct packages -- the ~35
  transitives behind them (uvicorn's `[standard]` extras, anthropic's
  `httpx2`, ...) still floated, and were being installed unverified on the
  host on every deploy. The costs that decision cited are gone or automated:
  Dependabot regenerates a lock itself when it sees the `.in` files, and
  `--require-hashes` is a one-word change in `redeploy.sh`. See
  CONTRIBUTING.md's "Dependencies" for the regenerate command, and the
  brew-upgrade bullet above for why this isn't inconsistent with leaving
  `python@3.x` itself unpinned -- same rule, two different risk shapes. CI
  also runs `pip-audit` against the lock on every push and weekly.
- Dependencies are in `requirements-dev.txt`, not `requirements.txt` —
  `scripts/redeploy.sh` only installs the latter, so a *fresh* checkout
  anywhere (including the host) starts without pytest. One-time setup on a
  checkout that lacks it: `pip install -r requirements-dev.txt`
  inside `.venv`.
- Both `scripts/hooks/pre-push` and `scripts/preflight.sh` run the suite if
  `.venv/bin/pytest` exists: pre-push blocks the push on a failing suite the
  same way it blocks on `check-pii.sh`; preflight reports pass/fail
  alongside its other checks. In both, a *missing* pytest is a warning, not
  a failure — it's expected on any checkout that hasn't run the one-time
  setup above — but a suite that's installed and failing blocks the push,
  on any checkout that has pytest installed.
- **Both scripts also enforce the coverage floor, not just a bare pytest
  run**, when `.venv/bin/coverage` exists: `coverage run -m pytest -q` then
  `coverage report`, so a drop below `.coveragerc`'s `fail_under` blocks the
  push the same way a failing test does — CI's gate, reproducible locally.
  Same WARN-if-missing/FAIL-if-failing split as pytest itself; `coverage` is
  pinned in `requirements-dev.txt` alongside pytest, so the one-time
  `pip install -r requirements-dev.txt` setup covers both. Both scripts run
  it from the repo root explicitly (`cd`, or preflight's existing top-level
  `cd "$REPO_DIR"`) rather than trusting the invoking process's cwd — unlike
  `--rcfile`, `.coveragerc`'s `source =` paths are resolved relative to the
  *current working directory*, not the rcfile's location, so an unexpected
  cwd would silently measure the wrong files.
- Both scripts also run `ruff check` (see `ruff.toml`) under the identical
  WARN-if-missing/FAIL-if-failing split — same `requirements-dev.txt`
  tooling, same reasoning. `--cache-dir` is passed explicitly in both,
  rather than left to ruff's default (relative to the invoking process's
  cwd, not the repo) — confirmed by hand that an absolute-path invocation
  from an unexpected cwd otherwise errors trying to create the cache
  somewhere it can't write.

## Git / GitHub
- This repo has its own git identity, scoped locally (not global): commits
  are authored as `rohitafish <25867278+rohitafish@users.noreply.github.com>`,
  not the user's real name — keep it that way for anything pushed publicly.
  **This scoping only protects commits made *inside* this checkout.** The
  dev machine's *global* git identity is deliberately left unset (that's
  the whole point of scoping it locally instead), so any OTHER clone —
  e.g. a scratch clone of the wiki repo (see "Documentation" below) —
  silently falls back to git's username+hostname auto-detection instead of
  erroring, unless that clone's identity is set explicitly. This isn't
  hypothetical: it's exactly how a real name + hostname ended up in a
  wiki commit on 2026-08-28, fixed by force-pushing a corrected, correctly
  signed commit over it (GitHub can still keep the original object
  reachable by its raw SHA for a while after — no further fix available
  short of contacting GitHub Support). `scripts/publish-wiki.sh` is what
  now sets the wiki clone's identity correctly — use it rather than a
  manual clone. Separately, `user.useConfigOnly=true` is set in this
  machine's *global* git config, so *any* repo with no identity configured
  (local or global) now fails the commit outright instead of guessing —
  a second, independent backstop for exactly this failure mode.
- Remote: `origin` → `https://github.com/rohitafish/home-asset-manager` — the
  canonical repo. (The original repo, `rohitafish/assetmgt`, was renamed to
  `assetmgt-archive` and kept private as a full-history backup when this repo
  was started fresh from a clean baseline; never publish or push to it. This
  repo was itself deleted and recreated under the same name on 2026-09-12
  with a rewritten history -- see "PII / privacy".)
- Commits are SSH-signed, scoped locally to this repo (not `--global`, so it
  doesn't affect other projects on this machine): `gpg.format=ssh`,
  `user.signingkey` points at a dedicated key
  (`~/.ssh/id_ed25519_git_signing`, distinct from the host access key —
  different purpose, kept separate so rotating one never touches the other),
  `commit.gpgsign=true`. This doesn't add friction for external contributors:
  branch protection requires every outside change to land via a squash-merged
  PR, and GitHub signs the resulting merge commit itself regardless of
  whether the contributor's own commits were signed.
- Signing is also enforced server-side: a second ruleset,
  `require-signed-commits`, requires `main` to only ever accept commits with
  a verified signature — **no bypass actor**, so this applies even to the
  repo owner, on any machine. Deliberately a separate ruleset from
  `protect-main` rather than a rule added to it, because `protect-main`'s
  Admin-role bypass would otherwise silently cover this too and make it a
  no-op for direct pushes. Confirmed by testing both directions: an unsigned
  push is rejected outright (`GH013: ... Commits must have verified
  signatures`), a signed one goes through normally.
- Three rulesets total, split deliberately by whether the repo owner should
  be able to bypass them:
  - `protect-main` (`pull_request`, `required_status_checks`) — **Admin-role
    bypass, always.** Kept bypassable on purpose: `required_approving_review_count`
    is 0, so the PR rule buys no actual review on a solo repo, only ceremony;
    CI already runs on `push: [main]` too, so a direct push still gets
    checked, just after the fact instead of blocking it. This is where an
    external contributor's PR is enforced — see "Submitting a change" in
    CONTRIBUTING.md — since only the owner has the bypass.
  - `require-signed-commits` (`required_signatures`) and
    `protect-main-history` (`deletion`, `non_fast_forward`) — **no bypass
    actor, for anyone.** Both guard something with no undo: an unsigned
    commit landing on `main`, or `main`'s history itself being force-pushed
    or the branch deleted outright. `deletion`/`non_fast_forward` used to
    live in `protect-main` with everything else, which made them silently
    advisory for the owner via the same bypass that makes the PR rule
    convenient to skip — split out once that was noticed, since "the admin
    can still destroy history" is exactly the wrong property for a repo
    whose own history is the product of a PII rewrite. Confirmed by testing
    both directions: `git push --force-with-lease` to `main` is rejected
    outright, a normal push still goes through without a PR (the
    `protect-main` bypass above still applies to it).
- **Repo-level security settings** (`Settings` → `Code security`, or the
  equivalent `gh api repos/.../...` calls): private vulnerability reporting is
  **on** — `SECURITY.md` points reporters at GitHub's "Report a vulnerability"
  button, so this has to be enabled for that button to actually exist.
  `sha_pinning_required` is **on** for Actions, and both workflow steps in
  `ci.yml` are pinned to a commit SHA (with a trailing `# vX.Y.Z` comment for
  readability) rather than a mutable tag like `@v7` — Dependabot updates SHA
  pins the same way it updates version tags, so this doesn't add a manual step.
  Secret scanning's two extra toggles (`secret_scanning_non_provider_patterns`,
  generic/non-provider secret patterns; `secret_scanning_validity_checks`,
  whether a found token is still live) do **not** turn on via the API for this
  repo — `PATCH .../repos/{owner}/{repo}` returns `200 OK` but silently leaves
  both `disabled`. Confirmed via the Settings UI why: the account is on
  **GitHub Free** ($0/month, no paid add-ons — `github.com/settings/billing`),
  and neither the repo's own Advanced Security page nor the account-wide
  `github.com/settings/security_analysis` page exposes a control for either
  feature at all — the only two secret-scanning toggles that exist anywhere
  are "Secret Protection" and "Push protection", both already on. Not a bug
  or an API gap; these two simply aren't offered outside a paid tier, and
  there's nothing further to do here short of paying for it.
- **Auto-merge is allowed** (`allow_auto_merge`, turned on 2026-11-22;
  `Settings` → `General` → "Allow auto-merge", or
  `gh api -X PATCH repos/<owner>/<repo> -F allow_auto_merge=true`). It only
  makes the option available: nothing merges by itself until a PR is
  explicitly set to auto-merge (`gh pr merge <n> --auto --squash`, or the
  PR page's button), and GitHub then merges it once every required status
  check on `protect-main` is green. A failing or still-running check holds
  it. Squash and merge commits are both allowed. Use **squash** when a PR's
  intermediate commits shouldn't land on `main` -- e.g. a commit later
  corrected for carrying real values (see "PII / privacy"): a squash lands
  only the final tree, though the original commits stay reachable through
  the PR on GitHub. Only set a PR to auto-merge when someone has decided it
  should merge; it doesn't replace that decision.
- Committing after a verified fix/feature (tested locally, deployed, spot-checked
  on the host) is the norm for this project — no need to ask first. Pushing to
  GitHub is different: only push when explicitly asked, never proactively just
  because a commit was made.
- **Before any push, run `scripts/check-pii.sh` (or let the installed
  pre-push hook do it)** — see "PII / privacy" below. This is not optional
  diligence, it's a hard blocker: two real leaks already happened before
  this existed.
- **The host also has its own git repo, as of 2026-08-02** (fetch-only) —
  before that, `~/claudecode/assetmgt` there was a plain directory kept in
  sync purely by `redeploy.sh`'s rsync, so an entire local-only Claude
  session's work once lived nowhere but that one unversioned checkout. It
  authenticates to `origin` over SSH with a dedicated, repo-scoped,
  **read-only** deploy key (`~/.ssh/id_ed25519_assetmgt_deploy`, wired in via
  that repo's local `core.sshCommand`, not `~/.ssh/config` — doesn't affect
  any other SSH usage on that machine) — deliberately not a copy of any
  dev-machine credential, which would carry far more scope than a server
  needs. `redeploy.sh` still does the actual deploying via rsync, and
  right after commits the just-deployed working tree onto a local-only
  `deployed` branch on the host (`git checkout -B deployed && git add -A &&
  git commit --allow-empty`). It used to `git reset --mixed origin/main`
  instead, but that only tells the truth when the dev machine's `HEAD` equals
  `origin/main` *and* the deployed files match that commit — neither is
  guaranteed (unpushed local commits; a deploy of uncommitted work), and when
  it's wrong the host reports a clean tree that doesn't match what's actually
  running. Committing the real tree is truthful either way, and (because
  `add -A` respects `.gitignore`) leaves `.env`/`devices/`/`.pii-denylist`
  untracked. This is what stops the host's checkout from silently going stale
  again like the pre-2026-08-02 plain-directory setup did: every redeploy now
  keeps the host's git state truthful about what's actually running there, so
  after a deploy a dirty `git status` on the host means a real, unexpected
  edit made *on the host* — not routine deploy noise. `redeploy.sh` refuses to
  proceed when it sees one (see "Editing on the host" below). See
  `redeploy.sh`'s `--exclude='.git'` comment for why the rsync and the git
  commit don't collide with each other.
- **Editing on the host, and getting the work back.** Editing directly on the
  host is fine — it's where the real data and the live service are, so it's the
  natural place to debug against them. But the host's deploy key is
  **read-only by design**, so it can commit locally but never push, and the
  direction of truth stays dev machine → host: work becomes permanent only by
  carrying the diff back to a dev machine. `redeploy.sh` enforces this from the
  dev-machine side — it **aborts before rsync if the host's tree is dirty**
  (rather than silently overwriting it with `--delete`) and tells you to
  back-port first:
  ```bash
  ssh mint 'cd ~/claudecode/assetmgt && git diff' > /tmp/host-fix.patch
  git apply /tmp/host-fix.patch      # on the dev machine (git apply -3 if it's moved on)
  ```
  Then commit and push from the dev machine, where the pre-push hook runs, and
  redeploy. `ALLOW_DIRTY_DEPLOY=1 ./scripts/redeploy.sh` overrides the abort and
  **discards** the host's edits — only reach for it when you're sure they're
  disposable. `redeploy.sh` also refuses to run *on* the host itself (it
  compares `hostname -s` on both ends), since a self-deploy would rsync the
  repo onto itself.

## PII / privacy
- **Three scanners, two layers, and why both are needed.** Credential
  *shapes* (API keys, tokens, private keys) are caught by gitleaks
  (`.gitleaks.toml`; the pre-commit and pre-push hooks, and the `secrets`
  CI job) and by GitHub's own secret scanning with push protection; a
  monthly TruffleHog workflow verifies any candidate against its provider.
  This household's *identifiers* -- MAC addresses, device serials, names --
  are caught only by `scripts/check-pii.sh` with the gitignored
  `.pii-denylist`, because a real MAC and a fabricated one are the same
  shape: measured 2026-09-12, gitleaks with default rules found nothing in
  126 commits that contained a real serial and three real MACs, and with
  MAC/serial patterns added it found 154 hits of which about five were
  real. Both layers run at commit time (`pre-commit`, on the index via
  `check-pii.sh --staged`) and at push time (`pre-push`, on the outgoing
  range). Install both hooks on every dev machine:
  `for h in pre-commit pre-push; do cp scripts/hooks/$h .git/hooks/$h && chmod +x .git/hooks/$h; done`,
  and `brew install gitleaks` -- the hooks fail closed without it.
- **`color.ui = always` in a gitconfig breaks scanners silently.** gitleaks
  parses `git log -p`; with colour forced on it scans zero commits and
  prints "no leaks found" (confirmed 2026-09-12 on the dev Mac, which had
  it set). The hooks force `color.ui=false` for their child git, and the
  dev Mac's global setting is now `auto`; keep it that way, and treat "0
  commits scanned" from a history scan as a failure, not a pass (the
  pre-commit hook's staged scan legitimately reports 0 commits and a byte
  count instead -- it is scanning the index, not commits).
- **`.pii-denylist` is kept in step with the live inventory by
  `scripts/pii-denylist-sync.sh`**, which `redeploy.sh` runs on every deploy
  (and which you can run by hand, `--dry-run` to preview). It pulls every
  interface MAC, serial number and owner/custodian name from the host's
  Postgres, plus the household-name keys from the host's `.env`, into a
  marked block at the end of the file; your own lines above the marker are
  never touched, the block is replaced whole, and nothing is ever printed
  but counts -- including how many pulled values already sit in git
  history (still added, unlike gmail_labels' sync, which refuses those:
  an identifier already in history is a leak that has happened, and a
  future commit carrying it must still FAIL; the script header has the
  reasoning). Before it existed (2026-09-12) the file knew 1 of 56 MACs,
  and real MACs reached GitHub in a test file that same morning. Asset
  hostnames, model numbers and private IPs are deliberately not pulled --
  too many are generic and would collide with the docs' illustrative values.
  The exception (since 2026-11-22) is each computer's own OS hostname from
  the software inventory (`softwarehost.hostname`): those are often
  specific, so they are pulled unless the tracked tree already uses one as
  a word (a generic name like the deploy alias), which is skipped and
  counted.
- **The denylist re-syncs itself before a push when it's stale.** The sync
  stamps its block (`# last synced: <date> from <host>`), and
  `scripts/hooks/pre-push` re-runs it when that stamp is more than
  `PII_DENYLIST_MAX_AGE_DAYS` (default 7) old or missing -- so weeks
  without a deploy no longer mean weeks of new devices the check doesn't
  know. If the host can't be reached the hook warns and scans with the
  existing list rather than blocking (a push from away shouldn't need
  `--no-verify`). Re-copy the hook after changing it (install step below).
- **Tests, examples and docs use invented values only** --
  `00:1a:2b:3c:4d:xx`-style MACs, `C02FAKE...` serials, `example-*` names,
  `9.9.9` versions, `OSV-2099-0001` IDs -- never real ones "because they're
  handy", and never output copied from a real machine, collection or the
  live database. **The denylist cannot catch that class**: it only knows
  identifiers, and a host's package versions, an open vulnerability on it,
  install timestamps or an asset id are not identifiers. That is what
  happened on 2026-11-22 (the software inventory's first test fixtures,
  replaced with invented ones before the PR was squash-merged). So before
  committing, read the diff's added lines (`git diff --cached | grep '^+'`)
  for anything that came from a real source; the check is the backstop,
  not the review.
- Real personal data has leaked into this repo twice: household names,
  a real hostname/LAN IP, and an SSH key filename sat in git history for
  weeks after a commit *scrubbed the current files* without rewriting
  history (so the originals were still fully recoverable from earlier
  commits); separately, real names were reused as "illustrative examples"
  in a later, unrelated commit's comments, since the original cleanup pass
  was a one-off manual review, not a repeatable check. Both are now fixed
  (history rewritten with `git filter-repo`, current-tree comments
  corrected) — this section is what stops a third occurrence.
- **`.pii-denylist`** (repo root, gitignored, dev-machine-only) holds the
  exact real values that must never appear in a commit again — one literal
  string per line. This is the one sanctioned place for them, same logic as
  `.env` for secrets. Add a line any time you learn another real personal
  detail (a name, a hostname, an address) — the check picks it up
  automatically, no code change needed.
- **The repository was deleted and recreated on 2026-09-12.** Four device
  identifiers (a MAC address and serials, in two test files, none at HEAD)
  had sat in commits public since 2026-08-18. Rewriting in place was ruled
  out: this branch requires signed commits, which a rewrite strips, and a
  force-push would not have removed the old commits from GitHub anyway
  (they stay reachable by SHA until Support garbage-collects them, and
  closed PRs pin them). So the public repo was deleted and recreated under
  the same name from a `git filter-repo --replace-text` copy of its
  history, re-signed with a root rebase: 121 commits, every subject, tree,
  merge, author and date preserved, only the 112 trees that carried the
  values changed, every signature fresh. No commit in this repository has
  ever carried those values. `check-pii.sh` still understands a tracked
  `.pii-baseline` (exact `<sha> <path>` locations, never values, reported
  as one counted WARN, `--verbose` to list) should the situation recur --
  but there is none now, and the order of preference is: prevent it with
  the hooks, then recreate, and only then baseline.
  **Never add an entry to silence a new finding** -- a new finding means
  the value has not been published yet, which is the case actually worth
  blocking on. Because a commit's sha derives from its content, the same
  value in any later commit still FAILs: the file can exempt the past, not
  the future. `--full` flags entries that match nothing; prune those.
- **`devices/`** (repo root, gitignored) holds vendor-account exports used by
  `discovery/account_import.py` (see README's "Vendor account import") —
  screenshots/PDFs from Amazon/Sonos and the transcribed `accounts.json`,
  which is nothing but real serials, room names and purchase dates. It's
  gitignored the same way `.env`/`.pii-denylist` are, but unlike those two,
  `scripts/redeploy.sh` still rsyncs `accounts.json` to the host on purpose —
  the import needs a copy of the data there. Everything else in `devices/`
  stays on the dev machine: the host has no use for the source documents.
  rsync leaves excluded files alone, so any copied by an earlier deploy have
  to be removed from the host by hand. Add any serial you transcribe into it to
  `.pii-denylist` too, same as any other real value.
- **Sonos serials are stored canonicalized** (uppercase, no separators —
  e.g. `AABBCCDDEEFF1`, fabricated), because a Sonos serial is just the
  player's MAC plus one check character, but the two places this app reads
  one from used to print it differently: the local API (`probes/sonos_api.py`,
  via `discovery/sonos_household.py`) as `AA-BB-CC-DD-EE-FF:1`, the Sonos
  account page/`devices/accounts.json` (via `discovery/account_import.py`) as
  `AABBCCDDEEFF1`. Whichever collector ran last used to win, and
  `account_import.plan_changes` re-planned the same "change" on every run
  comparing the two spellings as raw strings. `probes/sonos_api.py`'s
  `normalize_sonos_serial` is the single place that now canonicalizes —
  called from both `parse_device_description`/`parse_status_zp` (local API)
  and `discovery/account_import.py`'s `load_account_file` (account import) —
  mirroring `discovery/normalize.py`'s `normalize_mac` for MACs themselves,
  which this deliberately does not touch (MACs stay colon-separated,
  lowercase, exactly as before). A one-off migration backfilled the rows
  written before this existed; transcribe any new Sonos serial into
  `devices/accounts.json` in the canonical form so it doesn't need to rely on
  that normalization pass.
- **`scripts/check-pii.sh` is a shared engine**, byte-identical in this repo
  and in `gmail_labels`; everything repo-specific lives in
  `scripts/check-pii.conf` beside it (the doc pointer, which paths must never
  be tracked, the IP allowlist, whether the UK-identifier and office-file
  rules apply, and the sibling's path). Move it between the repos with
  `scripts/sync-check-pii.sh` — never by hand — and run **both** suites after
  an engine change. `tests/test_check_pii_shared.py` fails while the copies
  differ, on a machine that has both. This replaced two hand-synced copies
  after three fixes reached one repo and not the other, one of them a silent
  false-clean (a range git could not resolve reported "nothing to check",
  exit 0) that stood for two days.
- **The engine** checks denylist terms (case-insensitive
  literal by default, `w:` for whole-word and `W:` for case-sensitive
  whole-word, plus a hex-normalised pass so a MAC matches whatever its
  separators or length — the literal pass alone once missed a real device
  MAC written a different way) across both file **trees** and commit
  **messages** (the tree-only rules once let real names in messages slip
  past a "clean" `--full`), plus generic structural patterns (emails, GPS
  coordinates, non-private IPs, SSN-like numbers) as defense in depth. Two
  modes: default (commits about to be pushed) and `--full` (the entire
  tracked tree and every commit reachable from any ref — rerun this after
  adding to the denylist, or any time you want a full audit, not just at
  push time). Every rule is one batched `git grep` (or `git log --grep`)
  over all the trees in range at once, so `--full` takes about 20 s on
  this history; until 2026-09-12 it ran one git process per commit per
  term, and `--full` ran for minutes, which is the kind of slow that gets
  bypassed with `--no-verify`. Keep it that way: never reintroduce a
  per-commit loop.
  All of these — a denylist hit, email, GPS, SSN, and the secret rules
  below — are a **FAIL** and block the push; a non-private IP is only a
  **WARN** and does not. It echoes the matched text for the PII rules (the
  match *is* the thing that shouldn't be there, and seeing it is how you
  find it), but the secret rules deliberately **never print the value** — a
  leaked credential in scrollback or a CI log is a second copy of the thing
  we're containing, so they report a key name and a location only.
- **Secret detection (three rules, all FAIL).** `check-pii.sh` also catches
  live credentials, a different threat from PII: (a) vendor-prefixed key
  formats (`sk-ant-…`, `sk-or-v1-…`, `AKIA…`, `ghp_…`, GitHub PATs, Slack
  `xox…`, Google `AIza…`, PEM `PRIVATE KEY` headers) by shape; (b) **this
  machine's own** secret and structured-PII values, read from the gitignored
  `.env` and literal-grepped against history — scoped to keys whose *name*
  looks sensitive (`*API_KEY*`/`*PASSWORD*`/`*SECRET*`/`*TOKEN*`/
  `*ACCESS_KEY*`/`*SUBNET*`/`*BASE_URL*`), over 12 chars, and not already
  published in `.env.example`; and (c) a tracked `.env`/`.env.local`/
  `.env.*` file at all (i.e. someone ran `git add -f .env`). Rule (b) is
  machine-scoped: it only knows *this* box's `.env`, so a secret that lives
  only on the host isn't a needle here — reconcile with
  `scripts/env-structure.sh` (below). Household *names* (`DEFAULT_OWNER`,
  `SECONDARY_OWNER_NAME`) are deliberately **not** auto-scanned — a first
  name collides with ordinary prose (the "chase" verb-vs-name problem that
  retired the machine-wide guardrail); put those in `.pii-denylist`, where a
  human vets them. There is deliberately **no** generic `KEY=value` keyword
  rule — it false-positives on the README's documented `export …=$(grep …
  .env)` recipes and `docker-compose.yml`'s local password, and an
  unsuppressable permanent WARN just trains people to ignore the check.
- **`scripts/env-structure.sh`** replicates `.env` *structure* — key names,
  order, and `.env.example`'s comment blocks — across a dev machine, the
  host, and the tracked template, **without ever moving a value** (values
  are never read into the template, sent over ssh, or printed; the remote is
  queried for key *names* only and re-validated locally). Default is a
  three-way presence report; `--write-example` regenerates the template,
  preserving it byte-for-byte for keys it already documents and appending an
  empty `KEY=` + `TODO` for any new key, then refusing to write if a safety
  re-parse finds anything that isn't template-verbatim or a bare `KEY=`.
  This is the supported way to notice and close host-vs-template drift, since
  `redeploy.sh` never syncs `.env`.
- **`PII_IP_ALLOWLIST`** (in `scripts/check-pii.conf`, since the engine
  itself must stay repo-neutral — and must carry no such literal of its own,
  or it reports itself in every repo that vendors it) suppresses dotted-quad
  strings
  confirmed *not* to be IP addresses — the Sonos test fixture's
  `<hardwareVersion>`, which the pattern can't tell from an address, plus a
  few reserved or well-known public addresses used deliberately as test
  fixtures (Google Public DNS, RFC 5737 TEST-NET-3). Without it that WARN
  re-fires on every push touching the file forever, and a warning people
  learn to scroll past is exactly how a real one gets missed later. Two
  rules for it: entries are `<path>|<literal>` and **file-scoped on
  purpose**, so the same digits elsewhere still warn
  (`tests/test_check_pii.py` pins that — don't "simplify" it to a bare list
  of values); and the bar for adding one is **confirmed not an IP**, not
  "probably fine". A real public endpoint that's genuinely meant to be
  there should stay a WARN. Note an entry has to cover `check-pii.sh`
  itself as well, since writing the literal puts that dotted quad into the
  script's own source. **It is not the tool for an impossible quad**,
  though: `_is_possible_ipv4` gates the rule on four octets of 0-255 before
  the allowlist is consulted, so something like `999.1.1.1` never reaches it
  — an octet over 255 can't be an address, so it can't be a leaked one, and
  buying those off with entries inverts what the allowlist is for. That gate
  is a validity check rather than a stricter regex on purpose: the tail of an
  impossible quad is itself well-formed, so a tighter pattern would report
  the same false positive with a truncated value.
- **Install the pre-push hook once per dev-machine clone** (hooks aren't
  cloned/synced by git):
  ```bash
  for h in pre-commit pre-push; do cp scripts/hooks/$h .git/hooks/$h; done
  chmod +x .git/hooks/pre-commit .git/hooks/pre-push
  ```
  It blocks any push whose commits trip `check-pii.sh`. For a branch the
  remote has never seen it scans only the commits the remote lacks
  (`<sha> --not --remotes=<remote>`), not every ancestor -- the bare-sha
  form it once passed made a one-commit PR branch cost a full-history
  scan. `git push --no-verify` bypasses it deliberately if you're certain
  something's a false positive — don't reach for that reflexively.
- **There is deliberately no machine-wide PII check anymore.** A global
  version (`~/.pii-guardrail/`, wired in via `core.hooksPath` in
  `~/.gitconfig`, taking precedence over every repo's own hook) existed
  briefly but was removed: a single cross-project denylist collided with
  ordinary project content (e.g. a real name on the list also being an
  everyday English word used in unrelated prose here — "chase" the verb vs.
  "Chase" the name) in a way a per-project, hand-tuned `.pii-denylist`
  doesn't. Each project now runs its own local check only, tailored to that
  project's own content — assetmgt's is `scripts/check-pii.sh` +
  `.pii-denylist`, installed per the step above. `~/.pii-guardrail/`'s files
  still exist on disk (nothing deleted) but `core.hooksPath` is unset, so
  git no longer invokes them on any repo.
- **Every `git grep` inside `check-pii.sh` passes `--no-color` explicitly.**
  A gitconfig with `color.ui=always` (not the default `auto`) makes git
  emit real ANSI escape codes even into piped/captured output, not just a
  terminal — this silently broke the private-IP exclusion logic while the
  script was first being written (`127.0.0.1` wasn't being excluded) until
  `--no-color` was added everywhere. Don't drop it from a new `git grep`
  call added later.
- **What none of this can catch**: a *new* real name used for the first
  time as an "illustrative example" in a comment or sample value. It isn't
  in the denylist yet (nothing is, until someone notices and adds it), and
  a name is syntactically indistinguishable from any other word, so no
  pattern-matcher can flag it. The actual rule, for anyone (human or AI)
  writing example data in this codebase: use obviously generic placeholders
  (`Alex`, `Jordan Lee` — the pattern already established here) and never
  repurpose a real name, hostname, or other detail learned about the
  household. The tooling is a backstop for *known* values, not a substitute
  for this.

## Documentation
- `README.md` is the single source of truth for user-facing docs — there is
  no separate generated HTML copy to keep in sync (removed; the in-app
  README page renders `README.md` live on every request via
  `app/readme_render.py`). When a change is user-visible, update `README.md`
  as part of the same piece of work, not as an afterthought.
- If a change also affects deployment steps, gotchas, or gets learned the
  hard way, update *this* file too, not just README — this is what a fresh
  session (agent or human) should read first.
- **The GitHub Wiki is a separate git repo** —
  `https://github.com/rohitafish/home-asset-manager.wiki.git` — not part of
  this repo's history or working tree. `wiki-drafts/*.md` here is the
  editable *source*; editing it does **nothing** to the live wiki until it's
  separately published, and the two can silently drift exactly like
  `wiki-drafts/Security-Model.md` once did (drafted before this session's
  signing/rulesets/headers/exact-pins work, never updated after).
  **Always publish via `./scripts/publish-wiki.sh` — do not clone/copy/push
  by hand.** It reads the commit identity from *this* repo's own local git
  config, refuses to run if `wiki-drafts/` is dirty, shows the diff and asks
  for confirmation before pushing (this still publishes immediately with no
  PR/review gate, so treat it like any other publish-to-a-public-place
  action), and asserts afterwards that the pushed commit is actually
  authored the way it configured it. That last check exists because doing
  this manually once (2026-08-28) leaked the real name + hostname
  auto-detected by a bare `git clone` into a commit on the *public* wiki —
  see "Git / GitHub" below for why a fresh clone is exposed to that even
  though this repo itself isn't. Whenever a change here also changes
  something a wiki page claims — a security control, an architecture
  detail, a config key — check `wiki-drafts/` for a page that needs the
  same update, the same way README/AGENTS.md updates are already expected
  above.

## Software inventory (the Software tab)
- **Collection runs on the machines, import runs on the host.**
  `scripts/collect-software.sh` (on a dev machine) pipes
  `scripts/software-inventory/collect_unix.py` or `collect_windows.ps1` to
  each machine over ssh, then pipes the JSON to `discovery.cli
  software-import` on the host and runs `software-eol`. The host never
  holds ssh keys to the other machines -- deliberately: a server that can
  log in to every laptop turns one compromise into all of them. The target
  list is `software-hosts.conf` (gitignored: aliases are household details,
  same rule as `.pii-denylist`).
- **`collect_unix.py` must stay a single stdlib-only file that runs on
  Python 3.9** -- it executes on every machine, down to Apple's Command Line
  Tools Python on a Mac, not on the host's 3.12. `ruff.toml` exempts it from
  UP017 (`datetime.UTC` is 3.11+) and UP031 for that reason; don't
  "modernise" it. Check with `ast.parse(..., feature_version=(3, 9))`.
- **`brew vulns` exits 1 when it finds something.** Treating non-zero as
  failure silently drops every finding (it did, on the first run).
  `_run(..., ok_codes=(0, 1))` is why.
- **`npm outdated` exits 1 when something is outdated**, and `npm ls` exits 1
  over an unmet peer dependency while still printing the list, so both use
  `ok_codes=(0, 1)`. A real failure is JSON with an `error` key.
- **Node counts as a security update if any release after the installed one
  was**, not only the newest: an ordinary release can follow a security one.
  Homebrew's Node is skipped there (an Intel Mac links it at the same path).
- **`nodejs` and `npm` aren't in `UPDATE_AWARE_SOURCES`** on purpose: if their
  online checks fail there is no publication date either, so the row reads
  Unrated instead of a green nobody checked.
- **dpkg status `hi` (held) is installed.** A package pinned at its version
  (a held kernel, say) still counts; filtering on `ii` alone dropped them.
- **Never collect what identifies people.** Debian changelog lines carry
  maintainers' names and emails: `changelog_date()` keeps the date and
  discards the line. File paths carry home folders: no collector reports one.
- **Grades are computed at render time, never stored** (`app/software_risk.py`).
  Age thresholds and end-of-life dates move with the calendar; a stored grade
  would be wrong the morning after. The page computes ~2,000 installs in
  well under a second, so there is nothing to cache.
- **Distro packages are graded differently on purpose**: age only raises
  them to amber past 5 years, and an upstream end of life is amber, not red,
  because the distribution backports fixes (an LTS release's OpenSSL or
  git can be upstream-EOL and still patched). Their real security signal
  is a pending update from a `-security` pocket.
- **`SoftwareInstall` has no unique constraint**, unlike `AssetService`:
  the generic merge in `app/asset_children.py` re-points rows, and a
  constraint would make a merge of two collected machines fail. The next
  import of the survivor collapses duplicates instead. `SoftwareInstall` and
  `SoftwareHost` are in `ASSET_CHILD_MODELS`.
- **The importer decides what is the OS** (`classify()` in
  `discovery/software_import.py`): kernel/firmware/OS-release packages and
  Windows' own entries are dropped, required/important apt packages are
  "base system", the rest application or library. Change it there, not in a
  collector, so it needs no redeploy to every machine.
- **Bundle dates before 1995 are discarded.** Some apps zero their file
  timestamps (1980-01-01, the ZIP epoch), which would grade them red for age.

## Asset-child tables (cascade deletion)
- There's no `ON DELETE CASCADE` on any FK pointing at `asset.id`, so
  deleting/merging an asset requires cleaning up every dependent row by
  hand. That cleanup is centralized in `app/asset_children.py`'s
  `ASSET_CHILD_MODELS` list and the `delete_asset_cascade`/
  `reassign_asset_children` helpers it exports — **whenever you add a new
  table with an `asset_id` FK, add it to `ASSET_CHILD_MODELS`**, or asset
  deletion/merge will start hitting a foreign-key violation (surfaced to the
  user as a bare "internal server error") the moment that table has a row.
  This has already shipped as a bug twice before the helper existed — don't
  hand-roll another copy of the cleanup loop at a new call site.

## New environment variables (investigation features)
- `ANTHROPIC_API_KEY` (optional) — enables the per-asset Claude chat panel.
  Unset it and the panel just shows a "not configured" note; nothing else in
  the app depends on it or fails without it.
- `ANTHROPIC_MODEL` (optional) — overrides the default model
  (`claude-opus-5`) the chat panel uses.
- `OPENROUTER_API_KEY` (optional) — fallback credential for the chat panel,
  used only when `ANTHROPIC_API_KEY` is unset. `app/assistant.py`'s
  `_client_kwargs()` points the Anthropic SDK at OpenRouter's
  Anthropic-Messages-API-compatible endpoint (`base_url` override, Bearer
  auth via the SDK's `auth_token=`) instead of `api.anthropic.com` — no
  separate client library. The server-side refusal-fallback beta param
  (`betas=["server-side-fallback-2026-07-01"], fallbacks="default"`) is
  Anthropic-only and has no documented OpenRouter support, so
  `run_chat_turn()` omits it on this path rather than risk it erroring.
