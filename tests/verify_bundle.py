#!/usr/bin/env python3
"""Exercise a relocated bundle with an isolated HOME and minimal PATH."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from build_native import bundle_environment


def config_hashes():
    roots = [Path.home() / 'Library/Application Support/Zotify Desktop', Path.home() / 'Library/Application Support/Zotify', Path.home() / '.config/zotify', Path.home() / '.zotify']
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for root in roots if root.exists() for p in root.rglob('*.json')
            if 'venv' not in p.parts}


def verify(app):
    before = config_hashes()
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    with tempfile.TemporaryDirectory(prefix='zotify-standalone-') as directory:
        temporary = Path(directory)
        relocated = temporary / 'Relocated Music App.app'
        shutil.copytree(app, relocated, symlinks=True)
        resources = relocated / 'Contents/Resources'
        engine = resources / 'soulseek/slskd'
        if engine.exists():
            version = subprocess.check_output([str(engine), '--version'], text=True, timeout=15).strip()
            assert version.startswith('0.26.2'), version
        python = resources / 'python/bin/python3'
        env = bundle_environment(resources)
        env['HOME'] = str(temporary / 'Clean Home')
        Path(env['HOME']).mkdir()
        script = '''import json,sys,ssl,zotify.config,librespot.core,tkinter
from zotify.config import Zotify,LogHandler,Config,CONFIG_VALUES
from zotify.const import DEFAULT
Config.Values = {k:v[DEFAULT] for k,v in CONFIG_VALUES.items()}
import zotify.api,PIL.Image
assert '/Library/Frameworks/Python' not in '\\n'.join(sys.path)
from pathlib import Path
assert Path(zotify.config.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), (zotify.config.__file__, sys.prefix)
assert Path(librespot.core.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), (librespot.core.__file__, sys.prefix)
assert len(ssl.create_default_context().get_ca_certs()) > 100
print(json.dumps({'python':sys.version.split()[0], 'prefix':sys.prefix, 'tk':tkinter.TkVersion, 'certificates':len(ssl.create_default_context().get_ca_certs())}))
'''
        result = subprocess.run([str(python), '-c', script], env=env, cwd=env['HOME'], text=True,
                                capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError(result.stderr)
        imports = json.loads(result.stdout)
        auth_script = """import sys
sys.path.insert(0, sys.argv[1])
from zotify_worker import run
assert run('auth_check', {}) == 3
print('Fresh HOME correctly remains disconnected without a browser or credentials write')
"""
        subprocess.run([str(python), '-c', auth_script, str(resources / 'backend')],
                       env=env, cwd=env['HOME'], capture_output=True, text=True, timeout=20, check=True)
        # Parent IPC remains open until each worker has returned its result.
        proc = subprocess.Popen([str(python), '-u', str(resources / 'backend/backend.py')],
                                env=env, cwd=env['HOME'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        events = queue.Queue()
        reader = threading.Thread(target=lambda: [events.put(json.loads(line)) for line in proc.stdout], daemon=True)
        reader.start()
        def request(action, **fields):
            proc.stdin.write(json.dumps(dict(id=action, action=action, **fields)) + '\n')
            proc.stdin.flush()
            while True:
                event = events.get(timeout=20)
                if event['event'] == 'result' and event['id'] == action:
                    assert event['ok'], event
                    return event.get('data', {})
        try:
            status = request('status')
            assert status['bundled']
            assert status['authentication']['state'] == 'disconnected'
            assert status['queue'] == []
            assert status['ffmpeg'].startswith(str(relocated))
            assert status['ffprobe'].startswith(str(relocated))
            assert status['zotify'][0].startswith(str(relocated))
            preferences = Path(status['configuration'])
            assert not preferences.exists()
            request('check')
            request('repair')
            # A fixture config proves native saves preserve keys without using the user's HOME.
            preferences.parent.mkdir(parents=True, exist_ok=True)
            preferences.write_text(json.dumps({'custom': {'keep': True}, 'format': 'ogg'}))
            request('save', settings={'quality': 'very-high', 'output': str(temporary / 'Music')})
            saved = json.loads(preferences.read_text())
            assert saved['custom'] == {'keep': True} and saved['format'] == 'ogg'
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
            reader.join(timeout=2)
            assert proc.returncode == 0, proc.stderr.read()
        # Real transcoding uses synthetic audio; no Spotify login or downloaded media.
        codecs = {'ogg': 'libvorbis', 'mp3': 'libmp3lame', 'opus': 'libopus', 'm4a': 'aac'}
        for extension, encoder in codecs.items():
            output = temporary / ('tone.' + extension)
            subprocess.run([str(resources / 'bin/ffmpeg'), '-v', 'error', '-f', 'lavfi',
                '-i', 'sine=frequency=440:duration=0.15', '-c:a', encoder, str(output)],
                env=env, capture_output=True, timeout=20, check=True)
            probe = subprocess.run([str(resources / 'bin/ffprobe'), '-v', 'error', '-show_entries',
                'stream=codec_name', '-of', 'json', str(output)], env=env, text=True,
                capture_output=True, timeout=10, check=True)
            assert json.loads(probe.stdout)['streams'][0]['codec_name']
        assert before == config_hashes(), 'User configuration changed'
        print(json.dumps(dict(bundle=app.name, relocated_runtime=True, isolated_home=True,
            minimal_path=True, imports=imports, dependency_check=True, repair_check=True,
            configuration_preserved=True, transcode_and_probe=list(codecs)), indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    verify(parser.parse_args().app.resolve())
