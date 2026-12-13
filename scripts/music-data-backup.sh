#!/bin/bash
#
# Keep a second copy of the tunejam-data repo (the music site's data),
# one that doesn't depend on GitHub: a bare mirror clone in Dropbox,
# brought up to date with "git fetch" once a day by a launchd agent on
# the laptop.
#
# Usage:
#   scripts/music-data-backup.sh --install   # copy to ~/.local/bin, write
#                                            # and load the launchd agent
#   scripts/music-data-backup.sh --uninstall # unload and remove both
#   ~/.local/bin/music-data-backup.sh        # one run (what launchd runs)
#
# Restore with: git clone ~/Dropbox/sdeibel-backups/music-data data
#
# How: under launchd, macOS (TCC) lets this job create, rename and
# delete files under ~/Library/CloudStorage but not read or open the
# ones already there, so git can't work in the Dropbox copy itself.  It
# fetches into a working mirror in ~/.local/state, then publishes that
# into Dropbox: object files are written once (git never changes one),
# everything else (refs, packed-refs, reflogs, config) is replaced each
# run, objects first and refs last, each written to a new file and
# renamed into place, so the Dropbox copy is a complete repository after
# every run.  The job can replace only files it created itself (in any
# run), so the Dropbox copy must be written by this job alone: if a run
# fails with "Operation not permitted" there (say, after something else
# rewrote it), move the Dropbox copy aside and the next run rewrites it
# whole.  Delete the working mirror and the next run rebuilds it from
# GitHub (and rewrites only what's new in Dropbox).
#
# Both copies keep everything ever fetched: reflogs never expire and git
# never auto-gc's, so a force-push or deleted branch on GitHub leaves the
# old commits here (git --git-dir=<copy> reflog show master).
#
# The data repo, and so this copy, holds config/email.conf (SMTP password,
# admin/editor lists) and ai_config.json (AI service key): keep the Dropbox
# folder private.  config/secret_key is not in the repo.
#
# The installed copy lives in ~/.local/bin, not Dropbox: macOS TCC stops
# launchd jobs from running scripts under ~/Library/CloudStorage.
# Fetches over ssh with ~/.ssh/music-data-backup, a passphrase-less key
# added to tunejam-data on GitHub as a read-only deploy key (Settings >
# Deploy keys; "Allow write access" off).  Make one on a new laptop with:
#   ssh-keygen -t ed25519 -N "" -f ~/.ssh/music-data-backup
# Log: ~/Library/Logs/music-data-backup.log.  On failure: a macOS
# notification and BACKUP-FAILED.txt in the Dropbox copy, removed on the
# next good run.

set -u
umask 077
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin

REMOTE="git@github.com:sdeibel/tunejam-data.git"
DEST="$HOME/Library/CloudStorage/Dropbox/sdeibel-backups/music-data"
WORK="$HOME/.local/state/music-data-backup/music-data.git"
LOG="$HOME/Library/Logs/music-data-backup.log"
LABEL="net.deibel.music-data-backup"
INSTALLED="$HOME/.local/bin/music-data-backup.sh"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
KEY="$HOME/.ssh/music-data-backup"

log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"
}

# Write stdin to $1 as a new file renamed into place (the only way this
# job may replace a file in Dropbox that it didn't create this run).
put_file() {
  local dest="$1" tmp
  tmp="$(dirname "$dest")/.$(basename "$dest").tmp.$$"
  cat > "$tmp" && mv -f "$tmp" "$dest" || { rm -f "$tmp"; return 1; }
}

fail() {
  log "FAILED: $*"
  if [ -d "$DEST" ]; then
    printf '%s music-data backup FAILED: %s\nSee %s\n' \
      "$(date '+%Y-%m-%d %H:%M')" "$*" "$LOG" | put_file "$DEST/BACKUP-FAILED.txt" ||
      log "could not write $DEST/BACKUP-FAILED.txt"
  fi
  /usr/bin/osascript -e 'on run argv' \
    -e 'display notification (item 2 of argv) with title (item 1 of argv) sound name "Basso"' \
    -e 'end run' "Backup failed: music-data" "$*" >/dev/null 2>&1 ||
    log "could not post notification"
  exit 1
}

install_agent() {
  local src
  src="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
  mkdir -p "$(dirname "$INSTALLED")" "$(dirname "$PLIST")" || exit 1
  if [ "$src" != "$INSTALLED" ]; then
    cp "$src" "$INSTALLED" || exit 1
  fi
  chmod 700 "$INSTALLED" || exit 1
  cat > "$PLIST" <<EOF || exit 1
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>

    <!-- Daily git fetch of the tunejam-data repo into a mirror in
         ~/Dropbox/sdeibel-backups/music-data, a copy that doesn't
         depend on GitHub.  Installed by music/src/scripts/
         music-data-backup.sh --install, which is where to change it.
         Log: ~/Library/Logs/music-data-backup.log. -->
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$INSTALLED</string>
    </array>

    <!-- Daily at 12:30; a run missed while asleep happens on wake.
         RunAtLoad also runs it at login. -->
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>12</integer>
        <key>Minute</key>
        <integer>30</integer>
    </dict>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <false/>

    <key>ProcessType</key>
    <string>Background</string>

    <key>StandardOutPath</key>
    <string>$HOME/Library/Logs/music-data-backup.launchd.log</string>

    <key>StandardErrorPath</key>
    <string>$HOME/Library/Logs/music-data-backup.launchd.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1
  launchctl bootstrap "gui/$(id -u)" "$PLIST" || exit 1
  echo "Installed $INSTALLED and loaded $PLIST"
}

uninstall_agent() {
  launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1
  rm -f "$PLIST" "$INSTALLED"
  echo "Removed $LABEL (the copies in $WORK and $DEST are kept)"
}

case "${1:-}" in
  --install) install_agent; exit 0 ;;
  --uninstall) uninstall_agent; exit 0 ;;
  "") ;;
  *) echo "usage: $0 [--install|--uninstall]" >&2; exit 2 ;;
esac

mkdir -p "$(dirname "$LOG")"

# No agent (it holds the passphrase-protected github.com key for only a
# minute): use the passphrase-less read-only deploy key, and fail rather
# than prompt.
[ -f "$KEY" ] || fail "no deploy key $KEY (see this script's header)"
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o IdentitiesOnly=yes -i $KEY"
unset SSH_AUTH_SOCK

cd / || fail "cannot cd /"
if [ ! -d "$WORK" ]; then
  mkdir -p "$(dirname "$WORK")" || fail "cannot create $(dirname "$WORK")"
  out="$(git clone --mirror -q "$REMOTE" "$WORK" 2>&1)" ||
    fail "git clone --mirror: $out"
  log "created working mirror $WORK"
fi

mgit() {
  git --git-dir="$WORK" "$@"
}

# Keep every ref update forever, never let git prune what a force-push
# upstream left unreferenced, and keep fetched objects in packs (a few
# files to publish, not one per object).
for setting in core.logAllRefUpdates=always gc.reflogExpire=never \
               gc.reflogExpireUnreachable=never gc.auto=0 fetch.prune=false \
               fetch.unpackLimit=1; do
  out="$(mgit config "${setting%%=*}" "${setting#*=}" 2>&1)" ||
    fail "git config ${setting%%=*}: $out"
done

# A failed fetch (GitHub or the network down) still publishes what the
# working mirror has, then reports the failure.
fetch_error=""
out="$(mgit fetch -q origin 2>&1)" || fetch_error="git fetch: $out"
out="$(mgit fsck --connectivity-only --no-dangling 2>&1)" ||
  fail "git fsck: $out"
head="$(mgit log -1 --format='%h %cd' --date=format:'%Y-%m-%d %H:%M' master 2>&1)" ||
  fail "no master branch: $head"

# Publish to Dropbox: objects first (only ones not there yet), then the
# rest, refs last.  Hooks and FETCH_HEAD stay out.
# (Git needs refs/ even when every ref is in packed-refs.)
mkdir -p "$DEST/objects" "$DEST/refs/heads" "$DEST/refs/tags" ||
  fail "cannot create $DEST"
new_objects=0
publish() {
  local rel
  while IFS= read -r rel; do
    case "$rel" in
      objects/*) [ -e "$DEST/$rel" ] && continue
                 new_objects=$((new_objects + 1)) ;;
    esac
    mkdir -p "$DEST/$(dirname "$rel")" &&
      put_file "$DEST/$rel" < "$WORK/$rel" || fail "cannot publish $rel to $DEST"
  done
}
(cd "$WORK" && find objects -type f ! -name '*.tmp*' | sort) > "$WORK/.publish-list" ||
  fail "cannot list $WORK"
publish < "$WORK/.publish-list"
(cd "$WORK" && find . -type f ! -path './objects/*' ! -path './hooks/*' \
   ! -name FETCH_HEAD ! -name .publish-list ! -path './refs/*' ! -name packed-refs \
   | sed 's|^\./||' | sort
 cd "$WORK" && find refs -type f | sort
 [ -f "$WORK/packed-refs" ] && echo packed-refs) > "$WORK/.publish-list" ||
  fail "cannot list $WORK"
publish < "$WORK/.publish-list"
rm -f "$WORK/.publish-list"

[ -z "$fetch_error" ] || fail "$fetch_error (published the copy from the last good fetch)"
rm -f "$DEST/BACKUP-FAILED.txt" || log "could not remove $DEST/BACKUP-FAILED.txt"
log "ok, master at $head; $new_objects new object files published"
