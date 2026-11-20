"""Package a verified self-contained WinUI folder, excluding build/test leftovers."""
import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = ('Zotify.exe', 'Zotify.dll', 'resources.pri', 'python/python.exe',
            'backend/backend.py', 'bin/ffmpeg.exe', 'bin/ffprobe.exe', 'soulseek/slskd.exe')
EXCLUDED_DIRS = {'__pycache__', 'UI-backups', 'profile', 'logs', '.git'}
EXCLUDED_FILES = {'smoke.json', 'settings.json', 'credentials.json', 'queue.json',
                  'tk-queue.json', 'cd-project.json', 'Zotify-GUI.exe'}

def package(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.is_relative_to(source):
        raise ValueError('Archive destination must be outside the application folder')
    for name in REQUIRED:
        if not (source / name).is_file():
            raise ValueError('Incomplete application: ' + name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError('Archive already exists; choose a new output path')
    pending = destination.with_suffix('.zip.partial')
    try:
        with zipfile.ZipFile(pending, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for file in sorted(source.rglob('*')):
                rel = file.relative_to(source)
                if file.is_symlink():
                    raise ValueError('Unexpected symbolic link: ' + str(rel))
                if not file.is_file() or any(part in EXCLUDED_DIRS for part in rel.parts):
                    continue
                if file.name in EXCLUDED_FILES or file.suffix.lower() in {'.pyc', '.pdb', '.log', '.update'}:
                    continue
                archive.write(file, Path('Zotify-Windows') / rel)
            archive.writestr('Zotify-Windows/START HERE.txt',
                'Zotify for Windows x64\n\n'
                'Extract the COMPLETE ZIP first, then open Zotify.exe.\n'
                'Keep the whole folder together. Move it anywhere you can read and run files.\n'
                'Python, .NET, FFmpeg and the download engines are included.\n'
                'No installer, administrator rights or developer tools are required.\n\n'
                'Preferences, sign-in and queue data stay in your user profile, outside this folder.\n'
                'For an update, extract into a new folder and open the new Zotify.exe.\n'
                'Burn audio CD supports blank CD-R/RW and requires a compatible writer.\n'
                'The app is unsigned; Windows may show a security prompt.\n')
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)
    with destination.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    destination.with_suffix('.zip.sha256').write_text(digest + '  ' + destination.name + '\n')
    return destination

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(package(args.source, args.destination))

