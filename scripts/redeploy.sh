#!/usr/bin/env bash
# Push local source changes to the always-on host and restart the running service.
# Run this from your dev machine; it refuses to run on the deploy host itself.
# Override HOST/REMOTE_DIR via DEPLOY_HOST / DEPLOY_REMOTE_DIR env vars.
set -euo pipefail

HOST="${DEPLOY_HOST:-mint}"   # the always-on host
REMOTE_DIR="${DEPLOY_REMOTE_DIR:-~/claudecode/assetmgt}"
# $REMOTE_DIR is interpolated into remote command strings below on purpose
# (so `~` expands on the host), which means it must never carry anything a
# shell would interpret. A path is letters, digits and _ . / ~ - ; refuse
# the rest up front rather than quoting every use site and losing `~`.
case "$REMOTE_DIR" in
  ''|*[!A-Za-z0-9_./~-]*)
    echo "!!! DEPLOY_REMOTE_DIR contains characters outside [A-Za-z0-9_./~-] -- refusing to hand it to a remote shell." >&2
    exit 2 ;;
esac
LOCAL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The deploy host may be a Mac (Homebrew, launchd) or a Linux box (apt +
# pipx, systemd). This prefix loads Homebrew's environment where it exists
# and is a no-op elsewhere; ~/.local/bin is where pipx puts aws on Linux.
REMOTE_ENV='[ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)"; export PATH="$HOME/.local/bin:$PATH";'

echo "==> Pre-flight checks"
# Everything below assumes LOCAL_DIR and REMOTE_DIR live on *different* machines:
# the rsync --delete and the `deployed`-branch commit would both misbehave if
# `ssh $HOST` reached this same box. Resolve the deploy host's identity up front
# and bail on the two ways that assumption breaks.
#
# Empty result = the host is unreachable over ssh. That's also what happens when
# you run this ON the host (it usually has no ssh alias for itself to loop back
# through), so the message names that case explicitly -- it's the most likely reason a human
# lands here. Either way there's nothing to deploy to, so stop before rsync
# rather than failing later with a raw rsync/ssh error.
REMOTE_HOST="$(ssh "$HOST" hostname -s 2>/dev/null || true)"
if [ -z "$REMOTE_HOST" ]; then
  echo "!!! Could not reach the deploy host '$HOST' over ssh." >&2
  echo "!!! If you're running this ON '$HOST' itself: don't -- redeploy.sh deploys FROM a" >&2
  echo "!!! dev machine TO '$HOST'. Edit in place here, then back-port the diff to" >&2
  echo "!!! your dev machine (see AGENTS.md's \"Git / GitHub\")." >&2
  echo "!!! Otherwise check your SSH config / DEPLOY_HOST -- the host may just be down." >&2
  exit 1
fi
# Non-empty but equal to our own hostname = a mis-set DEPLOY_HOST that ssh-loops
# back to this machine. Same underlying hazard, distinct enough to name.
if [ "$(hostname -s)" = "$REMOTE_HOST" ]; then
  echo "!!! '$HOST' resolves back to this machine ($REMOTE_HOST) -- redeploy.sh" >&2
  echo "!!! deploys FROM a dev machine TO the host, not onto itself. Check DEPLOY_HOST." >&2
  exit 1
fi

# Abort if the host's working tree is dirty. After a deploy the `deployed`-branch
# commit below leaves it clean, so a dirty tree here means a real, unexpected
# edit made on the host -- which rsync --delete would silently overwrite.
# git status --porcelain ignores gitignored paths (.env, devices/, .pii-denylist),
# so this only fires on tracked or genuinely-untracked content.
#
# Explicit `if !` around the assignment, not a bare `DIRTY=$(...)`: under
# set -e, a plain assignment's own exit status IS the substitution's --
# unlike `export VAR=$(...)`, whose exit status masks it (see backup-db.sh's
# _env_var for the same distinction). A missing/renamed $REMOTE_DIR made the
# `cd` inside fail and killed the script right here with no message, unlike
# every other failure mode this preflight section goes out of its way to name.
if ! DIRTY="$(ssh "$HOST" "cd $REMOTE_DIR && git status --porcelain")"; then
  echo "!!! Could not check the working tree at $HOST:$REMOTE_DIR -- does that" >&2
  echo "!!! directory exist? (DEPLOY_REMOTE_DIR defaults to ~/claudecode/assetmgt.)" >&2
  exit 1
fi
if [ -n "$DIRTY" ]; then
  if [ "${ALLOW_DIRTY_DEPLOY:-0}" = "1" ]; then
    echo "!!! ALLOW_DIRTY_DEPLOY=1 -- discarding $HOST's uncommitted changes:" >&2
    echo "$DIRTY" | sed 's/^/!!!   /' >&2
  else
    echo "!!! The working tree on $HOST:$REMOTE_DIR has uncommitted changes:" >&2
    echo "$DIRTY" | sed 's/^/!!!   /' >&2
    echo "!!!" >&2
    echo "!!! rsync --delete below would overwrite these. If they're real edits made" >&2
    echo "!!! on $HOST, back-port them to your dev machine first:" >&2
    echo "!!!   ssh $HOST 'cd $REMOTE_DIR && git diff' > /tmp/host-fix.patch" >&2
    echo "!!!   git apply /tmp/host-fix.patch   # on your dev machine" >&2
    echo "!!! then commit/push from there and redeploy. To discard them and deploy" >&2
    echo "!!! anyway: ALLOW_DIRTY_DEPLOY=1 ./scripts/redeploy.sh" >&2
    exit 1
  fi
fi

# Refresh .pii-denylist from the live inventory before it's copied over:
# every MAC, serial and owner name the app knows becomes a known value for
# scripts/check-pii.sh. Non-fatal -- a deploy must not hinge on it -- but
# loud, because a stale denylist is a check that silently knows less.
echo "==> Syncing .pii-denylist from the live inventory on $HOST"
DEPLOY_HOST="$HOST" DEPLOY_REMOTE_DIR="$REMOTE_DIR" "$LOCAL_DIR/scripts/pii-denylist-sync.sh" \
  || echo "!!! .pii-denylist sync failed -- deploying with the existing file; run scripts/pii-denylist-sync.sh by hand." >&2

# Warn before clobbering the host's .pii-denylist. It's gitignored but rsynced
# on purpose (the check needs it on both machines), which makes the sync one-way:
# a term added on the host is overwritten by the next deploy. Can't merge it
# automatically, but shouldn't do it silently.
if [ -f "$LOCAL_DIR/.pii-denylist" ]; then
  LOCAL_PII="$(shasum "$LOCAL_DIR/.pii-denylist" | cut -d' ' -f1)"
  REMOTE_PII="$(ssh "$HOST" "test -f $REMOTE_DIR/.pii-denylist && shasum $REMOTE_DIR/.pii-denylist | cut -d' ' -f1" || true)"
  if [ -n "$REMOTE_PII" ] && [ "$LOCAL_PII" != "$REMOTE_PII" ]; then
    echo "!!! WARNING: $HOST's .pii-denylist differs from this machine's and will be" >&2
    echo "!!! overwritten by the rsync below. If a term was added on $HOST, copy it" >&2
    echo "!!! into this machine's .pii-denylist first or it's lost." >&2
  fi
fi

echo "==> Syncing code to $HOST:$REMOTE_DIR"
# --exclude='.git': the host has its own git repo (fetch-only,
# via a read-only deploy key -- see AGENTS.md's "Git / GitHub"), independent of this
# rsync. Without this exclusion, --delete would wipe its .git on every deploy: the
# deploy key, the installed pre-push hook, and its checked-out commit state.
#
# devices/: only accounts.json goes across, because `account-import` reads it on
# the host. Everything else in there is a personal source document (receipts,
# screenshots, account exports) that nothing on the host uses. The include must
# come before the exclude: rsync takes the first rule that matches. Excluded
# files are also protected from --delete, so a copy already on the host stays
# until someone removes it by hand.
rsync -avz --delete \
  --exclude='.venv' \
  --exclude='__pycache__' \
  --exclude='.pytest_cache' \
  --exclude='.ruff_cache' \
  --exclude='logs' \
  --exclude='backups' \
  --exclude='.git' \
  --exclude='.env' \
  --exclude='.claude' \
  --include='/devices/accounts.json' \
  --exclude='/devices/*' \
  -e ssh "$LOCAL_DIR/" "$HOST:$REMOTE_DIR/"

# rsync recreates devices/accounts.json (real vendor-account serials) and .pii-denylist
# (real names) with whatever mode they have here, and neither is a secret
# in the credential sense so nothing else tightens them. Owner-only on the
# host regardless of the local state; backups/ is created by backup-db.sh
# itself (umask 077) and excluded above.
ssh "$HOST" "cd $REMOTE_DIR && { [ ! -d devices ] || { chmod 700 devices && find devices -type f -exec chmod 600 {} +; }; } && { [ ! -f .pii-denylist ] || chmod 600 .pii-denylist; }"

echo "==> Recording the deployed tree in $HOST's git"
# rsync deploys a working *tree*, not a commit, so the only truthful record of
# what's now running on the host is a commit of that tree. Capture it on a
# local-only `deployed` branch -- the host's deploy key is read-only, so this
# never reaches origin. This is what keeps `git status` on the host clean after
# a deploy, which is what makes a *dirty* status there mean a real, unexpected
# edit (see the pre-flight dirty check above and AGENTS.md's "Git / GitHub").
# We can't just `git reset --mixed origin/main` like this used to: that's only
# truthful when this machine's HEAD == origin/main and the deployed files match
# that commit, which isn't guaranteed (unpushed local commits, or a preview of
# uncommitted work) -- it would then leave the host reporting a clean tree that
# doesn't match what's running. Committing the actual tree is truthful either way.
# `git add -A` respects .gitignore, so .env / devices/ / .pii-denylist stay
# untracked; --allow-empty keeps a no-op redeploy successful. `git fetch` still
# runs (for origin/main as a reference) but is non-fatal. The whole step is
# non-fatal (`|| echo`) for the same reason the old reset was: a git failure
# here shouldn't abort a deploy that already succeeded via rsync.
DEPLOY_MSG="deploy: $(git -C "$LOCAL_DIR" rev-parse --short HEAD) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
ssh "$HOST" "cd $REMOTE_DIR && { git fetch origin --quiet || true; } && git checkout -q -B deployed && git add -A && git commit -q --allow-empty -m '$DEPLOY_MSG'" \
  || echo "!!! Could not record the deployed tree in $HOST's git -- deploy still succeeded via rsync, but 'git status' there may look dirty until this is fixed." >&2

echo "==> Checking for an in-progress discovery run"
# Deliberately BEFORE the pip install/migration steps below, not after: this
# check runs against the host's EXISTING venv/code (still valid -- it doesn't
# need anything from the deploy that's about to happen), so declining here
# leaves the schema untouched too, not just the running process. It used to
# run after migrations had already been applied, so declining still left the
# live (pre-restart) process running against a schema it no longer matched.
# Explicit `if !` around the assignment, same reasoning as the DIRTY check
# above: under set -e, a plain `RUNNING=$(...)` assignment's own exit status
# IS the substitution's, so any failure here (broken venv, app.db import
# failure, Colima/Postgres down -- the documented curl-exit-7 case) used to
# kill the script right here with none of the diagnostic !!! blocks every
# other preflight failure prints -- AFTER rsync had already replaced the
# remote tree, but BEFORE pip install/alembic upgrade/restart ran, leaving
# the live service running stale bytecode against a tree that had moved.
if ! RUNNING=$(ssh "$HOST" "$REMOTE_ENV cd $REMOTE_DIR && source .venv/bin/activate && python -c \"
from sqlmodel import Session, select
from app.db import engine
from app.models import DiscoveryRun
with Session(engine) as session:
    r = session.exec(select(DiscoveryRun).where(DiscoveryRun.status == 'running')).first()
    print(r.source if r else '')
\""); then
  echo "!!! Could not check for an in-progress discovery run on $HOST -- code is" >&2
  echo "!!! already synced (rsync above succeeded), but dependencies were not" >&2
  echo "!!! installed, migrations were not run, and the service was not restarted." >&2
  echo "!!! Check $HOST's venv/DB connectivity, then re-run this script." >&2
  exit 1
fi
if [ -n "$RUNNING" ]; then
  echo "!!! A '$RUNNING' discovery run is currently in progress on $HOST."
  echo "!!! Restarting the service now will kill it mid-scan (it'll be marked"
  echo "!!! failed automatically, but you'll lose the results)."
  read -p "Restart anyway? [y/N] " -n 1 -r
  echo
  if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Aborted. Code is synced (and the deployed-tree commit above already"
    echo "happened), but dependencies were not installed, migrations were not"
    echo "run, and the service was not restarted."
    exit 1
  fi
fi

echo "==> Installing any new/updated dependencies"
ssh "$HOST" "$REMOTE_ENV cd $REMOTE_DIR && source .venv/bin/activate && pip install -q --require-hashes -r requirements.txt"

echo "==> Running any new migrations"
ssh "$HOST" "$REMOTE_ENV cd $REMOTE_DIR && source .venv/bin/activate && alembic upgrade head"

echo "==> Restarting the app service"
# launchd agent on a Mac; the systemd unit (scripts/systemd/, installed by
# install-systemd-units.sh) on Linux, where the app user has passwordless
# sudo for exactly this kind of step.
ssh "$HOST" 'if command -v launchctl >/dev/null 2>&1; then launchctl kickstart -k "gui/$(id -u)/com.assetmgt.app"; else sudo -n systemctl restart assetmgt-app.service; fi'

sleep 2
echo "==> Health check"
# -f (not plain -s): curl exits 0 for ANY HTTP status without it, including a
# 500 from a dead Postgres/Colima (see AGENTS.md) -- the deploy would then
# print the 500 body and "==> Done" as if it were healthy. brew-upgrade.sh
# already uses -sf for this identical check; this brings the two in line.
if ! ssh "$HOST" "curl -sf http://127.0.0.1:8000/health && echo"; then
  echo "!!! Health check failed -- the app did not come back up cleanly after" >&2
  echo "!!! the restart. Check logs/app.error.log and logs/app.log on $HOST." >&2
  exit 1
fi

echo "==> Done"
