#!/home/maint/music/py3/bin/python3

# Crontasks for the CGI production version of the website
#
# Designed to run hourly via /etc/cron.hourly/musicsite.sh, as maint
# (runuser -u maint), never as root: it imports tunejam.py and the rest of
# the site's code.  That script runs website/fixperms.py as root before and
# after it, so maint owns what apache created.
# Book regeneration is throttled to once per day (use --force to bypass).
# Notification digest is throttled to every 12 hours (inside
# _SendNotificationDigest itself).

import os
import sys
import time

# No access for others to the data files and books this creates, as for
# the CGI (see website/fixperms.py)
os.umask(0o007)

# src/, for utils and the rest (/home/maint/music/src on the server)
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tunejam
import utils

kConfigDir = os.path.join(utils.kDataDir, 'config')
kBookRegenLastRun = os.path.join(kConfigDir, 'books-last-regen.txt')
kBookRegenIntervalSeconds = 24 * 3600  # Once per day
# stderr of the rebuild started from the admin page (start_rebuild_process)
kRebuildLog = os.path.join(utils.kCacheLoc, 'rebuild-books.log')

def _get_last_book_regen():
  if not os.path.exists(kBookRegenLastRun):
    return 0.0
  try:
    with open(kBookRegenLastRun, 'r') as f:
      return float(f.read().strip())
  except:
    return 0.0

def _set_last_book_regen(ts):
  with open(kBookRegenLastRun, 'w') as f:
    f.write(utils.FloatText(ts))

def books_being_rebuilt():
  """Whether another live process is rebuilding books now"""
  for book in tunejam.get_all_books():
    if book is None:
      continue
    pid = utils.BookLockPid(book.name)
    if pid is not None and pid != os.getpid():
      return True
  return False

def regenerate_books(force=False, log=True):
  """Regenerate books as needed (all of them with force).  Returns False,
  doing nothing, when another process is already rebuilding books."""

  if books_being_rebuilt():
    if log:
      print("Books are already being rebuilt by another process")
    return False

  # Full books: metadata-only ones have no pages, so they can neither
  # tell whether their PDF is stale nor make it (that gave blank PDFs)
  all_books = [book for book in tunejam.get_all_books(metadata_only=False)
               if book is not None]

  # Write all lock files first, so /print shows every book as rebuilding
  # (Unlinking first: a stale one may belong to the other of maint and apache)
  utils.CacheDir()      # a fresh checkout has no website/cache yet
  for book in all_books:
    lock_file = utils.BookLockFile(book.name)
    if os.path.exists(lock_file):
      os.unlink(lock_file)
    with open(lock_file, 'w') as f:
      f.write('lock-%s' % str(os.getpid()))

  # Regenerate all books as needed; each lock file is removed when its
  # book is done, and all of them if something unexpected stops the run
  try:
    for book in all_books:
      try:
        target, up_to_date = book._GetCacheFile('.pdf')
        if force or not up_to_date:
          if log:
            print("Regenerating book %s" % target)
          try:
            tunejam.generate_book_pdf(book, generate=True, force=force)
          except utils.CBookError as e:
            # Keep the old PDF and go on to the other books
            sys.stderr.write("Could not regenerate book %s: %s\n" % (book.name, e))
        else:
          if log:
            print("Book %s was up to date" % target)
      finally:
        _remove_own_lock(book.name)
  finally:
    for book in all_books:
      _remove_own_lock(book.name)
  return True

def _remove_own_lock(book_name):
  lock_file = utils.BookLockFile(book_name)
  try:
    with open(lock_file, 'r') as f:
      mine = f.read().strip() == 'lock-%s' % str(os.getpid())
    if mine:
      os.unlink(lock_file)
  except (IOError, OSError):
    pass

def start_rebuild_process(force=True):
  """Start crontask.py --books-only in a detached process and return at
  once.  Under CGI the request's process exits once the response is
  written, which would kill a thread; the rebuild takes minutes.  Its
  stdout and stdin are closed and its stderr goes to kRebuildLog, so
  Apache doesn't wait on it.  Returns the log file's path."""
  import subprocess
  # The .py, not the .pyc that __file__ may name
  script = os.path.splitext(os.path.abspath(__file__))[0] + '.py'
  argv = [sys.executable, script, '--books-only', '--quiet']
  if force:
    argv.append('--force')
  utils.CacheDir()      # kRebuildLog's directory
  devnull = open(os.devnull, 'r+')
  log = open(kRebuildLog, 'w')
  try:
    subprocess.Popen(argv, stdin=devnull, stdout=devnull, stderr=log,
                     close_fds=True, preexec_fn=os.setsid)
  finally:
    devnull.close()
    log.close()
  return kRebuildLog


#########################################################################
if __name__ == '__main__':
  force = '--force' in sys.argv
  digest_only = '--digest-only' in sys.argv
  # Only rebuild books (the admin page's Rebuild All Books button)
  books_only = '--books-only' in sys.argv
  # --quiet (the hourly cron) prints only problems, which go to stderr:
  # cron mails any output, so routine progress would mail every hour
  log = '--quiet' not in sys.argv

  if digest_only:
    # Only send notification digest (used by Send Now button and before_request hook)
    try:
      tunejam._SendNotificationDigest()
    except Exception as e:
      import traceback
      sys.stderr.write("Notification digest failed: %s\n" % e)
      traceback.print_exc()
    sys.exit(0)

  # Regenerate books (once per day, unless --force)
  last_regen = _get_last_book_regen()
  elapsed = time.time() - last_regen
  if force or elapsed >= kBookRegenIntervalSeconds:
    # Not counted as a run when another process was already rebuilding
    if regenerate_books(force=force, log=log):
      _set_last_book_regen(time.time())
  elif log:
    hours_ago = elapsed / 3600
    print("Book regeneration: skipping (last run %.1f hours ago)" % hours_ago)

  if books_only:
    sys.exit(0)

  # Send notification digest (12-hour throttle is inside the function)
  try:
    status = tunejam._SendNotificationDigest()
    if log:
      print(status)
  except Exception as e:
    import traceback
    sys.stderr.write("Notification digest failed: %s\n" % e)
    traceback.print_exc()
