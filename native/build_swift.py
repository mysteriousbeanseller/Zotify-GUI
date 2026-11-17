#!/usr/bin/env python3
"""Compile SwiftUI with a project-local workaround for stale CLT module maps."""
import json
import sys
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent.parent
CLT = Path('/Library/Developer/CommandLineTools')


def main():
    build = ROOT / 'native/toolchain'
    build.mkdir(exist_ok=True)
    old = CLT / 'usr/include/swift/module.modulemap'
    current = CLT / 'usr/include/swift/bridging.modulemap'
    flags = []
    if old.exists() and current.exists() and 'module SwiftBridging' in old.read_text() and 'module SwiftBridging' in current.read_text():
        # Mask the obsolete file only for this compiler invocation. No system edits.
        empty = build / 'empty.modulemap'
        empty.write_text('// Mask for an obsolete duplicate SwiftBridging definition.\n')
        overlay = build / 'overlay.json'
        overlay.write_text(json.dumps({'version': 0, 'roots': [
            {'type': 'file', 'name': str(old), 'external-contents': str(empty)}]}))
        flags += ['-vfsoverlay', str(overlay), '-Xcc', '-ivfsoverlay', '-Xcc', str(overlay)]
    sdk = CLT / 'SDKs/MacOSX14.5.sdk'
    if sdk.exists(): flags += ['-sdk', str(sdk)]
    testing = '--test' in sys.argv
    output = ROOT / ('native/ProtocolTests' if testing else 'native/ZotifyDesktop')
    if testing: flags += ['-D', 'NATIVE_PROTOCOL_TEST']
    sources = [str(ROOT / 'native/ZotifyDesktop.swift'), str(ROOT / 'native/CDBurning.swift')]
    if testing: sources += [str(ROOT / 'native/ProtocolTests.swift')]
    subprocess.run(['swiftc', '-parse-as-library', '-swift-version', '5', '-O', '-target', 'x86_64-apple-macosx14.0',
                    '-module-cache-path', str(ROOT / '.swift-fixed-cache'), *flags,
                    '-o', str(output), *sources], check=True)
    if testing:
        icon = ROOT / 'assets/Zotify.icns'
        media = ROOT / 'dist/Zotify Desktop.app/Contents/Resources/bin'
        subprocess.run([str(output), *([str(icon)] if icon.exists() else []),
                        *([str(media / 'ffmpeg'), str(media / 'ffprobe')] if (media / 'ffmpeg').exists() else [])], check=True)


if __name__ == '__main__': main()
