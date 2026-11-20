import tempfile
import unittest
from pathlib import Path
import zipfile
from release_tools.package_windows import REQUIRED, package


class PortableReleaseTests(unittest.TestCase):
    def test_package_keeps_runtime_and_excludes_profile_and_old_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / 'app'
            for name in REQUIRED:
                file = app / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b'test-runtime')
            for name in ('credentials.json', 'queue.json', 'smoke.json', 'Zotify-GUI.exe', 'UI-backups/previous.dll'):
                file = app / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text('do not distribute')
            destination = package(app, root / 'release.zip')
            with zipfile.ZipFile(destination) as archive:
                names = set(archive.namelist())
                for name in REQUIRED:
                    self.assertIn('Zotify-Windows/' + name, names)
                self.assertIn('Zotify-Windows/START HERE.txt', names)
                self.assertFalse(any('credentials' in n or 'UI-backups' in n or n.endswith('Zotify-GUI.exe') for n in names))
                self.assertIsNone(archive.testzip())
            self.assertTrue(destination.with_suffix('.zip.sha256').is_file())

    def test_incomplete_runtime_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, 'Incomplete application'):
                package(root / 'app', root / 'release.zip')

    def test_archive_cannot_include_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, 'outside'):
                package(root, root / 'release.zip')


if __name__ == '__main__':
    unittest.main()

