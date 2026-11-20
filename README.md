# Zotify-GUI

Desktop Spotify and Soulseek interface using the Googolplexed0 Zotify fork.

## Downloads

Download release assets from this private repository's Releases page. GitHub access is required.

| Platform | Release asset | Installation |
| --- | --- | --- |
| Windows 10/11 x64 | `Zotify-Windows-x64.zip` | Extract the complete folder and open **Zotify.exe**. |
| Intel macOS 14+ | `Zotify-macOS-Intel.dmg` | Drag **Zotify Desktop** to Applications. |
| Intel macOS 14+, portable app | `Zotify-macOS-Intel.zip` | Extract and open **Zotify Desktop.app** from your chosen folder. |

[Open the Releases page](https://github.com/mysteriousbeanseller/Zotify-GUI/releases/latest) and choose your platform's named asset, not the automatic Source code archive. These asset names are produced by the release workflow; a release becomes available only after both platforms build successfully.

Windows uses the native WinUI interface, with the refreshed icon, dark theme and audio CD burning. Mac uses SwiftUI with audio CD preparation and macOS Disc Recording integration. Both bundle their runtime, Python, FFmpeg, FFprobe and slskd. No Python, .NET SDK, Homebrew or other developer setup is required to run a release. Apple Silicon builds are not currently provided.

The applications are portable: keep each extracted folder or app bundle intact and move it to your preferred location. User preferences, credentials, downloads and queues are stored separately in your user profile, not beside the executable. To update, close the app and extract the new version into a new folder; existing settings remain available.

Account sign-in is performed inside the application. Existing user configuration remains outside the application bundle. Release packages contain no personal settings or credentials.

macOS builds are ad-hoc signed and lack Apple notarization. Windows builds lack an Authenticode signature. Operating system security prompts may require user action. Live Spotify authentication, Soulseek transfers and physical CD burning require separate verification on the target computer.

## Development

Use Python 3.11. Create a virtual environment and run `python release_tools/install_requirements.py`. This installs the pinned backend separately to avoid its conflicting librespot URL. Start the Python interface with `python app.py`. Run backend tests with `python -m unittest discover -s tests -v`.

The macOS SwiftUI entry point is `native/ZotifyDesktop.swift`. Run `python native/build_swift.py --test` for native protocol tests.

## Release builds

GitHub Actions builds on native Intel macOS and Windows hosts. Pushes to main build downloadable workflow artifacts. A `vVERSION` tag, matching the VERSION file, builds and publishes one release containing both platforms and SHA-256 checksums. Manual workflow runs can also publish by selecting the publish input. Publication waits for both platform jobs; failed builds do not publish an incomplete release. Existing releases are not overwritten.

`python release_tools/fetch_dependencies.py macos` or `windows` retrieves pinned archives and verifies runtime SHA-256 digests. Dependency sources are collected alongside the runtimes. macOS assembly requires the official Python 3.11 framework and a virtual environment containing the pinned requirements.

Use `python build_native.py --ffmpeg vendor/media/ffmpeg --packages PATH_TO_SITE_PACKAGES` on macOS, then `python -m release_tools.package_dmg 'dist/Zotify Desktop.app' release/Zotify-macOS-Intel.dmg` and `python -m release_tools.package_macos_zip 'dist/Zotify Desktop.app' release/Zotify-macOS-Intel.zip`. ZIP packaging extracts the app to another location and checks its signature and bundled runtimes.

On Windows, run `python build_windows.py`, then `python build_winui.py --runtime dist/Zotify-GUI-Windows`, then `python -m release_tools.package_windows dist/Zotify-WinUI-Windows release/Zotify-Windows-x64.zip`. WinUI compilation includes a packaged-window/backend launch check. The CD tests only prepare audio and enumerate drives; they never write a disc.

## Configuration and privacy

The repository excludes configuration, credentials, queues, downloads, virtual environments and generated bundles. The backend redacts sensitive output. No account credentials belong in issues, logs or commits.

## Licensing

See THIRD_PARTY.md and the license metadata shipped by each dependency. This repository does not assign a new license to the application's original source. Redistribution rights and complete corresponding-source obligations require review before wider distribution.

