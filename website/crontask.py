#!/home/maint/music/bin/python2.7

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

sys.path.append('/home/maint/music/src')

import tunejam
import utils

kConfigDir = os.path.join(utils.kDataDir, 'config')
kBookRegenLastRun = os.path.join(kConfigDir, 'books-last-regen.txt')
kBookRegenIntervalSeconds = 24 * 3600  # Once per day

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
    f.write(str(ts))

def regenerate_books(force=False, log=True):
  """Regenerate books as needed"""

  # Get valid lock file pid; returns None if pid does not exist
  def get_lock_pid(lock_file):
    if not os.path.exists(lock_file):
      return None

    f = open(lock_file, 'r')
    txt = f.read()
    f.close()
    if not txt.startswith('lock-'):
      return None

    try:
      pid = int(txt[len('lock-'):].strip())
    except ValueError:
      return None

    try:
      os.kill(int(pid), 0)
      return pid
    except OSError, exc:
      return None

  # Full books: metadata-only ones have no pages, so they can neither
  # tell whether their PDF is stale nor make it (that gave blank PDFs)
  all_books = tunejam.get_all_books(metadata_only=False)

  # Write all lock files first
  for book in all_books:
    if book is None:
      continue

    # There may already be another process rebuilding the books
    lock_file = os.path.join(utils.kCacheLoc, book.name+'.lock')
    pid = get_lock_pid(lock_file)
    if pid is None and os.path.exists(lock_file):
      os.unlink(lock_file)

    # Write lock file
    f = open(lock_file, 'w')
    f.write('lock-%s' % str(os.getpid()))
    f.close()

  # Regenerate all books as needed
  for book in all_books:
    if book is None:
      continue

    # Regenerate the book
    target, up_to_date = book._GetCacheFile('.pdf')
    if force or not up_to_date:
      if log:
        print("Regenerating book %s" % target)
      try:
        tunejam.generate_book_pdf(book, generate=True)
      except utils.CBookError as e:
        # Keep the old PDF and go on to the other books
        sys.stderr.write("Could not regenerate book %s: %s\n" % (book.name, e))
    else:
      if log:
        print("Book %s was up to date" % target)

    # Remove the lock file
    lock_file = os.path.join(utils.kCacheLoc, book.name+'.lock')
    try:
      os.unlink(lock_file)
    except OSError:
      pass


#########################################################################
if __name__ == '__main__':
  force = '--force' in sys.argv
  digest_only = '--digest-only' in sys.argv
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
    regenerate_books(force=force, log=log)
    _set_last_book_regen(time.time())
  elif log:
    hours_ago = elapsed / 3600
    print("Book regeneration: skipping (last run %.1f hours ago)" % hours_ago)

  # Send notification digest (12-hour throttle is inside the function)
  try:
    status = tunejam._SendNotificationDigest()
    if log:
      print(status)
  except Exception as e:
    import traceback
    sys.stderr.write("Notification digest failed: %s\n" % e)
    traceback.print_exc()
