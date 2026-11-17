"""Build a portable Windows x64 application on a native Windows host."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    if sys.platform != 'win32':
        raise SystemExit('Build this application on Windows x64.')
    destination = ROOT / 'dist/Zotify-GUI-Windows'
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    ignore = shutil.ignore_patterns('site-packages', '__pycache__', 'test', 'tests', 'idlelib', 'Scripts')
    shutil.copytree(sys.base_prefix, destination / 'python', ignore=ignore)
    import site
    packages = Path(site.getsitepackages()[0])
    shutil.copytree(packages, destination / 'python/Lib/site-packages', ignore=shutil.ignore_patterns('__pycache__'))
    backend = destination / 'backend'
    backend.mkdir()
    for name in ('app.py', 'backend.py', 'runtime.py', 'download_state.py', 'zotify_worker.py', 'soulseek.py', 'soulseek_tk.py'):
        shutil.copy2(ROOT / name, backend / name)
    shutil.copytree(ROOT / 'vendor/media', destination / 'bin')
    shutil.copytree(ROOT / 'vendor/slskd', destination / 'soulseek')
    shutil.copytree(ROOT / 'vendor/sources', destination / 'Third-Party Sources')
    shutil.copy2(ROOT / 'THIRD_PARTY.md', destination)
    from PIL import Image
    icon = ROOT / 'dist/Zotify.ico'
    Image.open(ROOT / 'assets/Zotify-source.png').save(icon, sizes=[(16,16), (32,32), (48,48), (256,256)])
    compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    subprocess.run([str(compiler), '/nologo', '/target:winexe', '/reference:System.Windows.Forms.dll',
                    '/win32icon:' + str(icon), '/out:' + str(destination / 'Zotify-GUI.exe'),
                    str(ROOT / 'windows/Launcher.cs')], check=True)
    if (destination / 'Zotify-GUI.exe').read_bytes()[:2] != b'MZ':
        raise RuntimeError('Windows PE executable verification failed')
    print(destination)


if __name__ == '__main__':
    main()
