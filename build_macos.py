#!/usr/bin/env python3
"""Build an Intel bundle with Python, Tk, Zotify, and a supplied FFmpeg."""
import argparse
import os
from pathlib import Path
import platform
import subprocess
import sys

from runtime import INSTALL_URL, working_ffmpeg


def run(args):
    subprocess.run([str(a) for a in args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ffmpeg', required=True, type=Path,
                        help='Redistributable Intel/universal FFmpeg executable')
    args = parser.parse_args()
    if sys.platform != 'darwin' or platform.machine() != 'x86_64':
        parser.error('Run with an Intel x86_64 Python on macOS (Rosetta is acceptable).')
    ffmpeg = args.ffmpeg.expanduser().resolve()
    if not working_ffmpeg(ffmpeg):
        parser.error('FFmpeg must pass its -version check.')
    arches = subprocess.check_output(['lipo', '-archs', str(ffmpeg)], text=True)
    if 'x86_64' not in arches.split():
        parser.error('FFmpeg must include x86_64.')
    # External dylibs would make the result depend on the build machine.
    links = subprocess.check_output(['otool', '-L', str(ffmpeg)], text=True).splitlines()[1:]
    external = [line.strip().split(' (')[0] for line in links
                if not line.strip().startswith(('/usr/lib/', '/System/Library/'))]
    if external:
        parser.error('Use self-contained FFmpeg; non-system dylibs: ' + ', '.join(external))
    root = Path(__file__).resolve().parent
    os.chdir(root)
    build_env = root / '.build-venv'
    python = build_env / 'bin/python'
    if not python.exists():
        run([sys.executable, '-m', 'venv', build_env])
    run([python, '-m', 'pip', 'install', '--upgrade', 'pip', 'pyinstaller', INSTALL_URL])
    run([python, '-m', 'pip', 'check'])
    run([python, '-m', 'unittest', 'discover', '-s', 'tests', '-v'])
    run([python, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir',
         '--console', '--name', 'Zotify Desktop', '--target-arch', 'x86_64',
         '--osx-bundle-identifier', 'local.zotify.desktop',
         '--collect-all', 'zotify', '--collect-all', 'librespot',
         '--copy-metadata', 'zotify', '--add-binary', f'{ffmpeg}:bin', 'app.py'])
    # Console mode keeps CLI subprocess pipes/Terminal authentication usable.
    # Wrap the onedir executable in a normal Finder-launchable application.
    import plistlib
    import shutil
    bundle = root / 'dist/Zotify Desktop.app/Contents'
    if bundle.parent.exists():
        shutil.rmtree(bundle.parent)
    (bundle / 'MacOS').mkdir(parents=True)
    for item in (root / 'dist/Zotify Desktop').iterdir():
        target = bundle / 'MacOS' / item.name
        shutil.copytree(item, target, symlinks=True) if item.is_dir() else shutil.copy2(item, target)
    with (bundle / 'Info.plist').open('wb') as stream:
        plistlib.dump({'CFBundleExecutable': 'Zotify Desktop', 'CFBundleName': 'Zotify Desktop',
                      'CFBundleIdentifier': 'local.zotify.desktop', 'CFBundlePackageType': 'APPL',
                      'CFBundleShortVersionString': '0.2.0', 'LSMinimumSystemVersion': '10.15',
                      'NSHighResolutionCapable': True}, stream)
    executable = bundle / 'MacOS/Zotify Desktop'
    run([executable, '--zotify-cli', '--version'])
    run([executable, '--zotify-cli', '--help'])
    print('Built:', bundle.parent)
    print('Unsigned local build. Test GUI and authentication on a clean Intel Mac before distribution.')


if __name__ == '__main__':
    main()
