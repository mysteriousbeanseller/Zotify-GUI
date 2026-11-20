"""Archive and relocate a complete Intel .app, preserving its signed bundle."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
from build_native import bundle_environment
from release_tools.package_dmg import inspect_app

def package(app, destination):
    app, destination = Path(app).resolve(), Path(destination).resolve()
    inspect_app(app)
    if destination.exists():
        raise ValueError('Output already exists; choose a new archive path')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='zotify-portable-') as directory:
        directory = Path(directory)
        candidate = directory / 'portable.zip'
        subprocess.run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', str(app), str(candidate)], check=True)
        extracted = directory / 'relocated'
        subprocess.run(['ditto', '-x', '-k', str(candidate), str(extracted)], check=True)
        relocated = extracted / app.name
        inspect_app(relocated)
        resources = relocated / 'Contents/Resources'
        env = bundle_environment(resources)
        env['ZOTIFY_APP_HOME'] = str(directory / 'profile')
        subprocess.run([str(resources / 'python/bin/python3'), '-c', 'import ssl,zotify,librespot; print("Relocated portable runtime passed")'], env=env, check=True)
        for tool in ('ffmpeg', 'ffprobe'):
            subprocess.run([str(resources / 'bin' / tool), '-version'], env=env, check=True, stdout=subprocess.DEVNULL)
        shutil.copy2(candidate, destination)
    with destination.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    destination.with_suffix('.zip.sha256').write_text(digest + '  ' + destination.name + '\n')
    return destination

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(package(args.app, args.destination))

