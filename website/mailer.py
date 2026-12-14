"""The site's mail: sent from this process with smtplib, or, when a web
request mustn't wait for the SMTP server, by this file run as a detached
helper on a job file.

No password ever goes on a command line, where any local user could read
it with ps: the helper gets only two paths, the job file (the message,
written 0660 and removed as soon as the helper has read it) and
email.conf, and reads the password from email.conf itself.  The helper
imports only the standard library, so it starts quickly and needs none
of the site's code.

  mailer.py JOB_FILE EMAIL_CONF

writes JOB_FILE's status beside it (<job>.status, {"status": "sent"} or
{"status": "error", "error": ...}), which /ajax/email-status reads."""

import json
import os
import smtplib
import ssl
import subprocess
import sys
from email.header import Header
from email.mime.text import MIMEText

kJobSuffix = '.job'
kStatusSuffix = '.status'


def ReadConfig(path):
  """Read email.conf: a dict of its key=value lines (none if missing)."""
  config = {}
  if not os.path.exists(path):
    return config
  # UTF-8, as utils.OpenText reads it (this file mustn't import utils)
  with open(path, encoding='utf-8', errors='replace', newline='') as f:
    for line in f:
      line = line.strip()
      if '=' in line and not line.startswith('#'):
        key, val = line.split('=', 1)
        config[key.strip()] = val.strip()
  return config


def FromAddress(config):
  return config.get('from_address', config['username'])


def BuildMessage(from_addr, to_email, subject, body):
  """The message as text: a UTF-8 plain-text body and subject."""
  msg = MIMEText(body, 'plain', 'utf-8')
  msg['Subject'] = Header(subject, 'utf-8')
  msg['From'] = from_addr
  msg['To'] = to_email
  return msg.as_string()


def SendAll(config, recipients, subject, body):
  """Send one message per recipient over a single SMTP connection
  (STARTTLS, certificate checked).  Raises on any failure."""
  if not config.get('host'):
    raise Exception('Email not configured')
  from_addr = FromAddress(config)
  server = smtplib.SMTP(config['host'], int(config.get('port', 587)), timeout=60)
  try:
    server.starttls(context=ssl.create_default_context())
    server.login(config['username'], config['password'])
    for to_email in recipients:
      server.sendmail(from_addr, [to_email], BuildMessage(from_addr, to_email, subject, body))
  finally:
    try:
      server.quit()
    except (smtplib.SMTPException, OSError):
      # Already disconnected, after the error being raised
      server.close()


def _WriteNew(path, text):
  """Write text to a new file readable only by its owner and group (the
  data files' 0660), whatever the umask."""
  fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)
  os.fchmod(fd, 0o660)
  with os.fdopen(fd, 'w', encoding='utf-8') as f:
    f.write(text)


def StatusPath(jobs_dir, job_id):
  return os.path.join(jobs_dir, job_id + kStatusSuffix)


def WriteStatus(path, status, error=None):
  """Write the status file whole (through a temp file renamed over it),
  so /ajax/email-status never reads a half-written one."""
  data = {'status': status}
  if error is not None:
    data['error'] = error
  tmp_path = '%s.%d.tmp' % (path, os.getpid())
  _WriteNew(tmp_path, json.dumps(data))
  os.replace(tmp_path, path)


def StartJob(jobs_dir, job_id, recipients, subject, body, conf_path):
  """Write the job (status "sending") and start the detached helper that
  sends it, returning at once: the helper outlives a CGI request.  Its
  stdin and stdout are closed and its stderr discarded, so Apache
  doesn't wait on it; failures go to the status file."""
  WriteStatus(StatusPath(jobs_dir, job_id), 'sending')
  job_path = os.path.join(jobs_dir, job_id + kJobSuffix)
  _WriteNew(job_path, json.dumps({'recipients': list(recipients),
                                  'subject': subject, 'body': body}))
  # The .py, not the .pyc that __file__ may name
  script = os.path.splitext(os.path.abspath(__file__))[0] + '.py'
  devnull = open(os.devnull, 'r+')
  try:
    subprocess.Popen([sys.executable, '-I', script, job_path, conf_path],
                     stdin=devnull, stdout=devnull, stderr=devnull,
                     close_fds=True, preexec_fn=os.setsid)
  except Exception:
    os.remove(job_path)
    os.remove(StatusPath(jobs_dir, job_id))
    raise
  finally:
    devnull.close()


def RunJob(job_path, conf_path):
  """Send the job in job_path and write its status file."""
  if not job_path.endswith(kJobSuffix):
    raise ValueError('not a job file: %r' % job_path)
  status_path = job_path[:-len(kJobSuffix)] + kStatusSuffix
  try:
    with open(job_path, encoding='utf-8') as f:
      job = json.load(f)
    # The message may hold a login link: keep it no longer than needed
    os.remove(job_path)
    SendAll(ReadConfig(conf_path), job['recipients'], job['subject'], job['body'])
  except Exception as e:
    WriteStatus(status_path, 'error', str(e))
  else:
    WriteStatus(status_path, 'sent')


if __name__ == '__main__':
  # As tunejam.cgi: new files are the group's, never other users'
  os.umask(0o007)
  if len(sys.argv) != 3:
    sys.stderr.write('usage: mailer.py JOB_FILE EMAIL_CONF\n')
    sys.exit(2)
  RunJob(sys.argv[1], sys.argv[2])
