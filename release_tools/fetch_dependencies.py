"""Fetch pinned upstream runtime archives for reproducible desktop builds."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
SLSKD = '0.26.2'
FFMPEG = '7.1.1-7'
ASSETS = {
    'macos': {
        'slskd': ('https://github.com/slskd/slskd/releases/download/0.26.2/slskd-0.26.2-osx-x64.zip', '1df5c0cbe3b44dd6fae78f2461b5dd3353930a3c5b4128a8309d63b6bd435d95'),
        'ffmpeg': ('https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v7.1.1-7/jellyfin-ffmpeg_7.1.1-7_portable_mac64-gpl.tar.xz', '747397349e8596d562ce4533e102f37725106e3b289c1ac3cf79a1e891da80ba'),
    },
    'windows': {
        'slskd': ('https://github.com/slskd/slskd/releases/download/0.26.2/slskd-0.26.2-win-x64.zip', 'ffe186ecbedce15bf19b6a690c6213c669f34acc793ef53aa92390a5cd9c48f0'),
        'ffmpeg': ('https://github.com/jellyfin/jellyfin-ffmpeg/releases/download/v7.1.1-7/jellyfin-ffmpeg_7.1.1-7_portable_win64-clang-gpl.zip', '6a5904b518d8aa96c999742559ea93207af2a0da883fdbad6a2af49ab6098fd9'),
    },
}
SOURCES = {
    'slskd-source-0.26.2.zip': 'https://github.com/slskd/slskd/archive/refs/tags/0.26.2.zip',
    'jellyfin-ffmpeg-source-7.1.1-7.zip': 'https://github.com/jellyfin/jellyfin-ffmpeg/archive/refs/tags/v7.1.1-7.zip',
    'zotify-source-7051fdb.zip': 'https://github.com/Googolplexed0/zotify/archive/7051fdb5084f1e5c9cf042b8c8cefa639df71fb5.zip',
    'librespot-source-01abfc8.zip': 'https://github.com/Googolplexed0/librespot-python/archive/01abfc8ad012dbc40e90417e640faaf271ea2f98.zip',
}


def download(url, target, expected=None):
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        pending = target.with_name(target.name + '.partial')
        subprocess.run(['curl', '--fail', '--location', '--silent', '--show-error', '--retry', '3',
                        '--proto', '=https', '--output', str(pending), url], check=True)
        pending.replace(target)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    if expected and digest != expected:
        raise ValueError('Upstream checksum mismatch for ' + target.name)
    return digest


def extract(archive, destination):
    destination.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as package:
            if any(not (destination / name).resolve().is_relative_to(destination.resolve()) for name in package.namelist()):
                raise ValueError('Archive contains an unsafe path')
            package.extractall(destination)
    else:
        with tarfile.open(archive) as package:
            package.extractall(destination, filter='data')


def fetch(platform):
    vendor = ROOT / 'vendor'
    cache = vendor / 'archives'
    ledger = {}
    for name, (url, digest) in ASSETS[platform].items():
        suffix = '.zip' if url.endswith('.zip') else '.tar.xz'
        archive = cache / (name + '-' + platform + suffix)
        ledger[name] = dict(url=url, sha256=download(url, archive, digest))
        destination = vendor / ('slskd' if name == 'slskd' else 'ffmpeg-package')
        if destination.exists():
            shutil.rmtree(destination)
        extract(archive, destination)
    media = vendor / 'media'
    media.mkdir(exist_ok=True)
    names = {'ffmpeg', 'ffprobe', 'ffmpeg.exe', 'ffprobe.exe'}
    for path in (vendor / 'ffmpeg-package').rglob('*'):
        if path.is_file() and (path.name in names or path.suffix.lower() == '.dll'):
            target = media / path.name
            shutil.copy2(path, target)
            if platform == 'macos':
                target.chmod(0o755)
    engine = vendor / 'slskd' / ('slskd.exe' if platform == 'windows' else 'slskd')
    if not engine.exists():
        raise ValueError('Expected upstream engine was not found')
    if platform == 'macos':
        engine.chmod(0o755)
    for filename, url in SOURCES.items():
        path = vendor / 'sources' / filename
        ledger[filename] = dict(url=url, sha256=download(url, path))
    shutil.copy2(vendor / 'sources/slskd-source-0.26.2.zip', vendor / 'slskd-source-0.26.2.zip')
    (vendor / 'slskd/provenance.json').write_text(json.dumps(ledger['slskd'], indent=2))
    (vendor / 'dependency-manifest.json').write_text(json.dumps(ledger, indent=2) + '\n')
    print('Verified pinned ' + platform + ' runtime archives and collected source archives')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('platform', choices=ASSETS)
    fetch(parser.parse_args().platform)
