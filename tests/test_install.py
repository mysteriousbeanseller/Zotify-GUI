import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import app


class InlineThread:
    def __init__(self, target, **kwargs): self.target = target
    def start(self): self.target()


class InstallTests(unittest.TestCase):
    def install(self, failure=None):
        instance = app.Application.__new__(app.Application)
        instance.busy = False
        instance.stop_flag = True
        events, commands = [], []
        instance.push = lambda *event: events.append(event)
        def command(args):
            commands.append(args)
            return 1 if failure and failure(args) else 0
        instance.command = command
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, 'chosen_python', return_value='/python'), patch.object(app, 'find_binary', return_value='/git'), patch.object(app, 'venv_python', return_value=Path(tmp) / 'python'), patch.object(app.messagebox, 'askyesno', return_value=True), patch.object(app.threading, 'Thread', InlineThread):
            instance.install()
        self.assertFalse(instance.stop_flag)
        self.assertIn(('busy', False), events)
        self.assertIn(('refresh', None), events)
        return commands, events

    def test_install_verifies_dependencies_and_cli(self):
        commands, events = self.install()
        self.assertIn(app.INSTALL_URL, commands[2])
        self.assertEqual(commands[-2][-2:], ['pip', 'check'])
        self.assertEqual(commands[-1][-1], '--help')
        self.assertTrue(any('checks finished' in str(event) for event in events))

    def test_failed_venv_stops_install(self):
        commands, events = self.install(lambda args: 'venv' in args)
        self.assertEqual(len(commands), 1)
        self.assertFalse(any('checks finished' in str(event) for event in events))

    def test_failed_pip_check_does_not_report_success(self):
        commands, events = self.install(lambda args: args[-2:] == ['pip', 'check'])
        self.assertEqual(commands[-1][-2:], ['pip', 'check'])
        self.assertFalse(any('checks finished' in str(event) for event in events))


if __name__ == '__main__':
    unittest.main()
