import sys
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from release_tools.clean_hfs import clean as clean_hfs
from release_tools.make_icon import validate_icns
from release_tools.package_dmg import stage, inspect_app

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(sys.platform == 'darwin', 'macOS packaging tests')
class DistributionTests(unittest.TestCase):
    def test_supplied_icon_contains_all_sizes_and_decodes_on_macos(self):
        icon = ROOT/'assets/Zotify.icns'
        self.assertEqual(set(validate_icns(icon)), {'icp4','ic11','icp5','ic12','ic07','ic13','ic08','ic14','ic09','ic10'})
        data = icon.read_bytes(); offset = 8
        expected = {'icp4':16,'ic11':32,'icp5':32,'ic12':64,'ic07':128,'ic13':256,'ic08':256,'ic14':512,'ic09':512,'ic10':1024}
        while offset < len(data):
            code=data[offset:offset+4].decode(); length=struct.unpack('>I',data[offset+4:offset+8])[0]
            payload=data[offset+8:offset+length]
            self.assertEqual(payload[:8],b'\x89PNG\r\n\x1a\n')
            width,height=struct.unpack('>II',payload[16:24])
            self.assertEqual((width,height),(expected[code],expected[code]))
            offset += length
        with tempfile.TemporaryDirectory() as directory:
            decoded=Path(directory)/'icon.png'
            subprocess.run(['sips','-s','format','png',str(icon),'--out',str(decoded)],check=True,capture_output=True)
            self.assertGreater(decoded.stat().st_size,1000)

    def test_invalid_icon_is_not_embedded_as_if_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            invalid=Path(directory)/'bad.icns'; invalid.write_bytes(b'not an icon')
            with self.assertRaises(ValueError): validate_icns(invalid)

    def test_payload_preserves_app_and_has_real_applications_shortcut(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); app=root/'Source.app'
            (app/'Contents/Resources').mkdir(parents=True)
            (app/'Contents/Resources/THIRD_PARTY_NOTICES.txt').write_text('Fixture notice')
            (app/'Contents/Resources/fixture').write_bytes(b'unchanged payload')
            destination=root/'Payload'
            with patch('release_tools.package_dmg.inspect_app',return_value={'CFBundleShortVersionString':'0.4.0'}): copied=stage(app,destination)
            self.assertTrue((destination/'Applications').is_symlink())
            self.assertEqual((destination/'Applications').readlink(),Path('/Applications'))
            self.assertEqual((copied/'Contents/Resources/fixture').read_bytes(),b'unchanged payload')
            self.assertFalse((destination/'settings.json').exists())
            self.assertIn('not a Windows .exe',(destination/'Read Me.txt').read_text())

    def test_hfs_cleanup_is_scoped_idempotent_and_preserves_file_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); payload=root/'payload'; app=payload/'Zotify Desktop.app'
            app.mkdir(parents=True)
            content=b'Unique payload content must survive metadata cleanup.'
            (app/'fixture').write_bytes(content)
            (payload/'Applications').symlink_to('/Applications')
            image=root/'fixture.dmg'
            subprocess.run(['hdiutil','makehybrid','-hfs','-o',str(image),str(payload)],check=True,capture_output=True)
            before=image.read_bytes()
            self.assertGreater(clean_hfs(image),0)
            after=image.read_bytes()
            self.assertEqual(len(before),len(after))
            self.assertIn(content,after)
            self.assertLess(sum(a!=b for a,b in zip(before,after)),64)
            self.assertEqual(clean_hfs(image),0)

    def test_hfs_cleanup_rejects_unknown_images_without_modifying_them(self):
        with tempfile.TemporaryDirectory() as directory:
            image=Path(directory)/'bad.dmg'; content=b'not an HFS image'; image.write_bytes(content)
            with self.assertRaises(ValueError): clean_hfs(image)
            self.assertEqual(image.read_bytes(),content)


if __name__ == '__main__': unittest.main()
