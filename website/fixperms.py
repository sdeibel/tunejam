#!/home/maint/music/py3/bin/python3

# Fix ownership and permissions on all data directories, and keep the code
# in src/ and src/website/ out of apache's reach.
#
# Nothing here is readable by other local users, since profiles hold email
# addresses, tokens/ holds login tokens and config/ holds the SMTP password:
#
# Directories: owner maint, group apache, mode 2770 (setgid so new files
#   inherit group apache)
# Files: owner maint, group apache, mode 0660
# PRIVATE_FILES (secrets apache only reads): owner maint, group apache, 0640
# data/ itself: owner maint, group apache, mode 0750
#
# The owner is whoever owns the data/ (or src/) directory, i.e. maint, so
# that maint (data-commit.sh, deploy.sh) can read files that apache or the
# root cron job created, without having to be in group apache.  The CGI and
# crontask.py create files with umask 007, so new files are not world
# readable even before the next fix.
#
# Code: website/ is maint:maint 0755, and nothing in it or in src/ is
# writable by apache, except website/cache.  Python puts sys.path[0] (the
# script's directory) first and loads .pyc files beside the .py, so a file
# apache could plant or rewrite there would run as maint in crontask.py and
# as root here.  So .pyc files not owned by maint are removed (maint
# recompiles them: deploy.sh, crontask.py), maint's are made 644 so the CGI
# can load them, and write access for group and others is taken off
# website/'s files and subdirectories.  Python 3's __pycache__ directories
# in src/ and website/ get the same rule: one not owned by maint is removed
# with everything in it; in maint's (made 755), files not owned by maint
# are removed and maint's .pyc files made 644.
#
# Symlinks and hard links are never followed: apache can create both in the
# directories it writes to, and pointing one at a root-owned file would
# otherwise have root chown it to apache's group.  Every change goes through
# a file descriptor opened with O_NOFOLLOW, entries are reached through
# /proc/self/fd/<directory fd> so a directory swapped for a link after it
# was checked is not followed either, and a file with more than one link is
# left alone.  Each is reported on stderr.
#
# Run as root: the hourly cron job (/etc/cron.hourly/musicsite.sh) and
# deploy.sh (through sudo), both with the system's /usr/bin/python3.11 -I -B,
# never maint's interpreter, which maint could change.  It imports only the
# standard library and behaves the same under Python 2.7 and 3.  --test prints what it would change
# without changing anything, and needs no root; --quiet prints only
# problems.
#
# IMPORTANT: Update DATA_DIRS below whenever new writable data directories
# are added to the application.

import errno
import grp
import os
import pwd
import stat
import sys

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(os.path.dirname(SRC_DIR), 'data')
WEBSITE_DIR = os.path.join(SRC_DIR, 'website')

# Umask for processes that write data files (the CGI and crontask.py)
kDataUmask = 0o007

kGroup = 'apache'
kDirMode = 0o2770
kFileMode = 0o660
kPrivateMode = 0o640

# data/ itself: apache only passes through it (it never creates files at
# the top level), so group apache gets r-x and others nothing.  This also
# hides top-level files git creates with maint's umask (.gitignore, ...).
kDataRootMode = 0o750

# website/: apache reads and runs the code as "other", and may not write
kWebsiteDirMode = 0o755

# Compiled Python, which apache must be able to read but not write
kCompiledMode = 0o644
kCompiledExts = ('.pyc', '.pyo')

# Python 3 keeps compiled code in __pycache__ beside the source; maint's
# compileall (deploy.sh) creates it with mode 755
kPycacheName = '__pycache__'
kPycacheMode = 0o755

# Directories under src/ that apache needs to write to.  website/cache is
# the only part of src/ apache may write.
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

kOpenFlags = (os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)
              | getattr(os, 'O_NOCTTY', 0))
# What open() with O_NOFOLLOW gives for a symlink (EMLINK on FreeBSD), and
# with O_DIRECTORY for something else
kNotFollowedErrors = (errno.ELOOP, errno.EMLINK, errno.ENOTDIR, errno.ENXIO)

def _GroupId():
  return grp.getgrnam(kGroup).gr_gid

def _OwnerUid(path):
  """The owner of path (maint on the server), not following a link."""
  return os.lstat(path).st_uid

def _UserName(uid):
  try:
    return pwd.getpwuid(uid).pw_name
  except KeyError:
    return str(uid)

def _GroupName(gid):
  try:
    return grp.getgrgid(gid).gr_name
  except KeyError:
    return str(gid)

class CFixer(object):
  """Makes the changes, or in a dry run lists them.  fChanges lists what
  was (or would be) changed and fProblems what was skipped and why."""

  def __init__(self, dry_run=False, quiet=False):
    self.fDryRun = dry_run
    self.fQuiet = quiet
    self.fChanges = []
    self.fProblems = []

  def _Change(self, msg):
    self.fChanges.append(msg)
    if not self.fQuiet:
      print('  %s%s' % ('would ' if self.fDryRun else '', msg))

  def _Problem(self, msg):
    self.fProblems.append(msg)
    sys.stderr.write('fixperms: %s\n' % msg)

  #-----------------------------------------------------------------------
  def _Ref(self, fd, path):
    """The path to reach entries of directory path, opened as fd: through
    the descriptor where the system allows, so that path being replaced by
    a link after it was opened changes nothing."""
    if fd is not None and os.path.isdir('/proc/self/fd'):
      return '/proc/self/fd/%d' % fd
    return path

  def _Open(self, path, want_dir):
    """(fd, st) for path, never following a link at its last component.
    fd is None in a dry run and when path is a link or (with want_dir)
    not a directory; st is None when path doesn't exist."""
    if self.fDryRun:
      try:
        return None, os.lstat(path)
      except OSError as exc:
        if exc.errno == errno.ENOENT:
          return None, None
        raise
    flags = kOpenFlags | (os.O_DIRECTORY if want_dir else 0)
    try:
      fd = os.open(path, flags)
    except OSError as exc:
      if exc.errno == errno.ENOENT:
        return None, None
      if exc.errno in kNotFollowedErrors:
        return None, os.lstat(path)
      raise
    try:
      return fd, os.fstat(fd)
    except Exception:
      os.close(fd)
      raise

  def _Close(self, fd):
    if fd is not None:
      os.close(fd)

  def _SetOwner(self, fd, path, st, uid, gid):
    if (st.st_uid, st.st_gid) == (uid, gid):
      return st
    self._Change('chown %s:%s %s' % (_UserName(uid), _GroupName(gid), path))
    if self.fDryRun:
      return st
    os.fchown(fd, uid, gid)
    return os.fstat(fd)      # chown can clear setuid/setgid bits

  def _SetMode(self, fd, path, st, mode):
    if stat.S_IMODE(st.st_mode) == mode:
      return
    self._Change('chmod %o %s' % (mode, path))
    if not self.fDryRun:
      os.fchmod(fd, mode)

  def _Apply(self, fd, path, st, uid, gid, mode):
    st = self._SetOwner(fd, path, st, uid, gid)
    self._SetMode(fd, path, st, mode)

  #-----------------------------------------------------------------------
  def _HasLinkAbove(self, base, path):
    """Whether a directory between base and path (both excluded) is a
    link.  Those directories are in ones apache can't write, so this
    only guards against a mistake."""
    rel = os.path.relpath(os.path.dirname(path), base)
    if rel == os.curdir:
      return False
    cur = base
    for part in rel.split(os.sep):
      cur = os.path.join(cur, part)
      if os.path.islink(cur):
        self._Problem('skipped %s: %s is a symlink' % (path, cur))
        return True
    return False

  def FixDir(self, path, uid, gid, mode, file_modes=None, only_named=False):
    """Create directory path if missing and set its owner and mode; then
    set those of the regular files directly in it, to kFileMode or the
    mode file_modes gives by name (only those named, with only_named)."""
    file_modes = file_modes or {}
    fd, st = self._Open(path, True)
    if st is None:
      self._Change('mkdir %s' % path)
      if self.fDryRun:
        return
      os.mkdir(path, 0o700)
      fd, st = self._Open(path, True)
    try:
      if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        self._Problem('skipped %s: %s, not a directory'
                      % (path, 'a symlink' if stat.S_ISLNK(st.st_mode)
                         else 'something else'))
        return
      self._Apply(fd, path, st, uid, gid, mode)
      ref = self._Ref(fd, path)
      names = sorted(file_modes) if only_named else sorted(os.listdir(ref))
      for name in names:
        self._FixFile(ref, path, name, uid, gid,
                      file_modes.get(name, kFileMode))
    finally:
      self._Close(fd)

  def _FixFile(self, ref, dir_path, name, uid, gid, mode):
    path = os.path.join(dir_path, name)
    try:
      fd, st = self._Open(os.path.join(ref, name), False)
    except OSError as exc:
      self._Problem('skipped %s: %s' % (path, exc))
      return
    try:
      if st is None or stat.S_ISDIR(st.st_mode):
        return      # gone, or a directory (listed in DATA_DIRS or not ours)
      if stat.S_ISLNK(st.st_mode):
        self._Problem('skipped symlink %s -> %s' % (path, os.readlink(path)))
        return
      if not stat.S_ISREG(st.st_mode):
        self._Problem('skipped %s: not a regular file' % path)
        return
      if st.st_nlink > 1:
        self._Problem('skipped %s: it has %d hard links' % (path, st.st_nlink))
        return
      self._Apply(fd, path, st, uid, gid, mode)
    except OSError as exc:
      self._Problem('could not fix %s: %s' % (path, exc))
    finally:
      self._Close(fd)

  #-----------------------------------------------------------------------
  def FixCodeDir(self, path, uid, gid=None, mode=None, skip=()):
    """Keep apache from changing the code in path: remove compiled Python
    not owned by uid, make uid's readable, and report other files uid
    doesn't own.  With mode, also set path's owner (uid:gid) and mode, and
    take write access for group and others off its other entries."""
    fd, st = self._Open(path, True)
    if st is None:
      return
    try:
      if fd is None and not self.fDryRun:
        self._Problem('skipped %s: not a directory' % path)
        return
      if mode is not None:
        self._Apply(fd, path, st, uid, gid, mode)
      ref = self._Ref(fd, path)
      for name in sorted(os.listdir(ref)):
        if name not in skip:
          self._FixCodeEntry(ref, path, name, uid, mode is not None)
    finally:
      self._Close(fd)

  def _FixCodeEntry(self, ref, dir_path, name, uid, no_write):
    path = os.path.join(dir_path, name)
    try:
      fd, st = self._Open(os.path.join(ref, name), False)
    except OSError as exc:
      self._Problem('skipped %s: %s' % (path, exc))
      return
    try:
      if st is None or stat.S_ISLNK(st.st_mode):
        return      # links are never followed; git may track some
      if name == kPycacheName and stat.S_ISDIR(st.st_mode):
        self._FixPycache(ref, name, fd, path, st, uid)
        return
      compiled = (stat.S_ISREG(st.st_mode)
                  and os.path.splitext(name)[1] in kCompiledExts)
      if compiled and st.st_uid != uid:
        self._Change('rm %s (owner %s)' % (path, _UserName(st.st_uid)))
        if not self.fDryRun:
          os.unlink(os.path.join(ref, name))
        return
      if st.st_uid != uid:
        self._Problem('%s is owned by %s, not %s'
                      % (path, _UserName(st.st_uid), _UserName(uid)))
      if compiled:
        self._SetMode(fd, path, st, kCompiledMode)
      elif no_write and st.st_mode & 0o022:
        self._SetMode(fd, path, st, stat.S_IMODE(st.st_mode) & ~0o022)
    except OSError as exc:
      self._Problem('could not fix %s: %s' % (path, exc))
    finally:
      self._Close(fd)

  def _FixPycache(self, parent_ref, name, fd, path, st, uid):
    """Python 3's compiled code directory path, open as fd: the same rule
    as for .pyc files beside the source.  Owned by uid, it is made 755,
    the files in it not owned by uid are removed and uid's made
    readable; owned by anyone else, it is removed with its files."""
    ref = self._Ref(fd, path)
    owned = st.st_uid == uid
    if not owned:
      self._Change('rm -r %s (owner %s)' % (path, _UserName(st.st_uid)))
    elif stat.S_IMODE(st.st_mode) != kPycacheMode:
      self._SetMode(fd, path, st, kPycacheMode)
    kept = False
    for entry in sorted(os.listdir(ref)):
      kept = self._FixPycacheEntry(ref, path, entry, uid, owned) or kept
    if not owned and not self.fDryRun:
      if kept:
        self._Problem('could not remove %s: it holds other entries' % path)
      else:
        os.rmdir(os.path.join(parent_ref, name))

  def _FixPycacheEntry(self, ref, dir_path, name, uid, owned_dir):
    """Returns whether the entry was kept."""
    path = os.path.join(dir_path, name)
    try:
      fd, st = self._Open(os.path.join(ref, name), False)
    except OSError as exc:
      self._Problem('skipped %s: %s' % (path, exc))
      return True
    try:
      if st is None:
        return False
      if stat.S_ISDIR(st.st_mode):
        self._Problem('skipped %s: a directory in %s' % (path, kPycacheName))
        return True
      if st.st_uid != uid or not owned_dir:
        # unlink() never follows a link, so a link is removed, not its target
        if owned_dir:
          self._Change('rm %s (owner %s)' % (path, _UserName(st.st_uid)))
        if not self.fDryRun:
          os.unlink(os.path.join(ref, name))
        return False
      if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        self._Problem('skipped %s: not a regular file' % path)
        return True
      if os.path.splitext(name)[1] in kCompiledExts:
        self._SetMode(fd, path, st, kCompiledMode)
      elif st.st_mode & 0o022:
        self._SetMode(fd, path, st, stat.S_IMODE(st.st_mode) & ~0o022)
      return True
    except OSError as exc:
      self._Problem('could not fix %s: %s' % (path, exc))
      return True
    finally:
      self._Close(fd)

  #-----------------------------------------------------------------------
  def Run(self):
    gid = _GroupId()

    # Code first, so nothing apache planted there is loaded later
    src_uid = _OwnerUid(SRC_DIR)
    self.FixCodeDir(SRC_DIR, src_uid)
    if not self._HasLinkAbove(SRC_DIR, WEBSITE_DIR):
      self.FixCodeDir(WEBSITE_DIR, src_uid, os.lstat(SRC_DIR).st_gid,
                      kWebsiteDirMode, skip=('cache',))

    for rel in SRC_DATA_DIRS:
      path = os.path.join(SRC_DIR, rel)
      if not self._HasLinkAbove(SRC_DIR, path):
        self.FixDir(path, src_uid, gid, kDirMode)

    # data/ itself, with the secrets at its top level only
    if not os.path.lexists(DATA_DIR):
      self._Problem('%s is missing' % DATA_DIR)
      return
    data_uid = _OwnerUid(DATA_DIR)
    self.FixDir(DATA_DIR, data_uid, gid, kDataRootMode,
                self._PrivateModes(DATA_DIR), only_named=True)
    for rel in DATA_DATA_DIRS:
      path = os.path.join(DATA_DIR, rel)
      if not self._HasLinkAbove(DATA_DIR, path):
        self.FixDir(path, data_uid, gid, kDirMode, self._PrivateModes(path))

  def _PrivateModes(self, dir_path):
    return dict((os.path.basename(p), kPrivateMode) for p in PRIVATE_FILES
                if os.path.dirname(p) == dir_path)

def fix(log=True, dry_run=False):
  """Fix ownership and permissions on the code and all data directories.
  Returns the CFixer, or None where nothing was done."""
  if sys.platform == 'darwin':
    if log:
      print("Skipping permission fix on macOS")
    return None
  if not dry_run and os.geteuid() != 0:
    sys.stderr.write('fixperms: must run as root (sudo); --test shows the '
                     'changes without making them\n')
    return None
  if log and not dry_run:
    print("Fixing code and data permissions...")
  fixer = CFixer(dry_run=dry_run, quiet=not log)
  fixer.Run()
  if log and not dry_run:
    print("Permissions fixed.")
  return fixer

if __name__ == '__main__':
  # On Python 3 a file name that isn't valid UTF-8 comes back from listdir()
  # with surrogate escapes, which a UTF-8 stdout would refuse to print;
  # print it escaped, as stderr already does (Python 2 prints the bytes)
  if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(errors='backslashreplace')
  dry_run = '--test' in sys.argv
  if dry_run:
    print("# Permission changes:")
  if fix(log='--quiet' not in sys.argv, dry_run=dry_run) is None \
     and sys.platform != 'darwin':
    sys.exit(1)
