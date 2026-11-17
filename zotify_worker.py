#!/usr/bin/env python3
"""Process-local instrumentation of the installed fork; no upstream files edited."""
import contextlib
import io
import json
import logging
import os
import re
from pathlib import Path
import sys
import threading
import time
import types
from urllib.parse import urlparse

from download_state import OutputParser, atomic_json, redact

_WRITE = sys.stdout
_LOCK = threading.Lock()


def emit(event, **values):
    with _LOCK:
        _WRITE.write('ZDESKTOP ' + json.dumps(dict(event=event, **values), ensure_ascii=True) + '\n')
        _WRITE.flush()


def verified_session(session, login_success):
    if session is None or not login_success() or not session.is_valid():
        raise RuntimeError('No verified Spotify session')
    username = session.username()
    return dict(state='connected', username=str(username) if username else None,
                verified=True, verified_at=time.time(), error=None)


def track_metadata(obj):
    album = getattr(obj, 'album', None)
    artists = getattr(obj, 'artists', None) or getattr(album, 'artists', None) or []
    return dict(uri=str(obj.uri), title=getattr(obj, 'name', '') or '',
                artist=', '.join(a.name for a in artists if a and getattr(a, 'name', None)),
                artwork_url=getattr(obj, 'image_url', None) or getattr(album, 'image_url', None))


def query_manifest(query, api):
    roots = [o for group in query.requested_objs for o in group]
    root = next((o for o in roots if o), None)
    if root is None or not getattr(root, 'name', None):
        raise ValueError('Spotify did not return a usable metadata root; title, artist and track count remain unknown.')
    tracks = []
    def visit(obj):
        if isinstance(obj, api.DLContent): tracks.append(track_metadata(obj)); return
        if obj is None:
            tracks.append(dict(uri=f'missing:{len(tracks)}', title='Unavailable track', artist='')); return
        children = list(getattr(obj, '_main_items', []))
        for child in children: visit(child)
        expected = obj._expected_items()
        if isinstance(expected, int) and expected > len(children):
            for _ in range(min(expected - len(children), 10000)):
                tracks.append(dict(uri=f'missing:{len(tracks)}', title='Unresolved track', artist=''))
    for root in roots: visit(root)
    if len(tracks) > 10000: raise ValueError('Playlist is too large for this queue version')
    root = next((o for o in roots if o), None)
    metadata = track_metadata(root) if root else dict(title='', artist='', artwork_url=None)
    if root and not metadata['artist'] and getattr(root, 'owner', None):
        metadata['artist'] = getattr(root.owner, 'display_name', '') or ''
    return metadata, tracks


def install_metadata_compatibility():
    # Fork 0.22.0 regularize_libre_md sets TYPE then pops it for albums.
    # Preserve the discriminator required by Content.parse_relatives.
    from zotify import api, metadata
    original = metadata.regularize_libre_md
    def regularize(content_type, response, uri):
        if response is None: return
        album_kind = response.get('type') or response.get('album_type')
        original(content_type, response, uri)
        if content_type is api.Album:
            response['type'] = 'album'
            if isinstance(album_kind, str) and album_kind.lower() in ('album', 'single', 'compilation'):
                response['album_type'] = album_kind.lower()
    metadata.regularize_libre_md = regularize


def install_download_hooks(api, Printer, Interface):
    current = {'uri': None}
    original_download = api.Query.download
    def query_download(query):
        metadata, tracks = query_manifest(query, api)
        emit('manifest', metadata=metadata, tracks=tracks)
        return original_download(query)
    api.Query.download = query_download
    original_mark = api.Content.mark_downloaded
    def marked(obj, ps=None, path=None):
        result = original_mark(obj, ps, path)
        if isinstance(obj, api.DLContent) and path:
            emit('track_output', uri=obj.uri, paths=[str(Path(path).resolve())], downloaded=False)
        return result
    api.Content.mark_downloaded = marked
    for cls in (api.Track, api.Episode):
        original_skip = cls.check_skippable
        def skipped(obj, ps, original=original_skip):
            result = original(obj, ps)
            if result:
                reason = 'Previously existing file or archive entry'
                if obj.is_local: reason = 'Local track excluded by Spotify'
                elif not obj.is_playable: reason = 'Track unavailable to this account'
                emit('track_skip', uri=obj.uri,
                     paths=[str(Path(p).resolve()) for p in obj._real_filepaths.values()], reason=reason)
            return result
        cls.check_skippable = skipped
        original_track_download = cls.download
        def download(obj, ps, original=original_track_download):
            current['uri'] = obj.uri
            emit('track_state', uri=obj.uri, title=getattr(obj, 'name', ''), state='preparing')
            return original(obj, ps)
        cls.download = download
    original_complete = Interface.dl_complete
    def complete(obj, path, elapsed, converted):
        emit('track_output', uri=obj.uri, paths=[str(Path(path).resolve())], downloaded=True)
        return original_complete(obj, path, elapsed, converted)
    Interface.dl_complete = staticmethod(complete)
    original_status = api.DLContent.set_dl_status
    def status(obj, text):
        emit('track_state', uri=obj.uri, title=getattr(obj, 'name', ''),
             state='downloading' if text == 'Downloading Stream' else 'preparing', detail=text)
        return original_status(obj, text)
    api.DLContent.set_dl_status = status
    original_pbar = Printer.pbar
    def pbar(*args, **kwargs):
        bar = original_pbar(*args, **kwargs)
        if kwargs.get('unit') == 'B':
            original_update = bar.update
            last = [0.0]
            def update(n=1):
                result = original_update(n)
                now = time.monotonic()
                if now - last[0] >= .2 or bar.total and bar.n >= bar.total:
                    last[0] = now
                    emit('track_progress', uri=current['uri'], downloaded_bytes=bar.n,
                         total_bytes=bar.total, percent=(min(100, bar.n / bar.total * 100) if bar.total else None))
                return result
            bar.update = update
        return bar
    Printer.pbar = staticmethod(pbar)


def prefer_accesspoints(endpoints, attempted):
    # Only choose endpoints returned by Spotify's own resolver; avoid repeating a refused one.
    candidates = [p for p in endpoints if isinstance(p, str) and re.fullmatch(r'[A-Za-z0-9.-]+:[0-9]+', p)]
    if not candidates: raise ConnectionError('Spotify returned no usable access points')
    available = [p for p in candidates if p not in attempted] or candidates
    chosen = sorted(available, key=lambda p: (not p.endswith(':443'), p))[0]
    attempted.add(chosen)
    return chosen


class ForkOutput:
    def __init__(self, enabled):
        self.parser = OutputParser()
        self.enabled = enabled
    def write(self, text):
        if self.enabled:
            for event in self.parser.feed(text):
                if event.get('event') in ('text_progress', 'diagnostic'):
                    emit(event.pop('event'), **event)
        return len(text)
    def flush(self): pass
    def isatty(self): return False


def run(mode, payload):
    os.umask(0o077)
    logging.disable(sys.maxsize)  # Upstream debug logging can contain credential data.
    from zotify.config import Zotify, LoginHandler, LogHandler, Printer, PrintChannel, SCOPES
    from zotify.__main__ import main
    from librespot.oauth import OAuth
    from librespot.core import ApResolver
    attempted_accesspoints = set()
    def accesspoint():
        pool = ApResolver.request('accesspoint').get('accesspoint', [])
        return prefer_accesspoints(pool, attempted_accesspoints)
    ApResolver.get_random_accesspoint = staticmethod(accesspoint)
    authenticated = [False]
    # Never let saved DEBUG settings create a credential-bearing upstream log/config dump.
    Zotify.CONFIG.debug = classmethod(lambda cls: False)
    LogHandler.start_logger = classmethod(lambda cls, launch: logging.getLogger('zotify.desktop.silent'))
    LogHandler.kill_logger = classmethod(lambda cls: None)
    Printer.logger = staticmethod(lambda *args, **kwargs: None)
    def printed(channel, message, *args, **kwargs):
        text = str(message)
        if mode in ('login', 'auth_check'):
            # OAuth links are emitted directly below; raw auth diagnostics are suppressed.
            return
        if channel in (PrintChannel.ERROR, PrintChannel.WARNING):
            emit('diagnostic', severity='error' if channel == PrintChannel.ERROR else 'warning', text=redact(text))
    Printer.new_print = staticmethod(printed)
    def oauth(client_id):
        address = Zotify.CONFIG.get_oauth_address()
        if address not in ('127.0.0.1', 'localhost', '::1'):
            raise RuntimeError('OAuth redirect must be a loopback address')
        redirect = f'http://{address}:{Zotify.CONFIG.get_oauth_port()}/login'
        def authorize(url):
            parsed = urlparse(url)
            if parsed.scheme != 'https' or parsed.hostname != 'accounts.spotify.com':
                raise RuntimeError('Unexpected authorization host')
            emit('authorization', url=url)
        return OAuth(client_id, redirect, authorize).set_scopes(SCOPES).set_listen_all(False).set_timeout(180)
    LoginHandler.create_oauth = staticmethod(oauth)
    original_saved_login = LoginHandler.attempt_login
    if mode != 'login':
        # Background session checks and metadata must never launch a browser.
        def saved_only(cls, args):
            try:
                cls.login5_cred_login(cls.get_creds_from_file(Zotify.CONFIG.get_credentials_location()))
                if Zotify.CONFIG.permit_client_api():
                    cls.oauth_cred_login(cls.get_creds_from_file(Zotify.CONFIG.get_api_credentials_location()))
            except OSError as exc:
                # The original login loop retries only if attempt_login returns normally.
                cls.SESSION = None
                emit('diagnostic', severity='warning', text=f'Spotify connection attempt failed ({type(exc).__name__}); retrying according to the existing retry settings.')
        LoginHandler.attempt_login = classmethod(saved_only)
    def save_credentials(cls):
        if mode != 'login' or not Zotify.CONFIG.get_save_credentials(): return
        verified_session(cls.SESSION, cls.login_success)
        atomic_json(Path(Zotify.CONFIG.get_credentials_location()), cls.SESSION.credentials())
        if cls.OAUTH:
            import tempfile
            target = Path(Zotify.CONFIG.get_api_credentials_location())
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.oauth-', dir=target.parent)
            os.close(fd)
            try:
                cls.OAUTH.save_creds(temporary)
                os.chmod(temporary, 0o600)
                os.replace(temporary, target)
            finally:
                if os.path.exists(temporary): os.unlink(temporary)
    LoginHandler.save_credentials = classmethod(save_credentials)
    original_boot = Zotify.boot
    def boot(cls, args):
        original_boot(args)
        auth = verified_session(cls.SESSION, LoginHandler.login_success)
        authenticated[0] = True
        emit('auth', **auth)
        if mode in ('metadata', 'download'): install_metadata_compatibility()
        if mode == 'download':
            if cls.CONFIG.test_mode(): emit('diagnostic', severity='error', text='Upstream TEST_MODE is enabled. Zotify will not save audio; this setting was preserved.')
            from zotify import api
            from zotify.termoutput import Interface
            install_download_hooks(api, Printer, Interface)
    Zotify.boot = classmethod(boot)
    if mode in ('login', 'auth_check', 'metadata'):
        menu = types.ModuleType('zotify.app')
        def client(args, modes):
            if mode == 'metadata':
                from zotify import api
                query = api.Query(Zotify.DATETIME_LAUNCH).request(payload['url'])
                query.parse_query_metadata(query.fetch_query_metadata())
                metadata, tracks = query_manifest(query, api)
                emit('manifest', metadata=metadata, tracks=tracks)
        menu.client = client
        sys.modules['zotify.app'] = menu
    # Do not create default upstream configuration merely to inspect connection state.
    if mode != 'login' and not (Zotify.CONFIG._default_path() / 'config.json').is_file():
        emit('auth', state='disconnected', username=None, verified=False, error='No saved configuration. Sign in first.')
        return 3
    settings = payload.get('settings', {})
    flags = ['--print-splash', 'False', '--standard-interface', 'False']
    if mode == 'download':
        flags += [payload['url'], '--root-path', settings['output'], '--root-podcast-path', settings['output'], '--codec', settings['format'],
                  '--download-quality', settings['quality'].replace('-', '_'), '--print-download-progress', 'True']
    sys.argv = ['zotify', *flags]
    try:
        # Raw tqdm, HTTP library errors and exceptions never bypass the structured channel.
        with contextlib.redirect_stdout(ForkOutput(mode == 'download')), contextlib.redirect_stderr(ForkOutput(mode == 'download')):
            main()
        return 0 if authenticated[0] else 3
    except (Exception, SystemExit) as exc:
        if not authenticated[0]:
            emit('auth', state=('disconnected' if mode != 'login' and (isinstance(exc, SystemExit) or 'missing' in str(exc).lower() or 'no verified' in str(exc).lower()) else 'error'), username=None, verified=False,
                 error='Spotify session could not be verified. Check browser authorization, saved credentials, network access and the callback port.')
        emit('diagnostic', severity='error', text=f'Upstream {mode} stopped ({type(exc).__name__}); no success was inferred from its exit status.')
        return 1
    finally:
        if Zotify.SESSION is not None:
            try: Zotify.SESSION.close()
            except Exception: pass


if __name__ == '__main__':
    try:
        raise SystemExit(run(sys.argv[1], json.loads(sys.argv[2])))
    except Exception:
        # Do not serialize arbitrary exception reprs or tracebacks from auth libraries.
        emit('diagnostic', severity='error', text='The upstream adapter could not initialize. Verify the installed fork and configuration.')
        raise SystemExit(1)
