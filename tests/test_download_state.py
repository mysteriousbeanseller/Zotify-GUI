import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from download_state import QueueStore, OutputParser, classify_url, redact, snapshot, verify_outputs
from zotify_worker import verified_session, query_manifest, prefer_accesspoints


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = [dict(uri='track:one', title='One')]
        self.probe = lambda path: path.read_bytes() == b'valid fixture audio'

    def media(self, name='Artist/Album/01 Song.ogg', content=b'valid fixture audio'):
        path = self.root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(content)
        return path

    def verify(self, before=None, manifest=None, claims=None, code=0, **kwargs):
        return verify_outputs(self.root, before or {}, self.manifest if manifest is None else manifest,
                              claims or {}, code, probe=self.probe, **kwargs)

    def test_classifies_real_ids_and_international_urls(self):
        for typ, expected in [('track', 'song'), ('album', 'album'), ('playlist', 'playlist')]:
            data = classify_url('https://open.spotify.com/intl-en/' + typ + '/' + 'B'*22 + '?si=private')
            self.assertEqual(data['item_type'], expected); self.assertNotIn('?', data['url'])
        for invalid in ['https://open.spotify.com/track/abc', 'https://evil.test/track/'+'A'*22, 'https://open.spotify.com/artist/'+'A'*22]:
            with self.assertRaises(ValueError): classify_url(invalid)

    def test_empty_success_and_unrelated_new_file_are_not_completion(self):
        self.media()
        for manifest in ([], self.manifest): self.assertEqual(self.verify(manifest=manifest)['state'], 'failed')

    def test_preexisting_attributed_file_is_skipped_after_validation(self):
        path = self.media(); before = snapshot(self.root)
        result = self.verify(before=before, claims={'track:one': dict(paths=[str(path)], skipped=True)})
        self.assertEqual(result['state'], 'skipped'); self.assertEqual(result['verified_count'], 1)
        self.assertTrue(result['files'][0]['existed_before'])

    def test_archive_claim_for_missing_file_never_completes(self):
        result = self.verify(claims={'track:one': dict(paths=[str(self.root/'gone.ogg')], skipped=True)})
        self.assertEqual(result['state'], 'skipped'); self.assertEqual(result['verified_count'], 0)
        self.assertEqual(result['files'], [])

    def test_new_and_preexisting_playlist_outputs_are_accounted(self):
        old = self.media('old.ogg'); before = snapshot(self.root); new = self.media('new.ogg')
        manifest = self.manifest + [dict(uri='track:two', title='Two')]
        result = self.verify(before=before, manifest=manifest, claims={
            'track:one': dict(paths=[str(old)], skipped=True), 'track:two': dict(paths=[str(new)], skipped=False)})
        self.assertEqual(result['state'], 'completed'); self.assertEqual(result['verified_count'], 2)
        self.assertEqual([t['state'] for t in result['tracks']], ['skipped', 'completed'])

    def test_corrupt_empty_temp_and_outside_files_are_rejected(self):
        outside = self.root.parent / (self.root.name + '-outside.ogg'); outside.write_bytes(b'valid fixture audio'); self.addCleanup(outside.unlink)
        for path in (self.media(content=b''), self.media('bad.mp3', b'bad'), self.media('stream.tmp'), outside):
            result = self.verify(claims={'track:one': dict(paths=[str(path)])})
            self.assertEqual(result['state'], 'failed'); self.assertEqual(result['files'], [])

    def test_error_even_with_file_and_zero_exit_is_reported(self):
        path = self.media()
        result = self.verify(claims={'track:one': dict(paths=[str(path)])}, errors=['FAILED TO READ CONTENT STREAM'])
        self.assertEqual(result['state'], 'failed'); self.assertEqual(len(result['files']), 1)

    def test_failed_and_cancelled_processes_keep_partial_outputs(self):
        path = self.media()
        for kwargs, state in [({'code': 1}, 'failed'), ({'cancelled': True}, 'cancelled')]:
            result = self.verify(claims={'track:one': dict(paths=[str(path)])}, **kwargs)
            self.assertEqual(result['state'], state); self.assertEqual(result['verified_count'], 1)

    def test_queue_survives_restart_and_recovers_interruption(self):
        queue = QueueStore(self.root/'queue.json')
        job = queue.add('https://open.spotify.com/album/'+'C'*22)
        queue.update(job['id'], state='downloading', destination=str(self.root/'music'))
        recovered = QueueStore(queue.path).get(job['id'])
        self.assertEqual(recovered['state'], 'failed'); self.assertIn('Interrupted', recovered['error'])
        if os.name != 'nt':
            self.assertEqual(os.stat(queue.path).st_mode & 0o777, 0o600)

    def test_deleted_verified_output_is_not_stale_completed_after_restart(self):
        path = self.media(); queue = QueueStore(self.root/'queue.json')
        job = queue.add('https://open.spotify.com/track/'+'A'*22)
        result = self.verify(claims={'track:one': dict(paths=[str(path)])})
        queue.update(job['id'], destination=str(self.root), **result)
        path.unlink()
        recovered = QueueStore(queue.path).get(job['id'])
        self.assertEqual(recovered['state'], 'failed')
        self.assertIn('missing or changed', recovered['error'])

    def test_cancel_during_verification_wins_over_success(self):
        path = self.media(); cancelled = [False]
        def probe(path): cancelled[0] = True; return True
        result = verify_outputs(self.root, {}, self.manifest, {'track:one': dict(paths=[str(path)])}, 0,
                                cancelled=lambda: cancelled[0], probe=probe)
        self.assertEqual(result['state'], 'cancelled')

    def test_corrupt_queue_is_not_overwritten(self):
        path = self.root/'queue.json'; path.write_text('{broken')
        with self.assertRaises(ValueError): QueueStore(path)
        self.assertEqual(path.read_text(), '{broken')

    def test_parser_splits_utf8_ansi_and_carriage_return_progress(self):
        parser = OutputParser()
        chunks = ['Beyoncé:  25%|██ | 1M/4M [00:01<00:03, 1MB/s]\r', '\x1b[31mERROR: missing output\x1b[0m\n', 'DOWNLOADED: "Artist/Song.ogg"\r']
        data = ''.join(chunks).encode()
        events = []
        for byte in data: events += parser.feed(bytes([byte]))
        events += parser.feed(b'', final=True)
        self.assertEqual([e['event'] for e in events], ['text_progress', 'diagnostic', 'output_claim'])
        self.assertEqual(events[0]['percent'], 25); self.assertEqual(events[0]['title'], 'Beyoncé')
        self.assertNotIn('\x1b', str(events))

    def test_unknown_percentage_and_skip_are_not_fake_progress(self):
        events = OutputParser().feed('Preparing metadata…\r# "Song" (FILE ALREADY EXISTS)\n')
        self.assertNotIn('percent', events[0]); self.assertEqual(events[1]['event'], 'skip_notice')

    def test_secrets_and_oauth_urls_never_enter_log(self):
        for text in ['access_token=secret123', 'refresh_token: secret123', 'password=secret123', 'Authorization: Bearer secret123', '{"credentials":"secret123"}', 'code_verifier=secret123']:
            self.assertNotIn('secret123', redact(text))
        self.assertNotIn('challenge=', redact('https://accounts.spotify.com/authorize?challenge=private'))

    def test_session_validation_requires_live_validity_not_credentials_presence(self):
        for session, ok in [(None, True), (Mock(is_valid=lambda: False), True), (Mock(is_valid=lambda: True), False)]:
            with self.assertRaises(RuntimeError): verified_session(session, lambda: ok)
        session = Mock(is_valid=lambda: True, username=lambda: 'real-user')
        self.assertEqual(verified_session(session, lambda: True)['username'], 'real-user')

    def test_advertised_accesspoint_retry_prefers_443_and_avoids_failed_endpoint(self):
        attempted = set()
        endpoints = ['ap-one.spotify.com:4070', 'ap-two.spotify.com:443', 'ap-three.spotify.com:443']
        first = prefer_accesspoints(endpoints, attempted)
        second = prefer_accesspoints(endpoints, attempted)
        self.assertTrue(first.endswith(':443')); self.assertTrue(second.endswith(':443'))
        self.assertNotEqual(first, second)
        self.assertEqual(prefer_accesspoints(endpoints, attempted), endpoints[0])

    def test_missing_metadata_root_does_not_invent_one_track_album(self):
        with self.assertRaises(ValueError):
            query_manifest(Mock(requested_objs=[[None]]), Mock())

    def test_manifest_keeps_missing_playlist_tracks_and_real_metadata(self):
        class DL:
            def __init__(self):
                self.uri='track:a'; self.name='Correct Song'; self.artists=[Mock(name='unused')]; self.artists[0].name='Correct Artist'; self.album=Mock(image_url='https://i.scdn.co/image/cover')
        class Album:
            uri='album:a'; name='Correct Album'; artists=[]; image_url='https://i.scdn.co/image/album'; owner=None
            _main_items=[DL(), None]
            def _expected_items(self): return 3
        query = Mock(requested_objs=[[Album()]])
        metadata, tracks = query_manifest(query, Mock(DLContent=DL))
        self.assertEqual(metadata['title'], 'Correct Album'); self.assertEqual(len(tracks), 3)
        self.assertEqual(tracks[0]['artist'], 'Correct Artist')
        self.assertEqual(tracks[0]['artwork_url'], 'https://i.scdn.co/image/cover')


if __name__ == '__main__': unittest.main()
