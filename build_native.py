#!/usr/bin/env python3
"""Offline Intel app assembly using a verified, installed Python and fork."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
FRAMEWORK = Path('/Library/Frameworks/Python.framework/Versions/3.11')
MAGICS = {b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca'}


def run(args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def dependencies(path):
    output = subprocess.check_output(['otool', '-L', str(path)], text=True)
    identities = subprocess.check_output(['otool', '-D', str(path)], text=True).splitlines()[1:]
    own_id = identities[0].strip() if identities else None
    return [line.strip().split(' (')[0] for line in output.splitlines()[1:]
            if line.strip() and line.strip().split(' (')[0] != own_id]


def is_macho(path):
    if not path.is_file(): return False
    with path.open('rb') as stream: return stream.read(4) in MAGICS


def bundle_environment(resources):
    env = os.environ.copy()
    for key in ('PYTHONPATH', 'VIRTUAL_ENV', 'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH', 'TCL_LIBRARY', 'TK_LIBRARY'):
        env.pop(key, None)
    env.update(PYTHONHOME=str(resources / 'python'), PYTHONNOUSERSITE='1',
               PYTHONDONTWRITEBYTECODE='1', ZOTIFY_BUNDLED='1',
               ZOTIFY_RESOURCE_ROOT=str(resources), PATH=str(resources / 'bin') + ':/usr/bin:/bin',
               SSL_CERT_FILE=str(resources / 'python/lib/python3.11/site-packages/certifi/cacert.pem'))
    return env


def assemble(ffmpeg, packages, compile_native=True, interface='swiftui', icon=None):
    from runtime import working_ffmpeg, working_media_tool
    if icon is not None:
        from release_tools.make_icon import validate_icns
        validate_icns(icon)
    if not working_ffmpeg(ffmpeg): raise ValueError('FFmpeg failed its executable check')
    if 'x86_64' not in subprocess.check_output(['lipo', '-archs', str(ffmpeg)], text=True):
        raise ValueError('Intel FFmpeg is required')
    if any(not d.startswith(('/usr/lib/', '/System/Library/')) for d in dependencies(ffmpeg)):
        raise ValueError('Use FFmpeg with only system dylib dependencies')
    ffprobe = ffmpeg.with_name('ffprobe')
    if not working_media_tool(ffprobe, 'ffprobe'):
        raise ValueError('A working ffprobe executable must sit alongside ffmpeg')
    if 'x86_64' not in subprocess.check_output(['lipo', '-archs', str(ffprobe)], text=True):
        raise ValueError('Intel FFprobe is required')
    if any(not d.startswith(('/usr/lib/', '/System/Library/')) for d in dependencies(ffprobe)):
        raise ValueError('Use FFprobe with only system dylib dependencies')
    provenance = json.loads((packages / 'zotify-0.22.0.dist-info/direct_url.json').read_text())
    if provenance.get('url', '').removesuffix('.git') != 'https://github.com/Googolplexed0/zotify':
        raise ValueError('The installed backend is not the requested Googolplexed0 fork')
    if compile_native and interface == 'swiftui':
        run([sys.executable, ROOT / 'native/build_swift.py'])
    app_name = 'Zotify Desktop' if interface == 'swiftui' else 'Zotify Desktop Tk'
    final_app = ROOT / ('dist/' + app_name + '.app')
    app = ROOT / ('dist/.native-staging/' + app_name + '.app')
    if app.exists():
        shutil.rmtree(app)  # Disposable, incomplete build staging only.
    contents = app / 'Contents'
    resources = contents / 'Resources'
    prefix = resources / 'python'
    (contents / 'MacOS').mkdir(parents=True)
    (prefix / 'bin').mkdir(parents=True)
    (prefix / 'lib').mkdir()
    (resources / 'backend').mkdir()
    (resources / 'bin').mkdir()
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', 'test', 'tests', 'idlelib', 'turtledemo')
    shutil.copytree(FRAMEWORK / 'lib/python3.11', prefix / 'lib/python3.11', ignore=ignore)
    target_packages = prefix / 'lib/python3.11/site-packages'
    shutil.copytree(packages, target_packages, dirs_exist_ok=True, ignore=ignore)
    shutil.copy2(FRAMEWORK / 'Python', prefix / 'lib/Python')
    shutil.copy2(FRAMEWORK / 'Resources/Python.app/Contents/MacOS/Python', prefix / 'bin/python3')
    for file in (FRAMEWORK / 'lib').glob('*.dylib'):
        if file.is_symlink(): continue
        shutil.copy2(file, prefix / 'lib' / file.name)
    for name in ('tcl8.6', 'tk8.6', 'tcl8'):
        shutil.copytree(FRAMEWORK / 'lib' / name, prefix / 'lib' / name, ignore=ignore)
    for name in ('app.py', 'runtime.py', 'backend.py', 'download_state.py', 'zotify_worker.py', 'soulseek.py'):
        shutil.copy2(ROOT / name, resources / 'backend' / name)
    shutil.copy2(ffmpeg, resources / 'bin/ffmpeg')
    shutil.copy2(ffprobe, resources / 'bin/ffprobe')
    engine = ROOT / 'vendor/slskd/slskd'
    if not engine.is_file() or subprocess.check_output(['lipo', '-archs', str(engine)], text=True).split() != ['x86_64']:
        raise ValueError('The pinned Intel Soulseek engine is required')
    if any(not dependency.startswith(('/usr/lib/', '/System/Library/')) for dependency in dependencies(engine)):
        raise ValueError('Soulseek engine requires an unbundled native dependency')
    shutil.copytree(ROOT / 'vendor/slskd', resources / 'soulseek')
    (resources / 'soulseek/slskd').chmod(0o755)
    shutil.copy2(ROOT / 'vendor/slskd-source-0.26.2.zip', resources / 'soulseek-source-0.26.2.zip')
    run(['codesign', '--force', '--sign', '-', '--timestamp=none', resources / 'soulseek/slskd'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if icon is not None: shutil.copy2(icon, resources / 'Zotify.icns')
    if interface == 'swiftui':
        shutil.copy2(ROOT / 'native/ZotifyDesktop', contents / 'MacOS/Zotify Desktop')
    else:
        launcher = contents / 'MacOS/Zotify Desktop'
        launcher.write_text(tk_launcher())
        launcher.chmod(0o755)
    (resources / 'build-provenance.json').write_text(json.dumps(dict(
        zotify=provenance, python='3.11.9', architecture='x86_64',
        ffmpeg_source=str(ffmpeg), distribution='local development build'), indent=2))
    (resources / 'THIRD_PARTY_NOTICES.txt').write_text(
        'Local development build. Python 3.11 (PSF), Tcl/Tk (BSD-style), and the installed\n'
        'Googolplexed0 Zotify fork and its dependencies retain their installed license metadata.\n'
        'FFmpeg was copied locally from the supplied executable. Its -version output lists\n'
        'its build configuration. Audit all licenses and source obligations before redistribution.\n'
        'Soulseek connectivity uses slskd 0.26.2, Copyright JP Dillingham and contributors,\n'
        'AGPL-3.0 with additional terms. See soulseek/LICENSE and soulseek-source-0.26.2.zip.\n')
    # Relocate every native Python extension/dylib; no system framework install needed.
    machos = [p for p in prefix.rglob('*') if not p.is_symlink() and is_macho(p)]
    original_prefix = str(FRAMEWORK) + '/'
    for file in machos:
        changes = ['-id', '@loader_path/' + file.name] if file.suffix == '.dylib' or file.name == 'Python' else []
        for dependency in dependencies(file):
            if dependency.startswith(original_prefix):
                suffix = dependency[len(original_prefix):]
                target = prefix / ('lib/Python' if suffix == 'Python' else suffix)
                if not target.exists(): raise ValueError(f'Missing dependency {target}')
                relative = os.path.relpath(target, file.parent)
                changes += ['-change', dependency, '@loader_path/' + relative]
            elif dependency.startswith('/') and not dependency.startswith(('/usr/lib/', '/System/Library/')):
                raise ValueError(f'External dependency in {file}: {dependency}')
        if changes:
            run(['install_name_tool', *changes, file], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run(['codesign', '--force', '--sign', '-', '--timestamp=none', file], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for file in machos:
        for dependency in dependencies(file):
            if dependency.startswith('/') and not dependency.startswith(('/usr/lib/', '/System/Library/')):
                raise ValueError(f'Unrelocated dependency: {dependency}')
    with (contents / 'Info.plist').open('wb') as stream:
        plistlib.dump({'CFBundleExecutable': 'Zotify Desktop', 'CFBundleIdentifier': 'local.zotify.desktop.native' if interface == 'swiftui' else 'local.zotify.desktop.tk',
                      'CFBundleName': 'Zotify Desktop', 'CFBundleDisplayName': 'Zotify Desktop',
                      'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': (ROOT / 'VERSION').read_text().strip(),
                      'CFBundleVersion': '8', 'CFBundleSupportedPlatforms': ['MacOSX'],
                      **({'CFBundleIconFile': 'Zotify.icns'} if icon is not None else {}),
                      'LSMinimumSystemVersion': '14.0', 'NSHighResolutionCapable': True}, stream)
    run(['codesign', '--force', '--deep', '--sign', '-', '--timestamp=none', app], stdout=subprocess.DEVNULL)
    python = prefix / 'bin/python3'
    env = bundle_environment(resources)
    run([python, '-c', 'import ssl,tkinter,zotify,librespot; print("Embedded imports passed")'], env=env)
    # The embedded bundle intentionally omits pip's build-time dependencies. A
    # copied pip can also mix versions with the framework installation; import
    # checks above and the clean build environment's pip check are the release
    # validation boundary.
    run([python, '-m', 'zotify', '--version'], env=env)
    run([resources / 'bin/ffmpeg', '-version'], env=env, stdout=subprocess.DEVNULL)
    run([resources / 'bin/ffprobe', '-version'], env=env, stdout=subprocess.DEVNULL)
    if final_app.exists():
        from datetime import datetime
        final_app.rename(ROOT / ('dist/' + app_name + '.backup-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.app'))
    app.rename(final_app)
    app = final_app
    print('Built self-contained Intel app:', app)
    return app


def tk_launcher():
    return r'''#!/bin/bash
set -e
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export PYTHONHOME="$RES/python" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export ZOTIFY_BUNDLED=1 ZOTIFY_RESOURCE_ROOT="$RES"
export TCL_LIBRARY="$RES/python/lib/tcl8.6" TK_LIBRARY="$RES/python/lib/tk8.6"
export SSL_CERT_FILE="$RES/python/lib/python3.11/site-packages/certifi/cacert.pem"
unset PYTHONPATH VIRTUAL_ENV DYLD_LIBRARY_PATH DYLD_FRAMEWORK_PATH
exec "$RES/python/bin/python3" "$RES/backend/app.py"
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ffmpeg', type=Path, required=True)
    parser.add_argument('--packages', type=Path, default=Path.home() / 'Library/Application Support/Zotify Desktop/venv/lib/python3.11/site-packages')
    parser.add_argument('--interface', choices=['swiftui', 'tk'], default='swiftui')
    parser.add_argument('--icon', type=Path, default=ROOT / 'assets/Zotify.icns')
    parser.add_argument('--skip-compile', action='store_true')
    args = parser.parse_args()
    if not args.icon.is_file(): parser.error('Icon file is missing; run release_tools/make_icon.py first')
    assemble(args.ffmpeg.resolve(), args.packages.resolve(), not args.skip_compile, args.interface, args.icon.resolve() if args.icon.exists() else None)


if __name__ == '__main__': main()

