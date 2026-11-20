# Zotify for Windows - Spotify-inspired WinUI interface

This update adds a C# / WinUI 3 front end with charcoal surfaces, green rounded buttons, artwork rows, a library sidebar, Spotify browser authentication, a persistent queue, real transfer progress, cancellation, retry, metadata, Soulseek search/transfers, preferences, and sanitized activity. The existing Python backend remains the source of authentication and download-completion truth. A finished byte transfer alone never marks a download complete.

## Build

1. Extract this update ZIP to a writable folder.
2. Double-click `Build-WinUI.cmd`. It automatically finds the existing application at `%USERPROFILE%\Downloads\Zotify-GUI\dist\Zotify-GUI-Windows`.
3. If your app is elsewhere, drag that complete application folder onto `Build-WinUI.cmd`.
4. After **BUILD VERIFIED**, open `dist\Zotify-WinUI-Windows\Zotify.exe` inside this update folder.

The build downloads Microsoft's .NET 8 SDK when needed and verifies it against the official release SHA-512, restores WinUI through NuGet, runs native protocol tests against an isolated Python profile, builds a self-contained interface, and performs a real window/backend smoke test. Internet access is needed for the first build. No global PowerShell execution-policy change or Visual Studio installation is requested. Your existing app is kept intact; an earlier WinUI build is renamed and preserved when upgrading. The old `Zotify-GUI.exe` remains inside the output as a Tk fallback.

Close the old app before using the new one. They share the same preferences and Spotify queue in `.zotify-desktop`. The earlier Tk-specific queue, if any, is not imported automatically. The new interface uses `queue.json`, as the shared backend and Mac interface do.

## Validation status

The C# bridge and protocol tests were compiled with the available Roslyn compiler and executed against the real bundled Python backend using a temporary profile. All 16 checks passed, covering URL validation, honest progress, authentication flags, concurrent response routing, backend errors, and saved paths. All C# files passed syntax parsing; the Python build script passed compilation and found the existing app.

The WinUI interface itself could not be compiled or visually verified in the authoring session: the PC has .NET runtimes but no SDK, and package downloads fail through that session's network. The build script does not claim success until compilation, protocol tests, and the native GUI smoke test pass. Live Spotify authentication and Soulseek transfers still require your account and a manual end-to-end check. No streaming player or Windows CD-burning feature is included.

## Sources

- Microsoft Windows App SDK stable release: https://github.com/microsoft/WindowsAppSDK/releases
- Microsoft unpackaged WinUI guidance: https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/unpackage-winui-app
- Microsoft self-contained deployment: https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/self-contained-deploy/deploy-self-contained-apps

