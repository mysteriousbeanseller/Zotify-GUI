"""Build the WinUI front end over an existing, working portable Zotify runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent


def run(args, **kwargs):
    print('Running:', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True, **kwargs)


def download(url, target):
    if not url.startswith('https://'):
        raise ValueError('Only HTTPS downloads are supported')
    with urllib.request.urlopen(url, timeout=90) as response, target.open('wb') as stream:
        shutil.copyfileobj(response, stream)


def find_runtime(explicit=None):
    choices = [Path(explicit)] if explicit else [ROOT / 'dist/Zotify-GUI-Windows',
        ROOT.parent / 'Zotify-GUI/dist/Zotify-GUI-Windows',
        Path.home() / 'Downloads/Zotify-GUI/dist/Zotify-GUI-Windows']
    required = ['python/python.exe', 'backend/backend.py', 'bin/ffmpeg.exe', 'bin/ffprobe.exe', 'soulseek/slskd.exe']
    for path in choices:
        if all((path / name).is_file() for name in required):
            return path.resolve()
    raise RuntimeError('Could not find your built app. Run Build-WinUI.cmd "C:\\path\\to\\Zotify-GUI-Windows" with the full existing application folder.')


def sdk():
    local = ROOT / 'build-tools/dotnet'
    candidates = [local / 'dotnet.exe']
    installed = shutil.which('dotnet')
    if installed:
        candidates.append(Path(installed))
    for candidate in candidates:
        if candidate.is_file():
            result = subprocess.run([str(candidate), '--list-sdks'], capture_output=True, text=True)
            if result.returncode == 0 and any(line.startswith('8.0.') for line in result.stdout.splitlines()):
                return candidate
    print('Downloading the official .NET 8 SDK into build-tools (no system installation).', flush=True)
    with urllib.request.urlopen('https://dotnetcli.blob.core.windows.net/dotnet/release-metadata/8.0/releases.json', timeout=60) as response:
        metadata = json.load(response)
    version = metadata['latest-sdk']
    release_sdk = next(item for release in metadata['releases'] for item in release.get('sdks', [release['sdk']]) if item['version'] == version)
    archive = next(item for item in release_sdk['files'] if item['rid'] == 'win-x64' and item['url'].endswith('.zip'))
    local.mkdir(parents=True, exist_ok=True)
    target = local.parent / 'dotnet-sdk.zip'
    download(archive['url'], target)
    with target.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha512').hexdigest()
    if digest.lower() != archive['hash'].lower():
        raise ValueError('Official SDK SHA-512 verification failed')
    with zipfile.ZipFile(target) as package:
        if any(not (local / name).resolve().is_relative_to(local.resolve()) for name in package.namelist()):
            raise ValueError('Unsafe SDK archive path')
        package.extractall(local)
    (local.parent / 'sdk-provenance.json').write_text(json.dumps(dict(version=version, url=archive['url'], sha512=digest), indent=2))
    return local / 'dotnet.exe'


def build(runtime_path=None):
    if sys.platform != 'win32':
        raise RuntimeError('Build on Windows x64.')
    source = find_runtime(runtime_path)
    destination = ROOT / 'dist/Zotify-WinUI-Windows'
    if source == destination.resolve() or destination.resolve().is_relative_to(source):
        raise ValueError('The new app must be separate from the existing app.')
    dotnet = sdk()
    env = os.environ.copy()
    env.update(DOTNET_ROOT=str(dotnet.parent), DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1',
               NUGET_PACKAGES=str(ROOT / 'build-tools/nuget'))
    run([dotnet, 'run', '--project', ROOT / 'native-windows-tests/ProtocolTests.csproj', '-c', 'Release', '--', source], env=env)
    with tempfile.TemporaryDirectory(prefix='zotify-winui-') as temporary:
        published = Path(temporary) / 'published'
        run([dotnet, 'publish', ROOT / 'native-windows/Zotify.WinUI.csproj', '-c', 'Release', '-r', 'win-x64',
             '--self-contained', 'true', '-p:Platform=x64', '-o', published], env=env)
        if not (published / 'resources.pri').is_file():
            raise RuntimeError('WinUI resource index resources.pri is missing. EnableMsixTooling must be true.')
        # Stage in a new directory so a failed build never damages either working app.
        staged = ROOT / 'dist' / ('winui-stage-' + os.urandom(4).hex())
        shutil.copytree(source, staged)
        shutil.copytree(published, staged, dirs_exist_ok=True)
        if not (staged / 'Zotify.exe').is_file():
            raise RuntimeError('Native executable was not produced')
        shutil.copy2(ROOT / 'WINUI-README.md', staged / 'WinUI Read Me.md')
        profile = Path(temporary) / 'profile'
        report = Path(temporary) / 'smoke.json'
        check_env = env.copy()
        check_env['ZOTIFY_APP_HOME'] = str(profile)
        run([staged / 'Zotify.exe', '--smoke-test', report], env=check_env, timeout=90)
        result = json.loads(report.read_text(encoding='utf-8-sig'))
        if not result or not all(result.values()):
            raise RuntimeError('WinUI launch or backend smoke test failed')
        # Preserve the prior output instead of deleting it on an update.
        if destination.exists():
            previous = destination.with_name(destination.name + '-previous-' + os.urandom(4).hex())
            destination.rename(previous)
        staged.rename(destination)
        shutil.copy2(report, ROOT / 'dist/winui-smoke.json')
    print('\nBUILD VERIFIED. Open:\n' + str(destination / 'Zotify.exe'), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', help='Path to the existing Zotify-GUI-Windows application folder')
    args = parser.parse_args()
    try:
        build(args.runtime)
    except Exception as exc:
        print('\nBuild stopped: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)

