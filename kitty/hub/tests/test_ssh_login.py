"""Regressions for enrolling a native SSH public key on a saved workbench host."""
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sources
import ssh_login


class SSHLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keys.cleanup)
        cls.identity = Path(keys.name)/'identity'
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(cls.identity)], check=True)
        cls.record = b' '.join(cls.identity.with_suffix('.pub').read_bytes().split()[:2]) + b'\n'

    def setUp(self):
        self.remote = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.authorized = self.remote/'.ssh'/'authorized_keys'

    def install(self):
        return subprocess.run(['/bin/sh', '-c', ssh_login.INSTALL_COMMAND],
                              env={'HOME': str(self.remote), 'PATH': '/usr/bin:/bin'},
                              input=self.record, capture_output=True, timeout=12)

    def test_plain_openssh_by_default(self):
        host = sources.Host('sample', 2222)
        with (patch.dict(os.environ, {}, clear=True),
              patch.object(ssh_login, 'enrollment_settings') as lookup,
              patch.object(subprocess, 'run') as execute):
            execute.return_value.returncode = 0
            self.assertEqual(ssh_login.connect(host), 0)
            execute.assert_called_once_with(['ssh', '-p', '2222', '--', 'sample'])
            lookup.assert_not_called()

    def test_enrollment_requires_consent(self):
        with (patch.object(ssh_login, 'key_status', return_value='missing'),
              patch('builtins.input', return_value=''),
              patch.object(subprocess, 'run') as execute):
            ssh_login.enroll(sources.Host('sample'), 'socket', self.record)
            execute.assert_not_called()

    def test_concurrent_new_logins_append_one_private_file(self):
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.install(), range(4)))
        self.assertTrue(all(r.returncode == 0 for r in results))
        self.assertCountEqual([r.stdout.strip() for r in results],
                              [b'kitty-key-added', b'kitty-key-present', b'kitty-key-present', b'kitty-key-present'])
        self.assertEqual(self.authorized.read_bytes(), self.record)
        self.assertEqual(self.authorized.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.authorized.parent.stat().st_mode & 0o777, 0o700)

    def test_restricted_or_commented_key_is_never_added_unrestricted(self):
        self.authorized.parent.mkdir()
        for prefix in (b'from="192.0.2.0/24",command="echo two words" ', b'# disabled '):
            with self.subTest(prefix=prefix):
                original = b'# keep this entry\n' + prefix + self.record.rstrip() + b' old comment'
                self.authorized.write_bytes(original)
                self.assertEqual(self.install().stdout.strip(), b'kitty-key-present')
                self.assertEqual(self.authorized.read_bytes(), original)

    def test_no_rewrite_or_following_symlinks(self):
        self.authorized.parent.mkdir()
        old = self.remote/'managed-by-someone-else'
        old.write_bytes(b'existing data')
        self.authorized.symlink_to(old)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(old.read_bytes(), b'existing data')
        self.authorized.unlink()
        self.authorized.write_bytes(b'legacy entry without newline')
        self.assertEqual(self.install().stdout.strip(), b'kitty-key-added')
        self.assertEqual(self.authorized.read_bytes(), b'legacy entry without newline\n' + self.record)

    def test_only_explicitly_saved_accounts_and_ports(self):
        alias = sources.Host('team')
        favorite = sources.Host('guest@other', 4022)
        with (patch.object(sources, 'configured_hosts', return_value=[alias]),
              patch.object(sources, 'ssh_settings', return_value={'port':'2202'}),
              patch.object(ssh_login.catalog, 'prefs', return_value={'favorites':['ssh:'+favorite.label]})):
            self.assertTrue(ssh_login.saved(alias))
            self.assertTrue(ssh_login.saved(sources.Host('TEAM', 2202)))
            self.assertTrue(ssh_login.saved(favorite))
            for endpoint in [sources.Host('team', 22), sources.Host('guest@team'), sources.Host('other')]:
                self.assertFalse(ssh_login.saved(endpoint))

    def test_public_companion_matches_configured_identity(self):
        host = sources.Host('team')
        settings = {'hostname':'server', 'user':'account', 'port':'2222',
                    'identityfile':[str(self.identity)]}
        self.assertEqual(ssh_login.public_key(host, settings), self.record)
        settings['identityfile'] = [str(self.remote/'missing')]
        self.assertIsNone(ssh_login.public_key(host, settings))
        bad = self.remote/'wrong.pub'
        bad.write_bytes(b'not a public key\n')
        settings['identityfile'] = [str(bad)]
        self.assertIsNone(ssh_login.public_key(host, settings))


if __name__ == '__main__':
    unittest.main()
