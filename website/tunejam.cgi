#!/home/maint/music/py3/bin/python3

# To use this script, Apache needs to be configured with the following:

#<VirtualHost *:80>
#  ServerName music.cambridgeny.net
#  DocumentRoot /home/maint/music/src/html
#  ErrorLog logs/music-error.log
#  CustomLog logs/music-access.log combined
#
#  RewriteEngine On
#  RewriteLog logs/music-rewrite.log
#  RewriteLogLevel 0
#  RewriteRule ^/$ /cgi-bin/tunejam.cgi/ [PT]
#  RewriteRule ^/(.+)/?$ /cgi-bin/tunejam.cgi/$1 [PT]
#
#  ScriptAlias /cgi-bin/ /home/maint/music/src/website/
#
#</VirtualHost>

import sys, os

# Suppress setuptools UserWarning about .python-eggs on every CGI invocation
os.environ['PYTHON_EGG_CACHE'] = '/tmp/.python-eggs'

# Data files the site creates (profiles, tokens, events, config, logs) are
# for apache's group only, never other local users: see website/fixperms.py,
# which keeps them that way.  Before importing utils, which makes dirs.
os.umask(0o007)

fp = os.path.abspath(__file__)
src_dir = os.path.dirname(os.path.dirname(fp))
sys.path.append(src_dir)
import utils
utils.kCGI = True

# No cgitb: it would show tracebacks, source lines and local values to
# whoever made the request.  Errors go to stderr, which is the Apache
# error log, and the client gets a bare 500.
from wsgiref.handlers import CGIHandler
import traceback

def _Fail(what):
  sys.stderr.write('tunejam.cgi: %s\n%s\n' % (what, traceback.format_exc()))
  # As bytes, on the binary stream CGIHandler writes the response to
  sys.stdout.buffer.write(b'Status: 500 Internal Server Error\r\n'
                          b'Content-Type: text/plain\r\n\r\n'
                          b'Internal server error\n')
  sys.stdout.buffer.flush()

try:
  import tunejam
  app = tunejam.app
except Exception:
  _Fail('importing tunejam failed')
  sys.exit(0)

class ScriptNameStripper(object):
  def __init__(self, app):
    self.app = app
  def __call__(self, environ, start_response):
    environ['SCRIPT_NAME'] = ''
    return self.app(environ, start_response)

app = ScriptNameStripper(app)

try:
  CGIHandler().run(app)
except Exception:
  # CGIHandler already answers 500 for errors inside the app; this only
  # catches the handler failing, when the response may be half written.
  sys.stderr.write('tunejam.cgi: CGIHandler().run() failed\n%s\n'
                   % traceback.format_exc()) 