#!/usr/bin/env python3
"""Stage a self-contained macOS application and create a read-only installer DMG."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
from release_tools.clean_hfs import clean as clean_hfs


def inspect_app(app):
    app = Path(app).resolve()
    info = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    executable = app / 'Contents/MacOS' / info['CFBundleExecutable']
    if executable.read_bytes()[:4] != b'\xcf\xfa\xed\xfe':
        raise ValueError('Expected a native 64-bit Mach-O macOS executable, not a Windows PE/.exe')
    arches = subprocess.check_output(['lipo', '-archs', str(executable)], text=True).split()
    if arches != ['x86_64']: raise ValueError('Release entry point must target Intel x86_64')
    icon = info.get('CFBundleIconFile')
    if not icon or not (app / 'Contents/Resources' / icon).is_file():
        raise ValueError('The application must contain the supplied .icns and CFBundleIconFile')
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    return info


def stage(app, directory):
    app, directory = Path(app).resolve(), Path(directory).resolve()
    info = inspect_app(app)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / 'Zotify Desktop.app'
    shutil.copytree(app, target, symlinks=True)
    (directory / 'Applications').symlink_to('/Applications', target_is_directory=True)
    (directory / 'Read Me.txt').write_text(
        f"Zotify Desktop {info['CFBundleShortVersionString']} — Intel macOS\n\n"
        "Drag Zotify Desktop.app onto the Applications shortcut, then open it from Applications.\n"
        "Requires macOS 14 or later on an Intel Mac. The application includes its Python,\n"
        "Zotify, FFmpeg, FFprobe, the Soulseek engine and certificate dependencies.\n"
        "Soulseek sign-in, searches and transfers are managed inside the app. Audio CD\n"
        "preparation uses bundled FFmpeg and burning uses macOS Disc Recording.\n"
        "No Terminal setup is required.\n\n"
        "Existing preferences, credentials and queues stay in your user Library folders.\n"
        "No personal preferences, credentials or queue history are included in this image.\n"
        "The file inside Contents/MacOS is a native Mach-O executable, not a Windows .exe.\n\n"
        "This package is ad-hoc signed for local integrity, not Developer ID signed or notarized.\n"
        "It has not been approved by Gatekeeper for downloaded distribution.\n"
        "See Third-Party Notices.txt and the application resources for dependency notices.\n"
        "A complete third-party distribution-license/source review remains outstanding.\n"
    )
    shutil.copy2(app / 'Contents/Resources/THIRD_PARTY_NOTICES.txt', directory / 'Third-Party Notices.txt')
    # Never follow Applications while inspecting or packaging the payload.
    if not (directory / 'Applications').is_symlink() or os.readlink(directory / 'Applications') != '/Applications':
        raise ValueError('Invalid Applications shortcut')
    return target


def create(app, destination):
    app, destination = Path(app).resolve(), Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists(): raise ValueError('Refusing to overwrite an existing disk image; move it aside before rebuilding')
    with tempfile.TemporaryDirectory(prefix='zotify-dmg-') as work:
        work = Path(work)
        payload = work / 'payload'
        stage(app, payload)
        candidate = work / 'Zotify Desktop.dmg'
        result = subprocess.run(['hdiutil', 'create', '-volname', 'Zotify Desktop', '-fs', 'HFS+',
                                 '-format', 'UDZO', '-srcfolder', str(payload), str(candidate)], capture_output=True, text=True)
        if result.returncode:
            # Device-less hybrid assembly also works in restricted build sessions.
            hybrid = work / 'payload.hfs.dmg'
            subprocess.run(['hdiutil', 'makehybrid', '-hfs', '-hfs-volume-name', 'Zotify Desktop',
                            '-o', str(hybrid), str(payload)], check=True)
            # makehybrid synthesizes FinderInfo, which strict codesign rejects.
            # Strip it from application catalog records before compression.
            clean_hfs(hybrid)
            subprocess.run(['hdiutil', 'convert', str(hybrid), '-format', 'UDZO', '-o', str(candidate)], check=True)
        subprocess.run(['hdiutil', 'verify', str(candidate)], check=True)
        shutil.copy2(candidate, destination)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix('.dmg.sha256').write_text(digest + '  ' + destination.name + '\n')
    return dict(dmg=str(destination), sha256=digest, bytes=destination.stat().st_size)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(json.dumps(create(args.app, args.destination), indent=2))
