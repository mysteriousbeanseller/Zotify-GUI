import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def executable(self, name='ffmpeg', body='echo "ffmpeg version test"'):
        path = self.root / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
        return path

    @unittest.skipIf(os.name == 'nt', 'POSIX shell fixture, Windows binaries checked by packaged smoke test')
    def test_gui_path_fallback_and_child_path(self):
        ffmpeg = self.executable()
        with patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}), patch.object(runtime, 'binary_dirs', return_value=[str(self.root)]):
            self.assertEqual(runtime.find_ffmpeg(), str(ffmpeg))
            env = runtime.command_env()
            self.assertEqual(shutil.which('ffmpeg', path=env['PATH']), str(ffmpeg))
            self.assertEqual(subprocess.run(['ffmpeg', '-version'], env=env, capture_output=True).returncode, 0)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell fixture, Windows binaries checked by packaged smoke test')
    def test_invalid_executable_falls_back(self):
        bad = self.executable('bad', 'exit 1')
        good = self.executable()
        with patch.object(runtime, 'binary_dirs', return_value=[str(self.root)]):
            self.assertEqual(runtime.find_ffmpeg({'ffmpeg_path': str(bad)}), str(good))
        good.chmod(0o644)
        self.assertFalse(runtime.working_ffmpeg(good))

    @unittest.skipIf(os.name == 'nt', 'POSIX shell fixture, Windows binaries checked by packaged smoke test')
    def test_selected_ffmpeg_with_spaces_reaches_child(self):
        folder = self.root / 'custom tools'
        folder.mkdir()
        ffmpeg = folder / 'ffmpeg'
        ffmpeg.write_text('#!/bin/sh\necho "ffmpeg version custom"\n')
        ffmpeg.chmod(0o755)
        env = runtime.command_env({'ffmpeg_path': str(ffmpeg)})
        self.assertEqual(shutil.which('ffmpeg', path=env['PATH']), str(ffmpeg))

    @unittest.skipIf(os.name == 'nt', 'POSIX shell fixture, Windows binaries checked by packaged smoke test')
    def test_ffprobe_discovery_and_rejection_of_broken_probe(self):
        ffmpeg = self.executable()
        probe = self.executable('ffprobe', 'echo "ffprobe version fixture"')
        with patch.object(runtime, 'find_ffmpeg', return_value=str(ffmpeg)), patch.object(runtime, 'binary_dirs', return_value=[str(self.root)]), patch.object(runtime, 'find_binary', return_value=None):
            self.assertEqual(runtime.find_ffprobe(), str(probe))
            probe.write_text('#!/bin/sh\nexit 1\n')
            self.assertIsNone(runtime.find_ffprobe())

    def test_frozen_binary_is_never_probed_as_python(self):
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', '/Applications/Zotify Desktop.app/Contents/MacOS/Zotify Desktop'), patch.object(runtime, 'find_binary', return_value=None), patch.object(runtime.subprocess, 'run', side_effect=OSError) as run:
            self.assertIsNone(runtime.chosen_python())
            self.assertNotIn(sys.executable, [call.args[0][0] for call in run.call_args_list])

    def test_fork_source(self):
        self.assertEqual(runtime.INSTALL_URL, 'git+https://github.com/Googolplexed0/zotify.git')

    def test_preferences_preserve_unknown_keys(self):
        path = self.root / 'settings.json'
        path.write_text(json.dumps({'custom': {'keep': True}, 'output': 'old'}))
        runtime.save_preferences({'output': 'new'}, path)
        self.assertEqual(json.loads(path.read_text()), {'custom': {'keep': True}, 'output': 'new'})
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_corrupt_preferences_are_not_overwritten(self):
        path = self.root / 'settings.json'
        path.write_text('{broken')
        with self.assertRaises(ValueError):
            runtime.save_preferences({'output': 'new'}, path)
        self.assertEqual(path.read_text(), '{broken')

    def test_quality_mapping_and_argument_boundaries(self):
        args = runtime.queue_args(['app', '--zotify-cli'], 'https://open.spotify.com/track/abc',
                                  {'output': '/tmp/my music', 'format': 'mp3', 'quality': 'very-high'})
        self.assertEqual(args[:2], ['app', '--zotify-cli'])
        self.assertEqual(args[-1], 'very_high')
        self.assertEqual(os.path.normcase(os.path.normpath(args[args.index('--root-path') + 1])),
                         os.path.normcase(os.path.normpath('/tmp/my music')))
        self.assertIn('--codec', args)


if __name__ == '__main__':
    unittest.main()

