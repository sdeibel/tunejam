#!/bin/bash
#
# Deploy script for music.cambridgeny.net
# Run as maint user on production server from the src/ directory.
# Does git pull then fixes permissions via fixperms.py.
#
# IMPORTANT: When adding new writable data directories, update
# DATA_DIRS in website/fixperms.py (the single source of truth).

set -e

TEST_MODE=false
if [ "$1" = "--test" ]; then
  TEST_MODE=true
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# shellcheck source=data-preserve.sh
. "$SCRIPT_DIR/data-preserve.sh"

# ── Git pull ──────────────────────────────────────────────────

if [ "$TEST_MODE" = true ]; then
  echo "# Would run: git pull"
else
  echo "Pulling latest changes..."
  old_hash="$(md5sum deploy.sh 2>/dev/null || md5 -q deploy.sh 2>/dev/null)"
  git pull
  new_hash="$(md5sum deploy.sh 2>/dev/null || md5 -q deploy.sh 2>/dev/null)"
  if [ "$old_hash" != "$new_hash" ] && [ "${DEPLOY_RESTARTED:-}" != "1" ]; then
    echo "deploy.sh was updated — restarting..."
    DEPLOY_RESTARTED=1 exec "$0" "$@"
  fi
fi
echo ""

# ── Pull data repo ───────────────────────────────────────────

DATA_DIR="$(dirname "$SCRIPT_DIR")/data"
if [ -d "$DATA_DIR/.git" ]; then
  if [ "$TEST_MODE" = true ]; then
    echo "# Would backup ignored runtime files, git -C $DATA_DIR pull, then restore"
  else
    echo "Pulling data repo changes..."
    DATA_BAK="$(data_preserve_backup "$DATA_DIR")"
    # Ignore any agent forwarded by push-deploy.sh's `ssh -A`: GitHub
    # would accept its key first and then refuse the data repo, which
    # only the server's github-data deploy key may read.
    SSH_AUTH_SOCK= git -C "$DATA_DIR" pull || echo "Warning: data repo pull failed" >&2
    data_preserve_restore "$DATA_DIR" "$DATA_BAK"
  fi
  echo ""
fi

# ── Remove Wing debug stub leftovers ─────────────────────────
# A debugger stub on the server would let whoever controls the folder it
# points at run code in the web app.  tunejam.py imports it on macOS only,
# but remove any stray copy here too (untracked and ignored, so git won't).

if [ "$(uname)" != "Darwin" ]; then
  for stub in "$SCRIPT_DIR"/wingdbstub.py "$SCRIPT_DIR"/wingdbstub.pyc \
              "$SCRIPT_DIR"/website/wingdbstub.py "$SCRIPT_DIR"/website/wingdbstub.pyc; do
    if [ -e "$stub" ]; then
      if [ "$TEST_MODE" = true ]; then
        echo "# Would remove $stub"
      else
        echo "Removing $stub"
        rm -f "$stub"
      fi
    fi
  done
fi

# ── Fix permissions ───────────────────────────────────────────

if [ "$TEST_MODE" = true ]; then
  /home/maint/music/bin/python2.7 website/fixperms.py --test
else
  /home/maint/music/bin/python2.7 website/fixperms.py
fi

echo ""
echo "Deploy complete."
