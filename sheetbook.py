# Generate a book containg full sheet music

import time
from setsheets import *
import utils

class CSheetBook(utils.CBook):

  def __init__(self, tunes, title='', subtitle='', all_tunes=False):
    """The sheet music of tunes: with all_tunes, the book of every local
    tune /sheet/all serves, else the one /sheet/print/<a&b...> serves.
    Each is cached under its own name (sheet-all, sheet-<a&b...>)."""

    if all_tunes:
      self.title = title
      self.subtitle = subtitle
      self.contact = 'http://music.cambridgeny.net/sheet/all'
      self.name = 'sheet-all'
      self.url = 'sheet/all'
      page_title = title
    elif len(tunes) == 1:
      tune = utils.CTune(tunes[0])
      tune.ReadDatabase()
      self.title = tune.title
      if tune.author:
        self.subtitle = tune.author
      else:
        self.subtitle = ''
      page_title = ''
    else:
      self.title = title
      self.subtitle = subtitle
      page_title = title
    if not all_tunes:
      # A list of tunes once shared sheet-all with /sheet/all, each
      # replacing the other's PDF
      link_name = '&'.join(tunes)
      self.contact = 'http://music.cambridgeny.net/sheet/print/%s' % link_name
      self.name = 'sheet-%s' % link_name
      self.url = 'sheet/print/%s' % link_name

    self.type_in_header = False
    self.date = time.strftime("%d %B %Y", time.localtime())

    self.pages = []
    for name in tunes:
      tune = utils.CTune(name)
      tune.ReadDatabase()
      title = [tune.title, self.date]
      title = [t.strip() for t in title]
      title = '%s - %s' % tuple(title)
      if len(tunes) == 1:
        page_ref = 'http://music.cambridgeny.net/sheet/print/%s' % name
      else:
        page_ref = self.contact
      page = utils.CSheetPage(name, page_title, page_ref, len(tunes) >1)
      self.pages.append(page)

  def GeneratePDF(self, type_in_header=False, include_index=None, generate=False,
                  force=False):
    """As CBook.GeneratePDF, with an index unless the book has one tune,
    as /sheet/all and /sheet/print have always made it"""
    if include_index is None:
      include_index = len(self.pages) > 1
    return utils.CBook.GeneratePDF(self, type_in_header, include_index,
                                   generate=generate, force=force)
