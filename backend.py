#!/usr/bin/env python3
"""JSON-lines bridge for the native UI; never imports Tkinter."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import queue
import time
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen

from download_state import (QueueStore, OutputParser, classify_url, snapshot,
                            verify_outputs, probe_audio, redact)

import runtime

DEFAULTS = {'output': str(Path.home() / 'Music/Zotify'), 'quality': 'auto', 'format': 'ogg'}
URL = re.compile(r'https://open\.spotify\.com/(track|album|artist|playlist|episode|show)/[A-Za-z0-9]+(?:\?[^\s]*)?')


def load_settings():
    settings = dict(DEFAULTS)
    if runtime.SETTINGS_FILE.exists():
        saved = json.loads(runtime.SETTINGS_FILE.read_text())
        if not isinstance(saved, dict):
            raise ValueError('Preferences must be a JSON object; the original file was preserved.')
        settings.update(saved)
    return settings


def validate_preferences(values):
    allowed = {'output', 'quality', 'format', 'ffmpeg_path'}
    if set(values) - allowed:
        raise ValueError('Unsupported preference fields')
    if 'format' in values and values['format'] not in ('copy', 'ogg', 'mp3', 'opus', 'aac', 'vorbis', 'flac', 'wav'):
        raise ValueError('Unsupported codec')
    if 'quality' in values and values['quality'] not in ('auto', 'normal', 'high', 'very-high', 'very_high'):
        raise ValueError('Unsupported quality')
    if 'output' in values and (not isinstance(values['output'], str) or not values['output'].strip()):
        raise ValueError('Choose an output folder')
    if 'ffmpeg_path' in values:
        path = values['ffmpeg_path']
        if path and (Path(path).stem != 'ffmpeg' or not runtime.working_ffmpeg(path)):
            raise ValueError('Select an executable named ffmpeg that passes -version')
    return values


def cli_command():
    if os.environ.get('ZOTIFY_BUNDLED') == '1':
        return [runtime.bundled_python(), '-m', 'zotify']
    executable = runtime.VENV / 'bin/zotify'
    return [str(executable)] if executable.is_file() else None


def worker_command(mode, payload):
    python = runtime.bundled_python() if os.environ.get('ZOTIFY_BUNDLED') == '1' else str(runtime.VENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
    return [python, str(Path(__file__).with_name('zotify_worker.py')), mode, json.dumps(payload)]


def public_metadata(url):
    # Spotify's documented oEmbed endpoint: title and thumbnail, no invented artist/count.
    request = 'https://open.spotify.com/oembed?' + urlencode({'url': url})
    with urlopen(request, timeout=8) as response:
        data = json.loads(response.read(1_000_000))
    artwork = data.get('thumbnail_url')
    if artwork and (urlparse(artwork).scheme != 'https' or urlparse(artwork).hostname not in ('i.scdn.co', 'image-cdn-ak.spotifycdn.com', 'image-cdn-fa.spotifycdn.com')):
        artwork = None
    return dict(title=str(data.get('title', ''))[:1000], artwork_url=artwork, metadata_source='spotify_oembed', metadata_error=None)


class Bridge:
    def __init__(self, emit, queue_path=None):
        self.emit = emit
        self.lock = threading.RLock()
        self.worker = None
        self.operation_running = False
        self.proc = None
        self.cancelled = threading.Event()
        self.active_job = None
        self.event_handler = None
        self.auth = dict(state='disconnected', username=None, verified=False, verified_at=None,
                         error='Session has not been verified in this application run.')
        self.queue = QueueStore(queue_path or runtime.APP_HOME / 'queue.json')
        self.operation_errors = []
        self.auth_verified_this_run = False
        self.pending_auth = None
        self.current_action = None
        self.process_timeout = None
        self.soulseek = None
        self.soulseek_thread = None

    def send(self, request_id, event, **data):
        with self.lock: self.emit(dict(id=request_id, event=event, **data))

    def publish_job(self, request_id, job):
        self.send(request_id, 'job', job=job)

    def status(self):
        settings = load_settings()
        return dict(settings=settings, ffmpeg=runtime.find_ffmpeg(settings), ffprobe=runtime.find_ffprobe(settings),
                    zotify=cli_command(), bundled=os.environ.get('ZOTIFY_BUNDLED') == '1',
                    configuration=str(runtime.SETTINGS_FILE), repository=runtime.REPOSITORY,
                    authentication=dict(self.auth), queue=self.queue.list())

    def process_event(self, request_id, event):
        kind = event.get('event')
        if kind == 'authorization':
            url = event.get('url', '')
            parsed = urlparse(url)
            if parsed.scheme == 'https' and parsed.hostname == 'accounts.spotify.com' and parsed.path == '/authorize':
                self.auth.update(state='awaiting_browser', verified=False, username=None, error=None)
                self.send(request_id, 'authentication', authentication=dict(self.auth))
                self.send(request_id, 'authorization', url=url)
            return  # Never write authorization URLs to Activity or queue storage.
        if kind == 'auth':
            connected = event.get('state') == 'connected' and event.get('verified') is True
            self.auth_verified_this_run = connected
            auth = dict(state='connected' if connected else event.get('state', 'error'),
                             verified=connected, username=event.get('username') if connected else None,
                             verified_at=event.get('verified_at') if connected else None,
                             error=redact(event['error']) if event.get('error') else None)
            if connected and self.current_action in ('login', 'auth_check'):
                self.pending_auth = auth
                self.auth.update(state='checking', username=None, verified=False, error=None)
            else: self.auth = auth
            self.send(request_id, 'authentication', authentication=dict(self.auth))
            return
        if kind == 'diagnostic':
            text = redact(event.get('text', 'Upstream error'))
            if event.get('severity') == 'error': self.operation_errors.append(text)
            self.send(request_id, 'log', text=text + '\n')
        elif kind == 'log':
            self.send(request_id, 'log', text=redact(event.get('text', '')) + '\n')
        if self.event_handler: self.event_handler(event)

    def run(self, request_id, args):
        if self.cancelled.is_set(): return -15
        with subprocess.Popen(args, env=runtime.command_env(load_settings()), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                              start_new_session=True, **runtime.subprocess_options()) as proc:
            with self.lock: self.proc = proc
            chunks = queue.Queue(maxsize=128)
            parsers = {proc.stdout: OutputParser(), proc.stderr: OutputParser()}
            def read_stream(stream):
                try:
                    while True:
                        data = stream.read(65536)
                        chunks.put((stream, data))
                        if not data:
                            return
                except OSError:
                    chunks.put((stream, b''))
                finally:
                    if not stream.closed:
                        stream.close()
            for stream in (proc.stdout, proc.stderr):
                threading.Thread(target=read_stream, args=(stream,), daemon=True).start()
            deadline = None
            started = time.monotonic()
            timed_out = False
            try:
                active = set(parsers)
                while active:
                    if self.process_timeout and time.monotonic() - started > self.process_timeout and not timed_out:
                        timed_out = True
                        self.operation_errors.append('Operation timed out before it completed.')
                        self.send(request_id, 'log', text='Operation timed out; stopping its subprocess.\n')
                        self._signal(proc, signal.SIGTERM)
                        deadline = time.monotonic() + 3
                    if timed_out and deadline and time.monotonic() > deadline: self._signal(proc, signal.SIGTERM, force=True)
                    if self.cancelled.is_set():
                        if deadline is None:
                            self._signal(proc, signal.SIGTERM)
                            deadline = time.monotonic() + 3
                        elif time.monotonic() > deadline:
                            self._signal(proc, signal.SIGTERM, force=True)
                    try:
                        stream, data = chunks.get(timeout=.15)
                    except queue.Empty:
                        continue
                    for event in parsers[stream].feed(data, final=not data):
                        self.process_event(request_id, event)
                    if not data:
                        active.discard(stream)
                return proc.wait()
            finally:
                with self.lock: self.proc = None

    @staticmethod
    def _signal(proc, sig, force=False):
        try:
            if os.name == 'nt':
                proc.kill() if force else proc.terminate()
            else:
                os.killpg(proc.pid, signal.SIGKILL if force else sig)
        except ProcessLookupError: pass
        except PermissionError:
            if proc.poll() is None:
                proc.kill() if force else proc.terminate()

    def stop(self):
        self.cancelled.set()
        with self.lock:
            if self.proc and self.proc.poll() is None: self._signal(self.proc, signal.SIGTERM)

    def metadata(self, request_id, job):
        manifest = []
        def received(event):
            if event.get('event') == 'manifest':
                tracks = event.get('tracks', [])
                manifest[:] = tracks
                metadata = event.get('metadata', {})
                changes = dict(title=metadata.get('title') or job['title'], artist=metadata.get('artist', ''),
                               artwork_url=metadata.get('artwork_url') or job.get('artwork_url'), track_count=len(tracks) or None,
                               metadata_source='zotify', metadata_error=None)
                if job['state'] == 'queued': changes['tracks'] = [{**track, 'state': 'queued', 'files': []} for track in tracks]
                updated = self.queue.update(job['id'], **changes)
                self.publish_job(request_id, updated)
        self.event_handler = received
        code = self.run(request_id, worker_command('metadata', {'url': job['url']}))
        if code != 0 or not manifest:
            raise RuntimeError('Full metadata unavailable. Verify your Spotify connection; the public preview was kept.')

    def download(self, request_id, request):
        self.active_job = request.get('job_id')
        job = self.queue.get(request.get('job_id')) if request.get('job_id') else self.queue.add(request.get('url', ''))
        if job is None: raise ValueError('Queue item not found')
        if job['state'] != 'queued': raise ValueError('Retry this job before starting it again')
        self.active_job = job['id']
        settings = load_settings()
        if settings['format'] not in ('copy', 'ogg', 'mp3', 'opus', 'aac', 'vorbis'):
            raise ValueError('This fork does not support FLAC/WAV output; your preference was preserved.')
        if not cli_command() or not runtime.find_ffmpeg(settings) or not runtime.find_ffprobe(settings):
            raise ValueError('A working Zotify, FFmpeg and FFprobe installation is required')
        root = Path(settings['output']).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        self.active_job = job['id']
        before = snapshot(root)
        manifest, claims, progress = [], {}, {}
        persistent_phase = [None]
        verified_cache = {}
        def verify_path(path):
            try:
                stat = path.stat()
                signature = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
            except OSError: return False
            cached = verified_cache.get(str(path))
            if cached and cached[0] == signature: return cached[1]
            valid = probe_audio(path, runtime.find_ffprobe(settings))
            verified_cache[str(path)] = (signature, valid)
            return valid
        job = self.queue.update(job['id'], state='preparing', destination=str(root), error=None,
                                attempts=job.get('attempts', 0) + 1, percent=None, overall_percent=None,
                                files=[], verified_count=0, current_track=None)
        self.publish_job(request_id, job)
        def received(event):
            kind = event.get('event')
            uri = event.get('uri')
            if kind == 'manifest':
                tracks = event.get('tracks', [])
                if not isinstance(tracks, list): return
                manifest[:] = tracks
                metadata = event.get('metadata', {})
                updated = self.queue.update(job['id'], tracks=[{**t, 'state': 'preparing', 'files': []} for t in tracks],
                    track_count=len(tracks) or None, title=metadata.get('title') or job.get('title', ''),
                    artist=metadata.get('artist', ''), artwork_url=metadata.get('artwork_url') or job.get('artwork_url'), metadata_source='zotify')
                self.publish_job(request_id, updated)
            elif kind in ('track_output', 'track_skip') and uri:
                claim = claims.setdefault(uri, dict(paths=[], skipped=False, downloaded=False))
                claim['paths'] = list(dict.fromkeys(claim['paths'] + event.get('paths', [])))
                claim['downloaded'] |= event.get('downloaded', False)
                claim['skipped'] = (claim['skipped'] or kind == 'track_skip') and not claim['downloaded']
                if claim['downloaded']: claim.pop('reason', None)
                if kind == 'track_skip': claim['reason'] = redact(event.get('reason', 'Skipped by Zotify'))
                if event.get('downloaded') or kind == 'track_skip':
                    for raw in event.get('paths', []):
                        path = Path(raw).expanduser().resolve()
                        if path.is_relative_to(root) and path.is_file() and not self.cancelled.is_set(): verify_path(path)
                progress[uri] = 1.0
                self.send(request_id, 'progress', job_id=job['id'], uri=uri, percent=None,
                          detail='Verifying saved output', overall_percent=self._overall(manifest, progress))
            elif kind in ('track_state', 'track_progress', 'text_progress'):
                state = 'downloading' if kind == 'track_progress' or event.get('state') == 'downloading' else 'preparing'
                percent = event.get('percent') if kind == 'track_progress' else None
                if kind != 'text_progress' and (state, uri) != persistent_phase[0]:
                    persistent_phase[0] = (state, uri)
                    self.queue.update(job['id'], state=state, current_track=event.get('title'))
                if uri and isinstance(percent, (int, float)): progress[uri] = min(1, max(0, percent / 100))
                self.send(request_id, 'progress', job_id=job['id'], uri=uri, state=state,
                          current_track=event.get('title') or next((t.get('title') for t in manifest if t.get('uri') == uri), None),
                          percent=percent, detail=redact(event.get('detail', '')),
                          overall_percent=self._overall(manifest, progress))
        self.event_handler = received
        code = -1
        try:
            code = self.run(request_id, worker_command('download', {'url': job['url'], 'settings': {'output': str(root), 'format': settings['format'], 'quality': settings['quality']}}))
        finally:
            # Validate even on errors/cancellation, keeping partial successes visible.
            verified = verify_outputs(root, before, manifest, claims, code, self.cancelled.is_set,
                self.operation_errors, probe=verify_path)
            final = self.queue.update(job['id'], **verified)
            self.publish_job(request_id, final)
        return final

    @staticmethod
    def _overall(manifest, progress):
        if not manifest: return None
        # 100% byte transfer is not the same as verified completion.
        return min(99, sum(progress.get(t.get('uri'), 0) for t in manifest) / len(manifest) * 100)

    def operation(self, request):
        request_id, action = request['id'], request['action']
        self.operation_errors = []
        self.auth_verified_this_run = False
        self.pending_auth = None
        self.current_action = action
        self.process_timeout = {'login': 240, 'auth_check': 45, 'metadata': 120, 'check': 60, 'repair': 300}.get(action)
        result = {}
        try:
            cli = cli_command()
            if action in ('login', 'auth_check'):
                if not cli: raise ValueError('Zotify is not installed')
                self.auth.update(state='checking', error=None, username=None, verified=False)
                self.send(request_id, 'authentication', authentication=dict(self.auth))
                code = self.run(request_id, worker_command(action, {}))
                if code != 0 or not self.auth_verified_this_run or self.cancelled.is_set():
                    self.auth.update(state='disconnected' if code == 3 or self.cancelled.is_set() else 'error',
                                     username=None, verified=False, error=self.auth.get('error') or 'Session verification was cancelled or did not complete.')
                    self.send(request_id, 'authentication', authentication=dict(self.auth))
                    raise RuntimeError(self.auth.get('error') or 'Spotify session was not verified')
                self.auth = self.pending_auth
                self.send(request_id, 'authentication', authentication=dict(self.auth))
            elif action == 'download':
                result['job'] = self.download(request_id, request)
            elif action == 'metadata':
                job = self.queue.get(request['job_id'])
                if not job: raise ValueError('Queue item not found')
                self.metadata(request_id, job)
            else:
                commands = []
                if action in ('check', 'repair') and os.environ.get('ZOTIFY_BUNDLED') == '1':
                    commands = [[runtime.bundled_python(), '-m', 'pip', 'check'], cli + ['--version'], ['ffmpeg', '-version'], ['ffprobe', '-version']]
                elif action == 'check':
                    if not cli: raise ValueError('Zotify is not installed')
                    commands = [[str(runtime.VENV / 'bin/python'), '-m', 'pip', 'check'], cli + ['--version'], ['ffmpeg', '-version'], ['ffprobe', '-version']]
                elif action == 'repair':
                    python = runtime.chosen_python()
                    if not python or not runtime.find_binary('git'): raise ValueError('Python 3.10+ and Git are required for source installation')
                    if not (runtime.VENV / 'bin/python').exists(): commands.append([python, '-m', 'venv', str(runtime.VENV)])
                    python = str(runtime.VENV / 'bin/python')
                    commands += [[python, '-m', 'pip', 'install', '--upgrade', runtime.INSTALL_URL], [python, '-m', 'pip', 'check'], [str(runtime.VENV / 'bin/zotify'), '--help']]
                elif action == 'install_ffmpeg':
                    brew = runtime.find_binary('brew')
                    if not brew: raise ValueError('Homebrew is not installed. The packaged app includes FFmpeg; use Verify instead.')
                    commands = [[brew, 'install', 'ffmpeg']]
                else: raise ValueError('Unknown operation')
                for args in commands:
                    if self.run(request_id, args) != 0: raise RuntimeError('Component failed; see Activity for sanitized details')
                if self.cancelled.is_set(): raise RuntimeError('Cancelled')
            response = dict(ok=True, action=action, data=self.status(), **result)
        except Exception as exc:
            if action == 'metadata' and request.get('job_id'):
                current = self.queue.get(request['job_id'])
                if current: self.publish_job(request_id, self.queue.update(current['id'], metadata_error=redact(exc)))
            if action == 'download' and self.active_job:
                job = self.queue.get(self.active_job)
                if job and job['state'] == 'queued':
                    failed = self.queue.update(job['id'], state='cancelled' if self.cancelled.is_set() else 'failed', error=redact(exc))
                    self.publish_job(request_id, failed)
            # UI requests/config errors contain no credential payloads; still redact.
            try: data = self.status()
            except Exception: data = dict(authentication=self.auth, queue=self.queue.list())
            response = dict(ok=False, action=action, error=redact(exc), data=data)
        finally:
            self.event_handler = None
            self.active_job = None
            self.current_action = None
            self.process_timeout = None
        with self.lock:
            self.operation_running = False
            self.send(request_id, 'result', **response)

    def enqueue_metadata(self, request_id, job):
        try:
            metadata = public_metadata(job['url'])
            current = self.queue.get(job['id'])
            if current and current.get('metadata_source') != 'zotify':
                self.publish_job(request_id, self.queue.update(job['id'], **metadata))
        except Exception:
            current = self.queue.get(job['id'])
            if current and not current.get('title'):
                self.publish_job(request_id, self.queue.update(job['id'], metadata_error='Public preview unavailable. Connect Spotify and fetch details; unknown fields are not guessed.'))

    def soulseek_operation(self, request):
        from soulseek import SoulseekManager, SoulseekError
        request_id = request.get('id', '')
        try:
            if self.soulseek is None:
                self.soulseek = SoulseekManager(lambda state: self.send('', 'soulseek', data=state))
            self.soulseek.handle(request, load_settings()['output'])
            self.send(request_id, 'result', ok=True, action=request['action'])
        except Exception as exc:
            detail = str(exc) if isinstance(exc, SoulseekError) else 'Soulseek could not start. Reconnect and try again.'
            self.send(request_id, 'result', ok=False, action=request['action'], error=detail)

    def handle(self, request):
        request_id = request.get('id', '')
        action = request.get('action')
        try:
            if isinstance(action, str) and action.startswith('soul_'):
                if self.soulseek_thread and self.soulseek_thread.is_alive():
                    raise RuntimeError('Another Soulseek operation is still running')
                self.soulseek_thread = threading.Thread(target=self.soulseek_operation, args=(request,), daemon=True)
                self.soulseek_thread.start()
            elif action == 'status': self.send(request_id, 'result', ok=True, action=action, data=self.status())
            elif action == 'save':
                runtime.save_preferences(validate_preferences(request.get('settings', {})), runtime.SETTINGS_FILE)
                self.send(request_id, 'result', ok=True, action=action, data=self.status())
            elif action == 'enqueue':
                job = self.queue.add(request.get('url', ''))
                self.publish_job(request_id, job)
                self.send(request_id, 'result', ok=True, action=action, data=self.status(), job=job)
                threading.Thread(target=self.enqueue_metadata, args=(request_id, job), daemon=True).start()
            elif action in ('retry', 'remove'):
                identifier = request['job_id']
                job = self.queue.get(identifier)
                if not job or job['state'] in ('preparing', 'downloading'): raise ValueError('Job is missing or still active')
                if action == 'remove': self.queue.remove(identifier)
                else:
                    self.publish_job(request_id, self.queue.update(identifier, state='queued', error=None, percent=None, overall_percent=None))
                self.send(request_id, 'result', ok=True, action=action, data=self.status())
            elif action == 'cancel':
                identifier = request.get('job_id')
                if identifier and identifier != self.active_job:
                    job = self.queue.get(identifier)
                    if job and job['state'] == 'queued':
                        self.publish_job(request_id, self.queue.update(identifier, state='cancelled', error='Cancelled before starting'))
                else: self.stop()
                self.send(request_id, 'result', ok=True, action=action)
            else:
                if self.operation_running: raise RuntimeError('Another operation is running')
                if not isinstance(request_id, str) or not request_id: raise ValueError('An operation id is required')
                self.cancelled.clear()
                self.operation_running = True
                self.worker = threading.Thread(target=self.operation, args=(request,), daemon=True)
                self.worker.start()
        except Exception as exc:
            self.send(request_id, 'result', ok=False, action=action, error=redact(exc))


def main():
    bridge = Bridge(lambda event: print(json.dumps(event), flush=True))
    # Refresh missing public previews on restart without opening authentication or media streams.
    missing = [job for job in bridge.queue.list() if not job.get('title')]
    def previews(jobs):
        for job in jobs: bridge.enqueue_metadata('public-preview', job)
    for jobs in (missing[::2], missing[1::2]):
        if jobs: threading.Thread(target=previews, args=(jobs,), daemon=True).start()
    try:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                if not isinstance(request, dict): raise ValueError('Expected an object')
                bridge.handle(request)
            except (ValueError, TypeError) as exc:
                bridge.send('', 'result', ok=False, error=redact(exc))
    finally:
        bridge.stop()
        if bridge.soulseek: bridge.soulseek.stop_event.set()
        if bridge.soulseek_thread: bridge.soulseek_thread.join(timeout=3)
        if bridge.soulseek: bridge.soulseek.close()
        if bridge.worker: bridge.worker.join(timeout=5)


if __name__ == '__main__':
    if '--login-worker' in sys.argv:
        from zotify_worker import run
        raise SystemExit(run('login', {}))
    main()
