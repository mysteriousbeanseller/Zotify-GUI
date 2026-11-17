# Zotify-GUI

Desktop Spotify and Soulseek interface using the Googolplexed0 Zotify fork.

## Downloads

Download release assets from this private repository's Releases page. GitHub access is required.

- Intel macOS 14 or later — native SwiftUI interface, bundled Python, FFmpeg, FFprobe and slskd. Drag the app from the DMG to Applications. Includes audio CD preparation and macOS Disc Recording integration.
- Windows x64 preview — portable ZIP with a Windows executable, Python/Tk interface and bundled dependencies. Extract the complete folder and open Zotify-GUI.exe. CD burning is currently available on macOS.

Account sign-in is performed inside the application. Existing user configuration remains outside the application bundle. Release packages contain no personal settings or credentials.

macOS builds are ad-hoc signed and lack Apple notarization. Windows builds lack an Authenticode signature. Operating system security prompts may require user action. Live Spotify authentication, Soulseek transfers and physical CD burning require separate verification on the target computer.

## Development

Use Python 3.11. Create a virtual environment and install `requirements.txt`. Start the Python interface with `python app.py`. Run backend tests with `python -m unittest discover -s tests -v`.

The macOS SwiftUI entry point is `native/ZotifyDesktop.swift`. Run `python native/build_swift.py --test` for native protocol tests.

## Release builds

GitHub Actions builds on native Intel macOS and Windows hosts. The workflow is manually dispatched. Inspect the test results before downloading the build artifacts or publishing a release.

`python release_tools/fetch_dependencies.py macos` or `windows` retrieves pinned archives and verifies runtime SHA-256 digests. Dependency sources are collected alongside the runtimes. macOS assembly requires the official Python 3.11 framework and a virtual environment containing the pinned requirements.

Use `python build_native.py --ffmpeg vendor/media/ffmpeg --packages PATH_TO_SITE_PACKAGES` on macOS, then `python -m release_tools.package_dmg 'dist/Zotify Desktop.app' dist/Zotify-Desktop-0.6.0-Intel.dmg`.

Use `python build_windows.py` on Windows from the environment containing the pinned requirements. Keep every file in the resulting application folder together.

## Configuration and privacy

The repository excludes configuration, credentials, queues, downloads, virtual environments and generated bundles. The backend redacts sensitive output. No account credentials belong in issues, logs or commits.

## Licensing

See THIRD_PARTY.md and the license metadata shipped by each dependency. This repository does not assign a new license to the application's original source. Redistribution rights and complete corresponding-source obligations require review before wider distribution.
