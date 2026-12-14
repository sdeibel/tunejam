#!/bin/bash
#
# Auto-commit and push changes in the data/ repo.
# Add to /etc/cron.hourly/musicsite.sh alongside crontask.py.
#
# Usage:
#   ./data-commit.sh          # commit and push if changes exist
#   ./data-commit.sh --test   # dry run (show what would happen)

DATA_DIR="$(dirname "$(cd "$(dirname "$0")" && pwd)")/data"

if [ ! -d "$DATA_DIR/.git" ]; then
  echo "data-commit: $DATA_DIR is not a git repo, skipping"
  exit 0
fi

cd "$DATA_DIR"

# Never commit secrets, even before the data repo's .gitignore (which
# lists them too) has been pulled: add them to the repo-local exclude
# file, which git honours like .gitignore but which is never committed.
for secret in config/secret_key; do
  if ! git check-ignore -q "$secret"; then
    mkdir -p .git/info
    echo "$secret" >> .git/info/exclude
  fi
  if git ls-files --error-unmatch "$secret" >/dev/null 2>&1; then
    echo "data-commit: $secret is tracked; refusing to commit or push" >&2
    exit 1
  fi
done

# Server runtime state that changes on every use and is of no value in
# the data repo (website/tunejam.py's CheckActionRate counts, the mail
# jobs and their status files, website/mailer.py, a job holding a login
# link), and the temp files utils.WriteFileAtomic renames over an event,
# the event order or a tune's .spec, which a process killed mid-write
# would leave behind
for state in config/rate-limits.json config/rate-limits.json.lock 'config/rate-limits.json.*.tmp' \
             config/email-jobs/ \
             'events/*.evt.*.tmp' 'events/_order.json.*.tmp' 'db/*.spec.*.tmp'; do
  if ! git check-ignore -q "$state"; then
    mkdir -p .git/info
    echo "$state" >> .git/info/exclude
  fi
done

# Check for any changes (staged, unstaged, or untracked)
if git diff --quiet HEAD 2>/dev/null && [ -z "$(git ls-files --others --exclude-standard)" ]; then
  exit 0
fi

if [ "$1" = "--test" ]; then
  echo "data-commit: would commit changes in $DATA_DIR:"
  git status --short
  exit 0
fi

git add -A
# Quiet when all goes well: the hourly cron mails any output.  Errors
# still reach stderr.
git commit -q -m "Auto-commit $(date '+%Y-%m-%d %H:%M')"
# Let git's own message reach stderr (cron mails or logs it) and exit
# non-zero: a silenced push once hid two months of rejected backups.
# The commit stays local, and the next run pushes it with the rest.
if ! git push -q; then
  echo "data-commit: push failed; commits stay local until a push succeeds" >&2
  exit 1
fi
