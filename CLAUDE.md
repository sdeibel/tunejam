# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A Python 3.11 web application and PDF generation system for the Hubbard Hall Tune Jam — a traditional music session in Cambridge, NY. The site manages a database of fiddle tunes (Irish, Scottish, Quebecois, New England, locally-written) with recordings, chord charts, and melody reminders. Live at http://music.cambridgeny.net

## Python Environment

This is a Python 3.11 project (Flask 3, Werkzeug 3, reportlab 4, Pillow 11+, pinned with hashes in `requirements.txt`, from `requirements.in`). Always use the venv's Python, never the system Python:
- **Dev (macOS)**: `../py3/bin/python` (relative to `src/`, i.e. `music/py3`)
- **Production (Linux)**: `/home/maint/music/py3/bin/python3`, the shebang of `tunejam.cgi`, `crontask.py`, `check_names.py` and `tunejam.py`, and `deploy.sh`'s `PYTHON`. Code that starts the site's Python again (`crontask.py --digest-only`, the Rebuild All Books process) uses `sys.executable`.

The Python 2.7 prefix (`music/bin/python2.7`, Flask 0.10) stays until the Python 3 site has run for two weeks; the last Python 2 commit is tagged `py2-final`. To roll back on the server: `git -C ~/music/src checkout py2-final`, then fixperms as root and `~/music/bin/python2.7 -m compileall -q -l -x '/ai_[^/]*\.py$' ~/music/src ~/music/src/website` (the `ai_*.py` scripts are Python 3 only; see the server-config repo's SETUP-NOTES.md; rehearsed in a staging copy on 2026-12-14). Python 2 writes its `.pyc` beside the source, and Python 3 imports such a file when its source is gone (`html.pyc` once `html.py` became `htmlgen.py`, failing every request), so `deploy.sh` removes every `.pyc` beside the source right after its pull. The data files are written byte for byte the same by both versions, which a rollback depends on: keep it so (`utils.FloatText`, `utils.OpenText`).

## Running the Application

**Development server** (from `src/` directory):
```
../py3/bin/python website/tunejam.py
```
Runs Flask on `0.0.0.0:60080` with debug/reload enabled.

On macOS the automatic notification digest (the `_check_digest` before_request hook) does not send unless `TUNEJAM_DEV_DIGEST=1` is set, so dev and test-client runs don't mail real admins. Other email paths (login links, the admin "Send now" button) still send real mail from dev: stub `_SendEmail` in tests.

**Site mail** (`website/mailer.py`) is sent from the site's own process with smtplib (STARTTLS with the certificate checked), on every platform. A mail a request mustn't wait for (a `job_id` passed to `_SendEmail`, and `_SendEmailsAsync` off macOS) is written as `config/email-jobs/<job_id>.job` (0660) and sent by `mailer.py` run detached (`sys.executable -I mailer.py JOB EMAIL_CONF`), which removes the job file once read, reads the password from `email.conf` itself and writes `<job_id>.status` for `/ajax/email-status`. Never put the SMTP password, or a message, on a command line: `ps` shows every argv to every local user. `mailer.py` imports only the standard library.

**Production**: Apache CGI via `website/tunejam.cgi` — uses the production virtualenv Python. The vhost (`/etc/httpd/conf/httpd-le-ssl.conf` on the server) maps only that one script (`ScriptAlias /cgi-bin/tunejam.cgi`) and rewrites every other URL to it; plain http only redirects to https. `/etc/httpd/conf.d/00-hardening.conf` denies dotfiles and dot directories, `*~`, `*.py` and `*.pyc` on every site, and adds HSTS, nosniff, X-Frame-Options SAMEORIGIN and Referrer-Policy unless the app sets them itself. A new static directory needs its own `Alias` and `<Directory>` grant there. The server's whole configuration (httpd, sshd, fail2ban, cron, sudoers), setup notes, emergency access and rebuild outline are recorded in the local repo `~/Dropbox/projects/server-config`; the live files are authoritative, so after changing the server run its `snapshot.sh` and commit there.

**Deploying to production** (run as `maint` on server, from `src/`):
```
./deploy.sh
```
Does `git pull`, then pulls the data repo, first committing the server's pending data edits with `data-commit.sh` (the pull rebases, which refuses to start over uncommitted changes; on a conflict it aborts the rebase and keeps the edits committed locally, see `data_pull_keeping_edits` in `data-preserve.sh`), runs `website/fixperms.py` as root through sudo (asks maint's password), then compiles the Python as maint (`compileall`, into `__pycache__/`), since apache can't write `.pyc` files itself. **When adding new data directories** to the application, update the `DATA_DIRS` array in `website/fixperms.py` (the single source of truth).

**Hourly cron and root**: `/etc/cron.hourly/musicsite.sh` (root-owned, not in the repo) runs `fixperms.py` as root with the system Python (`/usr/bin/python3.11 -I -B`, never maint's interpreter; `deploy.sh`'s `ROOT_PY` is the same), then `crontask.py` as maint (`runuser -u maint -- env HOME=/home/maint .../crontask.py --quiet`, so its shebang picks the site's interpreter and changing that needs no root edit), then `fixperms.py` again, then `data-commit.sh` as maint. A copy of the script is in the server-config repo (`server/etc/cron.hourly/musicsite.sh`). `fixperms.py` imports only the standard library and must behave the same under Python 2.7 and 3. Nothing that imports the site's code runs as root, and apache can't write anything root runs: `website/` is maint:maint 755 and its files aren't group or other writable; only `website/cache` is apache-writable. `fixperms.py` removes `.pyc` files in `src/` and `website/` not owned by maint (and makes maint's 644 so the CGI can load them); a `__pycache__/` there gets the same rule: one not owned by maint is removed whole, in maint's (made 755) files not owned by maint are removed. It changes owners and modes only through `O_NOFOLLOW` file descriptors, reaching entries through `/proc/self/fd`, and skips (and reports on stderr) symlinks and hard-linked files, which apache could plant in its directories to make root chown a system file. Keep it that way: no `chown`/`chmod`/`find` by path in code run as root.

**Cron output is mailed**: whatever the hourly cron prints (stdout or stderr) is mailed to the first `admin_emails` address, by `/usr/local/sbin/cron-sendmail` (the server's `sendmail`, sending through the account in `email.conf`; see the server-config repo). So the cron scripts print only problems: `fixperms.py --quiet`, `crontask.py --quiet`, and `data-commit.sh` is quiet unless a commit or push fails. `_SendNotificationDigest` returns its status rather than printing it and writes only failures to stderr. Book regeneration captures abcm2ps and gs output, and writes one line per tune that fails (`utils.ReportToolFailure` / `ReportOnce`, once per process) or has no melody. Keep new cron-run code silent when all goes well, or every hour mails the admin.

**Data file modes**: nothing under the data directories is readable by other local users (profiles hold email addresses, `tokens/` login tokens, `config/` the SMTP password). `fixperms.py` sets directories to maint:apache 2770 and files to maint:apache 660, and secrets apache only reads (`PRIVATE_FILES`: `config/secret_key`, `ai_config.json`) to 640, and `data/` itself to maint:apache 750 (apache only passes through it). `/home/maint` is 711 on the server (set by hand, not by fixperms): apache and others can reach the site directories under it but not list it. The owner is maint (the owner of `data/`), so `data-commit.sh` can read what apache or root created without maint being in group apache. `tunejam.cgi` and `crontask.py` set umask 007 so new files start out that way. Never chmod data files to 664/775 in new code; add a secret apache shouldn't write to `PRIVATE_FILES`.

**Regenerate cached PDF books**:
```
python website/crontask.py          # regenerate stale books
python website/crontask.py --force  # force regenerate all
```

**Generate books directly** (opens PDFs on macOS):
```
python allbook.py      # all tunes book
python flipbook.py     # practice flip book
python sessbook.py     # session-specific book
python setsheets.py --book <name>         # small format
python setsheets.py --book --large <name> # large format
python setsheets.py --book --ring <name>  # ring binding format
```

## Architecture

All source code is under `src/`.

### Core Modules

- **`utils.py`** (~1900 lines) — Central library containing all data models and PDF generation:
  - `CTune` — Reads a `.spec` file from `db/`, generates sheet music via ABC notation → PostScript → PDF pipeline
  - `CTuneSet` — Groups tunes into sets; generates chord charts and melody reminder sheets (small and large formats)
  - `CBook` / `CSetBook` / `CEvent` — PDF book generators with caching; pages are collections of `CTuneSet` objects
  - `CSheetPage` — Individual page rendering using reportlab
  - `ABCToPostscript()` — Converts ABC notation to PostScript using external `abcm2ps` binary

- **`website/tunejam.py`** (~2300 lines) — Flask app with all routes and HTML generation. Key routes: `/` home, `/index` tune browsing, `/sets` interactive set builder, `/events` shareable event pages, `/print` PDF books, `/tune/<name>` individual tunes, `/sheet/{view|print|abc}/<tunes>` sheet music.

- **`website/htmlgen.py`** — Custom HTML generation library (`html.py` until the Python 3 port: that name shadows the standard library's `html`) (legacy, from 1999-2002). Used throughout instead of templates. Classes like `CH`, `CParagraph`, `CText`, `CList`, `CItem`, `CTable`, etc.

- **`setsheets.py`** — CLI entry point for generating tune set PDFs and books.

### Tune Database

Tunes are stored as flat `.spec` files in `src/db/` (~240 files). Format:
```
T:Title
C:type (reel, jig, slip, waltz, etc.)
O:Origin
A:Author
H:History line (repeatable)
U:URL link (repeatable)
K:Key
L:Unit note length
M:Meter
--
|ABC notation for melody (first measures of each part)|
--
|Chord chart using bar notation|
```

Tune types are defined in `kSections` in `utils.py`: reel, jig, slip, rag, march, waltz, polka, polska, hornpipe, strathspey, rant, slide, other, air, incomplete.

### External Dependencies

- **reportlab** — PDF generation (fonts: Trebuchet MS)
- **PIL/Pillow** — Image processing
- **Flask** — Web framework
- **abcm2ps** — ABC notation → PostScript converter (binary in `../bin/abcm2ps`)
- **ghostscript** — PostScript processing

Platform binaries and source tarballs are in `src/platform/`.

### File Layout

- `src/db/*.spec` — Tune database files
- `src/tunes/*.abc` — Full ABC notation files for locally-written tunes
- `src/recordings/*.mp3` — Tune recordings (~200 files)
- `src/images/` — Web UI images
- `src/website/cache/` — Generated PDF cache (tuneset/, tune/, book/ subdirs)
- `src/website/events/` — Event data with `archive/` subdir
- `src/website/js/` — jQuery UI 1.13.2

## Key Patterns

- **Caching**: PDF generation results are cached in `website/cache/`. `kUseCache` flag in `utils.py` controls this. Cache staleness is checked against source file modification times, the abcm2ps binary's among them (`utils.IsRendererNewer`, so install a new `bin/abcm2ps` with a fresh mtime, not `cp -p`, and every cached EPS, PNG and PDF is remade); a book PDF also keeps its tune list beside it (`<book>.pdf.tunes`, `CBook._Contents`) and is stale when that list changes, since mtimes can't show a tune leaving a book (deleted, made incomplete). A book's pages aren't cached (headers differ by book, and books share tune sets): each build writes them to page files of its own in `cache/tuneset` (`page-<pid>-<random>-<n>.pdf`, `utils.NewBookPagePaths`), so two processes building books with the same set can't rewrite each other's pages, and removes them after the join, even a failed one. A tune's cached files, which any book build may be joining or embedding (its notes SVG, EPS and PNG, sheet EPS, PNG and PDF), are written aside and renamed into place (`utils.CacheAsideName`: `<name>.<pid>-<random>.tmp<ext>`, by abcm2ps in `ABCToPostscript` and gs in `_EPSToPNG` and `MakeSheetMusicPDFFile`), and a failed or timed-out run removes what it wrote aside. Each book build and each `regenerate_books` run removes pages and aside files a killed process left (`RemoveLeftoverCacheFiles`). `GeneratePDF(generate=True)` remakes only a stale PDF; `force=True` (`crontask.py --force`, Rebuild All Books) remakes it regardless. Books made with `metadata_only=True` (the `/print` listing) have no pages, so they can't make a PDF or tell whether it is stale: `crontask.py` uses `get_all_books(metadata_only=False)`, and both it and `/print` go through `tunejam.generate_book_pdf` so they cache the same file. `GeneratePDF` and `ConcatenatePDFFiles` raise `utils.CBookError` rather than caching a blank or partial book. Work that outlasts a request can't run in a thread under CGI (the process exits once the response is written): the admin Rebuild All Books button starts `crontask.py --books-only --force` as a detached process (`crontask.start_rebuild_process`, stderr to `website/cache/rebuild-books.log`). Book lock files (`<book>.lock`, holding `lock-<pid>`) count only while that process lives (`utils.BookLockPid`), and are taken only through `crontask.take_book_lock` (atomic: written aside, then linked into place); `regenerate_books` does nothing while another process holds one, and locks every book it will do before starting, so /print shows them all as rebuilding. **No request builds a book** (`generate_book_pdf` is for crontask only): `/print/<book>` (`_serve_book`) serves the cached PDF if there is one, even a stale one (the hourly cron remakes it) or one being rebuilt; an event book, which only /print builds, counts as missing when stale. A missing one gets a wait page with the spinner that refreshes every 5 s, and `crontask.start_book_build` starts `crontask.py --build-books -- URL...` detached (stderr appended to `website/cache/book-builds.log`) unless the book is locked. That GET is safe to repeat: the build takes the lock or exits, and builds only a book still missing. The `/print` listing shows the spinner for locked and missing books and starts one build for the missing ones. The sheet music books (`sheetbook.CSheetBook`: `/sheet/all`'s `sheet-all`, and `/sheet/print/<a&b...>`'s `sheet-<a&b...>`) are served the same way (`tunejam.book_for_url` knows their URLs), and `regenerate_books` also remakes them when stale (`tunejam.get_sheet_books`: `sheet-all`, and each `/sheet/print` book with a cached PDF). A failed build writes `<book>.failed` beside the locks, and for `kBookBuildRetrySeconds` (10 minutes) /print says the book couldn't be built rather than starting the same failing build on every refresh. Cache files a request (or a build it started) writes are apache:apache 660, which maint can't read or write until the next fixperms; the cache directories (maint:apache 2770) let either remove or rename over the other's. So every `_GetCacheFile` passes its file through `utils.CacheFileUsable`, which treats one this process can't use as stale and removes it, or keeps it when its writer renames over it (the book PDF and `.pdf.tunes`). A lock file maint can't read counts as held (`utils.kUnreadableLockPid`), the build logs are opened through `utils.OpenCacheLog`, and `regenerate_books` reports an `OSError` in one book and goes on to the rest. Write any new cache file the same way. Tests stub `start_book_build` (in `CWebTestBase`), and `golden_crawl.py` builds the book in-process and fetches the page again, since a detached build wouldn't see the paths they repoint.
- **Platform paths**: Code branches on `sys.platform == 'darwin'` for macOS dev vs Linux production (font paths, Python paths, host binding).
- **HTML generation**: All HTML is built programmatically via `htmlgen.py` classes — there are no template files.
- **Constants prefix**: Module-level constants use `k` prefix (e.g., `kDatabaseDir`, `kFontSize`, `kSections`).
- **Wing IDE integration**: `scripts/abc.py` provides ABC notation formatting for Wing Pro IDE. The `wingdbstub` import in `tunejam.py` enables Wing debugging.
- **Site activity notifications**: When adding new features that create, edit, delete, ban, or perform other notable admin-visible actions, always add a `LogNotification(category, message)` call (categories: `tune`, `event`, `user`, `admin`) so the action appears in the periodic admin digest email. See existing calls for format examples.
- **No print() in request-reachable code**: Under Apache CGI, stdout IS the HTTP response stream. Any `print()` in code reachable from a request handler (including `before_request`, route functions, and anything they call) will corrupt the HTTP response and cause Apache to return 500 (AH02429). Use `sys.stderr.write(msg + '\n')` for diagnostics — stderr goes to the Apache error log.
- **No line breaks in one-line data values**: `.spec` headers, `.evt`, `.profile`, `.token`, `email.conf` and the request files are line-based, so a `\n` in a user value can forge a line (an `owner:`, a token's level, an `admin_emails=`). Every writer passes each one-line value through `utils.CheckSingleLine(value, 'what')`, before opening the file; it raises `utils.CLineBreakError`, which a Flask error handler turns into a 400. Do the same in any new writer. Multi-line values (history, description) go through `utils.NormalizeNewlines` and are split into prefixed or escaped lines.
- **Session secret key**: never in the source. `tunejam.py` reads it from `data/config/secret_key`, creating a random one if missing (mode 640; `fixperms.py` keeps it group apache, 640). `data/.gitignore` and `data-commit.sh` (via the data repo's `.git/info/exclude`) keep it out of the hourly data push. Deleting the file rotates the key and logs everyone out.
- **Secrets in the data repo**: `config/email.conf` (SMTP password, admin/editor lists) and `ai_config.json` (AI service key) are deliberately tracked in the private tunejam-data repo, which stays private: they're easily revoked, and tracking them backs them up. Only `config/secret_key` is kept out. `data-preserve.sh` lists all three so `deploy.sh` and `data-pull.sh` put them back if a pull ever removes them from the tree. The laptop keeps a copy of the data repo that doesn't depend on GitHub: `scripts/music-data-backup.sh`, run daily by launchd, mirrors it into `~/Dropbox/sdeibel-backups/music-data` (see the script's header).
- **Text is `str`; bytes only at the edges**: inside the site every text value is `str`: data files, form, JSON and URL values, pages, mail. `Esc()`, `JSString()` and `_Attr()` return `str`; a route returns `str` and Flask encodes the response as UTF-8 once (`_inject_csrf` reads and writes it with `get_data(as_text=True)`). Open data files (`.spec`, `.evt`, `.book`, `.abc`, `.profile`, tokens, request files, `email.conf`, the logs) with `utils.OpenText(path, mode)`: UTF-8, no newline translation (a `\r\n` in a spec stays as it is, as Python 2 kept it), and a stray non-UTF-8 byte reads as U+FFFD instead of failing the page. `utils.WriteFileAtomic` takes a `str` (bytes pass through). Bytes appear only where the outside world gives them: subprocess output (`utils._RunTool` decodes it, and so must any new `Popen` caller), `hashlib` (encode the input as UTF-8), PDFs, images, uploads. Write a float (a `time.time()`) into a data file with `utils.FloatText`, which writes it as Python 2's `str()` did. Use `//` where integer division is meant (layout sizes, column counts): `/` gives a float. `CNonASCIIMixTests` and `CNonASCIIEventTests` in `test_security.py` check that non-ASCII text round-trips through files, pages and mail as UTF-8.
- **Escape user text**: `htmlgen.py` classes write bodies as raw HTML (only attribute values get `"` escaped), so wrap every user-settable value (tune title/author/origin/key, event title, names, notes, set specs, anything from the request) in `Esc()` before it reaches a tag, `JSString()` inside `<script>` (never bare `json.dumps`), and `Esc(JSString(x))` in an `on*` attribute. Tune history goes through `SanitizeInlineHTML` (keeps `<i>`, `<br>`, ...); reference links only for `http(s)` URLs (`_IsWebURL`).
- **CSRF**: every POST needs the session token (`csrf_token` field or `X-CSRF-Token` header); `_inject_csrf` adds it to POST forms and a `<head>` script adds it to same-origin `fetch`/XHR/jQuery and script-submitted forms, so new pages need nothing extra. State-changing actions must be POST: use `PostLink(label, url)` or `sitePost(url)` for link-style actions (deletes, cache clearing). Tests POST through `CSecurityTestBase._Post`. Session cookie: HttpOnly, SameSite=Lax, Secure over https.
- **Paths and redirects**: tune/event names must pass `utils.IsSafeName` (letters, digits, `_`, `-`; tightening it hides existing data, as with the event id `c&wt` on 2026-12-13); where code skips a name that fails it, call `utils.WarnUnsafeName` so a file the rule hides is logged to stderr rather than silently vanishing, and `deploy.sh` runs `website/check_names.py`, which lists any tune or event file (`db/`, `tunes/`, `recordings/`, `events/` and their `archive/`) whose name fails it (add a new named-file directory to its `kNamedFileDirs`); URL path parts named `sid`, `tune`, ... are checked by `_check_route_names`; build paths from request data with `utils.SafeJoin`; redirect to request-supplied targets only through `SafeLocalPath`. External tools (abcm2ps, gs) run only through `utils._RunTool`, with no shell (each path is one argument), and gs only through `utils._RunGhostscript`, whose arguments start with `-dSAFER`. `_RunTool` stops a run that takes over `utils.kToolTimeoutSeconds` (30 minutes; the longest real one, gs joining the flip book, takes about 3 on the server), killing its process group and returning `kToolTimedOut` with an error line ReportToolFailure shows, so a hung tool can't hold a book lock for good; a caller must discard any output file a timed-out tool left (`ABCToPostscript` does).
- **Rate limits**: `CheckActionRate(action, user)` with limits in `kActionRateLimits` (AI analysis, publish/editor request mails); counts in `data/config/rate-limits.json`, kept out of the data repo by `data-commit.sh`.
- **`/check-url`**: login required; http/https to public addresses only, each redirect re-checked, curl pinned to the checked address with `--resolve`, and the URL always after `--`.
- **Golden output (`scripts/golden_crawl.py`)**: records what every GET route serves, logged out and as a fake admin, over a copy of the data and a temporary cache (module paths under the data and cache dirs are repointed, so it changes neither; mail stubbed, digest hook removed, re-runs itself with `PYTHONHASHSEED=0`). Pages and JSON go to files, PDFs to PNGs through the site's gs; `--compare OLD NEW` diffs text (JSON parsed) and pixels. It normalises only the CSRF token, `kCacheBust` and Location's host: two runs over the same data compare clean with nothing else masked (2026-12-13), so a new difference is real. The live data keeps changing (the hourly auto-commits), so each crawl saves the data it read as `OUTDIR/data`, and `--compare` warns when two crawls read different data: to compare code alone, crawl the new code with `--data OLD/data`. Add new GET routes or data kinds to `BuildURLs`; its `coverage.txt` lists GET routes never fetched. The Python 2 baseline is in the ignored `website/cache/golden/py2-baseline/` (about 9 minutes per run, mostly building books), and the Python 3 port's crawl over the same data in `website/cache/golden/py3-port/`.
