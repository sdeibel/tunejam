#!/usr/bin/env python
#coding:utf-8
"""Golden-output harness: record what the site serves, and compare two
recordings.

  golden_crawl.py [--src SRC] [--data DATA] [--dpi N] OUTDIR
  golden_crawl.py --compare OLD NEW

The crawl imports the site (tunejam) from SRC (default: the tree this
script is in) and fetches every GET route through Flask's test client,
over a copy of the real data (DATA, default the tree's own data
directory) and an empty temporary cache, so it changes neither.  Each URL
is fetched twice: logged out (anon/) and as a fake admin (admin/).  It
writes:

  OUTDIR/manifest.json        per identity and URL: status, Content-Type,
                              Location, and the file(s) holding the body
  OUTDIR/<identity>/<url>.html|.txt   text bodies
  OUTDIR/<identity>/<url>/page-NNN.png  PDFs, rendered with the site's gs
  OUTDIR/<identity>/<url>.png         PNG bodies, as served
  (other binaries, such as recordings, are recorded by sha256 only)
  OUTDIR/coverage.txt         GET routes never fetched, and why
  OUTDIR/data/                the data as the crawl read it (recordings
                              linked): crawl other code with
                              --data OUTDIR/data to compare code alone,
                              since the live data keeps changing

Only what has to vary between runs is normalised: the session's CSRF
token (random per session), the cache-bust value (git hash; set to a
fixed string), and the host in Location headers (Werkzeug 0.x makes it
absolute, 2.1+ leaves it relative).  Timestamps: see kTimestampPatterns.

--compare diffs the text bodies line by line (a body that parses as JSON
in both is compared parsed, so compact and spaced JSON are equal), and
the PNGs pixel by pixel; exit status 1 if anything differs.

Runs under Python 2.7 and 3.  No mail is sent (_SendEmail and
_SendEmailsAsync are stubbed), the notification digest hook is removed,
and the crawl re-runs itself with PYTHONHASHSEED=0 so that set and dict
order (and so page order) is the same from run to run."""

from __future__ import print_function

import argparse
import difflib
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time

try:
  from urllib.parse import quote
except ImportError:
  from urllib import quote

kScriptDir = os.path.dirname(os.path.abspath(__file__))
kDefaultSrc = os.path.dirname(kScriptDir)

kIdentities = ('anon', 'admin')
kAdminEmail = 'golden-admin@example.invalid'
kCSRFPlaceholder = 'CSRF-TOKEN'
kCacheBustPlaceholder = 'CACHEBUST'

# How many tunes get the expensive per-tune routes (/png, /sheet/...)
kSheetSample = 6
kPNGSample = 4
kRecordingSample = 3

# Timestamps that change from run to run.  Each (pattern, replacement)
# applies to text bodies; add one only after two runs over the same data
# show the value varies.
kTimestampPatterns = [
]

#-----------------------------------------------------------------------
# Small helpers

def _Text(b):
  """bytes -> str on both Pythons (UTF-8, bad bytes replaced)"""
  if isinstance(b, bytes):
    b = b.decode('utf-8', 'replace')
  if sys.version_info[0] == 2:
    return b.encode('utf-8')
  return b

def _Bytes(s):
  if isinstance(s, bytes):
    return s
  return s.encode('utf-8')

def _Sha256(data):
  return hashlib.sha256(data).hexdigest()

def _FileForURL(url):
  """A file name (no extension) for url: readable, unique, not too long"""
  safe = url.strip('/').replace('/', '~') or '_root'
  safe = quote(safe, safe='~-_.=,+@')
  safe = safe.replace('%', '^')
  if len(safe) > 120:
    safe = safe[:100] + '-' + hashlib.sha1(_Bytes(url)).hexdigest()[:12]
  return safe

def _WriteFile(path, data):
  d = os.path.dirname(path)
  if not os.path.isdir(d):
    os.makedirs(d)
  with open(path, 'wb') as f:
    f.write(data)

#-----------------------------------------------------------------------
# Setup: import the site over a copy of the data and a temporary cache

def _CopyData(data_dir, dest):
  """Copy data_dir to dest, leaving out .git and linking (not copying)
  the recordings, which the crawl only reads.  copytree keeps mtimes,
  which cache staleness and some pages use."""
  def ignore(path, names):
    if os.path.abspath(path) == os.path.abspath(data_dir):
      return [n for n in names if n in ('.git', 'recordings')]
    return []
  shutil.copytree(data_dir, dest, symlinks=True, ignore=ignore)
  rec = os.path.join(data_dir, 'recordings')
  if os.path.isdir(rec):
    os.symlink(rec, os.path.join(dest, 'recordings'))

def DataFingerprint(data_dir):
  """A hash of the data a crawl reads (names and contents; recordings by
  name and size), so --compare can tell two crawls saw different data"""
  h = hashlib.sha256()
  for root, dirs, files in os.walk(data_dir, followlinks=True):
    dirs[:] = sorted(d for d in dirs if d != '.git')
    rel = os.path.relpath(root, data_dir)
    for fn in sorted(files):
      path = os.path.join(root, fn)
      h.update(_Bytes(os.path.join(rel, fn)) + b'\0')
      if rel.split(os.sep)[0] == 'recordings':
        h.update(_Bytes(str(os.path.getsize(path))))
      else:
        with open(path, 'rb') as f:
          h.update(f.read())
  return h.hexdigest()

def _Repoint(modules, old, new):
  """Point every module-level path under old at the same place under new"""
  old = os.path.abspath(old)
  for mod in modules:
    for name, value in list(vars(mod).items()):
      if isinstance(value, str) and (value == old or value.startswith(old + os.sep)):
        setattr(mod, name, new + value[len(old):])

class CSite(object):
  """The imported site, set up for crawling"""

  def __init__(self, src, data, work):
    sys.path.insert(0, os.path.join(src, 'website'))
    sys.path.insert(0, src)
    os.environ.pop('TUNEJAM_DEV_DIGEST', None)
    import utils
    import tunejam
    # Imported by routes on demand; import now so their paths get repointed
    import allbook, flipbook, sessbook, setsheets, sheetbook
    saved_umask = os.umask(0o022)
    try:
      import crontask    # sets the process umask on import
    finally:
      os.umask(saved_umask)
    self.utils = utils
    self.tunejam = tunejam
    mods = [utils, tunejam, allbook, flipbook, sessbook, setsheets, sheetbook, crontask]

    real_data = utils.kDataDir
    real_cache = utils.kCacheLoc
    self.fDataDir = os.path.join(work, 'data')
    self.fCacheDir = os.path.join(work, 'cache')
    self.fDataSource = os.path.abspath(data or real_data)
    _CopyData(self.fDataSource, self.fDataDir)
    # Of the copy, before the crawl writes to it (profiles, event state)
    self.fDataFingerprint = DataFingerprint(self.fDataDir)
    os.mkdir(self.fCacheDir)
    _Repoint(mods, real_data, self.fDataDir)
    _Repoint(mods, real_cache, self.fCacheDir)

    # /print builds a book with no PDF in a detached process, which would
    # not see the paths repointed here: build it in this process instead,
    # and Crawl fetches the page again once it is built
    self.fBuilds = 0
    if hasattr(crontask, 'start_book_build'):
      def build(urls):
        self.fBuilds += 1
        crontask.build_books(urls)
      crontask.start_book_build = build

    self.fMail = []
    tunejam._SendEmail = lambda *a, **k: self.fMail.append(('_SendEmail', a))
    tunejam._SendEmailsAsync = lambda *a, **k: self.fMail.append(('_SendEmailsAsync', a))
    funcs = tunejam.app.before_request_funcs.get(None, [])
    funcs[:] = [f for f in funcs if f.__name__ != '_check_digest']
    tunejam.kCacheBust = kCacheBustPlaceholder
    tunejam.app.config['TESTING'] = True

  def Client(self, identity):
    client = self.tunejam.app.test_client()
    if identity == 'admin':
      with client.session_transaction() as sess:
        sess['email'] = kAdminEmail
        sess['permission_level'] = 'admin'
        sess['login_time'] = time.time()
    return client

  def CSRFToken(self, client):
    with client.session_transaction() as sess:
      return sess.get(self.tunejam.kCSRFField)

#-----------------------------------------------------------------------
# What to fetch

def _Names(pattern):
  return sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(pattern))

def _Sample(items, n):
  """n items spread evenly over items (deterministic)"""
  if len(items) <= n:
    return list(items)
  step = float(len(items)) / n
  return [items[int(i * step)] for i in range(n)]

def BuildURLs(site):
  """The URLs to fetch, in order, and notes for coverage.txt"""
  utils = site.utils
  tj = site.tunejam
  urls = []
  def add(*more):
    for u in more:
      if u not in urls:
        urls.append(u)

  safe = utils.IsSafeName
  tunes = [t for t in _Names(os.path.join(utils.kDatabaseDir, '*.spec')) if safe(t)]
  sheet_tunes = [t for t in tunes
                 if os.path.exists(os.path.join(utils.kSheetMusicDir, t + '.abc'))]
  events = [e for e in _Names(os.path.join(utils.kEventsLoc, '*.evt')) if safe(e)]
  archived = [e for e in _Names(os.path.join(utils.kEventArchiveLoc, '*.evt')) if safe(e)]
  books = [b for b in _Names(os.path.join(utils.kDatabaseDir, '*.book')) if safe(b)]
  profiles = _Names(os.path.join(tj.kProfileDir, '*.profile'))
  jobs = _Names(os.path.join(tj.kEmailJobsDir, '*.status'))

  # Home, indexes, top-level pages
  add('/', '/sessions', '/index', '/index/title', '/index/type', '/index/meter',
      '/index/origin', '/index/key', '/index/author', '/index/sheet',
      '/index/sheet/title', '/index/sheet/author', '/index/sheet/key',
      '/dev', tj.kAdminRoute, '/tune/new', '/css/screen', '/css/print')

  # Every tune, its edit page and its delete confirmation page
  for t in tunes:
    add('/tune/%s' % t)
  for t in tunes:
    add('/tune/%s/edit' % t)
  for t in _Sample(tunes, 4):
    add('/tune/%s/delete' % t)

  # Sheet music for a sample of the tunes that have it
  sample = _Sample(sheet_tunes, kSheetSample)
  for t in sample:
    add('/sheet/view/%s' % t, '/sheet/abc/%s' % t, '/sheet/print/%s' % t)
  if len(sample) >= 2:
    add('/sheet/view/%s' % '&'.join(sample[:2]), '/sheet/print/%s' % '&'.join(sample[:2]))
  for t in sample[:kPNGSample]:
    add('/sheet/%s' % t)
  for t in _Sample(tunes, kPNGSample):
    add('/png/%s' % t)
  add('/sheet/all')

  # Sets and events
  add('/sets', '/sets/', '/events')
  first_set = None
  for sid in events + archived:
    add('/event/%s' % sid, '/watch/%s' % sid, '/watch/notes/%s' % sid,
        '/watch/chords/%s' % sid, '/ajax/event/%s/current' % sid,
        '/sets/sid/%s' % sid, '/print/event/%s' % sid)
    evt = utils.CEvent(sid)
    try:
      evt.ReadEvent()
    except Exception as e:
      sys.stderr.write('golden_crawl: event %s: %s\n' % (sid, e))
      continue
    if getattr(evt, 'share_id', ''):
      add('/ev/%s' % evt.share_id)
    for i, spec in enumerate(getattr(evt, 'sets', [])):
      if not spec:
        continue
      add('/sets/%s&event=%s' % (spec, sid))
      if first_set is None:
        first_set = spec
      if i == 0:
        add('/sets/%s&pagetype=notes&event=%s' % (spec, sid),
            '/sets/%s&pagetype=chords&event=%s' % (spec, sid),
            '/sets/sid/%s/edit/%s' % (sid, spec))
  if first_set:
    add('/sets/%s' % first_set, '/sets/%s&print=1' % first_set,
        '/sets/%s&title=Golden&subtitle=Crawl&print=1' % first_set)

  # Books
  add('/print')
  for book in tj.get_all_books():
    if book is not None:
      add('/print/%s' % book.url)
  for b in books:
    add('/print/book/%s' % b)

  # Profiles, mail job status (JSON), static files
  for uid in profiles:
    add('/profile/%s' % uid)
  for job in jobs:
    add('/ajax/email-status/%s' % job)
  add('/ajax/email-status/%s' % ('0' * 32), '/ajax/email-status/bad')
  for t in [t for t in tunes if site.utils.CTune(t).GetRecording()[0] is not None][:kRecordingSample]:
    add('/recording/%s' % t)
  for path in sorted(os.listdir(utils.kImageDir)):
    if os.path.isfile(os.path.join(utils.kImageDir, path)) and not path.startswith('.'):
      add('/image/%s' % path)
  for path in sorted(os.listdir(utils.kJSDir)):
    if path.endswith('.js'):
      add('/js/%s' % path)

  # Login plumbing that changes nothing, /check-url's refusals (no network)
  add('/authorize/events', '/auth/%s' % ('0' * 32), '/profile/confirm-email/%s' % ('0' * 32),
      '/check-url', '/check-url?url=file:///etc/passwd')

  # 404s and other refusals
  add('/no-such-page', '/tune/no_such_tune', '/tune/bad.name', '/event/no_such_event',
      '/print/book/no_such_book', '/print/event/no_such_event', '/print/unknown',
      '/sheet/abc/no_such_tune', '/sheet/print/no_such_tune', '/image/no-such.png',
      '/js/no-such.js', '/profile/' + '0' * 32, '/watch/bogus/%s' % (events[0] if events else 'x'),
      '/sets/no_such_tune', '/index/sheet/bogus')

  # Last: it ends the session
  add('/logout', '/logout/events')
  return urls

kSkipped = {
  'static': 'Flask static files: the site serves none from /static',
}

#-----------------------------------------------------------------------
# The crawl

def _Kind(content_type, data):
  ct = (content_type or '').split(';')[0].strip().lower()
  if ct == 'application/pdf' or data[:5] == b'%PDF-':
    return 'pdf'
  # By content, not Content-Type: /image/ calls whatever isn't a .jpg
  # image/png, .midi files included
  if data[:8] == b'\x89PNG\r\n\x1a\n':
    return 'png'
  if ct.startswith(('image/', 'audio/')):
    return 'binary'
  if ct.startswith('text/') or ct in ('application/json', 'application/javascript'):
    return 'text'
  try:
    data.decode('utf-8')
  except UnicodeDecodeError:
    return 'binary'
  return 'text'

def Normalise(data, csrf_tokens):
  for tok in csrf_tokens:
    if tok:
      data = data.replace(_Bytes(tok), _Bytes(kCSRFPlaceholder))
  for pattern, repl in kTimestampPatterns:
    data = re.sub(_Bytes(pattern), _Bytes(repl), data)
  return data

def _Location(resp):
  loc = resp.headers.get('Location')
  if loc:
    loc = re.sub(r'^https?://localhost(:\d+)?', '', loc)
  return loc

def _RenderPDF(site, data, outdir, dpi, rendered):
  """Render PDF bytes to outdir/page-NNN.png; returns the page files.
  The same bytes already rendered in this run are copied, not re-rendered."""
  key = _Sha256(data)
  if not os.path.isdir(outdir):
    os.makedirs(outdir)
  if key in rendered:
    pages = []
    for src in rendered[key]:
      dest = os.path.join(outdir, os.path.basename(src))
      shutil.copyfile(src, dest)
      pages.append(dest)
    return pages
  pdf = os.path.join(outdir, 'tmp.pdf')
  with open(pdf, 'wb') as f:
    f.write(data)
  status, output = site.utils._RunGhostscript([
    '-sDEVICE=png16m', '-r%d' % dpi, '-dTextAlphaBits=4', '-dGraphicsAlphaBits=4',
    '-sOutputFile=%s' % os.path.join(outdir, 'page-%03d.png'), pdf])
  os.unlink(pdf)
  if status != 0:
    sys.stderr.write('golden_crawl: gs failed on %s: %s\n' % (outdir, _Text(output)[:500]))
  pages = sorted(glob.glob(os.path.join(outdir, 'page-*.png')))
  rendered[key] = pages
  return pages

def Crawl(args):
  work = tempfile.mkdtemp(prefix='golden-crawl-')
  try:
    site = CSite(os.path.abspath(args.src), args.data, work)
    urls = BuildURLs(site)
    out = os.path.abspath(args.outdir)
    if os.path.exists(out):
      if not os.path.exists(os.path.join(out, 'manifest.json')):
        sys.exit('%s exists and is not a golden_crawl output: not replacing it' % out)
      shutil.rmtree(out)
    os.makedirs(out)
    # The data as read, for crawling other code over it with --data OUTDIR/data
    shutil.copytree(site.fDataDir, os.path.join(out, 'data'), symlinks=True)

    manifest = {'python': sys.version.split()[0], 'src': os.path.abspath(args.src),
                'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'pages': {},
                'data': site.fDataSource, 'data_fingerprint': site.fDataFingerprint}
    rendered = {}
    fetched_endpoints = set()
    adapter = site.tunejam.app.url_map.bind('localhost')
    t0 = time.time()
    for identity in kIdentities:
      client = site.Client(identity)
      pages = manifest['pages'][identity] = {}
      for n, url in enumerate(urls):
        if not args.quiet and n % 50 == 0:
          sys.stderr.write('golden_crawl: %s %d/%d (%ds)\n'
                           % (identity, n, len(urls), time.time() - t0))
        try:
          endpoint = adapter.match(url.split('?')[0], method='GET')[0]
          fetched_endpoints.add(endpoint)
        except Exception:
          pass
        tokens = [site.CSRFToken(client)]
        builds = site.fBuilds
        resp = client.get(url)
        if site.fBuilds != builds:
          # A wait page for a book the request built (see CSite): fetch
          # what it serves now
          resp = client.get(url)
        data = resp.data
        tokens.append(site.CSRFToken(client))
        entry = {'status': resp.status_code,
                 'content_type': resp.headers.get('Content-Type'),
                 'location': _Location(resp)}
        base = os.path.join(identity, _FileForURL(url))
        kind = _Kind(entry['content_type'], data)
        entry['kind'] = kind
        if kind == 'text':
          ext = '.html' if (entry['content_type'] or '').startswith('text/html') else '.txt'
          entry['file'] = base + ext
          _WriteFile(os.path.join(out, entry['file']), Normalise(data, tokens))
        elif kind == 'png':
          entry['file'] = base + '.png'
          _WriteFile(os.path.join(out, entry['file']), data)
        elif kind == 'pdf':
          pages_ = _RenderPDF(site, data, os.path.join(out, base), args.dpi, rendered)
          entry['pages'] = [os.path.relpath(p, out) for p in pages_]
        else:
          entry['sha256'] = _Sha256(data)
          entry['length'] = len(data)
        pages[url] = entry
    manifest['seconds'] = int(time.time() - t0)
    manifest['mail_stubbed'] = len(site.fMail)
    with open(os.path.join(out, 'manifest.json'), 'w') as f:
      json.dump(manifest, f, indent=1, sort_keys=True)

    # Coverage: GET routes never fetched
    lines = []
    for rule in sorted(site.tunejam.app.url_map.iter_rules(), key=lambda r: r.rule):
      if 'GET' not in (rule.methods or ()):
        continue
      if rule.endpoint in fetched_endpoints:
        continue
      lines.append('%s  (%s): %s' % (rule.rule, rule.endpoint,
                                     kSkipped.get(rule.endpoint, 'NOT FETCHED')))
    with open(os.path.join(out, 'coverage.txt'), 'w') as f:
      f.write('GET routes not fetched:\n' + ''.join('  %s\n' % l for l in lines))
    sys.stderr.write('golden_crawl: %d URLs x %d identities in %ds -> %s\n'
                     % (len(urls), len(kIdentities), manifest['seconds'], out))
    for l in lines:
      sys.stderr.write('golden_crawl: not fetched: %s\n' % l)
    if site.fMail:
      sys.stderr.write('golden_crawl: %d mail(s) stubbed out\n' % len(site.fMail))
  finally:
    shutil.rmtree(work, ignore_errors=True)

#-----------------------------------------------------------------------
# Compare

def _ReadText(path):
  with io.open(path, 'r', encoding='utf-8', errors='replace') as f:
    return f.read()

def _ParseJSON(text):
  try:
    return True, json.loads(text)
  except ValueError:
    return False, None

def _ComparePNG(a, b):
  """None if the images are equal, else a short description"""
  from PIL import Image, ImageChops
  try:
    ia = Image.open(a).convert('RGB')
    ib = Image.open(b).convert('RGB')
  except IOError as e:
    with open(a, 'rb') as fa, open(b, 'rb') as fb:
      if fa.read() == fb.read():
        return None
    return 'not readable as images (%s), and the bytes differ' % e
  if ia.size != ib.size:
    return 'size %dx%d -> %dx%d' % (ia.size + ib.size)
  bbox = ImageChops.difference(ia, ib).getbbox()
  if bbox is None:
    return None
  return 'pixels differ in box %s' % (bbox,)

def Compare(old, new, max_lines):
  with open(os.path.join(old, 'manifest.json')) as f:
    mo = json.load(f)
  with open(os.path.join(new, 'manifest.json')) as f:
    mn = json.load(f)
  print('OLD: %s (Python %s, %s)' % (old, mo.get('python'), mo.get('started')))
  print('NEW: %s (Python %s, %s)' % (new, mn.get('python'), mn.get('started')))
  if mo.get('data_fingerprint') != mn.get('data_fingerprint'):
    print('WARNING: the two crawls read different data (%s, %s), so data changes show\n'
          'as differences too: crawl both over the same --data copy to compare code only'
          % (mo.get('data'), mn.get('data')))
  ndiff = 0
  nsame = 0
  for identity in sorted(set(mo['pages']) | set(mn['pages'])):
    po = mo['pages'].get(identity, {})
    pn = mn['pages'].get(identity, {})
    for url in sorted(set(po) | set(pn)):
      problems = []
      eo, en = po.get(url), pn.get(url)
      if eo is None or en is None:
        problems.append('only in %s' % ('NEW' if eo is None else 'OLD'))
      else:
        for field in ('status', 'content_type', 'location', 'kind', 'sha256', 'length'):
          if eo.get(field) != en.get(field):
            problems.append('%s: %r -> %r' % (field, eo.get(field), en.get(field)))
        if 'file' in eo and 'file' in en and eo['kind'] == en['kind']:
          fo, fn = os.path.join(old, eo['file']), os.path.join(new, en['file'])
          if eo['kind'] == 'png':
            d = _ComparePNG(fo, fn)
            if d:
              problems.append(d)
          else:
            to, tn = _ReadText(fo), _ReadText(fn)
            jo, vo = _ParseJSON(to)
            jn, vn = _ParseJSON(tn)
            if jo and jn:
              if vo != vn:
                to = json.dumps(vo, indent=1, sort_keys=True)
                tn = json.dumps(vn, indent=1, sort_keys=True)
              else:
                to = tn
            if to != tn:
              diff = list(difflib.unified_diff(to.splitlines(), tn.splitlines(),
                                               'OLD', 'NEW', lineterm='', n=1))
              problems.append('text differs (%d diff lines)' % len(diff))
              problems.extend('    ' + l[:300] for l in diff[:max_lines])
              if len(diff) > max_lines:
                problems.append('    ...')
        if 'pages' in eo and 'pages' in en:
          if len(eo['pages']) != len(en['pages']):
            problems.append('PDF pages: %d -> %d' % (len(eo['pages']), len(en['pages'])))
          for i, (a, b) in enumerate(zip(eo['pages'], en['pages'])):
            d = _ComparePNG(os.path.join(old, a), os.path.join(new, b))
            if d:
              problems.append('PDF page %d: %s' % (i + 1, d))
      if problems:
        ndiff += 1
        print('%s %s' % (identity, url))
        for p in problems:
          print('  ' + p)
      else:
        nsame += 1
  print('%d same, %d different' % (nsame, ndiff))
  return 1 if ndiff else 0

#-----------------------------------------------------------------------

def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
  parser.add_argument('outdir', nargs='?', help='where to write the crawl')
  parser.add_argument('--compare', nargs=2, metavar=('OLD', 'NEW'),
                      help='compare two crawls instead of crawling')
  parser.add_argument('--src', default=kDefaultSrc,
                      help='the site source tree to import (default %(default)s)')
  parser.add_argument('--data', default=None,
                      help="the data directory to copy (default: the tree's own)")
  parser.add_argument('--dpi', type=int, default=60, help='PDF rendering resolution')
  parser.add_argument('--max-diff-lines', type=int, default=40)
  parser.add_argument('--quiet', action='store_true', help='no progress lines')
  args = parser.parse_args()

  if args.compare:
    sys.exit(Compare(args.compare[0], args.compare[1], args.max_diff_lines))
  if not args.outdir:
    parser.error('give OUTDIR, or --compare OLD NEW')
  if os.environ.get('PYTHONHASHSEED') != '0':
    env = dict(os.environ, PYTHONHASHSEED='0')
    os.execve(sys.executable, [sys.executable] + sys.argv, env)
  Crawl(args)

if __name__ == '__main__':
  main()
