import os
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import uuid

import soulseek
from soulseek import SoulseekManager, SoulseekError, result_files, verified_file, transfer_state


class SoulseekTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.events = []
        self.manager = SoulseekManager(self.events.append, home=self.root/'state', engine=self.root/'slskd')
        self.manager.output = self.root/'music/Soulseek'
        self.manager.connection = 'connected'

    def result(self):
        return dict(id='result', username='peer / name', filename=r'Music\Artist\Song.flac',
                    title='Song.flac', size=8, format='FLAC')

    def job(self):
        result = self.result()
        return dict(id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()), transfer_id=str(uuid.uuid4()),
                    result_id=result['id'], username=result['username'], filename=result['filename'],
                    title=result['title'], size=result['size'], directory=str(self.root/'output'),
                    state='queued', saved_path=None, percent=None, bytes_transferred=0, speed=0, detail='')

    def test_search_keeps_peer_path_metadata_and_ignores_locked_non_audio(self):
        responses = [dict(username='peer', hasFreeUploadSlot=True, queueLength=0, files=[
            dict(filename=r'A\song.flac', size=123, bitRate=900, length=100),
            dict(filename=r'A\locked.mp3', size=123, isLocked=True),
            dict(filename=r'A\program.app', size=123)])]
        results = result_files(responses*2)
        self.assertEqual(len(results),1)
        self.assertEqual(results[0]['filename'],r'A\song.flac')
        self.assertEqual((results[0]['bitrate'],results[0]['duration']),(900,100))

    def test_connected_requires_server_logged_in_flag(self):
        self.manager.api = Mock(return_value=dict(isConnected=True,isLoggedIn=False))
        self.manager.refresh()
        self.assertEqual(self.manager.connection,'disconnected')
        self.manager.api.return_value = dict(isLoggedIn=True,username='verified-user')
        self.manager.home.mkdir()
        self.manager.refresh()
        self.assertEqual(self.manager.snapshot()['username'],'verified-user')

    def test_connection_timeout_has_no_credentials_in_error(self):
        self.manager.api = Mock(return_value=dict(isLoggedIn=False))
        self.manager.connect_started = time.monotonic()-40
        self.manager.refresh()
        self.assertEqual(self.manager.connection,'error')
        self.assertNotIn('password=',self.manager.error)

    def test_search_uses_pinned_api_and_polls_genuine_results(self):
        identifier=str(uuid.uuid4())
        self.manager.api=Mock(return_value={'id':identifier})
        self.manager.begin_search('artist title')
        self.manager.api.assert_called_once_with('POST','searches',dict(searchText='artist title',searchTimeout=20000,fileLimit=2000,responseLimit=100,filterResponses=True))
        self.assertEqual(self.manager.search_state,'searching')
        self.manager.api.side_effect=[dict(isLoggedIn=True,username='user'),dict(isComplete=True,responses=[])]
        self.manager.home.mkdir()
        self.manager.refresh()
        self.assertEqual(self.manager.search_state,'completed')
        self.assertEqual(self.manager.results,[])

    def test_search_rejects_disconnected_and_short_queries(self):
        for query in ['', 'ab']:
            with self.assertRaises(SoulseekError):self.manager.begin_search(query)
        self.manager.connection='disconnected'
        with self.assertRaises(SoulseekError):self.manager.begin_search('valid query')

    def test_enqueue_persists_identity_before_request_and_is_never_immediate_success(self):
        self.manager.results=[self.result()]
        def api(method,path,payload):
            saved=json.loads((self.manager.home/'queue.json').read_text())
            self.assertEqual(saved[0]['batch_id'],payload['id'])
            return dict(failures=[],batch=dict(transfers=[dict(id=str(uuid.uuid4()))]))
        self.manager.api=Mock(side_effect=api)
        self.manager.enqueue('result')
        self.assertEqual(self.manager.jobs[0]['state'],'queued')
        self.assertIsNone(self.manager.jobs[0]['saved_path'])
        self.assertEqual(self.manager.api.call_args.args[1],'transfers/downloads/batches')
        with self.assertRaises(SoulseekError):self.manager.enqueue('result')

    def test_http_200_with_all_enqueue_failures_is_failed(self):
        self.manager.results=[self.result()]
        self.manager.api=Mock(return_value=dict(failures=[dict(message='peer unavailable')],batch=dict(transfers=[])))
        with self.assertRaises(SoulseekError):self.manager.enqueue('result')
        self.assertEqual(self.manager.jobs[0]['state'],'failed')

    def test_real_progress_and_queued_indeterminate_state(self):
        job=self.job()
        self.manager.update_transfer(job,dict(state='InProgress',bytesTransferred=4,averageSpeed=2))
        self.assertEqual((job['state'],job['percent'],job['speed']),('downloading',50,2))
        self.assertEqual(transfer_state(dict(state='Queued, Remotely')),'queued')
        self.assertEqual(transfer_state(dict(state='Completed, Errored')),'failed')

    def test_missing_output_never_completes_and_has_move_grace_period(self):
        job=self.job()
        self.manager.update_transfer(job,dict(state='Completed, Succeeded',bytesTransferred=8))
        self.assertEqual(job['state'],'verifying')
        job['verification_started']=time.time()-25
        self.manager.update_transfer(job,dict(state='Completed, Succeeded',bytesTransferred=8))
        self.assertEqual(job['state'],'failed')
        self.assertIsNone(job['saved_path'])

    def test_verified_output_requires_exact_size_playable_audio_and_owned_directory(self):
        job=self.job(); directory=Path(job['directory']); directory.mkdir()
        outside=self.root/'Song.flac'; outside.write_bytes(b'12345678')
        (directory/'Song.flac').symlink_to(outside)
        self.assertIsNone(verified_file(job,probe=lambda p:True))
        (directory/'Song.flac').unlink(); nested=directory/'nested';nested.mkdir()
        file=nested/'Song.flac';file.write_bytes(b'wrong')
        self.assertIsNone(verified_file(job,probe=lambda p:True))
        file.write_bytes(b'12345678')
        self.assertIsNone(verified_file(job,probe=lambda p:False))
        self.assertEqual(verified_file(job,probe=lambda p:True),str(file.resolve()))

    def test_verified_output_completes_and_retry_skips_existing_file(self):
        job=self.job();self.manager.jobs=[job]
        with patch.object(soulseek,'verified_file',return_value='/verified/Song.flac'):
            self.manager.update_transfer(job,dict(state='Completed, Succeeded',bytesTransferred=8))
            self.assertEqual(job['state'],'completed')
            job['state']='failed';self.manager.retry(job['id'])
            self.assertEqual(job['state'],'skipped')

    def test_cancellation_waits_for_engine_confirmation_and_quotes_peer_name(self):
        job=self.job();self.manager.jobs=[job];self.manager.api=Mock(return_value=None)
        self.manager.cancel(job['id'])
        self.assertEqual(job['state'],'cancelling')
        self.assertIn('peer%20%2F%20name',self.manager.api.call_args.args[1])
        self.manager.update_transfer(job,dict(state='Completed, Cancelled',bytesTransferred=2))
        self.assertEqual(job['state'],'cancelled')

    def test_retry_recovers_lost_enqueue_without_duplicate_batch(self):
        job=self.job();job.update(state='failed',transfer_id=None);self.manager.jobs=[job]
        transfer_id=str(uuid.uuid4())
        self.manager.api=Mock(return_value=dict(transfers=[dict(id=transfer_id,state='Queued, Locally')]))
        self.manager.retry(job['id'])
        self.assertEqual(job['transfer_id'],transfer_id)
        self.assertEqual(self.manager.api.call_count,1)

    def test_retry_does_not_duplicate_when_batch_lookup_is_unavailable(self):
        job=self.job();job['state']='failed';self.manager.jobs=[job]
        self.manager.api=Mock(side_effect=SoulseekError('Engine unavailable'))
        original=job['batch_id']
        with self.assertRaises(SoulseekError):self.manager.retry(job['id'])
        self.assertEqual(self.manager.api.call_count,1)
        self.assertEqual(job['batch_id'],original)

    def test_persistent_queue_restart_preserves_completed_and_recovers_pending(self):
        first=self.job();second=self.job();second.update(id=str(uuid.uuid4()),state='completed',saved_path='/file')
        self.manager.jobs=[first,second];self.manager.save()
        other=SoulseekManager(lambda s:None,home=self.manager.home,engine=self.manager.engine)
        self.assertEqual([j['state'] for j in other.jobs],['queued','completed'])
        self.assertEqual(other.jobs[1]['saved_path'],'/file')
        if os.name != 'nt':
            self.assertEqual((self.manager.home/'queue.json').stat().st_mode & 0o777,0o600)

    def test_api_error_body_cannot_leak_secrets(self):
        self.manager.proc=Mock();self.manager.proc.poll.return_value=None
        self.manager.api_key='private-api-secret';self.manager.port=12345
        self.manager.opener.open=Mock(side_effect=HTTPError('http://127.0.0.1',401,'private-password',{},None))
        with self.assertRaises(SoulseekError) as caught:self.manager.api('GET','server')
        self.assertEqual(str(caught.exception),'Soulseek engine request failed (HTTP 401).')
        self.assertNotIn('private',str(caught.exception))

    def test_startup_credentials_stay_out_of_argv_config_and_events(self):
        self.manager.engine.write_bytes(b'fixture')
        child=Mock();child.poll.return_value=None
        listener=Mock();listener.getsockname.return_value=('127.0.0.1',23000)
        context=Mock();context.__enter__=Mock(return_value=listener);context.__exit__=Mock(return_value=False)
        with patch.object(soulseek.socket,'socket',return_value=context), patch.object(soulseek.subprocess,'Popen',return_value=child) as popen, patch.object(self.manager,'api',return_value={'isLoggedIn':False}):
            self.manager.start(str(self.root/'music'),'test-user','private-password')
            args=popen.call_args.args[0];env=popen.call_args.kwargs['env']
            self.assertNotIn('private-password',str(args))
            self.assertEqual(env['SLSKD_SLSK_PASSWORD'],'private-password')
            self.assertIn('--headless',args);self.assertIn('--no-connect',args)
            self.assertEqual(env['DOTNET_USE_POLLING_FILE_WATCHER'],'1')
            self.assertIn('--no-config-watch',args)
            self.assertEqual(args[args.index('--http-ip-address')+1],'127.0.0.1')
            self.assertNotIn('private-password',(self.manager.home/'managed.yml').read_text())
            self.assertNotIn('private-password',json.dumps(self.events))
            self.manager.close()
        child.terminate.assert_called_once()

    def test_corrupt_history_is_preserved(self):
        self.manager.home.mkdir();path=self.manager.home/'queue.json';path.write_text('{broken')
        with self.assertRaises(ValueError):SoulseekManager(lambda s:None,home=self.manager.home)
        self.assertEqual(path.read_text(),'{broken')


if __name__=='__main__':unittest.main()
