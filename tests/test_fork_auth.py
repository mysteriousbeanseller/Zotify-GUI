"""Exercise the actual installed fork's parser/boot/auth adapter without network."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import runtime

SCRIPT = r'''
import hashlib,io,json,os,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import zotify_worker as worker
from zotify.config import LoginHandler,Session
from librespot.oauth import OAuth
root=Path.home()
scenario=sys.argv[2]
upstream=root/'Library/Application Support/Zotify'
upstream.mkdir(parents=True)
config=upstream/'config.json'
creds=root/'private-creds.json'
config.write_text(json.dumps({'ROOT_PATH':str(root/'Music'), 'DEBUG':'True', 'SAVE_CREDENTIALS':'True',
 'CREDENTIALS_LOCATION':str(creds), 'RETRY_ATTEMPTS':'1' if scenario=='transient-connection' else '0', 'RETRY_DELAY':'0', 'CUSTOM_KEEP':'untouched'}))
stored_type=next(t for t in LoginHandler.CRED_TYPES if t != OAuth.OAUTH_PKCE_TOKEN)
fixture={'username':'fixture-user','credentials':'Zml4dHVyZS1zZWNyZXQ=', 'type':stored_type}
if scenario != 'new-login': creds.write_text(json.dumps(fixture))
before_config=config.read_bytes()
before_creds=creds.read_bytes() if creds.exists() else None
class FakeSession:
    closed=False
    def is_valid(self): return scenario != 'invalid-session'
    def username(self): return 'fixture-user'
    def credentials(self): return fixture
    def get_user_attribute(self,*a): return 'premium'
    def close(self): self.closed=True
session=FakeSession()
attempts=[0]
def create(*args,**kwargs):
    attempts[0]+=1
    if scenario=='transient-connection' and attempts[0]==1: raise ConnectionRefusedError('fixture endpoint refused')
    if scenario=='login-error': raise RuntimeError('access_token=fixture-secret-never-log')
    return session
def flow(self):
    self.get_auth_url()  # Real fork PKCE URL generation and our actual UI callback.
    return object()
output=io.StringIO()
worker._WRITE=output
mode='login' if scenario in ('new-login','login-error') else 'auth_check'
with patch.object(Session.Builder,'create',create),patch.object(OAuth,'flow',flow), \
 patch('requests.get',side_effect=AssertionError('Network forbidden in test')), \
 patch('requests.post',side_effect=AssertionError('Network forbidden in test')):
    code=worker.run(mode,{})
events=[json.loads(line[9:]) for line in output.getvalue().splitlines()]
auth=[e for e in events if e['event']=='auth']
assert config.read_bytes()==before_config, 'Existing configuration was rewritten'
assert 'fixture-secret-never-log' not in output.getvalue()
assert 'Zml4dHVyZS1zZWNyZXQ=' not in output.getvalue()
assert not list((root/'Music').glob('*.log')), 'Upstream debug log was created'
if scenario in ('invalid-session','login-error'):
    assert code != 0 and not any(e.get('verified') for e in auth), events
    assert creds.read_bytes()==before_creds, 'Failed auth overwrote credentials'
else:
    assert code == 0 and auth[-1]['verified'] and auth[-1]['username']=='fixture-user', events
    assert session.closed
    if scenario=='transient-connection': assert attempts[0]==2
    if mode=='auth_check': assert creds.read_bytes()==before_creds, 'Session check rewrote credentials'
    else:
        assert creds.stat().st_mode & 0o777 == 0o600
        assert any(e['event']=='authorization' for e in events)
print(json.dumps({'scenario':scenario,'code':code,'verified':any(e.get('verified') for e in auth),'configuration_preserved':True,'secrets_not_logged':True}))
'''


class RealForkAuthTests(unittest.TestCase):
    def scenario(self, name):
        python = runtime.VENV / 'bin/python'
        if not python.is_file(): self.skipTest('Installed fork test runtime not available')
        with tempfile.TemporaryDirectory() as home:
            env = os.environ.copy(); env['HOME'] = home; env['PYTHONDONTWRITEBYTECODE']='1'
            result = subprocess.run([str(python), '-c', SCRIPT, str(Path(__file__).resolve().parent.parent), name],
                                    env=env, cwd=home, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def test_real_fork_retries_transient_saved_session_connection_without_browser(self):
        self.assertTrue(self.scenario('transient-connection')['verified'])

    def test_actual_fork_album_normalization_keeps_type_and_parses_album(self):
        python = runtime.VENV / 'bin/python'
        if not python.is_file(): self.skipTest('Installed fork runtime unavailable')
        code = r"""import sys
sys.path.insert(0,sys.argv[1])
from zotify.config import Config,CONFIG_VALUES
from zotify.const import DEFAULT
Config.Values={k:v[DEFAULT] for k,v in CONFIG_VALUES.items()}
from zotify_worker import install_metadata_compatibility
install_metadata_compatibility()
from zotify import api,metadata
response={'name':'Fixture album','type':'SINGLE','gid':b'0123456789abcdef'}
metadata.regularize_libre_md(api.Album,response,'album:'+'A'*22)
assert response['type']=='album' and response['album_type']=='single'
query=api.Query('fixture')
objects=query.parse_relatives([response],api.Album)
assert objects[0] is not None and objects[0].name=='Fixture album'
print('Actual fork album metadata normalization and parser regression passed')
"""
        with tempfile.TemporaryDirectory() as home:
            env=os.environ.copy(); env['HOME']=home
            result=subprocess.run([str(python),'-c',code,str(Path(__file__).resolve().parent.parent)], env=env,cwd=home,capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_real_fork_saved_session_verification_without_browser_or_rewrite(self):
        self.assertTrue(self.scenario('saved-session')['verified'])

    def test_real_fork_invalid_session_never_connects_or_overwrites(self):
        self.assertFalse(self.scenario('invalid-session')['verified'])

    def test_real_fork_pkce_callback_and_secure_credentials_write(self):
        self.assertTrue(self.scenario('new-login')['verified'])

    def test_real_fork_auth_exception_contains_no_secret_and_preserves_credentials(self):
        self.assertFalse(self.scenario('login-error')['verified'])


if __name__ == '__main__': unittest.main()
