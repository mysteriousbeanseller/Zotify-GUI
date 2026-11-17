"""Managed, loopback-only slskd adapter for the native desktop application.

API contracts are pinned to the bundled slskd 0.26.2 source. Credentials arrive
through the private stdin bridge, are passed to the child environment, and are
never written to preferences, queue history, command arguments or diagnostics.
"""
import copy
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

import runtime
from download_state import probe_audio

AUDIO_EXTENSIONS = {'.mp3', '.flac', '.wav', '.ogg', '.opus', '.m4a', '.aac', '.aiff', '.aif', '.alac', '.wma'}
TERMINAL = {'completed', 'skipped', 'failed', 'cancelled'}


class SoulseekError(RuntimeError):
    def __init__(self, message, http_status=None):
        super().__init__(message)
        self.http_status = http_status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def result_files(responses):
    """Keep peer identity and exact remote path. Locked files cannot be queued."""
    results = []
    seen = set()
    for response in responses:
        username = response.get('username', '')
        if not isinstance(username, str) or not username:
            continue
        for file in response.get('files', []):
            filename = file.get('filename', '')
            if not isinstance(filename, str) or PureWindowsPath(filename).suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            if file.get('isLocked') or not isinstance(file.get('size'), int) or file['size'] <= 0:
                continue
            identifier = hashlib.sha256((username + '\0' + filename).encode()).hexdigest()
            if identifier in seen:
                continue
            seen.add(identifier)
            results.append(dict(id=identifier, username=username, filename=filename,
                                title=PureWindowsPath(filename).name, size=file['size'],
                                format=PureWindowsPath(filename).suffix[1:].upper(),
                                bitrate=file.get('bitRate'), duration=file.get('length'),
                                free_slot=bool(response.get('hasFreeUploadSlot')),
                                queue_length=response.get('queueLength', 0)))
    return sorted(results, key=lambda r: (not r['free_slot'], r['queue_length'], r['title'].lower()))[:1000]


def verified_file(job, probe=None):
    """Each batch owns a unique directory. Require exact size and decodable audio."""
    probe = probe or (lambda path: probe_audio(path, runtime.find_ffprobe()))
    directory = Path(job['directory']).resolve()
    if not directory.is_dir():
        return None
    name = PureWindowsPath(job['filename']).name
    for candidate in directory.rglob('*'):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(directory) or candidate.name != name:
            continue
        if candidate.stat().st_size == job['size'] and probe(candidate):
            return str(resolved)
    return None


def transfer_state(transfer):
    state = str(transfer.get('state', '')).lower()
    if 'succeeded' in state:
        return 'verifying'
    if 'cancelled' in state:
        return 'cancelled'
    if any(word in state for word in ('errored', 'rejected', 'timedout', 'aborted')):
        return 'failed'
    if 'inprogress' in state:
        return 'downloading'
    return 'queued'


class SoulseekManager:
    def __init__(self, emit, home=None, engine=None):
        self.emit = emit
        self.home = Path(home or runtime.APP_HOME / 'Soulseek')
        resources = Path(os.environ.get('ZOTIFY_RESOURCE_ROOT', Path(__file__).parent))
        engine_name = 'slskd.exe' if os.name == 'nt' else 'slskd'
        directory = 'soulseek' if os.environ.get('ZOTIFY_BUNDLED') == '1' else 'vendor/slskd'
        self.engine = Path(engine) if engine else resources / directory / engine_name
        self.lock = threading.RLock()
        self.action_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.proc = None
        self.port = None
        self.api_key = None
        self.username = None
        self.connection = 'disconnected'
        self.error = None
        self.search_id = None
        self.search_state = 'idle'
        self.results = []
        self.jobs = []
        self.output = None
        self.account = None
        account_file = self.home / 'account.json'
        if account_file.exists():
            self.account = json.loads(account_file.read_text()).get('username')
        self.connect_started = None
        self.thread = None
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        history = self.home / 'queue.json'
        if history.exists():
            data = json.loads(history.read_text())
            if not isinstance(data, list):
                raise SoulseekError('Soulseek queue could not be read. The original file was preserved.')
            self.jobs = data
            for job in self.jobs:
                if job['state'] not in TERMINAL:
                    job.update(state='queued', detail='Waiting for Soulseek connection', percent=None)

    def save(self):
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, path = tempfile.mkstemp(prefix='.queue-', dir=self.home)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(self.jobs, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.home / 'queue.json')
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(dict(engine_available=self.engine.is_file(), running=self.proc is not None and self.proc.poll() is None,
                                      state=self.connection, username=self.username if self.connection == 'connected' else None,
                                      error=self.error, search_state=self.search_state,
                                      results=self.results, transfers=self.jobs))

    def publish(self):
        self.emit(self.snapshot())

    def api(self, method, path, payload=None):
        if not self.proc or self.proc.poll() is not None:
            raise SoulseekError('The bundled Soulseek engine is stopped. Connect again.')
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(f'http://127.0.0.1:{self.port}/api/v0/{path}', data=data, method=method,
                          headers={'X-API-Key': self.api_key, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=5) as response:
                body = response.read(24_000_000)
                return json.loads(body) if body else None
        except HTTPError as exc:
            # Engine responses may contain credentials or remote peer content. Do not echo bodies.
            raise SoulseekError(f'Soulseek engine request failed (HTTP {exc.code}).', http_status=exc.code) from None
        except (URLError, OSError, ValueError):
            raise SoulseekError('The bundled Soulseek engine could not be reached. Reconnect and try again.') from None

    def start(self, output, username=None, password=None):
        if self.proc and self.proc.poll() is None:
            if username is None:
                return
            if any(job['state'] not in TERMINAL for job in self.jobs) and username not in (self.username, self.account):
                raise SoulseekError('Disconnect before changing Soulseek accounts while transfers are pending.')
            self.stop_engine()
        if not self.engine.is_file():
            raise SoulseekError('The bundled Intel Soulseek engine is missing. Reinstall this application.')
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.home.chmod(0o700)
        # Keep all durable engine state separate from Spotify and any other Soulseek client.
        config = self.home / 'managed.yml'
        config.write_text('shares:\n  directories: []\nremote_configuration: false\nremote_file_management: false\n')
        config.chmod(0o600)
        pending = next((job for job in self.jobs if job['state'] not in TERMINAL), None)
        self.output = Path(pending['directory']).parent if pending else Path(output).expanduser().resolve() / 'Soulseek'
        self.output.mkdir(parents=True, exist_ok=True)
        incomplete = self.home / 'incomplete'
        incomplete.mkdir(exist_ok=True)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            self.port = listener.getsockname()[1]
        with socket.socket() as listener:
            listener.bind(('0.0.0.0', 0))
            peer_port = listener.getsockname()[1]
        self.api_key = secrets.token_urlsafe(40)
        env = {key: value for key, value in os.environ.items() if not key.startswith('SLSKD_')}
        env.update(SLSKD_API_KEY=self.api_key, SLSKD_PASSWORD=secrets.token_urlsafe(40),
                   SLSKD_JWT_KEY=secrets.token_urlsafe(40),
                   DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(self.home / 'runtime'),
                   DOTNET_USE_POLLING_FILE_WATCHER='1')
        if username is not None:
            env.update(SLSKD_SLSK_USERNAME=username, SLSKD_SLSK_PASSWORD=password)
        args = [str(self.engine), '--app-dir', str(self.home / 'engine'), '--config', str(config),
                '--instance-name', 'zotify-' + hashlib.sha256(str(self.home).encode()).hexdigest()[:16],
                '--headless', '--no-connect', '--no-https', '--http-ip-address', '127.0.0.1',
                '--http-port', str(self.port), '--no-disk-logger', '--no-version-check',
                '--no-config-watch', '--no-share-scan', '--downloads', str(self.output), '--incomplete', str(incomplete),
                '--slsk-listen-port', str(peer_port)]
        self.proc = subprocess.Popen(args, cwd=self.engine.parent, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **runtime.subprocess_options())
        self.username = username
        self.connection = 'starting'
        self.error = None
        self.publish()
        deadline = time.monotonic() + 30
        startup_error = 'The engine did not open its local API.'
        while time.monotonic() < deadline and not self.stop_event.is_set():
            if self.proc.poll() is not None:
                raise SoulseekError(f'The bundled Soulseek engine exited during startup ({self.proc.returncode}).')
            try:
                self.api('GET', 'server')
                break
            except SoulseekError as exc:
                startup_error = str(exc)
                self.stop_event.wait(0.2)
        else:
            self.stop_engine()
            raise SoulseekError('The bundled Soulseek engine did not become ready within 30 seconds. ' + startup_error)
        self.connection = 'disconnected'
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.monitor, daemon=True)
            self.thread.start()

    def connect(self, output, username, password):
        if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
            raise SoulseekError('Enter your Soulseek username and password.')
        self.start(output, username.strip(), password)
        self.api('PUT', 'server')
        self.connection = 'connecting'
        self.connect_started = time.monotonic()
        self.error = None

    def begin_search(self, text):
        if self.connection != 'connected':
            raise SoulseekError('Connect to Soulseek before searching.')
        if not isinstance(text, str) or not 3 <= len(text.strip()) <= 250:
            raise SoulseekError('Enter a search between 3 and 250 characters.')
        if self.search_id and self.search_state == 'searching':
            self.api('PUT', 'searches/' + self.search_id)
        result = self.api('POST', 'searches', dict(searchText=text.strip(), searchTimeout=20000,
                                                  fileLimit=2000, responseLimit=100, filterResponses=True))
        self.search_id = str(uuid.UUID(result['id']))
        self.results = []
        self.search_state = 'searching'

    def enqueue(self, result_id):
        if self.connection != 'connected':
            raise SoulseekError('Connect to Soulseek before downloading.')
        result = next((r for r in self.results if r['id'] == result_id), None)
        if not result:
            raise SoulseekError('This search result has expired. Search again.')
        if any(j['result_id'] == result_id and j['state'] not in {'failed', 'cancelled'} for j in self.jobs):
            raise SoulseekError('This file is already in your Soulseek transfers.')
        identifier = str(uuid.uuid4())
        job = dict(id=identifier, result_id=result_id, username=result['username'], filename=result['filename'],
                   title=result['title'], size=result['size'], directory=str(self.output / identifier),
                   state='queued', percent=None, bytes_transferred=0, speed=0, saved_path=None,
                   detail='Submitting to Soulseek', transfer_id=None, batch_id=identifier)
        self.jobs.append(job)
        self.save()  # Persist the operation identity before issuing a remote side effect.
        self.submit(job)

    def submit(self, job):
        try:
            response = self.api('POST', 'transfers/downloads/batches',
                                dict(id=job['batch_id'], username=job['username'],
                                     files=[dict(filename=job['filename'], size=job['size'])],
                                     options=dict(destination=Path(job['directory']).name, externalId=job['id'])))
            failures = response.get('failures', [])
            transfers = (response.get('batch') or {}).get('transfers') or []
            if failures or not transfers:
                raise SoulseekError('The peer did not accept the transfer. Check availability and retry.')
            job.update(transfer_id=transfers[0]['id'], detail='Waiting for peer')
        except SoulseekError as exc:
            # Keep the batch identity: a lost HTTP response may still have enqueued it.
            job.update(state='failed', detail=str(exc))
            raise
        finally:
            self.save()

    def update_transfer(self, job, transfer):
        state = transfer_state(transfer)
        received = max(0, int(transfer.get('bytesTransferred') or 0))
        job.update(bytes_transferred=received, speed=max(0, float(transfer.get('averageSpeed') or 0)),
                   percent=min(100, received / job['size'] * 100) if job['size'] else None)
        if state == 'verifying':
            path = verified_file(job)
            if path:
                job.update(state='completed', saved_path=path, percent=100, detail='Audio file verified')
            else:
                started = job.setdefault('verification_started', time.time())
                job.update(state='verifying', saved_path=None, detail='Verifying the saved audio file')
                if time.time() - started > 20:
                    job.update(state='failed', detail='Soulseek reported success, but a matching playable output file could not be verified.')
        else:
            job.update(state=state, detail={'queued': 'Waiting for peer', 'downloading': 'Receiving from peer',
                                          'cancelled': 'Cancelled', 'failed': 'Transfer failed. The peer may be offline or unavailable.'}[state])

    def refresh(self):
        server = self.api('GET', 'server')
        if server.get('isLoggedIn') is True:
            self.connection = 'connected'
            self.username = server.get('username') or self.username
            self.error = None
            if self.account != self.username:
                self.account = self.username
                (self.home / 'account.json').write_text(json.dumps({'username': self.account}))
        elif self.connect_started is not None:
            self.connection = 'connecting'
            if time.monotonic() - self.connect_started > 35:
                self.connection = 'error'
                self.error = 'Soulseek sign-in could not be verified. Check your credentials and network, then reconnect.'
        else:
            self.connection = 'disconnected'
        if self.search_id and self.search_state == 'searching':
            result = self.api('GET', f'searches/{self.search_id}?includeResponses=true')
            self.results = result_files(result.get('responses', []))
            if result.get('isComplete') is True:
                self.search_state = 'completed'
        changed = False
        for job in self.jobs:
            if job['state'] in TERMINAL:
                continue
            if not job.get('transfer_id'):
                # Recover a pending request after a restart or a lost enqueue response.
                try:
                    batch = self.api('GET', 'transfers/downloads/batches/' + job['batch_id'])
                    transfers = batch.get('transfers') or []
                    if transfers:
                        job['transfer_id'] = transfers[0]['id']
                    else:
                        job.update(state='failed', detail='No tracked transfer was found. Retry this file.')
                except SoulseekError as exc:
                    if exc.http_status != 404:
                        raise
                    job.update(state='failed', detail='The transfer could not be recovered. Retry this file.')
                changed = True
            if job.get('transfer_id'):
                transfer = self.api('GET', 'transfers/downloads/' + quote(job['username'], safe='') + '/' + str(uuid.UUID(job['transfer_id'])))
                self.update_transfer(job, transfer)
                changed = True
        if changed:
            self.save()

    def cancel(self, identifier):
        job = next((j for j in self.jobs if j['id'] == identifier), None)
        if not job or job['state'] in TERMINAL:
            raise SoulseekError('This transfer is no longer active.')
        if not job.get('transfer_id'):
            raise SoulseekError('Refresh this transfer before cancelling it.')
        self.api('DELETE', 'transfers/downloads/' + quote(job['username'], safe='') + '/' + str(uuid.UUID(job['transfer_id'])))
        job.update(state='cancelling', detail='Waiting for cancellation confirmation')
        self.save()

    def retry(self, identifier):
        job = next((j for j in self.jobs if j['id'] == identifier), None)
        if not job or job['state'] not in {'failed', 'cancelled'}:
            raise SoulseekError('Choose a failed or cancelled transfer to retry.')
        if self.connection != 'connected':
            raise SoulseekError('Connect to Soulseek before retrying.')
        path = verified_file(job)
        if path:
            job.update(state='skipped', saved_path=path, percent=100, detail='Existing audio file verified')
            self.save()
            return
        # Recover an uncertain enqueue before creating a second batch.
        try:
            batch = self.api('GET', 'transfers/downloads/batches/' + job['batch_id'])
        except SoulseekError as exc:
            if exc.http_status != 404:
                raise
            batch = None
        transfers = (batch or {}).get('transfers') or []
        if transfers and transfer_state(transfers[0]) not in {'failed', 'cancelled'}:
            job.update(transfer_id=transfers[0]['id'], state='queued', detail='Recovered existing transfer')
            self.save()
            return
        job.pop('verification_started', None)
        job.update(batch_id=str(uuid.uuid4()), transfer_id=None, state='queued', percent=None, saved_path=None)
        self.submit(job)

    def monitor(self):
        while not self.stop_event.wait(2):
            if not self.action_lock.acquire(blocking=False):
                continue
            try:
                with self.lock:
                    if self.proc:
                        self.refresh()
                        self.publish()
            except SoulseekError as exc:
                self.connection = 'error'
                self.error = str(exc)
                self.publish()
            finally:
                self.action_lock.release()

    def handle(self, request, output):
        with self.action_lock, self.lock:
            action = request['action']
            try:
                if action == 'soul_status':
                    if self.proc:
                        self.refresh()
                elif action == 'soul_start':
                    self.start(output)
                elif action == 'soul_connect':
                    self.connect(output, request.get('username'), request.get('password'))
                elif action == 'soul_disconnect':
                    self.stop_engine()
                elif action == 'soul_search':
                    self.begin_search(request.get('query'))
                elif action == 'soul_stop_search':
                    if self.search_id and self.search_state == 'searching':
                        self.api('PUT', 'searches/' + self.search_id)
                    self.search_state = 'cancelled'
                elif action == 'soul_download':
                    self.enqueue(request.get('result_id'))
                elif action == 'soul_cancel':
                    self.cancel(request.get('job_id'))
                elif action == 'soul_retry':
                    self.retry(request.get('job_id'))
                else:
                    raise SoulseekError('Unknown Soulseek action')
                self.publish()
            except (SoulseekError, OSError, ValueError, KeyError, TypeError) as exc:
                detail = str(exc) if isinstance(exc, SoulseekError) else 'Soulseek operation failed. Reconnect and try again.'
                self.error = detail
                if action in {'soul_start', 'soul_connect'}:
                    self.connection = 'error'
                self.publish()
                raise SoulseekError(detail) from None

    def stop_engine(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
        self.proc = None
        self.api_key = None
        self.username = None
        self.connection = 'disconnected'
        self.connect_started = None
        self.search_state = 'idle'
        self.search_id = None
        self.error = None
        for job in self.jobs:
            if job['state'] not in TERMINAL:
                job.update(state='queued', detail='Waiting for Soulseek connection', percent=None)
        if self.jobs:
            self.save()

    def close(self):
        self.stop_event.set()
        with self.action_lock, self.lock:
            self.stop_engine()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
