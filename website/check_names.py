#!/home/maint/music/py3/bin/python3
"""List data files whose names fail utils.IsSafeName.

Tunes and events are looked up by name, and a name failing IsSafeName is
skipped (see utils.WarnUnsafeName), so a file with such a name is hidden
from the site.  deploy.sh runs this after pulling, so a rule change or a
bad name in the data repo shows up at deploy time instead of to users.

Prints nothing when every name passes; otherwise a short list.  Only
reports: always exits 0, so it never stops a deploy.

Usage:  check_names.py [data_dir]     (default: utils.kDataDir)
"""

import os
import sys

_kSrcDir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _kSrcDir not in sys.path:
  sys.path.insert(0, _kSrcDir)

import utils

# (directory relative to the data directory, extensions of named files);
# each directory's archive/ subdirectory is checked too
kNamedFileDirs = [
  ('db', ('.spec',)),
  ('tunes', ('.abc',)),
  ('recordings', ('.mp3', '.m4a')),
  ('events', ('.evt',)),
]

kMaxListed = 20

def FindUnsafeNames(data_dir):
  """Return the paths, relative to data_dir and sorted, of named data
  files (see kNamedFileDirs) whose name, without its extension, fails
  utils.IsSafeName.  Dot files and missing directories are skipped."""
  found = []
  for subdir, exts in kNamedFileDirs:
    for rel_dir in (subdir, os.path.join(subdir, 'archive')):
      dirname = os.path.join(data_dir, rel_dir)
      if not os.path.isdir(dirname):
        continue
      for fn in os.listdir(dirname):
        if fn.startswith('.'):
          continue
        base, ext = os.path.splitext(fn)
        if ext not in exts or not os.path.isfile(os.path.join(dirname, fn)):
          continue
        if not utils.IsSafeName(base):
          found.append(os.path.join(rel_dir, fn))
  return sorted(found)

def FormatReport(data_dir, unsafe):
  """Return the lines to print for the names in unsafe (none if empty)."""
  if not unsafe:
    return []
  lines = ['Warning: %d data file(s) in %s have names that fail utils.IsSafeName '
           '(letters, digits, _ and - only) and are hidden from the site; rename them:'
           % (len(unsafe), data_dir)]
  for path in unsafe[:kMaxListed]:
    lines.append('  %r' % (path,))
  if len(unsafe) > kMaxListed:
    lines.append('  ... and %d more' % (len(unsafe) - kMaxListed))
  return lines

def main(argv):
  data_dir = argv[1] if len(argv) > 1 else utils.kDataDir
  try:
    unsafe = FindUnsafeNames(data_dir)
  except (OSError, IOError) as exc:
    sys.stdout.write('Warning: could not check data file names in %s: %s\n'
                     % (data_dir, exc))
    return 0
  for line in FormatReport(data_dir, unsafe):
    sys.stdout.write(line + '\n')
  return 0

if __name__ == '__main__':
  sys.exit(main(sys.argv))
