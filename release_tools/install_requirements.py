"""Install pinned dependencies without pip's conflicting direct-URL resolution."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent

def main():
    lines = (ROOT / 'requirements.txt').read_text().splitlines()
    backend = [line for line in lines if line.startswith('zotify @ ')]
    if len(backend) != 1:
        raise RuntimeError('Expected exactly one pinned Zotify requirement')
    with tempfile.TemporaryDirectory(prefix='zotify-requirements-') as directory:
        dependencies = Path(directory) / 'dependencies.txt'
        dependencies.write_text('\n'.join(line for line in lines if line not in backend) + '\n')
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(dependencies)], check=True)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-deps', backend[0]], check=True)
        subprocess.run([sys.executable, '-m', 'pip', 'check'], check=True)

if __name__ == '__main__':
    main()

