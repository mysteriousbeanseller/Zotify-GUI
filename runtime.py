"""Dependency discovery shared by source launches and the macOS bundle."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

APP_HOME = (Path.home() / 'Library/Application Support/Zotify Desktop'
            if sys.platform == 'darwin' else Path.home() / '.zotify-desktop')
if os.environ.get('ZOTIFY_APP_HOME'):
    APP_HOME = Path(os.environ['ZOTIFY_APP_HOME'])
VENV = APP_HOME / 'venv'
SETTINGS_FILE = APP_HOME / 'settings.json'
REPOSITORY = 'https://github.com/Googolplexed0/zotify'
INSTALL_URL = 'git+' + REPOSITORY + '.git'


def bundled_python():
    executable = Path(sys.executable)
    if os.name == 'nt' and executable.name.lower() == 'pythonw.exe':
        executable = executable.with_name('python.exe')
    return str(executable)


def subprocess_options():
    return {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def binary_dirs():
    bundled = Path(os.environ.get('ZOTIFY_RESOURCE_ROOT', getattr(sys, '_MEIPASS', Path(__file__).parent))) / 'bin'
    return [str(bundled), str(APP_HOME / 'bin'), str(Path.home() / '.local/bin'),
            str(Path.home() / 'bin'), '/usr/local/bin', '/opt/homebrew/bin',
            '/opt/local/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin']


def find_binary(name):
    for directory in dict.fromkeys(os.environ.get('PATH', '').split(os.pathsep) + binary_dirs()):
        if not directory:
            continue
        candidate = shutil.which(name, path=directory)
        if candidate:
            return candidate
    return None


def working_media_tool(path, name):
    if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
        return False
    try:
        result = subprocess.run([str(path), '-version'], capture_output=True, text=True,
                                errors='replace', timeout=5, **subprocess_options())
        return result.returncode == 0 and f'{name} version' in result.stdout.lower()
    except (OSError, subprocess.SubprocessError):
        return False


def working_ffmpeg(path):
    return working_media_tool(path, 'ffmpeg')


def find_ffmpeg(settings=None):
    bundled = Path(os.environ.get('ZOTIFY_RESOURCE_ROOT', Path(__file__).parent)) / ('bin/ffmpeg.exe' if os.name == 'nt' else 'bin/ffmpeg')
    candidates = ([str(bundled)] if os.environ.get('ZOTIFY_BUNDLED') == '1' else [])
    candidates += [(settings or {}).get('ffmpeg_path'), os.environ.get('ZOTIFY_FFMPEG')]
    candidates += [str(Path(d) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')) for d in binary_dirs()]
    candidates += [str(Path(d) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')) for d in os.environ.get('PATH', '').split(os.pathsep) if d]
    if sys.platform == 'darwin':
        # Some desktop apps ship a usable FFmpeg even when no shell install exists.
        for apps in (Path('/Applications'), Path.home() / 'Applications'):
            candidates += [str(p) for p in apps.glob('*.app/Contents/MacOS/ffmpeg')]
    return next((str(p) for p in dict.fromkeys(candidates) if working_ffmpeg(p)), None)


def find_ffprobe(settings=None):
    ffmpeg = find_ffmpeg(settings)
    candidates = [str(Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe'))] if ffmpeg else []
    candidates += [str(Path(d) / ('ffprobe.exe' if os.name == 'nt' else 'ffprobe')) for d in binary_dirs()]
    candidates += [find_binary('ffprobe')]
    return next((str(p) for p in dict.fromkeys(candidates) if working_media_tool(p, 'ffprobe')), None)


def command_env(settings=None):
    env = os.environ.copy()
    ffmpeg = find_ffmpeg(settings)
    ffprobe = find_ffprobe(settings)
    dirs = ([str(Path(ffmpeg).parent)] if ffmpeg else [])
    dirs += ([str(Path(ffprobe).parent)] if ffprobe else []) + [str(VENV / 'bin')]
    dirs += binary_dirs() + env.get('PATH', '').split(os.pathsep)
    env['PATH'] = os.pathsep.join(dict.fromkeys(d for d in dirs if d))
    env['PYTHONUNBUFFERED'] = '1'
    return env


def chosen_python():
    candidates = [find_binary('python3.11'), find_binary('python3.12')]
    if not getattr(sys, 'frozen', False):
        candidates.append(sys.executable)
    candidates += [str(Path('/Library/Frameworks/Python.framework/Versions') / v / 'bin/python3')
                   for v in ('3.11', '3.12', '3.13', '3.14')]
    candidates += [find_binary('python3')]
    for candidate in dict.fromkeys(candidates):
        if not candidate:
            continue
        try:
            result = subprocess.run([candidate, '-c',
                'import sys,venv,ensurepip;print(sys.version_info.major,sys.version_info.minor)'],
                capture_output=True, text=True, timeout=5)
            major, minor = map(int, result.stdout.strip().split())
            if result.returncode == 0 and major == 3 and minor >= 10:
                return candidate
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None


def save_preferences(settings, path=SETTINGS_FILE):
    """Merge unknown keys and replace atomically; never overwrite malformed data."""
    existing = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(existing, dict):
        raise ValueError('Settings must contain a JSON object')
    existing.update(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.settings-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(existing, stream, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return existing


def queue_args(executable, url, settings):
    return [*executable, url, '--root-path', str(Path(settings['output']).expanduser()),
            '--codec', settings['format'], '--download-quality',
            settings['quality'].replace('-', '_')]
