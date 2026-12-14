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
# stderr of the book builds /print starts (start_book_build), appended to
kBookBuildLog = os.path.join(utils.kCacheLoc, 'book-builds.log')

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
  # /sheet/all's and each /sheet/print book with a cached PDF, which
  # their routes serve without checking (they don't build in a request)
  all_books.extend(tunejam.get_sheet_books())

  # Take all lock files first, so /print shows every book as rebuilding.
  # A book another process took meanwhile (a build started from /print)
  # is left to it.
  utils.CacheDir()      # a fresh checkout has no website/cache yet
  all_books = [book for book in all_books if take_book_lock(book.name)]
  # Files a killed build or request left half-written, even when no book
  # needs remaking (a build does this too)
  utils.RemoveLeftoverCacheFiles()

  # Regenerate all books as needed; each lock file is removed when its
  # book is done, and all of them if something unexpected stops the run
  try:
    for book in all_books:
      try:
        target, up_to_date = book._GetCacheFile('.pdf')
        if force or not up_to_date:
          if log:
            print("Regenerating book %s" % target)
          tunejam.generate_book_pdf(book, generate=True, force=force)
          _remove_failed_marker(book.name)
        else:
          if log:
            print("Book %s was up to date" % target)
      except (utils.CBookError, OSError) as e:
        # Keep the old PDF and go on to the other books.  OSError: a
        # cache file the other of maint and apache made that couldn't be
        # replaced (see utils.CacheFileUsable), a full disk, ...
        sys.stderr.write("Could not regenerate book %s: %s\n" % (book.name, e))
      finally:
        _remove_own_lock(book.name)
  finally:
    for book in all_books:
      _remove_own_lock(book.name)
  return True

def take_book_lock(book_name):
  """Make this process the book's builder: write its lock file holding
  'lock-<our pid>' and return True, or return False when a live process
  holds it.  Atomic (written aside, then linked into place), so two
  processes can't both take it and no reader sees it half written; a lock
  left by a dead process is replaced (whether maint's or apache's: the
  cache directory is writable by both)."""
  lock_file = utils.BookLockFile(book_name)
  tmp = '%s.%d.tmp' % (lock_file, os.getpid())
  with open(tmp, 'w') as f:
    f.write('lock-%d' % os.getpid())
  try:
    for attempt in (1, 2):
      try:
        os.link(tmp, lock_file)
        return True
      except FileExistsError:
        pid = utils.BookLockPid(book_name)
        if pid == os.getpid():
          return True
        if pid is not None or attempt == 2:
          return False
        try:
          os.unlink(lock_file)
        except FileNotFoundError:
          pass
    return False
  finally:
    os.unlink(tmp)

def build_books(urls):
  """Build the PDFs of the books /print/<url> serves ('all', 'flip',
  'book/<name>', 'event/<name>', ...) that still need it, for a detached
  process started by start_book_build.  A book another process is
  building is left to it.  Silent when all goes well; a failure goes to
  stderr (start_book_build's log) and the book's BookFailedFile."""
  books = []
  for url in urls:
    book = tunejam.book_for_url(url)
    if book is None:
      sys.stderr.write("No book at %s\n" % url)
    elif take_book_lock(book.name):
      books.append((url, book))
  try:
    for url, book in books:
      try:
        if tunejam.book_needs_build(book):
          tunejam.generate_book_pdf(book, generate=True, force=True)
        _remove_failed_marker(book.name)
      except Exception as e:
        import traceback
        sys.stderr.write("%s: could not build book %s: %s\n"
                         % (time.strftime('%Y-%m-%d %H:%M:%S'), book.name, e))
        traceback.print_exc()
        utils.WriteFileAtomic(utils.BookFailedFile(book.name), '%s\n' % e)
      finally:
        _remove_own_lock(book.name)
  finally:
    for url, book in books:
      _remove_own_lock(book.name)

def _remove_failed_marker(book_name):
  try:
    os.unlink(utils.BookFailedFile(book_name))
  except FileNotFoundError:
    pass

def start_book_build(urls):
  """Start build_books(urls) in a detached process and return at once,
  as start_rebuild_process does (a thread would die with the CGI
  process).  Its stderr is appended to kBookBuildLog."""
  import subprocess
  script = os.path.splitext(os.path.abspath(__file__))[0] + '.py'
  argv = [sys.executable, script, '--build-books', '--'] + list(urls)
  utils.CacheDir()
  devnull = open(os.devnull, 'r+')
  log = utils.OpenCacheLog(kBookBuildLog, 'a')
  try:
    subprocess.Popen(argv, stdin=devnull, stdout=devnull, stderr=log,
                     close_fds=True, preexec_fn=os.setsid)
  finally:
    devnull.close()
    log.close()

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
  log = utils.OpenCacheLog(kRebuildLog, 'w')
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

  if '--build-books' in sys.argv:
    # Books /print or /sheet found unbuilt (start_book_build): their
    # URLs (tunejam.book_for_url) follow '--'
    build_books(sys.argv[sys.argv.index('--') + 1:])
    sys.exit(0)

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
