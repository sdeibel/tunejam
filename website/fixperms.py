#!/home/maint/music/bin/python2.7

# Fix ownership and permissions on all data directories.
#
# Nothing here is readable by other local users, since profiles hold email
# addresses, tokens/ holds login tokens and config/ holds the SMTP password:
#
# Directories: owner maint, group apache, mode 2770 (setgid so new files
#   inherit group apache)
# Files: owner maint, group apache, mode 0660
# PRIVATE_FILES (secrets apache only reads): owner maint, group apache, 0640
#
# The owner is whoever owns the data/ (or src/) directory, i.e. maint, so
# that maint (data-commit.sh, deploy.sh) can read files that apache or the
# root cron job created, without having to be in group apache.  The CGI and
# crontask.py create files with umask 007, so new files are not world
# readable even before the next fix.
#
# Called from deploy.sh after git pull and from crontask.py for periodic
# fixes.  Can also be run standalone; --test prints the commands.
#
# When running as root (e.g., from cron), commands run directly.
# When running as a regular user (e.g., from deploy.sh), uses sudo.
#
# IMPORTANT: Update DATA_DIRS below whenever new writable data directories
# are added to the application.

import os
import pipes
import pwd
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(os.path.dirname(SRC_DIR), 'data')

# Umask for processes that write data files (the CGI and crontask.py)
kDataUmask = 0o007

kGroup = 'apache'
kDirMode = '2770'
kFileMode = '660'
kPrivateMode = '640'

# Directories under src/ that apache needs to write to
SRC_DATA_DIRS = [
  'website/cache',
  'website/cache/tune',
  'website/cache/tuneset',
  'website/cache/book',
]

# Directories under data/ that apache needs to write to
DATA_DATA_DIRS = [
  'events',
  'events/archive',
  'tokens',
  'db',
  'db/archive',
  'tunes',
  'tunes/archive',
  'recordings',
  'recordings/archive',
  'log',
  'config',
  'config/publish-requests',
  'config/editor-requests',
  'config/profiles',
  'config/notes',
  'config/email-jobs',
  'ai_cache',
]

# Secrets apache reads but never writes: group apache, mode 640 rather than
# 660.  website/tunejam.py creates secret_key (the session signing key) on
# first use; ai_config.json holds the AI service key.
PRIVATE_FILES = [
  os.path.join(DATA_DIR, 'config', 'secret_key'),
  os.path.join(DATA_DIR, 'ai_config.json'),
]

def _Owner(path):
  """The user name owning path (maint on the server)."""
  return pwd.getpwuid(os.stat(path).st_uid).pw_name

def commands(sudo=''):
  """The shell commands that fix ownership and modes, in order."""
  q = pipes.quote
  cmds = []
  for base, rels in ((SRC_DIR, SRC_DATA_DIRS), (DATA_DIR, DATA_DATA_DIRS)):
    dirs = [os.path.join(base, d) for d in rels]
    owner_group = q('%s:%s' % (_Owner(base), kGroup))
    qdirs = ' '.join(q(d) for d in dirs)

    # Create missing directories and fix directory ownership and modes
    cmds.append(sudo + 'mkdir -p ' + qdirs)
    cmds.append(sudo + 'chown %s %s' % (owner_group, qdirs))
    cmds.append(sudo + 'chmod %s %s' % (kDirMode, qdirs))

    # Fix files, touching only those that need it: wrong owner or group,
    # not group writable, or any access for others
    for d in dirs:
      exclude = ''.join(' ! -name %s' % q(os.path.basename(p))
                        for p in PRIVATE_FILES if os.path.dirname(p) == d)
      cmds.append(
        'find %s -maxdepth 1 -type f%s '
        '\\( ! -user %s -o ! -group %s -o ! -perm -g+rw -o -perm /o=rwx \\) '
        '-print0 2>/dev/null | '
        'xargs -0 -r %ssh -c \'chown %s "$@" && chmod %s "$@"\' _'
        % (q(d), exclude, q(_Owner(base)), kGroup, sudo, owner_group, kFileMode))

  # Secrets: readable by apache's group, not group-writable, no access
  # for others
  for p in PRIVATE_FILES:
    if os.path.exists(p):
      owner_group = q('%s:%s' % (_Owner(os.path.dirname(p)), kGroup))
      cmds.append('%schown %s %s && %schmod %s %s'
                  % (sudo, owner_group, q(p), sudo, kPrivateMode, q(p)))
  return cmds

def fix(log=True, dry_run=False):
  """Fix ownership and permissions on all data directories and files."""
  if sys.platform == 'darwin':
    if log:
      print("Skipping permission fix on macOS")
    return

  sudo = '' if os.geteuid() == 0 else 'sudo '
  if log and not dry_run:
    print("Fixing data directory and file permissions...")
  for cmd in commands(sudo):
    if dry_run:
      print("  %s" % cmd)
    else:
      status = os.system(cmd)
      if status != 0:
        sys.stderr.write('fixperms: exit status %d from: %s\n' % (status, cmd))
  if log and not dry_run:
    print("Permissions fixed.")

if __name__ == '__main__':
  dry_run = '--test' in sys.argv
  if dry_run:
    print("# Permission fix commands:")
  fix(log=True, dry_run=dry_run)
