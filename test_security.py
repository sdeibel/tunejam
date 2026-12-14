#!/usr/bin/env python
#coding:utf-8
"""Security tests: the session secret key, line-break injection into the
line-based data files, and the /check-url link checker.

No real mail is sent (_SendEmail and _SendEmailsAsync are stubbed and the
digest hook is removed), no network is used (curl is replaced by a fake
Popen and only IP-literal URLs reach it), and every data file written goes
to a temporary directory, on any platform."""

import io
import json
import os
import sys
import shutil
import stat
import tempfile
import time
import unittest

_src_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _src_dir)
sys.path.insert(0, os.path.join(_src_dir, 'website'))

import utils
import tunejam
import mailer

kOldHardcodedKey = 'TunejamIsAtHubbardHallEachTuesday'


class CPatcher(object):
  """Set module attributes for one test and restore them afterwards."""

  def __init__(self):
    self.fSaved = []

  def Set(self, obj, name, value):
    self.fSaved.append((obj, name, getattr(obj, name)))
    setattr(obj, name, value)

  def RestoreAll(self):
    for obj, name, value in reversed(self.fSaved):
      setattr(obj, name, value)
    self.fSaved = []


class CSecurityTestBase(unittest.TestCase):

  def setUp(self):
    self.fTmp = tempfile.mkdtemp(prefix='tunejam-sec-')
    self.fPatch = CPatcher()
    self.fMail = []
    self.fPatch.Set(tunejam, '_SendEmail',
                    lambda *args, **kw: self.fMail.append((args, kw)))
    # Off macOS the real one reads email.conf and starts a detached SMTP
    # sender, so it is stubbed too, and every config path points into
    # fTmp: no test may reach real mail or write the real data dir
    self.fPatch.Set(tunejam, '_SendEmailsAsync', self._FakeSendEmailsAsync)
    for name in ('tokens', 'profiles', 'events', 'db', 'site-config',
                 'site-config/email-jobs', 'site-config/publish-requests',
                 'site-config/editor-requests', 'site-config/notes', 'log'):
      os.mkdir(os.path.join(self.fTmp, name))
    config = os.path.join(self.fTmp, 'site-config')
    for name, fn in (('kEmailConf', 'email.conf'),
                     ('kEmailJobsDir', 'email-jobs'),
                     ('kRateLimitFile', 'rate-limits.json'),
                     ('kDigestLastCheck', 'digest-last-check.txt'),
                     ('kNotificationLog', 'notifications.log'),
                     ('kNotificationLastSent', 'notifications-last-sent.txt'),
                     ('kNotificationLastRead', 'notifications-last-read.txt'),
                     ('kPublishRequestDir', 'publish-requests'),
                     ('kEditorRequestDir', 'editor-requests'),
                     ('kNotesDir', 'notes')):
      self.fPatch.Set(tunejam, name, os.path.join(config, fn))
    self.fPatch.Set(tunejam, 'kLogDir', os.path.join(self.fTmp, 'log'))
    # The digest hook starts crontask.py --digest-only off macOS, which
    # reads the real data and mails the real admins
    funcs = tunejam.app.before_request_funcs.setdefault(None, [])
    saved_funcs = list(funcs)
    funcs[:] = [f for f in funcs if f.__name__ != '_check_digest']
    self.addCleanup(funcs.__setitem__, slice(None), saved_funcs)
    self.fPatch.Set(tunejam, 'kTokenDir', os.path.join(self.fTmp, 'tokens'))
    self.fPatch.Set(tunejam, 'kProfileDir', os.path.join(self.fTmp, 'profiles'))
    self.fPatch.Set(utils, 'kEventsLoc', os.path.join(self.fTmp, 'events'))
    self.fPatch.Set(utils, 'kDatabaseDir', os.path.join(self.fTmp, 'db'))
    self.fPatch.Set(tunejam, 'LogLogin', lambda *args, **kw: None)
    self.fPatch.Set(tunejam, 'LogNotification', lambda *args, **kw: None)
    self.fPatch.Set(tunejam, 'IsRateLimited', lambda email: False)
    self.fPatch.Set(tunejam, 'GetAdminEmails', lambda: ['admin@example.com'])
    self.fPatch.Set(tunejam, 'GetEditorEmails', lambda: [])
    self.fPatch.Set(tunejam, 'GetBannedEmails', lambda: [])
    tunejam.app.config['TESTING'] = True
    self.fClient = tunejam.app.test_client()

  def tearDown(self):
    self.fPatch.RestoreAll()
    shutil.rmtree(self.fTmp)

  def _FakeSendEmailsAsync(self, recipients, subject, body):
    """Record one fMail entry per recipient, as _SendEmail's stub does,
    after the real function's checks, and return a fake job id."""
    subject = tunejam._OneLineHeader(subject)
    for email in recipients:
      utils.CheckSingleLine(email, 'email address')
    job_id = 'f' * 32
    for email in recipients:
      self.fMail.append(((email, subject, body), {'job_id': job_id}))
    return job_id

  def _TokenFiles(self):
    return os.listdir(tunejam.kTokenDir)

  def _LogIn(self, email='user@example.com', level='regular'):
    import time
    with self.fClient.session_transaction() as sess:
      sess['email'] = email
      sess['permission_level'] = level
      sess['login_time'] = time.time()

  kCSRFToken = 'c' * 48

  def _Post(self, path, **kw):
    """POST as the site's own pages do: with the session's CSRF token in
    the X-CSRF-Token header."""
    with self.fClient.session_transaction() as sess:
      sess['csrf_token'] = self.kCSRFToken
    headers = dict(kw.pop('headers', {}))
    headers['X-CSRF-Token'] = self.kCSRFToken
    return self.fClient.post(path, headers=headers, **kw)


class CLineBreakSanitizerTests(unittest.TestCase):

  def test_plain_values_pass(self):
    # U+2026 and U+0145 hold the bytes \x85 in UTF-8, but aren't line breaks
    for value in ('Tuesday Jam', 'Caf\xe9 night', '\xc5se', '…', 'Ņ',
                  '', None, 3):
      self.assertFalse(utils.HasLineBreak(value), repr(value))
      self.assertEqual(utils.CheckSingleLine(value, 'x'), value)

  def test_line_breaks_refused(self):
    for value in ('a\nb', 'a\rb', 'a\r\nb', 'a\x0bb', 'a\x0cb', 'a\x1eb',
                  'a\x85b', 'a\u2028b', 'a\u2029b', 'a\nb'):
      self.assertTrue(utils.HasLineBreak(value), repr(value))
      self.assertRaises(utils.CLineBreakError, utils.CheckSingleLine, value, 'x')

  def test_error_names_field(self):
    try:
      utils.CheckSingleLine('a\nb', 'event title')
    except utils.CLineBreakError as e:
      self.assertEqual(str(e), 'Line breaks are not allowed in the event title')
    else:
      self.fail('no error')

  def test_normalize_newlines(self):
    self.assertEqual(utils.NormalizeNewlines('a\r\nb\rc\nd'), 'a\nb\nc\nd')
    self.assertEqual(utils.NormalizeNewlines(None), None)


class CTokenInjectionTests(CSecurityTestBase):

  kForgedTarget = '/events\n0\nadmin\nextra'

  def test_generate_token_refuses_injected_target(self):
    self.assertRaises(utils.CLineBreakError, tunejam.GenerateToken,
                      'user@example.com', self.kForgedTarget, 'regular')
    self.assertRaises(utils.CLineBreakError, tunejam.GenerateToken,
                      'user@example.com', '/events\radmin', 'regular')
    self.assertRaises(utils.CLineBreakError, tunejam.GenerateToken,
                      'a@example.com\nadmin', '/events', 'regular')
    self.assertEqual(self._TokenFiles(), [])

  def test_token_round_trip_still_works(self):
    token = tunejam.GenerateToken('user@example.com', '/events', 'regular')
    self.assertEqual(tunejam.ValidateToken(token),
                     ('user@example.com', '/events', 'regular'))
    self.assertEqual(tunejam.ValidateToken(token), None)  # single use

  def test_validate_token_refuses_forged_file(self):
    # A token file written before the fix with an injected target: five
    # lines, so the level line is no longer the 4th
    token = 'ab' * 32
    path = os.path.join(tunejam.kTokenDir, token + '.token')
    with open(path, 'w') as f:
      f.write('user@example.com\n/events\n9999999999\nadmin\n1.0\nregular\n')
    self.assertEqual(tunejam.ValidateToken(token), None)
    self.assertFalse(os.path.exists(path))

  def test_validate_token_refuses_bad_token_name(self):
    for token in ('../x', 'abc', 'g' * 64, ''):
      self.assertEqual(tunejam.ValidateToken(token), None)

  def test_validate_token_refuses_trailing_newline(self):
    # '$' with match() would accept a final '\n', reaching a file whose
    # name holds one
    import time
    token = 'ab' * 32 + '\n'
    path = os.path.join(tunejam.kTokenDir, token + '.token')
    with open(path, 'w') as f:
      f.write('user@example.com\n/events\n%s\nadmin\n' % utils.FloatText(time.time()))
    self.assertEqual(tunejam.ValidateToken(token), None)
    self.assertTrue(os.path.exists(path))

  def test_auth_send_drops_injected_target(self):
    # A target that isn't a plain site path is replaced by /events
    # (SafeLocalPath) before it reaches the token file
    resp = self._Post('/auth/send', data={
      'email': 'user@example.com', 'target': self.kForgedTarget})
    self.assertTrue(json.loads(resp.data)['ok'])
    files = self._TokenFiles()
    self.assertEqual(len(files), 1)
    token = files[0][:-len('.token')]
    self.assertEqual(tunejam.ValidateToken(token),
                     ('user@example.com', '/events', 'regular'))

  def test_auth_send_refuses_injected_email(self):
    resp = self._Post('/auth/send', data={
      'email': 'user@example.com\r\nadmin', 'target': '/events'})
    self.assertFalse(json.loads(resp.data)['ok'])
    self.assertEqual(self._TokenFiles(), [])
    self.assertEqual(self.fMail, [])

  def test_auth_send_plain_request_sends_stubbed_mail(self):
    resp = self._Post('/auth/send', data={
      'email': 'user@example.com', 'target': '/events'})
    self.assertTrue(json.loads(resp.data)['ok'])
    self.assertEqual(len(self._TokenFiles()), 1)
    self.assertEqual(len(self.fMail), 1)
    self.assertEqual(self.fMail[0][0][0], 'user@example.com')


class CProfileInjectionTests(CSecurityTestBase):

  def test_write_profile_refuses_line_break(self):
    profile = {'email': 'user@example.com',
               'display_name': 'Joe\npublish_approvals=99'}
    self.assertRaises(utils.CLineBreakError, tunejam._WriteProfile, profile)
    self.assertFalse(os.path.exists(tunejam._ProfilePath('user@example.com')))

  def test_display_name_route_refuses_injection(self):
    import json
    self._LogIn()
    resp = self._Post('/ajax/profile/display-name', data=json.dumps(
      {'display_name': 'Joe\nemail=admin@example.com'}),
      content_type='application/json')
    self.assertEqual(resp.status_code, 400)
    self.assertFalse(json.loads(resp.data)['ok'])
    profile = tunejam.GetOrCreateProfile('user@example.com')
    self.assertEqual(profile['display_name'], 'Anonymous')
    self.assertEqual(profile['email'], 'user@example.com')

  def test_display_name_route_saves_plain_name(self):
    import json
    self._LogIn()
    resp = self._Post('/ajax/profile/display-name', data=json.dumps(
      {'display_name': 'Jos\xe9'}), content_type='application/json')
    self.assertTrue(json.loads(resp.data)['ok'])
    self.assertEqual(tunejam.GetDisplayName('user@example.com'), 'Jos\xe9')


class CEventAndSpecInjectionTests(CSecurityTestBase):

  def test_write_event_refuses_injected_title(self):
    event = utils.CEvent('evt')
    event.title = 'Jam\n\n0\nowner:attacker@example.com'
    self.assertRaises(utils.CLineBreakError, event.WriteEvent)
    self.assertFalse(os.path.exists(os.path.join(utils.kEventsLoc, 'evt.evt')))

  def test_write_event_refuses_injected_set_and_coowner(self):
    event = utils.CEvent('evt')
    event.title = 'Jam'
    event.sets = ['a&b\nowner:attacker@example.com']
    self.assertRaises(utils.CLineBreakError, event.WriteEvent)
    event.sets = []
    event.coowners = ['x@example.com\rowner:attacker@example.com']
    self.assertRaises(utils.CLineBreakError, event.WriteEvent)

  def test_write_event_keeps_multiline_description(self):
    event = utils.CEvent('evt')
    event.title = 'Jam'
    event.owner = 'owner@example.com'
    event.description = 'line one\r\nline two'
    event.WriteEvent()
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Jam')
    self.assertEqual(back.owner, 'owner@example.com')
    self.assertEqual(back.description, 'line one\nline two')

  def test_write_event_failure_keeps_old_file(self):
    event = utils.CEvent('evt')
    event.title = 'Old Jam'
    event.owner = 'owner@example.com'
    event.WriteEvent()
    event.title = 'New Jam'
    self._AssertWriteFails(event.WriteEvent)
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Old Jam')
    self.assertEqual(back.owner, 'owner@example.com')
    self.assertEqual(os.listdir(utils.kEventsLoc), ['evt.evt'])

  def test_write_event_replaces_file_and_leaves_no_temp(self):
    event = utils.CEvent('evt')
    event.title = 'Jam'
    event.WriteEvent()
    event.title = 'Jam Two'
    event.WriteEvent()
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Jam Two')
    self.assertEqual(os.listdir(utils.kEventsLoc), ['evt.evt'])

  def _AssertWriteFails(self, write):
    """Call write() with utils' open() giving files that write part of
    the data and then fail like a full disk, and check it raises."""

    class CFailingFile(object):
      def __init__(self, path, mode):
        self.fFile = open(path, mode)
      def write(self, data):
        self.fFile.write(data[:5])
        raise IOError(28, 'No space left on device')
      def close(self):
        self.fFile.close()

    utils.open = CFailingFile
    try:
      self.assertRaises(IOError, write)
    finally:
      del utils.open

  def test_write_event_order_failure_keeps_old_file(self):
    utils.WriteEventOrder({'active': ['a', 'b'], 'older': ['c']})
    self._AssertWriteFails(lambda: utils.WriteEventOrder({'active': [], 'older': []}))
    self.assertEqual(utils.ReadEventOrder(), {'active': ['a', 'b'], 'older': ['c']})
    self.assertEqual(os.listdir(utils.kEventsLoc), ['_order.json'])

  def test_write_event_order_replaces_file_and_leaves_no_temp(self):
    utils.WriteEventOrder({'active': ['a'], 'older': []})
    utils.WriteEventOrder({'active': ['b'], 'older': ['a']})
    self.assertEqual(utils.ReadEventOrder(), {'active': ['b'], 'older': ['a']})
    self.assertEqual(os.listdir(utils.kEventsLoc), ['_order.json'])

  def test_write_spec_failure_keeps_old_file(self):
    obj = self._NewTune()
    obj.WriteSpec()
    obj = utils.CTune('sectest')
    obj.ReadDatabase()
    obj.title = 'Changed Reel'
    self._AssertWriteFails(obj.WriteSpec)
    back = utils.CTune('sectest')
    back.ReadDatabase()
    self.assertEqual(back.title, 'Test Reel')
    self.assertEqual(back.owner, 'user@example.com')
    self.assertEqual(os.listdir(utils.kDatabaseDir), ['sectest.spec'])

  def test_write_spec_replaces_file_and_leaves_no_temp(self):
    obj = self._NewTune()
    obj.WriteSpec()
    obj = utils.CTune('sectest')
    obj.ReadDatabase()
    obj.title = 'Changed Reel'
    obj.WriteSpec()
    back = utils.CTune('sectest')
    back.ReadDatabase()
    self.assertEqual(back.title, 'Changed Reel')
    self.assertEqual(os.listdir(utils.kDatabaseDir), ['sectest.spec'])

  def test_event_rename_route_refuses_injection(self):
    event = utils.CEvent('evt')
    event.title = 'Jam'
    event.owner = 'user@example.com'
    event.WriteEvent()
    self._LogIn('user@example.com')
    resp = self._Post('/event/evt/rename', data={
      'title': 'New\nowner:attacker@example.com'})
    self.assertEqual(resp.status_code, 400)
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Jam')
    self.assertEqual(back.owner, 'user@example.com')

  def _NewTune(self):
    obj = utils.CTune('sectest')
    obj.title = 'Test Reel'
    obj.klass = 'reel'
    obj.key = 'D'
    obj.meter = '4/4'
    obj.unit = '1/8'
    obj.owner = 'user@example.com'
    obj.raw_notes = '|ABcd|\n'
    obj.chords = '| D | G |\n'
    return obj

  def test_write_spec_refuses_injected_header_field(self):
    for attr in ('title', 'author', 'origin', 'key', 'meter', 'structure', 'klass'):
      obj = self._NewTune()
      setattr(obj, attr, 'X\nW:attacker@example.com')
      self.assertRaises(utils.CLineBreakError, obj.WriteSpec)
    # Multi-line fields (H, U, R) give each line its own prefix, so a \n
    # there can't forge a header; other break characters are refused
    obj = self._NewTune()
    obj.url = 'http://example.com/a\x0bW:attacker@example.com'
    self.assertRaises(utils.CLineBreakError, obj.WriteSpec)
    self.assertFalse(os.path.exists(os.path.join(utils.kDatabaseDir, 'sectest.spec')))

  def test_write_spec_plain_tune_round_trips(self):
    obj = self._NewTune()
    obj.history = 'First line\r\nSecond line'
    obj.url = 'http://example.com/a\nhttp://example.com/b'
    obj.WriteSpec()
    back = utils.CTune('sectest')
    back.ReadDatabase()
    self.assertEqual(back.title, 'Test Reel')
    self.assertEqual(back.owner, 'user@example.com')
    self.assertEqual(back.history, 'First line\nSecond line')
    self.assertEqual(back.url, 'http://example.com/a\nhttp://example.com/b')

  def test_write_spec_multiline_field_cannot_forge_owner(self):
    obj = self._NewTune()
    obj.ref = 'Book\nW:attacker@example.com'
    obj.WriteSpec()
    back = utils.CTune('sectest')
    back.ReadDatabase()
    self.assertEqual(back.owner, 'user@example.com')
    self.assertEqual(back.ref, 'Book\nW:attacker@example.com')


class CFakePopen(object):
  """Stands in for subprocess.Popen in /check-url: records the argument
  lists and answers each call with the next canned curl -w output."""

  def __init__(self, outputs):
    self.fOutputs = list(outputs)
    self.fCalls = []

  def __call__(self, args, **kw):
    self.fCalls.append(args)
    owner = self
    class CProc(object):
      returncode = 0
      def communicate(self):
        return owner.fOutputs.pop(0).encode('utf-8'), b''
    return CProc()


class CCheckUrlTests(CSecurityTestBase):

  def setUp(self):
    CSecurityTestBase.setUp(self)
    import subprocess
    self.fPopen = CFakePopen(['200 ', '200 '])
    self.fPatch.Set(subprocess, 'Popen', self.fPopen)

  def _Check(self, url):
    import json
    resp = self.fClient.get('/check-url', query_string={'url': url})
    return resp.status_code, json.loads(resp.data)

  def test_requires_login(self):
    status, data = self._Check('http://93.184.216.34/')
    self.assertEqual(status, 403)
    self.assertFalse(data['ok'])
    self.assertEqual(self.fPopen.fCalls, [])

  def test_refuses_curl_options(self):
    self._LogIn()
    for url in ('-K/home/maint/music/data/config/profiles/x.profile',
                '-o/home/maint/music/src/website/x.py', '--config=/etc/passwd',
                ' -K x', '-'):
      status, data = self._Check(url)
      self.assertFalse(data['ok'], url)
    self.assertEqual(self.fPopen.fCalls, [])

  def test_refuses_other_schemes(self):
    self._LogIn()
    for url in ('file:///etc/passwd', 'gopher://93.184.216.34/',
                'ftp://93.184.216.34/', 'dict://93.184.216.34:11211/'):
      status, data = self._Check(url)
      self.assertFalse(data['ok'], url)
    self.assertEqual(self.fPopen.fCalls, [])

  def test_refuses_private_and_loopback(self):
    self._LogIn()
    for url in ('http://127.0.0.1/', 'http://127.1:8080/', 'http://localhost/',
                'http://10.1.2.3/', 'http://172.16.0.1/', 'http://192.168.1.1/',
                'http://169.254.169.254/latest/meta-data/', 'http://0.0.0.0/',
                'http://2130706433/', 'http://[::1]/', 'http://[fe80::1]/',
                'http://[fd00::1]/', 'http://[::ffff:127.0.0.1]/',
                'http://100.64.0.1/'):
      status, data = self._Check(url)
      self.assertFalse(data['ok'], url)
    self.assertEqual(self.fPopen.fCalls, [])

  def test_public_url_passes_url_after_double_dash(self):
    self._LogIn()
    status, data = self._Check('http://93.184.216.34/tune')
    self.assertEqual(status, 200)
    self.assertTrue(data['ok'])
    args = self.fPopen.fCalls[0]
    self.assertEqual(args[0], 'curl')
    self.assertEqual(args[-2:], ['--', 'http://93.184.216.34/tune'])
    self.assertIn('--resolve', args)
    self.assertNotIn('-L', args)

  def test_redirect_to_private_address_refused(self):
    self._LogIn()
    self.fPopen.fOutputs = ['301 http://127.0.0.1/admin']
    status, data = self._Check('http://93.184.216.34/')
    self.assertFalse(data['ok'])
    self.assertEqual(len(self.fPopen.fCalls), 1)

  def test_redirect_to_public_address_followed(self):
    self._LogIn()
    self.fPopen.fOutputs = ['302 https://93.184.216.35/x', '200 ']
    status, data = self._Check('http://93.184.216.34/')
    self.assertTrue(data['ok'])
    self.assertEqual(self.fPopen.fCalls[1][-1], 'https://93.184.216.35/x')

  def test_is_public_ip(self):
    for addr in ('8.8.8.8', '93.184.216.34', '2606:2800:220:1::1'):
      self.assertTrue(tunejam._IsPublicIP(addr), addr)
    for addr in ('127.0.0.1', '10.0.0.1', '172.31.255.255', '192.168.0.1',
                 '169.254.1.1', '224.0.0.1', '255.255.255.255', '::1', '::',
                 'fe80::1%en0', 'fc00::1', '::ffff:10.0.0.1', 'garbage'):
      self.assertFalse(tunejam._IsPublicIP(addr), addr)


class CSecretKeyTests(CSecurityTestBase):

  def test_key_is_not_the_old_hardcoded_one(self):
    self.assertNotEqual(tunejam.app.secret_key, kOldHardcodedKey)
    self.assertTrue(len(tunejam.app.secret_key) >= tunejam.kSecretKeyMinLength)

  def test_key_file_created_once_mode_640(self):
    path = os.path.join(self.fTmp, 'config', 'secret_key')
    key = tunejam._LoadOrCreateSecretKey(path)
    self.assertEqual(len(key), 64)
    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode) & 0o137, 0)
    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode) & 0o640, 0o640)
    self.assertEqual(tunejam._LoadOrCreateSecretKey(path), key)
    self.assertEqual(os.listdir(os.path.dirname(path)), ['secret_key'])

  def test_short_key_file_refused(self):
    path = os.path.join(self.fTmp, 'secret_key')
    with open(path, 'w') as f:
      f.write('short\n')
    self.assertRaises(RuntimeError, tunejam._LoadOrCreateSecretKey, path)

  def _SessionFromCookie(self, signing_key):
    """Sign a logged-in admin session with signing_key, then return what
    the app reads back from that cookie."""
    import time
    class CFakeApp(object):
      secret_key = signing_key
      config = {'SECRET_KEY_FALLBACKS': None}
    iface = tunejam.app.session_interface
    serializer = iface.get_signing_serializer(CFakeApp())
    cookie = serializer.dumps({'email': 'admin@example.com',
                               'permission_level': 'admin',
                               'login_time': time.time()})
    name = tunejam.app.config['SESSION_COOKIE_NAME']
    with tunejam.app.test_request_context(
        '/', headers={'Cookie': '%s=%s' % (name, cookie)}):
      sess = iface.open_session(tunejam.app, tunejam.request)
      return dict(sess)

  def test_cookie_signed_with_old_key_rejected(self):
    self.assertEqual(self._SessionFromCookie(kOldHardcodedKey), {})

  def test_cookie_signed_with_current_key_accepted(self):
    sess = self._SessionFromCookie(tunejam.app.secret_key)
    self.assertEqual(sess.get('permission_level'), 'admin')


#-----------------------------------------------------------------------
# Web hardening: escaping, CSRF, POST-only deletes, paths, redirects,
# ghostscript, email headers, rate limits

class CWebTestBase(CSecurityTestBase):
  """Also keeps event archives, caches and rate-limit counts in the
  temporary directory."""

  def setUp(self):
    CSecurityTestBase.setUp(self)
    for name in ('events/archive', 'cache/tune', 'cache/tuneset', 'cache/book',
                 'ai_cache', 'config', 'recordings/archive'):
      path = os.path.join(self.fTmp, name)
      if not os.path.isdir(path):
        os.makedirs(path)
    self.fPatch.Set(utils, 'kEventArchiveLoc', os.path.join(self.fTmp, 'events', 'archive'))
    self.fPatch.Set(utils, 'kCacheLoc', os.path.join(self.fTmp, 'cache'))
    self.fPatch.Set(utils, 'kRecordingsDir', os.path.join(self.fTmp, 'recordings'))
    self.fPatch.Set(utils, 'kRecordingsArchiveDir', os.path.join(self.fTmp, 'recordings', 'archive'))
    # /print starts a detached build of a book with no PDF, which would
    # read the real data and write the real cache: record it instead
    saved_umask = os.umask(0o022)
    try:
      import crontask    # sets the process umask on import
    finally:
      os.umask(saved_umask)
    self.fBookBuilds = []
    self.fRealStartBookBuild = crontask.start_book_build
    self.fPatch.Set(crontask, 'start_book_build', self.fBookBuilds.append)

  def _Event(self, name='evt', title='Jam', owner='user@example.com', private=0):
    event = utils.CEvent(name)
    event.title = title
    event.owner = owner
    event.private = private
    event.WriteEvent()
    return event

  def _Tune(self, name='sectest', title='Test Reel', owner='user@example.com', **fields):
    obj = utils.CTune(name)
    obj.title = title
    obj.klass = 'reel'
    obj.key = 'D'
    obj.meter = '4/4'
    obj.unit = '1/8'
    obj.owner = owner
    obj.raw_notes = '|ABcd|\n'
    obj.chords = '| D | G |\n'
    for k, v in fields.items():
      setattr(obj, k, v)
    obj.WriteSpec()
    utils.InvalidateTuneIndex()
    return obj


class CEscapeHelperTests(unittest.TestCase):

  def test_esc(self):
    self.assertEqual(tunejam.Esc('<a href="x">\'&'), '&lt;a href=&quot;x&quot;&gt;&#39;&amp;')
    self.assertEqual(tunejam.Esc(None), '')
    self.assertEqual(tunejam.Esc('Caf\xe9'), 'Caf\xe9')
    self.assertEqual(tunejam.Esc(b'Caf\xc3\xa9'), 'Caf\xe9')
    self.assertEqual(tunejam.Esc(3), '3')

  def test_jsstring_cannot_end_script(self):
    s = tunejam.JSString('</script><script>alert(1)</script>"\'&' + '\u2028\xe9')
    self.assertNotIn('<', s)
    self.assertNotIn('>', s)
    self.assertNotIn('&', s)
    self.assertTrue(s.isascii(), s)
    import json
    self.assertEqual(json.loads(s), '</script><script>alert(1)</script>"\'&\u2028\xe9')

  def test_sanitize_inline_keeps_only_bare_inline_tags(self):
    out = tunejam.SanitizeInlineHTML('a <i>b</i><br><BR/> <script>x</script> '
                                     '<i onclick="x">c</i> <a href="javascript:x">d</a>')
    self.assertIn('<i>b</i><br><br/>', out)
    self.assertIn('&lt;script&gt;', out)
    self.assertIn('&lt;i onclick=&quot;x&quot;&gt;', out)
    self.assertIn('&lt;a href=', out)

  def test_html_classes_escape_quotes_in_attributes(self):
    s = str(tunejam.CInput(type='text', name='title', value='a" onfocus="x'))
    self.assertIn('value="a&quot; onfocus=&quot;x"', s)
    s = str(tunejam.CText('t', href='/x" onclick="y'))
    self.assertIn('href="/x&quot; onclick=&quot;y"', s)
    s = str(tunejam.COption('v"x', 'd', False))
    self.assertIn('value="v&quot;x"', s)

  def test_one_line_header(self):
    self.assertEqual(tunejam._OneLineHeader('Edit: a\r\nBcc: x@example.com'),
                     'Edit: a Bcc: x@example.com')
    self.assertEqual(tunejam._OneLineHeader('a\u2028b\x85c'), 'a b c')
    self.assertEqual(tunejam._OneLineHeader('plain'), 'plain')


class CStoredXSSTests(CWebTestBase):

  kPayload = '<script>window.x=1</script><img src=x onerror=alert(1)>"\''

  def test_event_title_escaped_on_event_and_events_pages(self):
    self._Event(title='Jam ' + self.kPayload)
    for path in ('/events', '/event/evt', '/watch/evt'):
      body = self.fClient.get(path).get_data(as_text=True)
      self.assertNotIn('<script>window.x', body, path)
      self.assertNotIn('<img src=x', body, path)
      self.assertIn('&lt;script&gt;window.x=1', body, path)

  def test_event_title_escaped_for_editor(self):
    self._Event(title='Jam ' + self.kPayload)
    self._LogIn()
    body = self.fClient.get('/event/evt').get_data(as_text=True)
    self.assertNotIn('<script>window.x', body)
    self.assertNotIn('<img src=x', body)

  def test_tune_fields_escaped_on_tune_and_index_pages(self):
    self._Tune(title='T ' + self.kPayload, author='A ' + self.kPayload,
               origin='O ' + self.kPayload, structure='S ' + self.kPayload,
               history='Kept <i>this</i> ' + self.kPayload,
               url='javascript:alert(1)\nhttps://example.com/ok', ref='R ' + self.kPayload)
    for path in ('/tune/sectest', '/index/title', '/index/author', '/index/origin',
                 '/sets', '/dev'):
      body = self.fClient.get(path).get_data(as_text=True)
      self.assertNotIn('<script>window.x', body, path)
      self.assertNotIn('<img src=x', body, path)
    body = self.fClient.get('/tune/sectest').get_data(as_text=True)
    self.assertIn('Kept <i>this</i>', body)
    self.assertNotIn('href="javascript:', body)
    self.assertIn('href="https://example.com/ok"', body)

  def test_tune_editor_textareas_and_script_data_escaped(self):
    self._Tune(history='</textarea><script>window.x=1</script>',
               raw_notes='|AB</script><script>window.x=2</script>|\n')
    self._LogIn()
    body = self.fClient.get('/tune/sectest/edit').get_data(as_text=True)
    self.assertNotIn('<script>window.x', body)
    body = self.fClient.get('/tune/sectest').get_data(as_text=True)
    self.assertNotIn('</script><script>window.x=2', body)

  def test_display_name_escaped(self):
    self._LogIn()
    profile = tunejam.GetOrCreateProfile('user@example.com')
    profile['display_name'] = 'Joe ' + self.kPayload
    tunejam._WriteProfile(profile)
    uid = tunejam._ProfileHash('user@example.com')
    for path in ('/profile/%s' % uid, '/events'):
      body = self.fClient.get(path).get_data(as_text=True)
      self.assertNotIn('<script>window.x', body, path)
      self.assertNotIn('<img src=x', body, path)

  def test_authorize_target_cannot_break_out_of_script(self):
    body = self.fClient.get('/authorize/events";alert(1);"').get_data(as_text=True)
    self.assertNotIn('";alert(1);"', body)
    body = self.fClient.get('/authorize/x</script><script>alert(1)</script>').get_data(as_text=True)
    self.assertNotIn('<script>alert(1)', body)

  def test_bad_route_names_are_404(self):
    for path in ("/event/a'b", '/event/a"b', '/tune/a<b', '/watch/x%3Cy',
                 "/sets/sid/a'b/edit/x"):
      self.assertEqual(self.fClient.get(path).status_code, 404, path)
    self.assertEqual(self.fClient.get('/event/no-such-event').status_code, 200)


class CCSRFTests(CWebTestBase):

  def test_post_without_token_refused(self):
    self._Event()
    self._LogIn()
    resp = self.fClient.post('/event/evt/rename', data={'title': 'Hijacked'})
    self.assertEqual(resp.status_code, 400)
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Jam')

  def test_json_post_without_or_with_wrong_token_refused(self):
    import json
    self._LogIn()
    resp = self.fClient.post('/ajax/profile/display-name', data=json.dumps(
      {'display_name': 'Evil'}), content_type='text/plain')
    self.assertEqual(resp.status_code, 400)
    with self.fClient.session_transaction() as sess:
      sess['csrf_token'] = 'a' * 48
    resp = self.fClient.post('/ajax/profile/display-name', data=json.dumps(
      {'display_name': 'Evil'}), content_type='application/json',
      headers={'X-CSRF-Token': 'b' * 48})
    self.assertEqual(resp.status_code, 400)
    self.assertFalse(json.loads(resp.data)['ok'])
    self.assertEqual(tunejam.GetDisplayName('user@example.com'), 'Anonymous')

  def test_form_field_token_accepted(self):
    self._Event()
    self._LogIn()
    with self.fClient.session_transaction() as sess:
      sess['csrf_token'] = 'd' * 48
    resp = self.fClient.post('/event/evt/rename', data={'title': 'Renamed',
                                                        'csrf_token': 'd' * 48})
    self.assertEqual(resp.status_code, 303)
    back = utils.CEvent('evt')
    back.ReadEvent()
    self.assertEqual(back.title, 'Renamed')

  def test_pages_carry_token_in_meta_and_post_forms(self):
    self._LogIn()
    body = self.fClient.get('/events').get_data(as_text=True)
    import re
    m = re.search(r'<meta name="csrf-token" content="([0-9a-f]{48})">', body)
    self.assertTrue(m)
    token = m.group(1)
    self.assertIn('<form method="POST" action="/event" style="display:inline">'
                  '<input type="hidden" name="csrf_token" value="%s">' % token, body)
    self.assertIn('window.sitePost', body)
    with self.fClient.session_transaction() as sess:
      self.assertEqual(sess['csrf_token'], token)

  def test_session_cookie_flags(self):
    resp = self.fClient.get('/events')
    cookie = [c for c in resp.headers.getlist('Set-Cookie') if c.startswith('session=')][0]
    self.assertIn('HttpOnly', cookie)
    self.assertIn('SameSite=Lax', cookie)
    self.assertNotIn('Secure', cookie)
    client = tunejam.app.test_client()
    resp = client.get('/events', base_url='https://localhost')
    cookie = [c for c in resp.headers.getlist('Set-Cookie') if c.startswith('session=')][0]
    self.assertIn('Secure', cookie)
    self.assertIn('SameSite=Lax', cookie)


class CPostOnlyDeleteTests(CWebTestBase):

  def test_events_delete_is_post_only(self):
    self._Event()
    self._LogIn()
    self.assertEqual(self.fClient.get('/events/delete/evt').status_code, 405)
    self.assertTrue(os.path.exists(os.path.join(utils.kEventsLoc, 'evt.evt')))
    resp = self._Post('/events/delete/evt')
    self.assertEqual(resp.status_code, 303)
    self.assertFalse(os.path.exists(os.path.join(utils.kEventsLoc, 'evt.evt')))
    self.assertEqual(self.fClient.get('/events/undelete/evt').status_code, 405)
    self._Post('/events/undelete/evt')
    self.assertTrue(os.path.exists(os.path.join(utils.kEventsLoc, 'evt.evt')))

  def test_profile_deletes_are_post_only(self):
    self._Event()
    self._LogIn()
    tunejam.GetOrCreateProfile('user@example.com')
    uid = tunejam._ProfileHash('user@example.com')
    self.assertEqual(self.fClient.get('/profile/%s/delete-event/evt' % uid).status_code, 405)
    self.assertEqual(self.fClient.get('/profile/%s/delete-tune/sectest' % uid).status_code, 405)
    self._Post('/profile/%s/delete-event/evt' % uid)
    self.assertFalse(os.path.exists(os.path.join(utils.kEventsLoc, 'evt.evt')))

  def test_admin_cache_actions_are_post_only(self):
    self._LogIn('admin@example.com', 'admin')
    marker = os.path.join(utils.kCacheLoc, 'tune', 'x.png')
    open(marker, 'w').close()
    self.assertEqual(self.fClient.get(tunejam.kAdminRoute + '/clear-cache/tune').status_code, 405)
    self.assertEqual(self.fClient.get(tunejam.kAdminRoute + '/rebuild-books').status_code, 405)
    self.assertTrue(os.path.exists(marker))
    resp = self._Post(tunejam.kAdminRoute + '/clear-cache/tune')
    self.assertIn('Cache Cleared', resp.get_data(as_text=True))
    self.assertFalse(os.path.exists(marker))
    body = self.fClient.get(tunejam.kAdminRoute).get_data(as_text=True)
    self.assertIn('href="%s/clear-cache/tune" data-post="1"' % tunejam.kAdminRoute, body)

  def _EventWithSets(self, sets=('a&b', 'c'), on_air=0):
    for name in 'abcde':
      self._Tune(name, 'Tune %s' % name.upper())
    event = self._Event()
    event.sets = list(sets)
    event.on_air = on_air
    event.last_active = __import__('time').time()
    event.WriteEvent()
    return event

  def _ReadEvent(self):
    event = utils.CEvent('evt')
    event.ReadEvent()
    return event

  def test_event_actions_refuse_get(self):
    self._EventWithSets()
    self._LogIn()
    for path in ('/event/evt/add/x', '/event/evt/add/x/replace/c',
                 '/event/evt/delete/c', '/event/evt/current/c',
                 '/event/evt/status/on-air', '/event/evt/select/random',
                 '/event/evt/select/oldest'):
      self.assertEqual(self.fClient.get(path).status_code, 405, path)
    event = self._ReadEvent()
    self.assertEqual(event.sets, ['a&b', 'c'])
    self.assertEqual(event.on_air, 0)
    self.assertEqual(event.current_set, '')

  def test_event_actions_need_csrf_token(self):
    self._EventWithSets()
    self._LogIn()
    resp = self.fClient.post('/event/evt/delete/c')
    self.assertEqual(resp.status_code, 400)
    self.assertEqual(self._ReadEvent().sets, ['a&b', 'c'])

  def test_event_actions_by_post(self):
    self._EventWithSets()
    self._LogIn()
    self.assertEqual(self._Post('/event/evt/add/d').status_code, 303)
    self.assertEqual(self._ReadEvent().sets, ['a&b', 'c', 'd'])
    self._Post('/event/evt/add/e/replace/d')
    self.assertEqual(self._ReadEvent().sets, ['a&b', 'c', 'e'])
    self._Post('/event/evt/delete/e')
    self.assertEqual(self._ReadEvent().sets, ['a&b', 'c'])
    self.assertEqual(self._Post('/event/evt/delete/e').status_code, 303)  # gone: no 500
    self._Post('/event/evt/status/on-air')
    self.assertEqual(self._ReadEvent().on_air, 1)
    self._Post('/event/evt/current/c')
    self.assertEqual(self._ReadEvent().current_set, 'c')
    self._Post('/event/evt/current/nope')
    self.assertEqual(self._ReadEvent().current_set, 'c')
    for i in range(10):
      self._Post('/event/evt/select/random')
      event = self._ReadEvent()
      self.assertIn(event.current_set, event.sets)
    self._Post('/event/evt/current/c')
    self._Post('/event/evt/select/oldest')
    self.assertEqual(self._ReadEvent().current_set, 'a&b')
    self._Post('/event/evt/status/off-air')
    self.assertEqual(self._ReadEvent().on_air, 0)

  def test_event_actions_need_editor(self):
    self._EventWithSets()
    self._LogIn('other@example.com')
    resp = self._Post('/event/evt/delete/c')
    self.assertEqual(resp.status_code, 303)
    self._Post('/event/evt/status/on-air')
    event = self._ReadEvent()
    self.assertEqual(event.sets, ['a&b', 'c'])
    self.assertEqual(event.on_air, 0)

  def test_event_page_links_post(self):
    self._EventWithSets(on_air=1)
    self._LogIn()
    body = self.fClient.get('/event/evt').get_data(as_text=True)
    self.assertIn('href="/event/evt/status/off-air" data-post="1"', body)
    self.assertIn('href="/event/evt/select/random" data-post="1"', body)
    self.assertIn('href="/event/evt/select/oldest" data-post="1"', body)
    self.assertIn('href="/event/evt/delete/c"', body)
    self.assertIn('sitePost(el.href)})">Delete</a>', body)


class CPathTests(CWebTestBase):

  def test_safe_join(self):
    base = self.fTmp
    self.assertEqual(utils.SafeJoin(base, 'a', 'b.png'),
                     os.path.join(os.path.realpath(base), 'a', 'b.png'))
    for bad in ('../x', 'a/../../x', '/etc/passwd', '', 'a\x00b'):
      self.assertRaises(utils.CUnsafePathError, utils.SafeJoin, base, bad)

  def test_is_safe_name(self):
    for good in ('cambridge-jig', 'st_patricks_day', 'tj-t5-7', 'A1'):
      self.assertTrue(utils.IsSafeName(good), good)
    for bad in ('', '..', '../x', 'a/b', 'a.b', 'a b', "a'b", None, 'x' * 101,
                'abc\n', '\nabc', 'a\nb', 'abc\r'):
      self.assertFalse(utils.IsSafeName(bad), repr(bad))

  def test_route_names_refuse_trailing_newline(self):
    # _check_route_names: '$' with match() would accept a final '\n'
    self._Event('jam', owner='user@example.com')
    self.assertEqual(self.fClient.get('/event/jam').status_code, 200)
    for url in ('/tune/abc%0A', '/event/jam%0A', '/sheet/view/abc%0A'):
      self.assertEqual(self.fClient.get(url).status_code, 404, url)

  def test_create_event_name_stays_in_events_dir(self):
    for title in ('/ etc / passwd', '../../ x',
                  '\xc9t\xe9 jam', '!!! ???'):
      name = utils.CreateEvent(title, owner='user@example.com')
      self.assertTrue(utils.IsSafeName(name), repr(name))
      self.assertTrue(os.path.exists(os.path.join(utils.kEventsLoc, name + '.evt')))

  def _CaptureStderr(self):
    from io import StringIO
    err = StringIO()
    self.fPatch.Set(sys, 'stderr', err)
    self.fPatch.Set(utils, '_gWarnedUnsafe', set())
    return err

  def test_skipped_unsafe_names_are_logged(self):
    # Data written before the safe-name rule (an event id "c&wt", the
    # Christmas event lost on 2026-12-13) is skipped, but the skip is
    # written to stderr (the Apache error log), once per file
    err = self._CaptureStderr()
    with open(os.path.join(utils.kEventsLoc, 'c&wt.evt'), 'w') as f:
      f.write('Christmas & Winter Tunes\n\n0\n')
    utils.WriteEventOrder({'active': ['c&wt'], 'older': []})
    with open(os.path.join(utils.kDatabaseDir, 'old.tune.spec'), 'w') as f:
      f.write('T:Old\n')
    with open(os.path.join(utils.kRecordingsDir, 'old.tune.mp3'), 'w') as f:
      f.write('x')
    self._LogIn('admin@example.com', 'admin')
    self.assertEqual(self.fClient.get('/events').status_code, 200)
    event = utils.CEvent('c&wt')
    event.ReadEvent()
    self.assertIsNone(utils.CTune('old.tune')._GetSpecFile())
    self.assertEqual(utils.CTune('old.tune').GetRecording(), (None, None, None))
    lines = err.getvalue().splitlines()
    self.assertEqual(len([l for l in lines if "event 'c&wt'" in l]), 1, lines)
    self.assertEqual(len([l for l in lines if "tune 'old.tune'" in l]), 1, lines)
    self.assertEqual(len([l for l in lines if "recording 'old.tune'" in l]), 1, lines)

  def test_unsafe_names_without_files_are_not_logged(self):
    # Names from requests that match no file, or that aren't a plain file
    # name, say nothing: the warning can't be used to probe paths
    err = self._CaptureStderr()
    open(os.path.join(self.fTmp, 'outside.evt'), 'w').close()
    for name in ('../outside', 'no&such', '..', '', 'a\x00b', 'x' * 101):
      utils.CEvent(name).ReadEvent()
      utils.CTune(name)._GetSpecFile()
    self.assertEqual(err.getvalue(), '')

  def test_private_event_keeps_its_place_when_others_view_events(self):
    self._Event('first', owner='other@example.com')
    self._Event('secret', owner='other@example.com', private=1)
    self._Event('last', owner='other@example.com')
    utils.WriteEventOrder({'active': ['first', 'secret', 'last'], 'older': []})
    self.assertEqual(self.fClient.get('/events').status_code, 200)
    self._LogIn('user@example.com')
    self.assertEqual(self.fClient.get('/events').status_code, 200)
    self.assertEqual(utils.ReadEventOrder()['active'], ['first', 'secret', 'last'])

  def test_new_tune_name_from_long_title_is_safe(self):
    self._LogIn('admin@example.com', 'admin')
    title = 'The ' + 'Very ' * 40 + 'Long Reel'
    resp = self._Post('/tune/new/create', data={
      'title': title, 'klass': 'reel', 'key': 'D', 'meter': '4/4', 'unit': '1/8',
      'raw_notes': '|ABcd|', 'chords': '| D |'})
    self.assertIn(resp.status_code, (302, 303))
    specs = [fn for fn in os.listdir(utils.kDatabaseDir) if fn.endswith('.spec')]
    self.assertEqual(len(specs), 1, specs)
    self.assertTrue(utils.IsSafeName(specs[0][:-5]), specs[0])

  def test_static_routes_refuse_traversal(self):
    self.assertEqual(self.fClient.get('/image/../utils.py').status_code, 404)
    self.assertEqual(self.fClient.get('/image/%2e%2e/utils.py').status_code, 404)
    self.assertEqual(self.fClient.get('/js/../tunejam.py').status_code, 404)
    self.assertEqual(self.fClient.get('/js/nonexistent.js').status_code, 404)
    self.assertEqual(self.fClient.get('/js/login.js').status_code, 200)

  def test_recording_upload_refuses_bad_name_and_type(self):
    self._Tune(owner='user@example.com')
    self._LogIn()
    resp = self._Post('/ajax/recording/upload', data={
      'tune': '../../x', 'is_new': '0', 'file': (io.BytesIO(b'x'), 'a.wav')})
    self.assertEqual(resp.status_code, 400)
    resp = self._Post('/ajax/recording/upload', data={
      'tune': 'sectest', 'is_new': '0', 'file': (io.BytesIO(b'x'), 'a.m3u8')})
    self.assertEqual(resp.status_code, 400)
    resp = self._Post('/ajax/recording/undo', data={'tune': '../x', 'is_new': '1'})
    self.assertEqual(resp.status_code, 400)

  def test_is_new_upload_cannot_replace_someone_elses_recording(self):
    self._Tune(owner='other@example.com')
    rec = os.path.join(utils.kRecordingsDir, 'sectest.mp3')
    with open(rec, 'w') as f:
      f.write('original')
    self._LogIn('user@example.com')
    resp = self._Post('/ajax/recording/upload', data={
      'tune': 'sectest', 'is_new': '1', 'file': (io.BytesIO(b'x'), 'a.wav')})
    self.assertEqual(resp.status_code, 403)
    resp = self._Post('/ajax/recording/undo', data={'tune': 'sectest', 'is_new': '1'})
    self.assertEqual(resp.status_code, 403)
    with open(rec) as f:
      self.assertEqual(f.read(), 'original')

  def test_ffmpeg_limited_to_local_audio_demuxers(self):
    self._Tune(owner='user@example.com')
    self._LogIn()
    calls = []
    class CFakeProc(object):
      returncode = 1
      def communicate(self):
        return b'', b'stopped'
    import subprocess
    self.fPatch.Set(subprocess, 'Popen', lambda cmd, **kw: calls.append(cmd) or CFakeProc())
    self._Post('/ajax/recording/upload', data={
      'tune': 'sectest', 'is_new': '0', 'file': (io.BytesIO(b'x'), 'a.wav')})
    self.assertEqual(len(calls), 1)
    cmd = calls[0]
    self.assertEqual(cmd[cmd.index('-protocol_whitelist') + 1], 'file')
    self.assertIn('-format_whitelist', cmd)
    self.assertNotIn('hls', cmd[cmd.index('-format_whitelist') + 1])
    self.assertLess(cmd.index('-format_whitelist'), cmd.index('-i'))


class CNonASCIIEventTests(CWebTestBase):
  """Non-ASCII titles and descriptions from forms and JSON survive the
  trip through the .evt file (written as UTF-8) and back into pages and
  the notification log."""

  kTitle = '\xc9t\xe9 jam'
  kRenamed = 'F\xeate d\'hiver'

  def setUp(self):
    CWebTestBase.setUp(self)
    # Run the real notification log, in the temporary directory
    real = [value for obj, name, value in self.fPatch.fSaved
            if obj is tunejam and name == 'LogNotification'][0]
    self.fPatch.Set(tunejam, 'LogNotification', real)
    self.fLog = os.path.join(self.fTmp, 'config', 'notifications.log')
    self.fPatch.Set(tunejam, 'kNotificationLog', self.fLog)

  def _ReadEvent(self, sid):
    event = utils.CEvent(sid)
    event.ReadEvent()
    return event

  def _EventBytes(self, sid):
    with open(os.path.join(utils.kEventsLoc, sid + '.evt'), 'rb') as f:
      return f.read()

  def test_create_redirects_to_new_event(self):
    # The create POST redirects to the event's own address, so reloading
    # the page shows the event instead of creating a duplicate
    self._LogIn('user@example.com')
    resp = self._Post('/event', data={'title': 'Winter Jam'})
    self.assertEqual(resp.status_code, 303)
    sid = utils.ReadEventOrder()['active'][-1]
    self.assertTrue(resp.headers['Location'].endswith('/event/%s' % sid),
                    resp.headers['Location'])
    resp = self.fClient.get('/event/%s' % sid)
    self.assertEqual(resp.status_code, 200)
    self.assertIn('Winter Jam', resp.get_data(as_text=True))
    self.assertEqual([fn for fn in os.listdir(utils.kEventsLoc) if fn.endswith('.evt')],
                     [sid + '.evt'])

  def test_create_rename_describe_duplicate_with_non_ascii_title(self):
    self._LogIn('user@example.com')
    resp = self._Post('/event', data={'title': self.kTitle})
    self.assertEqual(resp.status_code, 303)
    sid = utils.ReadEventOrder()['active'][-1]
    self.assertEqual(self._ReadEvent(sid).title, self.kTitle)
    # On disk as UTF-8, as Python 2 wrote it
    self.assertTrue(self._EventBytes(sid).startswith(self.kTitle.encode('utf-8') + b'\n'))

    resp = self._Post('/event/%s/rename' % sid, data={'title': self.kRenamed})
    self.assertEqual(resp.status_code, 303)
    self.assertEqual(self._ReadEvent(sid).title, self.kRenamed)

    resp = self._Post('/ajax/event/%s/description' % sid,
                      data=json.dumps({'description': 'Caf\xe9\nsecond line'}),
                      content_type='application/json')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(self._ReadEvent(sid).description, 'Caf\xe9\nsecond line')
    self.assertIn('description:Caf\xe9\\nsecond line'.encode('utf-8'), self._EventBytes(sid))

    resp = self._Post('/event/%s/duplicate' % sid, data={'title': self.kTitle + ' 2'})
    self.assertEqual(resp.status_code, 303)
    new_sid = resp.headers['Location'].rstrip('/').split('/')[-1]
    self.assertEqual(self._ReadEvent(new_sid).title, self.kTitle + ' 2')

    for path in ('/event/%s' % sid, '/events'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 200, path)
      self.assertIn('charset=utf-8', resp.headers['Content-Type'], path)
      # The page's bytes hold the title as UTF-8
      self.assertIn(self.kRenamed.encode('utf-8'), resp.data.replace(b'&#39;', b"'"), path)

    with open(self.fLog, 'rb') as f:
      log = f.read()
    self.assertIn(self.kRenamed.encode('utf-8'), log)


class CNonASCIIMixTests(CWebTestBase):
  """Pages and mail that put values read from data files beside request,
  URL and JSON values, with non-ASCII in both: each reaches the page as
  the same text, and the page and mail as UTF-8."""

  kText = '\xc9t\xe9 Caf\xe9'

  def setUp(self):
    CWebTestBase.setUp(self)
    for name in ('notes', 'publish-requests', 'editor-requests'):
      os.mkdir(os.path.join(self.fTmp, name))
    self.fPatch.Set(tunejam, 'kNotesDir', os.path.join(self.fTmp, 'notes'))
    self.fPatch.Set(tunejam, 'kPublishRequestDir', os.path.join(self.fTmp, 'publish-requests'))
    self.fPatch.Set(tunejam, 'kEditorRequestDir', os.path.join(self.fTmp, 'editor-requests'))

  def _PostJSON(self, path, data):
    return self._Post(path, data=json.dumps(data), content_type='application/json')

  def _AssertPage(self, path, *expected):
    resp = self.fClient.get(path)
    self.assertEqual(resp.status_code, 200, path)
    for text in expected:
      self.assertIn(text, resp.get_data(as_text=True), path)
      self.assertIn(text.encode('utf-8'), resp.data, path)
    return resp

  def test_notes_with_non_ascii_text_and_display_name(self):
    # Note text is stored as JSON and the display name in the .profile file
    self._Tune('ete', title=self.kText)
    event = self._Event('evt', title=self.kText)
    event.sets = ['ete']
    event.WriteEvent()
    self._LogIn('user@example.com', 'admin')
    resp = self._PostJSON('/ajax/profile/display-name', {'display_name': self.kText + ' Name'})
    self.assertEqual(resp.status_code, 200)
    with open(tunejam._ProfilePath('user@example.com'), 'rb') as f:
      self.assertIn(('display_name=%s Name\n' % self.kText).encode('utf-8'), f.read())
    for target_type, target_id in (('tune', 'ete'), ('event', 'evt'), ('set_tune', 'ete:ete')):
      resp = self._PostJSON('/ajax/notes/add', {'target_type': target_type, 'target_id': target_id,
                                                'text': self.kText + ' <note>', 'event_sid': 'evt'})
      self.assertTrue(json.loads(resp.data)['ok'])
    note = self.kText + ' &lt;note&gt;'
    self._AssertPage('/tune/ete', note, self.kText + ' Name')
    self._AssertPage('/event/evt', note, self.kText + ' Name')
    self._AssertPage('/sets/ete', note)
    self._AssertPage('/sets/ete&event=evt', note)

  def test_non_ascii_coowner_email(self):
    # The co-owner is read back from the .evt file, and its profile hash
    # is of the address's UTF-8
    self._Event('evt', title=self.kText)
    self._LogIn('user@example.com', 'admin')
    resp = self._Post('/event/evt/settings', data={'action': 'add_coowner',
                                                   'email': self.kText + '@example.com'})
    self.assertEqual(resp.status_code, 303)
    self._AssertPage('/event/evt', self.kText.lower() + '@example.com')
    import hashlib
    self.assertEqual(tunejam._ProfileHash(self.kText + '@x.org'),
                     hashlib.md5((self.kText.lower() + '@x.org').encode('utf-8')).hexdigest())

  def test_non_ascii_set_title_and_edit_link(self):
    from urllib.parse import quote
    self._Tune('ete', title=self.kText)
    self._LogIn('user@example.com', 'admin')
    title = quote(self.kText)
    self.assertEqual(title, quote(self.kText.encode('utf-8')))
    self._AssertPage('/sets/ete&title=' + title, self.kText, '/tune/ete/edit?return=')
    self._AssertPage('/tune/ete/edit?return=' + quote('/sets/ete&title=' + title, safe=''),
                     quote('/sets/ete&title=' + title, safe=''))

  def test_request_mails_mix_file_and_form_text(self):
    self._LogIn('reg@example.com', 'regular')
    self._PostJSON('/ajax/profile/display-name', {'display_name': self.kText})
    self._Event('evt', title=self.kText, owner='reg@example.com', private=1)
    self._Post('/event/evt/settings', data={'action': 'toggle_private'})
    self._PostJSON('/ajax/profile/request-editor', {})
    self._LogIn('user@example.com', 'admin')
    self._PostJSON(tunejam.kAdminRoute + '/publish/deny',
                   {'event_sid': 'evt', 'notes': self.kText + ' notes'})
    self._PostJSON(tunejam.kAdminRoute + '/editor/deny',
                   {'email': 'reg@example.com', 'notes': self.kText + ' notes'})
    subjects = [args[1] for args, kw in self.fMail]
    self.assertEqual(subjects, ['Publish Request: ' + self.kText,
                                'Editor Request: ' + self.kText,
                                'Publish Request Denied: ' + self.kText,
                                'Editor Request Denied'])
    for args, kw in self.fMail:
      self.assertTrue(isinstance(args[2], str), args)
    self.assertIn(self.kText + ' notes', self.fMail[2][0][2])
    self.assertIn(self.kText + ' notes', self.fMail[3][0][2])

  def _RealSendEmail(self):
    return [v for o, n, v in self.fPatch.fSaved if o is tunejam and n == '_SendEmail'][0]

  def test_send_email_job_reads_back_the_text(self):
    # Off macOS a mail with a job id is written to a job file for the
    # detached helper, which must read back as the same text
    import subprocess
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: None)
    self.fPatch.Set(tunejam.sys, 'platform', 'linux')
    self.fPatch.Set(tunejam, 'ReadEmailConfig', lambda: {
      'host': 'smtp.example.com', 'username': 'site@example.com', 'password': 'pw'})
    self._RealSendEmail()('admin@example.com', 'Digest: ' + self.kText,
                          'Tune "%s"' % self.kText, job_id='a' * 32)
    with open(os.path.join(tunejam.kEmailJobsDir, 'a' * 32 + '.job'), encoding='utf-8') as f:
      job = json.load(f)
    self.assertEqual(job, {'recipients': ['admin@example.com'],
                           'subject': 'Digest: ' + self.kText,
                           'body': 'Tune "%s"' % self.kText})

  def test_send_email_on_macos_encodes_utf8(self):
    sent = []
    class CSMTP(CFakeSMTP):
      fLog = []
      def sendmail(self, from_addr, to_addrs, text):
        sent.append(text)
    self.fPatch.Set(mailer.smtplib, 'SMTP', CSMTP)
    self.fPatch.Set(tunejam.sys, 'platform', 'darwin')
    self.fPatch.Set(tunejam, 'ReadEmailConfig', lambda: {
      'host': 'smtp.example.com', 'username': 'site@example.com', 'password': 'pw'})
    self._RealSendEmail()('admin@example.com', 'Publish: ' + self.kText, self.kText + ' body')
    import email
    import email.header
    msg = email.message_from_string(sent[0])
    self.assertEqual(msg.get_content_charset(), 'utf-8')
    self.assertEqual(msg.get_payload(decode=True), (self.kText + ' body').encode('utf-8'))
    subject = email.header.decode_header(msg['Subject'])[0]
    self.assertEqual(subject[0].decode(subject[1]), 'Publish: ' + self.kText)


class CFakeSMTP(object):
  """Stands in for smtplib.SMTP: records each call in fLog (a class
  attribute, set per test) and sends nothing."""
  fLog = None

  def __init__(self, host, port, timeout=None):
    self.fLog.append(('connect', host, port))

  def starttls(self, context=None):
    self.fLog.append(('starttls', context))

  def login(self, user, password):
    self.fLog.append(('login', user, password))

  def sendmail(self, from_addr, to_addrs, text):
    self.fLog.append(('sendmail', from_addr, to_addrs, text))

  def quit(self):
    self.fLog.append(('quit',))

  def close(self):
    self.fLog.append(('close',))


class CMailerTests(CSecurityTestBase):
  """Site mail is sent from the site's own process, or by mailer.py run
  as a detached helper on a job file; the SMTP password never goes on a
  command line, where ps shows it to every local user."""

  kConfig = {'host': 'smtp.example.com', 'port': '587',
             'username': 'site@example.com', 'password': 'secret-pw'}

  def setUp(self):
    CSecurityTestBase.setUp(self)
    self.fSMTPLog = []
    self.fPatch.Set(CFakeSMTP, 'fLog', self.fSMTPLog)
    self.fPatch.Set(mailer.smtplib, 'SMTP', CFakeSMTP)
    self.fPatch.Set(tunejam.sys, 'platform', 'linux')
    with open(tunejam.kEmailConf, 'w') as f:
      for key, value in sorted(self.kConfig.items()):
        f.write('%s=%s\n' % (key, value))
    import subprocess
    self.fRealPopen = subprocess.Popen
    self.fPopenCalls = []
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: self.fPopenCalls.append((argv, kw)))

  def _Real(self, name):
    return [v for o, n, v in self.fPatch.fSaved if o is tunejam and n == name][0]

  def _Sent(self):
    return [entry for entry in self.fSMTPLog if entry[0] == 'sendmail']

  def test_send_without_job_sends_in_process(self):
    self._Real('_SendEmail')('to@example.com', 'Subject', 'Body')
    self.assertEqual(self.fPopenCalls, [])
    self.assertEqual(self.fSMTPLog[0], ('connect', 'smtp.example.com', 587))
    self.assertEqual(self.fSMTPLog[1][0], 'starttls')
    import ssl
    self.assertEqual(self.fSMTPLog[1][1].verify_mode, ssl.CERT_REQUIRED)
    self.assertEqual(self.fSMTPLog[2], ('login', 'site@example.com', 'secret-pw'))
    (_, from_addr, to_addrs, text), = self._Sent()
    self.assertEqual((from_addr, to_addrs), ('site@example.com', ['to@example.com']))
    self.assertIn('To: to@example.com', text)
    self.assertEqual(self.fSMTPLog[-1], ('quit',))

  def test_unconfigured_mail_raises(self):
    os.remove(tunejam.kEmailConf)
    self.assertRaises(Exception, self._Real('_SendEmail'), 'to@example.com', 'S', 'B')
    self.assertRaises(Exception, self._Real('_SendEmail'), 'to@example.com', 'S', 'B',
                      job_id='a' * 32)
    self.assertRaises(Exception, self._Real('_SendEmailsAsync'), ['to@example.com'], 'S', 'B')
    self.assertEqual(os.listdir(tunejam.kEmailJobsDir), [])
    self.assertEqual(self.fPopenCalls, [])

  def _AssertJobStarted(self, job_id, recipients, subject, body):
    (argv, kw), = self.fPopenCalls
    job_path = os.path.join(tunejam.kEmailJobsDir, job_id + '.job')
    self.assertEqual(argv, [sys.executable, '-I',
                            os.path.join(_src_dir, 'website', 'mailer.py'),
                            job_path, tunejam.kEmailConf])
    self.assertNotIn('secret-pw', ' '.join(argv))
    self.assertIs(kw['preexec_fn'], os.setsid)
    self.assertTrue(kw['close_fds'])
    self.assertEqual(kw['stdout'].name, os.devnull)
    self.assertEqual(stat.S_IMODE(os.stat(job_path).st_mode), 0o660)
    with open(job_path, encoding='utf-8') as f:
      self.assertEqual(json.load(f), {'recipients': recipients,
                                      'subject': subject, 'body': body})
    status_path = os.path.join(tunejam.kEmailJobsDir, job_id + '.status')
    with open(status_path) as f:
      self.assertEqual(json.load(f), {'status': 'sending'})
    self.assertEqual(self.fSMTPLog, [])
    return job_path

  def test_send_with_job_starts_helper(self):
    self._Real('_SendEmail')('to@example.com', 'Sub\nject', 'Body', job_id='b' * 32)
    self._AssertJobStarted('b' * 32, ['to@example.com'], 'Sub ject', 'Body')

  def test_async_sends_one_job_for_all(self):
    job_id = self._Real('_SendEmailsAsync')(['a@example.com', 'b@example.com'], 'S', 'B')
    self._AssertJobStarted(job_id, ['a@example.com', 'b@example.com'], 'S', 'B')

  def test_run_job_sends_and_reports_sent(self):
    self._Real('_SendEmailsAsync')(['a@example.com', 'b@example.com'], 'S', '\xc9t\xe9')
    (argv, kw), = self.fPopenCalls
    mailer.RunJob(argv[3], argv[4])
    self.assertFalse(os.path.exists(argv[3]))
    self.assertEqual([entry[2] for entry in self._Sent()],
                     [['a@example.com'], ['b@example.com']])
    self.assertEqual(self.fSMTPLog[2], ('login', 'site@example.com', 'secret-pw'))
    resp = self.fClient.get('/ajax/email-status/' + os.path.basename(argv[3])[:-4])
    self.assertEqual(json.loads(resp.data), {'status': 'sent'})
    self.assertEqual(os.listdir(tunejam.kEmailJobsDir), [])

  def test_run_job_reports_error(self):
    class CFailSMTP(CFakeSMTP):
      def login(self, user, password):
        import smtplib
        raise smtplib.SMTPAuthenticationError(535, b'bad credentials')
    self.fPatch.Set(mailer.smtplib, 'SMTP', CFailSMTP)
    self._Real('_SendEmail')('to@example.com', 'S', 'B', job_id='c' * 32)
    (argv, kw), = self.fPopenCalls
    mailer.RunJob(argv[3], argv[4])
    resp = json.loads(self.fClient.get('/ajax/email-status/' + 'c' * 32).data)
    self.assertEqual(resp['status'], 'error')
    self.assertIn('bad credentials', resp['error'])
    self.assertEqual(self.fSMTPLog[-1], ('quit',))
    self.assertEqual(self._Sent(), [])

  def test_helper_process_runs_the_job(self):
    # The real helper, started as the site starts it, against an SMTP
    # port nothing listens on: it must read the job, remove it and
    # report the failure in the status file
    import socket
    import subprocess
    import time
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    with open(tunejam.kEmailConf, 'w') as f:
      f.write('host=127.0.0.1\nport=%d\nusername=u\npassword=p\n' % port)
    self.fPatch.Set(subprocess, 'Popen', self.fRealPopen)
    self._Real('_SendEmail')('to@example.com', 'S', 'B', job_id='d' * 32)
    status_path = os.path.join(tunejam.kEmailJobsDir, 'd' * 32 + '.status')
    deadline = time.time() + 20
    status = None
    while time.time() < deadline:
      with open(status_path) as f:
        status = json.load(f)
      if status['status'] != 'sending':
        break
      time.sleep(0.1)
    self.assertEqual(status['status'], 'error', status)
    self.assertEqual(os.listdir(tunejam.kEmailJobsDir), ['d' * 32 + '.status'])
    self.assertEqual(stat.S_IMODE(os.stat(status_path).st_mode), 0o660)


class CDecisionMailTests(CWebTestBase):
  """The admin's approve/deny of publish and editor requests: a mail
  that fails before it starts sending must be reported, not given a job
  id whose missing status file /ajax/email-status reads as sent."""

  def setUp(self):
    CWebTestBase.setUp(self)
    for name in ('publish-requests', 'editor-requests', 'email-jobs'):
      os.mkdir(os.path.join(self.fTmp, name))
    self.fPatch.Set(tunejam, 'kPublishRequestDir', os.path.join(self.fTmp, 'publish-requests'))
    self.fPatch.Set(tunejam, 'kEditorRequestDir', os.path.join(self.fTmp, 'editor-requests'))
    self.fPatch.Set(tunejam, 'kEmailJobsDir', os.path.join(self.fTmp, 'email-jobs'))
    self.fPatch.Set(tunejam, 'WriteEmailConfig', lambda key, value: None)
    self.fPatch.Set(tunejam, 'IncrementPublishApprovals', lambda email: None)
    self.fPatch.Set(tunejam.sys, 'platform', 'linux2')

  def _PostJSON(self, path, data):
    return json.loads(self._Post(path, data=json.dumps(data),
                                 content_type='application/json').data)

  def _Decide(self):
    """Make each of the four decisions on a fresh request; return the
    responses."""
    self._LogIn('admin@example.com', 'admin')
    results = []
    for action in ('approve', 'deny'):
      self._Event('evt', owner='reg@example.com', private=1)
      tunejam.CreatePublishRequest('evt', 'reg@example.com')
      results.append(self._PostJSON(tunejam.kAdminRoute + '/publish/' + action,
                                    {'event_sid': 'evt', 'notes': 'n'}))
      tunejam.CreateEditorRequest('reg@example.com')
      results.append(self._PostJSON(tunejam.kAdminRoute + '/editor/' + action,
                                    {'email': 'reg@example.com', 'notes': 'n'}))
    return results

  def test_failed_mail_is_reported(self):
    def fail(*args, **kw):
      raise Exception('Email not configured')
    self.fPatch.Set(tunejam, '_SendEmail', fail)
    for result in self._Decide():
      self.assertTrue(result['ok'], result)
      self.assertEqual(result['job_id'], None, result)
      self.assertEqual(result['email_error'],
                       'The email to reg@example.com could not be sent.')

  def test_started_mail_gives_job_id(self):
    results = self._Decide()
    self.assertEqual(len(self.fMail), 4)
    for result in results:
      self.assertEqual(len(result['job_id']), 32, result)
      self.assertEqual(result['email_error'], None, result)
    self.assertEqual([kw['job_id'] for args, kw in self.fMail],
                     [r['job_id'] for r in results])


class CIndexPageTests(CWebTestBase):

  def test_tune_without_key_is_listed_on_key_indexes(self):
    # A .spec with no K: line leaves CTune.key None
    self._Tune(name='keyed', title='Keyed Reel')
    self._Tune(name='twokeys', title='Two Key Reel', key='D/G')
    with open(os.path.join(utils.kDatabaseDir, 'keyless.spec'), 'w') as f:
      f.write('T:Keyless Reel\nC:reel\nL:1/8\nM:4/4\n--\n|ABcd|\n--\n| D | G |\n')
    # /index/sheet lists only tunes with full sheet music
    sheet_dir = os.path.join(self.fTmp, 'tunes')
    os.mkdir(sheet_dir)
    self.fPatch.Set(utils, 'kSheetMusicDir', sheet_dir)
    for name in ('keyed', 'twokeys', 'keyless'):
      with open(os.path.join(sheet_dir, name + '.abc'), 'w') as f:
        f.write('X:1\nT:x\nK:D\n|ABcd|\n')
    utils.InvalidateTuneIndex()
    self.assertIsNone(self._ReadKey('keyless'))
    for path in ('/index/key', '/index/sheet/key'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 200, path)
      body = resp.get_data(as_text=True)
      self.assertIn('Keyless Reel', body, path)
      self.assertIn(tunejam.kNoKeyLabel, body, path)
      self.assertIn('Multiple Keys', body, path)
      self.assertIn('D Major', body, path)
      # Key-less tunes are listed last, after Multiple Keys
      self.assertLess(body.index('D Major'), body.index('Multiple Keys'), path)
      self.assertLess(body.index('Multiple Keys'), body.index(tunejam.kNoKeyLabel), path)

  def _ReadKey(self, name):
    obj = utils.CTune(name)
    obj.ReadDatabase()
    return obj.key

  def test_generated_abc_has_no_none_key(self):
    with open(os.path.join(utils.kDatabaseDir, 'keyless.spec'), 'w') as f:
      f.write('T:Keyless Reel\nC:reel\nL:1/8\nM:4/4\n--\n|ABcd|\n--\n| D | G |\n')
    obj = utils.CTune('keyless')
    obj.ReadDatabase()
    for abc in (obj.MakeNotes(), obj.MakeNotesLarge(), obj.MakeCardSmall(),
                obj.MakeCardRing(), obj.MakeFlipBook(0)):
      self.assertNotIn('None', abc)
      self.assertIn('\nK:\n', abc)
    self._Tune(name='keyed', title='Keyed Reel')
    obj = utils.CTune('keyed')
    obj.ReadDatabase()
    self.assertIn('\nK:D\n', obj.MakeNotes())


class CSheetMusicPageTests(CWebTestBase):
  """/sheet/... for tunes with and without full sheet music
  (data/tunes/<name>.abc), which most tunes don't have"""

  def setUp(self):
    CWebTestBase.setUp(self)
    self.fSheetDir = os.path.join(self.fTmp, 'tunes')
    os.mkdir(self.fSheetDir)
    self.fPatch.Set(utils, 'kSheetMusicDir', self.fSheetDir)
    self._Tune(name='withsheet', title='With Sheet Reel')
    self._Tune(name='nosheet', title='No Sheet Reel')
    with open(os.path.join(self.fSheetDir, 'withsheet.abc'), 'w') as f:
      f.write('X:1\nT:With Sheet Reel\nL:1/8\nM:4/4\nK:D\n|ABcd efga|\n')
    # Full sheet music but no .spec
    with open(os.path.join(self.fSheetDir, 'abconly.abc'), 'w') as f:
      f.write('X:1\nT:ABC Only\nK:D\n|ABcd|\n')

  def test_missing_sheet_music_is_404(self):
    for path in ('/sheet/print/nosheet', '/sheet/print/abconly', '/sheet/print/nosuchtune',
                 '/sheet/print/withsheet&nosheet', '/sheet/print/withsheet&',
                 '/sheet/nosheet', '/sheet/abconly', '/sheet/nosuchtune',
                 '/sheet/abc/nosheet', '/sheet/abc/abconly', '/sheet/abc/nosuchtune'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 404, path)

  def test_sheet_music_is_served(self):
    # Built by the detached build the first GET starts, then served
    resp = self.fClient.get('/sheet/print/withsheet')
    self.assertIn('is being built, please wait.', resp.get_data(as_text=True))
    self.assertEqual(self.fBookBuilds, [['sheet/print/withsheet']])
    import crontask
    crontask.build_books(['sheet/print/withsheet'])
    resp = self.fClient.get('/sheet/print/withsheet')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(resp.mimetype, 'application/pdf')
    self.assertTrue(resp.data.startswith(b'%PDF'))
    resp.close()
    resp = self.fClient.get('/sheet/withsheet')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(resp.mimetype, 'image/png')
    resp.close()
    resp = self.fClient.get('/sheet/abc/withsheet')
    self.assertEqual(resp.status_code, 200)
    self.assertIn('With Sheet Reel', resp.get_data(as_text=True))

  def test_has_melody(self):
    for notes, expected in (('|ABcd|\n', True), ('|\n', False), ('', False),
                            ('"D"| z4 |:\n', False), ('% just a comment\n|\n', False),
                            ('K:G\n|"G"g2|\n', True), ('!trill!|z|\n', False)):
      obj = utils.CTune('x')
      obj.raw_notes = notes
      self.assertEqual(obj.HasMelody(), expected, repr(notes))

  def test_tune_files_are_replaced_whole(self):
    # A book build in another process may be reading a tune's cached
    # files while this one remakes them: each new file is written aside
    # and renamed over the old, which a reader that has it open keeps
    obj = utils.CTune('withsheet')
    makers = (obj.MakeNotesSVGFile, obj.MakeNotesEPSFile, obj.MakeNotesPNGFile,
              obj.MakeSheetMusicEPSFile, obj.MakeSheetMusicPNGFile,
              obj.MakeSheetMusicPDFFile)
    paths = [make() for make in makers]
    held = []
    for path in paths:
      self.assertTrue(path and os.path.getsize(path) > 0, path)
      f = open(path, 'rb')
      self.addCleanup(f.close)
      held.append((path, f, os.stat(path).st_ino, os.path.getsize(path)))
      os.utime(path, (1000, 1000))     # older than the .spec: stale
    self.assertEqual([make() for make in makers], paths)
    for path, f, ino, size in held:
      self.assertNotEqual(os.stat(path).st_ino, ino, path)
      self.assertEqual(len(f.read()), size, path)
      self.assertGreater(os.path.getmtime(path), 1000, path)
    tune_dir = os.path.join(utils.kCacheLoc, 'tune')
    self.assertEqual([fn for fn in os.listdir(tune_dir) if '.tmp' in fn], [])

  def test_failed_tune_file_leaves_nothing_aside(self):
    obj = utils.CTune('withsheet')
    from io import StringIO
    err = StringIO()
    self.fPatch.Set(sys, 'stderr', err)
    self.fPatch.Set(utils, '_gReportedSubjects', set())
    def failing_gs(args):
      # Fails partway, leaving what it wrote
      for arg in args:
        if arg.startswith('-sOutputFile='):
          with open(arg[len('-sOutputFile='):], 'w') as f:
            f.write('partial')
      return 1, 'Error: no\n'
    self.fPatch.Set(utils, '_RunGhostscript', failing_gs)
    self.assertIsNone(obj.MakeSheetMusicPDFFile())
    self.assertIsNone(obj.MakeNotesPNGFile())
    self.assertEqual(err.getvalue(), 'tune withsheet: gs failed: Error: no\n')
    tune_dir = os.path.join(utils.kCacheLoc, 'tune')
    self.assertEqual([fn for fn in os.listdir(tune_dir) if '.tmp' in fn
                      or fn.endswith(('.png', '.pdf'))], [])

  def test_tune_without_sheet_music_makes_no_files(self):
    obj = utils.CTune('nosheet')
    self.assertIsNone(obj.MakeSheetMusicPDFFile())
    self.assertIsNone(obj.MakeSheetMusicEPSFile())
    self.assertIsNone(obj.MakeSheetMusicPNGFile())


class CPageTypeTests(CWebTestBase):
  """/watch/<type>/<sid> and /sets/...&pagetype=... with a page type
  CreateTuneHTML doesn't lay out"""

  def setUp(self):
    CWebTestBase.setUp(self)
    self._Tune(name='pt1', title='Page Type Reel')
    event = self._Event()
    event.sets = ['pt1']
    event.current_set = 'pt1'
    event.WriteEvent()

  def test_watch_known_types(self):
    for path in ('/watch/evt', '/watch/both/evt', '/watch/notes/evt', '/watch/chords/evt'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 200, path)
      self.assertIn('Page Type Reel', resp.get_data(as_text=True), path)

  def test_watch_unknown_type_is_404(self):
    for path in ('/watch/set/evt', '/watch/x/evt'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 404, path)

  def test_sets_unknown_pagetype_shows_both(self):
    resp = self.fClient.get('/sets/pt1&pagetype=x&event=evt')
    self.assertEqual(resp.status_code, 200)
    self.assertIn('Page Type Reel', resp.get_data(as_text=True))
    self.assertNotIn('pagetype=x', resp.get_data(as_text=True))


class CSetsSpecArgTests(CWebTestBase):
  """/sets/<spec>: old session= links, other key=value options and tunes
  that don't exist"""

  def setUp(self):
    CWebTestBase.setUp(self)
    self._Tune(name='sa1', title='Spec Arg Reel')
    self._Event(name='sevt', title='Spec Jam')

  def test_session_is_event(self):
    resp = self.fClient.get('/sets/sa1&session=sevt')
    self.assertEqual(resp.status_code, 200)
    self.assertIn('Spec Arg Reel', resp.get_data(as_text=True))
    self.assertIn('Set from Event', resp.get_data(as_text=True))
    self.assertIn('Spec Jam', resp.get_data(as_text=True))

  def test_session_print_gets_only_tunes(self):
    calls = []
    def create(name, title, subtitle, tunes):
      calls.append(tunes)
      return 'pdf'
    self.fPatch.Set(tunejam, 'CreateTuneSetPDF', create)
    resp = self.fClient.get('/sets/sa1&session=sevt&print=1')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(calls, [['sa1']])

  def test_other_options_ignored(self):
    resp = self.fClient.get('/sets/sa1&save=1&foo=bar')
    self.assertEqual(resp.status_code, 200)
    self.assertIn('Spec Arg Reel', resp.get_data(as_text=True))

  def test_unknown_tune_is_404(self):
    for path in ('/sets/the_wren&session=sevt&print=1', '/sets/sa1&nosuchtune',
                 '/sets/sa1&no%20such', '/sets/sid/sevt/edit/sa1&nosuchtune'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 404, path)


class CPrintUnknownNameTests(CWebTestBase):
  """/print/book/<name> and /print/event/<name> for a book or event that
  doesn't exist are a 404, not a 500"""

  def test_unknown_book_is_404(self):
    for path in ('/print/book/nosuchbook', '/print/book/x.book', '/print/book'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 404, path)

  def test_known_book_is_printed(self):
    with open(os.path.join(utils.kDatabaseDir, 'pbook.book'), 'w') as f:
      f.write('Print Book\nSubtitle\nDate\nContact\n--\n# no sets\n')
    with open(utils.BookPDFFile('pbook'), 'wb') as f:
      f.write(b'%PDF-1.4\n')
    resp = self.fClient.get('/print/book/pbook')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(resp.data, b'%PDF-1.4\n')

  def test_unknown_event_is_404(self):
    for path in ('/print/event/nosuchevent', '/print/event/x.evt', '/print/event'):
      resp = self.fClient.get(path)
      self.assertEqual(resp.status_code, 404, path)

  def test_known_private_event_still_checked(self):
    self._Event(name='pevt', private=1)
    resp = self.fClient.get('/print/event/pevt')
    self.assertEqual(resp.status_code, 200)
    self.assertIn('This event is private.', resp.get_data(as_text=True))


class CUnhandledExceptionLogTests(CWebTestBase):
  """An unhandled exception in a request writes its traceback to stderr
  (the Apache error log under CGI) and shows the client none of it"""

  def test_traceback_to_stderr_not_client(self):
    from io import StringIO
    err = StringIO()
    self.fPatch.Set(sys, 'stderr', err)
    self.fPatch.Set(tunejam.app, 'testing', False)
    self.fPatch.Set(tunejam.app, 'debug', False)
    def boom(*args, **kw):
      raise utils.CDataError('Could not find book secret-marker')
    self.fPatch.Set(tunejam, 'get_all_books', boom)
    resp = self.fClient.get('/print')
    self.assertEqual(resp.status_code, 500)
    self.assertNotIn('secret-marker', resp.get_data(as_text=True))
    self.assertNotIn('Traceback', resp.get_data(as_text=True))
    logged = err.getvalue()
    self.assertIn('tunejam: exception on GET /print', logged)
    self.assertIn('Traceback', logged)
    self.assertIn('CDataError: Could not find book secret-marker', logged)


class CQuietBookRegenerationTests(CWebTestBase):
  """The hourly cron (crontask.py --quiet) mails whatever it prints, so a
  book regeneration must print only real problems"""

  def setUp(self):
    CWebTestBase.setUp(self)
    utils._gReportedSubjects.clear()
    saved_umask = os.umask(0o022)
    try:
      import crontask    # sets the process umask on import
    finally:
      os.umask(saved_umask)
    self.fCrontask = crontask
    self._Tune(name='goodreel', title='Good Reel')
    self._Tune(name='otherjig', title='Other Jig', klass='jig', meter='6/8',
               raw_notes='|"D"ABc def|\n')
    # An empty melody, as data/db/tully_crine.spec has
    self._Tune(name='nomelody', title='No Melody', raw_notes='|\n')
    with open(os.path.join(utils.kDatabaseDir, 'testbook.book'), 'w') as f:
      f.write('Test Book\nTest Sets\n\nhttp://example.com\n--\n'
              'goodreel nomelody otherjig\n\nnomelody goodreel\n')

  def tearDown(self):
    utils._gReportedSubjects.clear()
    CWebTestBase.tearDown(self)

  def _RunCapturingFDs(self, fn):
    """Run fn with file descriptors 1 and 2 sent to a file, so output from
    child processes is caught too; returns (stdout, stderr) text"""
    outs = []
    saved = []
    for fd in (1, 2):
      out = tempfile.TemporaryFile()
      outs.append(out)
      saved.append(os.dup(fd))
    sys.stdout.flush()
    sys.stderr.flush()
    # The test runner may have replaced sys.stdout and sys.stderr, so
    # point them at descriptors 1 and 2 too
    saved_files = sys.stdout, sys.stderr
    try:
      os.dup2(outs[0].fileno(), 1)
      os.dup2(outs[1].fileno(), 2)
      sys.stdout = os.fdopen(os.dup(1), 'w', 1)
      sys.stderr = os.fdopen(os.dup(2), 'w', 1)
      fn()
    finally:
      for f in (sys.stdout, sys.stderr):
        if f not in saved_files:
          f.close()
      sys.stdout, sys.stderr = saved_files
      for fd, old in zip((1, 2), saved):
        os.dup2(old, fd)
        os.close(old)
    texts = []
    for out in outs:
      out.seek(0)
      texts.append(out.read().decode('utf-8', 'replace'))
      out.close()
    return texts

  def test_forced_quiet_regeneration_prints_only_problems(self):
    stdout, stderr = self._RunCapturingFDs(
      lambda: self.fCrontask.regenerate_books(force=True, log=False))
    self.assertEqual(stdout, '')
    # One line for the tune with no melody, though it is on many pages
    self.assertEqual(stderr, 'tune nomelody: no melody in its .spec, so no melody reminder\n')
    book_dir = os.path.join(utils.kCacheLoc, 'book')
    for name in ('all', 'all-by-section', 'all-by-time', 'flip', 'flip-by-time', 'testbook'):
      fn = os.path.join(book_dir, name + '.pdf')
      self.assertTrue(os.path.getsize(fn) > 10000, name)
    # No partial or temporary files left behind
    self.assertEqual([fn for fn in os.listdir(book_dir) if fn.endswith('.tmp')], [])
    self.assertEqual([fn for fn in os.listdir(os.path.join(utils.kCacheLoc, 'tune'))
                      if fn.startswith('nomelody')], [])

  def test_tool_failure_is_one_line_per_tune(self):
    # gs fails on every PNG: one line for each tune, not one per page
    real = utils._RunTool
    def failing_gs(argv):
      if argv[0] == 'gs' and '-sDEVICE=pngmono' in argv:
        return 1, 'GPL Ghostscript\nError: /undefined in y0\nOperand stack:\n   24.0\n'
      return real(argv)
    self.fPatch.Set(utils, '_RunTool', failing_gs)
    stdout, stderr = self._RunCapturingFDs(
      lambda: self.fCrontask.regenerate_books(force=True, log=False))
    self.assertEqual(stdout, '')
    self.assertEqual(sorted(stderr.splitlines()), [
      'tune goodreel: gs failed: Error: /undefined in y0',
      'tune nomelody: no melody in its .spec, so no melody reminder',
      'tune otherjig: gs failed: Error: /undefined in y0',
    ])


class CBookStalenessTests(CWebTestBase):
  """crontask --force (and Rebuild All Books) remakes up-to-date books, and
  a tune leaving a book makes its PDF stale"""

  def setUp(self):
    CWebTestBase.setUp(self)
    saved_umask = os.umask(0o022)
    try:
      import crontask    # sets the process umask on import
    finally:
      os.umask(saved_umask)
    self.fCrontask = crontask
    self._Tune(name='goodreel', title='Good Reel')
    self._Tune(name='otherjig', title='Other Jig', klass='jig', meter='6/8',
               raw_notes='|"D"ABc def|\n')
    with open(os.path.join(utils.kDatabaseDir, 'testbook.book'), 'w') as f:
      f.write('Test Book\nTest Sets\n\nhttp://example.com\n--\n'
              'goodreel otherjig\n')

  def _MarkOld(self, target):
    """Replace the cached PDF with a marker, dated as up to date"""
    stat = os.stat(target)
    with open(target, 'w') as f:
      f.write('old')
    os.utime(target, (stat.st_atime, stat.st_mtime))

  def _Read(self, fn):
    with open(fn, 'rb') as f:
      return f.read()

  def test_force_remakes_up_to_date_book(self):
    book = utils.CBook('testbook')
    target = book.GeneratePDF(generate=True)
    self.assertTrue(book._GetCacheFile('.pdf')[1])
    self._MarkOld(target)
    self.assertTrue(book._GetCacheFile('.pdf')[1])
    # generate only remakes a stale book
    book.GeneratePDF(generate=True)
    self.assertEqual(self._Read(target), b'old')
    book.GeneratePDF(generate=True, force=True)
    self.assertTrue(self._Read(target).startswith(b'%PDF'))

  def test_forced_cron_run_remakes_up_to_date_books(self):
    import allbook
    book = allbook.CAllBook()
    target = book.GeneratePDF(generate=True)
    self._MarkOld(target)
    self.assertTrue(allbook.CAllBook()._GetCacheFile('.pdf')[1])
    self.fCrontask.regenerate_books(force=True, log=False)
    self.assertTrue(self._Read(target).startswith(b'%PDF'))

  def test_tune_leaving_book_makes_it_stale(self):
    import allbook
    target = allbook.CAllBook().GeneratePDF(generate=True)
    self.assertEqual(self._Read(target + '.tunes'), b'goodreel otherjig\n')
    self.assertTrue(allbook.CAllBook()._GetCacheFile('.pdf')[1])
    # Made incomplete, as tully_crine was: no longer one of the book's
    # tunes, so its newer .spec alone wouldn't show the PDF is stale
    self._Tune(name='otherjig', title='Other Jig', klass='incomplete', meter='6/8',
               raw_notes='|"D"ABc def|\n')
    book = allbook.CAllBook()
    self.assertEqual(book.AllTunes(), ['goodreel'])
    self.assertFalse(book._GetCacheFile('.pdf')[1])
    book.GeneratePDF(generate=True)
    self.assertEqual(self._Read(target + '.tunes'), b'goodreel\n')
    self.assertTrue(allbook.CAllBook()._GetCacheFile('.pdf')[1])

  def test_deleted_tune_makes_book_stale(self):
    import flipbook
    flipbook.CFlipBook().GeneratePDF(generate=True)
    self.assertTrue(flipbook.CFlipBook()._GetCacheFile('.pdf')[1])
    os.remove(os.path.join(utils.kDatabaseDir, 'otherjig.spec'))
    utils.InvalidateTuneIndex()
    self.assertFalse(flipbook.CFlipBook()._GetCacheFile('.pdf')[1])

  def test_new_abcm2ps_makes_renderings_stale(self):
    # A new abcm2ps binary remakes tune and book renderings made with
    # the old one, though no .spec or .abc changed (book pages aren't
    # cached: see utils.kBookPagePrefix)
    book = utils.CBook('testbook')
    target = book.GeneratePDF(generate=True)
    tune = utils.CTune('goodreel')
    tune_target = tune.MakeNotesEPSFile()
    def up_to_date():
      return (tune._GetCacheFile('notes.eps')[1],
              utils.CBook('testbook')._GetCacheFile('.pdf')[1])
    self.assertTrue(os.path.exists(tune_target))
    self.assertEqual(up_to_date(), (True, True))
    fake = os.path.join(self.fTmp, 'abcm2ps')
    with open(fake, 'w') as f:
      f.write('new')
    self.fPatch.Set(utils, 'kExecutable', fake)
    # An older binary changes nothing
    when = os.stat(target).st_mtime
    os.utime(fake, (when - 100, when - 100))
    self.assertEqual(up_to_date(), (True, True))
    os.utime(fake, (when + 100, when + 100))
    self.assertEqual(up_to_date(), (False, False))

  def test_pdf_without_tune_list_is_stale(self):
    # As every PDF made before the list was kept: rebuilt once
    book = utils.CBook('testbook')
    target = book.GeneratePDF(generate=True)
    os.remove(target + '.tunes')
    self.assertFalse(book._GetCacheFile('.pdf')[1])

  def _PageFiles(self):
    return sorted(os.listdir(os.path.join(utils.kCacheLoc, 'tuneset')))

  def test_books_sharing_a_set_keep_their_own_pages(self):
    # Two books with the same set, built at once (here, the second while
    # gs joins the first), each join their own pages, not the other's
    with open(os.path.join(utils.kDatabaseDir, 'otherbook.book'), 'w') as f:
      f.write('Other Book\nOther Sets\n\nhttp://example.org\n--\n'
              'goodreel otherjig\n')
    real_join = utils.ConcatenatePDFFiles
    joined = {}
    def join(files, target):
      if 'testbook' not in joined:
        joined['testbook'] = [self._Read(fn) for fn in files]
        joined['otherbook'] = utils.CBook('otherbook').GeneratePDF(force=True)
        self.assertEqual([self._Read(fn) for fn in files], joined['testbook'])
      real_join(files, target)
    self.fPatch.Set(utils, 'ConcatenatePDFFiles', join)
    target = utils.CBook('testbook').GeneratePDF(force=True)
    texts = self._PDFTexts(target)
    self.assertIn('Test Book', texts)
    self.assertNotIn('Other Book', texts)
    self.assertIn('Other Book', self._PDFTexts(joined['otherbook']))
    self.assertEqual(self._PageFiles(), [])

  def _PDFTexts(self, pdf):
    status, output = utils._RunGhostscript(['-sDEVICE=txtwrite', '-o', '-', pdf])
    self.assertEqual(status, 0, output)
    return output

  def test_failed_join_removes_the_pages(self):
    target = utils.CBook('testbook').GeneratePDF(generate=True)
    old = self._Read(target)
    self.fPatch.Set(utils, '_RunGhostscript', lambda args: (1, 'Error: no\n'))
    with self.assertRaises(utils.CBookError):
      utils.CBook('testbook').GeneratePDF(force=True)
    self.assertEqual(self._Read(target), old)
    self.assertEqual(self._PageFiles(), [])

  def test_leftover_pages_are_removed_by_the_next_build(self):
    import subprocess
    tuneset_dir = utils.CacheDir('tuneset')
    proc = subprocess.Popen(['true'])
    proc.wait()
    gone = 'page-%d-0a0a0a0a-1.pdf' % proc.pid
    live = 'page-%d-0b0b0b0b-1.pdf' % os.getpid()
    stale = 'page-%d-0c0c0c0c-1.pdf' % os.getpid()
    shared = 'goodreel-goodreel-goodreel.pdf'
    for fn in (gone, live, stale, shared):
      with open(os.path.join(tuneset_dir, fn), 'w') as f:
        f.write('page')
    when = time.time() - utils.kBookPageMaxAge - 60
    os.utime(os.path.join(tuneset_dir, stale), (when, when))
    # Tune files written aside (utils.CacheAsideName), abcm2ps's numbered
    # form among them
    tune_dir = utils.CacheDir('tune')
    tune_gone = ['goodreel-notes.%d-0d0d0d0d.tmp.eps' % proc.pid,
                 'goodreel-notes.%d-0e0e0e0e.tmp001.eps' % proc.pid]
    tune_live = 'goodreel-notes.%d-0f0f0f0f.tmp.png' % os.getpid()
    for fn in tune_gone + [tune_live]:
      with open(os.path.join(tune_dir, fn), 'w') as f:
        f.write('part')
    utils.CBook('testbook').GeneratePDF(force=True)
    # Only what a live build may still be writing is kept
    self.assertEqual(self._PageFiles(), [live])
    self.assertEqual([fn for fn in os.listdir(tune_dir) if '.tmp' in fn], [tune_live])
    # The hourly run removes them too, when no book needs remaking
    os.utime(os.path.join(tune_dir, tune_live), (when, when))
    self.fCrontask.regenerate_books(log=False)
    self.assertEqual([fn for fn in os.listdir(tune_dir) if '.tmp' in fn], [])


class CReportlabMarkupTests(CWebTestBase):
  """reportlab parses Paragraph text as markup and evaluates a color
  attribute as Python (CVE-2019-17626, CVE-2023-33733), so tune titles,
  book titles (headers) and contacts (footers) must reach it escaped."""

  kPayload = ('<span color="__import__(\'utils\').__dict__.__setitem__'
              '(\'_gMarkupEvaled\', 1) or \'red\'">x</span> & <b>y</b>')

  def setUp(self):
    CWebTestBase.setUp(self)
    utils.__dict__.pop('_gMarkupEvaled', None)
    self.fTitle = 'Evil Reel ' + self.kPayload
    self._Tune(name='evilreel', title=self.fTitle)
    with open(os.path.join(utils.kDatabaseDir, 'evilbook.book'), 'w') as f:
      f.write('Book %s\nSub\n\nContact %s\n--\nevilreel\n'
              % (self.kPayload, self.kPayload))
    # Record the plain text of every Paragraph made
    import reportlab.platypus
    self.fTexts = []
    texts = self.fTexts
    real = reportlab.platypus.Paragraph
    class CRecordingParagraph(real):
      def __init__(self, text, *args, **kw):
        real.__init__(self, text, *args, **kw)
        texts.append(self.getPlainText())
    self.fPatch.Set(reportlab.platypus, 'Paragraph', CRecordingParagraph)

  def tearDown(self):
    utils.__dict__.pop('_gMarkupEvaled', None)
    CWebTestBase.tearDown(self)

  def test_para_text(self):
    self.assertEqual(utils.ParaText('a <b> & c'), 'a &lt;b&gt; &amp; c')
    self.assertEqual(utils.ParaText('R\xe9el <i>'), 'R\xe9el &lt;i&gt;')

  def test_tune_set_card_renders_markup_literally(self):
    tuneset = utils.CTuneSet(['evilreel'], 'Header ' + self.kPayload,
                             'Footer ' + self.kPayload)
    fn = tuneset.MakeCardPDF(page_num=1, show_type=True)
    self.addCleanup(utils.RemoveBookPages, [fn])
    self.assertTrue(os.path.getsize(fn) > 0)
    self.assertFalse('_gMarkupEvaled' in utils.__dict__, 'reportlab evaluated the markup')
    self.assertIn(self.fTitle + ' - Reel - D Major', self.fTexts)
    self.assertIn('Header ' + self.kPayload, self.fTexts)
    self.assertIn('Footer ' + self.kPayload, self.fTexts)

  def test_book_index_renders_markup_literally(self):
    book = utils.CBook('evilbook')
    book.GeneratePDFIndex()
    self.assertFalse('_gMarkupEvaled' in utils.__dict__, 'reportlab evaluated the markup')
    self.assertIn(self.fTitle + ' - Reel - D Major - Page 1', self.fTexts)
    self.assertTrue(any(t.startswith('Book ' + self.kPayload) for t in self.fTexts),
                    self.fTexts)
    self.assertTrue(any(t.startswith('Contact ' + self.kPayload) for t in self.fTexts),
                    self.fTexts)


class CRebuildBooksTests(CWebTestBase):
  """The admin page's Rebuild All Books button runs the rebuild in its own
  process (a thread dies with the CGI process), and a lock file left by a
  rebuild cut off partway doesn't show a book as rebuilding for ever"""

  # A live process of another user: kill(1, 0) gives EPERM
  kOtherUsersPid = 1

  def setUp(self):
    CWebTestBase.setUp(self)
    saved_umask = os.umask(0o022)
    try:
      import crontask    # sets the process umask on import
    finally:
      os.umask(saved_umask)
    self.fCrontask = crontask
    self.fStarted = []
    self.fRealStart = crontask.start_rebuild_process
    self.fPatch.Set(crontask, 'start_rebuild_process',
                    lambda **kw: self.fStarted.append(kw) or '/x/rebuild-books.log')

  def _Lock(self, name, pid):
    with open(utils.BookLockFile(name), 'w') as f:
      f.write('lock-%d' % pid)

  def _DeadPid(self):
    import subprocess
    p = subprocess.Popen(['true'])
    p.wait()
    return p.pid

  def test_lock_pid(self):
    self.assertIsNone(utils.BookLockPid('all'))
    self._Lock('all', os.getpid())
    self.assertEqual(utils.BookLockPid('all'), os.getpid())
    self._Lock('all', self.kOtherUsersPid)
    self.assertEqual(utils.BookLockPid('all'), self.kOtherUsersPid)
    self._Lock('all', self._DeadPid())
    self.assertIsNone(utils.BookLockPid('all'))
    with open(utils.BookLockFile('all'), 'w') as f:
      f.write('garbage')
    self.assertIsNone(utils.BookLockPid('all'))

  def test_button_starts_forced_rebuild_process(self):
    self._LogIn('admin@example.com', 'admin')
    resp = self._Post(tunejam.kAdminRoute + '/rebuild-books')
    self.assertEqual(self.fStarted, [{'force': True}])
    self.assertIn('being regenerated in the background', resp.get_data(as_text=True))

  def test_button_while_rebuilding_starts_nothing(self):
    self._LogIn('admin@example.com', 'admin')
    self._Lock('flip', self.kOtherUsersPid)
    resp = self._Post(tunejam.kAdminRoute + '/rebuild-books')
    self.assertEqual(self.fStarted, [])
    self.assertIn('already being rebuilt', resp.get_data(as_text=True))

  def test_stale_lock_is_ignored(self):
    self._LogIn('admin@example.com', 'admin')
    # Books with no PDF show as building too (CPrintWaitsForBookTests)
    for name in ('all', 'all-by-section', 'all-by-time', 'flip', 'flip-by-time'):
      with open(utils.BookPDFFile(name), 'wb') as f:
        f.write(b'%PDF-1.4\n')
    self._Lock('flip', self._DeadPid())
    self.assertNotIn('rebuilding', self.fClient.get('/print').get_data(as_text=True))
    self._Post(tunejam.kAdminRoute + '/rebuild-books')
    self.assertEqual(self.fStarted, [{'force': True}])
    self._Lock('flip', self.kOtherUsersPid)
    self.assertIn('rebuilding', self.fClient.get('/print').get_data(as_text=True))

  def test_regenerate_skips_while_another_process_rebuilds(self):
    self._Lock('flip', self.kOtherUsersPid)
    made = []
    self.fPatch.Set(tunejam, 'generate_book_pdf', lambda *a, **kw: made.append(a))
    self.assertFalse(self.fCrontask.regenerate_books(force=True, log=False))
    self.assertEqual(made, [])
    self.assertEqual(utils.BookLockPid('flip'), self.kOtherUsersPid)

  def test_regenerate_removes_its_locks_on_error(self):
    def fail(*args, **kw):
      raise RuntimeError('boom')
    self.fPatch.Set(tunejam, 'generate_book_pdf', fail)
    self.assertRaises(RuntimeError, self.fCrontask.regenerate_books, force=True, log=False)
    self.assertEqual([fn for fn in os.listdir(utils.kCacheLoc) if fn.endswith('.lock')], [])

  def test_regenerate_creates_missing_cache_dir(self):
    # website/cache is git-ignored: a fresh checkout has none
    shutil.rmtree(utils.kCacheLoc)
    made = []
    self.fPatch.Set(tunejam, 'generate_book_pdf', lambda *a, **kw: made.append(a))
    self.assertTrue(self.fCrontask.regenerate_books(force=True, log=False))
    self.assertTrue(made)
    self.assertTrue(os.path.isdir(os.path.join(utils.kCacheLoc, 'book')))
    self.assertEqual([fn for fn in os.listdir(utils.kCacheLoc) if fn.endswith('.lock')], [])

  def test_rebuild_process_creates_missing_cache_dir(self):
    import subprocess
    shutil.rmtree(utils.kCacheLoc)
    log_file = os.path.join(utils.kCacheLoc, 'rebuild-books.log')
    self.fPatch.Set(self.fCrontask, 'kRebuildLog', log_file)
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: None)
    self.assertEqual(self.fRealStart(force=True), log_file)
    self.assertTrue(os.path.isfile(log_file))

  def test_rebuild_process_is_detached(self):
    import subprocess
    log_file = os.path.join(utils.kCacheLoc, 'rebuild-books.log')
    self.fPatch.Set(self.fCrontask, 'kRebuildLog', log_file)
    calls = []
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: calls.append((argv, kw)))
    self.assertEqual(self.fRealStart(force=True), log_file)
    (argv, kw), = calls
    self.assertEqual(argv[0], sys.executable)
    self.assertEqual(argv[1], os.path.join(_src_dir, 'website', 'crontask.py'))
    self.assertEqual(argv[2:], ['--books-only', '--quiet', '--force'])
    self.assertEqual(kw['stdout'].name, os.devnull)
    self.assertEqual(kw['stderr'].name, log_file)
    self.assertTrue(kw['close_fds'])
    self.assertIs(kw['preexec_fn'], os.setsid)


class CPrintWaitsForBookTests(CWebTestBase):
  """/print never builds a book inside a request: a book with no PDF gets
  a page that waits for a detached build (fBookBuilds records the starts),
  a book being rebuilt serves the PDF it has, and the listing shows the
  rebuilding spinner for both"""

  kOtherUsersPid = 1    # alive, another user's: kill(1, 0) gives EPERM

  def setUp(self):
    CWebTestBase.setUp(self)
    import crontask
    self.fCrontask = crontask
    self._Tune(name='goodreel', title='Good Reel')
    with open(os.path.join(utils.kDatabaseDir, 'xmas.book'), 'w') as f:
      f.write('Seasonal\nChristmas <Tunes>\n\nhttp://example.com\n--\ngoodreel\n')
    self.fMade = []
    self.fPatch.Set(tunejam, 'generate_book_pdf',
                    lambda book, **kw: self.fMade.append(book.name))

  def _Lock(self, name, pid):
    with open(utils.BookLockFile(name), 'w') as f:
      f.write('lock-%d' % pid)

  def _WritePDF(self, name, data=b'%PDF-1.4 cached\n'):
    with open(utils.BookPDFFile(name), 'wb') as f:
      f.write(data)

  def _AssertWaitPage(self, resp, title):
    text = resp.get_data(as_text=True)
    self.assertEqual(resp.status_code, 200)
    self.assertIn('%s is being built, please wait.' % title, text)
    self.assertIn('/image/rebuilding.gif', text)
    self.assertIn('http-equiv="refresh"', text)

  def test_missing_pdf_gives_wait_page_and_starts_one_build(self):
    resp = self.fClient.get('/print/book/xmas')
    self._AssertWaitPage(resp, 'Christmas &lt;Tunes&gt;')
    self.assertEqual(self.fBookBuilds, [['book/xmas']])
    self.assertEqual(self.fMade, [])

  def test_every_book_route_waits_instead_of_building(self):
    self._Event(name='xevt', title='Carols')
    event = utils.CEvent('xevt')
    event.ReadEvent()
    event.sets = ['goodreel']
    event.WriteEvent()
    for url in ('all', 'all-by-section', 'all-by-time', 'flip', 'flip-by-time',
                'book/xmas', 'event/xevt'):
      del self.fBookBuilds[:]
      resp = self.fClient.get('/print/' + url)
      self.assertIn('is being built, please wait.', resp.get_data(as_text=True), url)
      self.assertEqual(self.fBookBuilds, [[url]], url)
    self.assertEqual(self.fMade, [])

  def test_locked_book_never_gets_a_second_build(self):
    # Being rebuilt: the PDF it has, else the wait page, and no build
    self._Lock('xmas', self.kOtherUsersPid)
    self._AssertWaitPage(self.fClient.get('/print/book/xmas'), 'Christmas &lt;Tunes&gt;')
    self._WritePDF('xmas')
    resp = self.fClient.get('/print/book/xmas')
    self.assertEqual(resp.data, b'%PDF-1.4 cached\n')
    self.assertEqual(self.fBookBuilds, [])
    self.assertEqual(self.fMade, [])

  def test_ready_book_gives_pdf(self):
    self._WritePDF('xmas')
    resp = self.fClient.get('/print/book/xmas')
    self.assertEqual(resp.status_code, 200)
    self.assertEqual(resp.mimetype, 'application/pdf')
    self.assertEqual(resp.data, b'%PDF-1.4 cached\n')
    self.assertEqual(self.fBookBuilds, [])

  def test_stale_event_book_is_rebuilt_not_served(self):
    # Only /print builds event books, so a stale one waits for its build
    self._Event(name='xevt', title='Carols')
    self._WritePDF('event-xevt')
    old = time.time() - 100
    os.utime(utils.BookPDFFile('event-xevt'), (old, old))
    event = utils.CEvent('xevt')
    event.ReadEvent()
    event.sets = ['goodreel']
    event.WriteEvent()
    self._AssertWaitPage(self.fClient.get('/print/event/xevt'), 'Carols')
    self.assertEqual(self.fBookBuilds, [['event/xevt']])

  def test_failed_build_is_not_retried_at_once(self):
    with open(utils.BookFailedFile('xmas'), 'w') as f:
      f.write('boom\n')
    text = self.fClient.get('/print/book/xmas').get_data(as_text=True)
    self.assertIn('could not be built just now', text)
    self.assertNotIn('http-equiv="refresh"', text)
    self.assertEqual(self.fBookBuilds, [])
    old = time.time() - tunejam.kBookBuildRetrySeconds - 10
    os.utime(utils.BookFailedFile('xmas'), (old, old))
    self.fClient.get('/print/book/xmas')
    self.assertEqual(self.fBookBuilds, [['book/xmas']])

  def test_listing_shows_spinner_for_pending_and_missing_books(self):
    for name in ('all', 'all-by-section', 'all-by-time', 'flip', 'xmas'):
      self._WritePDF(name)
    # A running rebuild still has flip to do (its lock); flip-by-time has
    # no PDF; the others are ready
    self._Lock('flip', self.kOtherUsersPid)
    text = self.fClient.get('/print').get_data(as_text=True)
    self.assertIn('http-equiv="refresh"', text)
    self.assertEqual(text.count('rebuilding.gif'), 2)
    self.assertNotIn('href="/print/flip"', text)
    self.assertNotIn('href="/print/flip-by-time"', text)
    self.assertIn('href="/print/book/xmas"', text)
    self.assertIn('Christmas &lt;Tunes&gt;', text)
    self.assertEqual(self.fBookBuilds, [['flip-by-time']])
    # All ready: plain links, no refresh, nothing started
    os.unlink(utils.BookLockFile('flip'))
    self._WritePDF('flip-by-time')
    del self.fBookBuilds[:]
    text = self.fClient.get('/print').get_data(as_text=True)
    self.assertNotIn('rebuilding.gif', text)
    self.assertNotIn('http-equiv="refresh"', text)
    self.assertEqual(self.fBookBuilds, [])

  def test_take_book_lock(self):
    import subprocess
    take = self.fCrontask.take_book_lock
    self.assertTrue(take('xmas'))
    self.assertEqual(utils.BookLockPid('xmas'), os.getpid())
    self.assertTrue(take('xmas'))
    self._Lock('xmas', self.kOtherUsersPid)
    self.assertFalse(take('xmas'))
    p = subprocess.Popen(['true'])
    p.wait()
    self._Lock('xmas', p.pid)     # left by a dead process
    self.assertTrue(take('xmas'))
    self.assertEqual(utils.BookLockPid('xmas'), os.getpid())
    self.assertEqual([fn for fn in os.listdir(utils.kCacheLoc) if fn.endswith('.tmp')], [])

  def test_build_books_builds_what_it_locks(self):
    self._Lock('flip', self.kOtherUsersPid)
    self.fCrontask.build_books(['book/xmas', 'flip'])
    self.assertEqual(self.fMade, ['xmas'])
    self.assertIsNone(utils.BookLockPid('xmas'))
    self.assertEqual(utils.BookLockPid('flip'), self.kOtherUsersPid)

  def test_build_books_failure_is_recorded(self):
    from io import StringIO
    err = StringIO()
    self.fPatch.Set(sys, 'stderr', err)
    def fail(book, **kw):
      raise utils.CBookError('gs failed')
    self.fPatch.Set(tunejam, 'generate_book_pdf', fail)
    self.fCrontask.build_books(['book/xmas', 'book/nosuch'])
    self.assertIn('could not build book xmas: gs failed', err.getvalue())
    self.assertIn('No book at book/nosuch', err.getvalue())
    with open(utils.BookFailedFile('xmas')) as f:
      self.assertEqual(f.read(), 'gs failed\n')
    self.assertIsNone(utils.BookLockPid('xmas'))
    # A build that works clears it
    self.fPatch.Set(tunejam, 'generate_book_pdf', lambda book, **kw: None)
    self.fCrontask.build_books(['book/xmas'])
    self.assertFalse(os.path.exists(utils.BookFailedFile('xmas')))

  def test_build_process_is_detached(self):
    import subprocess
    log_file = os.path.join(utils.kCacheLoc, 'book-builds.log')
    self.fPatch.Set(self.fCrontask, 'kBookBuildLog', log_file)
    calls = []
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: calls.append((argv, kw)))
    self.fRealStartBookBuild(['book/xmas', 'flip'])
    (argv, kw), = calls
    self.assertEqual(argv, [sys.executable, os.path.join(_src_dir, 'website', 'crontask.py'),
                            '--build-books', '--', 'book/xmas', 'flip'])
    self.assertEqual(kw['stdout'].name, os.devnull)
    self.assertEqual(kw['stderr'].name, log_file)
    self.assertEqual(kw['stderr'].mode, 'a')
    self.assertIs(kw['preexec_fn'], os.setsid)


class CSheetBookWaitsTests(CWebTestBase):
  """/sheet/all and /sheet/print/<a&b...> serve their cached PDF, wait for
  a detached build of a missing one instead of building in the request,
  and the hourly cron remakes them when stale"""

  def setUp(self):
    CWebTestBase.setUp(self)
    import crontask
    self.fCrontask = crontask
    self.fSheetDir = os.path.join(self.fTmp, 'tunes')
    os.mkdir(self.fSheetDir)
    self.fPatch.Set(utils, 'kSheetMusicDir', self.fSheetDir)
    for name, title in (('sheeta', 'Sheet A Reel'), ('sheetb', 'Sheet B Reel')):
      self._Tune(name=name, title=title)
      self._WriteSheet(name, title)
    self._Tune(name='nosheet', title='No Sheet Reel')

  def _WriteSheet(self, name, title):
    with open(os.path.join(self.fSheetDir, name + '.abc'), 'w') as f:
      f.write('X:1\nT:%s\nL:1/8\nM:4/4\nK:D\n|ABcd efga|\n' % title)

  def _Made(self):
    made = []
    self.fPatch.Set(tunejam, 'generate_book_pdf',
                    lambda book, **kw: made.append(book.name))
    return made

  def test_missing_pdf_waits_and_starts_one_build(self):
    made = self._Made()
    for path, url in (('/sheet/all', 'sheet/all'),
                      ('/sheet/print/sheeta', 'sheet/print/sheeta'),
                      ('/sheet/print/sheeta&sheetb', 'sheet/print/sheeta&sheetb')):
      del self.fBookBuilds[:]
      text = self.fClient.get(path).get_data(as_text=True)
      self.assertIn('is being built, please wait.', text, path)
      self.assertIn('http-equiv="refresh"', text, path)
      self.assertEqual(self.fBookBuilds, [[url]], path)
    self.assertIn('Sheet Music for Locally Written Tunes is being built',
                  self.fClient.get('/sheet/all').get_data(as_text=True))
    self.assertEqual(made, [])

  def test_cached_pdf_is_served_even_when_stale(self):
    # The request never checks or builds: the hourly cron remakes it
    made = self._Made()
    with open(utils.BookPDFFile('sheet-all'), 'wb') as f:
      f.write(b'%PDF-1.4 sheet all\n')
    resp = self.fClient.get('/sheet/all')
    self.assertEqual(resp.mimetype, 'application/pdf')
    self.assertEqual(resp.data, b'%PDF-1.4 sheet all\n')
    self.assertEqual(self.fBookBuilds, [])
    self.assertEqual(made, [])

  def test_each_book_has_its_own_cache_file(self):
    # A list of tunes once cached as sheet-all, replacing /sheet/all's
    names = [tunejam.book_for_url(url).name for url in
             ('sheet/all', 'sheet/print/sheeta', 'sheet/print/sheeta&sheetb')]
    self.assertEqual(names, ['sheet-all', 'sheet-sheeta', 'sheet-sheeta&sheetb'])
    book = tunejam.book_for_url('sheet/all')
    self.assertEqual(book.AllTunes(), ['sheeta', 'sheetb'])
    for url in ('sheet/print/nosheet', 'sheet/print/sheeta&', 'sheet/print/',
                'sheet/print/' + '&'.join(['sheeta'] * 40)):
      self.assertIsNone(tunejam.book_for_url(url), url)

  def test_cron_remakes_stale_sheet_books(self):
    # Built for real, as the detached build does
    self.fCrontask.build_books(['sheet/all', 'sheet/print/sheeta'])
    for name in ('sheet-all', 'sheet-sheeta'):
      with open(utils.BookPDFFile(name), 'rb') as f:
        self.assertTrue(f.read().startswith(b'%PDF'), name)
    # A list of tunes no one asked for isn't built; one whose tunes lost
    # their sheet music is left alone
    with open(utils.BookPDFFile('sheet-nosheet'), 'wb') as f:
      f.write(b'%PDF-1.4 old\n')
    made = self._Made()
    self.fCrontask.regenerate_books(log=False)
    self.assertNotIn('sheet-all', made)
    self.assertNotIn('sheet-sheeta', made)
    self.assertFalse([name for name in made if name.startswith('sheet-')])
    # An edited .abc, or a tune gaining sheet music, makes them stale
    del made[:]
    later = time.time() + 10
    os.utime(os.path.join(self.fSheetDir, 'sheeta.abc'), (later, later))
    self.fCrontask.regenerate_books(log=False)
    self.assertIn('sheet-all', made)
    self.assertIn('sheet-sheeta', made)
    os.utime(os.path.join(self.fSheetDir, 'sheeta.abc'))
    for name in ('sheet-all', 'sheet-sheeta'):
      os.utime(utils.BookPDFFile(name), (later + 10, later + 10))
    del made[:]
    self._WriteSheet('nosheet', 'No Sheet Reel')
    os.utime(os.path.join(self.fSheetDir, 'nosheet.abc'), (later, later))
    self.fCrontask.regenerate_books(log=False)
    self.assertIn('sheet-all', made)    # its tune list changed
    self.assertIn('sheet-nosheet', made)
    self.assertNotIn('sheet-sheeta', made)

  def test_cron_is_quiet(self):
    from io import StringIO
    out, err = StringIO(), StringIO()
    self.fPatch.Set(sys, 'stdout', out)
    self.fPatch.Set(sys, 'stderr', err)
    self._Made()
    self.fCrontask.regenerate_books(log=False)
    self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))


@unittest.skipIf(os.geteuid() == 0, 'root can read every file')
class CCacheOfOtherUserTests(CWebTestBase):
  """A web request writes apache:apache 660 cache files, which maint (the
  hourly cron, a rebuild run over ssh) can't read or write until the next
  fixperms.py.  Such a file (mode 000 here) is rebuilt or replaced, never
  fatal: on 2026-12-14 one .pdf.tunes stopped Rebuild All Books, and the
  books after it were never rebuilt."""

  def setUp(self):
    CWebTestBase.setUp(self)
    import crontask
    self.fCrontask = crontask
    self._Tune(name='goodreel', title='Good Reel')
    self._Tune(name='otherjig', title='Other Jig', klass='jig', meter='6/8',
               raw_notes='|"D"ABc def|\n')
    with open(os.path.join(utils.kDatabaseDir, 'testbook.book'), 'w') as f:
      f.write('Test Book\nTest Sets\n\nhttp://example.com\n--\n'
              'goodreel otherjig\n')
    self.fErr = io.StringIO()
    self.fPatch.Set(sys, 'stderr', self.fErr)

  def _Foreign(self, fn, data=None):
    """Make fn a file this process can't read or write"""
    if data is not None:
      with open(fn, 'w') as f:
        f.write(data)
    os.chmod(fn, 0)

  def _Regenerate(self, **kw):
    return self.fCrontask.regenerate_books(log=False, **kw)

  def _Readable(self, fn):
    return os.access(fn, os.R_OK | os.W_OK)

  def test_rebuild_goes_on_past_unreadable_tune_list(self):
    self.assertTrue(self._Regenerate(force=True))
    book_dir = os.path.join(utils.kCacheLoc, 'book')
    names = ('all', 'all-by-section', 'all-by-time', 'flip', 'flip-by-time', 'testbook')
    # The first book the rebuild does, so every other one would be skipped
    self._Foreign(os.path.join(book_dir, 'all.pdf.tunes'))
    before = dict((n, os.stat(os.path.join(book_dir, n + '.pdf')).st_ino) for n in names)
    self.assertTrue(self._Regenerate(force=True))
    self.assertEqual(self.fErr.getvalue(), '')
    for name in names:
      pdf = os.path.join(book_dir, name + '.pdf')
      self.assertNotEqual(os.stat(pdf).st_ino, before[name], name)    # remade
      self.assertTrue(self._Readable(pdf + '.tunes'), name)
    self.assertEqual([fn for fn in os.listdir(utils.kCacheLoc) if fn.endswith('.lock')], [])

  def test_unreadable_book_files_are_stale_and_kept(self):
    book = utils.CBook('testbook')
    target = book.GeneratePDF(generate=True)
    self.assertTrue(book._GetCacheFile('.pdf')[1])
    self._Foreign(target + '.tunes')
    self.assertFalse(book._GetCacheFile('.pdf')[1])
    # Kept: renamed over when the book is remade, servable until then
    self.assertTrue(os.path.exists(target + '.tunes'))
    self._Foreign(target)
    self.assertFalse(book._GetCacheFile('.pdf')[1])
    self.assertTrue(os.path.exists(target))
    book.GeneratePDF(generate=True)
    self.assertTrue(self._Readable(target))
    self.assertTrue(utils.CBook('testbook')._GetCacheFile('.pdf')[1])

  def test_unwritable_page_files_are_replaced(self):
    # Tune renderings, set pages and index pages are written in place
    book = utils.CBook('testbook')
    target = book.GeneratePDF(generate=True)
    foreign = []
    for sub in ('tune', 'tuneset', 'book'):
      for fn in os.listdir(os.path.join(utils.kCacheLoc, sub)):
        path = os.path.join(utils.kCacheLoc, sub, fn)
        if not path.startswith(target):
          self._Foreign(path)
          foreign.append(path)
    self.assertTrue(any('-index-' in fn for fn in foreign), foreign)
    self.assertTrue(any('/tune/' in fn for fn in foreign), foreign)
    book.GeneratePDF(generate=True, force=True)
    self.assertEqual(self.fErr.getvalue(), '')
    for path in foreign:
      self.assertTrue(not os.path.exists(path) or self._Readable(path), path)

  def test_rebuild_reports_os_error_and_goes_on(self):
    made = []
    def generate(book, **kw):
      if book.name == 'all':
        raise PermissionError(13, 'Permission denied', '/x/all.pdf')
      made.append(book.name)
    self.fPatch.Set(tunejam, 'generate_book_pdf', generate)
    self.assertTrue(self._Regenerate(force=True))
    self.assertEqual(self.fErr.getvalue(),
                     "Could not regenerate book all: [Errno 13] Permission denied: '/x/all.pdf'\n")
    self.assertEqual(made, ['all-by-section', 'all-by-time', 'flip', 'flip-by-time', 'testbook'])
    self.assertEqual([fn for fn in os.listdir(utils.kCacheLoc) if fn.endswith('.lock')], [])

  def test_unreadable_lock_counts_as_held(self):
    # apache's live build, as maint sees it: never taken over
    self._Foreign(utils.BookLockFile('flip'), 'lock-%d' % os.getpid())
    self.assertEqual(utils.BookLockPid('flip'), utils.kUnreadableLockPid)
    self.assertFalse(self.fCrontask.take_book_lock('flip'))
    self.assertTrue(self.fCrontask.books_being_rebuilt())
    self.assertFalse(self._Regenerate(force=True))
    self.assertTrue(os.path.exists(utils.BookLockFile('flip')))

  def test_logs_of_other_user_are_replaced(self):
    import subprocess
    rebuild_log = os.path.join(utils.kCacheLoc, 'rebuild-books.log')
    build_log = os.path.join(utils.kCacheLoc, 'book-builds.log')
    self.fPatch.Set(self.fCrontask, 'kRebuildLog', rebuild_log)
    self.fPatch.Set(self.fCrontask, 'kBookBuildLog', build_log)
    self.fPatch.Set(subprocess, 'Popen', lambda argv, **kw: None)
    for fn in (rebuild_log, build_log):
      self._Foreign(fn, 'old\n')
    self.fCrontask.start_rebuild_process(force=True)
    self.fRealStartBookBuild(['flip'])
    for fn in (rebuild_log, build_log):
      self.assertTrue(self._Readable(fn), fn)

  def test_failed_marker_of_other_user_is_replaced(self):
    self._Foreign(utils.BookFailedFile('testbook'), 'old\n')
    def fail(book, **kw):
      raise utils.CBookError('gs failed')
    self.fPatch.Set(tunejam, 'generate_book_pdf', fail)
    self.fCrontask.build_books(['book/testbook'])
    with open(utils.BookFailedFile('testbook')) as f:
      self.assertEqual(f.read(), 'gs failed\n')
    self._Foreign(utils.BookFailedFile('testbook'))
    self.fPatch.Set(tunejam, 'generate_book_pdf', lambda book, **kw: None)
    self.fCrontask.build_books(['book/testbook'])
    self.assertFalse(os.path.exists(utils.BookFailedFile('testbook')))


class CRedirectTests(CWebTestBase):

  def test_safe_local_path(self):
    for good in ('/events', '/tune/x?return=%2Fevents', '/'):
      self.assertEqual(tunejam.SafeLocalPath(good), good)
    for bad in ('//evil.com', '/\\evil.com', 'http://evil.com', 'evil.com',
                '/\tevil', '/x\ny', '', None, 'javascript:alert(1)'):
      self.assertEqual(tunejam.SafeLocalPath(bad, '/d'), '/d', repr(bad))

  def test_logout_target_stays_on_site(self):
    # '/' + '\evil.com' is '/\evil.com', which browsers read as //evil.com
    resp = self.fClient.get('/logout/%5Cevil.com')
    self.assertEqual(resp.status_code, 303)
    location = resp.headers['Location']
    self.assertNotIn('evil.com', location)
    self.assertTrue(location.endswith('/'), location)
    resp = self.fClient.get('/logout/events')
    self.assertTrue(resp.headers['Location'].endswith('/events'))

  def test_tune_save_return_stays_on_site(self):
    self._Tune()
    self._LogIn()
    resp = self._Post('/tune/sectest/save?return=//evil.com/x', data={'title': 'Test Reel'})
    self.assertEqual(resp.status_code, 303)
    self.assertTrue(resp.headers['Location'].endswith('/tune/sectest'), resp.headers['Location'])
    resp = self._Post('/tune/sectest/save?return=/events', data={'title': 'Test Reel'})
    self.assertTrue(resp.headers['Location'].endswith('/events'))

  def test_login_link_target_stays_on_site(self):
    # A token made before the fix may still carry an outside target
    token = tunejam.GenerateToken('user@example.com', '//evil.com', 'regular')
    resp = self.fClient.get('/auth/%s' % token)
    self.assertEqual(resp.status_code, 303)
    self.assertTrue(resp.headers['Location'].endswith('/events'), resp.headers['Location'])


class CGhostscriptTests(unittest.TestCase):

  def test_every_gs_call_is_safer(self):
    # gs runs only through _RunGhostscript, whose arguments start with
    # -dSAFER, and nothing runs through a shell
    import re
    sources = {}
    for name in ('utils.py', 'website/tunejam.py', 'website/crontask.py', 'sheetbook.py',
                 'sessbook.py'):
      with open(os.path.join(os.path.dirname(os.path.abspath(utils.__file__)), name)) as f:
        sources[name] = f.read()
    self.assertEqual(utils.kGhostscriptArgs[:2], ['gs', '-dSAFER'])
    # (tunejam.py's dev-server startup still uses os.system for ps and kill)
    self.assertNotIn('os.system(', sources['utils.py'])
    for name, source in sources.items():
      self.assertNotIn('shell=True', source, name)
      # An argument list starting with gs: only kGhostscriptArgs
      self.assertEqual(len(re.findall(r'\[\s*[\'"]gs[\'"]', source)),
                       1 if name == 'utils.py' else 0, name)
      self.assertNotIn('gs -', source, name)

  def setUp(self):
    self.fTmp = tempfile.mkdtemp(prefix='tunejam-gs-')
    utils._gReportedSubjects.clear()

  def tearDown(self):
    shutil.rmtree(self.fTmp)
    utils._gReportedSubjects.clear()

  def _Concatenate(self, files, target, status=0):
    """ConcatenatePDFFiles with a stand-in gs that writes its output file
    (unless status says it failed); returns the argument lists it ran"""
    seen = []
    def fake_run(argv):
      seen.append(argv)
      out = [a[len('-sOutputFile='):] for a in argv if a.startswith('-sOutputFile=')][0]
      if status == 0:
        with open(out, 'w') as f:
          f.write('%PDF-joined')
      return status, 'Error: /ioerror in --showpage--\nGPL Ghostscript: Unrecoverable error\n'
    saved = utils._RunTool
    utils._RunTool = fake_run
    try:
      utils.ConcatenatePDFFiles(files, target)
    finally:
      utils._RunTool = saved
    return seen

  def test_run_tool_captures_output(self):
    status, output = utils._RunTool(['sh', '-c', 'echo out; echo err >&2; exit 3'])
    self.assertEqual(status, 3)
    self.assertEqual(output, 'out\nerr\n')
    status, output = utils._RunTool([os.path.join(self.fTmp, 'no-such-tool')])
    self.assertEqual(status, -1)
    self.assertIn('could not run', output)

  def test_run_tool_stops_a_hung_tool(self):
    # The sleep is the shell's child: killing only the shell would leave it
    # holding the output pipe open for the whole 30 seconds
    start = time.time()
    status, output = utils._RunTool(['sh', '-c', 'echo started; sleep 30; echo late'],
                                    timeout=1)
    self.assertLess(time.time() - start, 10)
    self.assertEqual(status, utils.kToolTimedOut)
    self.assertEqual(output, 'Error: sh ran over 1 seconds and was stopped\nstarted\n')

  def _HangingTool(self, name, output_arg):
    """A stand-in tool that writes a partial output file (the argument
    after output_arg, or the one starting with it) and then hangs"""
    fn = os.path.join(self.fTmp, name)
    with open(fn, 'w') as f:
      f.write('#!/bin/sh\n'
              'out=\n'
              'while [ $# -gt 0 ]; do\n'
              '  case "$1" in\n'
              '    %(arg)s) out="$2"; shift ;;\n'
              '    %(arg)s*) out="${1#%(arg)s}" ;;\n'
              '  esac\n'
              '  shift\n'
              'done\n'
              'echo partial > "$out"\n'
              'echo "%(name)s: working"\n'
              'sleep 30\n' % {'arg': output_arg, 'name': name})
    os.chmod(fn, 0o700)
    return fn

  def test_hung_abcm2ps_is_reported_and_leaves_no_file(self):
    # From cron the report is the hour's mail: one line, and no partial
    # EPS cached as if it were the tune's music
    tool = self._HangingTool('slow-abcm2ps', '-O')
    target = os.path.join(self.fTmp, 'notes.eps')
    saved = utils.kExecutable, utils.kToolTimeoutSeconds
    utils.kExecutable, utils.kToolTimeoutSeconds = tool, 1
    try:
      err = self._CaptureStderr(lambda: self.assertIsNone(
        utils.ABCToPostscript('X:1\nK:G\nGAB|\n', eps=True, target=target,
                              subject='tune slow')))
    finally:
      utils.kExecutable, utils.kToolTimeoutSeconds = saved
    self.assertEqual(err, 'tune slow: abcm2ps failed: Error: slow-abcm2ps ran over 1 '
                          'seconds and was stopped\n')
    self.assertFalse(os.path.exists(target))
    # Nor the partial file it wrote aside (utils.CacheAsideName)
    self.assertEqual([fn for fn in os.listdir(self.fTmp) if fn.startswith('notes')], [])

  def test_hung_gs_fails_the_book_and_keeps_old_target(self):
    # So the build ends, crontask reports it and the book's lock goes
    tool = self._HangingTool('slow-gs', '-sOutputFile=')
    files = [self._Make('a.pdf')]
    target = self._Make('book.pdf', 'old book')
    saved = list(utils.kGhostscriptArgs), utils.kToolTimeoutSeconds
    utils.kGhostscriptArgs[0], utils.kToolTimeoutSeconds = tool, 1
    try:
      with self.assertRaises(utils.CBookError) as cm:
        utils.ConcatenatePDFFiles(files, target)
    finally:
      utils.kGhostscriptArgs[:], utils.kToolTimeoutSeconds = saved
    self.assertIn('Error: slow-gs ran over 1 seconds and was stopped', str(cm.exception))
    with open(target) as f:
      self.assertEqual(f.read(), 'old book')
    self.assertEqual(sorted(os.listdir(self.fTmp)), ['a.pdf', 'book.pdf', 'slow-gs'])

  def test_tool_failures_reported_once_per_subject(self):
    err = self._CaptureStderr(lambda: [
      utils.ReportToolFailure('tune x', 'gs', 'GPL Ghostscript 9\nError: /undefined in y0\n'
                              'Operand stack:\nGPL Ghostscript 9.54.0: Unrecoverable error, exit code 1\n'),
      utils.ReportToolFailure('tune x', 'gs', 'again'),
      utils.ReportToolFailure('tune y', 'abcm2ps', 'abcm2ps-8.11.0\nFile y.abc\n'),
    ])
    self.assertEqual(err, 'tune x: gs failed: Error: /undefined in y0\n'
                          'tune y: abcm2ps failed: File y.abc\n')

  def _CaptureStderr(self, fn):
    import io
    saved = sys.stderr
    sys.stderr = io.StringIO()
    try:
      fn()
      return sys.stderr.getvalue()
    finally:
      sys.stderr = saved

  def _Make(self, name, text='%PDF-page'):
    fn = os.path.join(self.fTmp, name)
    with open(fn, 'w') as f:
      f.write(text)
    return fn

  def test_concatenate_passes_file_names_as_is(self):
    # No shell: each name is one argument, whatever characters it has
    files = [self._Make('a b.pdf'), self._Make("x'; touch y; '.pdf")]
    target = os.path.join(self.fTmp, 'out & z.pdf')
    seen = self._Concatenate(files, target)
    self.assertEqual(len(seen), 1)
    argv = seen[0]
    self.assertEqual(argv[:len(utils.kGhostscriptArgs)], utils.kGhostscriptArgs)
    self.assertEqual(argv[-2:], files)
    self.assertIn('-sOutputFile=%s.%d.tmp' % (target, os.getpid()), argv)
    with open(target) as f:
      self.assertEqual(f.read(), '%PDF-joined')
    self.assertFalse(os.path.exists(os.path.join(self.fTmp, 'y')))

  def test_concatenate_refuses_no_files(self):
    # gs with no input makes a blank page, once cached as every book
    target = os.path.join(self.fTmp, 'book.pdf')
    self.assertRaises(utils.CBookError, self._Concatenate, [], target)
    self.assertFalse(os.path.exists(target))

  def test_concatenate_failure_keeps_old_target(self):
    files = [self._Make('a.pdf')]
    target = self._Make('book.pdf', 'old book')
    self.assertRaises(utils.CBookError, self._Concatenate, files, target, status=1)
    with open(target) as f:
      self.assertEqual(f.read(), 'old book')
    self.assertEqual(os.listdir(self.fTmp).count('book.pdf.%d.tmp' % os.getpid()), 0)
    self.assertRaises(utils.CBookError, self._Concatenate,
                      files + [os.path.join(self.fTmp, 'missing.pdf')], target)

  def test_metadata_only_book_makes_no_pdf(self):
    import flipbook
    saved = utils.kCacheLoc
    utils.kCacheLoc = self.fTmp
    try:
      book = flipbook.CFlipBook(metadata_only=True)
      self.assertRaises(utils.CBookError, book.GeneratePDF, generate=True)
    finally:
      utils.kCacheLoc = saved
    self.assertFalse(os.path.exists(os.path.join(self.fTmp, 'book', 'flip.pdf')))


class CEPSBoxTests(unittest.TestCase):
  """The installed abcm2ps makes an EPS the staff width plus 10px (1/96in)
  each side wide, as 8.11 did: books scale the melody PNG to fit its box,
  and the sheet page shows the sheet PNG at full width, so a page-wide EPS
  (8.14 without utils._EPSPageArgs) would shrink the music."""

  kABC = 'X:1\nT:t\nM:6/8\nL:1/8\nK:G\nGEE BEE|GEE BAG|\n'

  def setUp(self):
    self.fTmp = tempfile.mkdtemp(prefix='tunejam-eps-')
    utils._gReportedSubjects.clear()

  def tearDown(self):
    shutil.rmtree(self.fTmp)
    utils._gReportedSubjects.clear()

  def _BoxWidth(self, width):
    target = os.path.join(self.fTmp, 'notes.eps')
    kwargs = {} if width is None else {'width': width}
    self.assertEqual(utils.ABCToPostscript(self.kABC, eps=True, target=target, **kwargs), target)
    with open(target) as f:
      for line in f:
        if line.startswith('%%BoundingBox:'):
          return int(line.split()[3])
    self.fail('no BoundingBox in the EPS')

  def test_melody_eps_box(self):
    # (3.75in * 96 + 20px) * 72/96
    self.assertEqual(self._BoxWidth(None), 285)

  def test_sheet_eps_box(self):
    self.assertEqual(self._BoxWidth('7in'), 519)

  def test_page_args(self):
    self.assertEqual(utils._EPSPageArgs('3.75in'),
                     ['--pagewidth', '3.958333in', '-m', '0.104167in'])


class CRateLimitAndCGITests(CWebTestBase):

  def test_check_action_rate_per_user_and_global(self):
    self.fPatch.Set(tunejam, 'kActionRateLimits',
                    {'t': {'user': (2, 3600), 'global': (3, 3600)}})
    self.assertTrue(tunejam.CheckActionRate('t', 'a@example.com'))
    self.assertTrue(tunejam.CheckActionRate('t', 'A@example.com'))
    self.assertFalse(tunejam.CheckActionRate('t', 'a@example.com'))
    self.assertTrue(tunejam.CheckActionRate('t', 'b@example.com'))
    self.assertFalse(tunejam.CheckActionRate('t', 'c@example.com'))

  def test_publish_request_mails_admins_once(self):
    self._Event(private=1)
    self._LogIn()
    self.fPatch.Set(tunejam, 'IsTrustedPublisher', lambda email: False)
    self.fPatch.Set(tunejam, 'CreatePublishRequest', lambda sid, email: None)
    pending = []
    self.fPatch.Set(tunejam, 'HasPendingPublishRequest', lambda sid: bool(pending))
    sent = []
    self.fPatch.Set(tunejam, '_SendPublishRequestNotification', lambda *a: sent.append(a) or pending.append(1))
    for i in range(4):
      self._Post('/event/evt/settings', data={'action': 'toggle_private'})
    self.assertEqual(len(sent), 1)

  def test_cgi_has_no_cgitb(self):
    path = os.path.join(_src_dir, 'website', 'tunejam.cgi')
    with open(path) as f:
      source = f.read()
    self.assertNotIn('import cgitb', source)
    self.assertNotIn('cgitb.enable', source)


class CPython3DataFormatTests(CWebTestBase):
  """Data files written under Python 3 are byte for byte what Python 2.7
  wrote, so the tag py2-final can be rolled back to: floats as Python 2's
  str() gave them, line endings kept, UTF-8 text."""

  def test_float_text_matches_python2_str(self):
    # What Python 2.7's str() gives for each
    for value, py2 in ((1734000000.123456, '1734000000.12'), (5.0, '5.0'), (0.0, '0.0'),
                       (-3.0, '-3.0'), (12.5, '12.5'), (1e-05, '1e-05'), (1e+20, '1e+20'),
                       (123456789012345.0, '1.23456789012e+14'), (7, '7')):
      self.assertEqual(utils.FloatText(value), py2, repr(value))

  def test_event_times_written_as_python2_did(self):
    event = self._Event('evt')
    event.sets = ['a&b']
    event.stats['a&b'] = [1734000000.123456]
    event.last_active = 1734000001.987654
    event.WriteEvent()
    with open(os.path.join(utils.kEventsLoc, 'evt.evt'), 'rb') as f:
      data = f.read()
    self.assertIn(b'\nlast_active:1734000001.99\n', data)
    self.assertTrue(data.endswith(b'\na&b\n  1734000000.12'), data)

  def test_token_time_written_as_python2_did(self):
    token = tunejam.GenerateToken('user@example.com', '/events', 'regular')
    with open(os.path.join(tunejam.kTokenDir, token + '.token'), 'rb') as f:
      lines = f.read().split(b'\n')
    self.assertRegex(lines[2].decode('ascii'), r'^\d{10}\.\d{1,2}$')

  def test_open_text_keeps_crlf_and_reads_utf8(self):
    path = os.path.join(self.fTmp, 'x.spec')
    with open(path, 'wb') as f:
      f.write(b'T:Caf\xc3\xa9\r\nC:reel\r\n')
    with utils.OpenText(path) as f:
      lines = f.readlines()
    self.assertEqual(lines, ['T:Caf\xe9\r\n', 'C:reel\r\n'])
    with utils.OpenText(path, 'w') as f:
      f.writelines(lines)
    with open(path, 'rb') as f:
      self.assertEqual(f.read(), b'T:Caf\xc3\xa9\r\nC:reel\r\n')

  def test_open_text_reads_a_stray_byte_as_replacement(self):
    path = os.path.join(self.fTmp, 'bad.spec')
    with open(path, 'wb') as f:
      f.write(b'T:Caf\xe9\n')
    with utils.OpenText(path) as f:
      self.assertEqual(f.read(), 'T:Caf�\n')

  def test_spec_with_crlf_rewritten_unchanged(self):
    self._Tune('crlf', title='Caf\xe9 Reel')
    spec = os.path.join(utils.kDatabaseDir, 'crlf.spec')
    with open(spec, 'rb') as f:
      data = f.read()
    with open(spec, 'wb') as f:
      f.write(data.replace(b'\n', b'\r\n'))
    with open(spec, 'rb') as f:
      before = f.read()
    tune = utils.CTune('crlf')
    tune.ReadDatabase()
    tune.WriteChords('| D | A |\n')
    with open(spec, 'rb') as f:
      after = f.read()
    # Everything before the chords is kept as it was, \r\n and UTF-8
    head = before[:before.index(b'--\r\n', before.index(b'--\r\n') + 1) + 4]
    self.assertTrue(after.startswith(head), (head, after))
    self.assertIn('T:Caf\xe9 Reel\r\n'.encode('utf-8'), after)
    self.assertTrue(after.endswith(b'| D | A |\n'), after)

  def test_write_file_atomic_takes_str_and_bytes(self):
    path = os.path.join(self.fTmp, 'w.txt')
    utils.WriteFileAtomic(path, 'Caf\xe9\n')
    with open(path, 'rb') as f:
      self.assertEqual(f.read(), b'Caf\xc3\xa9\n')
    utils.WriteFileAtomic(path, b'\x00\xff')
    with open(path, 'rb') as f:
      self.assertEqual(f.read(), b'\x00\xff')


class CNumColumnsTests(unittest.TestCase):
  """GetNumColumns: the most common number of bars in a part sets the
  chord chart's columns; ties prefer four bars a line"""

  def _Parts(self, *counts):
    return [['G'] * n for n in counts]

  def test_most_common_count(self):
    self.assertEqual(tunejam.GetNumColumns(self._Parts(8, 8, 7)), 4)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(10, 10, 8)), 5)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(6, 6, 8)), 3)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(7, 7, 8)), 7)

  def test_repeat_marks_not_counted(self):
    self.assertEqual(tunejam.GetNumColumns([['|:'] + ['G'] * 10 + [':|']]), 5)

  def test_ties_prefer_four_bars_a_line(self):
    # st_patricks_day: parts of 14, 8 and 5 bars
    self.assertEqual(tunejam.GetNumColumns(self._Parts(14, 8, 5)), 4)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(7, 8)), 4)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(8, 7)), 4)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(6, 10)), 5)
    self.assertEqual(tunejam.GetNumColumns(self._Parts(6, 7)), 3)

  def test_integer_columns(self):
    for counts in ((6,), (14,), (7,), (3, 3)):
      self.assertIsInstance(tunejam.GetNumColumns(self._Parts(*counts)), int, counts)

  def test_no_parts(self):
    self.assertEqual(tunejam.GetNumColumns([]), 5)


class CSetBuilderSectionTests(CWebTestBase):
  """A tune of several types is listed once in the set builder, under the
  first of its types in kSections order, whatever order the files are
  read in"""

  def test_multi_type_tune_listed_under_first_section(self):
    self._Tune('boat', title='Boat Song', klass='air,jig')
    self._Tune('reel1', title='Plain Reel')
    body = self.fClient.get('/sets/').get_data(as_text=True)
    self.assertEqual(body.count('id="tune_boat"'), 1)
    self.assertIn('class="ui-state-default jig" id="tune_boat"', body)


class CDataFileModeTests(unittest.TestCase):
  """Data files are for maint and group apache only, never other users;
  apache can't write the code; and fixperms, which runs as root, never
  follows a link apache could plant.  Runs fixperms on a temporary tree,
  as the current user with the user's own group standing in for apache."""

  def setUp(self):
    import fixperms
    self.fFix = fixperms
    self.fPatch = CPatcher()
    self.fTmp = os.path.realpath(tempfile.mkdtemp(prefix='tunejam-perms-'))
    src = os.path.join(self.fTmp, 'src')
    data = os.path.join(self.fTmp, 'data')
    website = os.path.join(src, 'website')
    os.makedirs(website)
    os.mkdir(data, 0o777)
    self.fPatch.Set(fixperms, 'SRC_DIR', src)
    self.fPatch.Set(fixperms, 'DATA_DIR', data)
    self.fPatch.Set(fixperms, 'WEBSITE_DIR', website)
    self.fPatch.Set(fixperms, 'SRC_DATA_DIRS', ['website/cache',
                                                'website/cache/book'])
    self.fPatch.Set(fixperms, 'DATA_DATA_DIRS', ['events', 'events/archive',
                                                 'config'])
    self.fPatch.Set(fixperms, 'PRIVATE_FILES', [
      os.path.join(data, 'config', 'secret_key'),
      os.path.join(data, 'ai_config.json')])
    self.fPatch.Set(fixperms, '_GroupId', os.getgid)
    self.fOutside = os.path.join(self.fTmp, 'outside')
    os.mkdir(self.fOutside)
    self.fTarget = self._Write(os.path.join(self.fOutside, 'shadow'), 0o604)

  def tearDown(self):
    self.fPatch.RestoreAll()
    shutil.rmtree(self.fTmp)

  def _Write(self, path, mode):
    with open(path, 'w') as f:
      f.write('x')
    os.chmod(path, mode)
    return path

  def _Mode(self, path):
    return stat.S_IMODE(os.lstat(path).st_mode)

  def _Quiet(self, func, *args):
    """Call func without the problems it reports reaching stderr."""
    saved = sys.stderr
    sys.stderr = open(os.devnull, 'w')
    try:
      return func(*args)
    finally:
      sys.stderr.close()
      sys.stderr = saved

  def _Run(self, dry_run=False):
    fixer = self.fFix.CFixer(dry_run=dry_run, quiet=True)
    self._Quiet(fixer.Run)
    return fixer

  def test_fixperms_gives_others_no_access(self):
    data = self.fFix.DATA_DIR
    self._Run()     # creates the directories
    profile = self._Write(os.path.join(data, 'events', 'e.evt'), 0o664)
    secret = self._Write(os.path.join(data, 'config', 'secret_key'), 0o666)
    ai = self._Write(os.path.join(data, 'ai_config.json'), 0o666)
    other = self._Write(os.path.join(data, '.gitignore'), 0o644)
    os.chmod(os.path.join(data, 'events'), 0o775)
    self._Run()
    for rel in ('events', 'events/archive', 'config'):
      self.assertEqual(self._Mode(os.path.join(data, rel)) & 0o777, 0o770, rel)
    self.assertEqual(self._Mode(data), 0o750)
    self.assertEqual(self._Mode(profile), 0o660)
    self.assertEqual(self._Mode(secret), 0o640)
    self.assertEqual(self._Mode(ai), 0o640)
    self.assertEqual(self._Mode(other), 0o644)   # data/ top level left alone
    cache = os.path.join(self.fFix.SRC_DIR, 'website', 'cache', 'book')
    self.assertEqual(self._Mode(cache) & 0o777, 0o770)

  def test_fixperms_dry_run_changes_nothing(self):
    data = self.fFix.DATA_DIR
    fixer = self._Run(dry_run=True)
    self.assertIn('mkdir %s' % os.path.join(data, 'events'), fixer.fChanges)
    self.assertFalse(os.path.exists(os.path.join(data, 'events')))
    self.assertEqual(self._Mode(data), 0o777 & ~self._Umask())

  def _Umask(self):
    mask = os.umask(0)
    os.umask(mask)
    return mask

  def test_fixperms_never_follows_links(self):
    data = self.fFix.DATA_DIR
    self._Run()
    # A file link and a hard link in a data dir, and a data dir that is a
    # link to a directory apache shouldn't reach
    os.symlink(self.fTarget, os.path.join(data, 'config', 'secret_key'))
    os.symlink(self.fTarget, os.path.join(data, 'config', 'x.profile'))
    hard = os.path.join(data, 'events', 'hard.evt')
    os.link(self.fTarget, hard)
    os.rmdir(os.path.join(data, 'events', 'archive'))
    os.symlink(self.fOutside, os.path.join(data, 'events', 'archive'))
    outside_mode = self._Mode(self.fOutside)
    fixer = self._Run()
    self.assertEqual(self._Mode(self.fTarget), 0o604)
    self.assertEqual(self._Mode(self.fOutside), outside_mode)
    problems = '\n'.join(fixer.fProblems)
    self.assertIn('symlink %s' % os.path.join(data, 'config', 'x.profile'),
                  problems)
    self.assertIn('hard.evt: it has 2 hard links', problems)
    self.assertIn('%s: a symlink' % os.path.join(data, 'events', 'archive'),
                  problems)

  def test_fixperms_keeps_apache_out_of_the_code(self):
    src = self.fFix.SRC_DIR
    website = self.fFix.WEBSITE_DIR
    os.chmod(website, 0o2775)
    py = self._Write(os.path.join(website, 'tunejam.py'), 0o664)
    pyc = self._Write(os.path.join(website, 'tunejam.pyc'), 0o640)
    sub = os.path.join(website, 'archive')
    os.mkdir(sub)
    os.chmod(sub, 0o2775)
    os.symlink(self.fTarget, os.path.join(website, 'link.py'))
    self._Run()
    self.assertEqual(self._Mode(website), 0o755)
    self.assertEqual(self._Mode(py), 0o644)
    self.assertEqual(self._Mode(pyc), 0o644)       # loadable by the CGI
    self.assertEqual(self._Mode(sub) & 0o777, 0o755)
    self.assertEqual(self._Mode(self.fTarget), 0o604)
    self.assertEqual(self._Mode(os.path.join(website, 'cache')) & 0o777, 0o770)

    # Compiled Python someone else owns is removed, in src/ and website/
    problems = []
    for path in (pyc, self._Write(os.path.join(src, 'utils.pyc'), 0o644)):
      fixer = self.fFix.CFixer(quiet=True)
      self._Quiet(fixer.FixCodeDir, os.path.dirname(path), os.getuid() + 4321)
      self.assertFalse(os.path.exists(path), path)
      problems.extend(fixer.fProblems)
    self.assertTrue(os.path.exists(py))
    self.assertIn('%s is owned by' % py, '\n'.join(problems))

  def _Pycache(self, parent):
    """A __pycache__ in parent, writable by all, holding a compiled file,
    another file and a link to a file outside.  Returns their paths."""
    cache = os.path.join(parent, '__pycache__')
    os.mkdir(cache)
    os.chmod(cache, 0o777)
    pyc = self._Write(os.path.join(cache, 'utils.cpython-311.pyc'), 0o600)
    other = self._Write(os.path.join(cache, 'utils.cpython-311.pyc.123'),
                        0o666)
    link = os.path.join(cache, 'link.cpython-311.pyc')
    os.symlink(self.fTarget, link)
    return cache, pyc, other, link

  def test_fixperms_makes_own_pycache_loadable_not_writable(self):
    for parent in (self.fFix.SRC_DIR, self.fFix.WEBSITE_DIR):
      cache, pyc, other, link = self._Pycache(parent)
      fixer = self._Run()
      self.assertEqual(self._Mode(cache), 0o755, parent)
      self.assertEqual(self._Mode(pyc), 0o644, parent)
      self.assertEqual(self._Mode(other), 0o644, parent)
      self.assertTrue(os.path.islink(link))      # ours: reported, not followed
      self.assertIn('%s: not a regular file' % link,
                    '\n'.join(fixer.fProblems))
      self.assertEqual(self._Mode(self.fTarget), 0o604)

  def test_fixperms_removes_pycache_others_own(self):
    other_uid = os.getuid() + 4321
    for parent in (self.fFix.SRC_DIR, self.fFix.WEBSITE_DIR):
      cache, pyc, other, link = self._Pycache(parent)
      fixer = self.fFix.CFixer(dry_run=True, quiet=True)
      self._Quiet(fixer.FixCodeDir, parent, other_uid)
      self.assertIn('rm -r %s (owner %s)'
                    % (cache, self.fFix._UserName(os.getuid())), fixer.fChanges)
      self.assertTrue(os.path.exists(pyc))         # a dry run removes nothing
      fixer = self.fFix.CFixer(quiet=True)
      self._Quiet(fixer.FixCodeDir, parent, other_uid)
      self.assertFalse(os.path.lexists(cache), parent)
      self.assertEqual([p for p in fixer.fProblems if '__pycache__' in p], [])
      self.assertTrue(os.path.exists(self.fTarget))
      self.assertEqual(self._Mode(self.fTarget), 0o604)

  def test_fixperms_removes_others_files_from_own_pycache(self):
    cache, pyc, other, link = self._Pycache(self.fFix.WEBSITE_DIR)
    os.mkdir(os.path.join(cache, 'sub'))
    fixer = self.fFix.CFixer(quiet=True)
    for name in sorted(os.listdir(cache)):
      kept = self._Quiet(fixer._FixPycacheEntry, cache, cache, name,
                         os.getuid() + 4321, True)
      self.assertEqual(kept, name == 'sub', name)
    self.assertEqual(os.listdir(cache), ['sub'])
    self.assertIn('rm %s' % link, '\n'.join(fixer.fChanges))
    self.assertEqual(self._Mode(self.fTarget), 0o604)

  def test_cron_runs_site_code_as_maint(self):
    with open(os.path.join(_src_dir, 'website', 'crontask.py')) as f:
      source = f.read()
    self.assertNotIn('fixperms', source.split("if __name__ == '__main__':")[1])

  def test_writers_use_umask_007(self):
    for name in ('tunejam.cgi', 'crontask.py'):
      with open(os.path.join(_src_dir, 'website', name)) as f:
        self.assertIn('os.umask(0o007)', f.read(), name)


if __name__ == '__main__':
  unittest.main()
