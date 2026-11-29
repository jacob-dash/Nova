import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from plugins import screen_translate as helper


class Keepalive(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'screen_translate.py').write_text('# test helper')
        self.cfg = {'desktop_tools_dir': str(self.root), 'desktop_tools_python': 'pythonw.exe'}
        self.manifest()

    def manifest(self, **changes):
        tool = dict(id='screen-translate', script='screen_translate.py', keepRunning=True)
        tool.update(changes)
        (self.root / 'desktop-tools.json').write_text(json.dumps({'tools': [tool]}))

    def test_launches_missing_helper_hidden_and_leaves_existing_instance_alone(self):
        with patch.object(helper, 'running', return_value=False), patch.object(helper.subprocess, 'Popen') as launch:
            self.assertTrue(helper.ensure(self.cfg))
            self.assertEqual(launch.call_args.args[0], ['pythonw.exe', str(self.root / 'screen_translate.py')])
            self.assertEqual(launch.call_args.kwargs['creationflags'], helper.subprocess.CREATE_NO_WINDOW)
        with patch.object(helper, 'running', return_value=True), patch.object(helper.subprocess, 'Popen') as launch:
            self.assertFalse(helper.ensure(self.cfg))
            launch.assert_not_called()

    def test_shared_opt_out_and_once_never_launch(self):
        with patch.object(helper, 'running', return_value=False), patch.object(helper.subprocess, 'Popen') as launch:
            self.manifest(keepRunning=False)
            self.assertFalse(helper.ensure(self.cfg))
            self.manifest(once=True)
            self.assertFalse(helper.ensure(self.cfg))
            launch.assert_not_called()

    def test_manifest_cannot_launch_outside_tools_folder(self):
        self.manifest(script='../other.py')
        with patch.object(helper, 'running', return_value=False), patch.object(helper.subprocess, 'Popen') as launch:
            with self.assertRaises(ValueError):
                helper.ensure(self.cfg)
            launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
