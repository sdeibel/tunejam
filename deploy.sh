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

# ── Remove Python 2's compiled files ─────────────────────────
# Python 3 compiles into __pycache__/ and ignores a .pyc beside its
# source, but imports one whose source is gone: Python 2's html.pyc, left
# when html.py became htmlgen.py, shadows the standard library's html and
# every request fails ("bad magic number in 'html'").  So remove every
# .pyc beside the source, right after the pull; the rollback to py2-final
# recompiles them with Python 2.

for pyc in "$SCRIPT_DIR"/*.pyc "$SCRIPT_DIR"/website/*.pyc; do
  if [ -e "$pyc" ]; then
    if [ "$TEST_MODE" = true ]; then
      echo "# Would remove $pyc"
    else
      rm -f -- "$pyc"
    fi
  fi
done

# ── Pull data repo ───────────────────────────────────────────

# Data edits made on the server are committed first (see
# data_pull_keeping_edits in data-preserve.sh), and fixperms runs before
# that so maint owns, and can read, the files apache created.

# The site's interpreter: the Python 3.11 venv (the 2.7 prefix's
# bin/python2.7 is what the tag py2-final ran on)
PYTHON=/home/maint/music/py3/bin/python3
# Root runs fixperms.py with the system Python, never maint's interpreter
# (which maint could replace), isolated (-I: no environment, user
# site-packages or script directory on sys.path) and writing no .pyc (-B)
ROOT_PY=(/usr/bin/python3.11 -I -B)
DATA_DIR="$(dirname "$SCRIPT_DIR")/data"
if [ -d "$DATA_DIR/.git" ]; then
  if [ "$TEST_MODE" = true ]; then
    echo "# Would fix permissions, commit pending data edits (data-commit.sh),"
    echo "# backup ignored runtime files, git -C $DATA_DIR pull --rebase,"
    echo "# push the rebased commits, then restore"
  else
    sudo -- "${ROOT_PY[@]}" "$SCRIPT_DIR/website/fixperms.py" --quiet
    echo "Pulling data repo changes..."
    DATA_BAK="$(data_preserve_backup "$DATA_DIR")"
    data_pull_keeping_edits "$DATA_DIR" "$SCRIPT_DIR/data-commit.sh" || true
    data_preserve_restore "$DATA_DIR" "$DATA_BAK"
  fi
  echo ""
fi

# ── Check data file names ────────────────────────────────────
# Lists tune and event files whose names fail utils.IsSafeName, which the
# site skips, so a rule change is caught here instead of by users.  Silent
# when all pass; only reports, never stops the deploy.

if [ -d "$DATA_DIR" ]; then
  "$PYTHON" -E -s -B "$SCRIPT_DIR/website/check_names.py" "$DATA_DIR" \
    || echo "Warning: checking data file names failed" >&2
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
# As root, which also removes compiled Python apache could have written in
# src/ or website/ (beside the source or in __pycache__).  The dry run
# needs no root.

if [ "$TEST_MODE" = true ]; then
  "${ROOT_PY[@]}" "$SCRIPT_DIR/website/fixperms.py" --test
else
  sudo -- "${ROOT_PY[@]}" "$SCRIPT_DIR/website/fixperms.py"
fi
echo ""

# ── Compile Python as maint ───────────────────────────────────
# Apache can't write in src/ or website/, so it can't cache compiled code
# itself: compile it here, after fixperms removed any .pyc not owned by
# maint, so each CGI request loads .pyc files instead of compiling.
# Python 3 writes them to __pycache__/ beside each source file.  The
# ai_*.py scripts run on the AI venv's own Python and are not compiled here.

if [ "$TEST_MODE" = true ]; then
  echo "# Would run: $PYTHON -m compileall -q -l . website"
else
  "$PYTHON" -m compileall -q -l -x '/ai_[^/]*\.py$' \
    "$SCRIPT_DIR" "$SCRIPT_DIR/website" \
    || echo "Warning: compiling Python failed" >&2
fi

echo ""
echo "Deploy complete."
