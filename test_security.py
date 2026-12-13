#!/usr/bin/env python
#coding:utf-8
"""Security tests: the session secret key, line-break injection into the
line-based data files, and the /check-url link checker.

No real mail is sent (_SendEmail is stubbed), no network is used (curl is
replaced by a fake Popen and only IP-literal URLs reach it), and every data
file written goes to a temporary directory."""

import os
import sys
import shutil
import stat
import tempfile
import unittest

_src_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _src_dir)
sys.path.insert(0, os.path.join(_src_dir, 'website'))

import utils
import tunejam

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
    for name in ('tokens', 'profiles', 'events', 'db'):
      os.mkdir(os.path.join(self.fTmp, name))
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

  def _TokenFiles(self):
    return os.listdir(tunejam.kTokenDir)

  def _LogIn(self, email='user@example.com', level='regular'):
    import time
    with self.fClient.session_transaction() as sess:
      sess['email'] = email
      sess['permission_level'] = level
      sess['login_time'] = time.time()


class CLineBreakSanitizerTests(unittest.TestCase):

  def test_plain_values_pass(self):
    for value in ('Tuesday Jam', u'Caf\xe9 night', u'\xc5se'.encode('utf-8'),
                  u'…'.encode('utf-8'), '', None, 3):
      self.assertFalse(utils.HasLineBreak(value), repr(value))
      self.assertEqual(utils.CheckSingleLine(value, 'x'), value)

  def test_line_breaks_refused(self):
    for value in ('a\nb', 'a\rb', 'a\r\nb', 'a\x0bb', 'a\x0cb', 'a\x1eb',
                  u'a\x85b', u'a b', u'a b',
                  u'a b'.encode('utf-8'), u'a\nb'):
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

  def test_auth_send_refuses_injected_target(self):
    resp = self.fClient.post('/auth/send', data={
      'email': 'user@example.com', 'target': self.kForgedTarget})
    self.assertIn('"ok": false', resp.data)
    self.assertEqual(self._TokenFiles(), [])
    self.assertEqual(self.fMail, [])

  def test_auth_send_refuses_injected_email(self):
    resp = self.fClient.post('/auth/send', data={
      'email': 'user@example.com\r\nadmin', 'target': '/events'})
    self.assertIn('"ok": false', resp.data)
    self.assertEqual(self._TokenFiles(), [])
    self.assertEqual(self.fMail, [])

  def test_auth_send_plain_request_sends_stubbed_mail(self):
    resp = self.fClient.post('/auth/send', data={
      'email': 'user@example.com', 'target': '/events'})
    self.assertIn('"ok": true', resp.data)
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
    resp = self.fClient.post('/ajax/profile/display-name', data=json.dumps(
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
    resp = self.fClient.post('/ajax/profile/display-name', data=json.dumps(
      {'display_name': u'Jos\xe9'}), content_type='application/json')
    self.assertTrue(json.loads(resp.data)['ok'])
    self.assertEqual(tunejam.GetDisplayName('user@example.com'), 'Jos\xc3\xa9')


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

  def test_event_rename_route_refuses_injection(self):
    event = utils.CEvent('evt')
    event.title = 'Jam'
    event.owner = 'user@example.com'
    event.WriteEvent()
    self._LogIn('user@example.com')
    resp = self.fClient.post('/event/evt/rename', data={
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
        return owner.fOutputs.pop(0), ''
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
    iface = tunejam.app.session_interface
    serializer = iface.get_signing_serializer(CFakeApp())
    cookie = serializer.dumps({'email': 'admin@example.com',
                               'permission_level': 'admin',
                               'login_time': time.time()})
    name = tunejam.app.session_cookie_name
    with tunejam.app.test_request_context(
        '/', headers={'Cookie': '%s=%s' % (name, cookie)}):
      sess = iface.open_session(tunejam.app, tunejam.request)
      return dict(sess)

  def test_cookie_signed_with_old_key_rejected(self):
    self.assertEqual(self._SessionFromCookie(kOldHardcodedKey), {})

  def test_cookie_signed_with_current_key_accepted(self):
    sess = self._SessionFromCookie(tunejam.app.secret_key)
    self.assertEqual(sess.get('permission_level'), 'admin')


if __name__ == '__main__':
  unittest.main()
