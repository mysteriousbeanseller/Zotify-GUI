import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

import backend
import runtime

URL = 'https://open.spotify.com/track/' + 'A' * 22


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = self.root / 'settings.json'
        self.settings.write_text(json.dumps({'output': str(self.root / 'music'), 'format': 'ogg', 'quality': 'auto', 'custom': {'keep': True}}))
        self.patch = patch.object(runtime, 'SETTINGS_FILE', self.settings)
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.events = []
        self.bridge = backend.Bridge(self.events.append, queue_path=self.root / 'queue.json')

    def test_public_metadata_uses_supported_fields_without_inventing_artist_or_count(self):
        response = Mock()
        response.read.return_value = json.dumps({'title': 'Actual Title', 'thumbnail_url': 'https://i.scdn.co/image/cover'}).encode()
        context = Mock(); context.__enter__ = Mock(return_value=response); context.__exit__ = Mock(return_value=False)
        with patch.object(backend, 'urlopen', return_value=context): result = backend.public_metadata(URL)
        self.assertEqual(result['title'], 'Actual Title')
        self.assertEqual(result['artwork_url'], 'https://i.scdn.co/image/cover')
        self.assertNotIn('artist', result); self.assertNotIn('track_count', result)

    def test_full_metadata_preserves_available_public_artwork_when_api_has_no_image(self):
        job=self.bridge.queue.add(URL)
        job=self.bridge.queue.update(job['id'],artwork_url='https://i.scdn.co/image/public-cover')
        def run(request_id,args):
            self.bridge.process_event(request_id,dict(event='manifest',metadata={'title':'Actual title','artist':'Actual artist','artwork_url':None},tracks=[{'uri':'track:a','title':'Actual title','artist':'Actual artist'}]))
            return 0
        with patch.object(self.bridge,'run',side_effect=run): self.bridge.metadata('details',job)
        updated=self.bridge.queue.get(job['id'])
        self.assertEqual(updated['artwork_url'],'https://i.scdn.co/image/public-cover')
        self.assertEqual(updated['artist'],'Actual artist')

    def test_status_does_not_change_preferences(self):
        before = self.settings.read_bytes()
        self.bridge.handle({'id': 'one', 'action': 'status'})
        self.assertTrue(self.events[-1]['ok'])
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.events[-1]['data']['authentication']['state'], 'disconnected')

    def test_native_preferences_preserve_existing_values(self):
        self.bridge.handle({'id': 'save', 'action': 'save', 'settings': {'quality': 'very-high'}})
        self.assertTrue(self.events[-1]['ok'])
        self.assertEqual(json.loads(self.settings.read_text())['custom'], {'keep': True})

    def test_malformed_settings_are_preserved(self):
        self.settings.write_text('{broken')
        self.bridge.handle({'id': 'save', 'action': 'save', 'settings': {'quality': 'auto'}})
        self.assertFalse(self.events[-1]['ok'])
        self.assertEqual(self.settings.read_text(), '{broken')

    def test_short_spotify_id_is_rejected_instead_of_noop_success(self):
        with patch.object(self.bridge, 'run') as run:
            self.bridge.operation({'id': 'bad', 'action': 'download', 'url': 'https://open.spotify.com/track/abc'})
        run.assert_not_called()
        self.assertFalse(self.events[-1]['ok'])

    def test_browser_open_alone_never_marks_authenticated(self):
        def run(*args):
            self.bridge.process_event('login', {'event': 'authorization', 'url': 'https://accounts.spotify.com/authorize?state=fixture'})
            return 0
        with patch.object(backend, 'cli_command', return_value=['zotify']), patch.object(self.bridge, 'run', side_effect=run):
            self.bridge.operation({'id': 'login', 'action': 'login'})
        self.assertFalse(self.events[-1]['ok'])
        self.assertFalse(self.bridge.auth['verified'])
        self.assertNotEqual(self.bridge.auth['state'], 'connected')
        self.assertFalse(any(e['event'] == 'log' and 'state=fixture' in e.get('text', '') for e in self.events))

    def test_verified_session_updates_username_and_ui_protocol(self):
        def run(*args):
            self.bridge.process_event('login', dict(event='auth', state='connected', verified=True, username='fixture-user', verified_at=123))
            return 0
        with patch.object(backend, 'cli_command', return_value=['zotify']), patch.object(self.bridge, 'run', side_effect=run):
            self.bridge.operation({'id': 'login', 'action': 'login'})
        self.assertTrue(self.events[-1]['ok'])
        self.assertEqual(self.events[-1]['data']['authentication']['username'], 'fixture-user')

    def test_verified_event_followed_by_worker_failure_is_not_connected(self):
        def run(*args):
            self.bridge.process_event('login', dict(event='auth', state='connected', verified=True, username='fixture-user'))
            return 1
        with patch.object(backend, 'cli_command', return_value=['zotify']), patch.object(self.bridge, 'run', side_effect=run):
            self.bridge.operation({'id': 'login', 'action': 'login'})
        self.assertFalse(self.events[-1]['ok'])
        self.assertFalse(self.bridge.auth['verified'])
        self.assertEqual(self.bridge.auth['state'], 'error')

    def test_worker_output_cannot_expose_secrets_in_activity(self):
        code = 'import os; os.write(1,b"access_token=fixture-secret\\n"); os.write(2,b"password=other-secret\\r")'
        self.bridge.run('secret', [sys.executable, '-c', code])
        logs = ''.join(e.get('text', '') for e in self.events if e['event'] == 'log')
        self.assertNotIn('fixture-secret', logs); self.assertNotIn('other-secret', logs)

    def test_retry_cancel_and_removal_persist(self):
        job = self.bridge.queue.add(URL)
        self.bridge.handle({'id': 'cancel', 'action': 'cancel', 'job_id': job['id']})
        self.assertEqual(self.bridge.queue.get(job['id'])['state'], 'cancelled')
        self.bridge.queue.update(job['id'], state='failed', error='No output')
        self.bridge.handle({'id': 'retry', 'action': 'retry', 'job_id': job['id']})
        self.assertEqual(self.bridge.queue.get(job['id'])['state'], 'queued')
        self.bridge.handle({'id': 'remove', 'action': 'remove', 'job_id': job['id']})
        self.assertEqual(self.bridge.queue.list(), [])

    def test_auth_error_clears_previous_connected_state(self):
        self.bridge.auth.update(state='connected', verified=True, username='stale-user')
        def run(*args):
            self.bridge.process_event('check', dict(event='auth', state='disconnected', verified=False, error='Saved session failed'))
            return 1
        with patch.object(backend, 'cli_command', return_value=['zotify']), patch.object(self.bridge, 'run', side_effect=run):
            self.bridge.operation({'id': 'check', 'action': 'auth_check'})
        self.assertFalse(self.bridge.auth['verified'])
        self.assertIsNone(self.bridge.auth['username'])

    def fake_download(self, make_files=False, count=1, emit_manifest=True, code=0, cancel=False):
        def run(request_id, args):
            if emit_manifest:
                self.bridge.process_event(request_id, dict(event='manifest', metadata={'title': 'Fixture Album', 'artist': 'Fixture Artist'},
                    tracks=[{'uri': f'track:{i}', 'title': f'Track {i}', 'artist': 'Fixture Artist'} for i in range(count)]))
            if make_files:
                path = self.root / 'music/Nested Album/Track.ogg'
                path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'audio-fixture')
                self.bridge.process_event(request_id, dict(event='track_output', uri='track:0', paths=[str(path)], downloaded=True))
            if cancel: self.bridge.cancelled.set()
            return code
        with patch.object(backend, 'cli_command', return_value=['zotify']), patch.object(runtime, 'find_ffmpeg', return_value='/ffmpeg'), patch.object(runtime, 'find_ffprobe', return_value='/ffprobe'), patch.object(backend, 'probe_audio', return_value=True), patch.object(self.bridge, 'run', side_effect=run):
            self.bridge.operation({'id': 'download', 'action': 'download', 'url': URL})
        return self.events[-1].get('job')

    def test_exit_zero_without_outputs_is_failed(self):
        job = self.fake_download()
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['verified_count'], 0)

    def test_exit_zero_without_manifest_is_failed(self):
        job = self.fake_download(emit_manifest=False)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('manifest', job['error'])

    def test_nested_file_is_verified_before_success(self):
        job = self.fake_download(make_files=True)
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['verified_count'], 1)
        self.assertTrue(Path(job['files'][0]['path']).is_file())

    def test_partial_playlist_never_becomes_completed(self):
        job = self.fake_download(make_files=True, count=3)
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['verified_count'], 1)
        self.assertIn('1 of 3', job['error'])

    def test_cancelled_job_keeps_verified_partial_files(self):
        job = self.fake_download(make_files=True, count=2, cancel=True, code=-15)
        self.assertEqual(job['state'], 'cancelled')
        self.assertEqual(len(job['files']), 1)

    def test_component_failure_is_not_success(self):
        with patch.dict(os.environ, {'ZOTIFY_BUNDLED': '1'}), patch.object(self.bridge, 'run', return_value=1) as run:
            self.bridge.operation({'id': 'check', 'action': 'check'})
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.events[-1]['ok'])

    def test_stdout_stderr_carriage_returns_and_real_cancellation(self):
        ready = threading.Event()
        self.bridge.emit = lambda event: (self.events.append(event), ready.set() if event['event'] == 'log' else None)
        results = []
        code = 'import os,time; os.write(2,b"\\x1b[31mready\\x1b[0m\\r"); time.sleep(30)'
        thread = threading.Thread(target=lambda: results.append(self.bridge.run('child', [sys.executable, '-u', '-c', code])))
        thread.start(); self.assertTrue(ready.wait(5)); self.bridge.stop(); thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertNotEqual(results[0], 0)
        self.assertIsNone(self.bridge.proc)

    def test_busy_backend_rejects_overlapping_operations(self):
        self.bridge.operation_running = True
        self.bridge.handle({'id': 'second', 'action': 'check'})
        self.assertFalse(self.events[-1]['ok'])

    def test_enqueue_classifies_and_persists_without_downloading(self):
        with patch.object(self.bridge, 'enqueue_metadata') as metadata, patch.object(self.bridge, 'run') as run:
            self.bridge.handle({'id': 'add', 'action': 'enqueue', 'url': URL + '?si=discard'})
        run.assert_not_called()
        job = self.bridge.queue.list()[0]
        self.assertEqual(job['item_type'], 'song')
        self.assertNotIn('?', job['url'])
        self.assertEqual(job['state'], 'queued')

    def test_protocol_recovers_after_malformed_requests(self):
        env = os.environ.copy(); env['HOME'] = str(self.root); env.pop('ZOTIFY_BUNDLED', None)
        result = subprocess.run([sys.executable, str(Path(backend.__file__).resolve())],
            input='not json\n[]\n' + json.dumps({'id': 'status', 'action': 'status'}) + '\n',
            capture_output=True, text=True, env=env, timeout=10, check=True)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([e['ok'] for e in events], [False, False, True])


if __name__ == '__main__': unittest.main()
