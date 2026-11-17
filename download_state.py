"""Persistent jobs, streaming CLI parsing, and evidence-based output verification."""
import codecs
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlparse
import uuid

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

ACTIVE = {'preparing', 'downloading'}
TERMINAL = {'completed', 'skipped', 'failed', 'cancelled'}
AUDIO = {'.ogg', '.oga', '.mp3', '.m4a', '.aac', '.opus', '.flac', '.wav', '.aiff', '.mp4'}
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))')


def redact(text):
    text = ANSI.sub('', str(text))
    text = re.sub(r'(https?://)[^/\s@]+@', r'\1[redacted]@', text)
    # OAuth authorization URLs go only to the dedicated in-memory UI event.
    text = re.sub(r'https?://[^\s<>\"\']+', lambda m: m[0].split('?')[0] + ('?[redacted]' if '?' in m[0] else ''), text)
    if re.search(r'(?i)(access_token|refresh_token|code_verifier|client_secret|password|auth_data|authorization\s*[:=]|credentials[\"\']?\s*[:=])', text):
        return '[Sensitive authentication diagnostic omitted]'
    text = re.sub(r'(?i)\bBearer\s+\S+', 'Bearer [redacted]', text)
    text = re.sub(r'(?i)(\btoken\s*[:=]\s*)\S+', r'\1[redacted]', text)
    return text[:4000]


def classify_url(text):
    if not isinstance(text, str): raise ValueError('Paste a Spotify URL')
    parsed = urlparse(text.strip())
    if parsed.scheme != 'https' or parsed.netloc.lower() != 'open.spotify.com':
        raise ValueError('Use an https://open.spotify.com song, album or playlist URL')
    match = re.fullmatch(r'/(?:intl-[a-zA-Z-]+/)?(track|album|playlist)/([A-Za-z0-9]{22})/?', parsed.path)
    if not match: raise ValueError('A Spotify song, album or playlist link must contain its full 22-character ID')
    kind, identifier = match.groups()
    return dict(url=f'https://open.spotify.com/{kind}/{identifier}', item_type='song' if kind == 'track' else kind,
                spotify_type=kind, spotify_id=identifier)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


class QueueStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        # A previous process may have died while working. Never resurrect success.
        if self.path.exists():
            with self.transaction() as jobs:
                for job in jobs:
                    if job['state'] in ACTIVE:
                        job.update(state='failed', error='Interrupted during the last run. Existing files were kept; retry to verify them.', percent=None)
                    elif job['state'] == 'completed':
                        if not job.get('files'):
                            job.update(state='failed', error='No saved-file verification evidence was retained. Retry to verify outputs.')
                        for saved in job.get('files', []):
                            path = Path(saved['path'])
                            try:
                                stat = path.stat()
                                unchanged = stat.st_size > 0 and path.resolve().is_relative_to(Path(job['destination']).resolve())
                                unchanged &= stat.st_size == saved.get('size', stat.st_size) and stat.st_mtime_ns == saved.get('mtime_ns', stat.st_mtime_ns)
                            except (OSError, KeyError): unchanged = False
                            if not unchanged:
                                job.update(state='failed', error='A previously verified output is missing or changed. Retry to verify the destination again.')
                                break

    def _read(self):
        if not self.path.exists(): return []
        document = json.loads(self.path.read_text())
        if document.get('version') != 1 or not isinstance(document.get('jobs'), list):
            raise ValueError('Unrecognized queue file; it was preserved')
        return document['jobs']

    @contextlib.contextmanager
    def transaction(self):
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
            with os.fdopen(fd, 'r+b') as lock:
                if os.name == 'nt':
                    if os.fstat(lock.fileno()).st_size == 0:
                        lock.write(b'\0')
                        lock.flush()
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    jobs = self._read()
                    yield jobs
                    atomic_json(self.path, dict(version=1, jobs=jobs))
                finally:
                    if os.name == 'nt':
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def list(self):
        with self.lock: return self._read()

    def get(self, identifier):
        return next((j for j in self.list() if j['id'] == identifier), None)

    def add(self, url):
        classified = classify_url(url)
        job = dict(id=str(uuid.uuid4()), **classified, title='', artist='', artwork_url=None,
                   track_count=1 if classified['item_type'] == 'song' else None,
                   state='queued', tracks=[], files=[], error=None, metadata_error=None,
                   percent=None, overall_percent=None, current_track=None, created_at=time.time(), attempts=0)
        with self.transaction() as jobs: jobs.append(job)
        return job

    def update(self, identifier, **changes):
        with self.transaction() as jobs:
            job = next((j for j in jobs if j['id'] == identifier), None)
            if job is None: raise ValueError('Queue item no longer exists')
            job.update(changes, updated_at=time.time())
            return dict(job)

    def remove(self, identifier):
        with self.transaction() as jobs:
            job = next((j for j in jobs if j['id'] == identifier), None)
            if job and job['state'] in ACTIVE: raise ValueError('Cancel an active job before removing it')
            jobs[:] = [j for j in jobs if j['id'] != identifier]


class OutputParser:
    """Split both stdout/stderr CR updates and newlines, including split UTF-8/ANSI."""
    def __init__(self):
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.buffer = ''

    def feed(self, chunk, final=False):
        self.buffer += self.decoder.decode(chunk, final=final) if isinstance(chunk, bytes) else chunk
        parts = re.split(r'[\r\n]', self.buffer)
        self.buffer = '' if final else parts.pop()
        if len(self.buffer) > 8_000_000:
            self.buffer = ''
            return [dict(event='diagnostic', severity='error', text='Upstream output exceeded the parser limit; completion cannot be verified.')]
        events = []
        for part in parts:
            line = ANSI.sub('', part).strip()
            if not line: continue
            if line.startswith('ZDESKTOP '):
                try:
                    payload = json.loads(line[9:])
                    if isinstance(payload, dict): events.append(payload)
                    continue
                except ValueError: pass
            # Supported fork text is secondary evidence, never completion proof.
            event = dict(event='log', text=redact(line))
            match = re.search(r'^(.*?):\s*(\d{1,3})%\|.*?\|\s*([^\[]+)', line)
            if match:
                event = dict(event='text_progress', title=redact(match[1]), percent=min(100, int(match[2])), detail=redact(match[3]))
            elif re.search(r'(?i)FAILED|UNEXPECTED ERROR|ALL LOGIN ATTEMPTS UNSUCCESSFUL|Traceback|ERROR:', line):
                event = dict(event='diagnostic', severity='error', text=redact(line))
            elif 'DOWNLOADED:' in line:
                match = re.search(r'DOWNLOADED:\s*"([^"]+)"', line)
                event = dict(event='output_claim', path=match[1] if match else None, skipped=False)
            elif 'FILE ALREADY EXISTS' in line or 'DOWNLOADED PREVIOUSLY' in line:
                event = dict(event='skip_notice', text=redact(line))
            events.append(event)
        return events


def snapshot(root):
    root = Path(root).resolve()
    result = {}
    if not root.is_dir(): return result
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(directory) / d).is_symlink()]
        for name in files:
            path = Path(directory) / name
            if path.suffix.lower() not in AUDIO or path.is_symlink(): continue
            try:
                stat = path.stat()
                result[str(path.resolve())] = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
            except OSError: continue
    return result


def probe_audio(path, ffprobe):
    try:
        result = subprocess.run([str(ffprobe), '-v', 'error', '-count_packets', '-show_entries', 'stream=codec_type,nb_read_packets:format=duration',
                                 '-of', 'json', str(path)], capture_output=True, text=True, timeout=10,
                                **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
        data = json.loads(result.stdout)
        return result.returncode == 0 and any(s.get('codec_type') == 'audio' and str(s.get('nb_read_packets', '')).isdigit() and int(s['nb_read_packets']) > 0 for s in data.get('streams', []))
    except (OSError, ValueError, subprocess.SubprocessError): return False


def verify_outputs(root, before, manifest, claims, returncode, cancelled=False, errors=None, probe=None):
    """Only attributed, readable audio inside the selected destination counts."""
    root = Path(root).resolve()
    cancel_requested = cancelled if callable(cancelled) else lambda: cancelled
    after = snapshot(root)
    outcomes, files, checked = [], {}, {}
    for index, track in enumerate(manifest or []):
        uri = track.get('uri', f'missing:{index}')
        evidence = claims.get(uri, {})
        valid, rejected = [], []
        for raw in evidence.get('paths', []):
            path = Path(raw).expanduser()
            if not path.is_absolute(): path = root / path
            path = path.resolve()
            key = str(path)
            if not path.is_relative_to(root):
                rejected.append('Upstream output is outside the configured destination: ' + key); continue
            if key not in after or after[key][0] <= 0:
                rejected.append('Claimed output is missing, empty or not a supported audio file: ' + key); continue
            if key not in checked: checked[key] = bool(probe(path)) if probe else False
            if not checked[key]: rejected.append('FFprobe could not verify audio packets in: ' + key)
            if checked[key]:
                valid.append(key)
                files[key] = dict(path=key, existed_before=key in before, changed=before.get(key) != after[key], size=after[key][0], mtime_ns=after[key][1])
        skipped = evidence.get('skipped', False) or (bool(valid) and all(before.get(p) == after.get(p) for p in valid))
        state = 'skipped' if skipped else 'completed'
        reason = evidence.get('reason')
        if not valid:
            state = 'skipped' if skipped else 'failed'
            reason = '; '.join(rejected) or reason or 'No attributed, valid audio file was found inside the configured destination.'
        outcomes.append({**track, 'state': state, 'files': valid, 'error': reason if state != 'completed' else None})
    accounted = sum(bool(t['files']) for t in outcomes)
    missing = len(outcomes) - accounted
    all_skipped = bool(outcomes) and all(t['state'] == 'skipped' for t in outcomes)
    error = None
    if cancel_requested():
        state, error = 'cancelled', f'Cancelled. {accounted} of {len(outcomes)} track outputs verified; saved files were kept.'
    elif returncode != 0:
        state, error = 'failed', f'Zotify exited with code {returncode}. {accounted} of {len(outcomes)} outputs verified.'
    elif not outcomes:
        state, error = 'failed', 'Zotify produced no track manifest or verifiable outputs. Exit code 0 is not download completion.'
    elif errors:
        state, error = 'failed', 'Zotify reported errors: ' + '; '.join(redact(e) for e in errors[-3:])
    elif all_skipped:
        state = 'skipped'
        error = f'All {len(outcomes)} tracks were skipped; {accounted} existing outputs verified.'
    elif missing:
        state, error = 'failed', f'Partial result: {accounted} of {len(outcomes)} track outputs verified; {missing} missing or skipped without a file.'
    else:
        state = 'completed'
    return dict(state=state, tracks=outcomes, files=list(files.values()), error=error,
                verified_count=accounted, track_count=len(outcomes) or None,
                percent=None, overall_percent=100 if state == 'completed' else None,
                current_track=None, verified_at=time.time())
