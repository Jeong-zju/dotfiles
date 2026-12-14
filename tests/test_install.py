"""Exercise the release as a regular user, including homes with spaces."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULES = 'kitty bash code-proxy wechat todesk antigravity freecad crosspaste codex-check'.split()


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test user'
        self.home.mkdir()
        self.env = {'HOME': str(self.home), 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8'}
        self.bin = self.home / '.local/bin'
        self.start = self.home / '.bashrc'

    def run_command(self, *args, expect_ok=True, **env):
        result = subprocess.run(args, cwd=ROOT, env={**self.env, **env},
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode == 0, expect_ok, result.stdout + result.stderr)
        return result.stdout

    def install(self, *args, **kwargs):
        return self.run_command('./install.py', *args, **kwargs)

    def test_preview_and_default(self):
        self.assertIn('仅预览', self.install())
        self.assertEqual(list(self.home.iterdir()), [])
        self.install('unknown', expect_ok=False)
        self.assertEqual(list(self.home.iterdir()), [])
        self.install('--apply')
        self.assertFalse((self.home / '.profile').exists())
        self.assertEqual({p.name for p in self.bin.iterdir()}, {'kitty-workbench', 'kitty-hub'})
        self.assertFalse((self.home / '.ssh').exists())
        self.assertTrue((self.home / '.config/kitty/hub/pane_capture.py').is_file())
        self.assertFalse((self.home / '.config/kitty/hub/tests').exists())

    def test_all_modules_repeatable_and_launchable(self):
        self.install('--apply', *MODULES)
        self.assertIn('无需更改', self.install('--apply', *MODULES))
        for path in self.home.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'@HOME@', path.read_bytes(), path)
                if path.suffix == '.desktop' and shutil.which('desktop-file-validate'):
                    self.run_command('desktop-file-validate', path)
        self.assertEqual(self.start.read_text().count('# dotfiles/kitty'), 1)
        self.assertEqual(self.start.read_text().count('# dotfiles/bash'), 1)
        self.run_command('/bin/sh', '-n', self.home / '.profile')
        self.run_command('/bin/bash', '-n', self.start)
        self.assertIn('services', self.run_command(self.bin / 'kitty-hub', '--help'))
        self.assertIn('--notify', self.run_command(self.bin / 'codex-app-server-check', '--help'))
        self.assertFalse((self.home / '.config/systemd/user/default.target.wants').exists())

    def test_backup_undo_and_modified_files(self):
        original = b'# original without newline'
        self.start.write_bytes(original)
        self.start.chmod(0o600)
        conf = self.home / '.config/kitty/kitty.conf'
        conf.parent.mkdir(parents=True)
        conf.write_text('font_size 18\n')
        self.install('kitty', '--apply', expect_ok=False)
        self.assertEqual(self.start.read_bytes(), original)
        self.assertFalse(self.bin.exists())
        output = self.install('kitty', '--apply', '--backup')
        key = re.search(r'--undo ([0-9-]+)', output)[1]
        self.assertEqual(self.start.stat().st_mode & 0o777, 0o600)
        backup = self.home / '.local/state/dotfiles/backups' / key
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        current = self.start.read_bytes()
        self.assertTrue(current.startswith(original + b'\n'))
        self.start.write_bytes(current + b'\n# another edit')
        self.install('--undo', key, '--apply', expect_ok=False)
        self.assertTrue((self.bin / 'kitty-hub').exists())
        self.start.write_bytes(current)
        self.install('--undo', key)
        self.assertEqual(self.start.read_bytes(), current)
        self.install('--undo', key, '--apply')
        self.assertEqual(self.start.read_bytes(), original)
        self.assertEqual(conf.read_text(), 'font_size 18\n')
        self.assertFalse((self.bin / 'kitty-hub').exists())
        self.assertIn('无需更改', self.install('--undo', key, '--apply'))

    def test_refuse_links_before_any_write(self):
        folder = self.home / 'other'
        folder.mkdir()
        (self.home / '.local').symlink_to(folder)
        self.install('--apply', '--backup', expect_ok=False)
        self.assertEqual(list(folder.iterdir()), [])
        self.assertFalse((self.home / '.config').exists())
        (self.home / '.local').unlink()
        self.start.symlink_to(folder / 'missing')
        self.install('--apply', '--backup', expect_ok=False)
        self.assertTrue(self.start.is_symlink())
        self.assertEqual(list(folder.iterdir()), [])

    def test_shell_and_proxy(self):
        self.install('--apply', 'bash', 'code-proxy')
        out = self.run_command('/bin/bash', '--noprofile', '--rcfile', self.start, '-ic',
                               'set-proxy; echo "$HTTP_PROXY $https_proxy"; unset-proxy; '
                               '[[ -z ${ALL_PROXY+x} && -z ${no_proxy+x} ]]',
                               DESKTOP_PROXY_URL='http://localhost:5555')
        self.assertIn('http://localhost:5555 http://localhost:5555', out)
        fake_code = self.home / 'editor'
        fake_code.write_text('#!/bin/sh\necho "$HTTP_PROXY $no_proxy $1"\n')
        fake_code.chmod(0o700)
        result = self.run_command(self.bin / 'code-proxy', 'project one',
                                  CODE_BINARY=str(fake_code), DESKTOP_PROXY_URL='http://localhost:4444')
        self.assertEqual(result.strip(), 'http://localhost:4444 localhost,127.0.0.1,::1 project one')

    @unittest.skipUnless(shutil.which('kitty') and shutil.which('kitten'), 'kitty and kitten required')
    def test_real_kitty_configuration(self):
        self.install('--apply')
        code = """
from kitty.config import load_config
from kitty.constants import config_dir
from kitty.session import create_sessions
from pathlib import Path
import json
opts = load_config(str(Path(config_dir) / "kitty.conf"))
tabs = next(create_sessions(opts, default_session=opts.startup_session)).tabs
print(json.dumps([opts.tab_bar_style, opts.enabled_layouts, [t.name for t in tabs],
                  tabs[0].windows[0].launch_spec.args]))
"""
        settings = json.loads(self.run_command(self.bin / 'kitty-workbench', '+runpy', code))
        self.assertEqual(settings, ['custom', ['splits', 'grid', 'stack'], ['工作台', '终端'],
                                    [str(self.bin / 'kitty-hub'), '--resident']])
