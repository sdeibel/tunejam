#!/bin/bash
#
# Backup/restore ignored runtime files in the sibling data/ repo.
# Sourced by deploy.sh and data-pull.sh so a data pull that drops these
# from the git tree does not wipe stamp files and logs on disk.  Also
# data_pull_keeping_edits, deploy.sh's server-side data pull.
#
# Keep this list aligned with the runtime and secret entries in
# data/.gitignore.  config/email.conf and ai_config.json are tracked in
# the private data repo; they're listed too, so a pull that ever removes
# them from the tree (say, a commit that stops tracking them) can't
# delete the server's only working copy.

DATA_PRESERVE_FILES="
config/secret_key
config/email.conf
ai_config.json
config/notifications.log
config/digest-last-check.txt
config/notifications-last-read.txt
config/notifications-last-sent.txt
config/books-last-regen.txt
log/logins.log
"

# Copy present preserve-files from DATA_DIR into a temp backup dir.
# Prints the backup dir path on stdout (empty if DATA_DIR is unusable).
data_preserve_backup() {
  local data_dir="$1"
  local bak rel src dest

  if [ ! -d "$data_dir" ]; then
    return 0
  fi

  bak="$(mktemp -d "${TMPDIR:-/tmp}/data-preserve.XXXXXX")"
  for rel in $DATA_PRESERVE_FILES; do
    src="$data_dir/$rel"
    if [ -f "$src" ]; then
      dest="$bak/$rel"
      mkdir -p "$(dirname "$dest")"
      cp -p "$src" "$dest"
    fi
  done
  echo "$bak"
}

# Restore backed-up files into DATA_DIR when missing after a pull/reset.
data_preserve_restore() {
  local data_dir="$1"
  local bak="$2"
  local rel src dest

  if [ ! -d "$data_dir" ]; then
    return 0
  fi

  if [ -n "$bak" ] && [ -d "$bak" ]; then
    for rel in $DATA_PRESERVE_FILES; do
      src="$bak/$rel"
      dest="$data_dir/$rel"
      if [ -f "$src" ] && [ ! -f "$dest" ]; then
        mkdir -p "$(dirname "$dest")"
        cp -p "$src" "$dest"
        echo "Restored $rel from pre-pull backup"
      fi
    done
    rm -rf "$bak"
  fi
}

# Pull DATA_DIR's repo on the server without losing data edits made there.
# Users change data all the time, and git pull rebases (pull.rebase=true),
# which refuses to start over uncommitted changes.  So commit them first
# with COMMIT_SCRIPT (data-commit.sh, as the hourly cron does; its push may
# fail when the remote is ahead), pull with rebase, then push the local
# commits the rebase replayed.  If the rebase stops on a conflict, abort it:
# the edits stay committed locally and the working tree is as it was.
# Returns non-zero when the pull didn't happen.
data_pull_keeping_edits() {
  local data_dir="$1"
  local commit_script="$2"

  # Ignore any agent forwarded by push-deploy.sh's `ssh -A`: GitHub would
  # accept its key first and then refuse the data repo, which only the
  # server's github-data deploy key may read.
  SSH_AUTH_SOCK= "$commit_script" \
    || echo "Note: the data commit's push failed; pushing again after the pull" >&2
  if [ -n "$(git -C "$data_dir" status --porcelain)" ]; then
    echo "Warning: data repo has changes data-commit.sh could not commit;" \
         "not pulling" >&2
    git -C "$data_dir" status --short >&2
    return 1
  fi

  if ! SSH_AUTH_SOCK= git -C "$data_dir" pull --rebase; then
    if [ -d "$data_dir/.git/rebase-merge" ] \
       || [ -d "$data_dir/.git/rebase-apply" ]; then
      git -C "$data_dir" rebase --abort
    fi
    echo "Warning: data repo pull failed; local data edits are kept," \
         "committed but not merged.  On a conflict, merge by hand:" \
         "git -C $data_dir pull --rebase, fix the files, git add," \
         "git rebase --continue, git push" >&2
    return 1
  fi

  if [ -n "$(git -C "$data_dir" rev-list '@{u}..HEAD' 2>/dev/null)" ]; then
    SSH_AUTH_SOCK= git -C "$data_dir" push \
      || echo "Warning: data repo push failed; the commits stay local" \
              "until data-commit.sh next pushes" >&2
  fi
  return 0
}
