"""Local synthetic audio only: no Spotify account or network request."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from download_state import probe_audio, snapshot, verify_outputs
import runtime


class ActualMediaTests(unittest.TestCase):
    def test_real_ffprobe_validates_saved_audio_and_rejects_empty_or_corrupt_outputs(self):
        ffmpeg, ffprobe = runtime.find_ffmpeg(), runtime.find_ffprobe()
        if not ffmpeg or not ffprobe: self.skipTest('FFmpeg and FFprobe unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root/'Artist/Album'
            destination.mkdir(parents=True)
            audio = destination/'Song.ogg'
            subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i','sine=frequency=440:duration=0.12','-c:a','libvorbis',str(audio)],
                           capture_output=True, timeout=20, check=True)
            probe = lambda path: probe_audio(path, ffprobe)
            manifest = [dict(uri='track:fixture',title='Synthetic fixture')]
            claims = {'track:fixture':dict(paths=[str(audio)])}
            valid = verify_outputs(root, {}, manifest, claims, 0, probe=probe)
            self.assertEqual(valid['state'], 'completed')
            self.assertEqual(valid['verified_count'], 1)
            existing = verify_outputs(root, snapshot(root), manifest, claims, 0, probe=probe)
            self.assertEqual(existing['state'], 'skipped')
            audio.write_bytes(b'not audio')
            self.assertEqual(verify_outputs(root, {}, manifest, claims, 0, probe=probe)['state'], 'failed')
            empty = destination/'Empty.wav'
            subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i','anullsrc','-t','0',str(empty)],
                           capture_output=True, timeout=20, check=True)
            self.assertFalse(probe(empty), 'Header-only files must not count as a download')


if __name__ == '__main__': unittest.main()
