import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import connections as conn
import desktop_access as access
import desktop_host as host
import management


class DesktopAccessTest(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ,{'HOME':str(self.root),'XDG_DATA_HOME':str(self.root/'data'),
            'XDG_CONFIG_HOME':str(self.root/'conf'),'XDG_STATE_HOME':str(self.root/'state')}))

    def test_ssh_bookmark_crud_and_mixed_quick_connections(self):
        address=conn.parse_address('ssh -p 2202 lab@example.invalid','desktop')
        self.assertEqual(address.uri,'ssh://lab@example.invalid:2202')
        sftp=conn.save_bookmark('文件',conn.parse_address('example.invalid','sftp'))
        a=conn.save_bookmark('桌面',address)
        b=conn.save_bookmark('改名',address,a.meta['bookmark'])
        self.assertEqual(a.key,b.key)
        with self.assertRaises(ValueError): conn.save_bookmark('过时',address,a.meta['bookmark'])
        rows,errors=conn.inventory('desktop')
        self.assertEqual((errors,len(rows)),([],1))
        self.assertEqual(rows[0].status,'SSH')
        self.assertEqual(conn.desktop_command(b)[-2:],['--address',address.uri])
        with self.assertRaises(ValueError): conn.save_desktop_profile(address)
        management.remove_local('desktop',b,management.prepare('desktop',b))
        self.assertEqual(conn.inventory('desktop')[0],[])
        self.assertEqual(conn.inventory('sftp')[0][0].key,sftp.key)
        for raw in ['ssh://u:example-secret@host','ssh://host:0','ssh://host/path']:
            with self.subTest(raw=raw),self.assertRaises(ValueError): conn.parse_address(raw,'desktop')

    def test_rdp_ports_are_never_used_for_ssh(self):
        addr=conn.parse_address('rdp://lab@host:3391','desktop')
        self.assertEqual(access.ssh_target(addr),['-l','lab','--','host'])
        ssh=conn.parse_address('ssh://lab@[::1]:2201','desktop')
        self.assertEqual(access.ssh_target(ssh),['-l','lab','-p','2201','--','::1'])

    def test_advanced_profile_uses_original_native_client(self):
        addr=conn.parse_address('rdp://lab@host:3391','desktop')
        path=conn.save_desktop_profile(addr,name='native')
        self.assertEqual(access.profile_endpoint(path),addr)
        path.write_text(path.read_text()+'gateway_server=rdgw.example.invalid\n')
        self.assertIsNone(access.profile_endpoint(path))
        with patch.object(access,'desktop_env',return_value={'DISPLAY':':1'}),patch.object(access.shutil,'which',return_value='/bin/remmina'), \
             patch.object(access.sp,'Popen') as spawn,patch.object(access,'ssh_session') as ssh:
            access.connect(None,path)
            self.assertEqual(spawn.call_args.args[0],['remmina','--connect',str(path)])
            ssh.assert_not_called()

    def test_probe_and_private_remmina_profile(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1',0)); server.listen(1)
            addr=conn.Endpoint('rdp','127.0.0.1',port=server.getsockname()[1])
            self.assertTrue(access.native_ready(addr))
        self.assertFalse(access.native_ready(addr))
        path=access.viewer_profile(self.root,self.root/'display','test')
        self.assertEqual(conn.native_values(path,'remmina',['server','protocol','disablepasswordstoring']),
                         ['unix://'+str(self.root/'display'),'VNC','1'])
        self.assertEqual(path.stat().st_mode & 0o777,0o600)

    def test_wayland_choice_and_remote_package_scope(self):
        with patch.object(access,'inspect',return_value={'session':'wayland','missing':[],'apt':True}),patch('builtins.input',return_value=''):
            self.assertIsNone(access.prepare([],[]))
        with patch.object(access,'inspect',side_effect=[{'session':'x11','missing':['tigervnc-scraping-server'],'apt':True},
                                                       {'session':'x11','missing':[],'apt':True}]),patch.object(access,'install') as install:
            self.assertEqual(access.prepare(['ssh'],['--','lab']),'x11')
            install.assert_called_once_with(['ssh'],['--','lab'],['tigervnc-scraping-server'])
        with self.assertRaises(ValueError): access.install([],[],['unrelated'])

    def test_no_unconfirmed_remote_setup(self):
        with (patch('builtins.input', return_value=''),
              patch.object(access.sp, 'run') as run,
              patch.object(access, 'desktop_env', return_value={'DISPLAY': ':1'}),
              patch.object(access.shutil, 'which', return_value='/bin/remmina'),
              patch.object(access, 'native_ready', return_value=False),
              patch.object(access, 'ssh_session') as session):
            access.connect(conn.Endpoint('rdp', 'example.invalid'))
            session.assert_not_called()
            with self.assertRaisesRegex(ValueError,'取消'):
                access.install(['ssh'], ['--', 'example.invalid'], ['python3'])
            run.assert_not_called()

    def test_virtual_cookie_is_private_and_random(self):
        a,b=self.root/'a',self.root/'b'
        for p in (a,b):
            host.write_xauth(p)
            self.assertEqual(p.stat().st_mode & 0o777,0o600)
            self.assertIn(b'MIT-MAGIC-COOKIE-1',p.read_bytes())
        self.assertNotEqual(a.read_bytes(),b.read_bytes())
