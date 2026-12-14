import os
import errno
import stat
import setsheets
import tempfile
import sys
import time
import collections
import random
import string
import io
from htmlgen import * 

# Configuration
kFontSize = 18
kFontName = 'TrebuchetMS'
kBoldFontName = 'TrebuchetMSBold'
if sys.platform == 'darwin':
    kFontLoc = '/Library/Fonts/Trebuchet MS.ttf'
    kBoldFontLoc = '/Library/Fonts/Trebuchet MS Bold.ttf'
    if not os.path.exists(kFontLoc):
        kFontLoc = '/System/Library/Fonts/Supplemental/Trebuchet MS.ttf'
        kBoldFontLoc = '/System/Library/Fonts/Supplemental/Trebuchet MS Bold.ttf'
else:
    kFontLoc = '/usr/share/fonts/webcore/trebuc.ttf'
    kBoldFontLoc = '/usr/share/fonts/webcore/trebucbd.ttf'
kUseCache = True
kDebugBookGeneration = False

# Set up reportlab fonts
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
kFont = TTFont(kFontName, kFontLoc)
kBoldFont = TTFont(kBoldFontName, kBoldFontLoc)
pdfmetrics.registerFont(kFont)
pdfmetrics.registerFont(kBoldFont)

_kSrcDir = os.path.abspath(os.path.dirname(__file__))
kBaseDir = os.path.dirname(_kSrcDir)
kDataDir = os.path.join(kBaseDir, 'data')
kExecutable = os.path.join(kBaseDir, 'bin/abcm2ps')
kDatabaseDir = os.path.join(kDataDir, 'db')
kDatabaseArchiveDir = os.path.join(kDataDir, 'db', 'archive')
kSheetMusicDir = os.path.join(kDataDir, 'tunes')
kSheetMusicArchiveDir = os.path.join(kDataDir, 'tunes', 'archive')
kImageDir = os.path.join(_kSrcDir, 'images')
kRecordingsDir = os.path.join(kDataDir, 'recordings')
kRecordingsArchiveDir = os.path.join(kDataDir, 'recordings', 'archive')
kCacheLoc = os.path.join(_kSrcDir, 'website', 'cache')
kEventsLoc = os.path.join(kDataDir, 'events')
kEventArchiveLoc = os.path.join(kEventsLoc, 'archive')
kJSDir = os.path.join(_kSrcDir, 'website', 'js')

def FloatText(value):
    """A number (a time.time() value, say) as data files have always held
    it: a float as Python 2's str() wrote it, to 12 significant digits
    with '.0' added to a whole number, so files written under Python 3
    match those written under 2.7 (Python 3's str() gives all 17)."""
    if not isinstance(value, float):
        return str(value)
    text = '%.12g' % value
    if text.lstrip('-').isdigit():
        text += '.0'
    return text

def OpenText(path, mode='r'):
    """Open a data file (.spec, .evt, .book, .abc, .profile, a token,
    a config or log file) as text: UTF-8, and with no newline
    translation, so a line read keeps its own ending (\r\n included)
    and only '\n' ends a line, as with Python 2's byte strings.  Writing
    turns no '\n' into anything else.  A byte that isn't UTF-8 (only a
    hand edit could leave one) reads as U+FFFD rather than failing the
    page."""
    if 'b' in mode:
        raise ValueError('OpenText is for text; use open() for bytes')
    errors = 'replace' if mode.startswith('r') and '+' not in mode else 'strict'
    return io.open(path, mode, encoding='utf-8', errors=errors, newline='\n')

for _d in (kEventArchiveLoc, kDatabaseArchiveDir, kSheetMusicArchiveDir, kRecordingsArchiveDir):
    if not os.path.exists(_d):
        os.mkdir(_d)
        
from reportlab import rl_config
rl_config.warnOnMissingFontGlyphs = 0

def CacheDir(subdir=None):
    """kCacheLoc, or its subdirectory subdir ('tune', 'tuneset', 'book'),
    created if missing.  website/cache is git-ignored, so a fresh checkout
    has none until fixperms.py (deploy.sh, the hourly cron) makes it with
    its apache-writable mode, or this makes it first."""
    path = kCacheLoc if subdir is None else os.path.join(kCacheLoc, subdir)
    os.makedirs(path, exist_ok=True)
    return path

def CacheFileUsable(fn, replaced_by_rename=False):
    """Whether this process can read and write cache file fn, removing
    one it can't (unless replaced_by_rename) so its writer can create it
    afresh.  A web request writes apache:apache 660 files, which maint
    (the hourly cron, a rebuild started over ssh) can't read or write
    until the next fixperms.py makes them maint's; the cache directories
    (maint:apache 2770) let either remove or rename over the other's.
    replaced_by_rename: its writers rename a new file over it
    (WriteFileAtomic, ConcatenatePDFFiles), so it is kept, still
    servable, until then.  True for a missing file."""
    if not os.path.exists(fn) or os.access(fn, os.R_OK | os.W_OK):
        return True
    if not replaced_by_rename:
        try:
            os.unlink(fn)
        except FileNotFoundError:
            pass
    return False

def OpenCacheLog(path, mode):
    """open(path, mode) for a log in the cache, replacing a log this
    process can't write (the other of maint and apache made it: see
    CacheFileUsable) rather than failing"""
    try:
        return open(path, mode)
    except PermissionError:
        os.unlink(path)
        return open(path, mode)

# What BookLockPid gives for a lock file this process can't read
kUnreadableLockPid = -1

def BookLockFile(book_name):
    """The file that marks a book as being rebuilt: it holds 'lock-<pid>'
    of the process rebuilding it (see crontask.regenerate_books)"""
    return os.path.join(kCacheLoc, book_name + '.lock')

def BookFailedFile(book_name):
    """The file a detached book build (crontask.build_books) writes when it
    fails, so /print shows the failure for a while instead of starting the
    same failing build again on every refresh; removed when a build works"""
    return os.path.join(kCacheLoc, book_name + '.failed')

def BookPDFFile(book_name):
    """The book's cached PDF (what CBook._GetCacheFile('.pdf') names),
    without reading the book's tunes to tell whether it is stale"""
    return os.path.join(kCacheLoc, 'book', book_name + '.pdf')

def BookLockPid(book_name):
    """The pid of the live process rebuilding the book, or None when there
    is no lock file or the process that wrote it is gone (a rebuild cut off
    partway leaves its lock file behind).  kUnreadableLockPid for a lock
    this process can't read (apache's, seen by maint before the next
    fixperms.py makes it maint's): counted as held, since a live build
    may hold it."""
    try:
        with OpenText(BookLockFile(book_name)) as f:
            txt = f.read()
    except PermissionError:
        return kUnreadableLockPid
    except IOError:
        return None
    if not txt.startswith('lock-'):
        return None
    try:
        pid = int(txt[len('lock-'):].strip())
    except ValueError:
        return None
    if pid <= 0 or not _PidAlive(pid):
        return None
    return pid

def _PidAlive(pid):
    """Whether process pid is running"""
    try:
        os.kill(pid, 0)
    except OSError as exc:
        # EPERM: alive, but another user's (apache's rebuild seen by maint's cron)
        return exc.errno == errno.EPERM
    return True

# A book's pages are written to files of their own, named for the process
# making them (page-<pid>-<random>-<n>.pdf in the tuneset cache), joined
# into the book and then removed.  A shared name (the page's tunes) let
# two books with the same tune set (flip and flip-by-time, session books)
# built at once by different processes rewrite each other's page while
# gs joined it.
kBookPagePrefix = 'page-'
# A page file older than this is a leftover even if its pid is alive
# again (reused): no build takes this long (see kToolTimeoutSeconds)
kBookPageMaxAge = 24 * 60 * 60

def NewBookPagePaths(count):
    """count unused page file names for one book build: see
    kBookPagePrefix.  The caller removes them (RemoveBookPages)."""
    dirname = CacheDir('tuneset')
    token = '%d-%s' % (os.getpid(), os.urandom(4).hex())
    return [os.path.join(dirname, '%s%s-%d.pdf' % (kBookPagePrefix, token, i + 1))
            for i in range(count)]

def RemoveBookPages(paths):
    """Remove the page files a book build made (those of paths that exist)"""
    for path in paths:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

def CacheAsideName(target):
    """The name to write a new target under before renaming it over
    target, for a cache file other processes may read meanwhile (a tune's
    EPS, PNG or sheet PDF, which any book build may be joining):
    <name>.<pid>-<random>.tmp<ext>, keeping the extension, which abcm2ps
    and gs go by.  RemoveLeftoverCacheFiles removes one a killed process
    left."""
    root, ext = os.path.splitext(target)
    return '%s.%d-%s.tmp%s' % (root, os.getpid(), os.urandom(4).hex(), ext)

import re as _re
# CacheAsideName's names, with abcm2ps's numbered form (name001.ext)
_kAsideNameRE = _re.compile(r'\.(\d+)-[0-9a-f]{8}\.tmp(?:001)?(?:\.\w+)?$')

def RemoveLeftoverCacheFiles():
    """Remove the files a killed build (or a machine that went down) left
    in the cache: book pages (kBookPagePrefix) and files written aside
    (CacheAsideName) of a process that is gone, or older than
    kBookPageMaxAge.  Also removes the book pages of the old shared
    naming (<tune>-<tune>-<tune>.pdf), which nothing reads now.  Either
    of maint and apache can remove the other's files (the cache
    directories are maint:apache 2770)."""
    now = time.time()
    for subdir in ('tuneset', 'tune'):
        dirname = CacheDir(subdir)
        for fn in os.listdir(dirname):
            path = os.path.join(dirname, fn)
            pid = None
            if subdir == 'tuneset' and fn.startswith(kBookPagePrefix):
                pid = fn[len(kBookPagePrefix):].split('-', 1)[0]
            elif _kAsideNameRE.search(fn):
                pid = _kAsideNameRE.search(fn).group(1)
            elif not (subdir == 'tuneset' and fn.endswith('.pdf')):
                continue
            if pid is not None:
                try:
                    age = now - os.path.getmtime(path)
                    if _PidAlive(int(pid)) and age < kBookPageMaxAge:
                        continue
                except (ValueError, FileNotFoundError):
                    continue
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

kSections = [
    ('reel', 'Reels', 'Reel'),
    ('jig', 'Jigs', 'Jig'),
    ('slip', 'Slip Jigs', 'Slip Jig'), 
    ('rag', 'Rags', 'Rag'),
    ('march', 'Marches', 'March'),
    ('waltz', 'Waltzes', 'Waltz'),
    ('polka', 'Polkas', 'Polka'),
    ('polska', 'Polskas', 'Polska'),
    ('hornpipe', 'Hornpipes', 'Hornpipe'),
    ('strathspey', 'Strathspeys', 'Strathspey'),
    ('rant', 'Rants', 'Rant'), 
    ('slide', 'Slides', 'Slide'), 
    ('other', 'Others', 'Other'),
    ('air', 'Airs', 'Air'), 
    ('incomplete', 'Incomplete Listings', ''), 
]

kSectionTitles = {name: title for name, title, class_name in kSections}
kSectionClasses = {name: class_name for name, title, class_name in kSections}

kDefaultsByType = {
    'reel':       {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'jig':        {'meter': '6/8', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'slip':       {'meter': '9/8', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'waltz':      {'meter': '3/4', 'unit': '1/8', 'measures': 16, 'rows': 4},
    'polka':      {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'march':      {'meter': '4/4', 'unit': '1/8', 'measures': 16, 'rows': 4},
    'hornpipe':   {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'strathspey': {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'polska':     {'meter': '3/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'slide':      {'meter': '6/8', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'rag':        {'meter': '4/4', 'unit': '1/4', 'measures': 8, 'rows': 2},
    'rant':       {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'air':        {'meter': '3/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
    'other':      {'meter': '4/4', 'unit': '1/8', 'measures': 8, 'rows': 2},
}

kTimeSignatures = [
    ('2/4 and 4/4', ('reel', 'rag', 'march', 'hornpipe', 'polka', 'strathspey')),
    ('6/8', ('jig',)),
    ('9/8', ('slip', )), 
    ('3/4', ('waltz', 'polska', )),
    ('Other Tunes', ('other', )), 
]

class CTune:
    def __init__(self, name):
        self.name = name
        self.title = None
        self.structure = None
        self.author = None
        self.klass = None
        self.origin = None
        self.history = None
        self.comment = None
        self.url = None
        self.ref = None
        self.key = None
        self.unit = ''
        self.meter = ''
        self.notes = ''
        self.raw_notes = ''
        self.chords = ''
        self.sheet = ''
        self.owner = None
        self._field_order = []  # Track original field order for round-trip fidelity

    def ReadDatabase(self):
        """Read one file from the tunes database.  Returns CTune named tuple"""
        
        if self.title:
            return
        
        fullpath = self._GetSpecFile()
        if fullpath is None:
            error("Could not find spec for %s" % self.name)
            
        f = OpenText(fullpath)
        lines = f.readlines()
        f.close()
    
        kFieldMap = {
            'T': 'title',
            'A': 'author',
            'C': 'klass',
            'O': 'origin',
            'H': 'history',
            '#': 'comment',
            'U': 'url',
            'R': 'ref',
            'K': 'key',
            'L': 'unit',
            'M': 'meter',
            'S': 'structure',
            'W': 'owner',
        }
        
        kPartMap = {
            0: 'A',
            1: 'B',
            2: 'C',
            3: 'D',
            4: 'E',
            5: 'F',
            6: 'G',
            7: 'H',
            8: 'I',
            9: 'J',
        }
    
        part = 0
        notes_part = 0
        for line in lines:
            if part == 0 and line.startswith('#'):
                continue
            if line.strip() == '--':
                part += 1
    
            elif part == 0:
                found = False
                for key, field in kFieldMap.items():
                    if line.startswith('%s:'%key):
                        existing = getattr(self, field, None)
                        if existing:
                            value = existing + '\n' + line[len(key)+1:].strip()
                        else:
                            value = line[len(key)+1:].strip()
                        if key == 'K':
                            value = value.split()
                            value = value[0]
                        setattr(self, field, value)
                        if key not in self._field_order:
                            self._field_order.append(key)
                        found = True
                        break
                if not found:
                    error("Invalid line: %s: %s" % (fullpath, line))
                    
            elif part == 1:
                self.raw_notes += line
                spec = '"%s part"' % kPartMap[notes_part]
                if self.key and self.key.find('/') > 0:
                    keys = self.key.split('/')
                    curr_key = keys[notes_part]
                    self.notes += 'K:%s\n' % curr_key
                self.notes += spec + line
                notes_part += 1
    
            elif part == 2:
                self.chords += line.rstrip() + '\n'
    
        if part != 2:
            error("Missing one or more parts: %s" % fullpath)
            
        if self.klass is None:
            self.klass = 'unknown'        

    def WriteChords(self, new_chords_text):
        """Replace the chord section (after second --) in the .spec file."""

        # Skip write if only trailing whitespace or blank lines differ
        def _strip_trailing(text):
            lines = [l.rstrip() for l in text.splitlines()]
            while lines and not lines[-1]:
                lines.pop()
            return '\n'.join(lines)
        if _strip_trailing(new_chords_text) == _strip_trailing(self.chords):
            return

        fullpath = self._GetSpecFile()
        if fullpath is None:
            error("Could not find spec for %s" % self.name)

        f = OpenText(fullpath)
        lines = f.readlines()
        f.close()

        # Find the second -- delimiter
        delim_count = 0
        cut_index = None
        for i, line in enumerate(lines):
            if line.strip() == '--':
                delim_count += 1
                if delim_count == 2:
                    cut_index = i
                    break

        if cut_index is None:
            error("Could not find chord section in %s" % fullpath)

        # Keep everything up to and including the second --
        new_lines = lines[:cut_index + 1]

        # Add new chord text
        for line in new_chords_text.splitlines():
            new_lines.append(line + '\n')

        f = OpenText(fullpath, 'w')
        f.writelines(new_lines)
        f.close()

        # Update in-memory chords
        self.chords = new_chords_text.rstrip() + '\n'

    def WriteSpec(self):
        """Write the entire .spec file from in-memory state."""

        fullpath = self._GetSpecFile()
        if fullpath is None:
            # New tune: create the file
            if not IsSafeName(self.name):
                raise CUnsafePathError('Bad tune name: %r' % (self.name,))
            fn = self.name + '.spec'
            fullpath = os.path.join(kDatabaseDir, fn)

        lines = []

        # Map field keys to how they should be written
        kFieldToAttr = {
            'T': 'title',
            'W': 'owner',
            'C': 'klass',
            'S': 'structure',
            'A': 'author',
            'O': 'origin',
            'H': 'history',
            'U': 'url',
            'R': 'ref',
            'K': 'key',
            'L': 'unit',
            'M': 'meter',
        }
        # Multi-line fields where each \n-separated value gets its own line
        kMultiLineFields = {'H', 'U', 'R'}

        # Use original field order if available, otherwise default
        if self._field_order:
            field_order = list(self._field_order)
            # Add any fields not in the original order (new fields added during edit)
            for key in ('T', 'W', 'C', 'S', 'A', 'O', 'H', 'U', 'R', 'K', 'L', 'M'):
                if key not in field_order:
                    field_order.append(key)
        else:
            field_order = ['T', 'W', 'C', 'S', 'A', 'O', 'H', 'U', 'R', 'K', 'L', 'M']

        # Metadata section
        for key in field_order:
            attr = kFieldToAttr.get(key)
            if attr is None:
                continue
            value = getattr(self, attr, None)
            if not value and key not in self._field_order:
                continue  # Skip fields not in original file that have no value
            if value is None:
                value = ''
            what = 'tune %s' % {'klass': 'type', 'ref': 'reference',
                                'unit': 'note length'}.get(attr, attr)
            if key in kMultiLineFields:
                for sub_line in NormalizeNewlines(value).split('\n'):
                    CheckSingleLine(sub_line, what)
                    if sub_line.strip():
                        lines.append('%s:%s\n' % (key, sub_line if key == 'H' else sub_line.strip()))
                    elif key in self._field_order:
                        # Preserve empty lines for fields present in original file
                        lines.append('%s:\n' % key)
            else:
                lines.append('%s:%s\n' % (key, CheckSingleLine(value, what)))

        # Notes section
        lines.append('--\n')
        if self.raw_notes:
            for n_line in self.raw_notes.rstrip('\n').split('\n'):
                lines.append(n_line + '\n')

        # Chords section
        lines.append('--\n')
        if self.chords:
            for c_line in self.chords.rstrip('\n').split('\n'):
                lines.append(c_line + '\n')

        WriteFileAtomic(fullpath, ''.join(lines))

    def InvalidateCaches(self):
        """Remove cached files for this tune to force regeneration."""
        cache_dir = os.path.join(kCacheLoc, 'tune')
        if not os.path.exists(cache_dir):
            return
        prefix = self.name + '-'
        for fn in os.listdir(cache_dir):
            if fn.startswith(prefix):
                os.remove(os.path.join(cache_dir, fn))

    def _GetSpecFile(self):

        if not IsSafeName(self.name):
            WarnUnsafeName('tune', self.name, kDatabaseDir, ('.spec',))
            return None
        fn = self.name + '.spec'
        fullpath = os.path.join(kDatabaseDir, fn)
        if os.path.isfile(fullpath):
            return fullpath
        else:
            return None

    def _GetSheetMusicFile(self):
        
        fn = self.name + '.abc'        
        fullpath = os.path.join(kSheetMusicDir, fn)
        if os.path.isfile(fullpath):
            return fullpath
        else:
            return None
        
    def AsDict(self):
        d = {}
        for attrib in dir(self):
            if not attrib.startswith('_'):
                d[attrib] = getattr(self, attrib)

        # For the ABC templates: a .spec with no K: line leaves key None,
        # which would be written as "K:None"
        if d.get('key') is None:
            d['key'] = ''
        d['fullkey'] = self._FullKey()
                
        return d
                
                
    def Type(self):
        return self.klass.split(',')[0].capitalize()
    
    def TypePlural(self):
        ttype = self.klass.split(',')[0]
        if ttype == 'waltz':
            return 'Waltzes'
        elif ttype == 'march':
            return 'Marches'
        elif ttype == 'slip':
            return 'Slip Jigs'
        else:
            return ttype.capitalize() + 's'
    
    def GetKeyString(self):
        keys = self.key
        if not keys:
            return ''
        keys = keys.split('/')
        key_str = []
        for key in keys:
            if key.endswith('m'):
                key_str.append(key[:-1] + " Minor")
            elif key.endswith('mix'):
                key_str.append(key[:-3] + " Modal")
            else:
                key_str.append(key + " Major")
        key_str = ' / '.join(key_str)
        return key_str
    
    def GetRecording(self):
        # Prefer mp3 because idiotically m4a does not work in Safari
        if not IsSafeName(self.name):
            WarnUnsafeName('recording', self.name, kRecordingsDir, ('.mp3', '.m4a'))
            return None, None, None
        for enc in ['.mp3', '.m4a']:
            recording = os.path.join(kRecordingsDir, self.name+enc)
            if os.path.isfile(recording):
                if enc == '.mp3':
                    mtype = 'audio/mpeg'
                else:
                    mtype = 'audio/x-m4a'
                return '/recording/' + self.name + enc, mtype, recording
        return None, None, None
    
    def GetActionIcons(self, index=False, icons=['sheet', 'print', 'abc', 'play']):
        
        all_actions = {
            'sheet': self.__GetSheetIcon,
            'print': self.__GetPrintIcon,
            'abc': self.__GetABCIcon,
            'play': self.__GetPlayIcon,
        }
        
        if index:
            to_try = [all_actions[i] for i in icons]
        else:
            to_try = [all_actions[i] for i in reversed(icons)]
            
        retval = []
        for action in to_try:
            icon = action(index, len(retval) + 1)
            if icon:
                retval.append(icon)
                
        return retval
    
    def __GetSheetIcon(self, index, pos):
        hclass, size = self.__GetIconInfo(index, pos)
        if self.ReadSheetMusic() is not None:
            sheet = CImage(src='/image/notes.png', hclass=hclass,
                           href='/sheet/view/%s' % self.name, width=size, height=size)
        else:
            sheet = ''

        return sheet

    def __GetPrintIcon(self, index, pos):
        hclass, size = self.__GetIconInfo(index, pos)
        if self.ReadSheetMusic() is not None:
            sheet = CImage(src='/image/print-icon.png', hclass=hclass,
                           href='/sheet/print/%s' % self.name, width=size, height=size)
        else:
            sheet = ''

        return sheet

    def __GetABCIcon(self, index, pos):
        hclass, size = self.__GetIconInfo(index, pos)
        if self.ReadSheetMusic() is not None:
            sheet = CImage(src='/image/abc.png', hclass=hclass,
                           href='/sheet/abc/%s' % self.name, width=size, height=size)
        else:
            sheet = ''

        return sheet

    def __GetPlayIcon(self, index, pos):
        self.ReadDatabase()
        recording, mimetype, filename = self.GetRecording()
        hclass, size = self.__GetIconInfo(index, pos)
        if recording is not None:
            mtime = int(os.path.getmtime(filename))
            play = CImage(src='/image/speaker_louder_32.png', hclass=hclass,
                          href='/recording/%s?v=%d' % (self.name, mtime), width=size, height=size)
        elif not index:
            play = CImage(src='/image/speaker_louder_disabled_32.png', hclass=hclass,
                          width=size, height=size)
        else:
            play = ''

        return play

    def __GetIconInfo(self, index, pos):
        if index:
            hclass = 'action-icon-index'
            size = 16
        else:
            hclass = 'action-icon-%i' % pos
            size = 32
        return hclass, size

    def MakeNotes(self):
        """Generate only the reminder for the tune, as ABC"""

        kFormat = """X:0
K:%(key)s
L:%(unit)s
M:%(meter)s
%(notes)s
"""
        notes = self.__NotesWithMeterOnEachLine()
        d = self.AsDict().copy()
        d['notes'] = notes
        
        return kFormat % d
        
    def ReadSheetMusic(self):
        """Get the notes for this tune, in ABC, or None if not available"""

        if self.sheet:
            return self.sheet
        
        fn = self._GetSheetMusicFile()
        if fn is None:
            return None
        
        with OpenText(fn) as f:
            self.sheet = f.read()
            return self.sheet
        
    def MakeNotesSVGFile(self):
    
        try:
            self.ReadDatabase()
        except:
            return None
        
        if not self._HasMelodyOrReport():
            return None
        abc = self.MakeNotes()
        target, up_to_date = self._GetCacheFile('notes.svg')
        if not up_to_date:
            return ABCToPostscript(abc, svg=True, target=target, subject=self._Subject())

        return target

    def MakeNotesEPSFile(self):

        try:
            self.ReadDatabase()
        except:
            return None

        if not self._HasMelodyOrReport():
            return None
        abc = self.MakeNotes()
        target, up_to_date = self._GetCacheFile('notes.eps')
        if not up_to_date:
            return ABCToPostscript(abc, eps=True, target=target, subject=self._Subject())

        return target

    def _Subject(self):
        """How tool failures name this tune on stderr"""
        return 'tune %s' % self.name

    def HasMelody(self):
        """Whether the melody reminder (the notes section of the .spec)
        has any notes, not only bar lines, chords or comments.  One with
        none (tully_crine's is just "|") makes an EPS gs can't render."""
        import re
        notes = self.raw_notes or ''
        notes = re.sub(r'"[^"]*"', '', notes)    # chord and part names
        notes = re.sub(r'(?m)%.*$', '', notes)    # comments
        notes = re.sub(r'(?m)^[A-Za-z]:.*$', '', notes)    # K:, M:, ... fields
        notes = re.sub(r'!\S*?!|\+\S*?\+', '', notes)    # decorations
        return re.search(r'[A-Ga-g]', notes) is not None

    def _HasMelodyOrReport(self):
        """HasMelody, saying once on stderr that the reminder is left out"""
        if self.HasMelody():
            return True
        ReportOnce(self._Subject(), '%s: no melody in its .spec, so no melody reminder'
                   % self._Subject())
        return False
        
    def MakeSheetMusicEPSFile(self):
        
        try:
            self.ReadDatabase()
        except:
            return None
        
        abc = self.ReadSheetMusic()
        if abc is None:
            # Only some tunes have full sheet music (data/tunes/<name>.abc)
            return None
        target, up_to_date = self._GetCacheFile('sheet.eps')
        if not up_to_date:
            return ABCToPostscript(abc, eps=True, target=target, width='7in',
                                   subject=self._Subject())

        return target

    def MakeNotesPNGFile(self, density=600):

        eps_file = self.MakeNotesEPSFile()
        if eps_file is None:
            return None
        png_file, up_to_date = self._GetCacheFile('notes.png')
        if up_to_date:
            return png_file
        return self._EPSToPNG(eps_file, png_file, density)

    def MakeSheetMusicPNGFile(self, density=600):

        eps_file = self.MakeSheetMusicEPSFile()
        if eps_file is None:
            return None
        png_file, up_to_date = self._GetCacheFile('sheet.png')
        if up_to_date:
            return png_file
        return self._EPSToPNG(eps_file, png_file, density)

    def _EPSToPNG(self, eps_file, png_file, density):
        """Render eps_file to png_file with gs; returns png_file, or None
        (reported on stderr) if gs fails, leaving no partial PNG behind.
        gs writes aside (CacheAsideName), renamed over png_file, since a
        book build in another process may be reading png_file."""
        aside = CacheAsideName(png_file)
        try:
            status, output = _RunGhostscript(['-sDEVICE=pngmono', '-r%i' % density, '-dEPSCrop',
                                              '-sOutputFile=' + aside, eps_file])
            if status != 0 or not os.path.exists(aside):
                ReportToolFailure(self._Subject(), 'gs', output)
                if os.path.exists(png_file):
                    os.remove(png_file)
                return None
            os.rename(aside, png_file)
        finally:
            if os.path.exists(aside):
                os.remove(aside)
        return png_file

    def MakeSheetMusicPDFFile(self):
        """Generate a paginated PDF of the full sheet music, with US letter
        pages.  gs writes it aside (CacheAsideName), renamed into place,
        since a sheet book build in another process may be joining it."""

        try:
            self.ReadDatabase()
        except:
            return None

        abc = self.ReadSheetMusic()
        if abc is None:
            # Only some tunes have full sheet music (data/tunes/<name>.abc)
            return None
        pdf_file, up_to_date = self._GetCacheFile('sheet.pdf')
        if up_to_date:
            return pdf_file

        ps_file = ABCToPostscript(abc, width='7in', subject=self._Subject())
        if ps_file is None:
            return None

        aside = CacheAsideName(pdf_file)
        try:
            status, output = _RunGhostscript(['-sDEVICE=pdfwrite', '-sPAPERSIZE=letter',
                                              '-dFIXEDMEDIA', '-dPDFFitPage',
                                              '-sOutputFile=' + aside, ps_file])
            if status != 0 or not os.path.exists(aside):
                ReportToolFailure(self._Subject(), 'gs', output)
                if os.path.exists(pdf_file):
                    os.remove(pdf_file)
                return None
            os.rename(aside, pdf_file)
        finally:
            os.remove(ps_file)
            if os.path.exists(aside):
                os.remove(aside)

        return pdf_file
        
    def MakeNotesLarge(self):
        """Generate large form of notes"""

        kFormat = """%%%%scale 2.0
%%%%begintext
%(title)s - %(fullkey)s
%%%%endtext
%%%%scale 0.9
K:%(key)s
L:%(unit)s
M:%(meter)s
%(notes)s
"""
        notes = self.__NotesWithMeterOnEachLine()
        d = self.AsDict().copy()
        d['notes'] = notes
        
        return kFormat % d
        
    def MakeChordsLarge(self, prepend_title=''):
        """Generate large form of chords, in abc format"""
        
        kFormat = """%%%%scale 2.0
%%%%textfont Times-Roman
%%%%begintext
%(prepend_title)s%(title)s - %(fullkey)s - %(meter)s
%%%%endtext
%%%%textfont Monaco
%%%%scale 1.4
%%%%begintext
%(chords)s
%%%%endtext
"""
        d = self.AsDict().copy()
        d['prepend_title'] = prepend_title
        
        return kFormat % d
    
    def MakeCardSmall(self):
        """Generate small form of cheat sheet card"""
        
        kFormat = """%%%%textfont Times-Roman
%%%%scale 5.0
T:%(title)s - %(fullkey)s
%%%%scale 0.9
K:%(key)s
L:%(unit)s
M:%(meter)s
%%%%multicol start
%%%%leftmargin 0.25in
%%%%rightmargin 5.0in
%(notes)s
%%%%multicol new
%%%%textfont Monaco
%%%%rightmargin 0.5in
%%%%scale 1.0
%%%%begintext right
%(chords)s
%%%%endtext
%%%%multicol end
"""

        notes = self.__NotesWithMeterOnEachLine()
        d = self.AsDict().copy()
        d['notes'] = notes
        chords = d['chords'].strip().splitlines()
        if len(chords) < 8:
            chords += [''] * (8 - len(chords))
        chords = '\n'.join(chords)
        d['chords'] = chords
        
        return kFormat % d

    def MakeCardRing(self):
        """Generate ring form of cheat sheet card"""
        
        kFormat = """%%%%textfont Times-Roman
%%%%scale 3.0
T:
T:%(title)s - %(fullkey)s
%%%%scale 0.9
K:%(key)s
L:%(unit)s
M:%(meter)s
%%%%multicol start
%%%%leftmargin 2.5in
%%%%rightmargin 3.5in
%%%%scale 0.7
%(notes)s
%%%%multicol new
%%%%textfont Monaco
%%%%rightmargin 0.5in
%%%%scale 0.8
%%%%begintext right

%(chords)s
%%%%endtext
%%%%multicol end
"""

        notes = self.__NotesWithMeterOnEachLine()
        d = self.AsDict().copy()
        d['notes'] = notes
        chords = d['chords'].strip().splitlines()
        if len(chords) < 11:
            chords += [''] * (11 - len(chords))
        chords = '\n'.join(chords)
        d['chords'] = chords
        
        return kFormat % d

    def MakeFlipBook(self, pos):
        """Generate form of cheat sheet card used in flip book"""

        kFormat = """%%%%textfont Times-Roman
%%%%scale 5.0
T:%(title)s - %(fullkey)s - %(tune_type)s
%%%%scale 0.8
K:%(key)s
L:%(unit)s
M:%(meter)s
%%%%multicol start
%%%%leftmargin 1.0in
%%%%rightmargin 4.5in
%(notes)s
%%%%multicol new
%%%%textfont Monaco
%%%%rightmargin 0.75in
%%%%scale 0.9
%%%%begintext right
%(chords)s
%%%%endtext
%%%%multicol new
%%%%textfont Monaco
%%%%rightmargin 0.25in
%%%%scale 1.0
%%%%begintext right
%(vspacer)s
%%%%endtext
%%%%multicol end
"""

        notes = self.__NotesWithMeterOnEachLine()
        d = self.AsDict().copy()
        d['notes'] = notes
        d['vspacer'] = '\n' * 9
        d['tune_type'] = self.Type()

        return kFormat % d

    def MakeChordsDrawing(self):
        
        # Import necessary modules
        from reportlab.lib import colors
        from reportlab.graphics.shapes import Drawing, Rect, Line, String
    
        # Set up font

        hpadding = kFont.stringWidth("N", kFontSize)
        
        # Create parts / chords table
        chords = ParseChords(self.chords)
        parts = []
        row_count = 0
        col_chars = [''] * 6
        
        def row_append(row, s):
            col = len(row)
            if kFont.stringWidth(s, kFontSize) > kFont.stringWidth(col_chars[col], kFontSize):
                col_chars[col] = s
            row.append(s)
            
        for i, part in enumerate(chords):
            rows = []
            row = []
            for i, measure in enumerate(part):
                if measure != '|:' and not row:
                    row_append(row, '')
                if measure == '|:':
                    row_append(row, ':')
                elif measure == ':|':
                    row_append(row, ':')
                else:
                    row_append(row, measure)
                if len(row) == 5 and (i + 1 >= len(part) or part[i+1] != ':|'):
                    row_append(row, '')
                    rows.append(row)
                    row = []
                elif len(row) == 6:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
                
            parts.append(rows)
            row_count += len(rows)
            rows = []
            
        # Compute column widths
        col_widths = [0] * 6
        for i, chars in enumerate(col_chars):
            chars_width = kFont.stringWidth(chars, kFontSize)
            if i in (0, 5):
                col_widths[i] = chars_width
            else:
                col_widths[i] = chars_width + 2 * hpadding
        
        # Determine size of chord chart
        if row_count > 6:
            row_height = kFontSize * 1.4
        elif row_count > 4:
            row_height = kFontSize * 1.6
        else:
            row_height = kFontSize * 1.8
        width = sum(col_widths)
        height = row_height * row_count

        # Create drawing
        drawing = Drawing(width, height)
        
        # Draw chord chart
        v_pos = height
        for i, part in enumerate(parts):
            part_height = len(part) * row_height
            
            # Shade every other part
            if i % 2 == 0:
                r = Rect(0, v_pos-part_height, width, part_height)
                r.fillColor = colors.lightgrey
                r.strokeWidth = 0
                drawing.add(r)
                
            # Draw chords
            for row in part:
                hpos = 0
                vtextpos = v_pos - row_height + kFontSize // 2
                for j, chord in enumerate(row):
                    if chord == ':':
                        if j == 0:
                            cpos = hpos + kFontSize // 3
                        elif j == 5:
                            cpos = hpos - kFontSize // 3
                        else:
                            cpos = hpos + kFontSize // 2
                        s = String(cpos, vtextpos, chord)
                        s.fontName = kFontName
                        s.fontSize = kFontSize
                        drawing.add(s)
                    else:
                        s = String(hpos+kFontSize//2, vtextpos, chord)
                        s.fontName = kFontName
                        s.fontSize = kFontSize
                        drawing.add(s)
                    hpos += col_widths[j]
                v_pos -= row_height

        # Draw lines on right and left.  Integer division, as the layout
        # has always had (Python 2): the lines sit a half point further in
        # with true division.
        line_width = kFontSize // 6
        line = Line(line_width//2, 0, line_width//2, height)
        line.strokeWidth = line_width
        line.strokeColor = colors.black
        drawing.add(line)
        line = Line(width - line_width//2, 0, width - line_width//2, height)
        line.strokeWidth = line_width
        line.strokeColor = colors.black
        drawing.add(line)
        
        return drawing
        
    def MakeChordsEPS(self):
        
        drawing = self.MakeChordsDrawing()
                
        # Render drawing to EPS file
        filename, up_to_date = self._GetCacheFile('chords.eps')
        if not up_to_date:
            renderPS.drawToFile(drawing, filename)
        
        return filename
        
    def _GetCacheFile(self, basename):
        
        dirname = CacheDir('tune')

        fn = os.path.join(dirname, self.name+'-'+basename)
        if not CacheFileUsable(fn) or not os.path.exists(fn):
            return fn, False
        
        if not kUseCache:
            return fn, False
        
        if IsRendererNewer(fn):
            return fn, False
        spec_file = self._GetSpecFile()
        if IsFileNewer(spec_file, fn):
            return fn, False
        sheet_music_file = self._GetSheetMusicFile()
        if sheet_music_file and IsFileNewer(sheet_music_file, fn):
            return fn, False
        
        return fn, True
            
    def _FullKey(self):
        key = self.key
        if not key:
            return ''
        if key.lower().find('modal') > 0:
            pass
        elif key.endswith('m'):
            key = key[:-1] + ' Minor'
        elif key.endswith('mix'):
            key = key[:-3] + ' Modal'
        else:
            key = key + ' Major'
        return key
    
    def GetSortTitle(self):
        title = self.title
        if title.lower().startswith(('the ', 'les ')):
            title = title[4:]
        elif title.lower().startswith(('le ', )):
            title = title[3:]
        elif title.lower().startswith(('a ', "l'", )):
            title = title[2:]
        elif title.lower().startswith(("l'", )):
            title = title[1:]
        return title
    
    def __NotesWithMeterOnEachLine(self):
        notes = self.notes.splitlines()
        notes = [n + '\n' for n in notes]
        meter = 'M:%s\n' % self.meter
        new_notes = []
        for note in notes:
            if len(note) > 1 and note[1] == ':':
                new_notes.append(note)
            else:
                new_notes.append(meter)
                new_notes.append(note)
        return ''.join(new_notes)

class CTuneSet:
    
    def __init__(self, names=[], header='', footer='', setnum=''):

        self.type = None
        self.tunes = []
        self.header = header
        self.footer = footer
        self.setnum = setnum
        
        types = []
        for name in names:
            obj = CTune(name)
            obj.ReadDatabase()
            types.append(obj.Type())
            self.tunes.append(obj)
            
        if len(set(types)) > 1:
            self.type = "Mixed (%s)" % ', '.join(types)
        else:
            self.type = self.tunes[0].Type()
            
    def MakeNotesLarge(self):
        
        kStart = """textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"
%%%%scale 2.0
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())
        
        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('X:%i\n'%i)
            parts.append(tune.MakeNotesLarge())
    
        return ''.join(parts)

    def __SetType(self):
        stype = self.type
        if self.setnum:
            stype += ' - ' + self.setnum
        return stype

    def MakeChordsLarge(self):

        kStart = """%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"
%%%%scale 2.0
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\n')
            if i > 0:
                prepend_title = '\n'
            else:
                prepend_title = ''
            parts.append(tune.MakeChordsLarge(prepend_title))

        return ''.join(parts)
        
    def MakeCardRing(self):
        
        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.4
%%%%begintext
%s
%%%%endtext

""" % ('', '', '')

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeCardRing())
            
        return ''.join(parts)

    def MakeCardSmall(self):
        
        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.4
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeCardSmall())
            
        return ''.join(parts)

    def MakeCardPDF(self, page_num=None, show_type=False, filename=None):
        """Write the page to filename, by default a new page file
        (NewBookPagePaths) that the caller removes, and return its name.
        Pages aren't cached: the header and footer vary by book, and
        books share pages with the same tunes (see kBookPagePrefix)."""

        if filename is None:
            filename = NewBookPagePaths(1)[0]

        # Set up
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, Frame, Preformatted, Table, Spacer, TableStyle, Image
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib import colors
        
        pdf = Canvas(filename, pagesize=letter)
        pdf.setFont('TrebuchetMS', kFontSize)
        style = getSampleStyleSheet()
        style.add(ParagraphStyle(
            name='Bold',
            parent=style['BodyText'],
            fontName = 'TrebuchetMSBold',
            bulletFontName = 'TrebuchetMS',
            fontSize=kFontSize-1,
        ))
        style['BodyText'].fontName = 'TrebuchetMS'
        style['BodyText'].bulletFontName = 'TrebuchetMS'
        style['BodyText'].fontSize = kFontSize
        style['Heading1'].fontName = 'TrebuchetMSBold'
        style['Heading1'].fontSize = kFontSize
        style['Heading1'].fontName = 'TrebuchetMSBold'
        style['Heading1'].fontSize = kFontSize - 1
        
        header_footer_font_size = 8
        
        style.add(ParagraphStyle(
            name='HeaderFooter',
            parent=style['Normal'],
            fontName='TrebuchetMS',
            fontSize=header_footer_font_size,
            firstLineIndent=0,
            leftIndent=0,
        ))
    
        reminder_width = 3.25*inch
        chords_width = 3.75*inch
        
        story=[]
        
        for i, tune in enumerate(self.tunes):

            fulltitle = tune.title + ' - ' + tune.Type() + ' - ' + tune._FullKey()
            if len(fulltitle) < 55:
                title = Paragraph(ParaText(fulltitle), style["Heading1"])
            else:
                title = Paragraph(ParaText(fulltitle), style["Heading2"])
            ttable = Table([[title]], colWidths=[7.0*inch], rowHeights=[0.5*inch])
            ttable.setStyle(TableStyle([
                ('ALIGN',(0, 0),(0, 0),'LEFT'), 
                ('VALIGN',(0, 0),(-1,-1),'TOP'), 
                ('LEFTPADDING', (0, 0), (-1, -1), 0.1*inch), 
                ('RIGHTPADDING', (0, 0), (-1, -1), 0), 
                ('TOPPADDING', (0, 0), (-1, -1), 0), 
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                # For debugging
                #( 'INNERGRID', (0,0), (-1,-1), 0.25, colors.black),
                #( 'BOX', (0,0), (-1,-1), 0.25, colors.black),
            ]))
            story.append(ttable)
            
            reminder_png_file = tune.MakeNotesPNGFile()
            if reminder_png_file is None:
                # No melody, or notes gs can't render: print the page
                # without them, rather than failing the whole book.
                # MakeNotesPNGFile has said why on stderr, once per tune.
                reminder_image = Spacer(reminder_width, 2.5*inch)
            else:
                reminder_image = Image(reminder_png_file, reminder_width, 2.5*inch, kind='bound', hAlign='LEFT')
            chords_drawing = tune.MakeChordsDrawing()
            
            # Make sure chords fit in alloted space
            x, y, width, height = chords_drawing.getBounds()
            factor = None
            if width > chords_width:
                factor = (chords_width) / width
            if height > 2.5 * inch:
                h_factor = (2.5 * inch) / height
                if factor is None or h_factor < factor:
                    factor = h_factor
            if factor:
                chords_drawing.scale(factor, factor)
                x, y, new_width, new_height = chords_drawing.getBounds()
                chords_drawing.translate((width-new_width)/factor, (height-new_height)/factor)
            
            rows = [[reminder_image, chords_drawing]]
            table = Table(rows, vAlign='TOP', colWidths=[reminder_width, chords_width], rowHeights=[2.833*inch])
            table.setStyle(TableStyle([
                ('ALIGN', (0, 0),(0, 0),'LEFT'), 
                ('ALIGN', (1, 0),(1, 0),'RIGHT'), 
                ('VALIGN', (0, 0),(-1,-1),'TOP'), 
                ('LEFTPADDING', (0, 0), (-1, -1), 0), 
                ('RIGHTPADDING', (0, 0), (-1, -1), 0), 
                ('TOPPADDING', (0, 0), (-1, -1), 0), 
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                # For debugging
                #( 'INNERGRID', (0,0), (-1,-1), 0.25, colors.black),
                #( 'BOX', (0,0), (-1,-1), 0.25, colors.black),
            ]))
            story.append(table)

        # Place body into frame
        f = Frame(1.0*inch, 0.5*inch, 7.0*inch, 10.0*inch, leftPadding=0,
                  bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
        f.addFromList(story, pdf)
        
        # Add page number
        if page_num is not None:
            if show_type:
                ttype = self.tunes[0].TypePlural()
                pageno = '%s - Page %i' % (ttype, page_num)
            else:
                pageno = 'Page %i' % page_num
            pageno_width = kFont.stringWidth(pageno, header_footer_font_size)
            pageno = Paragraph(ParaText(pageno), style['HeaderFooter'])
            ptable = Table([[pageno]], colWidths=[pageno_width], rowHeights=[0.25*inch])
            ptable.setStyle(TableStyle([
                ('ALIGN', (0, 0),(0, 0),'RIGHT'), 
                ('VALIGN', (0, 0),(-1,-1),'TOP'), 
                ('LEFTPADDING', (0, 0), (-1, -1), 0), 
                ('RIGHTPADDING', (0, 0), (-1, -1), 0), 
                ('TOPPADDING', (0, 0), (-1, -1), 0), 
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                # For debugging
                #( 'INNERGRID', (0,0), (-1,-1), 0.25, colors.black),
                #( 'BOX', (0,0), (-1,-1), 0.25, colors.black),
            ]))
            f = Frame(8.0*inch-pageno_width, 10.5*inch, pageno_width, 0.25*inch, leftPadding=0,
                      bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
            f.add(ptable, pdf)
            
        # Add header/footer
        if self.header:
            header = Paragraph(ParaText(self.header), style['HeaderFooter'])
            f = Frame(1.0*inch, 10.5*inch, 7.0*inch, 0.25*inch, leftPadding=0.1*inch,
                      bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
            f.add(header, pdf)

        if self.footer:
            footer = Paragraph(ParaText(self.footer), style['HeaderFooter'])
            f = Frame(1.0*inch, 0.25*inch, 7.0*inch, 0.25*inch, leftPadding=0.1*inch,
                      bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
            f.add(footer, pdf)
    
        # Close page and save to disk
        pdf.save()
        
        return filename
        
    def MakeFlipBook(self):

        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.2
%%%%leftmargin 1.0in
%%%%begintext

%%%%endtext

""" % (self.header, self.footer)

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeFlipBook(i))

        return ''.join(parts)

class CSheetPage:
    
    def __init__(self, name, header='', footer='', show_pagenum=False):

        self.header = header
        self.footer = footer
        self.show_pagenum = show_pagenum
        
        self.tunes = [CTune(name)]
        self.tunes[0].ReadDatabase()
            
    def MakeNotesLarge(self):
        
        kStart = """textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"
%%%%scale 2.0
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())
        
        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('X:%i\n'%i)
            parts.append(tune.MakeNotesLarge())
    
        return ''.join(parts)

    def _GetCacheFile(self, resource):
        
        dirname = CacheDir('tuneset')
        
        fn = self.tunes[0].name + resource
        fn = os.path.join(dirname, fn)
        if not CacheFileUsable(fn) or not os.path.exists(fn):
            return fn, False
        if not kUseCache:
            return fn, False
        if IsRendererNewer(fn):
            return fn, False
        
        spec_file = self.tunes[0]._GetSpecFile()
        if IsFileNewer(spec_file, fn):
            return fn, False
        
        return fn, not kDebugBookGeneration
            
    def __SetType(self):
        stype = self.type
        if self.setnum:
            stype += ' - ' + self.setnum
        return stype

    def MakeChordsLarge(self):

        kStart = """%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"
%%%%scale 2.0
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\n')
            if i > 0:
                prepend_title = '\n'
            else:
                prepend_title = ''
            parts.append(tune.MakeChordsLarge(prepend_title))

        return ''.join(parts)
        
    def MakeCardRing(self):
        
        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.4
%%%%begintext
%s
%%%%endtext

""" % ('', '', '')

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeCardRing())
            
        return ''.join(parts)

    def MakeCardSmall(self):
        
        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.4
%%%%begintext
%s
%%%%endtext

""" % (self.header, self.footer, self.__SetType())

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeCardSmall())
            
        return ''.join(parts)

    def MakeCardPDF(self, page_num=None, show_type=False, filename=None):
        """The tune's cached sheet music PDF (filename is unused: the
        page is the same in every book, so it is cached)"""

        tune = self.tunes[0]
        return tune.MakeSheetMusicPDFFile()
        
    def MakeFlipBook(self):

        kStart = """%%%%textfont Monaco
%%%%textfont Times-Roman
%%%%headerfont Times-Roman 12
%%%%header "%s"
%%%%footerfont Times-Roman 12
%%%%footer "%s"

%%%%scale 1.2
%%%%leftmargin 1.0in
%%%%begintext

%%%%endtext

""" % (self.header, self.footer)

        parts = [kStart]
        for i, tune in enumerate(self.tunes):
            parts.append('\nX:%i\n'%i)
            parts.append(tune.MakeFlipBook(i))

        return ''.join(parts)

class CBook:
    
    def __init__(self, name, title='', subtitle='', type_in_header=False, large=False, metadata_only=False):

        if name.endswith('.book'):
            fn = name
            name = os.path.basename(name)[:-len('.book')]
        else:
            fn = os.path.join(kDatabaseDir, name+'.book')

        self.title = title
        self.subtitle = subtitle
        self.type_in_header = type_in_header
        self.date = time.strftime("%d %B %Y", time.localtime())
        self.contact = 'http://music.cambridgeny.net'
        self.name = name
        self.url = 'book/%s' % name

        if not os.path.isfile(fn):
            error("Could not find book %s" % name)
        f = OpenText(fn)
        lines = f.readlines()
        f.close()

        if len(lines) < 6:
            error("Malformed or empty book %s" % fn)
        self.title, self.subtitle, self.date, self.contact = lines[:4]
        if not lines[4].strip() == '--':
            error("Malformed book %s: Missing -- after header" % fn)

        if metadata_only:
            self.pages = []
            return

        self.pages = []
        set_num = 1
        for i, line in enumerate(lines[5:]):
            if not line.strip() or line.startswith('#'):
                set_num = 1
                continue
            tunes = line.split()
            #setnum = 'Set %i' % set_num
            setnum = ''
            title = [self.title, self.subtitle, self.date]
            title = [t.strip() for t in title if t.strip()]
            title = ' - '.join(tuple(title))
            tuneset = CTuneSet(tunes, title, self.contact, setnum)
            self.pages.append(tuneset)
            set_num += 1
            
    def AllTunes(self):
        pages = []
        for page in self.pages:
            pages.extend([t.name for t in page.tunes])
        return pages
    
    def GenerateLarge(self):
        pages = []
        for page in self.pages:
            abc = page.MakeNotesLarge()
            notes = ABCToPostscript(abc)
            abc = page.MakeChordsLarge()
            chords = ABCToPostscript(abc)
            pages.extend([notes, chords])
            
        return pages
    
    def GenerateRing(self):
        pages = []
        for page in self.pages:
            abc = page.MakeCardRing()
            pages.append(ABCToPostscript(abc))
            
        return pages
    
    def GenerateSmall(self):
        pages = []
        for page in self.pages:
            abc = page.MakeCardSmall()
            pages.append(ABCToPostscript(abc))
            
        return pages
            
    def GeneratePDF(self, type_in_header=False, include_index=True, generate=False,
                    force=False):
        """Return the book's cached PDF, making it first if there is none,
        or (with generate) if it is stale, or (with force) always"""

        target, up_to_date = self._GetCacheFile('.pdf')
        if not force:
            if (not generate and os.path.exists(target)) or up_to_date:
                return target

        # A book made with metadata_only=True has no pages: gs would turn
        # the empty list into a blank one-page PDF and cache it
        if not self.pages:
            raise CBookError("Book %s has no pages to print" % self.name)

        # Pages go to files of this build's own, removed once joined
        # (see kBookPagePrefix), and those an earlier build left go now
        RemoveLeftoverCacheFiles()
        page_files = NewBookPagePaths(len(self.pages))
        try:
            pages = []
            for i, page in enumerate(self.pages):
                pdf = page.MakeCardPDF(i+1, show_type=type_in_header,
                                       filename=page_files[i])
                pages.append(pdf)

            if include_index:
                pages.extend(self.GeneratePDFIndex())

            ConcatenatePDFFiles(pages, target)
        finally:
            RemoveBookPages(page_files)
        # Only once the PDF is made: without the list it counts as stale
        WriteFileAtomic(self._ContentsFile(target), self._Contents())
        return target

    def _ContentsFile(self, target):
        """The file beside a cached PDF listing the tunes it was made from"""
        return target + '.tunes'

    def _Contents(self):
        """The book's tunes, one line per page, as a str.  Mtimes
        can't show a tune that has left the book (deleted, made incomplete,
        lost its chords), so the PDF is stale when this differs from the
        list saved with it."""
        lines = []
        for page in self.pages:
            lines.append(' '.join(tune.name for tune in page.tunes))
        return '\n'.join(lines) + '\n'
    
    def GeneratePDFIndex(self):
        
        # Set up
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, Frame, Preformatted, Table, Spacer, TableStyle, Image
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib import colors

        style = getSampleStyleSheet()
        style.add(ParagraphStyle(
            name='Bold',
            parent=style['BodyText'],
            fontName = 'TrebuchetMSBold',
            bulletFontName = 'TrebuchetMS',
            fontSize=kFontSize-1,
        ))
        style['BodyText'].fontName = 'TrebuchetMS'
        style['BodyText'].bulletFontName = 'TrebuchetMS'
        style['BodyText'].fontSize = kFontSize
        style['Heading1'].fontName = 'TrebuchetMSBold'
        style['Heading1'].fontSize = kFontSize
        style['Heading1'].fontName = 'TrebuchetMSBold'
        style['Heading1'].fontSize = kFontSize - 1

        header_footer_font_size = 8

        style.add(ParagraphStyle(
            name='HeaderFooter',
            parent=style['Normal'],
            fontName='TrebuchetMS',
            fontSize=header_footer_font_size,
            firstLineIndent=0,
            leftIndent=0,
        ))
        
        style.add(ParagraphStyle(
            name='Index',
            parent=style['Normal'],
            fontName='TrebuchetMS',
            fontSize=12,
            firstLineIndent=0,
            leftIndent=0,
            spaceBefore=0.1*inch, 
        ))        
 
        import collections
        contents = collections.defaultdict(list)
        tunes = {}
        for i, page in enumerate(self.pages):
            for tune in page.tunes:
                tunes[tune.name] = tune
                contents[tune.name].append(i+1)
        
        index = []
        for name in contents:
            tune = tunes[name]
            index.append((tune.GetSortTitle(), tune))
        index.sort()

        cur_page = []
        pages = [cur_page]
        for ignore, tune in index:
            
            fulltitle = tune.title + ' - ' + tune.Type() + ' - ' + tune._FullKey()
            pnums = set(contents[tune.name])
            pnums = list(pnums)
            pnums.sort()
            if len(pnums) > 1:
                p = 'Pages ' + ', '.join([str(i) for i in pnums])
            else:
                p = 'Page ' + str(pnums[0])
            title = Paragraph(ParaText(fulltitle + ' - %s' % p), style["Index"])
            cur_page.append(title)
            if len(cur_page) >= 37:
                cur_page = []
                pages.append(cur_page)
        if len(pages[-1]) == 0:
            pages = pages[:-1]

        retval = []
        for i, page in enumerate(pages):
            
            filename, ignore = self._GetCacheFile('-index-%i.pdf' % (i+1,))
            
            pdf = Canvas(filename, pagesize=letter)
            pdf.setFont('TrebuchetMS', kFontSize)
    
            story=[]
            story.extend(page)
            
            # Place body into frame
            f = Frame(1.0*inch, 0.5*inch, 7.0*inch, 10.0*inch, leftPadding=0,
                      bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
            f.addFromList(story, pdf)
    
            # Add page number
            pageno = 'Index %i' % (i + 1,)
            pageno_width = kFont.stringWidth(pageno, header_footer_font_size)
            pageno = Paragraph(ParaText(pageno), style['HeaderFooter'])
            ptable = Table([[pageno]], colWidths=[pageno_width], rowHeights=[0.25*inch])
            ptable.setStyle(TableStyle([
                ('ALIGN', (0, 0),(0, 0),'RIGHT'), 
                ('VALIGN', (0, 0),(-1,-1),'TOP'), 
                ('LEFTPADDING', (0, 0), (-1, -1), 0), 
                ('RIGHTPADDING', (0, 0), (-1, -1), 0), 
                ('TOPPADDING', (0, 0), (-1, -1), 0), 
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                # For debugging
                #( 'INNERGRID', (0,0), (-1,-1), 0.25, colors.black),
                #( 'BOX', (0,0), (-1,-1), 0.25, colors.black),
            ]))
            f = Frame(8.0*inch-pageno_width, 10.5*inch, pageno_width, 0.25*inch, leftPadding=0,
                      bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
            f.add(ptable, pdf)
    
            # Add header/footer
            if self.pages[0].header:
                header = Paragraph(ParaText(self.pages[0].header), style['HeaderFooter'])
                f = Frame(1.0*inch, 10.5*inch, 7.0*inch, 0.25*inch, leftPadding=0.1*inch,
                          bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
                f.add(header, pdf)
    
            if self.pages[0].footer:
                footer = Paragraph(ParaText(self.pages[0].footer), style['HeaderFooter'])
                f = Frame(1.0*inch, 0.25*inch, 7.0*inch, 0.25*inch, leftPadding=0.1*inch,
                          bottomPadding=0, rightPadding=0, topPadding=0, showBoundary=0)
                f.add(footer, pdf)
    
            # Close page and save to disk
            pdf.save()
            retval.append(filename)

        return retval
        
    def _GetCacheFile(self, book_type):
        
        dirname = CacheDir('book')
        
        fn = os.path.join(dirname, self.name + book_type)
        # The PDF is replaced by rename (ConcatenatePDFFiles), so an
        # unusable one is kept, servable, until its rebuild replaces it;
        # the index pages are written in place
        if not CacheFileUsable(fn, replaced_by_rename=(book_type == '.pdf')) \
           or not os.path.exists(fn):
            return fn, False
        if not kUseCache:
            return fn, False

        # The PDF's tune list (see _Contents); missing for PDFs made before
        # it was kept, which are rebuilt once
        if book_type == '.pdf':
            contents_file = self._ContentsFile(fn)
            if not CacheFileUsable(contents_file, replaced_by_rename=True) \
               or not os.path.exists(contents_file):
                return fn, False
            with OpenText(contents_file) as f:
                saved = f.read()
            if saved != self._Contents():
                return fn, False

        if IsRendererNewer(fn):
            return fn, False

        book_file = os.path.join(kDatabaseDir, self.name+'.book')
        if os.path.isfile(book_file) and IsFileNewer(book_file, fn):
            return fn, False
        
        for page in self.pages:
            for tune in page.tunes:
                spec_file = tune._GetSpecFile()
                if IsFileNewer(spec_file, fn):
                    return fn, False
                tune_file = tune._GetSheetMusicFile()
                if tune_file and IsFileNewer(tune_file, fn):
                    return fn, False
                
        for sfn in GetSourceFiles():
            if IsFileNewer(sfn, fn):
                return fn, False
        
        return fn, not kDebugBookGeneration
        
class CSetBook(CBook):
    
    def __init__(self, name, title, subtitle, tunes):
        self.title = title
        self.subtitle = subtitle
        self.date = time.strftime("%d %B %Y", time.localtime())
        self.contact = 'http://music.cambridgeny.net'
        self.name = name
        self.url = 'book/%s' % self.name
        
        self.pages = []

        def append_page(page, setnum):
            title = [self.title, self.subtitle, self.date]
            title = [t.strip() for t in title if t.strip()]
            title = ' - '.join(tuple(title))
            tuneset = CTuneSet(page, title, self.contact, setnum)
            self.pages.append(tuneset)
            
        setnum = 1
        page = []
        for tune in tunes:
            page.append(tune)
            if len(page) == 3:
                append_page(page, setnum)
                setnum += 1
                page = []
                
        if page:
            append_page(page, setnum)

class CEvent:
    
    def __init__(self, name):
        self.name = name
        self.title = ''
        self.sets = []
        self.current_set = ''
        self.on_air = 0
        self.owner = None
        self.private = 0
        self.approved = 0
        self.share_id = ''
        self.coowners = []
        self.description = ''
        self.last_active = 0.0
        self.stats = collections.defaultdict(list)
        
    def ReadEvent(self, deleted=False):
        if deleted:
            dirname = kEventArchiveLoc
        else:
            dirname = kEventsLoc
            
        if not IsSafeName(self.name):
            WarnUnsafeName('event', self.name, dirname, ('.evt',))
            return
        fn = os.path.join(dirname, self.name+'.evt')
        if not os.path.exists(fn):
            return
        
        f = OpenText(fn)
        lines = f.read()
        f.close()
        
        lines = lines.split('\n')
        self.title = lines[0]
        self.current_set = lines[1]
        self.on_air = int(lines[2])
        
        self.sets = []
        curr_set = None
        for l in lines[3:]:
            if l.startswith('owner:'):
                self.owner = l[len('owner:'):].strip()
            elif l.startswith('private:'):
                self.private = int(l[len('private:'):].strip())
            elif l.startswith('approved:'):
                self.approved = int(l[len('approved:'):].strip())
            elif l.startswith('share:'):
                self.share_id = l[len('share:'):].strip()
            elif l.startswith('coowner:'):
                self.coowners.append(l[len('coowner:'):].strip())
            elif l.startswith('description:'):
                self.description = l[len('description:'):].strip().replace('\\n', '\n')
            elif l.startswith('last_active:'):
                try:
                    self.last_active = float(l[len('last_active:'):].strip())
                except ValueError:
                    pass
            elif l == l.lstrip() and l.strip():
                self.sets.append(l)
                curr_set = l
            elif l.strip():
                assert curr_set is not None
                self.stats[curr_set].append(float(l.strip()))
        
    def WriteEvent(self):
        if not IsSafeName(self.name):
            raise CUnsafePathError('Bad event name: %r' % (self.name,))
        fn = os.path.join(kEventsLoc, self.name+'.evt')
        # Every value below is one line of the file: refuse line breaks
        # (CheckSingleLine) before opening it, so a bad value can neither
        # forge an owner:/coowner: line nor leave a half-written file.
        lines = [
            CheckSingleLine(self.title, 'event title'),
            CheckSingleLine(self.current_set, 'current set'),
            str(self.on_air),
        ]
        if self.owner:
            lines.append('owner:%s' % CheckSingleLine(self.owner, 'event owner'))
        if self.private:
            lines.append('private:%d' % self.private)
        if self.approved:
            lines.append('approved:%d' % self.approved)
        if self.share_id:
            lines.append('share:%s' % CheckSingleLine(self.share_id, 'share id'))
        for coowner in self.coowners:
            lines.append('coowner:%s' % CheckSingleLine(coowner, 'co-owner email'))
        if self.description:
            description = NormalizeNewlines(self.description).replace('\n', '\\n')
            lines.append('description:%s' % CheckSingleLine(description, 'event description'))
        if self.last_active:
            lines.append('last_active:%s' % FloatText(self.last_active))
        for sid in self.sets:
            CheckSingleLine(sid, 'set')
            lines.append(sid)
            for ptime in self.stats[sid]:
                lines.append('  ' + FloatText(ptime))

        WriteFileAtomic(fn, '\n'.join(lines))

    def TouchLastActive(self):
        self.last_active = time.time()
        self.WriteEvent()

    def GetExpiration(self):
        
        fn = os.path.join(kEventArchiveLoc, self.name+'.evt')
        if not os.path.exists(fn):
            return None
        
        mod_time = os.stat(fn)[stat.ST_MTIME]
        return mod_time + kEventExpiration        

def ReadEvents(deleted=False):

    if deleted:
        dirname = kEventArchiveLoc
    else:
        dirname = kEventsLoc
        
    files = os.listdir(dirname)

    events = []
    for fn in files:
        if fn.endswith('.evt'):
            event = CEvent(fn[:-len('.evt')])
            event.ReadEvent(deleted=deleted)
            events.append(event)
            
    return events

import re as _re

def _EventOrderPath():
    return os.path.join(kEventsLoc, '_order.json')

def ReadEventOrder():
    """Read the event ordering file. Creates it if missing."""
    path = _EventOrderPath()
    if os.path.exists(path):
        f = OpenText(path)
        try:
            import json
            order = json.loads(f.read())
        except (ValueError, KeyError):
            order = {'active': [], 'older': []}
        f.close()
    else:
        order = BuildInitialEventOrder()
    return order

def WriteEventOrder(order):
    """Write the event ordering file."""
    import json
    path = _EventOrderPath()
    WriteFileAtomic(path, json.dumps(order, indent=2))

def BuildInitialEventOrder():
    """Scan all events and build the initial ordering based on years in titles.
    Events with a year < 2025 in their title go to 'older', rest to 'active'."""
    events = ReadEvents()
    year_re = _re.compile(r'\b(19|20)\d{2}\b')

    def _natural_sort_key(evt):
        return [int(c) if c.isdigit() else c for c in _re.split(r'(\d+)', evt.title.lower())]

    active = []
    older = []
    for evt in events:
        years = [int(y) for y in year_re.findall(evt.title)]
        # findall returns the group (first 2 digits), so re-extract full years
        full_years = [int(m) for m in _re.findall(r'\b((?:19|20)\d{2})\b', evt.title)]
        if full_years and max(full_years) < 2025:
            older.append(evt)
        else:
            active.append(evt)

    active.sort(key=_natural_sort_key)
    older.sort(key=_natural_sort_key)

    order = {
        'active': [e.name for e in active],
        'older': [e.name for e in older],
    }
    WriteEventOrder(order)
    return order

def EnsureEventOrder(events, order):
    """Ensure all existing events appear in the order, remove deleted ones.
    Returns True if order was modified."""
    existing = set(e.name for e in events)
    ordered = set(order.get('active', []) + order.get('older', []))

    modified = False

    # Add missing events to active
    for name in existing - ordered:
        order.setdefault('active', []).append(name)
        modified = True

    # Remove deleted events
    for section in ('active', 'older'):
        before = len(order.get(section, []))
        order[section] = [n for n in order.get(section, []) if n in existing]
        if len(order[section]) != before:
            modified = True

    return modified

def GenerateShareId():
    """Generate a unique 8-char alphanumeric share ID for an event."""
    existing = set()
    for fn in os.listdir(kEventsLoc):
        if fn.endswith('.evt'):
            evt = CEvent(fn[:-len('.evt')])
            evt.ReadEvent()
            if evt.share_id:
                existing.add(evt.share_id)
    chars = string.ascii_lowercase + string.digits
    while True:
        share_id = ''.join(random.choice(chars) for _ in range(8))
        if share_id not in existing:
            return share_id

def LookupEventByShareId(share_id):
    """Find an event by its share_id. Returns CEvent or None."""
    for fn in os.listdir(kEventsLoc):
        if fn.endswith('.evt'):
            evt = CEvent(fn[:-len('.evt')])
            evt.ReadEvent()
            if evt.share_id == share_id:
                return evt
    return None

def TuneInUseBy(tune_name):
    """Check if a tune is referenced by any books or events.
    Returns list of (type, name) tuples describing where the tune is used."""
    results = []

    # Check .book files in db/
    for fn in os.listdir(kDatabaseDir):
        if fn.endswith('.book'):
            with OpenText(os.path.join(kDatabaseDir, fn)) as f:
                for line in f:
                    if tune_name in line.split():
                        results.append(('book', fn[:-5]))
                        break

    # Check events
    for dirname, label in [(kEventsLoc, 'event'), (kEventArchiveLoc, 'archived-event')]:
        if not os.path.exists(dirname):
            continue
        for fn in os.listdir(dirname):
            if fn.endswith('.evt'):
                with OpenText(os.path.join(dirname, fn)) as f:
                    for line in f:
                        line = line.strip()
                        if tune_name in line.split('&'):
                            results.append((label, fn[:-4]))
                            break

    return results

def CreateEvent(title, owner=None):

    # The file name is the title's initials, keeping only ASCII letters
    # and digits so no title can make a path outside kEventsLoc
    parts = title.split()
    first = [p[0] for p in parts if p[0] in string.ascii_letters + string.digits]
    name = ''.join(first).lower()[:40] or 'event'
    event_file = os.path.join(kEventsLoc, name+'.evt')
    i = 0
    while os.path.exists(event_file):
        i += 1
        event_file = os.path.join(kEventsLoc, name + ('-%i' % i) +'.evt')
    if i:
        name = name + '-%i' % i

    event = CEvent(name)
    event.title = title
    event.owner = owner
    event.private = 1
    event.share_id = GenerateShareId()
    event.last_active = time.time()
    event.WriteEvent()

    # Add to active events in ordering
    order = ReadEventOrder()
    order.setdefault('active', []).append(name)
    WriteEventOrder(order)

    return name
        
def DeleteEvent(sid, undelete=False):
    
    event_fn = os.path.join(kEventsLoc, sid+'.evt')
    archive_fn = os.path.join(kEventArchiveLoc, sid+'.evt')

    if not undelete:
        fn1 = event_fn
        fn2 = archive_fn
    else:
        fn1 = archive_fn
        fn2 = event_fn
        
    if not os.path.exists(fn1):
        return

    f = OpenText(fn1)
    txt = f.read()
    f.close()
    
    f = OpenText(fn2, 'w')
    f.write(txt)
    f.close()
    
    os.unlink(fn1)

    # Update ordering
    order = ReadEventOrder()
    if not undelete:
        # Deleting: remove from ordering
        for section in ('active', 'older'):
            if sid in order.get(section, []):
                order[section].remove(sid)
    else:
        # Undeleting: add back to active
        if sid not in order.get('active', []) and sid not in order.get('older', []):
            order.setdefault('active', []).append(sid)
    WriteEventOrder(order)

kEventExpiration = 7 * 24 * 60 * 60
def PurgeDeletedEvents():

    events = os.listdir(kEventArchiveLoc)
    for event in events:
        if not event.endswith('.evt'):
            continue
        fn = os.path.join(kEventArchiveLoc, event)
        mod_time = os.stat(fn)[stat.ST_MTIME]
        if mod_time < time.time() - kEventExpiration:
            os.unlink(fn)

def PurgeDeletedTunes():
    """Permanently remove archived tune files older than kEventExpiration."""
    cutoff = time.time() - kEventExpiration
    for arch_dir in (kDatabaseArchiveDir, kSheetMusicArchiveDir, kRecordingsArchiveDir):
        for fn in os.listdir(arch_dir):
            fullpath = os.path.join(arch_dir, fn)
            if os.path.isfile(fullpath) and os.stat(fullpath)[stat.ST_MTIME] < cutoff:
                os.unlink(fullpath)

_gTuneIndexCache = {}

def InvalidateTuneIndex():
    """Clear the cached tune index so the next call re-reads from disk."""
    _gTuneIndexCache.clear()

def GetTuneIndex(include_incomplete):

    if include_incomplete in _gTuneIndexCache:
        return _gTuneIndexCache[include_incomplete]

    incomplete_tunes = []
    tunes_by_class = collections.defaultdict(list)
    for fn in os.listdir(kDatabaseDir):
        if fn.startswith('.') or not fn.endswith('.spec'):
            continue

        name = fn[:-len('.spec')]
        tune = CTune(name)
        tune.ReadDatabase()
        if not include_incomplete and (not tune.chords or not tune.notes):
            continue
        title = tune.GetSortTitle()
        if not tune.chords.strip() or not tune.notes.strip():
            incomplete_tunes.append((title, name))
        else:
            for klass in tune.klass.split(','):
                tunes_by_class[klass.lower()].append((title, name))

    for klass, tunes in tunes_by_class.items():
        tunes.sort()

    if incomplete_tunes:
        incomplete_tunes.sort()
        tunes_by_class['incomplete'] = incomplete_tunes

    _gTuneIndexCache[include_incomplete] = tunes_by_class
    return tunes_by_class

def ParseChords(chords):

    parts = []
    curr_part = []
    repeat_seen = False
    for line in chords.splitlines():
        measures = line.split(' ')
        for i, measure in enumerate(measures):
            measure = measure.strip()
            if i == 0 and measure in ('|', '|:') and curr_part:
                parts.append(curr_part)
                curr_part = []
            if measure and measure != '|':
                curr_part.append(measure)
    if curr_part:
        parts.append(curr_part)
        
    return parts

def _EPSPageArgs(width):
    """abcm2ps page and margin arguments for an EPS of staff width width
    ('<inches>in').  abcm2ps 8.11 made an EPS the staff width wide, plus
    10px (1/96in) each side, and ignored the page width and left margin.
    8.14 makes it the page width less the margins wide, with the music at
    the left margin: a page 20px wider than the staff and a 10px left
    margin give it the same box and placement.  8.11 makes the same EPS
    with or without these arguments."""
    assert width.endswith('in'), width
    inches = float(width[:-len('in')])
    return ['--pagewidth', '%.6fin' % (inches + 20 / 96.0), '-m', '%.6fin' % (10 / 96.0)]

def ABCToPostscript(abc, svg=False, eps=False, target=None, width=None, subject=None):
    """Run abcm2ps on abc, writing target (or a temporary file), and return
    its path, or None if abcm2ps made nothing (reported on stderr once per
    subject, as ReportToolFailure says).  abcm2ps exits 1 for errors it
    works around, such as a bad character, while still writing its output:
    those count as success, as they always have.  abcm2ps writes a file
    aside (CacheAsideName) renamed over target, so another process's book
    build never reads a half-written one."""

    f, fn = tempfile.mkstemp(suffix='.abc')
    f = io.open(f, 'w', encoding='utf-8', newline='\n')
    f.write(abc)
    f.close()

    if svg:
        if width is None:
            width = '4in'
        mode_args = ['-X', '-m', '0', '-w', width]
        if target is None:
            target = os.path.splitext(fn)[0] + '.svg'
    elif eps:
        if width is None:
            width = '3.75in'
        mode_args = ['-E'] + _EPSPageArgs(width) + ['-w', width]
        if target is None:
            target = os.path.splitext(fn)[0] + '.eps'
    else:
        mode_args = []
        if target is None:
            target = os.path.splitext(fn)[0] + '.ps'

    aside = CacheAsideName(target)
    numbered = _ABCNumberedOutput(aside, svg, eps)
    try:
        status, output = _RunTool([kExecutable, fn] + mode_args + ['-O', aside])
        # When abcm2ps numbers its output it writes name001.ext instead.
        # What it wrote before a timeout stopped it is partial (and the
        # finally removes it).
        wrote = None
        if status != kToolTimedOut:
            wrote = next((w for w in (aside, numbered) if os.path.exists(w)), None)
        if wrote is None:
            # As before: a failure leaves no out of date target
            if os.path.exists(target):
                os.remove(target)
            ReportToolFailure(subject or target, 'abcm2ps', output)
            return None
        os.rename(wrote, target)
    finally:
        os.remove(fn)
        for partial in (aside, numbered):
            if os.path.exists(partial):
                os.remove(partial)
    return target

def _ABCNumberedOutput(target, svg, eps):
    """The file abcm2ps writes instead of target when it numbers its
    output (name001.svg, .eps or .ps)"""
    if svg:
        return target[:-4] + '001.svg'
    elif eps:
        return target[:-4] + '001.eps'
    else:
        return target[:-3] + '001.ps'

# How long one abcm2ps or gs run may take before _RunTool stops it.  The
# longest is gs joining the flip book: about 3 minutes on the server (gs
# 9.54, one core, 303 pages, 2026-12-14) and under a minute on the Mac.  A
# hung tool would otherwise hold its book's lock for good, and every later
# hourly run would leave the books alone.  The clock stops while the
# machine sleeps, so a laptop closed mid-build doesn't count against it.
kToolTimeoutSeconds = 30 * 60

# The status _RunTool returns for a tool it stopped at the timeout
kToolTimedOut = -2

def _RunTool(argv, timeout=None):
    """Run an external tool (abcm2ps, gs) and return (exit status, its
    stdout and stderr together).  No shell: each argument, a path with a
    tune or event name in it included, reaches the tool as is.  The
    project's bin directory is searched after PATH, as before.  The output
    is captured, not passed on: under CGI stdout is the response, and from
    cron every line would be mailed.  A tool still running after timeout
    seconds (kToolTimeoutSeconds by default) is killed, with its process
    group, and the status is kToolTimedOut, its output starting with an
    error line saying so (the line ReportToolFailure shows); any output
    file it left may be partial."""
    import subprocess
    import signal
    if timeout is None:
        timeout = kToolTimeoutSeconds
    env = dict(os.environ)
    env['PATH'] = env.get('PATH', '/usr/bin:/bin') + os.pathsep + os.path.join(kBaseDir, 'bin')
    try:
        # Its own session, so a timeout kills anything it started too
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=env, close_fds=True, start_new_session=True)
    except OSError as e:
        return -1, 'could not run %s: %s' % (argv[0], e)
    try:
        output = proc.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            # Already gone
            proc.kill()
        output = proc.communicate()[0].decode('utf-8', 'replace')
        return kToolTimedOut, ('Error: %s ran over %d seconds and was stopped\n'
                               % (os.path.basename(argv[0]), timeout)) + output
    return proc.returncode, output.decode('utf-8', 'replace')

# Every gs run starts with these: -dSAFER keeps PostScript from reading or
# writing other files or running commands.  Run gs only through
# _RunGhostscript.
kGhostscriptArgs = ['gs', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-q']

def _RunGhostscript(args):
    """Run gs with kGhostscriptArgs and then args; returns as _RunTool"""
    return _RunTool(kGhostscriptArgs + list(args))

# Subjects (a tune, a file) already reported on stderr in this process
_gReportedSubjects = set()

def ReportOnce(subject, message):
    """Write message to stderr unless something was already reported for
    subject in this process: a tune is on many book pages, and one
    crontask run should say once what is wrong with it."""
    if subject in _gReportedSubjects:
        return
    _gReportedSubjects.add(subject)
    sys.stderr.write(message + '\n')

def _ToolErrorLine(output):
    """The line of a tool's output that best says what went wrong: its
    first error line, else its last line"""
    lines = [l.strip() for l in (output or '').splitlines() if l.strip()]
    for line in lines:
        if 'error' in line.lower() and 'unrecoverable error' not in line.lower():
            return line
    if lines:
        return lines[-1]
    return '(no output)'

def ReportToolFailure(subject, tool, output):
    """One line on stderr for an external tool that failed for subject"""
    ReportOnce(subject, '%s: %s failed: %s' % (subject, tool, _ToolErrorLine(output)))

class CBookError(RuntimeError):
    """A PDF book could not be made"""

def ConcatenatePDFFiles(files, target):
    """Join the PDF files into target.  gs writes to a temporary file that
    replaces target only when it succeeds, so a failure leaves the old
    target in place (and never a partial one for the web to serve).
    Raises CBookError if there are no files or gs fails."""
    if not files:
        raise CBookError("No PDF files to concatenate into %s" % target)
    # A page that couldn't be made is None
    missing = [str(f) for f in files if f is None or not os.path.isfile(f)]
    if missing:
        raise CBookError("Missing PDF files for %s: %s" % (target, ', '.join(missing)))
    # gs creates this itself, so it gets the process umask (mkstemp's 0600
    # would keep apache from reading a book cron made)
    tmp = '%s.%d.tmp' % (target, os.getpid())
    try:
        status, output = _RunGhostscript(['-sDEVICE=pdfwrite', '-sOutputFile=' + tmp] + list(files))
        if status != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
            raise CBookError("gs failed (status %s) making %s: %s"
                             % (status, target, _ToolErrorLine(output)))
        os.rename(tmp, target)
        tmp = None
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.unlink(tmp)
    
def GetWatchFiles(book):
    """Get the dependencies for the given book, so we can decided whether
    we need to rebuild them based on modtimes"""

    watch_files = set()
    
    watch_files.add(os.path.join(kDatabaseDir, book.name+'.book'))
    
    for page in book.pages:
        for tune in page.tunes:
            watch_files.add(tune._GetSpecFile())

    watch_files.update(GetSourceFiles())
    
    return watch_files

def GetSourceFiles():
    
    dirs = [
        os.path.dirname(__file__),
        os.path.join(os.path.dirname(__file__), 'website'), 
    ]

    source_files = set()

    for dirname in dirs:
        files = os.listdir(dirname)
        for fn in files:
            if fn.endswith('.py'):
                source_files.add(os.path.join(dirname, fn))

    return source_files

def IsFileNewer(name1, name2):
    """ Returns whether file with name1 is newer than file with name2.  Returns
    0 if name1 doesn't exist and returns 1 if name2 doesn't exist. """

    if not os.path.exists(name1):
        return 0
    if not os.path.exists(name2):
        return 1

    mod_time1 = os.stat(name1)[stat.ST_MTIME]
    mod_time2 = os.stat(name2)[stat.ST_MTIME]
    return (mod_time1 > mod_time2)

def IsRendererNewer(fn):
    """Whether the abcm2ps binary (kExecutable) is newer than cached file fn,
    so a new abcm2ps remakes the EPS, PNG and PDF files made with the old
    one.  Goes by the binary's mtime: install a new one without keeping
    its build's mtime (no cp -p / install -p), or touch it afterwards."""

    return IsFileNewer(kExecutable, fn)
    
kCGI = False

def WriteFileAtomic(path, data):
    """Write data (a str, written as UTF-8 with no newline translation,
    like OpenText; bytes are written as they are) to path through a temp file renamed over
    it, so an error partway through (a full disk, say) leaves the old file
    whole and a reader never sees a half-written one.  The temp file,
    <path>.<pid>.tmp, holds the pid so two processes writing the same file
    don't share one, and doesn't end in the data file's own extension, so
    directory scans skip it; data-commit.sh keeps a leftover one out of the
    data repo.  It gets the process umask (007 under the CGI and cron),
    like a newly created file; fixperms.py sets owner and group hourly."""
    tmp = '%s.%d.tmp' % (path, os.getpid())
    try:
        if isinstance(data, str):
            data = data.encode('utf-8')
        f = open(tmp, 'wb')
        try:
            f.write(data)
        finally:
            f.close()
        os.rename(tmp, path)
        tmp = None
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.unlink(tmp)

class CDataError(RuntimeError):
    """Raised by error() under CGI, where exiting is not an option"""

# What error() raises: SystemExit from the command line or dev server,
# CDataError under CGI (production).  Web code catches this tuple.
kDataErrors = (SystemExit, CDataError)

# Characters that start a new line in one of our line-based data files
# (.spec, .evt, .profile, .token, email.conf, request files) or that some
# reader of them (str.splitlines, a text editor) treats as a line
# break.  A value holding one could forge extra lines: an owner: or W:
# field, a token's permission level, an admin_emails= entry.
kLineBreakChars = ('\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d',
                   '\x1e', '\x85', '\u2028', '\u2029')


class CLineBreakError(ValueError):
    """Raised when a value written to one line of a data file holds a line
    break.  The web app turns it into a 400 response."""
    def __init__(self, what):
        ValueError.__init__(self, 'Line breaks are not allowed in the %s' % what)
        self.what = what

def HasLineBreak(value):
    """True if value (a str; None counts as empty) holds any
    character in kLineBreakChars."""
    if not value or not isinstance(value, str):
        return False
    return any(c in value for c in kLineBreakChars)

def CheckSingleLine(value, what='value'):
    """The shared sanitizer for line-based data files: return value
    unchanged if it holds no line break, else raise CLineBreakError naming
    what (e.g. 'event title').  Call it on every value written as (part of)
    one line, as close to the write as possible."""
    if HasLineBreak(value):
        raise CLineBreakError(what)
    return value

def ParaText(value):
    """Return value escaped (& < >) for use as reportlab Paragraph text,
    which is parsed as markup.  Unescaped, a tune title, header, footer or
    set name could carry a tag whose color attribute reportlab evaluates
    as Python (CVE-2019-17626 before 3.5.31, CVE-2023-33733 up to 3.6.13;
    no reportlab for Python 2.7 fixes the latter).  Pass every string
    that isn't the code's own markup through this before Paragraph()."""
    from xml.sax.saxutils import escape
    return escape(value)

def NormalizeNewlines(value):
    """Return value with \\r\\n and lone \\r turned into \\n, for multi-line
    values (history, description) that are re-split on \\n when written."""
    if not value:
        return value
    return value.replace('\r\n', '\n').replace('\r', '\n')

# Names of tunes (db/<name>.spec, recordings/<name>.mp3) and events
# (events/<name>.evt): letters, digits, '_' and '-' only, so a name taken
# from a request can never reach another directory.  Always used with
# fullmatch(): '$' with match() would also accept a final '\n'.
_kSafeNameRe = _re.compile(r'[A-Za-z0-9_-]{1,100}')

def IsSafeName(name):
    """True if name is a valid tune or event file name (see _kSafeNameRe)."""
    return isinstance(name, str) and bool(_kSafeNameRe.fullmatch(name))

_gWarnedUnsafe = set()

def WarnUnsafeName(kind, name, dirname, exts):
    """Call where a name failing IsSafeName is skipped: if a file of that
    name (with one of exts) exists in dirname, write a warning to stderr
    (the Apache error log under CGI), once per process, so data hidden by
    the rule shows up in the log instead of silently vanishing.  Names
    that couldn't be a plain file in dirname are ignored, and nothing is
    returned, so a request can't use this to probe the file system."""
    if not isinstance(name, str) or not name or '\x00' in name \
       or name in ('.', '..') or os.path.basename(name) != name:
        return
    for ext in exts:
        path = os.path.join(dirname, name + ext)
        if path in _gWarnedUnsafe:
            continue
        try:
            exists = os.path.isfile(path)
        except (OSError, ValueError, UnicodeError):
            continue
        if exists:
            _gWarnedUnsafe.add(path)
            sys.stderr.write('tunejam warning: skipping %s %r: file %s exists but its '
                             'name fails utils.IsSafeName (letters, digits, _ and - '
                             'only); rename it to make it visible again\n'
                             % (kind, name, path))

class CUnsafePathError(ValueError):
    """Raised by SafeJoin for a path that would leave its base directory."""

def SafeJoin(base, *parts):
    """os.path.join(base, *parts), but raise CUnsafePathError unless the
    result, with symlinks and '..' resolved, is inside base.  Use it for
    every file path built from request data."""
    for part in parts:
        if not isinstance(part, str) or not part or '\x00' in part \
           or os.path.isabs(part):
            raise CUnsafePathError('Unsafe path: %r' % (part,))
    real_base = os.path.realpath(base)
    path = os.path.realpath(os.path.join(real_base, *parts))
    if not path.startswith(real_base + os.sep):
        raise CUnsafePathError('Unsafe path: %r' % (parts,))
    return path

def error(txt):
    if kCGI:
        raise CDataError(txt)
    else:
        print(txt)
        sys.exit(1)
    

