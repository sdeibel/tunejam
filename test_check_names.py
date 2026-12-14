#!/usr/bin/env python
"""Tests for website/check_names.py, the deploy-time check for data file
names that fail utils.IsSafeName."""

import os
import shutil
import sys
import tempfile
import unittest
from StringIO import StringIO

_src_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _src_dir)
sys.path.insert(0, os.path.join(_src_dir, 'website'))

import check_names


class CCheckNamesTest(unittest.TestCase):

  def setUp(self):
    self.data_dir = tempfile.mkdtemp(prefix='check_names_test')

  def tearDown(self):
    shutil.rmtree(self.data_dir)

  def _Touch(self, *parts):
    path = os.path.join(self.data_dir, *parts)
    if not os.path.isdir(os.path.dirname(path)):
      os.makedirs(os.path.dirname(path))
    open(path, 'w').close()

  def _Run(self):
    out = StringIO()
    old_stdout = sys.stdout
    sys.stdout = out
    try:
      status = check_names.main(['check_names.py', self.data_dir])
    finally:
      sys.stdout = old_stdout
    return status, out.getvalue()

  def testAllSafeIsSilent(self):
    self._Touch('db', 'queens_jig.spec')
    self._Touch('db', 'archive', 'old-tune2.spec')
    self._Touch('tunes', 'bachelor_duck.abc')
    self._Touch('recordings', 'queens_jig.mp3')
    self._Touch('recordings', 'queens_jig.m4a')
    self._Touch('events', 'cwt.evt')
    self._Touch('events', 'archive', 'i2.evt')
    # Files that aren't named tune/event files are not checked
    self._Touch('events', '_order.json')
    self._Touch('events', 'archive', 't.ses')
    self._Touch('db', '.hidden file.spec')
    self._Touch('db', 'notes~')
    self.assertEqual(check_names.FindUnsafeNames(self.data_dir), [])
    self.assertEqual(self._Run(), (0, ''))

  def testUnsafeNamesListed(self):
    self._Touch('db', 'ok.spec')
    self._Touch('db', 'bad name.spec')
    self._Touch('db', 'archive', "o'neill.spec")
    self._Touch('tunes', 'x.y.abc')
    self._Touch('recordings', 'caf\xc3\xa9.mp3')
    self._Touch('events', 'c&wt.evt')
    self._Touch('events', 'archive', 'a+b.evt')
    expected = sorted([
      os.path.join('db', 'bad name.spec'),
      os.path.join('db', 'archive', "o'neill.spec"),
      os.path.join('tunes', 'x.y.abc'),
      os.path.join('recordings', 'caf\xc3\xa9.mp3'),
      os.path.join('events', 'c&wt.evt'),
      os.path.join('events', 'archive', 'a+b.evt'),
    ])
    self.assertEqual(check_names.FindUnsafeNames(self.data_dir), expected)
    status, out = self._Run()
    self.assertEqual(status, 0)
    lines = out.splitlines()
    self.assertEqual(len(lines), 1 + len(expected))
    self.assertIn('6 data file(s)', lines[0])
    self.assertIn("'events/c&wt.evt'", out)

  def testDirectoriesAreNotFiles(self):
    os.makedirs(os.path.join(self.data_dir, 'db', 'bad dir.spec'))
    self.assertEqual(check_names.FindUnsafeNames(self.data_dir), [])

  def testLongListIsCut(self):
    for i in range(check_names.kMaxListed + 5):
      self._Touch('events', 'bad %d.evt' % i)
    status, out = self._Run()
    self.assertEqual(status, 0)
    lines = out.splitlines()
    self.assertEqual(len(lines), 1 + check_names.kMaxListed + 1)
    self.assertEqual(lines[-1], '  ... and 5 more')

  def testMissingDataDirIsSilent(self):
    shutil.rmtree(self.data_dir)
    os.mkdir(self.data_dir)
    self.assertEqual(self._Run(), (0, ''))

  def testUnreadableDirReportsAndSucceeds(self):
    def _Fail(data_dir):
      raise OSError(13, 'Permission denied')
    old = check_names.FindUnsafeNames
    check_names.FindUnsafeNames = _Fail
    try:
      status, out = self._Run()
    finally:
      check_names.FindUnsafeNames = old
    self.assertEqual(status, 0)
    self.assertIn('could not check data file names', out)


if __name__ == '__main__':
  unittest.main()
